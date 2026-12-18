import csv, io, secrets
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select, func, update, delete, or_
from ..db import get_db
from ..deps import require, current_user
from ..models import *  # noqa
from ..util import audit, paginate, ser, get_group, send_mail, notify, fire

router = APIRouter(prefix="/api", tags=["engagement"])


# ---------- comments ----------
def _cser(c):
    d = ser(c, hide=("ip",))
    return d


@router.get("/comments")
def comments(status: str = "", q: str = "", content_id: int | None = None, page: int = 1, per: int = 30,
             db=Depends(get_db), u=Depends(require("comments.moderate"))):
    s = select(Comment).order_by(Comment.id.desc())
    if status:
        s = s.where(Comment.status == status)
    if content_id:
        s = s.where(Comment.content_id == content_id)
    if q:
        s = s.where(or_(Comment.body.ilike(f"%{q}%"), Comment.author_name.ilike(f"%{q}%")))
    titles = {}

    def fn(c):
        d = _cser(c)
        if c.content_id not in titles:
            ct = db.get(Content, c.content_id)
            titles[c.content_id] = ct.title if ct else ""
        d["post_title"] = titles[c.content_id]
        return d
    return {**paginate(db, s, page, per, fn=fn),
            "counts": dict(db.execute(select(Comment.status, func.count()).group_by(Comment.status)).all())}


@router.patch("/comments/{cid}")
def set_comment(cid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require("comments.moderate"))):
    c = db.get(Comment, cid)
    if not c:
        raise HTTPException(404, "Comment not found")
    if body.get("status") not in ("approved", "pending", "spam", "trash"):
        raise HTTPException(422, "Invalid status")
    c.status = body["status"]
    audit(db, u, "comment." + c.status, "Comment", cid, "", request)
    db.commit()
    return _cser(c)


@router.post("/comments/{cid}/reply", status_code=201)
def reply(cid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require("comments.moderate"))):
    p = db.get(Comment, cid)
    text = str(body.get("body", "")).strip()
    if not p or not text:
        raise HTTPException(422, "Comment and reply text required")
    r = Comment(content_id=p.content_id, parent_id=p.id, author_name=u.name or u.email, email=u.email, body=text[:5000],
                status="approved", user_id=u.id)
    db.add(r)
    audit(db, u, "comment.reply", "Comment", cid, "", request)
    db.commit()
    return _cser(r)


@router.post("/comments/bulk")
def comments_bulk(body: dict, request: Request, db=Depends(get_db), u=Depends(require("comments.moderate"))):
    ids, action = body.get("ids", []), body.get("action")
    if action == "delete":
        db.execute(delete(Comment).where(Comment.id.in_(ids), Comment.status == "trash"))
    elif action in ("approved", "pending", "spam", "trash"):
        db.execute(update(Comment).where(Comment.id.in_(ids)).values(status=action))
    else:
        raise HTTPException(422, "Invalid action")
    audit(db, u, f"comment.bulk_{action}", "Comment", "", f"{len(ids)} items", request)
    db.commit()
    return {"ok": True}


# ---------- contact submissions ----------
@router.get("/contacts")
def contacts(unread: bool = False, page: int = 1, per: int = 30, db=Depends(get_db), u=Depends(require("contact.view"))):
    s = select(Contact).order_by(Contact.id.desc())
    if unread:
        s = s.where(Contact.is_read == False)  # noqa
    return paginate(db, s, page, per)


@router.patch("/contacts/{cid}")
def contact_read(cid: int, body: dict, db=Depends(get_db), u=Depends(require("contact.view"))):
    c = db.get(Contact, cid)
    if not c:
        raise HTTPException(404, "Not found")
    c.is_read = bool(body.get("is_read", True))
    db.commit()
    return ser(c)


@router.post("/contacts/{cid}/reply")
def contact_reply(cid: int, body: dict, bg: BackgroundTasks, request: Request, db=Depends(get_db), u=Depends(require("contact.view"))):
    c = db.get(Contact, cid)
    if not c or not str(body.get("message", "")).strip():
        raise HTTPException(422, "Contact and message required")
    bg.add_task(send_mail, c.email, "Re: " + (c.subject or "your message"), body["message"])
    c.is_read = True
    audit(db, u, "contact.reply", "Contact", cid, "", request)
    db.commit()
    return {"ok": True}


@router.delete("/contacts/{cid}")
def contact_delete(cid: int, request: Request, db=Depends(get_db), u=Depends(require("contact.view"))):
    c = db.get(Contact, cid)
    if not c:
        raise HTTPException(404, "Not found")
    db.delete(c)
    audit(db, u, "contact.delete", "Contact", cid, "", request)
    db.commit()
    return {"ok": True}


def _csv_safe(v):
    v = str(v if v is not None else "")
    return "'" + v if v[:1] in "=+-@\t\r" else v  # block spreadsheet formula injection


@router.get("/contacts-export.csv")
def contacts_csv(db=Depends(get_db), u=Depends(require("contact.view"))):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "name", "email", "subject", "message", "received"])
    for c in db.scalars(select(Contact).order_by(Contact.id)).all():
        w.writerow([c.id, *[_csv_safe(x) for x in (c.name, c.email, c.subject, c.message)], c.created_at.isoformat()])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=contacts.csv"})


# ---------- notifications ----------
@router.get("/notifications")
def notifications(page: int = 1, per: int = 30, db=Depends(get_db), u=Depends(current_user)):
    out = paginate(db, select(Notification).order_by(Notification.id.desc()), page, per)
    out["unread"] = db.scalar(select(func.count()).select_from(Notification).where(Notification.is_read == False))  # noqa
    return out


@router.post("/notifications/read-all")
def read_all(db=Depends(get_db), u=Depends(current_user)):
    db.execute(update(Notification).values(is_read=True))
    db.commit()
    return {"ok": True}


@router.post("/notifications/{nid}/read")
def read_one(nid: int, db=Depends(get_db), u=Depends(current_user)):
    n = db.get(Notification, nid)
    if n:
        n.is_read = True
        db.commit()
    return {"ok": True}


# ---------- newsletter ----------
@router.get("/subscribers")
def subscribers(page: int = 1, per: int = 50, db=Depends(get_db), u=Depends(require("newsletter.manage"))):
    return paginate(db, select(Subscriber).order_by(Subscriber.id.desc()), page, per, fn=lambda s: ser(s, hide=("token",)))


@router.delete("/subscribers/{sid}")
def sub_delete(sid: int, db=Depends(get_db), u=Depends(require("newsletter.manage"))):
    s = db.get(Subscriber, sid)
    if s:
        db.delete(s)
        db.commit()
    return {"ok": True}


@router.post("/newsletter/send")
def newsletter_send(body: dict, bg: BackgroundTasks, request: Request, db=Depends(get_db), u=Depends(require("newsletter.manage"))):
    subject, text = str(body.get("subject", "")).strip(), str(body.get("body", "")).strip()
    if not subject or not text:
        raise HTTPException(422, "Subject and body required")
    subs = db.scalars(select(Subscriber).where(Subscriber.active == True)).all()  # noqa
    base = get_group(db, "general")["site_url"].rstrip("/")
    for s in subs:
        bg.add_task(send_mail, s.email, subject, f"{text}\n\n--\nUnsubscribe: {base}/api/public/unsubscribe?token={s.token}")
    audit(db, u, "newsletter.send", "Newsletter", "", f"{len(subs)} recipients", request)
    db.commit()
    return {"queued": len(subs)}


# ---------- privacy / GDPR ----------
@router.post("/privacy/export")
def privacy_export(body: dict, request: Request, db=Depends(get_db), u=Depends(require("privacy.manage"))):
    email = str(body.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(422, "Email required")
    usr = db.scalar(select(User).where(User.email == email))
    audit(db, u, "privacy.export", "Email", "", email, request)
    db.commit()
    return {"email": email, "user": ser(usr) if usr else None,
            "comments": [ser(c) for c in db.scalars(select(Comment).where(func.lower(Comment.email) == email))],
            "contacts": [ser(c) for c in db.scalars(select(Contact).where(func.lower(Contact.email) == email))],
            "subscriber": [ser(s) for s in db.scalars(select(Subscriber).where(Subscriber.email == email))]}


@router.post("/privacy/erase")
def privacy_erase(body: dict, request: Request, db=Depends(get_db), u=Depends(require("privacy.manage"))):
    email = str(body.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(422, "Email required")
    usr = db.scalar(select(User).where(User.email == email))
    if usr and usr.role == "super_admin":
        raise HTTPException(400, "Super Admin accounts cannot be erased here")
    n = {"comments": db.execute(update(Comment).where(func.lower(Comment.email) == email)
                               .values(author_name="Anonymous", email="", ip="", body="[removed at author's request]")).rowcount,
         "contacts": db.execute(delete(Contact).where(func.lower(Contact.email) == email)).rowcount,
         "subscribers": db.execute(delete(Subscriber).where(Subscriber.email == email)).rowcount}
    if usr:
        usr.status, usr.name, usr.email = "suspended", "Erased user", f"erased-{usr.id}@invalid"
        db.execute(update(Session).where(Session.user_id == usr.id).values(revoked=True))
        n["user"] = 1
    audit(db, u, "privacy.erase", "Email", "", email, request)
    db.commit()
    return n


@router.get("/privacy/consent")
def consent_stats(db=Depends(get_db), u=Depends(require("privacy.manage"))):
    return dict(db.execute(select(ConsentLog.choice, func.count()).group_by(ConsentLog.choice)).all())

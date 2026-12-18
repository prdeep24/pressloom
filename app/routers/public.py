import json
from datetime import timedelta
from xml.sax.saxutils import escape
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select, func, or_, and_
from ..db import get_db
from .. import config
from ..models import *  # noqa
from ..security import rate_ok, visitor_id, sha256
from ..util import (get_group, ip_of, paginate, ser, slugify, memo, notify, fire, send_mail, hooks)
import secrets

router = APIRouter(prefix="/api/public", tags=["public"])
root = APIRouter(tags=["public-root"])
v1 = APIRouter(prefix="/api/v1", tags=["api-v1"])


def maintenance(db=Depends(get_db)):
    if get_group(db, "general")["maintenance_mode"]:
        raise HTTPException(503, "The site is down for maintenance")


def visible(kind="post"):
    n = now()
    return and_(Content.kind == kind, Content.visibility == "public",
                or_(Content.status == "published", and_(Content.status == "scheduled", Content.publish_at <= n)))


def card(c):
    d = (c.published_at or c.publish_at or c.created_at)
    lead = c.excerpt or (c.content[:160] + ("…" if len(c.content) > 160 else ""))
    return {"id": c.id, "title": c.title, "slug": c.slug, "lead": lead, "excerpt": c.excerpt,
            "category": c.category.name if c.category else "", "author": (c.author.name if c.author else "") or "Staff",
            "date": d.strftime("%b %d, %Y"), "iso_date": d.isoformat(), "tags": [t.name for t in c.tags], "lang": c.lang,
            "og_image": c.og_image}


def detail(db, c):
    g, seo = get_group(db, "general"), get_group(db, "seo")
    base = g["site_url"].rstrip("/")
    d = card(c)
    d["content"] = c.content
    url = c.canonical or f"{base}/{c.slug}"
    title = (c.meta_title or c.title) + seo["title_suffix"]
    img = c.og_image or seo["og_default_image"]
    d["seo"] = {"title": title, "description": c.meta_desc or d["lead"], "canonical": url, "robots": "noindex" if c.noindex else "index,follow",
                "og": {"og:title": title, "og:description": c.meta_desc or d["lead"], "og:type": "article", "og:url": url, "og:image": img},
                "twitter": {"twitter:card": "summary_large_image", "twitter:title": title, "twitter:site": seo["twitter_handle"]}}
    d["jsonld"] = {"@context": "https://schema.org", "@type": "Article" if c.kind == "post" else "WebPage", "headline": c.title,
                   "datePublished": d["iso_date"], "dateModified": c.updated_at.isoformat(), "author": {"@type": "Person", "name": d["author"]},
                   "mainEntityOfPage": url, **({"image": img} if img else {})}
    root_id = c.translation_of or c.id
    alts = db.scalars(select(Content).where(visible(c.kind), or_(Content.id == root_id, Content.translation_of == root_id))).unique().all()
    d["alternates"] = [{"lang": a.lang, "slug": a.slug} for a in alts if a.id != c.id]
    return hooks.apply("public_post_payload", d, content=c)


def track(db, request, path, content_id=None, ref=""):
    ip = ip_of(request)
    db.add(PageView(path=path[:500], content_id=content_id, referrer=(ref or "")[:300], visitor=visitor_id(ip)))


@router.get("/settings")
def public_settings(db=Depends(get_db)):
    g, a, s, p = (get_group(db, x) for x in ("general", "appearance", "social", "privacy"))
    return {"site_name": g["site_name"], "language": g["language"], "languages": g["languages"], "maintenance": g["maintenance_mode"],
            "appearance": a, "social": s, "cookie_banner": p["cookie_banner"], "banner_text": p["banner_text"]}


@router.get("/posts", dependencies=[Depends(maintenance)])
def posts(q: str = "", category: str = "", tag: str = "", lang: str = "", page: int = 1, per: int = 12, db=Depends(get_db)):
    s = select(Content).where(visible("post")).order_by(func.coalesce(Content.published_at, Content.publish_at, Content.created_at).desc())
    if q:
        s = s.where(or_(Content.title.ilike(f"%{q}%"), Content.content.ilike(f"%{q}%"), Content.excerpt.ilike(f"%{q}%")))
    if category:
        s = s.where(Content.category.has(Category.slug == slugify(category)))
    if tag:
        s = s.where(Content.tags.any(Tag.slug == slugify(tag)))
    if lang:
        s = s.where(Content.lang == lang)
    return paginate(db, s, page, per, fn=card, max_per=100)


@router.get("/posts/{slug}", dependencies=[Depends(maintenance)])
def post(slug: str, request: Request, db=Depends(get_db)):
    c = db.scalar(select(Content).where(visible("post"), Content.slug == slug))
    if not c:
        raise HTTPException(404, "Post not found")
    c.views += 1
    track(db, request, "/" + slug, c.id, request.headers.get("referer", ""))
    db.commit()
    return detail(db, c)


@router.get("/pages/{slug}", dependencies=[Depends(maintenance)])
def page(slug: str, request: Request, db=Depends(get_db)):
    c = db.scalar(select(Content).where(visible("page"), Content.slug == slug))
    if not c:
        raise HTTPException(404, "Page not found")
    track(db, request, "/" + slug, c.id, request.headers.get("referer", ""))
    db.commit()
    return detail(db, c)


@router.get("/categories")
def categories(db=Depends(get_db)):
    rows = db.execute(select(Category, func.count(Content.id)).outerjoin(Content, and_(Content.category_id == Category.id, visible("post")))
                      .group_by(Category.id).order_by(Category.name)).all()
    return [{"id": c.id, "name": c.name, "slug": c.slug, "count": n} for c, n in rows]


@router.get("/tags")
def tags(db=Depends(get_db)):
    return [{"name": t.name, "slug": t.slug} for t in db.scalars(select(Tag).order_by(Tag.name)).all()]


@router.get("/menus/{location}")
def menu(location: str, db=Depends(get_db)):
    from .content import _tree
    m = db.scalar(select(Menu).where(Menu.location == location))
    if not m:
        raise HTTPException(404, "Menu not found")
    return {"name": m.name, "items": _tree(db, m.id)}


@router.get("/posts/{slug}/comments")
def post_comments(slug: str, db=Depends(get_db)):
    c = db.scalar(select(Content).where(visible("post"), Content.slug == slug))
    if not c:
        raise HTTPException(404, "Post not found")
    rows = db.scalars(select(Comment).where(Comment.content_id == c.id, Comment.status == "approved").order_by(Comment.id)).all()
    return [{"id": x.id, "parent_id": x.parent_id, "author": x.author_name, "body": x.body, "date": x.created_at.isoformat()} for x in rows]


@router.post("/comments", status_code=201)
def add_comment(body: dict, request: Request, bg: BackgroundTasks, db=Depends(get_db)):
    ip = ip_of(request)
    if not rate_ok("comment:" + ip, 5, 60):
        raise HTTPException(429, "You are commenting too fast")
    cfg = get_group(db, "comments")
    if not cfg["enabled"]:
        raise HTTPException(403, "Comments are closed")
    if body.get("website"):  # honeypot field: real users never fill it
        return {"status": "pending"}
    c = db.scalar(select(Content).where(visible("post"), Content.slug == str(body.get("slug", ""))))
    if not c and body.get("post_id"):
        c = db.scalar(select(Content).where(visible("post"), Content.id == body.get("post_id")))
    text, name = str(body.get("body", "")).strip(), str(body.get("author_name", "")).strip()
    if not c or not text or not name or "@" not in str(body.get("email", "")):
        raise HTTPException(422, "Post, name, valid email and comment are required")
    if len(text) > 5000:
        raise HTTPException(422, "Comment is too long")
    low = text.lower()
    spam = low.count("http") > cfg["max_links"] or any(w and w.lower() in low for w in cfg["blocked_words"])
    status = "spam" if spam else ("pending" if cfg["require_approval"] else "approved")
    parent = body.get("parent_id")
    if parent and not db.scalar(select(Comment.id).where(Comment.id == parent, Comment.content_id == c.id)):
        parent = None
    m = Comment(content_id=c.id, parent_id=parent, author_name=name[:120], email=str(body["email"])[:255], body=text, status=status, ip=ip)
    db.add(m)
    if status == "pending":
        notify(db, "New comment awaiting moderation", f"{name} on “{c.title}”", "comments")
    db.commit()
    if status != "spam":
        fire("comment.created", {"id": m.id, "post": c.title})
        mail = get_group(db, "mail")
        if cfg["email_on_comment"] and mail["notify_email"]:
            bg.add_task(send_mail, mail["notify_email"], f"New comment on {c.title}", f"{name}: {text}")
    return {"status": status}


@router.post("/contact", status_code=201)
def contact(body: dict, request: Request, bg: BackgroundTasks, db=Depends(get_db)):
    ip = ip_of(request)
    if not rate_ok("contact:" + ip, 3, 300):
        raise HTTPException(429, "Please wait before sending another message")
    if body.get("website"):
        return {"ok": True}
    name, email, msg = (str(body.get(k, "")).strip() for k in ("name", "email", "message"))
    if not name or "@" not in email or len(msg) < 5 or len(msg) > 5000:
        raise HTTPException(422, "Name, valid email and a message are required")
    db.add(Contact(name=name[:120], email=email[:255], subject=str(body.get("subject", ""))[:200], message=msg, ip=ip))
    notify(db, "New contact message", f"From {name}", "contact")
    db.commit()
    fire("contact.created", {"name": name})
    m = get_group(db, "mail")
    if m["notify_email"]:
        bg.add_task(send_mail, m["notify_email"], "New contact message", f"{name} <{email}>\n\n{msg}")
    return {"ok": True}


@router.post("/subscribe", status_code=201)
def subscribe(body: dict, request: Request, bg: BackgroundTasks, db=Depends(get_db)):
    if not rate_ok("sub:" + ip_of(request), 5, 300):
        raise HTTPException(429, "Too many requests")
    email = str(body.get("email", "")).strip().lower()
    if "@" not in email or len(email) > 255:
        raise HTTPException(422, "Valid email required")
    s = db.scalar(select(Subscriber).where(Subscriber.email == email))
    if s:
        s.active = True
    else:
        db.add(Subscriber(email=email, token=secrets.token_urlsafe(24)))
        m = get_group(db, "mail")
        bg.add_task(send_mail, email, m["welcome_subject"], m["welcome_body"])
    db.commit()
    return {"ok": True}  # same reply for new and existing addresses


@router.get("/unsubscribe")
def unsubscribe(token: str, db=Depends(get_db)):
    s = db.scalar(select(Subscriber).where(Subscriber.token == token))
    if s:
        s.active = False
        db.commit()
    return Response("You have been unsubscribed.", media_type="text/plain")


@router.post("/track")
def track_view(body: dict, request: Request, db=Depends(get_db)):
    if not rate_ok("track:" + ip_of(request), 120, 60):
        return {"ok": False}
    path = str(body.get("path", "/"))
    if not path.startswith("/"):
        raise HTTPException(422, "Bad path")
    track(db, request, path, None, str(body.get("referrer", "")))
    db.commit()
    return {"ok": True}


@router.post("/consent")
def consent(body: dict, request: Request, db=Depends(get_db)):
    choice = body.get("choice")
    if choice not in ("accept", "reject"):
        raise HTTPException(422, "choice must be accept or reject")
    db.add(ConsentLog(visitor=visitor_id(ip_of(request)), choice=choice))
    db.commit()
    return {"ok": True}


# ---------- root-level SEO files ----------
def _base(request, db):
    return get_group(db, "general")["site_url"].rstrip("/") or str(request.base_url).rstrip("/")


@root.get("/sitemap.xml")
def sitemap(request: Request, db=Depends(get_db)):
    def build():
        base = _base(request, db)
        urls = [f"<url><loc>{escape(base)}/</loc></url>"]
        for c in db.scalars(select(Content).where(or_(visible("post"), visible("page")), Content.noindex == False)).unique().all():  # noqa
            urls.append(f"<url><loc>{escape(base + '/' + c.slug)}</loc><lastmod>{c.updated_at.date().isoformat()}</lastmod></url>")
        return '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(urls) + "\n</urlset>"
    return Response(memo("sitemap", 300, build), media_type="application/xml")


@root.get("/robots.txt")
def robots(request: Request, db=Depends(get_db)):
    if config.DEMO:
        return Response("User-agent: *\nDisallow: /\n", media_type="text/plain")
    txt = get_group(db, "seo")["robots_txt"]
    if "sitemap:" not in txt.lower():
        txt += f"\nSitemap: {_base(request, db)}/sitemap.xml\n"
    return Response(txt, media_type="text/plain")


@root.get("/rss.xml")
def rss(request: Request, db=Depends(get_db)):
    g, base = get_group(db, "general"), _base(request, db)
    items = db.scalars(select(Content).where(visible("post")).order_by(Content.id.desc()).limit(20)).unique().all()
    body = "".join(f"<item><title>{escape(c.title)}</title><link>{escape(base + '/' + c.slug)}</link><guid>{escape(base + '/' + c.slug)}</guid>"
                   f"<description>{escape(card(c)['lead'])}</description></item>" for c in items)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>{escape(g["site_name"])}</title>'
                    f"<link>{escape(base)}</link><description>{escape(g['site_name'])}</description>{body}</channel></rss>", media_type="application/rss+xml")


# ---------- API-key protected read API ----------
def api_key(request: Request, db=Depends(get_db)):
    raw = request.headers.get("x-api-key", "")
    k = db.scalar(select(ApiKey).where(ApiKey.key_hash == sha256(raw))) if raw else None
    if not k or k.revoked:
        raise HTTPException(401, "Invalid or missing API key")
    if not rate_ok("key:" + str(k.id), 120, 60):
        raise HTTPException(429, "Rate limit exceeded")
    k.last_used = now()
    db.commit()
    return k


@v1.get("/posts")
def v1_posts(q: str = "", page: int = 1, per: int = 20, db=Depends(get_db), k=Depends(api_key)):
    return posts(q=q, page=page, per=per, db=db)


@v1.get("/posts/{slug}")
def v1_post(slug: str, db=Depends(get_db), k=Depends(api_key)):
    c = db.scalar(select(Content).where(visible("post"), Content.slug == slug))
    if not c:
        raise HTTPException(404, "Post not found")
    return detail(db, c)

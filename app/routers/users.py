from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, func, or_, update
from sqlalchemy.exc import IntegrityError
from ..db import get_db
from ..deps import require, current_user
from ..models import *  # noqa
from ..security import PERMS, hash_pw, pw_problem, temp_password
from ..util import audit, paginate, ser, cache_clear, fire

router = APIRouter(prefix="/api", tags=["users"])


class UserIn(BaseModel):
    email: str | None = None
    name: str | None = None
    role: str | None = None
    password: str | None = None


def _role_ok(db, key, actor):
    r = db.get(Role, key)
    if not r:
        raise HTTPException(422, "Unknown role")
    if key == "super_admin" and actor.role != "super_admin":
        raise HTTPException(403, "Only a Super Admin can assign the Super Admin role")


def _supers(db):
    return db.scalar(select(func.count()).select_from(User).where(User.role == "super_admin", User.status == "active"))


def _guard(db, actor, target):
    if target.role == "super_admin" and actor.role != "super_admin":
        raise HTTPException(403, "Only a Super Admin can modify a Super Admin")


@router.get("/users")
def list_users(q: str = "", role: str = "", status: str = "", page: int = 1, per: int = 50,
               db=Depends(get_db), u=Depends(require("users.view"))):
    s = select(User).order_by(User.id)
    if q:
        s = s.where(or_(User.email.ilike(f"%{q}%"), User.name.ilike(f"%{q}%")))
    if role:
        s = s.where(User.role == role)
    if status:
        s = s.where(User.status == status)
    return paginate(db, s, page, per)


@router.post("/users", status_code=201)
def create_user(b: UserIn, request: Request, db=Depends(get_db), u=Depends(require("users.create"))):
    email = (b.email or "").strip().lower()
    if "@" not in email:
        raise HTTPException(422, "Valid email required")
    _role_ok(db, b.role or "author", u)
    pw, generated = b.password, False
    if not pw:
        pw, generated = temp_password(), True
    elif (p := pw_problem(pw)):
        raise HTTPException(422, p)
    n = User(email=email, name=(b.name or email.split("@")[0]).strip(), role=b.role or "author", password_hash=hash_pw(pw))
    db.add(n)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A user with this email already exists")
    audit(db, u, "user.create", "User", n.id, f"{email} ({n.role})", request)
    db.commit()
    fire("user.created", {"id": n.id, "email": n.email})
    out = ser(n)
    if generated:
        out["temp_password"] = pw
    return out


@router.get("/users/{uid}")
def get_user(uid: int, db=Depends(get_db), u=Depends(require("users.view"))):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    return ser(t)


@router.patch("/users/{uid}")
def update_user(uid: int, b: UserIn, request: Request, db=Depends(get_db), u=Depends(require("users.edit"))):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    _guard(db, u, t)
    if b.name is not None:
        t.name = b.name.strip()
    if b.email:
        t.email = b.email.strip().lower()
    if b.role and b.role != t.role:
        _role_ok(db, b.role, u)
        if t.role == "super_admin" and _supers(db) <= 1:
            raise HTTPException(400, "Cannot demote the last Super Admin")
        t.role = b.role
        cache_clear()
    if b.password:
        if (p := pw_problem(b.password)):
            raise HTTPException(422, p)
        t.password_hash = hash_pw(b.password)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Email already in use")
    audit(db, u, "user.update", "User", uid, "", request)
    db.commit()
    return ser(t)


def _set_status(uid, status, request, db, u):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    _guard(db, u, t)
    if status == "suspended":
        if t.id == u.id:
            raise HTTPException(400, "You cannot suspend yourself")
        if t.role == "super_admin" and _supers(db) <= 1:
            raise HTTPException(400, "Cannot suspend the last Super Admin")
        db.execute(update(Session).where(Session.user_id == uid).values(revoked=True))
    t.status = status
    audit(db, u, f"user.{status}", "User", uid, "", request)
    db.commit()
    return ser(t)


@router.post("/users/{uid}/suspend")
def suspend(uid: int, request: Request, db=Depends(get_db), u=Depends(require("users.edit"))):
    return _set_status(uid, "suspended", request, db, u)


@router.post("/users/{uid}/activate")
def activate(uid: int, request: Request, db=Depends(get_db), u=Depends(require("users.edit"))):
    return _set_status(uid, "active", request, db, u)


@router.post("/users/{uid}/reset-password")
def reset_pw(uid: int, request: Request, body: dict | None = None, db=Depends(get_db), u=Depends(require("users.edit"))):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    _guard(db, u, t)
    pw = (body or {}).get("password") or temp_password()
    if (p := pw_problem(pw)):
        raise HTTPException(422, p)
    t.password_hash = hash_pw(pw)
    t.failed_attempts, t.locked_until = 0, None
    db.execute(update(Session).where(Session.user_id == uid).values(revoked=True))
    audit(db, u, "user.reset_password", "User", uid, "", request)
    db.commit()
    return {"ok": True, "temp_password": pw}


@router.delete("/users/{uid}")
def delete_user(uid: int, request: Request, db=Depends(get_db), u=Depends(require("users.delete"))):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    _guard(db, u, t)
    if t.id == u.id:
        raise HTTPException(400, "You cannot delete yourself")
    if t.role == "super_admin" and _supers(db) <= 1:
        raise HTTPException(400, "Cannot delete the last Super Admin")
    audit(db, u, "user.delete", "User", uid, t.email, request)
    db.delete(t)
    db.commit()
    return {"ok": True}


# ---------- roles ----------
@router.get("/roles")
def roles(db=Depends(get_db), u=Depends(require("users.view"))):
    rs = db.scalars(select(Role)).all()
    counts = dict(db.execute(select(User.role, func.count()).group_by(User.role)).all())
    return {"roles": [{"key": r.key, "label": r.label, "perms": PERMS if "*" in r.perms else r.perms,
                       "builtin": r.builtin, "users": counts.get(r.key, 0)} for r in rs], "permissions": PERMS}


@router.post("/roles", status_code=201)
def create_role(body: dict, request: Request, db=Depends(get_db), u=Depends(require("roles.manage"))):
    key = "".join(c for c in str(body.get("key", "")).lower().replace(" ", "_") if c.isalnum() or c == "_")[:40]
    if not key or db.get(Role, key):
        raise HTTPException(409, "Invalid or duplicate role key")
    perms = [p for p in body.get("perms", []) if p in PERMS]
    db.add(Role(key=key, label=str(body.get("label") or key)[:80], perms=perms, builtin=False))
    audit(db, u, "role.create", "Role", key, "", request)
    db.commit()
    cache_clear()
    return {"key": key, "perms": perms}


@router.put("/roles/{key}")
def update_role(key: str, body: dict, request: Request, db=Depends(get_db), u=Depends(require("roles.manage"))):
    r = db.get(Role, key)
    if not r:
        raise HTTPException(404, "Role not found")
    if key == "super_admin":
        raise HTTPException(400, "The Super Admin role cannot be changed")
    if "perms" in body:
        keep = [m for m in ("readonly", "demo") if m in (r.perms or [])]   # never silently lift demo restrictions
        r.perms = keep + [p for p in body["perms"] if p in PERMS]
    if body.get("label"):
        r.label = str(body["label"])[:80]
    audit(db, u, "role.update", "Role", key, "", request)
    db.commit()
    cache_clear()
    return {"key": key, "perms": r.perms}


@router.delete("/roles/{key}")
def delete_role(key: str, request: Request, db=Depends(get_db), u=Depends(require("roles.manage"))):
    r = db.get(Role, key)
    if not r:
        raise HTTPException(404, "Role not found")
    if r.builtin:
        raise HTTPException(400, "Built-in roles cannot be deleted")
    if db.scalar(select(func.count()).select_from(User).where(User.role == key)):
        raise HTTPException(400, "Role is still assigned to users")
    db.delete(r)
    audit(db, u, "role.delete", "Role", key, "", request)
    db.commit()
    cache_clear()
    return {"ok": True}

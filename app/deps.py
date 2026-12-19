import hmac, ipaddress
from datetime import timedelta
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from .db import get_db
from .models import *  # noqa
from .security import decode_token, csrf_for, DEFAULT_ROLES
from .util import ip_of, memo
from . import config

SAFE = {"GET", "HEAD", "OPTIONS"}


def _in(ip, rule):
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(rule, strict=False)
    except ValueError:
        return ip == rule


def check_ip(db, ip):
    rules = memo("iprules", 15, lambda: [(r.ip, r.kind) for r in db.scalars(select(IPRule)).all()])
    if any(k == "block" and _in(ip, r) for r, k in rules):
        raise HTTPException(403, "Your IP address is blocked")
    allow = [r for r, k in rules if k == "allow"]
    if allow and not any(_in(ip, r) for r in allow):
        raise HTTPException(403, "Your IP address is not allowed")


def current_user(request: Request, db=Depends(get_db)):
    tok = request.cookies.get("pl_session")
    data = decode_token(tok) if tok else None
    if not data:
        raise HTTPException(401, "Not authenticated")
    s = db.get(Session, data["sid"])
    if not s or s.revoked or s.expires_at < now():
        raise HTTPException(401, "Session expired")
    user = db.get(User, s.user_id)
    if not user or user.status != "active":
        raise HTTPException(401, "Account unavailable")
    check_ip(db, ip_of(request))
    if request.method not in SAFE:
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), csrf_for(s.id)):
            raise HTTPException(403, "CSRF token missing or invalid")
    path, have = request.url.path, perms_for(db, user.role)
    if "readonly" in have and ((request.method not in SAFE and path != "/api/auth/logout") or path.startswith(("/api/notifications", "/api/auth/sessions"))):
        raise HTTPException(403, "This demo account is read-only")
    if "demo" in have and (path.startswith(("/api/auth/sessions", "/api/auth/2fa")) or
                           (request.method not in SAFE and path.startswith("/api/auth/change-password"))):
        raise HTTPException(403, "Not available on the shared demo account")
    if now() - s.last_seen > timedelta(seconds=60):
        s.last_seen = now()
        db.commit()
    request.state.sid = s.id
    return user


def perms_for(db, role):
    def load():
        return {r.key: set(r.perms or []) for r in db.scalars(select(Role)).all()}
    return memo("roles", 30, load).get(role, set())


def has(db, user, perm):
    p = perms_for(db, user.role)
    return "*" in p or perm in p


def require(*perms):
    def dep(user=Depends(current_user), db=Depends(get_db)):
        have = perms_for(db, user.role)
        if "*" not in have:
            missing = [p for p in perms if p not in have]
            if missing:
                raise HTTPException(403, "Missing permission: " + ", ".join(missing))
        return user
    return dep


def require_any(*perms):
    def dep(user=Depends(current_user), db=Depends(get_db)):
        have = perms_for(db, user.role)
        if "*" not in have and not any(p in have for p in perms):
            raise HTTPException(403, "Missing permission")
        return user
    return dep

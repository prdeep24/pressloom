import secrets
from datetime import timedelta
from uuid import uuid4
import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from .. import config
from ..db import get_db
from ..deps import current_user, perms_for, check_ip
from ..models import *  # noqa
from ..security import *  # noqa
from ..util import audit, get_group, ip_of, ser, send_mail, log

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    email: str
    password: str
    otp: str | None = None


def user_payload(db, u):
    p = perms_for(db, u.role)
    return {"user": ser(u), "permissions": sorted(PERMS if "*" in p else p), "superuser": "*" in p}


def _event(db, email, ip, ok, reason=""):
    db.add(LoginEvent(email=email[:255], ip=ip, success=ok, reason=reason))


@router.post("/login")
def login(b: Login, request: Request, response: Response, db=Depends(get_db)):
    ip = ip_of(request)
    check_ip(db, ip)
    email = b.email.strip().lower()
    if not rate_ok("login:" + ip, 20, 60):
        raise HTTPException(429, "Too many attempts. Try again in a minute.")
    sec = get_group(db, "security")
    u = db.scalar(select(User).where(User.email == email))
    if not u:
        verify_pw(b.password, "scrypt$AAAA$AAAA")  # keep timing similar
        _event(db, email, ip, False, "unknown user")
        db.commit()
        raise HTTPException(401, "Invalid email or password")
    if u.locked_until and u.locked_until > now():
        _event(db, email, ip, False, "locked")
        db.commit()
        raise HTTPException(423, "Account temporarily locked. Try again later.")
    if not verify_pw(b.password, u.password_hash):
        u.failed_attempts += 1
        reason = "bad password"
        if u.failed_attempts >= sec["max_failed"]:
            u.locked_until = now() + timedelta(minutes=sec["lock_minutes"])
            u.failed_attempts = 0
            reason = "locked after repeated failures"
            log("warn", "security", f"Account locked: {email} from {ip}")
        _event(db, email, ip, False, reason)
        db.commit()
        raise HTTPException(401, "Invalid email or password")
    if u.status != "active":
        _event(db, email, ip, False, "suspended")
        db.commit()
        raise HTTPException(403, "Account suspended")
    if u.totp_enabled:
        if not b.otp:
            raise HTTPException(401, "otp_required")
        if not totp_ok(u.totp_secret, b.otp):
            _event(db, email, ip, False, "bad otp")
            db.commit()
            raise HTTPException(401, "Invalid authentication code")
    u.failed_attempts, u.locked_until, u.last_login = 0, None, now()
    hours = sec["session_hours"]
    s = Session(id=uuid4().hex, user_id=u.id, ip=ip, ua=(request.headers.get("user-agent") or "")[:250],
                expires_at=now() + timedelta(hours=hours), last_seen=now())
    db.add(s)
    _event(db, email, ip, True)
    audit(db, u, "auth.login", "User", u.id, "", request)
    db.commit()
    kw = dict(samesite="lax", secure=config.COOKIE_SECURE, max_age=hours * 3600, path="/")
    csrf = csrf_for(s.id)
    response.set_cookie("pl_session", make_token(s.id, u.id, hours), httponly=True, **kw)
    response.set_cookie("pl_csrf", csrf, httponly=False, **kw)
    return {**user_payload(db, u), "csrf": csrf}


@router.get("/demo-info")
def demo_info():
    """Only the public demo instance exposes its (throw-away) login; a normal install returns demo=false."""
    if not (config.DEMO and config.DEMO_PASSWORD):
        return {"demo": False}
    return {"demo": True, "email": config.DEMO_EMAIL, "password": config.DEMO_PASSWORD, "readonly": config.DEMO_ROLE == "viewer"}


@router.post("/logout")
def logout(request: Request, response: Response, u=Depends(current_user), db=Depends(get_db)):
    s = db.get(Session, request.state.sid)
    if s:
        s.revoked = True
    audit(db, u, "auth.logout", "User", u.id, "", request)
    db.commit()
    response.delete_cookie("pl_session", path="/")
    response.delete_cookie("pl_csrf", path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, u=Depends(current_user), db=Depends(get_db)):
    return {**user_payload(db, u), "csrf": csrf_for(request.state.sid)}


class PwChange(BaseModel):
    current: str
    new: str


@router.post("/change-password")
def change_password(b: PwChange, request: Request, u=Depends(current_user), db=Depends(get_db)):
    if not verify_pw(b.current, u.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    if (p := pw_problem(b.new)):
        raise HTTPException(422, p)
    u.password_hash = hash_pw(b.new)
    db.execute(update(Session).where(Session.user_id == u.id, Session.id != request.state.sid).values(revoked=True))
    audit(db, u, "auth.change_password", "User", u.id, "", request)
    db.commit()
    return {"ok": True}


@router.get("/sessions")
def my_sessions(request: Request, u=Depends(current_user), db=Depends(get_db)):
    rows = db.scalars(select(Session).where(Session.user_id == u.id, Session.revoked == False,  # noqa
                                            Session.expires_at > now()).order_by(Session.last_seen.desc())).all()
    return [{**ser(s), "current": s.id == request.state.sid} for s in rows]


# ---------- two-factor ----------
@router.post("/2fa/setup")
def twofa_setup(u=Depends(current_user), db=Depends(get_db)):
    if u.totp_enabled:
        raise HTTPException(400, "2FA already enabled")
    u.totp_secret = new_totp_secret()
    db.commit()
    return {"secret": u.totp_secret,
            "otpauth": f"otpauth://totp/{config.APP_NAME}:{u.email}?secret={u.totp_secret}&issuer={config.APP_NAME}"}


@router.post("/2fa/enable")
def twofa_enable(body: dict, request: Request, u=Depends(current_user), db=Depends(get_db)):
    if not u.totp_secret or not totp_ok(u.totp_secret, str(body.get("code", ""))):
        raise HTTPException(400, "Invalid code")
    u.totp_enabled = True
    audit(db, u, "auth.2fa_enable", "User", u.id, "", request)
    db.commit()
    return {"ok": True}


@router.post("/2fa/disable")
def twofa_disable(body: dict, request: Request, u=Depends(current_user), db=Depends(get_db)):
    if not verify_pw(str(body.get("password", "")), u.password_hash):
        raise HTTPException(400, "Password is incorrect")
    u.totp_enabled, u.totp_secret = False, None
    audit(db, u, "auth.2fa_disable", "User", u.id, "", request)
    db.commit()
    return {"ok": True}


# ---------- forgot / reset password ----------
@router.post("/forgot")
def forgot(body: dict, request: Request, bg: BackgroundTasks, db=Depends(get_db)):
    ip = ip_of(request)
    if not rate_ok("forgot:" + ip, 5, 600):
        raise HTTPException(429, "Too many requests")
    u = db.scalar(select(User).where(User.email == str(body.get("email", "")).strip().lower()))
    if u and u.status == "active":
        tok = jwt.encode({"uid": u.id, "fp": sha256(u.password_hash)[:12], "exp": now() + timedelta(minutes=30)},
                         config.SECRET_KEY, algorithm="HS256")
        base = get_group(db, "general")["site_url"].rstrip("/")
        bg.add_task(send_mail, u.email, "Reset your password", f"Open this link within 30 minutes:\n{base}/admin/#reset={tok}")
    return {"ok": True}  # same answer whether or not the account exists


@router.post("/reset")
def reset(body: dict, db=Depends(get_db)):
    try:
        d = jwt.decode(str(body.get("token", "")), config.SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(400, "Reset link is invalid or expired")
    u = db.get(User, d.get("uid"))
    if not u or sha256(u.password_hash)[:12] != d.get("fp"):
        raise HTTPException(400, "Reset link is invalid or already used")
    if (p := pw_problem(str(body.get("password", "")))):
        raise HTTPException(422, p)
    u.password_hash = hash_pw(body["password"])
    u.failed_attempts, u.locked_until = 0, None
    db.execute(update(Session).where(Session.user_id == u.id).values(revoked=True))
    db.commit()
    return {"ok": True}

import hmac, hashlib, json, re, smtplib, threading, time
from datetime import datetime
from email.message import EmailMessage
from sqlalchemy import select, func
from .db import SessionLocal
from .models import *  # noqa
from . import config

SENSITIVE = {"password_hash", "totp_secret", "key_hash", "secret"}


def slugify(s, fallback="item"):
    s = re.sub(r"[^\w\s-]", "", (s or "").lower(), flags=re.U)
    s = re.sub(r"[\s_-]+", "-", s).strip("-")
    return s[:200] or fallback


def ser(o, hide=()):
    out = {}
    for c in o.__mapper__.column_attrs:
        if c.key in SENSITIVE or c.key in hide:
            continue
        v = getattr(o, c.key)
        out[c.key] = v.isoformat() if isinstance(v, datetime) else v
    return out


def paginate(db, q, page=1, per=50, fn=ser, max_per=200):
    per, page = max(1, min(per, max_per)), max(1, page)
    total = db.scalar(select(func.count()).select_from(q.order_by(None).subquery()))
    rows = db.scalars(q.limit(per).offset((page - 1) * per)).unique().all()
    return {"items": [fn(r) for r in rows], "total": total, "page": page, "per": per}


def ip_of(request):
    if request is None:
        return ""
    if config.TRUST_PROXY and request.headers.get("x-forwarded-for"):
        return request.headers["x-forwarded-for"].split(",")[0].strip()
    return request.client.host if request.client else "0.0.0.0"


# ---------- tiny cache ----------
_c = {}


def memo(key, ttl, fn):
    v, t = _c.get(key), time.time()
    if v and t - v[0] < ttl:
        return v[1]
    val = fn()
    _c[key] = (t, val)
    return val


def cache_clear():
    _c.clear()


# ---------- settings ----------
DEFAULTS = {
    "general": {"site_name": "Pressloom", "site_url": "", "admin_email": "", "timezone": "UTC", "language": "en",
                "languages": ["en"], "maintenance_mode": False, "registration_open": False},
    "social": {"twitter": "", "facebook": "", "instagram": "", "linkedin": "", "youtube": "",
               "default_share_image": "", "auto_share": False, "share_buttons": True},
    "appearance": {"logo": "", "favicon": "", "colors": {"primary": "#d9724f", "background": "#fdfbf7", "ink": "#2a2622"},
                   "fonts": {"heading": "Playfair Display", "body": "Inter"}, "header_html": "", "footer_html": "",
                   "custom_css": "", "dark_mode": True},
    "seo": {"robots_txt": "User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\n", "title_suffix": "",
            "og_default_image": "", "twitter_handle": "", "sitemap_auto": True},
    "comments": {"enabled": True, "require_approval": True, "blocked_words": [], "email_on_comment": False, "max_links": 2},
    "security": {"max_failed": 5, "lock_minutes": 15, "session_hours": 12, "require_2fa_admin": False},
    "backup": {"auto_daily": True, "retention": 7, "encrypt": True},
    "privacy": {"cookie_banner": True, "banner_text": "We use cookies to improve your experience.", "retention_days": 365},
    "mail": {"smtp_host": "", "smtp_port": 587, "smtp_user": "", "smtp_pass": "", "smtp_from": "", "smtp_tls": True,
             "notify_email": "", "welcome_subject": "Welcome!", "welcome_body": "Thanks for subscribing."},
    "performance": {"page_cache": True, "lazy_images": True, "minify": True, "optimize_images": True},
}
MASK = "********"


def get_group(db, g):
    base = json.loads(json.dumps(DEFAULTS[g]))
    row = db.get(Setting, g)
    if row and row.value:
        base.update(row.value)
    return base


def set_group(db, g, vals):
    from fastapi import HTTPException
    cur = get_group(db, g)
    for k, v in vals.items():
        if k not in DEFAULTS[g]:
            raise HTTPException(422, f"Unknown setting: {k}")
        d = DEFAULTS[g][k]
        if g == "mail" and k == "smtp_pass" and v == MASK:
            continue
        ok = (isinstance(v, bool) if isinstance(d, bool) else isinstance(v, int) and not isinstance(v, bool) if isinstance(d, int)
              else isinstance(v, type(d)))
        if not ok:
            raise HTTPException(422, f"Invalid type for {k}")
        cur[k] = v
    row = db.get(Setting, g)
    if row:
        row.value = cur
    else:
        db.add(Setting(key=g, value=cur))
    cache_clear()
    return cur


# ---------- logging / audit / notifications ----------
def log(level, category, message):
    try:
        with SessionLocal() as s:
            s.add(SystemLog(level=level, category=category, message=str(message)[:4000]))
            s.commit()
    except Exception:
        pass


def audit(db, user, action, entity="", eid=None, detail="", request=None):
    db.add(AuditLog(user_id=user.id if user else None, user_email=user.email if user else "", action=action,
                    entity=entity, entity_id=str(eid or ""), detail=str(detail)[:500], ip=ip_of(request)))


def notify(db, title, body="", link=""):
    db.add(Notification(title=title[:200], body=body[:500], link=link))


# ---------- hooks (used by plugins) ----------
class Hooks:
    def __init__(self):
        self.actions, self.filters = {}, {}

    def on(self, name, fn):
        self.actions.setdefault(name, []).append(fn)

    def add_filter(self, name, fn):
        self.filters.setdefault(name, []).append(fn)

    def emit(self, name, /, **kw):
        for fn in self.actions.get(name, []):
            try:
                fn(**kw)
            except Exception as e:
                log("error", "plugin", f"hook {name}: {e}")

    def apply(self, name, value, /, **kw):
        for fn in self.filters.get(name, []):
            try:
                value = fn(value, **kw)
            except Exception as e:
                log("error", "plugin", f"filter {name}: {e}")
        return value


hooks = Hooks()


# ---------- mail ----------
def send_mail(to, subject, body):
    if config.DEMO:  # the public demo never sends real email
        return False
    with SessionLocal() as db:
        m = get_group(db, "mail")
        if not m["smtp_host"] or not to:
            db.add(EmailLog(to=to or "", subject=subject[:300], status="skipped", error="SMTP not configured"))
            db.commit()
            return False
        try:
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = m["smtp_from"] or m["smtp_user"], to, subject
            msg.set_content(body)
            with smtplib.SMTP(m["smtp_host"], m["smtp_port"], timeout=15) as s:
                if m["smtp_tls"]:
                    s.starttls()
                if m["smtp_user"]:
                    s.login(m["smtp_user"], m["smtp_pass"])
                s.send_message(msg)
            db.add(EmailLog(to=to, subject=subject[:300], status="sent"))
            db.commit()
            return True
        except Exception as e:
            db.add(EmailLog(to=to, subject=subject[:300], status="failed", error=str(e)[:300]))
            db.commit()
            return False


# ---------- webhooks ----------
def _deliver(event, payload, only=None):
    import httpx
    with SessionLocal() as db:
        for w in db.scalars(select(Webhook).where(Webhook.active == True)).all():  # noqa
            if only is not None:
                if w.id != only:
                    continue
            elif event not in (w.events or []) and "*" not in (w.events or []):
                continue
            body = json.dumps({"event": event, "data": payload, "ts": now().isoformat()}, default=str)
            sig = hmac.new((w.secret or "").encode(), body.encode(), hashlib.sha256).hexdigest()
            try:
                r = httpx.post(w.url, content=body, timeout=5,
                               headers={"Content-Type": "application/json", "X-Pressloom-Event": event,
                                        "X-Pressloom-Signature": "sha256=" + sig})
                w.last_status = f"{r.status_code}"
            except Exception as e:
                w.last_status = ("error: " + str(e))[:60]
            db.commit()


def fire(event, payload=None):
    hooks.emit(event, **(payload or {}))
    threading.Thread(target=_deliver, args=(event, payload or {}), daemon=True).start()


def get_or_create_tag(db, name):
    name = name.strip()[:80]
    slug = slugify(name, "tag")
    t = db.scalar(select(Tag).where(Tag.slug == slug))
    if not t:
        t = Tag(name=name, slug=slug)
        db.add(t)
        db.flush()
    return t

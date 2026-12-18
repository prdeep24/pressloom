import base64, hashlib, hmac, os, re, secrets, struct, time
from datetime import datetime, timedelta, timezone
import jwt
from . import config

# ---------- passwords ----------
def hash_pw(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def verify_pw(pw: str, stored: str) -> bool:
    try:
        _, s, h = stored.split("$")
        salt, exp = base64.b64decode(s), base64.b64decode(h)
    except Exception:
        return False
    got = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got, exp)


def pw_problem(pw: str):
    if len(pw or "") < 10:
        return "Password must be at least 10 characters"
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return "Password must contain letters and digits"
    return None


def temp_password() -> str:
    return secrets.token_urlsafe(9) + "a1"


# ---------- tokens / csrf ----------
def make_token(sid: str, uid: int, hours: int) -> str:
    exp = datetime.now(timezone.utc) + timedelta(hours=hours)
    return jwt.encode({"sid": sid, "uid": uid, "exp": exp}, config.SECRET_KEY, algorithm="HS256")


def decode_token(tok: str):
    try:
        return jwt.decode(tok, config.SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def csrf_for(sid: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), ("csrf" + sid).encode(), hashlib.sha256).hexdigest()


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def visitor_id(ip: str) -> str:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return sha256(f"{ip}|{day}|{config.SECRET_KEY}")[:32]


# ---------- TOTP (RFC 6238) ----------
def new_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode()


def totp_code(secret: str, t=None, step=30) -> str:
    key = base64.b32decode(secret)
    counter = int((t or time.time()) // step)
    h = hmac.new(key, struct.pack(">Q", counter), "sha1").digest()
    o = h[-1] & 15
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10**6).zfill(6)


def totp_ok(secret: str, code: str) -> bool:
    code = (code or "").strip()
    return any(hmac.compare_digest(totp_code(secret, time.time() + d * 30), code) for d in (-1, 0, 1))


# ---------- rate limiting (in-process sliding window) ----------
_hits: dict = {}


def rate_ok(key: str, limit: int, window: int) -> bool:
    t = time.time()
    q = [x for x in _hits.get(key, []) if t - x < window]
    if len(q) >= limit:
        _hits[key] = q
        return False
    q.append(t)
    _hits[key] = q
    return True


def rate_reset():
    _hits.clear()


# ---------- permissions ----------
PERMS = [
    "posts.create", "posts.edit_own", "posts.edit_any", "posts.publish", "posts.delete",
    "pages.manage", "media.manage", "taxonomy.manage", "menus.manage", "comments.moderate",
    "users.view", "users.create", "users.edit", "users.delete", "roles.manage",
    "contact.view", "seo.manage", "analytics.view", "settings.manage", "appearance.manage",
    "plugins.manage", "api.manage", "security.manage", "backups.manage", "backups.restore",
    "logs.view", "workflow.approve", "newsletter.manage", "privacy.manage", "cache.manage",
    "content.import_export", "content_types.manage",
]
_ALL = set(PERMS)
# Special marker (not a normal permission): a role holding it can read what its other
# permissions allow, but every write request is rejected. See deps.current_user.
READONLY = "readonly"
DEFAULT_ROLES = {
    "super_admin": ("Super Admin", {"*"}),
    "administrator": ("Administrator", _ALL - {"backups.restore"}),
    "editor": ("Editor", {"posts.create", "posts.edit_own", "posts.edit_any", "posts.publish", "posts.delete",
                          "pages.manage", "media.manage", "taxonomy.manage", "menus.manage", "comments.moderate",
                          "workflow.approve", "analytics.view", "contact.view", "content.import_export"}),
    "author": ("Author", {"posts.create", "posts.edit_own", "media.manage"}),
    "contributor": ("Contributor", {"posts.create", "posts.edit_own"}),
    "seo_manager": ("SEO Manager", {"seo.manage", "analytics.view", "taxonomy.manage"}),
    "moderator": ("Moderator", {"comments.moderate", "contact.view"}),
    # Public demo account: can browse content, SEO, analytics and appearance, nothing else.
    # Deliberately excludes users, comments, contact messages, subscribers, logs, security,
    # backups, API keys and settings so no visitor data or secrets are visible.
    # Shared account of the public demo instance (DEMO_MODE=1): full content workflow, nothing sensitive.
    "demo": ("Demo Visitor", {"demo", "posts.create", "posts.edit_own", "posts.edit_any", "posts.publish", "posts.delete", "pages.manage",
                              "media.manage", "taxonomy.manage", "menus.manage", "comments.moderate", "workflow.approve", "seo.manage",
                              "analytics.view", "content_types.manage"}),
    "viewer": ("Demo Viewer (read-only)", {"readonly", "posts.create", "posts.edit_own", "posts.edit_any", "pages.manage",
                                           "media.manage", "taxonomy.manage", "menus.manage", "seo.manage", "analytics.view",
                                           "appearance.manage", "content_types.manage"}),
}

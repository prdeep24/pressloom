import base64, hashlib, json, os, shutil, socket, sqlite3, ssl, subprocess, tempfile, time, zipfile
from datetime import timedelta
from pathlib import Path
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select, func, update, delete
from .. import config
from ..db import get_db, engine, IS_SQLITE, SessionLocal
from ..deps import require, require_any, current_user, has
from ..models import *  # noqa
from ..security import sha256, hash_pw
from ..util import (audit, paginate, ser, get_group, set_group, DEFAULTS, MASK, cache_clear, log, fire, hooks)
from .common import crud
import secrets as _s

router = APIRouter(prefix="/api", tags=["system"])
START = time.time()
JOBS = {}

# ================= settings =================
GROUP_PERM = {"appearance": "appearance.manage", "seo": "seo.manage", "security": "security.manage",
              "backup": "backups.manage", "privacy": "privacy.manage", "comments": "comments.moderate",
              "performance": "cache.manage", "social": "settings.manage", "general": "settings.manage", "mail": "settings.manage"}


def _mask(g, d):
    if g == "mail" and d.get("smtp_pass"):
        d["smtp_pass"] = MASK
    return d


@router.get("/settings/{group}")
def get_settings(group: str, db=Depends(get_db), u=Depends(current_user)):
    if group not in DEFAULTS:
        raise HTTPException(404, "Unknown settings group")
    if not has(db, u, GROUP_PERM[group]):
        raise HTTPException(403, "Missing permission: " + GROUP_PERM[group])
    return _mask(group, get_group(db, group))


@router.put("/settings/{group}")
def put_settings(group: str, request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(current_user)):
    if group not in DEFAULTS:
        raise HTTPException(404, "Unknown settings group")
    if not has(db, u, GROUP_PERM[group]):
        raise HTTPException(403, "Missing permission: " + GROUP_PERM[group])
    cur = set_group(db, group, body)
    audit(db, u, "settings.update", "Settings", group, ",".join(body), request)
    db.commit()
    return _mask(group, cur)


# ================= cache =================
@router.post("/system/cache/clear")
def clear_cache(request: Request, db=Depends(get_db), u=Depends(require("cache.manage"))):
    cache_clear()
    audit(db, u, "cache.clear", "Cache", "", "", request)
    db.commit()
    return {"ok": True}


# ================= security centre =================
@router.get("/security/login-history")
def login_history(failed: bool = False, page: int = 1, per: int = 50, db=Depends(get_db), u=Depends(require("security.manage"))):
    s = select(LoginEvent).order_by(LoginEvent.id.desc())
    if failed:
        s = s.where(LoginEvent.success == False)  # noqa
    return paginate(db, s, page, per)


@router.get("/security/sessions")
def all_sessions(db=Depends(get_db), u=Depends(require("security.manage"))):
    rows = db.execute(select(Session, User.email).join(User, User.id == Session.user_id)
                      .where(Session.revoked == False, Session.expires_at > now()).order_by(Session.last_seen.desc())).all()  # noqa
    return [{**ser(s), "email": e} for s, e in rows]


@router.delete("/security/sessions/{sid}")
def revoke_session(sid: str, request: Request, db=Depends(get_db), u=Depends(require("security.manage"))):
    s = db.get(Session, sid)
    if not s:
        raise HTTPException(404, "Session not found")
    s.revoked = True
    audit(db, u, "security.revoke_session", "Session", sid, "", request)
    db.commit()
    return {"ok": True}


@router.post("/security/force-logout-all")
def force_logout(request: Request, keep_me: bool = True, db=Depends(get_db), u=Depends(require("security.manage"))):
    q = update(Session).where(Session.revoked == False)  # noqa
    if keep_me:
        q = q.where(Session.id != request.state.sid)
    n = db.execute(q.values(revoked=True)).rowcount
    audit(db, u, "security.force_logout_all", "Session", "", f"{n} sessions", request)
    db.commit()
    return {"revoked": n}


def _ip_pre(db, d, o):
    import ipaddress
    if "ip" in d:
        try:
            ipaddress.ip_network(str(d["ip"]).strip(), strict=False)
        except ValueError:
            raise HTTPException(422, "Enter a valid IP address or CIDR range")
        d["ip"] = str(d["ip"]).strip()
    if d.get("kind", "block") not in ("block", "allow"):
        raise HTTPException(422, "kind must be block or allow")


ip_router = crud(IPRule, "/api/security/ip-rules", "security.manage", ("ip", "kind", "note"), search=("ip",), pre=_ip_pre, name="IPRule")


@router.get("/security/audit")
def audit_trail(q: str = "", action: str = "", page: int = 1, per: int = 50, db=Depends(get_db), u=Depends(require("logs.view"))):
    s = select(AuditLog).order_by(AuditLog.id.desc())
    if action:
        s = s.where(AuditLog.action.like(action + "%"))
    if q:
        s = s.where(AuditLog.user_email.ilike(f"%{q}%") | AuditLog.detail.ilike(f"%{q}%"))
    return paginate(db, s, page, per)


@router.post("/security/scan")
def scan(db=Depends(get_db), u=Depends(require("security.manage"))):
    f = []
    add = lambda sev, msg: f.append({"severity": sev, "message": msg})
    if config.SECRET_KEY == "dev-insecure-change-me":
        add("high", "SECRET_KEY is the default value")
    if config.ENV != "production":
        add("medium", "ENV is not set to production (API docs are exposed)")
    if not config.COOKIE_SECURE:
        add("medium", "Cookies are not marked Secure (set COOKIE_SECURE=1 behind HTTPS)")
    if not get_group(db, "general")["site_url"].startswith("https://"):
        add("medium", "Site URL is not https")
    admins = db.scalars(select(User).where(User.role.in_(["super_admin", "administrator"]), User.status == "active")).all()
    no2fa = [a.email for a in admins if not a.totp_enabled]
    if no2fa:
        add("medium", f"{len(no2fa)} admin account(s) without two-factor auth")
    last = db.scalar(select(func.max(Backup.created_at)))
    if not last or last < now() - timedelta(days=2):
        add("high", "No backup in the last 48 hours")
    if not db.scalar(select(func.count()).select_from(IPRule)):
        add("low", "No IP rules configured (optional)")
    if db.scalar(select(func.count()).select_from(Session).where(Session.revoked == False, Session.expires_at > now()) ) > 50:  # noqa
        add("low", "Many active sessions")
    return {"findings": f, "ok": not any(x["severity"] == "high" for x in f)}


# ================= backups =================
def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256((config.SECRET_KEY + "|backup").encode()).digest()))


def make_backup(db, kind="manual"):
    cfg = get_group(db, "backup")
    name = f"backup-{now().strftime('%Y%m%d-%H%M%S-%f')}.zip"
    tmp = config.BACKUPS / (name + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        if IS_SQLITE:
            src = engine.url.database
            with tempfile.TemporaryDirectory() as td:
                dst = Path(td) / "db.sqlite3"
                a, b = sqlite3.connect(src), sqlite3.connect(dst)
                a.backup(b)
                a.close(); b.close()
                z.write(dst, "database.sqlite3")
        else:
            try:
                out = subprocess.run(["pg_dump", "--no-owner", config.DATABASE_URL.replace("+psycopg", "")],
                                     capture_output=True, check=True, timeout=300).stdout
            except Exception as e:
                tmp.unlink(missing_ok=True)
                raise HTTPException(500, f"pg_dump failed: {e}")
            z.writestr("database.sql", out)
        for f in config.UPLOADS.rglob("*"):
            if f.is_file():
                z.write(f, "uploads/" + f.relative_to(config.UPLOADS).as_posix())
        z.writestr("manifest.json", json.dumps({"created": now().isoformat(), "engine": "sqlite" if IS_SQLITE else "postgres", "app": config.APP_NAME}))
    data = tmp.read_bytes()
    tmp.unlink()
    enc = bool(cfg["encrypt"])
    if enc:
        data, name = _fernet().encrypt(data), name + ".enc"
    (config.BACKUPS / name).write_bytes(data)
    b = Backup(filename=name, size=len(data), kind=kind, encrypted=enc, sha256=hashlib.sha256(data).hexdigest())
    db.add(b)
    db.flush()
    keep = max(1, int(cfg["retention"]))
    for old in db.scalars(select(Backup).order_by(Backup.id.desc()).offset(keep)).all():
        (config.BACKUPS / old.filename).unlink(missing_ok=True)
        db.delete(old)
    db.commit()
    return b


def _open_backup(b):
    p = config.BACKUPS / b.filename
    if not p.exists():
        raise HTTPException(410, "Backup file is missing on disk")
    data = p.read_bytes()
    if hashlib.sha256(data).hexdigest() != b.sha256:
        raise HTTPException(409, "Backup checksum mismatch: the file was modified or corrupted")
    if b.encrypted:
        try:
            data = _fernet().decrypt(data)
        except Exception:
            raise HTTPException(409, "Cannot decrypt backup (was SECRET_KEY changed?)")
    return data


@router.get("/backups")
def list_backups(db=Depends(get_db), u=Depends(require("backups.manage"))):
    return [ser(b) for b in db.scalars(select(Backup).order_by(Backup.id.desc())).all()]


@router.post("/backups", status_code=201)
def create_backup(request: Request, db=Depends(get_db), u=Depends(require("backups.manage"))):
    b = make_backup(db, "manual")
    audit(db, u, "backup.create", "Backup", b.id, b.filename, request)
    db.commit()
    fire("backup.created", {"id": b.id})
    return ser(b)


@router.get("/backups/{bid}/download")
def download_backup(bid: int, request: Request, db=Depends(get_db), u=Depends(require("backups.manage"))):
    b = db.get(Backup, bid)
    if not b or not (config.BACKUPS / b.filename).exists():
        raise HTTPException(404, "Backup not found")
    audit(db, u, "backup.download", "Backup", bid, "", request)
    db.commit()
    return FileResponse(config.BACKUPS / b.filename, filename=b.filename, media_type="application/octet-stream")


@router.post("/backups/{bid}/test")
def test_backup(bid: int, db=Depends(get_db), u=Depends(require("backups.manage"))):
    b = db.get(Backup, bid)
    if not b:
        raise HTTPException(404, "Backup not found")
    data = _open_backup(b)
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / "b.zip"
        zp.write_bytes(data)
        with zipfile.ZipFile(zp) as z:
            if z.testzip():
                raise HTTPException(409, "Archive is corrupted")
            names = z.namelist()
            report = {"files": len(names), "uploads": sum(n.startswith("uploads/") for n in names), "database": None}
            if "database.sqlite3" in names:
                z.extract("database.sqlite3", td)
                c = sqlite3.connect(Path(td) / "database.sqlite3")
                ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                tables = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                users = c.execute("SELECT count(*) FROM users").fetchone()[0]
                c.close()
                report["database"] = {"integrity": ok, "tables": tables, "users": users}
                if ok != "ok":
                    raise HTTPException(409, "Database inside the backup failed its integrity check")
            elif "database.sql" in names:
                report["database"] = {"sql_bytes": z.getinfo("database.sql").file_size}
    return {"ok": True, **report}


@router.post("/backups/{bid}/restore")
def restore_backup(bid: int, request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(require("backups.restore"))):
    if body.get("confirm") != "RESTORE":
        raise HTTPException(422, 'Send {"confirm": "RESTORE"} to proceed')
    if not IS_SQLITE:
        raise HTTPException(501, "Automatic restore supports SQLite only. For PostgreSQL download the backup and use psql.")
    b = db.get(Backup, bid)
    if not b:
        raise HTTPException(404, "Backup not found")
    data = _open_backup(b)
    make_backup(db, "pre-restore")
    audit(db, u, "backup.restore", "Backup", bid, b.filename, request)
    db.commit()
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / "b.zip"
        zp.write_bytes(data)
        with zipfile.ZipFile(zp) as z:
            z.extract("database.sqlite3", td)
            c = sqlite3.connect(Path(td) / "database.sqlite3")
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise HTTPException(409, "Backup database is corrupted; nothing was changed")
            c.close()
            live = engine.url.database
            engine.dispose()
            for suffix in ("-wal", "-shm"):
                Path(live + suffix).unlink(missing_ok=True)
            shutil.copyfile(Path(td) / "database.sqlite3", live)
            for n in z.namelist():
                if n.startswith("uploads/") and not n.endswith("/"):
                    rel = Path(n[len("uploads/"):])
                    if ".." in rel.parts:
                        continue
                    dst = config.UPLOADS / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(z.read(n))
    cache_clear()
    log("warn", "backup", f"Restored backup {b.filename}")
    return {"ok": True, "message": "Restored. You may need to sign in again."}


@router.delete("/backups/{bid}")
def delete_backup(bid: int, request: Request, db=Depends(get_db), u=Depends(require("backups.manage"))):
    b = db.get(Backup, bid)
    if not b:
        raise HTTPException(404, "Backup not found")
    (config.BACKUPS / b.filename).unlink(missing_ok=True)
    db.delete(b)
    audit(db, u, "backup.delete", "Backup", bid, "", request)
    db.commit()
    return {"ok": True}


# ================= health & logs =================
def _mem():
    try:
        m = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
        total, avail = m["MemTotal"] * 1024, m["MemAvailable"] * 1024
        return {"total": total, "used": total - avail, "percent": round(100 * (total - avail) / total, 1)}
    except Exception:
        return None


def _ssl_days(host):
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=4) as s, ctx.wrap_socket(s, server_hostname=host) as ss:
            return int((ssl.cert_time_to_seconds(ss.getpeercert()["notAfter"]) - time.time()) // 86400)
    except Exception:
        return None


@router.get("/system/health")
def health(db=Depends(get_db), u=Depends(require("logs.view"))):
    t0 = time.time()
    db.execute(select(1))
    du = shutil.disk_usage(config.DATA)
    try:
        load = os.getloadavg()
    except OSError:
        load = None
    site = get_group(db, "general")["site_url"]
    host = site.split("//")[-1].split("/")[0] if site.startswith("https://") else None
    from ..util import memo
    since = now() - timedelta(hours=24)
    em = dict(db.execute(select(EmailLog.status, func.count()).where(EmailLog.ts >= now() - timedelta(days=7)).group_by(EmailLog.status)).all())
    return {"app_uptime_seconds": int(time.time() - START),
            "cpu": {"cores": os.cpu_count(), "load_avg": load},
            "memory": _mem(),
            "disk": {"total": du.total, "used": du.used, "percent": round(100 * du.used / du.total, 1)},
            "database": {"ok": True, "engine": "sqlite" if IS_SQLITE else "postgres", "latency_ms": round((time.time() - t0) * 1000, 1)},
            "errors_24h": db.scalar(select(func.count()).select_from(SystemLog).where(SystemLog.level == "error", SystemLog.ts >= since)),
            "cron": JOBS,
            "email_7d": em,
            "ssl_days_left": memo("ssl:" + host, 3600, lambda: _ssl_days(host)) if host else None,
            "last_backup": db.scalar(select(func.max(Backup.created_at))).isoformat() if db.scalar(select(func.max(Backup.created_at))) else None,
            "api": {"keys_active": db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.revoked == False)),  # noqa
                    "webhooks_active": db.scalar(select(func.count()).select_from(Webhook).where(Webhook.active == True))}}  # noqa


@router.get("/system/logs")
def logs(level: str = "", category: str = "", q: str = "", page: int = 1, per: int = 50, db=Depends(get_db), u=Depends(require("logs.view"))):
    s = select(SystemLog).order_by(SystemLog.id.desc())
    if level:
        s = s.where(SystemLog.level == level)
    if category:
        s = s.where(SystemLog.category == category)
    if q:
        s = s.where(SystemLog.message.ilike(f"%{q}%"))
    return paginate(db, s, page, per)


@router.delete("/system/logs")
def clear_logs(request: Request, db=Depends(get_db), u=Depends(require("logs.view", "settings.manage"))):
    n = db.execute(delete(SystemLog)).rowcount
    audit(db, u, "logs.clear", "SystemLog", "", f"{n} rows", request)
    db.commit()
    return {"deleted": n}


@router.get("/system/emails")
def email_log(page: int = 1, per: int = 30, db=Depends(get_db), u=Depends(require("logs.view"))):
    return paginate(db, select(EmailLog).order_by(EmailLog.id.desc()), page, per)


# ================= plugins =================
def scan_plugins(db):
    found = []
    for d in sorted(config.PLUGINS.glob("*/plugin.json")):
        try:
            m = json.loads(d.read_text())
            slug = d.parent.name
            p = db.scalar(select(Plugin).where(Plugin.slug == slug))
            if not p:
                p = Plugin(slug=slug, name=m.get("name", slug), version=m.get("version", "1.0"), description=m.get("description", ""))
                db.add(p)
            else:
                p.name, p.version, p.description = m.get("name", slug), m.get("version", "1.0"), m.get("description", "")
            found.append(slug)
        except Exception as e:
            log("error", "plugin", f"Bad manifest {d}: {e}")
    db.commit()
    return found


def load_plugin(slug):
    import importlib
    mod = importlib.import_module(f"plugins.{slug}.plugin")
    importlib.reload(mod)
    mod.register(hooks)


@router.get("/plugins")
def list_plugins(db=Depends(get_db), u=Depends(require("plugins.manage"))):
    scan_plugins(db)
    return [ser(p) for p in db.scalars(select(Plugin).order_by(Plugin.name)).all()]


@router.post("/plugins/{slug}/{action}")
def toggle_plugin(slug: str, action: str, request: Request, db=Depends(get_db), u=Depends(require("plugins.manage"))):
    p = db.scalar(select(Plugin).where(Plugin.slug == slug))
    if not p or action not in ("activate", "deactivate"):
        raise HTTPException(404, "Plugin not found")
    if action == "activate":
        try:
            load_plugin(slug)
        except Exception as e:
            log("error", "plugin", f"{slug}: {e}")
            raise HTTPException(400, f"Plugin failed to load: {e}")
        p.active = True
    else:
        p.active = False
        hooks.actions.clear(); hooks.filters.clear()
        for other in db.scalars(select(Plugin).where(Plugin.active == True, Plugin.slug != slug)).all():  # noqa
            try: load_plugin(other.slug)
            except Exception: pass
    audit(db, u, f"plugin.{action}", "Plugin", slug, "", request)
    db.commit()
    cache_clear()
    return ser(p)


# ================= API keys & webhooks =================
@router.get("/api-keys")
def keys(db=Depends(get_db), u=Depends(require("api.manage"))):
    return [ser(k) for k in db.scalars(select(ApiKey).order_by(ApiKey.id.desc())).all()]


@router.post("/api-keys", status_code=201)
def new_key(body: dict, request: Request, db=Depends(get_db), u=Depends(require("api.manage"))):
    raw = "pl_" + _s.token_urlsafe(32)
    k = ApiKey(name=str(body.get("name") or "API key")[:100], prefix=raw[:10], key_hash=sha256(raw))
    db.add(k)
    audit(db, u, "apikey.create", "ApiKey", "", k.name, request)
    db.commit()
    return {**ser(k), "key": raw, "note": "Copy this key now; it will not be shown again."}


@router.delete("/api-keys/{kid}")
def revoke_key(kid: int, request: Request, db=Depends(get_db), u=Depends(require("api.manage"))):
    k = db.get(ApiKey, kid)
    if not k:
        raise HTTPException(404, "Key not found")
    k.revoked = True
    audit(db, u, "apikey.revoke", "ApiKey", kid, "", request)
    db.commit()
    return {"ok": True}


EVENTS = ["post.published", "page.published", "comment.created", "contact.created", "user.created", "backup.created"]


def _wh_pre(db, d, o):
    if "url" in d and not str(d["url"]).startswith(("https://", "http://")):
        raise HTTPException(422, "Webhook URL must start with http(s)://")
    if "events" in d:
        d["events"] = [e for e in d["events"] if e in EVENTS or e == "*"]
    if o is None:
        d["secret"] = _s.token_hex(16)


webhooks_router = crud(Webhook, "/api/webhooks", "api.manage", ("url", "events", "active"), pre=_wh_pre, name="Webhook")


@router.post("/webhooks/{wid}/test")
def test_webhook(wid: int, db=Depends(get_db), u=Depends(require("api.manage"))):
    from ..util import _deliver
    w = db.get(Webhook, wid)
    if not w:
        raise HTTPException(404, "Webhook not found")
    _deliver("test", {"test": True}, only=wid)
    db.refresh(w)
    return {"last_status": w.last_status}


@router.get("/webhook-events")
def webhook_events(u=Depends(current_user)):
    return EVENTS


@router.get("/webhooks/{wid}/secret")
def webhook_secret(wid: int, db=Depends(get_db), u=Depends(require("api.manage"))):
    w = db.get(Webhook, wid)
    if not w:
        raise HTTPException(404, "Webhook not found")
    return {"secret": w.secret}

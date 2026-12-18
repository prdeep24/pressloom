import asyncio, time
from datetime import timedelta
from sqlalchemy import select, delete, func
from . import config
from .db import SessionLocal
from .models import *  # noqa
from .util import get_group, fire, notify, log, cache_clear

JOBS = {}


def _rec(name, status="ok", detail=""):
    JOBS[name] = {"last_run": now().isoformat(), "status": status, "detail": detail}


def publish_due(db):
    due = db.scalars(select(Content).where(Content.status == "scheduled", Content.publish_at <= now())).unique().all()
    for c in due:
        c.status, c.published_at, c.publish_at = "published", c.publish_at, None
        notify(db, f"Scheduled {c.kind} published", c.title)
    db.commit()
    for c in due:
        fire("post.published" if c.kind == "post" else "page.published", {"id": c.id, "title": c.title, "slug": c.slug})
    if due:
        cache_clear()
    return len(due)


def auto_backup(db):
    from .routers.system import make_backup
    if config.DEMO:
        return 0
    cfg = get_group(db, "backup")
    last = db.scalar(select(func.max(Backup.created_at)))
    if cfg["auto_daily"] and (not last or last < now() - timedelta(hours=24)):
        make_backup(db, "auto")
        return 1
    return 0


def retention(db):
    days = get_group(db, "privacy")["retention_days"]
    n = db.execute(delete(PageView).where(PageView.ts < now() - timedelta(days=days))).rowcount
    n += db.execute(delete(LoginEvent).where(LoginEvent.ts < now() - timedelta(days=180))).rowcount
    n += db.execute(delete(SystemLog).where(SystemLog.ts < now() - timedelta(days=90))).rowcount
    n += db.execute(delete(Notification).where(Notification.is_read == True, Notification.created_at < now() - timedelta(days=90))).rowcount  # noqa
    db.execute(delete(Session).where(Session.expires_at < now() - timedelta(days=7)))
    db.commit()
    return n


def run_jobs(force_retention=False):
    from .routers import system
    with SessionLocal() as db:
        for name, fn in (("publish_scheduled", publish_due), ("auto_backup", auto_backup)):
            try:
                _rec(name, "ok", f"{fn(db)} item(s)")
            except Exception as e:
                db.rollback()
                _rec(name, "error", str(e)[:200])
                log("error", "cron", f"{name}: {e}")
        last = JOBS.get("retention", {}).get("last_run")
        if force_retention or not last or last < (now() - timedelta(hours=24)).isoformat():
            try:
                _rec("retention", "ok", f"{retention(db)} row(s) purged")
            except Exception as e:
                db.rollback()
                _rec("retention", "error", str(e)[:200])
    system.JOBS.update(JOBS)


async def scheduler():
    while True:
        await asyncio.to_thread(run_jobs)
        await asyncio.sleep(30)

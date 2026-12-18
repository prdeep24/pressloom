import re
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from ..db import get_db
from ..deps import require
from ..models import *  # noqa
from ..util import ser, get_group, memo
from .common import crud

router = APIRouter(prefix="/api/seo", tags=["seo"])


def _public_host(url):
    """SSRF guard: only probe URLs that resolve to public addresses."""
    import ipaddress, socket
    from urllib.parse import urlparse
    try:
        host = urlparse(url).hostname
        return all(ipaddress.ip_address(i[4][0]).is_global for i in socket.getaddrinfo(host, None))
    except Exception:
        return False


def _redirect_pre(db, d, o):
    if "from_path" in d:
        d["from_path"] = "/" + str(d["from_path"]).strip().lstrip("/")
        if d["from_path"].startswith(("/api", "/admin")):
            raise HTTPException(422, "Cannot redirect /api or /admin paths")
    if "to_path" in d:
        t = str(d["to_path"]).strip()
        if t.lower().startswith(("javascript:", "data:")):
            raise HTTPException(422, "Unsafe redirect target")
        d["to_path"] = t
        if d.get("from_path", o.from_path if o else None) == t:
            raise HTTPException(422, "Redirect points to itself")
    if "code" in d and d["code"] not in (301, 302):
        raise HTTPException(422, "Code must be 301 or 302")


redirects_router = crud(Redirect, "/api/redirects", "seo.manage", ("from_path", "to_path", "code"),
                        search=("from_path", "to_path"), pre=_redirect_pre, name="Redirect")


@router.post("/preview")
def preview(body: dict, db=Depends(get_db), u=Depends(require("seo.manage"))):
    site = get_group(db, "general")
    suffix = get_group(db, "seo")["title_suffix"]
    title = (body.get("meta_title") or body.get("title") or "").strip()
    desc = (body.get("meta_desc") or body.get("excerpt") or "").strip()
    slug, kw = body.get("slug", ""), (body.get("focus_kw") or "").strip().lower()
    full_title = f"{title}{suffix}"
    checks = [
        ("Title length (30-60 chars)", 30 <= len(full_title) <= 60),
        ("Description length (70-160 chars)", 70 <= len(desc) <= 160),
        ("URL is short and clean", bool(slug) and len(slug) <= 75 and re.fullmatch(r"[\w-]+", slug) is not None),
    ]
    if kw:
        checks += [("Focus keyword in title", kw in title.lower()), ("Focus keyword in description", kw in desc.lower()),
                   ("Focus keyword in URL", kw.replace(" ", "-") in slug)]
    return {"google": {"title": full_title[:60], "url": f"{site['site_url'].rstrip('/')}/{slug}", "description": desc[:160]},
            "checks": [{"label": l, "ok": ok} for l, ok in checks], "score": round(100 * sum(ok for _, ok in checks) / len(checks))}


@router.post("/broken-links")
def broken_links(db=Depends(get_db), u=Depends(require("seo.manage"))):
    import httpx
    slugs = {c.slug for c in db.scalars(select(Content).where(Content.status == "published")).unique().all()}
    reds = {r.from_path for r in db.scalars(select(Redirect)).all()}
    media = {m.url for m in db.scalars(select(Media)).all()}
    found, checked_ext = [], 0
    for c in db.scalars(select(Content).where(Content.status == "published")).unique().all():
        urls = {a or b for a, b in re.findall(r"""(?:href|src)=["']([^"']+)["']|\]\(([^)\s]+)\)""", c.content)}
        for url in urls:
            if url.startswith(("#", "mailto:", "tel:")):
                continue
            if url.startswith("/"):
                p = url.split("?")[0].split("#")[0]
                if p in reds or p in media or p.strip("/") in slugs or p in ("/", ""):
                    continue
                found.append({"content_id": c.id, "title": c.title, "url": url, "problem": "internal page not found"})
            elif url.startswith(("http://", "https://")) and checked_ext < 40 and _public_host(url):
                checked_ext += 1
                try:
                    r = httpx.head(url, timeout=5, follow_redirects=True)
                    if r.status_code >= 400:
                        found.append({"content_id": c.id, "title": c.title, "url": url, "problem": f"HTTP {r.status_code}"})
                except Exception:
                    found.append({"content_id": c.id, "title": c.title, "url": url, "problem": "unreachable"})
    return {"broken": found, "external_checked": checked_ext}


# ---------- analytics ----------
analytics = APIRouter(prefix="/api/analytics", tags=["analytics"])


@analytics.get("/summary")
def summary(days: int = 30, db=Depends(get_db), u=Depends(require("analytics.view"))):
    days = max(1, min(days, 365))
    since = now() - timedelta(days=days)
    q = lambda *cols: select(*cols).where(PageView.ts >= since)
    day = func.date(PageView.ts)
    series = db.execute(q(day, func.count(), func.count(func.distinct(PageView.visitor))).group_by(day).order_by(day)).all()
    top = db.execute(q(PageView.path, func.count().label("n")).group_by(PageView.path).order_by(func.count().desc()).limit(10)).all()
    refs = db.execute(q(PageView.referrer, func.count().label("n")).where(PageView.referrer != "")
                      .group_by(PageView.referrer).order_by(func.count().desc()).limit(10)).all()
    live = db.scalar(select(func.count(func.distinct(PageView.visitor))).where(PageView.ts >= now() - timedelta(minutes=5)))
    return {"days": days,
            "page_views": db.scalar(q(func.count())), "visitors": db.scalar(q(func.count(func.distinct(PageView.visitor)))),
            "live_visitors": live,
            "series": [{"date": str(d), "views": v, "visitors": vs} for d, v, vs in series],
            "popular_pages": [{"path": p, "views": n} for p, n in top],
            "referrers": [{"referrer": r, "views": n} for r, n in refs]}


@analytics.get("/dashboard")
def dash(db=Depends(get_db), u=Depends(require("posts.create"))):
    cnt = lambda kind, st=None: db.scalar(select(func.count()).select_from(Content).where(
        Content.kind == kind, Content.status == st if st else Content.status != "trash"))
    return {"total_posts": cnt("post"), "published_posts": cnt("post", "published"), "total_pages": cnt("page"),
            "total_users": db.scalar(select(func.count()).select_from(User)),
            "pending_comments": db.scalar(select(func.count()).select_from(Comment).where(Comment.status == "pending")),
            "in_review": cnt("post", "review"), "scheduled": cnt("post", "scheduled"),
            "unread_contacts": db.scalar(select(func.count()).select_from(Contact).where(Contact.is_read == False)),  # noqa
            "views_7d": db.scalar(select(func.count()).select_from(PageView).where(PageView.ts >= now() - timedelta(days=7)))}

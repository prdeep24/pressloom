import asyncio, html as _html, json, logging, re, secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, func
from . import config, jobs
from .db import SessionLocal, Base, engine
from .models import *  # noqa
from .security import DEFAULT_ROLES, hash_pw, verify_pw
from .util import memo, log, cache_clear
from .routers import auth, users, content, media, engage, seo, system, public

logging.basicConfig(level=logging.INFO)
STATIC = config.BASE / "static"


def bootstrap():
    with SessionLocal() as db:
        for key, (label, perms) in DEFAULT_ROLES.items():
            if not db.get(Role, key):
                db.add(Role(key=key, label=label, perms=sorted(perms), builtin=True))
        db.commit()
        if not db.scalar(select(func.count()).select_from(User)):
            pw = config.ADMIN_PASSWORD or secrets.token_urlsafe(12) + "a1"
            db.add(User(email=config.ADMIN_EMAIL.lower(), name="Admin", role="super_admin", password_hash=hash_pw(pw)))
            db.commit()
            if not config.ADMIN_PASSWORD:
                print(f"\n=== First run: admin account {config.ADMIN_EMAIL} / password {pw}  (change it after login) ===\n")
        if config.DEMO and config.DEMO_PASSWORD:   # the environment is the source of truth for the shared demo login
            du = db.scalar(select(User).where(User.email == config.DEMO_EMAIL.lower()))
            if not du:
                db.add(User(email=config.DEMO_EMAIL.lower(), name="Demo Visitor", role=config.DEMO_ROLE, password_hash=hash_pw(config.DEMO_PASSWORD)))
            else:
                du.role, du.status = config.DEMO_ROLE, "active"
                if not verify_pw(config.DEMO_PASSWORD, du.password_hash):
                    du.password_hash = hash_pw(config.DEMO_PASSWORD)
            db.commit()
        cache_clear()
        for p in db.scalars(select(Plugin).where(Plugin.active == True)).all():  # noqa
            try:
                system.load_plugin(p.slug)
            except Exception as e:
                log("error", "plugin", f"{p.slug}: {e}")


@asynccontextmanager
async def lifespan(app):
    bootstrap()
    task = asyncio.create_task(jobs.scheduler()) if config.SCHEDULER else None
    yield
    if task:
        task.cancel()


prod = config.ENV == "production"
app = FastAPI(title=config.APP_NAME, lifespan=lifespan, docs_url=None if prod else "/api/docs",
              redoc_url=None, openapi_url=None if prod else "/api/openapi.json")

for r in (auth.router, users.router, content.posts_router, content.pages_router, content.categories_router, content.tags_router,
          content.ctypes_router, content.menus_router, content.io_router, media.router, engage.router, seo.router,
          seo.redirects_router, seo.analytics, system.router, system.ip_router, system.webhooks_router,
          public.router, public.v1, public.root):
    app.include_router(r)

ADMIN_CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
             "img-src 'self' data: https:; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
SITE_CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src 'self' data: https:; script-src 'self' 'unsafe-inline'; frame-ancestors 'self'; base-uri 'self'")


def _tags(d):
    s, e = d["seo"], lambda v: _html.escape(str(v), quote=True)
    t = [f'<meta name="description" content="{e(s["description"])}">', f'<link rel="canonical" href="{e(s["canonical"])}">', f'<meta name="robots" content="{e(s["robots"])}">']
    t += [f'<meta property="{k}" content="{e(v)}">' for k, v in s["og"].items() if v]
    t += [f'<meta name="{k}" content="{e(v)}">' for k, v in s["twitter"].items() if v]
    t.append('<script type="application/ld+json">' + json.dumps(d["jsonld"]).replace("</", "<\\/") + "</script>")
    return "\n".join(t)


def render_slug(slug):
    """Server-render /<slug> so search engines see title, meta tags and JSON-LD."""
    if not slug or "/" in slug:
        return None
    from sqlalchemy import or_
    with SessionLocal() as db:
        c = db.scalar(select(Content).where(public.visible("post") | public.visible("page"), Content.slug == slug))
        if not c:
            return None
        d = public.detail(db, c)
    title = _html.escape(d["seo"]["title"])
    if c.kind == "post":
        page = (STATIC / "site" / "index.html").read_text(encoding="utf-8")
        page = re.sub(r"<title>.*?</title>", lambda m: f"<title>{title}</title>", page, count=1, flags=re.S)
        return HTMLResponse(page.replace("</head>", _tags(d) + "\n</head>", 1))
    body = "".join(f"<p>{_html.escape(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n{2,}", c.content) if p.strip())
    return HTMLResponse(f'<!DOCTYPE html><html lang="{_html.escape(c.lang)}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        f"<title>{title}</title>{_tags(d)}<style>body{{font:18px/1.7 Georgia,serif;max-width:720px;margin:3rem auto;padding:0 1rem;color:#2a2622;background:#fdfbf7}}a{{color:#d9724f}}</style></head>"
                        f'<body><p><a href="/">← Home</a></p><h1>{_html.escape(c.title)}</h1>{body}</body></html>')


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if request.method == "GET" and not path.startswith(("/api", "/admin", "/uploads")):
        def lookup():
            with SessionLocal() as db:
                return {r.from_path: (r.to_path, r.code) for r in db.scalars(select(Redirect)).all()}
        hit = memo("redirects", 30, lookup).get(path)
        if hit:
            with SessionLocal() as db:
                r = db.scalar(select(Redirect).where(Redirect.from_path == path))
                if r:
                    r.hits += 1
                    db.commit()
            return RedirectResponse(hit[0], status_code=hit[1])
    try:
        resp = await call_next(request)
    except Exception as e:
        log("error", "app", f"{request.method} {path}: {e!r}")
        resp = JSONResponse({"detail": "Internal server error"}, status_code=500)
    if resp.status_code == 404 and request.method == "GET" and not path.startswith(("/api", "/admin", "/uploads")):
        alt = render_slug(path.strip("/"))
        if alt:
            resp = alt
    h = resp.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY" if path.startswith("/admin") else "SAMEORIGIN"
    h["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if config.DEMO:
        h["X-Robots-Tag"] = "noindex, nofollow"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if config.COOKIE_SECURE:
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if path.startswith("/admin"):
        h["Content-Security-Policy"] = ADMIN_CSP
    elif path.startswith("/uploads"):
        h["Content-Security-Policy"] = "default-src 'none'; sandbox"
    elif not path.startswith("/api"):
        h["Content-Security-Policy"] = SITE_CSP
    if path.startswith("/api") and "cache-control" not in h:
        h["Cache-Control"] = "no-store"
    return resp


app.mount("/uploads", StaticFiles(directory=config.UPLOADS), name="uploads")
app.mount("/admin", StaticFiles(directory=STATIC / "admin", html=True), name="admin")
app.mount("/", StaticFiles(directory=STATIC / "site", html=True), name="site")

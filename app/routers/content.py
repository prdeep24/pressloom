import difflib
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, func, or_, delete
from ..db import get_db
from ..deps import require, current_user, has
from ..models import *  # noqa
from ..util import audit, paginate, ser, slugify, get_or_create_tag, fire, notify, cache_clear, hooks
from .common import crud

PERM = {
    "post": dict(create="posts.create", own="posts.edit_own", any="posts.edit_any", publish="posts.publish", delete="posts.delete"),
    "page": {k: "pages.manage" for k in ("create", "own", "any", "publish", "delete")},
}
STATUSES = {"draft", "review", "scheduled", "published", "archived"}
FIELDS = ("title", "excerpt", "content", "visibility", "template", "lang", "ctype", "extra", "meta_title",
          "meta_desc", "canonical", "focus_kw", "og_image", "noindex")


class ContentIn(BaseModel):
    title: str | None = None
    slug: str | None = None
    excerpt: str | None = None
    content: str | None = None
    status: str | None = None
    visibility: str | None = None
    category_id: int | None = None
    parent_id: int | None = None
    template: str | None = None
    lang: str | None = None
    ctype: str | None = None
    extra: dict | None = None
    tags: list[str] | None = None
    publish_at: datetime | None = None
    meta_title: str | None = None
    meta_desc: str | None = None
    canonical: str | None = None
    focus_kw: str | None = None
    og_image: str | None = None
    noindex: bool | None = None


def naive(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt and dt.tzinfo else dt


def full(c):
    d = ser(c)
    d["tags"] = [t.name for t in c.tags]
    d["category"] = c.category.name if c.category else None
    d["author"] = (c.author.name or c.author.email) if c.author else None
    return d


def unique_slug(db, kind, text, exclude=None):
    base = slugify(text, kind)
    slug, n = base, 2
    while True:
        q = select(Content.id).where(Content.kind == kind, Content.slug == slug)
        if exclude:
            q = q.where(Content.id != exclude)
        if not db.scalar(q):
            return slug
        slug, n = f"{base}-{n}", n + 1


def snap(db, c, u, note=""):
    db.add(Revision(content_id=c.id, title=c.title, body=c.content, author_id=u.id if u else None, note=note))
    db.flush()
    old = db.scalars(select(Revision.id).where(Revision.content_id == c.id).order_by(Revision.id.desc()).offset(50)).all()
    if old:
        db.execute(delete(Revision).where(Revision.id.in_(old)))


def make_content_router(kind):
    P = PERM[kind]
    word = kind + "s"
    r = APIRouter(prefix=f"/api/{word}", tags=[word])

    def get_c(db, cid):
        c = db.get(Content, cid)
        if not c or c.kind != kind:
            raise HTTPException(404, f"{kind.title()} not found")
        return c

    def can_touch(db, u, c):
        return has(db, u, P["any"]) or (has(db, u, P["own"]) and c.author_id == u.id)

    def touch(db, u, c):
        if not can_touch(db, u, c):
            raise HTTPException(403, f"You cannot modify this {kind}")
        if c.status in ("published", "scheduled", "archived") and not has(db, u, P["publish"]):
            raise HTTPException(403, "Published content can only be edited by users who can publish")

    def set_status(db, u, c, new, publish_at=None):
        if new not in STATUSES:
            raise HTTPException(422, "Invalid status")
        if new in ("published", "scheduled", "archived") and not has(db, u, P["publish"]):
            raise HTTPException(403, "You do not have permission to publish")
        if new == "scheduled":
            if not publish_at or publish_at <= now():
                raise HTTPException(422, "publish_at must be in the future")
            c.publish_at = publish_at
        elif new == "published":
            c.published_at = c.published_at or now()
            c.publish_at = None
        c.status = new

    def apply(db, c, d, u):
        for k in FIELDS:
            if k in d and d[k] is not None:
                setattr(c, k, d[k].strip() if isinstance(d[k], str) else d[k])
        if not (c.title or "").strip():
            raise HTTPException(422, "Title is required")
        c.visibility = c.visibility or "public"
        if c.visibility not in ("public", "private"):
            raise HTTPException(422, "Visibility must be public or private")
        if "slug" in d and d["slug"] or not c.slug:
            c.slug = unique_slug(db, kind, d.get("slug") or c.title, c.id)
        if kind == "post" and "category_id" in d:
            if d["category_id"] is not None and not db.get(Category, d["category_id"]):
                raise HTTPException(422, "Unknown category")
            c.category_id = d["category_id"]
        if kind == "page" and "parent_id" in d:
            if d["parent_id"] is not None:
                if d["parent_id"] == c.id or not db.get(Content, d["parent_id"]):
                    raise HTTPException(422, "Invalid parent page")
            c.parent_id = d["parent_id"]
        if c.ctype and not db.scalar(select(ContentType.id).where(ContentType.slug == c.ctype)):
            raise HTTPException(422, "Unknown content type")
        if kind == "post" and d.get("tags") is not None:
            names = list(dict.fromkeys(n.strip() for n in d["tags"] if n and n.strip()))
            c.tags = [get_or_create_tag(db, n) for n in names]

    def announce_publish(c):
        cache_clear()
        fire("post.published" if kind == "post" else "page.published", {"id": c.id, "title": c.title, "slug": c.slug})

    # ---- static routes first ----
    @r.get("/calendar")
    def calendar(month: str = "", db=Depends(get_db), u=Depends(require(P["any"]))):
        ym = month or now().strftime("%Y-%m")
        try:
            y, m = map(int, ym.split("-"))
            start, end = datetime(y, m, 1), datetime(y + (m == 12), m % 12 + 1, 1)
        except Exception:
            raise HTTPException(422, "month must be YYYY-MM")
        d = func.coalesce(Content.publish_at, Content.published_at, Content.created_at)
        rows = db.scalars(select(Content).where(Content.kind == kind, Content.status != "trash",
                                                d >= start, d < end).order_by(d)).unique().all()
        return [{"id": c.id, "title": c.title, "status": c.status, "date": (c.publish_at or c.published_at or c.created_at).isoformat()} for c in rows]

    @r.post("/bulk")
    def bulk(request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(current_user)):
        action, ids = body.get("action"), body.get("ids", [])
        done = skipped = 0
        for cid in ids:
            c = db.get(Content, cid)
            if not c or c.kind != kind or not can_touch(db, u, c):
                skipped += 1
                continue
            try:
                if action in ("publish", "archive", "draft"):
                    set_status(db, u, c, {"publish": "published", "archive": "archived", "draft": "draft"}[action])
                elif action == "trash":
                    if not has(db, u, P["delete"]): raise HTTPException(403)
                    c.status = "trash"
                elif action == "restore":
                    c.status = "draft" if c.status == "trash" else c.status
                elif action == "delete":
                    if not has(db, u, P["delete"]) or c.status != "trash": raise HTTPException(403)
                    db.delete(c)
                elif action == "set_category" and kind == "post":
                    c.category_id = body.get("category_id")
                else:
                    raise HTTPException(422, "Unknown bulk action")
                done += 1
            except HTTPException as e:
                if e.status_code == 422:
                    raise
                skipped += 1
        audit(db, u, f"{kind}.bulk_{action}", kind, "", f"{done} done, {skipped} skipped", request)
        db.commit()
        cache_clear()
        return {"done": done, "skipped": skipped}

    @r.get("")
    def list_(status: str = "", q: str = "", category_id: int | None = None, author_id: int | None = None,
              tag: str = "", lang: str = "", sort: str = "new", page: int = 1, per: int = 20,
              db=Depends(get_db), u=Depends(require(P["own"]))):
        s = select(Content).where(Content.kind == kind)
        s = s.where(Content.status == "trash") if status == "trash" else s.where(Content.status != "trash")
        if status and status != "trash":
            s = s.where(Content.status == status)
        if not has(db, u, P["any"]):
            s = s.where(Content.author_id == u.id)
        elif author_id:
            s = s.where(Content.author_id == author_id)
        if q:
            s = s.where(or_(Content.title.ilike(f"%{q}%"), Content.content.ilike(f"%{q}%")))
        if category_id:
            s = s.where(Content.category_id == category_id)
        if tag:
            s = s.where(Content.tags.any(Tag.slug == slugify(tag)))
        if lang:
            s = s.where(Content.lang == lang)
        s = s.order_by({"title": Content.title, "views": Content.views.desc(), "old": Content.created_at}.get(sort, Content.created_at.desc()))
        return paginate(db, s, page, per, fn=full)

    @r.post("", status_code=201)
    def create(b: ContentIn, request: Request, db=Depends(get_db), u=Depends(require(P["create"]))):
        d = b.model_dump(exclude_unset=True)
        c = Content(kind=kind, author_id=u.id, title=d.get("title") or "")
        apply(db, c, d, u)
        db.add(c)
        db.flush()
        status = d.get("status", "draft")
        if status != "draft":
            set_status(db, u, c, status, naive(b.publish_at))
        audit(db, u, f"{kind}.create", kind, c.id, c.title, request)
        db.commit()
        if c.status == "published":
            announce_publish(c)
        if c.status == "review":
            notify(db, f"{kind.title()} awaiting review", c.title, f"{word}/{c.id}"); db.commit()
        return full(c)

    @r.get("/{cid}")
    def get(cid: int, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        if not can_touch(db, u, c):
            raise HTTPException(403, "Not allowed")
        return full(c)

    @r.patch("/{cid}")
    def update(cid: int, b: ContentIn, request: Request, autosave: bool = False, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        touch(db, u, c)
        d = b.model_dump(exclude_unset=True)
        before = (c.title, c.content, c.status)
        old = (c.title, c.content)
        apply(db, c, d, u)
        if "status" in d and d["status"] != c.status:
            set_status(db, u, c, d["status"], naive(b.publish_at))
        elif "publish_at" in d and c.status == "scheduled":
            c.publish_at = naive(b.publish_at)
        if (c.title, c.content) != old and not (autosave and c.status == "draft"):
            db.add(Revision(content_id=c.id, title=old[0], body=old[1], author_id=u.id, note="autosave" if autosave else ""))
        audit(db, u, f"{kind}.update", kind, cid, ",".join(d), request)
        db.commit()
        if before[2] != "published" and c.status == "published":
            announce_publish(c)
        else:
            cache_clear()
        return full(c)

    @r.delete("/{cid}")
    def delete(cid: int, request: Request, permanent: bool = False, db=Depends(get_db), u=Depends(require(P["delete"]))):
        c = get_c(db, cid)
        if not can_touch(db, u, c):
            raise HTTPException(403, "Not allowed")
        if permanent:
            if c.status != "trash":
                raise HTTPException(400, "Move to trash first")
            db.delete(c)
        else:
            c.status = "trash"
        audit(db, u, f"{kind}.{'purge' if permanent else 'trash'}", kind, cid, c.title, request)
        db.commit()
        cache_clear()
        return {"ok": True}

    @r.post("/{cid}/restore")
    def restore(cid: int, db=Depends(get_db), u=Depends(require(P["delete"]))):
        c = get_c(db, cid)
        if c.status != "trash":
            raise HTTPException(400, "Not in trash")
        c.status = "draft"
        db.commit()
        return full(c)

    @r.post("/{cid}/duplicate", status_code=201)
    def duplicate(cid: int, request: Request, db=Depends(get_db), u=Depends(require(P["create"]))):
        c = get_c(db, cid)
        n = Content(kind=kind, author_id=u.id, title=c.title + " (Copy)", status="draft",
                    **{k: getattr(c, k) for k in ("excerpt", "content", "visibility", "template", "lang", "ctype", "extra",
                                                   "category_id", "parent_id", "meta_title", "meta_desc", "canonical",
                                                   "focus_kw", "og_image", "noindex")})
        n.slug = unique_slug(db, kind, c.slug)
        n.tags = list(c.tags)
        db.add(n)
        audit(db, u, f"{kind}.duplicate", kind, cid, "", request)
        db.commit()
        return full(n)

    def _transition(cid, new, request, db, u, publish_at=None):
        c = get_c(db, cid)
        if not can_touch(db, u, c):
            raise HTTPException(403, "Not allowed")
        was = c.status
        set_status(db, u, c, new, publish_at)
        audit(db, u, f"{kind}.{new}", kind, cid, c.title, request)
        db.commit()
        if new == "published" and was != "published":
            announce_publish(c)
        return full(c)

    @r.post("/{cid}/publish")
    def publish(cid: int, request: Request, db=Depends(get_db), u=Depends(require(P["publish"]))):
        return _transition(cid, "published", request, db, u)

    @r.post("/{cid}/schedule")
    def schedule(cid: int, request: Request, body: dict, db=Depends(get_db), u=Depends(require(P["publish"]))):
        try:
            dt = naive(datetime.fromisoformat(str(body.get("publish_at", "")).replace("Z", "+00:00")))
        except ValueError:
            raise HTTPException(422, "publish_at must be an ISO date-time")
        return _transition(cid, "scheduled", request, db, u, dt)

    @r.post("/{cid}/archive")
    def archive(cid: int, request: Request, db=Depends(get_db), u=Depends(require(P["publish"]))):
        return _transition(cid, "archived", request, db, u)

    # ---- editorial workflow ----
    @r.post("/{cid}/submit-review")
    def submit_review(cid: int, request: Request, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        touch(db, u, c) if c.status in ("draft", "review") else None
        if c.status not in ("draft", "review"):
            raise HTTPException(400, "Only drafts can be submitted for review")
        c.status, c.review_note = "review", ""
        notify(db, f"{kind.title()} awaiting review", c.title, f"{word}/{c.id}")
        audit(db, u, f"{kind}.submit_review", kind, cid, c.title, request)
        db.commit()
        return full(c)

    @r.post("/{cid}/approve")
    def approve(cid: int, request: Request, db=Depends(get_db), u=Depends(require("workflow.approve", P["publish"]))):
        c = get_c(db, cid)
        if c.status != "review":
            raise HTTPException(400, "Not waiting for review")
        set_status(db, u, c, "published")
        audit(db, u, f"{kind}.approve", kind, cid, c.title, request)
        db.commit()
        announce_publish(c)
        return full(c)

    @r.post("/{cid}/reject")
    def reject(cid: int, request: Request, body: dict, db=Depends(get_db), u=Depends(require("workflow.approve"))):
        c = get_c(db, cid)
        if c.status != "review":
            raise HTTPException(400, "Not waiting for review")
        c.status, c.review_note = "draft", str(body.get("note", ""))[:500]
        audit(db, u, f"{kind}.reject", kind, cid, c.review_note, request)
        db.commit()
        return full(c)

    # ---- revisions ----
    @r.get("/{cid}/revisions")
    def revisions(cid: int, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        if not can_touch(db, u, c):
            raise HTTPException(403, "Not allowed")
        rows = db.scalars(select(Revision).where(Revision.content_id == cid).order_by(Revision.id.desc())).all()
        return [{**ser(v, hide=("body",)), "size": len(v.body)} for v in rows]

    def _rev(db, c, ref):
        if ref == "current":
            return c.title, c.content
        v = db.get(Revision, int(ref)) if str(ref).isdigit() else None
        if not v or v.content_id != c.id:
            raise HTTPException(404, "Revision not found")
        return v.title, v.body

    @r.get("/{cid}/revisions/{rid}")
    def revision(cid: int, rid: int, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        v = db.get(Revision, rid)
        if not v or v.content_id != cid or not can_touch(db, u, c):
            raise HTTPException(404, "Revision not found")
        return ser(v)

    @r.get("/{cid}/compare")
    def compare(cid: int, a: str, b: str = "current", db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        if not can_touch(db, u, c):
            raise HTTPException(403, "Not allowed")
        (ta, ba), (tb, bb) = _rev(db, c, a), _rev(db, c, b)
        diff = list(difflib.unified_diff((f"# {ta}\n" + ba).splitlines(), (f"# {tb}\n" + bb).splitlines(), "a", "b", lineterm=""))
        return {"diff": diff, "changed": bool(diff)}

    @r.post("/{cid}/revisions/{rid}/restore")
    def restore_rev(cid: int, rid: int, request: Request, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        touch(db, u, c)
        v = db.get(Revision, rid)
        if not v or v.content_id != cid:
            raise HTTPException(404, "Revision not found")
        snap(db, c, u, f"before restoring #{rid}")
        c.title, c.content = v.title, v.body
        audit(db, u, f"{kind}.restore_revision", kind, cid, str(rid), request)
        db.commit()
        cache_clear()
        return full(c)

    # ---- seo / translations ----
    @r.patch("/{cid}/seo")
    def seo(cid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require("seo.manage"))):
        c = get_c(db, cid)
        for k in ("meta_title", "meta_desc", "canonical", "focus_kw", "og_image", "noindex"):
            if k in body:
                setattr(c, k, body[k])
        audit(db, u, f"{kind}.seo", kind, cid, "", request)
        db.commit()
        cache_clear()
        return full(c)

    @r.get("/{cid}/translations")
    def translations(cid: int, db=Depends(get_db), u=Depends(require(P["own"]))):
        c = get_c(db, cid)
        root = c.translation_of or c.id
        rows = db.scalars(select(Content).where(or_(Content.id == root, Content.translation_of == root), Content.kind == kind)).unique().all()
        return [{"id": x.id, "lang": x.lang, "title": x.title, "status": x.status} for x in rows]

    @r.post("/{cid}/translate", status_code=201)
    def translate(cid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require(P["create"]))):
        c = get_c(db, cid)
        lang = str(body.get("lang", "")).strip().lower()[:10]
        if not lang or lang == c.lang:
            raise HTTPException(422, "Pick a different language code")
        root = c.translation_of or c.id
        if db.scalar(select(Content.id).where(Content.kind == kind, Content.lang == lang, or_(Content.id == root, Content.translation_of == root))):
            raise HTTPException(409, "A translation in this language already exists")
        n = Content(kind=kind, author_id=u.id, title=c.title, content=c.content, excerpt=c.excerpt, lang=lang,
                    translation_of=root, category_id=c.category_id, status="draft", template=c.template)
        n.slug = unique_slug(db, kind, f"{c.slug}-{lang}")
        db.add(n)
        audit(db, u, f"{kind}.translate", kind, cid, lang, request)
        db.commit()
        return full(n)

    return r


posts_router = make_content_router("post")
pages_router = make_content_router("page")

# ---------- taxonomy ----------
categories_router = crud(Category, "/api/categories", "taxonomy.manage", ("name", "slug", "description", "parent_id"),
                         search=("name",), order=Category.name, read_perm="posts.create", slug_from="name", name="Category")
tags_router = crud(Tag, "/api/tags", "taxonomy.manage", ("name", "slug"), search=("name",), order=Tag.name,
                   read_perm="posts.create", slug_from="name", name="Tag")
ctypes_router = crud(ContentType, "/api/content-types", "content_types.manage", ("name", "slug", "fields"),
                     read_perm="posts.create", slug_from="name", name="ContentType")


def _merge(model, link_col, rel):
    def fn(oid: int, request: Request, body: dict, db=Depends(get_db), u=Depends(require("taxonomy.manage"))):
        src, dst = db.get(model, oid), db.get(model, int(body.get("into", 0)))
        if not src or not dst or src.id == dst.id:
            raise HTTPException(422, "Pick a different, existing target")
        if model is Category:
            for c in db.scalars(select(Content).where(Content.category_id == src.id)).unique().all():
                c.category_id = dst.id
        else:
            for c in db.scalars(select(Content).where(Content.tags.any(Tag.id == src.id))).unique().all():
                c.tags = [t for t in c.tags if t.id != src.id] + ([dst] if dst not in c.tags else [])
        db.flush()
        db.delete(src)
        audit(db, u, f"{model.__name__.lower()}.merge", model.__name__, oid, f"into {dst.id}", request)
        db.commit()
        cache_clear()
        return {"ok": True}
    return fn


categories_router.add_api_route("/{oid}/merge", _merge(Category, None, None), methods=["POST"])
tags_router.add_api_route("/{oid}/merge", _merge(Tag, None, None), methods=["POST"])

# ---------- menus ----------
menus_router = APIRouter(prefix="/api/menus", tags=["menus"])


def _tree(db, menu_id):
    items = db.scalars(select(MenuItem).where(MenuItem.menu_id == menu_id).order_by(MenuItem.position, MenuItem.id)).all()
    by = {}
    for i in items:
        by.setdefault(i.parent_id, []).append(i)

    def build(pid):
        return [{"id": i.id, "label": i.label, "url": i.url, "children": build(i.id)} for i in by.get(pid, [])]
    return build(None)


def menu_out(db, m):
    return {"id": m.id, "name": m.name, "location": m.location, "items": _tree(db, m.id)}


@menus_router.get("")
def list_menus(db=Depends(get_db), u=Depends(require("menus.manage"))):
    return [menu_out(db, m) for m in db.scalars(select(Menu).order_by(Menu.id)).all()]


@menus_router.post("", status_code=201)
def add_menu(body: dict, request: Request, db=Depends(get_db), u=Depends(require("menus.manage"))):
    name, loc = str(body.get("name", "")).strip(), slugify(str(body.get("location") or body.get("name", "")))
    if not name:
        raise HTTPException(422, "Name required")
    if db.scalar(select(Menu.id).where(Menu.location == loc)):
        raise HTTPException(409, "Location already used")
    m = Menu(name=name, location=loc)
    db.add(m)
    audit(db, u, "menu.create", "Menu", "", name, request)
    db.commit()
    return menu_out(db, m)


@menus_router.put("/{mid}/items")
def save_items(mid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require("menus.manage"))):
    m = db.get(Menu, mid)
    if not m:
        raise HTTPException(404, "Menu not found")
    db.execute(delete(MenuItem).where(MenuItem.menu_id == mid))
    count = [0]

    def add(items, parent, depth=0):
        if depth > 4:
            raise HTTPException(422, "Menus can be at most 5 levels deep")
        for pos, it in enumerate(items):
            label, url = str(it.get("label", "")).strip(), str(it.get("url", "")).strip()
            if not label or not url or url.lower().startswith(("javascript:", "data:")):
                raise HTTPException(422, "Each item needs a label and a safe URL")
            mi = MenuItem(menu_id=mid, parent_id=parent, label=label[:120], url=url[:500], position=pos)
            db.add(mi)
            db.flush()
            count[0] += 1
            add(it.get("children", []), mi.id, depth + 1)
    add(body.get("items", []), None)
    audit(db, u, "menu.save", "Menu", mid, f"{count[0]} items", request)
    db.commit()
    cache_clear()
    return menu_out(db, m)


@menus_router.delete("/{mid}")
def del_menu(mid: int, request: Request, db=Depends(get_db), u=Depends(require("menus.manage"))):
    m = db.get(Menu, mid)
    if not m:
        raise HTTPException(404, "Menu not found")
    db.delete(m)
    audit(db, u, "menu.delete", "Menu", mid, "", request)
    db.commit()
    cache_clear()
    return {"ok": True}


# ---------- import / export ----------
io_router = APIRouter(prefix="/api/content", tags=["import-export"])


@io_router.get("/export")
def export(db=Depends(get_db), u=Depends(require("content.import_export"))):
    rows = db.scalars(select(Content).where(Content.status != "trash").order_by(Content.id)).unique().all()
    return {"version": 1, "categories": [{"name": c.name, "slug": c.slug} for c in db.scalars(select(Category)).all()],
            "content": [{**{k: getattr(c, k) for k in ("kind", "title", "slug", "excerpt", "content", "status", "lang", "meta_title", "meta_desc")},
                         "category": c.category.name if c.category else None, "tags": [t.name for t in c.tags],
                         "published_at": c.published_at.isoformat() if c.published_at else None} for c in rows]}


@io_router.post("/import")
def import_(request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(require("content.import_export"))):
    made = skipped = 0
    cats = {c.name: c for c in db.scalars(select(Category)).all()}
    for it in body.get("content", []):
        kind = it.get("kind") if it.get("kind") in ("post", "page") else "post"
        if not it.get("title"):
            skipped += 1
            continue
        slug = slugify(it.get("slug") or it["title"])
        if db.scalar(select(Content.id).where(Content.kind == kind, Content.slug == slug)):
            skipped += 1
            continue
        c = Content(kind=kind, title=str(it["title"])[:300], slug=slug, excerpt=it.get("excerpt", ""), content=it.get("content", ""),
                    status="draft", lang=it.get("lang", "en"), author_id=u.id, meta_title=it.get("meta_title", ""), meta_desc=it.get("meta_desc", ""))
        if kind == "post":
            cn = it.get("category")
            if cn:
                cats[cn] = cats.get(cn) or Category(name=cn[:120], slug=slugify(cn))
                if not cats[cn].id:
                    db.add(cats[cn]); db.flush()
                c.category_id = cats[cn].id
            c.tags = [get_or_create_tag(db, t) for t in it.get("tags", []) if t]
        db.add(c)
        made += 1
    audit(db, u, "content.import", "Content", "", f"{made} imported, {skipped} skipped", request)
    db.commit()
    return {"imported": made, "skipped": skipped}

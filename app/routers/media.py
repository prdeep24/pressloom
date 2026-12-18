import io, re, uuid
from pathlib import Path
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import select
from .. import config
from ..db import get_db
from ..deps import require
from ..models import *  # noqa
from ..util import audit, paginate, ser, get_group

router = APIRouter(prefix="/api/media", tags=["media"])
ALLOWED = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
           ".pdf": "application/pdf", ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg",
           ".txt": "text/plain", ".csv": "text/csv", ".woff2": "font/woff2"}
MAGIC = {".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".png": b"\x89PNG", ".gif": b"GIF8", ".pdf": b"%PDF"}


def _save(db, up_name, data, user, opt):
    ext = Path(up_name or "").suffix.lower()
    if ext not in ALLOWED:
        raise HTTPException(415, f"File type {ext or '(none)'} is not allowed")
    if config.DEMO and ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        raise HTTPException(415, "The demo accepts images only")
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File exceeds {config.MAX_UPLOAD_MB} MB")
    if ext in MAGIC and not data.startswith(MAGIC[ext]):
        raise HTTPException(415, "File content does not match its extension")
    if ext == ".webp" and data[8:12] != b"WEBP":
        raise HTTPException(415, "File content does not match its extension")
    w = h = None
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            w, h = im.size
            if opt and ext in (".jpg", ".jpeg", ".png"):
                buf = io.BytesIO()
                if ext == ".png":
                    im.save(buf, "PNG", optimize=True)
                else:
                    im.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
                if len(buf.getvalue()) < len(data):
                    data = buf.getvalue()
        except Exception:
            raise HTTPException(415, "Image could not be read")
    stored = uuid.uuid4().hex + ext
    (config.UPLOADS / stored).write_bytes(data)
    name = re.sub(r"[^\w.\- ]", "_", Path(up_name).name)[:200]
    m = Media(filename=name, stored=stored, url=f"/uploads/{stored}", mime=ALLOWED[ext], size=len(data),
              width=w, height=h, alt_text="", uploaded_by=user.id)
    db.add(m)
    db.flush()
    return m


@router.post("", status_code=201)
async def upload(request: Request, files: list[UploadFile] = File(...), db=Depends(get_db), u=Depends(require("media.manage"))):
    opt = get_group(db, "performance")["optimize_images"]
    out = []
    for f in files[:20]:
        out.append(ser(_save(db, f.filename, await f.read(), u, opt)))
    audit(db, u, "media.upload", "Media", "", f"{len(out)} file(s)", request)
    db.commit()
    return out


@router.get("")
def list_media(q: str = "", kind: str = "", page: int = 1, per: int = 40, db=Depends(get_db), u=Depends(require("media.manage"))):
    s = select(Media).order_by(Media.id.desc())
    if q:
        s = s.where(Media.filename.ilike(f"%{q}%"))
    if kind:
        s = s.where(Media.mime.like(kind + "/%"))
    return paginate(db, s, page, per)


@router.get("/unused")
def unused(db=Depends(get_db), u=Depends(require("media.manage"))):
    text = "\n".join(c for (c,) in db.execute(select(Content.content + " " + Content.og_image)).all())
    return [ser(m) for m in db.scalars(select(Media)).all() if m.url not in text]


@router.patch("/{mid}")
def edit(mid: int, body: dict, request: Request, db=Depends(get_db), u=Depends(require("media.manage"))):
    m = db.get(Media, mid)
    if not m:
        raise HTTPException(404, "Media not found")
    if "alt_text" in body:
        m.alt_text = str(body["alt_text"])[:300]
    if body.get("filename"):
        m.filename = re.sub(r"[^\w.\- ]", "_", str(body["filename"]))[:200]
    audit(db, u, "media.update", "Media", mid, "", request)
    db.commit()
    return ser(m)


@router.put("/{mid}/replace")
async def replace(mid: int, request: Request, file: UploadFile = File(...), db=Depends(get_db), u=Depends(require("media.manage"))):
    m = db.get(Media, mid)
    if not m:
        raise HTTPException(404, "Media not found")
    if Path(file.filename or "").suffix.lower() != Path(m.stored).suffix:
        raise HTTPException(415, "Replacement must have the same file type")
    new = _save(db, file.filename, await file.read(), u, get_group(db, "performance")["optimize_images"])
    (config.UPLOADS / m.stored).unlink(missing_ok=True)
    (config.UPLOADS / new.stored).rename(config.UPLOADS / m.stored)
    m.size, m.width, m.height = new.size, new.width, new.height
    db.delete(new)
    audit(db, u, "media.replace", "Media", mid, "", request)
    db.commit()
    return ser(m)


@router.delete("/{mid}")
def delete(mid: int, request: Request, db=Depends(get_db), u=Depends(require("media.manage"))):
    m = db.get(Media, mid)
    if not m:
        raise HTTPException(404, "Media not found")
    (config.UPLOADS / m.stored).unlink(missing_ok=True)
    db.delete(m)
    audit(db, u, "media.delete", "Media", mid, m.filename, request)
    db.commit()
    return {"ok": True}

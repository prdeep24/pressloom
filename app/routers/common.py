"""Generic CRUD router factory for simple resources."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from ..db import get_db
from ..deps import require
from ..util import ser, paginate, audit, slugify, cache_clear


def crud(model, prefix, perm, fields, search=(), order=None, read_perm=None, slug_from=None, pre=None, name=None):
    name = name or model.__name__
    r = APIRouter(prefix=prefix, tags=[name.lower()])
    rp = read_perm or perm

    @r.get("")
    def list_(q: str = "", page: int = 1, per: int = 100, db=Depends(get_db), u=Depends(require(rp))):
        stmt = select(model)
        if q and search:
            stmt = stmt.where(or_(*[getattr(model, s).ilike(f"%{q}%") for s in search]))
        stmt = stmt.order_by(order if order is not None else model.id.desc())
        return paginate(db, stmt, page, per)

    @r.get("/{oid}")
    def get_(oid: int, db=Depends(get_db), u=Depends(require(rp))):
        o = db.get(model, oid)
        if not o:
            raise HTTPException(404, f"{name} not found")
        return ser(o)

    @r.post("", status_code=201)
    def create_(request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(require(perm))):
        d = {k: body[k] for k in fields if k in body}
        if slug_from and not d.get("slug"):
            d["slug"] = slugify(d.get(slug_from, ""))
        if pre:
            pre(db, d, None)
        o = model(**d)
        db.add(o)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, f"{name} already exists")
        audit(db, u, f"{name.lower()}.create", name, o.id, d.get("name") or d.get("slug") or "", request)
        db.commit()
        cache_clear()
        return ser(o)

    @r.patch("/{oid}")
    def update_(oid: int, request: Request, body: dict = Body(...), db=Depends(get_db), u=Depends(require(perm))):
        o = db.get(model, oid)
        if not o:
            raise HTTPException(404, f"{name} not found")
        d = {k: body[k] for k in fields if k in body}
        if pre:
            pre(db, d, o)
        for k, v in d.items():
            setattr(o, k, v)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, f"{name} conflicts with an existing one")
        audit(db, u, f"{name.lower()}.update", name, oid, ",".join(d), request)
        db.commit()
        cache_clear()
        return ser(o)

    @r.delete("/{oid}")
    def delete_(oid: int, request: Request, db=Depends(get_db), u=Depends(require(perm))):
        o = db.get(model, oid)
        if not o:
            raise HTTPException(404, f"{name} not found")
        db.delete(o)
        audit(db, u, f"{name.lower()}.delete", name, oid, "", request)
        db.commit()
        cache_clear()
        return {"ok": True}

    return r

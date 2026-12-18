"""Load the demo articles from the original blog design.  Usage: python -m scripts.seed_demo"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from datetime import timedelta
from sqlalchemy import select, func
from app.db import SessionLocal
from app.main import bootstrap
from app.models import *  # noqa
from app.util import slugify, get_or_create_tag

POSTS = [
    ("The Quiet Return of Print Design", "Design", "Eleanor Walsh", "Print is not dead. It is simply being more selective about what deserves to exist on paper.",
     "In an age of infinite scroll, a printed page feels like a deliberate act.\n\n## Why print is back\nReaders crave **tangible** things that do not notify them.\n\nDesigners are rediscovering paper stock, spot colour and the pace of a well set page."),
    ("Typography as Visual Language", "Design", "Marcus Chen", "Letters carry tone before they carry meaning.",
     "Before a reader processes a single word, the typeface has already set the mood.\n\n## Pairing fonts\nPair a serif display with a quiet sans for body text.\n\nConsistency beats cleverness every time."),
    ("Writing Clean APIs in Python", "Code", "Sofia Marlowe", "Good APIs are boring in the best possible way.",
     "A clean API is predictable: nouns for resources, verbs for actions.\n\n## Keep it small\nReturn consistent error shapes and version from day one."),
    ("Why We Still Need Opinionated Software", "Opinion", "Marcus Chen", "Flexibility is a cost disguised as a feature.",
     "Every toggle you add is a decision you ask the user to make.\n\nOpinionated tools carry that burden for you."),
    ("The Grid: Invisible Architecture", "Design", "Sofia Marlowe", "Great layouts feel inevitable because a grid holds them up.",
     "A grid is scaffolding. Readers never see it, yet they feel when it is missing.\n\n## Start with columns\nTwelve columns divide cleanly into halves, thirds and quarters."),
    ("Databases Without the Drama", "Tech", "Eleanor Walsh", "Pick boring technology and sleep at night.",
     "PostgreSQL will carry most products further than you expect.\n\n## Migrations\nTreat schema changes like code: reviewed, versioned and reversible."),
]

if __name__ == "__main__":
    bootstrap()
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.role == "super_admin"))
        cats = {}
        for title, cat, author, excerpt, body in POSTS:
            slug = slugify(title)
            if db.scalar(select(Content.id).where(Content.kind == "post", Content.slug == slug)):
                continue
            if cat not in cats:
                cats[cat] = db.scalar(select(Category).where(Category.name == cat)) or Category(name=cat, slug=slugify(cat))
                db.add(cats[cat]); db.flush()
            c = Content(kind="post", title=title, slug=slug, excerpt=excerpt, content=body, status="published",
                        published_at=now(), author_id=admin.id, category_id=cats[cat].id, meta_desc=excerpt[:150])
            c.tags = [get_or_create_tag(db, t) for t in (cat.lower(), "demo")]
            db.add(c)
        # extra demo content: a page, a menu, posts in other states and comments to moderate
        if not db.scalar(select(Content.id).where(Content.kind == "page", Content.slug == "about")):
            db.add(Content(kind="page", title="About", slug="about", status="published", published_at=now(), author_id=admin.id,
                           content="Pressloom is a demo CMS.\n\nEverything you change here is reset every few hours."))
        if not db.scalar(select(Menu.id).where(Menu.location == "header")):
            m = Menu(name="Header", location="header")
            db.add(m); db.flush()
            db.add_all([MenuItem(menu_id=m.id, label="Home", url="/", position=0), MenuItem(menu_id=m.id, label="About", url="/about", position=1)])
        for title, st, when in [("Draft: ideas for next week", "draft", None), ("Waiting for review: design notes", "review", None),
                                ("Scheduled: product update", "scheduled", now() + timedelta(days=2))]:
            if not db.scalar(select(Content.id).where(Content.kind == "post", Content.slug == slugify(title))):
                db.add(Content(kind="post", title=title, slug=slugify(title), status=st, publish_at=when, author_id=admin.id, content="Sample text for the demo."))
        first = db.scalar(select(Content).where(Content.kind == "post", Content.status == "published").order_by(Content.id))
        if first and not db.scalar(select(func.count()).select_from(Comment)):
            db.add_all([Comment(content_id=first.id, author_name="Ravi", email="ravi@example.com", body="Great read, thanks!", status="pending"),
                        Comment(content_id=first.id, author_name="Link Bot", email="bot@example.com", body="Cheap links http://a http://b http://c", status="spam")])
        db.commit()
    print("Demo posts loaded.")

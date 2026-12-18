from datetime import datetime, timezone
from sqlalchemy import String, Text, Integer, Boolean, DateTime, ForeignKey, JSON, Table, Column, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def S(n=255, **k):
    return mapped_column(String(n), **k)


def fk(target, ondelete="CASCADE", **k):
    return mapped_column(Integer, ForeignKey(target, ondelete=ondelete), **k)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = S(255, unique=True, index=True)
    name: Mapped[str] = S(120, default="")
    password_hash: Mapped[str] = S(255)
    role: Mapped[str] = S(40, default="author")
    status: Mapped[str] = S(20, default="active")
    totp_secret: Mapped[str | None] = S(64, nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = fk("users.id", index=True)
    ip: Mapped[str] = S(64, default="")
    ua: Mapped[str] = S(255, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class LoginEvent(Base):
    __tablename__ = "login_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = S(255, index=True)
    ip: Mapped[str] = S(64, default="")
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = S(60, default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class IPRule(Base):
    __tablename__ = "ip_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    ip: Mapped[str] = S(64, unique=True)
    kind: Mapped[str] = S(10, default="block")
    note: Mapped[str] = S(255, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_email: Mapped[str] = S(255, default="")
    action: Mapped[str] = S(80, index=True)
    entity: Mapped[str] = S(60, default="")
    entity_id: Mapped[str] = S(40, default="")
    detail: Mapped[str] = S(500, default="")
    ip: Mapped[str] = S(64, default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Role(Base):
    __tablename__ = "roles"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    label: Mapped[str] = S(80)
    perms: Mapped[list] = mapped_column(JSON, default=list)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(120, unique=True)
    slug: Mapped[str] = S(140, unique=True)
    description: Mapped[str] = S(500, default="")
    parent_id: Mapped[int | None] = fk("categories.id", "SET NULL", nullable=True)


class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(80, unique=True)
    slug: Mapped[str] = S(100, unique=True)


content_tags = Table(
    "content_tags", Base.metadata,
    Column("content_id", Integer, ForeignKey("content.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class ContentType(Base):
    __tablename__ = "content_types"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(80)
    slug: Mapped[str] = S(100, unique=True)
    fields: Mapped[list] = mapped_column(JSON, default=list)


class Content(Base):
    """Posts and pages share one table; `kind` is 'post' or 'page'."""
    __tablename__ = "content"
    __table_args__ = (UniqueConstraint("kind", "slug"), Index("ix_content_status_pub", "kind", "status", "published_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = S(10, default="post", index=True)
    title: Mapped[str] = S(300)
    slug: Mapped[str] = S(260)
    excerpt: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = S(20, default="draft", index=True)
    visibility: Mapped[str] = S(20, default="public")
    author_id: Mapped[int | None] = fk("users.id", "SET NULL", nullable=True)
    category_id: Mapped[int | None] = fk("categories.id", "SET NULL", nullable=True)
    parent_id: Mapped[int | None] = fk("content.id", "SET NULL", nullable=True)
    template: Mapped[str] = S(60, default="default")
    lang: Mapped[str] = S(10, default="en")
    translation_of: Mapped[int | None] = fk("content.id", "SET NULL", nullable=True)
    ctype: Mapped[str | None] = S(100, nullable=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)
    review_note: Mapped[str] = S(500, default="")
    publish_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    meta_title: Mapped[str] = S(300, default="")
    meta_desc: Mapped[str] = S(500, default="")
    canonical: Mapped[str] = S(500, default="")
    focus_kw: Mapped[str] = S(120, default="")
    og_image: Mapped[str] = S(500, default="")
    noindex: Mapped[bool] = mapped_column(Boolean, default=False)
    views: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    tags = relationship("Tag", secondary=content_tags, lazy="selectin")
    category = relationship("Category", lazy="joined")
    author = relationship("User", lazy="joined")


class Revision(Base):
    __tablename__ = "revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    content_id: Mapped[int] = fk("content.id", index=True)
    title: Mapped[str] = S(300, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = S(200, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Media(Base):
    __tablename__ = "media"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = S(255)
    stored: Mapped[str] = S(120, unique=True)
    url: Mapped[str] = S(300)
    mime: Mapped[str] = S(100)
    size: Mapped[int] = mapped_column(Integer, default=0)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    alt_text: Mapped[str] = S(300, default="")
    uploaded_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Menu(Base):
    __tablename__ = "menus"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(80)
    location: Mapped[str] = S(40, unique=True)


class MenuItem(Base):
    __tablename__ = "menu_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    menu_id: Mapped[int] = fk("menus.id", index=True)
    parent_id: Mapped[int | None] = fk("menu_items.id", nullable=True)
    label: Mapped[str] = S(120)
    url: Mapped[str] = S(500)
    position: Mapped[int] = mapped_column(Integer, default=0)


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    content_id: Mapped[int] = fk("content.id", index=True)
    parent_id: Mapped[int | None] = fk("comments.id", nullable=True)
    author_name: Mapped[str] = S(120, default="")
    email: Mapped[str] = S(255, default="")
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = S(20, default="pending", index=True)
    ip: Mapped[str] = S(64, default="")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Contact(Base):
    __tablename__ = "contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(120, default="")
    email: Mapped[str] = S(255, default="")
    subject: Mapped[str] = S(200, default="")
    message: Mapped[str] = mapped_column(Text)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[str] = S(64, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = S(200)
    body: Mapped[str] = S(500, default="")
    link: Mapped[str] = S(200, default="")
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Redirect(Base):
    __tablename__ = "redirects"
    id: Mapped[int] = mapped_column(primary_key=True)
    from_path: Mapped[str] = S(500, unique=True)
    to_path: Mapped[str] = S(500)
    code: Mapped[int] = mapped_column(Integer, default=301)
    hits: Mapped[int] = mapped_column(Integer, default=0)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class Backup(Base):
    __tablename__ = "backups"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = S(200)
    size: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = S(20, default="manual")
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    sha256: Mapped[str] = S(64, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PageView(Base):
    __tablename__ = "page_views"
    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = S(500)
    content_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    referrer: Mapped[str] = S(300, default="")
    visitor: Mapped[str] = S(32, default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Plugin(Base):
    __tablename__ = "plugins"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = S(80, unique=True)
    name: Mapped[str] = S(120)
    version: Mapped[str] = S(20, default="1.0")
    description: Mapped[str] = S(500, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class Webhook(Base):
    __tablename__ = "webhooks"
    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = S(500)
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret: Mapped[str] = S(64, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_status: Mapped[str] = S(60, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = S(100)
    prefix: Mapped[str] = S(12)
    key_hash: Mapped[str] = S(64, unique=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    last_used: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Subscriber(Base):
    __tablename__ = "subscribers"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = S(255, unique=True)
    token: Mapped[str] = S(40)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EmailLog(Base):
    __tablename__ = "email_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    to: Mapped[str] = S(255)
    subject: Mapped[str] = S(300, default="")
    status: Mapped[str] = S(20, default="sent")
    error: Mapped[str] = S(300, default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class SystemLog(Base):
    __tablename__ = "system_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    level: Mapped[str] = S(10, default="info", index=True)
    category: Mapped[str] = S(40, default="app", index=True)
    message: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class ConsentLog(Base):
    __tablename__ = "consent_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    visitor: Mapped[str] = S(32, default="")
    choice: Mapped[str] = S(20)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)

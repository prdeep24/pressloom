from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from . import config

IS_SQLITE = config.DATABASE_URL.startswith("sqlite")
kw = {"connect_args": {"check_same_thread": False}} if IS_SQLITE else {"pool_pre_ping": True}
engine = create_engine(config.DATABASE_URL, **kw)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _pragmas(conn, _):
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

SessionLocal = sessionmaker(engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

import os
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
E = os.environ.get
DATA = Path(E("DATA_DIR", str(BASE / "data")))
DATABASE_URL = E("DATABASE_URL", f"sqlite:///{DATA / 'pressloom.db'}")
SECRET_KEY = E("SECRET_KEY", "dev-insecure-change-me")
ENV = E("ENV", "development")
COOKIE_SECURE = E("COOKIE_SECURE", "1" if ENV == "production" else "0") == "1"
TRUST_PROXY = E("TRUST_PROXY", "0") == "1"
ADMIN_EMAIL = E("ADMIN_EMAIL", "admin@example.com")
ADMIN_PASSWORD = E("ADMIN_PASSWORD", "")
UPLOADS = DATA / "uploads"
BACKUPS = DATA / "backups"
PLUGINS = BASE / "plugins"
MAX_UPLOAD_MB = int(E("MAX_UPLOAD_MB", "10"))
SCHEDULER = E("SCHEDULER", "1") == "1"
APP_NAME = E("APP_NAME", "Pressloom")
# Public demo instance: shared throw-away data, restricted role, no emails, hidden from search engines.
DEMO = E("DEMO_MODE", "0") == "1"
DEMO_EMAIL = E("DEMO_EMAIL", "demo@pardeeplabs.com")
DEMO_PASSWORD = E("DEMO_PASSWORD", "")
# "viewer" = strictly read-only demo; "demo" = visitors may try the content features (data should then be reset regularly)
DEMO_ROLE = E("DEMO_ROLE", "demo") if E("DEMO_ROLE", "demo") in ("demo", "viewer") else "viewer"

if ENV == "production" and SECRET_KEY == "dev-insecure-change-me":
    raise RuntimeError("Set SECRET_KEY in production")
for d in (DATA, UPLOADS, BACKUPS):
    d.mkdir(parents=True, exist_ok=True)

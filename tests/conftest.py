import os, sys, tempfile
from pathlib import Path
_tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=_tmp, SECRET_KEY="test-secret-key-for-pytest", SCHEDULER="0", ADMIN_EMAIL="root@test.dev",
                  ADMIN_PASSWORD="RootPass12345", ENV="test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pytest
from fastapi.testclient import TestClient
from app.db import Base, engine
from app.main import app
from app import security, util

Base.metadata.create_all(engine)


@pytest.fixture(scope="session")
def admin():
    with TestClient(app) as c:
        r = c.post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf"]
        yield c


@pytest.fixture(autouse=True)
def _reset():
    security.rate_reset()
    util.cache_clear()
    yield


@pytest.fixture(scope="session")
def make_user(admin):
    def make(role, email=None):
        email = email or f"{role}@test.dev"
        r = admin.post("/api/users", json={"email": email, "role": role, "password": "UserPass12345", "name": role})
        assert r.status_code in (201, 409), r.text
        c = TestClient(app)
        r = c.post("/api/auth/login", json={"email": email, "password": "UserPass12345"})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf"]
        return c
    return make

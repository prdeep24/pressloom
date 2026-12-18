from fastapi.testclient import TestClient
from app import config
from app.main import app, bootstrap
from app.util import send_mail


def test_demo_mode(admin, monkeypatch):
    monkeypatch.setattr(config, "DEMO", True)
    monkeypatch.setattr(config, "DEMO_EMAIL", "demo@test.dev")
    monkeypatch.setattr(config, "DEMO_PASSWORD", "DemoPass12345")
    bootstrap()
    c = TestClient(app)
    info = c.get("/api/auth/demo-info").json()
    assert info == {"demo": True, "email": "demo@test.dev", "password": "DemoPass12345"}
    r = c.post("/api/auth/login", json={"email": info["email"], "password": info["password"]})
    assert r.status_code == 200
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    p = c.post("/api/posts", json={"title": "Demo try", "status": "published", "content": "hi"})
    assert p.status_code == 201 and p.json()["status"] == "published"
    assert c.delete(f"/api/posts/{p.json()['id']}").status_code == 200
    for url in ["/api/users", "/api/settings/general", "/api/security/login-history", "/api/backups", "/api/system/logs",
                "/api/api-keys", "/api/contacts", "/api/subscribers", "/api/auth/sessions"]:
        assert c.get(url).status_code == 403, url
    assert c.post("/api/auth/change-password", json={"current": "x", "new": "y"}).status_code == 403
    assert c.post("/api/auth/2fa/setup").status_code == 403
    assert c.get("/robots.txt").text == "User-agent: *\nDisallow: /\n"
    assert c.get("/").headers["x-robots-tag"].startswith("noindex")
    assert send_mail("a@b.co", "subject", "body") is False
    monkeypatch.setattr(config, "DEMO", False)
    assert TestClient(app).get("/api/auth/demo-info").json() == {"demo": False}


def test_demo_uploads_images_only(admin, monkeypatch):
    import io
    from PIL import Image
    monkeypatch.setattr(config, "DEMO", True)
    b = io.BytesIO(); Image.new("RGB", (4, 4)).save(b, "PNG")
    assert admin.post("/api/media", files=[("files", ("a.png", b.getvalue(), "image/png"))]).status_code == 201
    assert admin.post("/api/media", files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))]).status_code == 415

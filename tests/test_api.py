import io, time
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from PIL import Image
from app.main import app
from app import security, util, jobs
from app.db import SessionLocal
from app.models import *  # noqa


def png():
    b = io.BytesIO(); Image.new("RGB", (8, 8), "red").save(b, "PNG"); return b.getvalue()


# ---------------- auth ----------------
def test_login_csrf_lockout_logout(admin):
    c = TestClient(app)
    assert c.get("/api/auth/me").status_code == 401
    assert c.post("/api/auth/login", json={"email": "root@test.dev", "password": "nope"}).status_code == 401
    r = c.post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"})
    assert r.status_code == 200 and r.json()["superuser"]
    assert c.post("/api/posts", json={"title": "x"}).status_code == 403          # no CSRF header
    c.headers["X-CSRF-Token"] = "wrong"
    assert c.post("/api/posts", json={"title": "x"}).status_code == 403
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401


def test_account_lockout(admin):
    admin.post("/api/users", json={"email": "lock@test.dev", "role": "author", "password": "LockPass12345"})
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/api/auth/login", json={"email": "lock@test.dev", "password": "bad"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "lock@test.dev", "password": "LockPass12345"}).status_code == 423
    hist = admin.get("/api/security/login-history?failed=true").json()
    assert any(e["email"] == "lock@test.dev" for e in hist["items"])


def test_password_policy_and_change(admin):
    assert admin.post("/api/users", json={"email": "weak@test.dev", "password": "short1"}).status_code == 422
    r = admin.post("/api/users", json={"email": "gen@test.dev", "role": "author"})
    assert r.status_code == 201 and r.json()["temp_password"]


def test_2fa_flow(admin):
    admin.post("/api/users", json={"email": "tfa@test.dev", "role": "editor", "password": "TfaPass12345"})
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"email": "tfa@test.dev", "password": "TfaPass12345"})
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    secret = c.post("/api/auth/2fa/setup").json()["secret"]
    assert c.post("/api/auth/2fa/enable", json={"code": "000000"}).status_code == 400
    assert c.post("/api/auth/2fa/enable", json={"code": security.totp_code(secret)}).status_code == 200
    c2 = TestClient(app)
    r = c2.post("/api/auth/login", json={"email": "tfa@test.dev", "password": "TfaPass12345"})
    assert r.status_code == 401 and r.json()["detail"] == "otp_required"
    assert c2.post("/api/auth/login", json={"email": "tfa@test.dev", "password": "TfaPass12345", "otp": "123456"}).status_code == 401
    assert c2.post("/api/auth/login", json={"email": "tfa@test.dev", "password": "TfaPass12345", "otp": security.totp_code(secret)}).status_code == 200


# ---------------- roles & permissions ----------------
def test_author_permissions(admin, make_user):
    a = make_user("author")
    assert a.get("/api/users").status_code == 403
    assert a.get("/api/system/health").status_code == 403
    r = a.post("/api/posts", json={"title": "Author draft", "content": "hello"})
    assert r.status_code == 201 and r.json()["status"] == "draft"
    pid = r.json()["id"]
    assert a.post("/api/posts", json={"title": "Sneaky", "status": "published"}).status_code == 403
    assert a.post(f"/api/posts/{pid}/publish").status_code == 403
    admin_post = admin.post("/api/posts", json={"title": "Admin only post"}).json()["id"]
    assert a.patch(f"/api/posts/{admin_post}", json={"title": "hijack"}).status_code == 403
    assert all(p["author"] == "author" for p in a.get("/api/posts").json()["items"])
    assert a.post(f"/api/posts/{pid}/submit-review").json()["status"] == "review"


def test_workflow_review_approve(admin, make_user):
    a, e = make_user("contributor"), make_user("editor")
    pid = a.post("/api/posts", json={"title": "Needs review"}).json()["id"]
    a.post(f"/api/posts/{pid}/submit-review")
    assert a.post(f"/api/posts/{pid}/approve").status_code == 403
    assert e.post(f"/api/posts/{pid}/reject", json={"note": "add sources"}).json()["review_note"] == "add sources"
    a.post(f"/api/posts/{pid}/submit-review")
    assert e.post(f"/api/posts/{pid}/approve").json()["status"] == "published"
    assert a.patch(f"/api/posts/{pid}", json={"title": "edit after publish"}).status_code == 403


def test_custom_role_and_matrix(admin):
    r = admin.get("/api/roles").json()
    assert {x["key"] for x in r["roles"]} >= {"super_admin", "editor", "moderator"}
    assert admin.put("/api/roles/super_admin", json={"perms": []}).status_code == 400
    assert admin.post("/api/roles", json={"key": "reviewer", "label": "Reviewer", "perms": ["posts.edit_any", "bogus.perm"]}).json()["perms"] == ["posts.edit_any"]
    assert admin.delete("/api/roles/editor").status_code == 400


def test_user_guards(admin):
    me = admin.get("/api/auth/me").json()["user"]["id"]
    assert admin.delete(f"/api/users/{me}").status_code == 400
    assert admin.post(f"/api/users/{me}/suspend").status_code == 400
    u = admin.post("/api/users", json={"email": "sus@test.dev", "password": "SusPass12345", "role": "author"}).json()
    c = TestClient(app)
    c.post("/api/auth/login", json={"email": "sus@test.dev", "password": "SusPass12345"})
    assert c.get("/api/auth/me").status_code == 200
    admin.post(f"/api/users/{u['id']}/suspend")
    assert c.get("/api/auth/me").status_code == 401
    assert c.post("/api/auth/login", json={"email": "sus@test.dev", "password": "SusPass12345"}).status_code == 403
    assert admin.post(f"/api/users/{u['id']}/reset-password").json()["temp_password"]
    assert admin.delete(f"/api/users/{u['id']}").status_code == 200


# ---------------- content ----------------
def test_post_lifecycle_revisions(admin):
    cat = admin.post("/api/categories", json={"name": "Design"}).json()
    p = admin.post("/api/posts", json={"title": "Hello World", "content": "v1 text", "category_id": cat["id"], "tags": ["a", "b", "a"]}).json()
    assert p["slug"] == "hello-world" and p["tags"] == ["a", "b"] and p["category"] == "Design"
    p2 = admin.post("/api/posts", json={"title": "Hello World"}).json()
    assert p2["slug"] == "hello-world-2"
    pid = p["id"]
    admin.patch(f"/api/posts/{pid}", json={"content": "v2 text"})
    admin.patch(f"/api/posts/{pid}", json={"content": "v3 text"})
    revs = admin.get(f"/api/posts/{pid}/revisions").json()
    assert len(revs) == 2
    first = revs[-1]["id"]
    diff = admin.get(f"/api/posts/{pid}/compare?a={first}&b=current").json()
    assert diff["changed"] and any(l.startswith("+v3") for l in diff["diff"])
    assert admin.post(f"/api/posts/{pid}/revisions/{first}/restore").json()["content"] == "v1 text"
    n = admin.get(f"/api/posts/{pid}/revisions").json()
    admin.patch(f"/api/posts/{pid}?autosave=true", json={"content": "auto"})
    assert len(admin.get(f"/api/posts/{pid}/revisions").json()) == len(n)
    d = admin.post(f"/api/posts/{pid}/duplicate").json()
    assert d["status"] == "draft" and d["title"].endswith("(Copy)") and d["tags"] == ["a", "b"]
    assert admin.delete(f"/api/posts/{pid}").status_code == 200
    assert admin.get("/api/posts?status=trash").json()["total"] >= 1
    assert admin.delete(f"/api/posts/{d['id']}?permanent=true").status_code == 400
    assert admin.post(f"/api/posts/{pid}/restore").json()["status"] == "draft"


def test_validation_and_bad_input(admin):
    assert admin.post("/api/posts", json={"title": "  "}).status_code == 422
    assert admin.post("/api/posts", json={"title": "x", "category_id": 99999}).status_code == 422
    assert admin.post("/api/posts", json={"title": "x", "visibility": "secret"}).status_code == 422
    assert admin.post("/api/posts", json={"title": "x", "status": "scheduled"}).status_code == 422
    assert admin.get("/api/posts/999999").status_code == 404
    assert admin.get("/api/posts/calendar?month=bad").status_code == 422


def test_schedule_and_job(admin):
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    p = admin.post("/api/posts", json={"title": "Scheduled one", "content": "later", "status": "scheduled", "publish_at": future}).json()
    assert p["status"] == "scheduled"
    assert admin.get("/api/public/posts/scheduled-one").status_code == 404
    with SessionLocal() as db:
        c = db.get(Content, p["id"]); c.publish_at = now() - timedelta(minutes=1); db.commit()
    jobs.run_jobs()
    assert admin.get("/api/public/posts/scheduled-one").status_code == 200
    assert jobs.JOBS["publish_scheduled"]["status"] == "ok"
    month = datetime.now().strftime("%Y-%m")
    assert any(x["id"] == p["id"] for x in admin.get(f"/api/posts/calendar?month={month}").json())


def test_bulk_taxonomy_import_export(admin):
    ids = [admin.post("/api/posts", json={"title": f"Bulk {i}"}).json()["id"] for i in range(3)]
    assert admin.post("/api/posts/bulk", json={"ids": ids, "action": "publish"}).json()["done"] == 3
    assert admin.post("/api/posts/bulk", json={"ids": ids, "action": "nonsense"}).status_code == 422
    admin.post("/api/posts/bulk", json={"ids": ids, "action": "trash"})
    assert admin.post("/api/posts/bulk", json={"ids": ids, "action": "delete"}).json()["done"] == 3
    c1, c2 = admin.post("/api/categories", json={"name": "Old"}).json(), admin.post("/api/categories", json={"name": "New"}).json()
    assert admin.post("/api/categories", json={"name": "Old"}).status_code == 409
    pid = admin.post("/api/posts", json={"title": "Merge me", "category_id": c1["id"]}).json()["id"]
    assert admin.post(f"/api/categories/{c1['id']}/merge", json={"into": c2["id"]}).status_code == 200
    assert admin.get(f"/api/posts/{pid}").json()["category"] == "New"
    exp = admin.get("/api/content/export").json()
    assert exp["content"]
    res = admin.post("/api/content/import", json={"content": [{"title": "Imported A", "content": "x", "tags": ["t"]}, {"title": ""}]}).json()
    assert res == {"imported": 1, "skipped": 1}


def test_pages_translation_ctype(admin):
    pg = admin.post("/api/pages", json={"title": "About us", "status": "published", "content": "about"}).json()
    assert admin.get("/api/public/pages/about-us").status_code == 200
    assert admin.get("/api/public/posts/about-us").status_code == 404           # pages are not posts
    assert admin.post("/api/pages", json={"title": "Bad", "parent_id": 9999}).status_code == 422
    t = admin.post(f"/api/pages/{pg['id']}/translate", json={"lang": "hi"}).json()
    assert t["lang"] == "hi" and admin.post(f"/api/pages/{pg['id']}/translate", json={"lang": "hi"}).status_code == 409
    assert len(admin.get(f"/api/pages/{pg['id']}/translations").json()) == 2
    admin.post("/api/content-types", json={"name": "Recipe", "fields": [{"key": "time", "type": "text"}]})
    r = admin.post("/api/posts", json={"title": "Dal", "ctype": "recipe", "extra": {"time": "30m"}}).json()
    assert r["extra"] == {"time": "30m"}
    assert admin.post("/api/posts", json={"title": "Bad type", "ctype": "nope"}).status_code == 422


# ---------------- public API ----------------
def test_public_site(admin):
    admin.put("/api/settings/general", json={"site_url": "https://demo.example.com"})
    p = admin.post("/api/posts", json={"title": "Public Story", "content": "A **bold** story " * 20, "status": "published",
                                       "meta_desc": "desc", "tags": ["news"]}).json()
    admin.post("/api/posts", json={"title": "Secret Draft", "content": "x"})
    admin.post("/api/posts", json={"title": "Private Story", "status": "published", "visibility": "private"})
    c = TestClient(app)
    titles = [x["title"] for x in c.get("/api/public/posts?per=100").json()["items"]]
    assert "Public Story" in titles and "Secret Draft" not in titles and "Private Story" not in titles
    d = c.get("/api/public/posts/public-story").json()
    assert d["jsonld"]["@type"] == "Article" and d["seo"]["canonical"] == "https://demo.example.com/public-story"
    assert d["seo"]["og"]["og:title"] == "Public Story"
    assert c.get("/api/public/posts?q=bold").json()["total"] >= 1
    assert c.get("/api/public/posts?tag=news").json()["total"] == 1
    sm = c.get("/sitemap.xml").text
    assert "public-story" in sm and "secret-draft" not in sm and "private-story" not in sm
    assert "Sitemap:" in c.get("/robots.txt").text and "Disallow: /admin" in c.get("/robots.txt").text
    assert "<item>" in c.get("/rss.xml").text
    s = admin.get("/api/analytics/summary").json()
    assert s["page_views"] >= 1 and any(x["path"] == "/public-story" for x in s["popular_pages"])
    admin.put("/api/settings/general", json={"maintenance_mode": True})
    assert c.get("/api/public/posts").status_code == 503
    admin.put("/api/settings/general", json={"maintenance_mode": False})


def test_comments_contact_subscribe(admin):
    admin.post("/api/posts", json={"title": "Comment Target", "status": "published"})
    c = TestClient(app)
    ok = {"slug": "comment-target", "author_name": "Ravi", "email": "r@x.com", "body": "Nice read"}
    assert c.post("/api/public/comments", json=ok).json()["status"] == "pending"
    assert c.post("/api/public/comments", json={**ok, "body": "buy http://a http://b http://c"}).json()["status"] == "spam"
    c.post("/api/public/comments", json={**ok, "website": "bot"})                     # honeypot
    assert c.post("/api/public/comments", json={**ok, "email": "bad"}).status_code == 422
    assert c.get("/api/public/posts/comment-target/comments").json() == []
    items = admin.get("/api/comments?status=pending").json()["items"]
    cid = [i for i in items if i["body"] == "Nice read"][0]["id"]
    assert admin.patch(f"/api/comments/{cid}", json={"status": "approved"}).status_code == 200
    assert admin.post(f"/api/comments/{cid}/reply", json={"body": "Thanks!"}).status_code == 201
    assert len(c.get("/api/public/posts/comment-target/comments").json()) == 2
    assert c.post("/api/public/contact", json={"name": "A", "email": "a@x.com", "message": "hello there"}).status_code == 201
    assert c.post("/api/public/contact", json={"name": "A", "email": "nope", "message": "hello"}).status_code == 422
    assert admin.get("/api/contacts").json()["total"] == 1
    csvt = admin.get("/api/contacts-export.csv").text
    assert "a@x.com" in csvt
    assert c.post("/api/public/subscribe", json={"email": "s@x.com"}).status_code == 201
    assert admin.get("/api/subscribers").json()["total"] == 1
    assert admin.get("/api/notifications").json()["unread"] >= 1


def test_rate_limits_and_csv_injection(admin):
    c = TestClient(app)
    codes = [c.post("/api/public/contact", json={"name": "=cmd", "email": "a@b.co", "message": "spam spam"}).status_code for _ in range(5)]
    assert codes.count(429) == 2
    assert "'=cmd" in admin.get("/api/contacts-export.csv").text


# ---------------- media ----------------
def test_media(admin):
    r = admin.post("/api/media", files=[("files", ("pic.png", png(), "image/png"))])
    assert r.status_code == 201
    m = r.json()[0]
    assert m["width"] == 8 and TestClient(app).get(m["url"]).status_code == 200
    assert TestClient(app).get(m["url"]).headers["content-security-policy"].startswith("default-src 'none'")
    assert admin.post("/api/media", files=[("files", ("evil.exe", b"MZ", "application/x-msdownload"))]).status_code == 415
    assert admin.post("/api/media", files=[("files", ("fake.png", b"<script>alert(1)</script>", "image/png"))]).status_code == 415
    assert admin.post("/api/media", files=[("files", ("x.svg", b"<svg onload=alert(1)>", "image/svg+xml"))]).status_code == 415
    assert admin.patch(f"/api/media/{m['id']}", json={"alt_text": "red square"}).json()["alt_text"] == "red square"
    assert any(x["id"] == m["id"] for x in admin.get("/api/media/unused").json())
    assert admin.put(f"/api/media/{m['id']}/replace", files={"file": ("n.png", png(), "image/png")}).status_code == 200
    assert admin.delete(f"/api/media/{m['id']}").status_code == 200


def test_menus(admin):
    m = admin.post("/api/menus", json={"name": "Header", "location": "header"}).json()
    items = [{"label": "Home", "url": "/"}, {"label": "More", "url": "#", "children": [{"label": "About", "url": "/about"}]}]
    out = admin.put(f"/api/menus/{m['id']}/items", json={"items": items}).json()
    assert out["items"][1]["children"][0]["label"] == "About"
    assert TestClient(app).get("/api/public/menus/header").json()["items"][0]["label"] == "Home"
    assert admin.put(f"/api/menus/{m['id']}/items", json={"items": [{"label": "x", "url": "javascript:alert(1)"}]}).status_code == 422


# ---------------- seo ----------------
def test_redirects_seo(admin):
    assert admin.post("/api/redirects", json={"from_path": "/old-url", "to_path": "/public-story", "code": 301}).status_code == 201
    assert admin.post("/api/redirects", json={"from_path": "/old-url", "to_path": "/x"}).status_code == 409
    assert admin.post("/api/redirects", json={"from_path": "/admin/x", "to_path": "/x"}).status_code == 422
    assert admin.post("/api/redirects", json={"from_path": "/a", "to_path": "javascript:1"}).status_code == 422
    r = TestClient(app).get("/old-url", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/public-story"
    pv = admin.post("/api/seo/preview", json={"title": "A decent length title for search results", "meta_desc": "A decent description " + "x" * 80, "slug": "decent-slug", "focus_kw": "decent"}).json()
    assert pv["score"] == 100
    admin.post("/api/posts", json={"title": "Links", "status": "published", "content": "[ok](/public-story) [bad](/nope-404) <a href='/also-bad'>x</a>"})
    bl = admin.post("/api/seo/broken-links").json()["broken"]
    assert {b["url"] for b in bl} >= {"/nope-404", "/also-bad"} and "/public-story" not in {b["url"] for b in bl}


# ---------------- security centre ----------------
def test_ip_rules_sessions_scan_audit(admin):
    assert admin.post("/api/security/ip-rules", json={"ip": "not-an-ip"}).status_code == 422
    assert admin.post("/api/security/ip-rules", json={"ip": "10.0.0.0/8", "kind": "block"}).status_code == 201
    with SessionLocal() as db:
        db.add(IPRule(ip="testclient", kind="block")); db.commit()
    util.cache_clear()
    assert TestClient(app).post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"}).status_code == 403
    with SessionLocal() as db:
        db.query(IPRule).delete(); db.commit()
    util.cache_clear()
    assert len(admin.get("/api/security/sessions").json()) >= 1
    sc = admin.post("/api/security/scan").json()
    assert any("ENV" in f["message"] for f in sc["findings"]) and "ok" in sc
    assert admin.get("/api/security/audit?action=post.").json()["total"] > 0
    other = TestClient(app)
    other.post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"})
    assert admin.post("/api/security/force-logout-all").json()["revoked"] >= 1
    assert other.get("/api/auth/me").status_code == 401 and admin.get("/api/auth/me").status_code == 200


# ---------------- backups ----------------
def test_backup_test_restore(admin):
    admin.put("/api/settings/backup", json={"encrypt": True, "retention": 3})
    b = admin.post("/api/backups").json()
    assert b["encrypted"] and b["filename"].endswith(".enc")
    rep = admin.post(f"/api/backups/{b['id']}/test").json()
    assert rep["ok"] and rep["database"]["integrity"] == "ok" and rep["database"]["users"] >= 1
    assert admin.get(f"/api/backups/{b['id']}/download").status_code == 200
    assert admin.post(f"/api/backups/{b['id']}/restore", json={}).status_code == 422
    marker = admin.post("/api/posts", json={"title": "Created after backup"}).json()["id"]
    assert admin.post(f"/api/backups/{b['id']}/restore", json={"confirm": "RESTORE"}).status_code == 200
    r = TestClient(app).post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"})
    assert r.status_code == 200
    c2 = TestClient(app); c2.post("/api/auth/login", json={"email": "root@test.dev", "password": "RootPass12345"})
    assert c2.get(f"/api/posts/{marker}").status_code == 404                       # data rolled back
    for _ in range(4):
        c2.headers["X-CSRF-Token"] = c2.get("/api/auth/me").json()["csrf"]; c2.post("/api/backups")
    assert len(c2.get("/api/backups").json()) <= 3                                 # retention enforced
    admin.cookies.clear(); admin.cookies.update(c2.cookies); admin.headers["X-CSRF-Token"] = c2.headers["X-CSRF-Token"]


def test_restore_needs_super_admin(admin, make_user):
    a = make_user("administrator")
    assert a.post("/api/backups").status_code == 201
    bid = a.get("/api/backups").json()[0]["id"]
    assert a.post(f"/api/backups/{bid}/restore", json={"confirm": "RESTORE"}).status_code == 403


# ---------------- misc system ----------------
def test_settings(admin):
    s = admin.put("/api/settings/mail", json={"smtp_host": "smtp.x.com", "smtp_pass": "topsecret"}).json()
    assert s["smtp_pass"] == "********" and admin.get("/api/settings/mail").json()["smtp_pass"] == "********"
    admin.put("/api/settings/mail", json={"smtp_pass": "********"})
    with SessionLocal() as db:
        assert util.get_group(db, "mail")["smtp_pass"] == "topsecret"
    admin.put("/api/settings/mail", json={"smtp_host": ""})
    assert admin.put("/api/settings/general", json={"nope": 1}).status_code == 422
    assert admin.put("/api/settings/general", json={"maintenance_mode": "yes"}).status_code == 422
    assert admin.get("/api/settings/unknown").status_code == 404


def test_health_logs_plugins_keys_webhooks(admin):
    h = admin.get("/api/system/health").json()
    assert h["database"]["ok"] and h["disk"]["percent"] > 0 and "publish_scheduled" in h["cron"]
    assert admin.get("/api/system/logs").status_code == 200
    ps = admin.get("/api/plugins").json()
    assert ps[0]["slug"] == "reading_time"
    assert admin.post("/api/plugins/reading_time/activate").json()["active"]
    assert "reading_time" in TestClient(app).get("/api/public/posts/public-story").json()
    admin.post("/api/plugins/reading_time/deactivate")
    assert "reading_time" not in TestClient(app).get("/api/public/posts/public-story").json()
    k = admin.post("/api/api-keys", json={"name": "site"}).json()
    c = TestClient(app)
    assert c.get("/api/v1/posts").status_code == 401
    assert c.get("/api/v1/posts", headers={"X-API-Key": k["key"]}).status_code == 200
    assert "key_hash" not in admin.get("/api/api-keys").text
    admin.delete(f"/api/api-keys/{k['id']}")
    assert c.get("/api/v1/posts", headers={"X-API-Key": k["key"]}).status_code == 401
    w = admin.post("/api/webhooks", json={"url": "https://example.com/hook", "events": ["post.published", "bogus"]}).json()
    assert w["events"] == ["post.published"] and "secret" not in w
    assert len(admin.get(f"/api/webhooks/{w['id']}/secret").json()["secret"]) == 32
    assert admin.post("/api/webhooks", json={"url": "ftp://x"}).status_code == 422
    assert admin.post("/api/system/cache/clear").status_code == 200


def test_privacy_and_retention(admin):
    c = TestClient(app)
    c.post("/api/public/contact", json={"name": "Gdpr", "email": "gdpr@x.com", "message": "please keep"})
    c.post("/api/public/subscribe", json={"email": "gdpr@x.com"})
    assert c.post("/api/public/consent", json={"choice": "accept"}).status_code == 200
    ex = admin.post("/api/privacy/export", json={"email": "gdpr@x.com"}).json()
    assert len(ex["contacts"]) == 1 and len(ex["subscriber"]) == 1
    er = admin.post("/api/privacy/erase", json={"email": "gdpr@x.com"}).json()
    assert er["contacts"] == 1 and er["subscribers"] == 1
    assert admin.post("/api/privacy/erase", json={"email": "root@test.dev"}).status_code == 400
    assert admin.get("/api/privacy/consent").json().get("accept", 0) >= 1
    jobs.run_jobs(force_retention=True)
    assert jobs.JOBS["retention"]["status"] == "ok"


def test_dashboard_and_security_headers(admin):
    d = admin.get("/api/analytics/dashboard").json()
    assert d["total_posts"] > 0 and "pending_comments" in d
    r = TestClient(app).get("/admin/")
    assert r.headers["x-frame-options"] == "DENY" and "script-src 'self'" in r.headers["content-security-policy"]
    assert TestClient(app).get("/api/posts").status_code == 401


def test_server_rendered_slugs(admin):
    admin.put("/api/settings/general", json={"site_url": "https://demo.example.com"})
    admin.post("/api/posts", json={"title": "SEO <b>Post</b>", "content": "body", "status": "published", "meta_desc": 'say "hi"', "slug": "seo-post"})
    admin.post("/api/pages", json={"title": "Terms", "status": "published", "content": "Para <script>alert(1)</script>\n\nSecond"})
    admin.post("/api/posts", json={"title": "Hidden draft", "slug": "hidden-draft"})
    c = TestClient(app)
    r = c.get("/seo-post")
    assert r.status_code == 200 and "<title>SEO &lt;b&gt;Post&lt;/b&gt;</title>" in r.text
    assert 'rel="canonical" href="https://demo.example.com/seo-post"' in r.text and "application/ld+json" in r.text and "&quot;hi&quot;" in r.text
    assert "</script><script>" not in r.text
    p = c.get("/terms")
    assert p.status_code == 200 and "<script>alert(1)</script>" not in p.text and "&lt;script&gt;" in p.text
    assert c.get("/hidden-draft").status_code == 404 and c.get("/nope/nested").status_code == 404

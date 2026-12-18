# Pressloom: a self-hosted CMS (FastAPI + SQLAlchemy + Alembic)

Admin panel, REST API and public blog in one deployable app.

## Run locally
```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # set SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD (ENV=development for local)
./run.sh                    # migrates the DB, starts on http://127.0.0.1:8010
python -m scripts.seed_demo # optional demo articles
```
Public site `/` · Admin `/admin/` · API docs `/api/docs` (development only) · Tests: `pytest`

## Deploy on the VPS (one subdomain per project)
1. Copy to `/var/www/pressloom`, create venv, `pip install -r requirements.txt`, write `.env` (ENV=production, strong SECRET_KEY, COOKIE_SECURE=1, TRUST_PROXY=1, SITE URL is set later in Admin → General Settings).
2. Add a DNS A record for `pressloom.pardeeplabs.com`, then install `deploy/nginx-pressloom.conf` and `deploy/pressloom.service`.
3. `sudo systemctl enable --now pressloom`, run certbot, sign in, **change the admin password**, set the Site URL.

## What is implemented
Posts/pages (revisions, compare, autosave, scheduling, workflow review/approve, trash, bulk, duplicate, translations, custom content types, import/export),
categories/tags (merge), media (type + magic-byte checks, image compression, replace, unused finder), nested menus, comments (spam rules, honeypot, replies),
contact inbox (CSV export, formula-injection safe), notifications, newsletter (SMTP), users + editable roles/permissions, SEO (redirects, sitemap.xml, robots.txt, RSS, Open Graph/Twitter/JSON-LD, SEO preview, broken-link checker),
privacy-friendly analytics, GDPR export/erase + consent log, security centre (scrypt passwords, lockout, rate limiting, CSRF, TOTP 2FA, sessions, force logout, IP block/allow, audit trail, scan),
backups (encrypted, retention, test-restore, restore), health/log/cron/email monitor, plugins (local folder), API keys, signed webhooks.

## Known limits (read before relying on them)
- Editor is Markdown with a toolbar, not a block editor. Public pages render a safe Markdown subset.
- Rate limiting and the job scheduler live in-process: run **one** worker.
- Automatic restore is SQLite only. Encrypted backups need the same SECRET_KEY.
- Email features need SMTP settings. Uptime/SSL checks are app-side, not an external monitor.
- Plugins run Python from the server's `plugins/` folder, so only install code you trust.
- Settings stored but not enforced by the server yet: page_cache, lazy_images, minify, auto_share, share_buttons, registration_open, sitemap_auto (sitemap is always live). Appearance settings are exposed at `/api/public/settings` for the front end to use.

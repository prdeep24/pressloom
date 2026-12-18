# Pressloom

**A self-hosted content management system with a full admin panel, REST API and public blog, built with FastAPI, SQLAlchemy and Alembic.**

[![Python](https://img.shields.io/badge/python-3.12-blue)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688)](https://fastapi.tiangolo.com/)
[![Tests](https://img.shields.io/badge/tests-27%20passing-brightgreen)](tests/test_api.py)
[![License: AGPL v3](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)

**Live demo:** <https://pressloom.pardeeplabs.com> · **Admin:** <https://pressloom.pardeeplabs.com/admin/>

<!-- Add screenshots to docs/screenshots/ and uncomment:
![Dashboard](docs/screenshots/dashboard.png)
![Post editor](docs/screenshots/editor.png)
![Public blog](docs/screenshots/blog.png)
-->

## Why this project

Most CMS tutorials stop at "create, read, update, delete". Pressloom goes further and covers what a production CMS needs: role-based permissions, editorial workflow, scheduled publishing, revision history, SEO output, GDPR tooling, encrypted backups and a security centre, all behind one deployable service with 27 automated tests.

## Features

| Area | What you get |
|---|---|
| **Content** | Posts and pages, Markdown editor with toolbar, autosave, revision history with diff and restore, scheduled publishing, trash and restore, bulk actions, duplicate, JSON import/export, custom content types, translations |
| **Editorial workflow** | Contributors submit drafts for review, editors approve or reject with a note |
| **Organisation** | Categories and tags (with merge), nested navigation menus, media library (replace, alt text, unused-file finder, image compression) |
| **Engagement** | Moderated comments with spam rules and a honeypot, contact inbox with CSV export, notifications, newsletter subscribers and campaigns |
| **SEO** | Redirect manager (301/302), `sitemap.xml`, `robots.txt` editor, RSS, Open Graph, Twitter Card and JSON-LD generated per page, SEO preview and score, broken-link checker |
| **Analytics** | Cookie-free page views, daily-rotating hashed visitor IDs, popular pages, referrers, live visitors |
| **Users and roles** | 7 built-in roles plus custom roles, 32 granular permissions (for example `posts.publish`, `users.delete`) editable from a matrix in the UI |
| **Security centre** | Login history, session list, force logout, IP block and allow lists (CIDR), TOTP two-factor auth, audit trail, one-click security scan |
| **Operations** | Encrypted backups with retention, test-restore and restore, health dashboard, application logs, cron job status, email delivery log |
| **Integrations** | API keys for a read-only public API, HMAC-signed webhooks, a plugin system with hooks |
| **Privacy** | Cookie consent banner and log, per-person data export and erasure, automatic data retention |

The admin panel has 29 sections and is plain HTML, CSS and JavaScript with no build step.

## Tech stack

- **Backend:** Python, FastAPI, SQLAlchemy 2.0, Alembic migrations
- **Database:** SQLite by default (tested); PostgreSQL can be selected through `DATABASE_URL` but has not been tested yet (see [Known limits](#known-limits))
- **Auth:** scrypt password hashing, signed session cookies, CSRF tokens, TOTP
- **Frontend:** vanilla JS admin panel and public blog served by the same app
- **Tests:** pytest with FastAPI's TestClient (27 tests)

## How it fits together

```
Browser ──► nginx (HTTPS) ──► Uvicorn (one worker)
                                 │
                 ┌───────────────┼────────────────┐
                 ▼               ▼                ▼
           /admin (static)   /api/* (JSON)   / (public blog)
                                 │
                       routers → SQLAlchemy → SQLite / PostgreSQL
                                 │
                   background scheduler (publish, backup, retention)
```

```
app/
  main.py          app setup, security headers, redirects, server-rendered SEO pages
  models.py        29 tables (users, content, comments, backups, audit logs, ...)
  security.py      password hashing, tokens, CSRF, TOTP, rate limiting, permissions
  deps.py          authentication and permission dependencies
  jobs.py          scheduler: scheduled posts, automatic backups, data retention
  routers/         auth, users, content, media, engage, seo, system, public
static/admin/      admin panel
static/site/       public blog
plugins/           drop-in plugins (example: reading_time)
alembic/           database migrations
tests/             pytest suite
deploy/            nginx and systemd examples
```

## Quick start

```bash
git clone https://github.com/prdeep24/pressloom.git
cd pressloom
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # set SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD; use ENV=development locally
./run.sh                 # applies migrations and starts http://127.0.0.1:8010
python -m scripts.seed_demo   # optional: load demo articles
```

- Public site: <http://127.0.0.1:8010/>
- Admin panel: <http://127.0.0.1:8010/admin/>
- API docs (development only): <http://127.0.0.1:8010/api/docs>

On the first start the admin account is created from `ADMIN_EMAIL` and `ADMIN_PASSWORD`. If no password is set, a random one is printed once in the server log.

Run the tests:

```bash
pytest
```

## Configuration

| Variable | Purpose | Default |
|---|---|---|
| `ENV` | `production` hides API docs and enforces a real secret | `development` |
| `SECRET_KEY` | Signs sessions and derives the backup encryption key. **Keep it safe.** | dev value (rejected in production) |
| `DATABASE_URL` | SQLAlchemy URL | SQLite file in `data/` |
| `DATA_DIR` | Database, uploads and backups | `./data` |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | First admin account (first start only) | none |
| `COOKIE_SECURE` | Mark cookies `Secure` (needs HTTPS) | on in production |
| `TRUST_PROXY` | Read the client IP from `X-Forwarded-For` (only behind your own proxy) | off |
| `MAX_UPLOAD_MB` | Upload size limit | `10` |
| `SCHEDULER` | Run background jobs in this process | `1` |

Site settings (site URL, SMTP, comments, backups, privacy) are managed in the admin panel.

## Roles

| Role | Can do |
|---|---|
| Super Admin | Everything, including restoring backups and managing roles |
| Administrator | Everything except restoring backups |
| Editor | All content, comments, media, menus, approvals |
| Author | Create and edit own posts, upload media |
| Contributor | Create drafts and submit them for review |
| SEO Manager | SEO tools and analytics |
| Moderator | Comments and contact messages |

Roles are editable, and custom roles can be created from the permission matrix.

## API

Everything the admin panel does goes through the JSON API under `/api`. Session-based endpoints require login and a CSRF token. A read-only public API is available with an API key created in the admin panel:

```bash
curl -H "X-API-Key: pl_..." https://pressloom.pardeeplabs.com/api/v1/posts
curl -H "X-API-Key: pl_..." https://pressloom.pardeeplabs.com/api/v1/posts/my-post-slug
```

Public endpoints (no auth, rate limited): `/api/public/posts`, `/api/public/pages/{slug}`, comments, contact form, newsletter subscribe, plus `/sitemap.xml`, `/robots.txt` and `/rss.xml`. Webhook deliveries carry an `X-Pressloom-Signature: sha256=...` header so receivers can verify them.

## Security design

- Passwords hashed with scrypt; account lockout after repeated failures; login rate limiting
- HttpOnly, SameSite session cookies that can be revoked server-side; CSRF token bound to the session
- Optional TOTP two-factor authentication
- Content Security Policy for the admin panel and uploads, plus `nosniff`, frame and referrer headers
- Uploads checked by extension allowlist and file signature; SVG is rejected; files are served in a sandbox
- User-generated text is escaped in the admin panel; CSV exports are protected against formula injection
- API keys stored only as hashes; webhook payloads signed with HMAC-SHA256
- Backups encrypted at rest and checksum-verified before use
- Broken-link checker refuses to probe private network addresses (SSRF guard)
- Admin actions written to an audit trail

## Deployment

A working setup is a Python virtual environment, one Uvicorn worker managed by systemd, and nginx with a Let's Encrypt certificate. Example files are in [`deploy/`](deploy/).

1. Copy the project to `/var/www/pressloom`, create a venv and install the requirements.
2. Create `.env` with `ENV=production`, a strong `SECRET_KEY`, `COOKIE_SECURE=1` and `TRUST_PROXY=1`.
3. Install `deploy/pressloom.service` and `deploy/nginx-pressloom.conf`, then run certbot.
4. Sign in, change the admin password, turn on 2FA and set the site URL in General Settings.

## Known limits

- The editor is Markdown with a toolbar, not a block editor.
- Rate limiting and the scheduler run inside the process, so run a single worker.
- Developed and tested on Python 3.12 with SQLite. PostgreSQL is untested.
- Automatic restore supports SQLite only; encrypted backups need the same `SECRET_KEY`.
- Email features need SMTP settings.
- Uptime and SSL checks are measured from the app itself, not an external monitor.
- Plugins execute Python from the server's `plugins/` folder, so install only code you trust.
- Some settings are stored but not enforced yet: `page_cache`, `lazy_images`, `minify`, `auto_share`, `share_buttons`, `registration_open`.

## Roadmap

- Block-style editor
- PostgreSQL restore from the admin panel
- Enforce the remaining performance and sharing settings
- Redis-backed rate limiting for multi-worker deployments

## License

Pressloom is released under the **GNU Affero General Public License v3.0**. See [LICENSE](LICENSE). You are free to use, study and modify it; if you run a modified version as a network service, you must make your source available under the same license.

For a commercial license without the AGPL obligations, contact the author via GitHub.

## Author

Built by [@prdeep24](https://github.com/prdeep24) as a portfolio project.

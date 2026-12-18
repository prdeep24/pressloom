#!/usr/bin/env bash
# Wipes and re-seeds the demo instance. Run as root, for example from cron:
#   0 */3 * * * /var/www/pressloom/deploy/reset-demo.sh >> /var/log/pressloom-demo-reset.log 2>&1
set -euo pipefail
APP=/var/www/pressloom
set -a; . "$APP/.env.demo"; set +a
: "${DATA_DIR:?DATA_DIR missing in .env.demo}"
case "$DATA_DIR" in /var/www/pressloom-demo/*) ;; *) echo "refusing to wipe $DATA_DIR"; exit 1 ;; esac
systemctl stop pressloom-demo
rm -rf "$DATA_DIR"
mkdir -p "$DATA_DIR"
chown -R www-data:www-data "$(dirname "$DATA_DIR")"
runuser -u www-data -- bash -c "cd $APP && set -a && . ./.env.demo && set +a && venv/bin/alembic upgrade head && venv/bin/python -m scripts.seed_demo"
systemctl start pressloom-demo
echo "$(date -u +%FT%TZ) demo reset"

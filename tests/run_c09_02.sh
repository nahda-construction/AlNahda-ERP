#!/usr/bin/env bash
# Disposable loopback PostgreSQL and HTTP, bound only to loopback.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
[[ $EUID != 0 ]]
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
export PGTZ=UTC TZ=UTC
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
unset PGHOSTADDR PGOPTIONS PGSERVICE PGSERVICEFILE PGHOST PGPORT PGPASSWORD PYTHONOPTIMIZE GUNICORN_CMD_ARGS
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
git rev-parse HEAD HEAD^{tree}
git diff --check HEAD
date -u
CO_DIR=$(mktemp -d /tmp/nahda-co.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$CO_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$CO_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$CO_DIR"
    echo 'Removed temporary cluster and synthetic browser profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export CO_DIR HOME="$CO_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

suffix=$(openssl rand -hex 6)
POSTGRES_PORT=$(local_port)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_co_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$CO_DIR/pw"
"$PG_BIN/initdb" -D "$CO_DIR/db" --username="$POSTGRES_USER" --pwfile="$CO_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$CO_DIR/pw"
"$PG_BIN/pg_ctl" -D "$CO_DIR/db" -l "$CO_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $CO_DIR -c jit=off -c cluster_name=nahda-co-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$CO_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
CO_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=tests.c09_02.settings
export CO_SETUP=1 CO_PASSWORD CO_URL="http://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
CO_DB_SECRET=$(openssl rand -hex 24)
export CO_DB_SECRET
export CO_ISSUER=$(openssl rand -hex 24)
"$ERP_PYTHON" -m tests.c09_02.seed
( export POSTGRES_USER=co_issuer POSTGRES_PASSWORD="$CO_ISSUER"; unset CO_ISSUER CO_DB_SECRET CO_PASSWORD DJANGO_SECRET_KEY; exec "$ERP_PYTHON" -m tests.c09_02.issue )
unset CO_ISSUER
"$ERP_PYTHON" -m tests.c09_02.seed freeze

(
    export POSTGRES_USER=co_web POSTGRES_PASSWORD="$CO_DB_SECRET" CO_SETUP=0 DJANGO_SETTINGS_MODULE=tests.c09_02.settings
    unset CO_PASSWORD CO_DB_SECRET
    exec "$ERP_PYTHON" -m gunicorn tests.c09_02.web:application \
        --bind "127.0.0.1:$web_port" --workers 2 --preload --log-level warning
) &
web_pid=$!
"$ERP_PYTHON" - "$web_port" "$web_pid" <<'PY'
import os
import socket
import sys
import time

for _ in range(100):
    os.kill(int(sys.argv[2]), 0)
    try:
        with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2):
            break
    except ConnectionRefusedError:
        time.sleep(0.1)
else:
    raise SystemExit("Local C09-02 server did not start")
PY
"$ERP_PYTHON" -m tests.c09_02.browser

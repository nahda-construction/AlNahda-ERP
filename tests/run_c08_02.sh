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
CPM_DIR=$(mktemp -d /tmp/nahda-cpm.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$CPM_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$CPM_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$CPM_DIR"
    echo 'Removed temporary cluster and synthetic browser profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export CPM_DIR HOME="$CPM_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

suffix=$(openssl rand -hex 6)
POSTGRES_PORT=$(local_port)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_cpm_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$CPM_DIR/pw"
"$PG_BIN/initdb" -D "$CPM_DIR/db" --username="$POSTGRES_USER" --pwfile="$CPM_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$CPM_DIR/pw"
"$PG_BIN/pg_ctl" -D "$CPM_DIR/db" -l "$CPM_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $CPM_DIR -c jit=off -c cluster_name=nahda-cpm-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$CPM_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
CPM_WEB_PASSWORD=$(openssl rand -hex 24)
CPM_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=tests.c08_01.settings
export CPM_SETUP=1 CPM_PASSWORD CPM_WEB_PASSWORD CPM_URL="http://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c08_01.setup
"$ERP_PYTHON" -m tests.c08_02.plan
# Replay C05-02 prerequisites on their own disposable clusters. Only a sealed
# approved packet leaves the valuation cluster before it is destroyed.
(
unset CPM_PASSWORD CPM_WEB_PASSWORD
VALUATION_DIR=$(mktemp -d /tmp/nahda-valuation.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$VALUATION_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$VALUATION_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$VALUATION_DIR"
    echo 'Removed temporary cluster and synthetic browser profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export VALUATION_DIR HOME="$VALUATION_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

export NODE_OPTIONS="--require=$PWD/tests/c01_13/local.cjs"
source tests/c05_02/sources.sh
suffix=$(openssl rand -hex 6)
POSTGRES_PORT=5432
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_valuation_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$VALUATION_DIR/pw"
"$PG_BIN/initdb" -D "$VALUATION_DIR/db" --username="$POSTGRES_USER" --pwfile="$VALUATION_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$VALUATION_DIR/pw"
"$PG_BIN/pg_ctl" -D "$VALUATION_DIR/db" -l "$VALUATION_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $VALUATION_DIR -c jit=off -c cluster_name=nahda-valuation-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$VALUATION_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
VALUATION_WEB_PASSWORD=$(openssl rand -hex 24)
VALUATION_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=tests.c05_03.settings
export CORRECTION_LAB=1 EXPENSE_CONTROL_LAB=1
export VALUATION_SETUP=1 VALUATION_PASSWORD VALUATION_WEB_PASSWORD VALUATION_URL="http://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c05_03.setup
export PGTZ=UTC TZ=UTC
"$ERP_PYTHON" -m tests.c05_02.nodes
(
    export POSTGRES_DB="erp_durable_$suffix" DJANGO_SETTINGS_MODULE=config.settings
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$VALUATION_DIR" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" "$POSTGRES_DB"
    "$ERP_PYTHON" -m tests.c05_02.order
)
"$ERP_PYTHON" -m tests.c05_02.publish

export POSTGRES_USER=valuation_web POSTGRES_PASSWORD="$VALUATION_WEB_PASSWORD" VALUATION_SETUP=0
unset VALUATION_WEB_PASSWORD VALUATION_PASSWORD
"$ERP_PYTHON" -m tests.c08_02.cost
)
EP_PASSWORD=$(openssl rand -hex 24)
export EP_PASSWORD
"$ERP_PYTHON" -m tests.c08_02.seed

(
    export POSTGRES_USER=ep_web POSTGRES_PASSWORD="$EP_PASSWORD" CPM_SETUP=0 DJANGO_SETTINGS_MODULE=tests.c08_02.settings
    unset CPM_WEB_PASSWORD CPM_PASSWORD EP_PASSWORD
    exec "$ERP_PYTHON" -m gunicorn tests.c08_02.web:application \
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
    raise SystemExit("Local C08-02 server did not start")
PY
"$ERP_PYTHON" -m tests.c08_02.browser

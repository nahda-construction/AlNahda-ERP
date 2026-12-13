#!/usr/bin/env bash
# Disposable loopback PostgreSQL and HTTP, bound only to loopback.
set -euo pipefail
: "${C08_ZIP:?Set C08_ZIP to the approved synthetic ZIP outside Git}"
C08_ZIP=$(realpath -e -- "$C08_ZIP")
export C08_ZIP
[[ -f "$C08_ZIP" && -r "$C08_ZIP" ]]
[[ $(stat -c %s -- "$C08_ZIP") == 9134 ]]
digest=$(sha256sum <"$C08_ZIP")
[[ ${digest%% *} == 080126d99ca89c9db38140bcd99014031e763d52dcd83058fed7890600f05a6f ]]
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
[[ "$C08_ZIP" != "$PWD/"* ]]
umask 077
[[ $EUID != 0 ]]
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
unset PGHOSTADDR PGOPTIONS PGSERVICE PGSERVICEFILE PGHOST PGPORT PGPASSWORD PYTHONOPTIMIZE GUNICORN_CMD_ARGS
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
git rev-parse HEAD HEAD^{tree}
git diff --check HEAD
date -u
C08_DIR=$(mktemp -d /tmp/nahda-quality08.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$C08_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$C08_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$C08_DIR"
    echo 'Removed temporary cluster and synthetic browser profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export C08_DIR HOME="$C08_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

suffix=$(openssl rand -hex 6)
POSTGRES_PORT=$(local_port)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_c08_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$C08_DIR/pw"
"$PG_BIN/initdb" -D "$C08_DIR/db" --username="$POSTGRES_USER" --pwfile="$C08_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$C08_DIR/pw"
"$PG_BIN/pg_ctl" -D "$C08_DIR/db" -l "$C08_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $C08_DIR -c jit=off -c cluster_name=nahda-quality08-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$C08_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
C08_WEB_PASSWORD=$(openssl rand -hex 24)
C08_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=tests.c08_04.settings
export C08_SETUP=1 C08_PASSWORD C08_WEB_PASSWORD C08_URL="http://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c08_04.setup
(
    export POSTGRES_USER=quality_web POSTGRES_PASSWORD="$C08_WEB_PASSWORD" C08_SETUP=0
    unset C08_WEB_PASSWORD C08_PASSWORD C08_ZIP
    exec "$ERP_PYTHON" -m gunicorn tests.c08_04.web:application \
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
    raise SystemExit("Local C08-04 server did not start")
PY
"$ERP_PYTHON" -m tests.c08_04.check
"$ERP_PYTHON" -m tests.c08_04.browser

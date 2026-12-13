#!/usr/bin/env bash
# Disposable loopback PostgreSQL and HTTPS. No existing cluster, profile or trust store.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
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
C03_DIR=$(mktemp -d /tmp/nahda-c03.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$C03_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$C03_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$C03_DIR"
    echo 'Removed temporary cluster, synthetic files, keys and browser trust profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export C03_DIR HOME="$C03_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

suffix=$(openssl rand -hex 6)
POSTGRES_PORT=$(local_port)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_c03_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$C03_DIR/pw"
"$PG_BIN/initdb" -D "$C03_DIR/db" --username="$POSTGRES_USER" --pwfile="$C03_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$C03_DIR/pw"
"$PG_BIN/pg_ctl" -D "$C03_DIR/db" -l "$C03_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $C03_DIR -c jit=off -c cluster_name=nahda-c03-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$C03_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"

(
    cd "$C03_DIR"
    openssl req -new -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=C03 Local Test CA' \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign' \
        -keyout ca.key -out ca.pem 2>ca.log
    openssl req -new -nodes -newkey rsa:2048 -subj '/CN=127.0.0.1' \
        -keyout server.key -out server.csr 2>leaf.log
    printf '%s\n' 'subjectAltName=IP:127.0.0.1' 'basicConstraints=critical,CA:FALSE' \
        'extendedKeyUsage=serverAuth' > leaf.ext
    openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
        -days 1 -extfile leaf.ext -out server.pem
    rm ca.key
    # Chromium uses different per-user NSS locations depending on its version.
    for db in "$HOME/.pki/nssdb" "$XDG_DATA_HOME/pki/nssdb"; do
        mkdir -p "$db"
        certutil -N --empty-password -d "sql:$db"
        certutil -A -n c03-ca -t 'C,,' -i ca.pem -d "sql:$db"
    done
)
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
C03_WEB_PASSWORD=$(openssl rand -hex 24)
C03_PASSWORD=$(openssl rand -hex 24)
C03_KEY=$(openssl rand -hex 32)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=config.c10_03_lab_settings
export C03_SETUP=1 C03_PASSWORD C03_KEY C03_WEB_PASSWORD C03_URL="https://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c10_03_browser seed
(
    export POSTGRES_USER=c03_web POSTGRES_PASSWORD="$C03_WEB_PASSWORD" C03_SETUP=0
    unset C03_WEB_PASSWORD C03_PASSWORD
    exec "$ERP_PYTHON" -m gunicorn apps.access_control.synthetic_c10.identity:application \
        --bind "127.0.0.1:$web_port" --keyfile "$C03_DIR/server.key" --certfile "$C03_DIR/server.pem" \
        --workers 2 --preload --log-level warning
) &
web_pid=$!
"$ERP_PYTHON" - "$web_port" <<'PY'
import os
import socket
import ssl
import sys
import time

ctx = ssl.create_default_context(cafile=os.path.join(os.environ['C03_DIR'], 'ca.pem'))
for _ in range(100):
    try:
        with socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=5) as raw:
            with ctx.wrap_socket(raw, server_hostname='127.0.0.1') as tls:
                print("Verified local certificate chain and IP", tls.version())
        break
    except ConnectionRefusedError:
        time.sleep(0.1)
else:
    raise SystemExit("Local HTTPS did not start")
PY
"$ERP_PYTHON" -m tests.c10_03_browser run

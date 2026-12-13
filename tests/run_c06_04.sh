#!/usr/bin/env bash
# C06-04 isolated test harness. The database and server listen only on loopback.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
: "${ERP_PYTHON:=python}"
: "${FLOW_CHROMIUM:=/usr/bin/chromium}"
export FLOW_CHROMIUM PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
unset PGHOSTADDR PGOPTIONS PGSERVICE PGSERVICEFILE PGHOST PGPORT PGPASSWORD PYTHONOPTIMIZE GUNICORN_CMD_ARGS

docker_local() {
    env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
        docker --host=unix:///var/run/docker.sock "$@"
}

stamp="$(openssl rand -hex 6)"
image=postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328
container_name="nahda-c604-$stamp"
C604_LAB_DIR="$(mktemp -d /tmp/nahda-c604.XXXXXXXX)"
export C604_LAB_DIR
export XDG_CONFIG_HOME="$C604_LAB_DIR/config" XDG_DATA_HOME="$C604_LAB_DIR/data" XDG_CACHE_HOME="$C604_LAB_DIR/cache"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME"
web_pid=
container_id=
cleanup() {
    local status=$?
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" 2>/dev/null || true
    fi
    if [[ -n "$container_id" ]]; then
        docker_local rm -f -v "$container_id" >/dev/null || status=1
    fi
    rm -rf -- "$C604_LAB_DIR"
    if [[ $status == 0 ]]; then
        echo 'Removed disposable C06-04 cluster, browser profile and scratch files'
    fi
    date -u
    exit "$status"
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
local_port() {
    "$ERP_PYTHON" -c 'import socket; sock=socket.socket(); sock.bind(("127.0.0.1",0)); print(sock.getsockname()[1])'
}

export POSTGRES_HOST=127.0.0.1 POSTGRES_DB="erp_c604_$stamp" POSTGRES_USER=erp_synthetic
POSTGRES_PORT="$(local_port)"
web_port="$(local_port)"
while [[ "$web_port" == "$POSTGRES_PORT" ]]; do
    web_port="$(local_port)"
done
POSTGRES_PASSWORD="$(openssl rand -hex 24)"
C604_WEB_PASSWORD="$(openssl rand -hex 24)"
C604_PASSWORD="$(openssl rand -hex 24)"
DJANGO_SECRET_KEY="$(openssl rand -hex 32)"
export POSTGRES_PORT POSTGRES_PASSWORD C604_WEB_PASSWORD C604_PASSWORD DJANGO_SECRET_KEY
export C604_SETUP=1 C604_URL="http://127.0.0.1:$web_port" DJANGO_SETTINGS_MODULE=tests.c06_04.settings

git rev-parse HEAD 'HEAD^{tree}'
git diff --check HEAD
if [[ -n "${C604_EXPECTED_HEAD:-}" ]]; then
    [[ "$(git rev-parse HEAD)" == "$C604_EXPECTED_HEAD" ]]
    [[ -z "$(git status --porcelain)" ]]
fi
date -u
"$FLOW_CHROMIUM" --version
DJANGO_SETTINGS_MODULE=config.settings "$ERP_PYTHON" - <<'PYROUTES'
import django
from django.db.backends.postgresql.base import DatabaseWrapper
from django.urls import NoReverseMatch, reverse


def reject_connection(*args, **kwargs):
    raise AssertionError("Ordinary settings isolation check must never connect to the database")


DatabaseWrapper.get_new_connection = reject_connection
django.setup()
for name in ("c604-index", "c604-import", "c604-archive", "c604-check"):
    try:
        reverse(name, args=["0" * 64] if name.endswith(("archive", "check")) else [])
    except NoReverseMatch:
        continue
    raise AssertionError("C06-04 route exposed in ordinary settings: " + name)
print("PASS ordinary settings expose no C06-04 routes")
PYROUTES
container_id="$(docker_local run -d --rm --name "$container_name" --network host \
    --tmpfs /var/lib/postgresql --tmpfs /var/run/postgresql \
    -e POSTGRES_DB -e POSTGRES_USER -e POSTGRES_PASSWORD \
    -e 'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust' \
    "$image" -p "$POSTGRES_PORT" -c listen_addresses=127.0.0.1 \
    -c "cluster_name=$container_name" -c jit=off)"

"$ERP_PYTHON" - <<'PY'
import os
import time

import psycopg

for _ in range(100):
    try:
        with psycopg.connect(
            host=os.environ["POSTGRES_HOST"], port=os.environ["POSTGRES_PORT"],
            dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"], connect_timeout=2,
        ) as db:
            version, addr, name = db.execute("""
                SELECT current_setting('server_version_num')::int,
                       host(inet_server_addr()), current_setting('cluster_name')
            """).fetchone()
            assert version // 10000 == 18 and addr == '127.0.0.1'
            assert name == 'nahda-c604-' + os.environ["POSTGRES_DB"][-12:]
            break
    except psycopg.OperationalError:
        time.sleep(0.1)
else:
    raise SystemExit("Disposable PostgreSQL did not start")
PY
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c06_04.setup seed
(
    export POSTGRES_USER=c604_web POSTGRES_PASSWORD="$C604_WEB_PASSWORD" C604_SETUP=0
    unset C604_WEB_PASSWORD C604_PASSWORD
    exec "$ERP_PYTHON" -m gunicorn config.wsgi:application \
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
    raise SystemExit("C06-04 loopback server did not start")
PY

"$ERP_PYTHON" -m tests.c06_04.probe
"$ERP_PYTHON" -m tests.c06_04.browser
"$ERP_PYTHON" -m tests.c06_04.setup verify

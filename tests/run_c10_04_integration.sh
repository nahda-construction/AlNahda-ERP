#!/usr/bin/env bash
# One process, one fresh local cluster. Django pins the server port. Serialize clean clusters.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}" PG_BIN
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
date -u
git rev-parse HEAD HEAD^{tree}
root=$(mktemp -d)
cleanup() {
    if [[ -f "$root/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$root/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$root"
    echo "Removed C10-04 scratch cluster, private root and temporary TLS pair"
    date -u
}
trap cleanup EXIT
suffix=$(openssl rand -hex 6)
port=5432
exec 9>"${TMPDIR:-/tmp}/c10-04-$UID.lock"
flock -w 600 9
export POSTGRES_DB=erp_api_$suffix POSTGRES_USER=erp_synthetic
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT="$port"
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings
export ERP_PRIVATE_ROOT="$root/files"
mkdir "$ERP_PRIVATE_ROOT"
printf '%s\n' "$POSTGRES_PASSWORD" > "$root/pw"
"$PG_BIN/initdb" -D "$root/db" --username="$POSTGRES_USER" --pwfile="$root/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$root/pw"
"$PG_BIN/pg_ctl" -D "$root/db" -l "$root/server.log" -w \
    -o "-h 127.0.0.1 -p $port -k $root -c jit=off -c cluster_name=c10-api-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$root" -p "$port" -U "$POSTGRES_USER" "$POSTGRES_DB"
"$ERP_PYTHON" -m tests.c10_04_integration_acceptance
"$ERP_PYTHON" manage.py test --noinput tests.test_s1_11_internal_api tests.test_s1_11_api_concurrency

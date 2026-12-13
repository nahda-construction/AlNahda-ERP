#!/usr/bin/env bash
# Native PG18 only. Each invocation of scenario owns a fresh, disposable cluster.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export PG_BIN FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
git rev-parse HEAD HEAD^{tree}
git diff --check HEAD
date -u

scenario() (
    label=$1
    echo "Fresh native PG18 scenario $label"
    scratch=$(mktemp -d)
    cleanup() {
        if [[ -f "$scratch/data/postmaster.pid" ]]; then
            "$PG_BIN/pg_ctl" -D "$scratch/data" -m fast -w stop || exit 1
        fi
        rm -rf -- "$scratch"
        echo "Removed temporary cluster $label"
    }
    trap cleanup EXIT
    suffix=$(openssl rand -hex 6)
    echo "Disposable cluster nahda-oc-$suffix"
    export POSTGRES_DB=erp_oc_$suffix POSTGRES_USER=erp_synthetic
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432
    export POSTGRES_PASSWORD=$(openssl rand -hex 24)
    export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings
    printf '%s\n' "$POSTGRES_PASSWORD" > "$scratch/pw"
    "$PG_BIN/initdb" -D "$scratch/data" --username="$POSTGRES_USER" --pwfile="$scratch/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$scratch/pw"
    "$PG_BIN/pg_ctl" -D "$scratch/data" -l "$scratch/server.log" -w \
        -o "-h 127.0.0.1 -p 5432 -k $scratch -c jit=off -c cluster_name=nahda-oc-$suffix" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$scratch" -p 5432 -U "$POSTGRES_USER" "$POSTGRES_DB"

    "$ERP_PYTHON" -m tests.c11_browser
)
scenario trial

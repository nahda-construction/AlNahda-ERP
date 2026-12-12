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

scenario() (
    label=$1
    unset FLOW_OWNER_CURRENT_BACKFILL FLOW_OWNER_LIFECYCLE_BARRIER ERP_STAGING_PROGRESS_REPORTS
    unset ERP_STAGING_PROGRESS_SCOPE ERP_STAGING_PROGRESS_OWNER_PROJECTION C04_SCOPE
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
    export POSTGRES_DB=erp_progress_stage_$suffix POSTGRES_USER=erp_synthetic
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432
    export POSTGRES_PASSWORD=$(openssl rand -hex 24)
    export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings
    printf '%s\n' "$POSTGRES_PASSWORD" > "$scratch/pw"
    "$PG_BIN/initdb" -D "$scratch/data" --username="$POSTGRES_USER" --pwfile="$scratch/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$scratch/pw"
    "$PG_BIN/pg_ctl" -D "$scratch/data" -l "$scratch/server.log" -w \
        -o "-h 127.0.0.1 -p 5432 -k $scratch -c jit=off -c cluster_name=c04a-$suffix" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$scratch" -p 5432 -U "$POSTGRES_USER" "$POSTGRES_DB"

    case "$label" in
        two-origins)
            # The witness checks the cluster identity and empty public schema before migrating.
            "$ERP_PYTHON" -m tests.c04a_owner_two_origins_browser ;;
        staging|backfill)
            # Original integrated #68/#82/#83 lifecycle including independent approval/publication.
            # The printer assertions use the installed Arabic font and Poppler tools.
            "$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
            if [[ "$label" == backfill ]]; then
                "$ERP_PYTHON" manage.py migrate progress_reports 0010 --noinput --verbosity 0
                export FLOW_OWNER_CURRENT_BACKFILL=1
            fi
            "$ERP_PYTHON" -m tests.staging_progress_browser ;;
    esac
)
case "${1:-}" in
    "") scenario two-origins ;;
    --regressions) scenario staging ;;
    --backfill) scenario backfill ;;
    *) exit 2 ;;
esac

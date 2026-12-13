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
    export POSTGRES_USER=erp_synthetic
    if [[ "$label" == source ]]; then
        export POSTGRES_DB=erp_technical_history_$suffix
        cluster=c03b-$suffix
    else
        export POSTGRES_DB=erp_progress_stage_$suffix
        cluster=c04a-$suffix
    fi
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432
    export POSTGRES_PASSWORD=$(openssl rand -hex 24)
    export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings
    printf '%s\n' "$POSTGRES_PASSWORD" > "$scratch/pw"
    "$PG_BIN/initdb" -D "$scratch/data" --username="$POSTGRES_USER" --pwfile="$scratch/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$scratch/pw"
    "$PG_BIN/pg_ctl" -D "$scratch/data" -l "$scratch/server.log" -w \
        -o "-h 127.0.0.1 -p 5432 -k $scratch -c jit=off -c cluster_name=$cluster" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$scratch" -p 5432 -U "$POSTGRES_USER" "$POSTGRES_DB"

    "$ERP_PYTHON" -m tests.c04a_source_evidence_lab_browser "$label" "$handoff" "$round" "${pin:-}"
)
case "${1:-}" in
    "")
        handoff=$(mktemp -d)
        trap 'rm -rf -- "$handoff"' EXIT
        round=$(openssl rand -hex 24)
        openssl genpkey -algorithm ED25519 -out "$handoff/private.pem"
        openssl pkey -in "$handoff/private.pem" -pubout -out "$handoff/verify.pem"
        pin=$(sha256sum "$handoff/verify.pem" | cut -d' ' -f1)
        scenario source
        test ! -e "$handoff/private.pem"
        scenario target ;;
    --regressions)
        bash tests/run_c03b_technical_draft_writer_browser.sh --two-items
        bash tests/run_c04a_owner_two_origins_browser.sh
        bash tests/run_c04a_owner_two_origins_browser.sh --regressions ;;
    *) exit 2 ;;
esac

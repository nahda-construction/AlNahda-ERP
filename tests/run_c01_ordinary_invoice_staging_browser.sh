#!/usr/bin/env bash
# Native PostgreSQL 18, unprivileged local user. No existing cluster or service.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
git rev-parse HEAD HEAD^{tree}
git diff --check HEAD

scenario() (
    label=$1
    echo "Fresh PG18 scenario $label"
    root=$(mktemp -d)
    cleanup() {
        if [[ -f "$root/data/postmaster.pid" ]]; then
            "$PG_BIN/pg_ctl" -D "$root/data" -m fast -w stop || exit 1
        fi
        rm -rf -- "$root"
        echo "Removed temporary cluster $label"
    }
    trap cleanup EXIT
    export POSTGRES_DB=erp_${prefix}_$(openssl rand -hex 6)
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432 POSTGRES_USER=erp_synthetic
    export POSTGRES_PASSWORD=$(openssl rand -hex 24)
    export DJANGO_SECRET_KEY=$(openssl rand -hex 32)
    export DJANGO_SETTINGS_MODULE=config.settings
    printf '%s\n' "$POSTGRES_PASSWORD" > "$root/pw"
    "$PG_BIN/initdb" -D "$root/data" --username="$POSTGRES_USER" --pwfile="$root/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$root/pw"
    "$PG_BIN/pg_ctl" -D "$root/data" -l "$root/server.log" -w \
        -o "-h 127.0.0.1 -p 5432 -k $root -c jit=off" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$root" -p 5432 -U "$POSTGRES_USER" "$POSTGRES_DB"
    "$ERP_PYTHON" -m tests.c01_ordinary_invoice_staging_browser "$label"
    if [[ "$label" == multi ]]; then
        "$ERP_PYTHON" manage.py test --noinput tests.test_c01_ordinary_invoice_staging \
            tests.test_s1_05_http tests.test_c01a_multiline_invoice_review tests.test_c01b_direct_goods \
            tests.test_c01b_two_inspections tests.test_c01b_formal_goods_invoice
    fi
)
if (($# == 0)); then set -- service multi formal direct loss multi-pair formal-team direct-pair service-team; fi
for label in "$@"; do
    case "$label" in
        service|service-team) prefix=direct_purchase ;;
        multi|loss|multi-pair) prefix=ml ;;
        formal|formal-team) prefix=gr ;;
        direct|direct-pair) prefix=dg ;;
        *) exit 2 ;;
    esac
    scenario "$label"
done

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
    export POSTGRES_DB=erp_gr_$(openssl rand -hex 6)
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
    case "$label" in
        order) "$ERP_PYTHON" -m tests.c01b_formal_order_inspection_browser ;;
        main|prior) "$ERP_PYTHON" -m tests.c01b_formal_goods_invoice_browser "$label" ;;
        valid|overA|overB|loss)
            "$ERP_PYTHON" -m tests.c01b_two_inspections_browser "$label"
            if [[ $label == valid ]]; then
                "$ERP_PYTHON" manage.py test --noinput tests.test_c01b_two_inspections \
                    tests.test_c01b_formal_goods_invoice tests.test_c01b_formal_order_inspection \
                    tests.test_c01b_goods_receipt_read
            fi ;;
        *) exit 2 ;;
    esac
)
if (($# == 0)); then set -- valid overA overB loss order main prior; fi
for label in "$@"; do scenario "$label"; done

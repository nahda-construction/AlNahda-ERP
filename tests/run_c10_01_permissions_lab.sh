#!/usr/bin/env bash
# Unprivileged local PG18. Each scenario gets an independent cluster.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
: "${ERP_PYTHON:=python}"
: "${PG_BIN:=$(pg_config --bindir)}"
export ERP_PYTHON PG_BIN FLOW_CHROMIUM="${FLOW_CHROMIUM:-/usr/bin/chromium}"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
unset PGHOSTADDR PGOPTIONS PGSERVICE PGSERVICEFILE PGHOST PGPORT PGPASSWORD PYTHONOPTIMIZE
[[ $("$PG_BIN/postgres" -V) == "postgres (PostgreSQL) 18."* ]]
git rev-parse HEAD HEAD^{tree}
git diff --check HEAD

install_fixture() {
    C10_WEB_PASSWORD="$web_password" "$ERP_PYTHON" - <<'PY'
import os
from pathlib import Path

import psycopg
from psycopg import sql

env = os.environ
with psycopg.connect(host="127.0.0.1", port=env["POSTGRES_PORT"], dbname=env["POSTGRES_DB"],
                     user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"]) as db:
    db.execute(sql.SQL("CREATE ROLE c10_web LOGIN NOINHERIT PASSWORD {}").format(
        sql.Literal(env["C10_WEB_PASSWORD"])))
    db.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(env["POSTGRES_DB"])))
    db.execute("""
        GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO c10_web;
        GRANT SELECT ON auth_user, auth_group, auth_user_groups, auth_permission,
            auth_user_user_permissions, auth_group_permissions, django_content_type,
            access_control_projectaccess, access_control_projectaccessevent,
            projects_project, projects_worknode TO c10_web;
        GRANT SELECT, INSERT ON test_transactions_testtransaction,
            test_transactions_testtransactionline, test_transactions_auditevent,
            test_transactions_idempotencyrecord TO c10_web;
        -- Native line trigger locks its parent FOR SHARE. One UPDATE column is required.
        -- The status constraint keeps approved_at NULL for drafts.
        GRANT UPDATE (approved_at) ON test_transactions_testtransaction TO c10_web;
        GRANT UPDATE (test_transaction_id, status, response_body, response_status)
            ON test_transactions_idempotencyrecord TO c10_web;
    """)
    db.execute(Path("tests/fixtures/c10_01_permissions_lab.sql").read_text())
PY
}

scenario() (
    label=$1
    echo "Fresh PG18 scenario $label"
    scratch=$(mktemp -d /tmp/nahda-c10.XXXXXXXX)
    cleanup() {
        if [[ -f "$scratch/data/postmaster.pid" ]]; then
            "$PG_BIN/pg_ctl" -D "$scratch/data" -m fast -w stop || exit 1
        fi
        rm -rf -- "$scratch"
        echo "Removed temporary cluster $label"
    }
    trap cleanup EXIT
    suffix=$(openssl rand -hex 6)
    POSTGRES_PASSWORD=$(openssl rand -hex 24)
    DJANGO_SECRET_KEY=$(openssl rand -hex 32)
    C10_PASSWORD=$(openssl rand -hex 18)
    web_password=$(openssl rand -hex 24)
    export POSTGRES_PASSWORD DJANGO_SECRET_KEY C10_PASSWORD
    export POSTGRES_DB="erp_c10_$suffix" POSTGRES_HOST=127.0.0.1 POSTGRES_USER=erp_synthetic
    export DJANGO_SETTINGS_MODULE=config.c10_01_permissions_lab_settings C10_SETUP=1
    printf '%s\n' "$POSTGRES_PASSWORD" > "$scratch/pw"
    "$PG_BIN/initdb" -D "$scratch/data" --username="$POSTGRES_USER" --pwfile="$scratch/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$scratch/pw"
    POSTGRES_PORT=$("$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
    export POSTGRES_PORT
    "$PG_BIN/pg_ctl" -D "$scratch/data" -l "$scratch/server.log" -w \
        -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $scratch -c jit=off -c cluster_name=nahda-c10-$suffix" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$scratch" -p "$POSTGRES_PORT" \
        -U "$POSTGRES_USER" "$POSTGRES_DB"
    if [[ $label == anchor ]]; then
        "$ERP_PYTHON" manage.py test --noinput tests.test_s2_acc_01_anchor
        exit
    fi
    "$ERP_PYTHON" manage.py makemigrations --check --dry-run
    "$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
    "$ERP_PYTHON" manage.py migrate --check
    install_fixture
    seed=$label
    if [[ $label == concurrency ]]; then seed=team; fi
    "$ERP_PYTHON" -m tests.test_c10_01_permissions seed "$seed"
    "$ERP_PYTHON" -m tests.test_c10_01_permissions fingerprint > "$scratch/before"
    (
        unset C10_SETUP
        export POSTGRES_USER=c10_web POSTGRES_PASSWORD="$web_password"
        "$ERP_PYTHON" manage.py check
        case "$label" in
            pair|team) "$ERP_PYTHON" -m tests.c10_01_permissions_browser "$label" ;;
            functional) "$ERP_PYTHON" -m tests.test_c10_01_permissions functional ;;
            concurrency) "$ERP_PYTHON" -m tests.test_c10_01_concurrency ;;
        esac
    )
    "$ERP_PYTHON" -m tests.test_c10_01_permissions fingerprint > "$scratch/after"
    cmp "$scratch/before" "$scratch/after"
    echo "PASS $label independent public snapshots identical: $(sha256sum < "$scratch/before")"
)

case "${1:-}" in
    "") scenario pair; scenario team; scenario functional; scenario concurrency ;;
    pair|team|functional|concurrency|anchor) scenario "$1" ;;
    --regressions)
        scenario anchor
        # Unchanged #163 harness uses its own clusters on port 5432 and runs #33.
        bash tests/run_c10_adaptive_invoice_workflow_browser.sh ;;
    *) exit 2 ;;
esac

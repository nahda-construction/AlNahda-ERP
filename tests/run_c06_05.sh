#!/usr/bin/env bash
# Disposable loopback PostgreSQL and HTTP, bound only to loopback.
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
opening=$(NODE_OPTIONS="--require=$PWD/tests/c06_05/loopback.cjs" flock /tmp/nahda-c0605-oc.lock bash tests/run_c06_opening_contract_lab_browser.sh | tee >(cat >&2) | sha256sum)
settled=$(bash tests/run_c06_03.sh | tee >(cat >&2) | sha256sum)
export CL_OPEN="${opening%% *}" CL_CONTROL="${settled%% *}"
VALUATION_DIR=$(mktemp -d /tmp/nahda-valuation.XXXXXXXX)
web_pid=
cleanup() {
    if [[ -n "$web_pid" ]]; then
        kill -TERM "$web_pid" 2>/dev/null || true
        wait "$web_pid" || true
    fi
    if [[ -f "$VALUATION_DIR/db/postmaster.pid" ]]; then
        "$PG_BIN/pg_ctl" -D "$VALUATION_DIR/db" -m fast -w stop || exit 1
    fi
    rm -rf -- "$VALUATION_DIR"
    echo 'Removed temporary cluster and synthetic browser profile'
    date -u
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
export VALUATION_DIR HOME="$VALUATION_DIR/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
local_port() {
    "$ERP_PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'
}

suffix=$(openssl rand -hex 6)
POSTGRES_PORT=$(local_port)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT POSTGRES_DB="erp_valuation_$suffix" POSTGRES_USER=erp_synthetic
printf '%s\n' "$POSTGRES_PASSWORD" > "$VALUATION_DIR/pw"
"$PG_BIN/initdb" -D "$VALUATION_DIR/db" --username="$POSTGRES_USER" --pwfile="$VALUATION_DIR/pw" \
    -A scram-sha-256 --locale=C -E UTF8 >/dev/null
rm "$VALUATION_DIR/pw"
"$PG_BIN/pg_ctl" -D "$VALUATION_DIR/db" -l "$VALUATION_DIR/server.log" -w \
    -o "-h 127.0.0.1 -p $POSTGRES_PORT -k $VALUATION_DIR -c jit=off -c cluster_name=nahda-valuation-$suffix" start
PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$VALUATION_DIR" -p "$POSTGRES_PORT" \
    -U "$POSTGRES_USER" "$POSTGRES_DB"
echo "Fresh PostgreSQL 18 $POSTGRES_DB"
web_port=$(local_port)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
VALUATION_WEB_PASSWORD=$(openssl rand -hex 24)
VALUATION_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DJANGO_SECRET_KEY DJANGO_SETTINGS_MODULE=tests.c06_05.settings
export CLOSING_LAB=1
export VALUATION_SETUP=1 VALUATION_PASSWORD VALUATION_WEB_PASSWORD VALUATION_URL="http://127.0.0.1:$web_port"
"$ERP_PYTHON" manage.py check
"$ERP_PYTHON" manage.py makemigrations --check --dry-run
suite=tests.test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests
"$ERP_PYTHON" manage.py test --noinput \
    "$suite.test_db04_window_close_and_post_serialize_in_both_orders" \
    "$suite.test_db04_reversal_and_dependency_registration_have_one_winner_in_either_order" \
    "$suite.test_ver05_posted_sources_ledger_audit_and_receipt_reject_direct_rewrites" \
    "$suite.test_ver02_cutoff_detects_independent_cent_and_supplier_reference_errors_even_at_equal_total" \
    "$suite.test_db01_runtime_role_may_post_only_via_protected_entry_and_no_direct_write" \
    "$suite.test_ver05_full_reversal_uses_exact_original_lines_and_supplier_direction_once" \
    "$suite.test_ver05_closed_period_and_disabled_account_leave_post_and_reversal_unchanged"
"$ERP_PYTHON" manage.py migrate --noinput --verbosity 0
"$ERP_PYTHON" manage.py migrate --check
"$ERP_PYTHON" -m tests.c06_05.setup
(
    export POSTGRES_USER=valuation_web POSTGRES_PASSWORD="$VALUATION_WEB_PASSWORD" VALUATION_SETUP=0
    unset VALUATION_WEB_PASSWORD VALUATION_PASSWORD
    exec "$ERP_PYTHON" -m gunicorn tests.c06_05.web:application \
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
    raise SystemExit("Local C06-05 server did not start")
PY
"$ERP_PYTHON" -m tests.c06_05.check
"$ERP_PYTHON" -m tests.c06_05.browser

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
    export POSTGRES_DB=erp_su_$suffix POSTGRES_USER=erp_synthetic
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5432
    export POSTGRES_PASSWORD=$(openssl rand -hex 24)
    export DJANGO_SECRET_KEY=$(openssl rand -hex 32) DJANGO_SETTINGS_MODULE=config.settings
    # Keep the existing SU/ST name check and bind it to cluster_name on this server.
    export SU_CONTAINER=nahda-c02a-$suffix
    printf '%s\n' "$POSTGRES_PASSWORD" > "$scratch/pw"
    "$PG_BIN/initdb" -D "$scratch/data" --username="$POSTGRES_USER" --pwfile="$scratch/pw" \
        -A scram-sha-256 --locale=C -E UTF8 >/dev/null
    rm "$scratch/pw"
    "$PG_BIN/pg_ctl" -D "$scratch/data" -l "$scratch/server.log" -w \
        -o "-h 127.0.0.1 -p 5432 -k $scratch -c jit=off -c cluster_name=$SU_CONTAINER" start
    PGPASSWORD="$POSTGRES_PASSWORD" "$PG_BIN/createdb" -h "$scratch" -p 5432 -U "$POSTGRES_USER" "$POSTGRES_DB"

    "$ERP_PYTHON" - "$label" <<'PY'
import os
from pathlib import Path
import runpy
import subprocess
import sys

from psycopg import connect, sql

from tests import c02a_stock_issue_browser as su
from tests import c02a_stock_transfer_browser as st


def native_provision(db, passwords):
    """Same test roles and real grants as #118, through native psql instead of docker exec."""
    from django.db import connection

    with connection.cursor() as c:
        c.execute("""SELECT current_setting('cluster_name'),current_database(),current_user,
                     host(inet_server_addr()),inet_server_port(),current_setting('server_version_num')::int/10000,
                     pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()""")
        assert c.fetchone() == (os.environ["SU_CONTAINER"], os.environ["POSTGRES_DB"], db["USER"],
                                "127.0.0.1", 5432, 18, os.environ["POSTGRES_USER"])
        assert db["NAME"] == os.environ["POSTGRES_DB"] and db["USER"] == os.environ["POSTGRES_USER"]
        c.execute("CREATE ROLE su_insert NOLOGIN")
        for name, password in passwords.items():
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)))
    for role in ("su_review", "su_ordinary"):
        for script in ("s1_05_runtime_grants.sql", "s1_08_inventory_runtime_grants.sql"):
            subprocess.run([Path(os.environ["PG_BIN"]) / "psql", "-Xq", "-h", "127.0.0.1", "-p", "5432",
                            "-v", "ON_ERROR_STOP=1", "-U", db["USER"], "-d", db["NAME"],
                            "-v", f"runtime_role={role}"], input=(Path("ops/postgres") / script).read_bytes(),
                           env=os.environ | {"PGPASSWORD": db["PASSWORD"]}, stdout=subprocess.DEVNULL, check=True)
    print("PASS native psql provision, existing SU runtime scripts")


if not __debug__:
    raise SystemExit("Assertions required")
# Only the bootstrap transport changes. No replacement of a scenario, check,
# web session, database grant script, movement, or application service.
su.provision = st.provision = native_provision
label = sys.argv.pop()
if label == "SU":
    su.run()
elif label == "ST":
    st.run()
elif label == "C02-03":
    runpy.run_module("tests.c02_value_stock_baseline", run_name="__main__")
else:
    raise SystemExit("Unknown scenario")

if label in ("SU", "ST"):
    # Include all five #132 scenarios, including the four independent clones.
    login = dict(host="127.0.0.1", port=5432, user=os.environ["POSTGRES_USER"],
                 password=os.environ["POSTGRES_PASSWORD"])
    with connect(dbname=os.environ["POSTGRES_DB"], **login) as admin:
        names = admin.execute("SELECT datname FROM pg_database WHERE datname ~ '^erp_su_[a-f0-9]{12}$'").fetchall()
    assert len(names) == (5 if label == "ST" else 1)
    for (name,) in names:
        with connect(dbname=name, **login) as check:
            assert check.execute("""SELECT current_setting('cluster_name'),to_regnamespace('v03'),
                EXISTS(SELECT FROM pg_trigger WHERE tgname='v03_in'),
                to_regclass('st.leg') IS NOT NULL""").fetchone() == (
                    os.environ["SU_CONTAINER"], None, False, label == "ST")
    print("PASS", label, "without v03 schema or v03_in trigger in", len(names), "databases")
PY
    case "$label" in
        SU) "$ERP_PYTHON" manage.py test --noinput tests.test_c02a_stock_issue tests.test_s1_08_runtime_grants \
                tests.test_s1_08_stock_rollback tests.test_s1_09_stock_issue tests.test_s1_09_stock_issue_concurrency ;;
        ST) "$ERP_PYTHON" manage.py test --noinput tests.test_c02a_stock_transfer ;;
    esac
    echo "PASS $label"
)

case "$#" in
    0) scenario C02-03 ;;
    1) [[ "$1" == --regressions ]] || exit 2
       scenario SU
       scenario ST ;;
    *) exit 2 ;;
esac

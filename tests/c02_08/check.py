"""Fresh-cluster installation and transactional probes independent of the HTTP client."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import time
import uuid

import django
import psycopg
from psycopg import errors, sql
from psycopg.types.json import Jsonb

from .service import Conflict, snapshot
from .settings import C08_SETUP, db
from .valuation import check_cases, fixtures, _sample


def connect(web=False):
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                           user="inv_web" if web else db["USER"],
                           password=os.environ["C08_WEB_PASSWORD"] if web else db["PASSWORD"],
                           autocommit=True, options="-c statement_timeout=15000")


def seed():
    django.setup()
    from django.contrib.auth.models import User
    for name in ("maker", "manager", "outsider", "checker"):
        User.objects.create_user(name, password=os.environ["C08_PASSWORD"])
    with connect() as admin, admin.transaction():
        admin.execute(sql.SQL("CREATE ROLE inv_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["C08_WEB_PASSWORD"])))
        admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(db["NAME"])))
        admin.execute(Path(__file__).with_name("schema.sql").read_text())
        sources = dict(fixtures(), RACE=_sample("RACE", 100, 110, 40, 30),
                       CONFLICT=_sample("CONFLICT", 100, 110, consumed=30))
        for code, source in sources.items():
            admin.execute("INSERT INTO inv_case(code,source,maker,revision,closed) VALUES (%s,%s,'maker',1,%s)",
                          (code, Jsonb(source), code == "11"))
            actor = "checker" if code in ("RACE", "CONFLICT") else "manager"
            admin.execute("INSERT INTO inv_access(actor,code) VALUES (%s,%s)", (actor, code))


def act(conn, request=None, code="RACE"):
    with conn.transaction():
        return snapshot(conn, "checker", code, request)


def form(conn, code="RACE"):
    return dict(fingerprint=act(conn, code=code)["fingerprint"], token=str(uuid.uuid4()))


def wait_for(db_admin, waiter, blocker):
    stop = time.monotonic() + 8
    while time.monotonic() < stop:
        if db_admin.execute("SELECT %s=ANY(pg_blocking_pids(%s))",
                            (blocker.info.backend_pid, waiter.info.backend_pid)).fetchone()[0]:
            return
        time.sleep(.02)
    raise AssertionError("No observed PostgreSQL lock wait")


def expect_error(kind, call):
    try:
        call()
    except kind:
        return
    raise AssertionError(kind)


def verify():
    check_cases()
    print("PASS exact arithmetic and unsupported chronology, methods and scope rejected")
    with (connect() as admin, connect(True) as one, connect(True) as two,
          ThreadPoolExecutor(max_workers=1) as pool):
        assert one.execute("SELECT current_user, session_user").fetchone() == ("inv_web", "inv_web")
        for table in ("inv_case", "inv_access", "inv_result", "inv_key", "inv_audit", "auth_user"):
            assert not one.execute("SELECT has_table_privilege(%s,'INSERT,UPDATE,DELETE,TRUNCATE')",
                                   (table,)).fetchone()[0]
        original = form(one)
        with admin.transaction():
            admin.execute("UPDATE inv_access SET enabled=false WHERE code='RACE'")
            pending = pool.submit(act, two, original)
            wait_for(one, two, admin)
        expect_error(errors.InsufficientPrivilege, pending.result)
        admin.execute("UPDATE inv_access SET enabled=true WHERE code='RACE'")
        for field, change, restore in (("closed", True, False), ("revision", 2, 1)):
            with admin.transaction():
                admin.execute(f"UPDATE inv_case SET {field}=%s WHERE code='RACE'", (change,))
                pending = pool.submit(act, two, original)
                wait_for(one, two, admin)
            expect_error(Conflict, pending.result)
            admin.execute(f"UPDATE inv_case SET {field}=%s WHERE code='RACE'", (restore,))
        assert not admin.execute("SELECT FROM inv_result").fetchall()
        print("PASS observed waits for withdrawal, period closure and source version; no partial effects")
        second = form(two)
        with one.transaction():
            first = snapshot(one, "checker", "RACE", original)
            pending = pool.submit(act, two, second)
            wait_for(admin, two, one)
        receipt = first["receipt"]
        assert pending.result()["receipt"] == receipt == act(one, original)["receipt"]
        assert receipt["state"] == "EFFECTIVE"
        assert admin.execute("SELECT result->>'variance' FROM inv_result").fetchall() == [("400.00",)]
        assert admin.execute("SELECT count(*) FROM inv_audit").fetchone() == (1,)
        print("PASS distinct keys serialized, lost response replay, one +400 variance and audit", receipt["id"])
        # Conflict occurs after inserting result and audit. Both inserts must disappear.
        other = form(two, "CONFLICT")
        other["token"] = original["token"]
        expect_error(errors.UniqueViolation, lambda: act(two, other, "CONFLICT"))
        for table in ("inv_result", "inv_key", "inv_audit"):
            assert not admin.execute(f"SELECT FROM {table} WHERE code='CONFLICT'").fetchall()
        other["token"] = str(uuid.uuid4())
        assert act(two, other, "CONFLICT")["receipt"]["id"] != receipt["id"]
        with one.transaction():
            assert snapshot(one, "checker", "RACE", original)["receipt"] == receipt
            pending = pool.submit(admin.execute, "UPDATE inv_access SET enabled=false WHERE code='RACE'")
            wait_for(two, admin, one)
        pending.result()
        expect_error(errors.InsufficientPrivilege, lambda: act(two, original))
        assert admin.execute("SELECT receipt FROM inv_audit WHERE code='RACE'").fetchone()[0] == receipt["id"]
        print("PASS late rollback then retry, commit before withdrawal preserves history; replay denied")


if __name__ == "__main__":
    if not __debug__ or not C08_SETUP:
        raise SystemExit("Expected isolated observer with assertions")
    {"seed": seed, "verify": verify}[sys.argv[1]]()

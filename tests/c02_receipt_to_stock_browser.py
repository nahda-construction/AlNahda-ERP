"""C02-04: two #155 inspections in one new local PG18 cluster; no opening."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID, uuid4

import django
from django.core import signing
from django.core.management import call_command
from django.db import IntegrityError, connection
from playwright.sync_api import sync_playwright
from psycopg import errors

from tests import c01_ordinary_procurement_browser as p
from tests.c01_ordinary_procurement_browser import fo, reader, runtime_connection, staging


def migrate(target):
    call_command("migrate", "inventory", target, interactive=False, verbosity=0)
    connection.close()


def destination(f):
    from apps.inventory.models import Material, StockLocationBalance, ValuationPool, Warehouse
    from apps.projects.models import Project

    project = Project.objects.get(pk=f.project)
    other = Project.objects.get(code="DEMO-B")
    material = Material.objects.create(code="FORMAL", name="Synthetic", active=True,
                                       base_unit="EA", valuation_method="MWA")
    site = Warehouse.objects.create(code="LAB-A", name="A")
    second = Warehouse.objects.create(code="LAB-B", name="B")

    def pool(job, owner):
        return ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=job,
                                            owner=owner, material=material)

    target = pool(project, project.owner_party)
    balance = StockLocationBalance.objects.create(pool=target, warehouse=site)
    StockLocationBalance.objects.create(pool=target, warehouse=second)
    StockLocationBalance.objects.create(pool=pool(other, other.owner_party), warehouse=site)
    StockLocationBalance.objects.create(pool=pool(project, other.owner_party), warehouse=site)
    connection.close()
    return dict(task=f.cases["FORMAL"], balance=str(balance.pk), pool=str(target.pk),
                owner=str(project.owner_party_id), project=f.project, node=str(f.node),
                material=str(material.pk), warehouse=str(site.pk), code="FORMAL", unit="EA", currency="EGP")


def install(f, db):
    f.pin = destination(f)
    f.key = f.pin["task"]
    f.balance = f.pin["balance"]
    binding = signing.loads(f.env["ERP_PROCUREMENT_SCOPE"], salt="procurement.v1")
    assert binding == f.binding
    script = Path("tests/fixtures/c02_receipt_to_stock_lab.sql").read_text()

    def provision(identity, scope):
        with db.transaction():
            for name, val in dict(scope=f.key, balance=f.balance, binding=json.dumps(scope),
                                  destination=json.dumps(identity)).items():
                db.execute("SELECT set_config(%s,%s,true)", ["v04."+name, val])
            db.execute(script)

    acl = "SELECT oid,proacl FROM pg_proc WHERE oid='p11.act'::regproc"
    before = db.execute(acl).fetchone()
    for identity, scope, refused in (
        (f.pin, binding | {"oid": 0}, errors.InsufficientPrivilege),
        (f.pin | {"owner": str(uuid4())}, binding, errors.CheckViolation),
        (f.pin | {"warehouse": str(uuid4())}, binding, errors.CheckViolation),
    ):
        try:
            provision(identity, scope)
            raise AssertionError("Mismatched commissioning")
        except refused:
            assert db.execute("SELECT to_regnamespace('v04')").fetchone() == (None,)
    provision(f.pin, binding)
    assert db.execute(acl).fetchone() == before
    for role, secret in (("p11_web", f.env["ERP_PROCUREMENT_PASSWORD"]), ("d_web", f.env["POSTGRES_PASSWORD"])):
        with runtime_connection(f.db, role, secret) as web:
            assert web.execute("""SELECT current_user,has_schema_privilege('v04','usage'),
                pg_has_role('v04_writer','MEMBER'),
                EXISTS(SELECT FROM pg_proc WHERE (pronamespace='v04'::regnamespace OR (pronamespace='p11'::regnamespace AND proname='stock'))
                    AND has_function_privilege(oid,'EXECUTE')),
                EXISTS(SELECT FROM pg_class WHERE (relnamespace='v04'::regnamespace OR relname ~ '^inventory_')
                    AND relkind='r' AND (has_any_column_privilege(oid,'INSERT,UPDATE')
                    OR has_table_privilege(oid,'DELETE,TRUNCATE')))""").fetchone() == (role, False, False, False, False)
            try:
                web.execute("SELECT v04.lock_site(%s)", [f.key])
                raise AssertionError("Direct web call")
            except errors.InsufficientPrivilege:
                web.rollback()
    print("PASS mismatched OID, site and owner refused, #155 OID/ACL retained; both web roles denied direct calls and writes")


def untouched(f, db):
    result = p.unaffected(db)
    del result["public.inventory_stockmovement"]
    result["public.inventory_stocklocationbalance"] = db.execute(
        "SELECT * FROM inventory_stocklocationbalance WHERE id<>%s ORDER BY id", [f.balance]).fetchall()
    return result


def stock(f, db, qty, count):
    assert db.execute("SELECT * FROM v04.coverage").fetchall() == [
        (UUID(f.balance), qty, qty*12 if qty else None)]
    assert db.execute("""SELECT count(*),sum(signed_qty),count(c.movement),sum(cost)
        FROM inventory_stockmovement m LEFT JOIN v04.acquisition c ON c.movement=m.id""").fetchone() == (
            count, qty or None, count, qty*12 or None)
    assert untouched(f, db) == f.before


def snapshot(db):
    return [db.execute(f"SELECT xmin::text,* FROM {table} ORDER BY 2").fetchall()
            for table in ("p11.event", "d.receipt_record", "d.receipt_version", "inventory_stockmovement",
                          "inventory_stocklocationbalance", "v04.acquisition", "purchasing_receiptline",
                          "purchasing_receiptevidence")]


def fail_late(f, db, page, data, arrival, body):
    saved = snapshot(db)
    db.execute("""CREATE SEQUENCE v04.seen;
        CREATE FUNCTION v04.stop_test() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
            IF EXISTS(SELECT FROM v04.coverage WHERE quantity=40 AND verified_cost=480)
            THEN PERFORM nextval('v04.seen'); END IF;
            RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION v04.stop_test() FROM PUBLIC;
        CREATE TRIGGER fail_test AFTER INSERT ON v04.acquisition
        FOR EACH ROW EXECUTE FUNCTION v04.stop_test()""")
    assert fo.post(page, page.url, data) == 409
    assert db.execute("SELECT is_called FROM v04.seen").fetchone() == (True,)
    db.execute("DROP TRIGGER fail_test ON v04.acquisition; DROP FUNCTION v04.stop_test(); DROP SEQUENCE v04.seen")
    assert snapshot(db) == saved
    assert db.execute("SELECT body FROM p11.event WHERE action='receive' AND id=%s", [arrival]).fetchone() == (body,)
    assert db.execute("SELECT count(*) FROM d.receipt_version").fetchone() == (0,)
    stock(f, db, 0, 0)
    print("PASS late failure after 40/480, committed arrival and PDF intact; no inspection, mirrors, line or stock")

    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [f.balance])
        reader.pending(page, "#inspect")
        fo.blocked(db, "p11_web", db.info.backend_pid)
        db.execute("UPDATE inventory_warehouse SET active=false WHERE id=%s", [f.pin["warehouse"]])
    assert page.evaluate("window.outcome")[0] == 409 and snapshot(db) == saved
    db.execute("UPDATE inventory_warehouse SET active=true WHERE id=%s", [f.pin["warehouse"]])
    print("PASS warehouse deactivated during balance lock wait, inspection refused")


def inspect(f, db, n, accepted, rejected, before):
    body = reader.pdf(f, f"Synthetic receipt {n} 50 EA")
    receiver = p.open_case(f, "receive", "FORMAL")
    arrival, _ = p.execute(receiver, "receive", body, reference=f"REC-STOCK-{n}", received="50")
    stock(f, db, before, n-1)
    page = p.open_case(f, "inspect", "FORMAL")
    reader.read_file(page, page.locator("#inspect a"), body)
    fields = dict(accepted=str(accepted), rejected=str(rejected), reason="فحص العينة")
    if n == 1:
        fail_late(f, db, page, reader.form_data(p.fill(page, "inspect", **fields)), arrival, body)
    decision, data = p.execute(page, "inspect", **fields)
    stock(f, db, before+accepted, n)
    row, movement = db.execute("""SELECT r.id,m.id FROM purchasing_receiptline r
        JOIN inventory_stockmovement m ON m.receipt_line_id=r.id AND m.signed_qty=r.accepted
        JOIN v04.acquisition c ON c.movement=m.id
        JOIN p11.event e ON e.id=c.version AND e.previous=r.receipt_id
        JOIN d.receipt_version v ON v.id=e.id AND v.number=1
        JOIN d.receipt_version z ON z.id=v.previous AND z.number=0 AND z.id=r.receipt_id
        WHERE e.id=%s AND r.receipt_id=%s AND r.purchase_line_id=%s AND r.accepted=%s
        AND r.received=50 AND r.rejected=%s AND r.received-r.accepted-r.rejected=%s
        AND m.balance_id=%s AND m.event_kind='RECEIPT' AND c.cost=%s AND c.source->>'digest'=%s
        AND c.source @> %s::jsonb AND e.xmin=m.xmin AND m.xmin=c.xmin AND v.xmin=e.xmin
        AND z.xmin=e.xmin AND r.xmin=e.xmin AND m.xmin=(
            SELECT xmin FROM inventory_stocklocationbalance WHERE id=m.balance_id)""",
        [decision, arrival, f.line, accepted, rejected, 5 if n == 1 else 0, f.balance, 12*accepted,
         sha256(body).hexdigest(), json.dumps(f.pin | {"price": 12, "order_digest": f.digest})]).fetchone()
    saved = snapshot(db)
    assert fo.post(page, page.url, data) == 302
    assert fo.post(page, page.url, data | {"accepted": "39"}) == 409
    # Check the replay result itself, beyond the redirect. Use the existing procurement login.
    key = db.execute("SELECT request_key FROM p11.event WHERE id=%s", [decision]).fetchone()[0]
    with runtime_connection(f.db, "p11_web", f.env["ERP_PROCUREMENT_PASSWORD"]) as writer:
        restored = writer.execute("SELECT p11.act(%s,%s,%s,%s,%s,'inspect',%s,NULL)",
            [json.dumps(f.binding), f.people["inspect"].pk, f.key, key, arrival, json.dumps(fields)]).fetchone()[0]
        assert str(restored) == decision
    db.execute("UPDATE inventory_warehouse SET active=false WHERE id=%s", [f.pin["warehouse"]])
    assert fo.post(page, page.url, data) == 409
    db.execute("UPDATE inventory_warehouse SET active=true WHERE id=%s", [f.pin["warehouse"]])
    db.execute("UPDATE p11.assignment SET active=false WHERE scope=%s AND action='inspect'", [f.key])
    assert fo.post(page, page.url, data) == 404
    db.execute("UPDATE p11.assignment SET active=true WHERE scope=%s AND action='inspect'", [f.key])
    assert saved == snapshot(db)
    print("PASS R0", arrival, "R1", decision, "row", row, "RECEIPT", movement,
          "same transaction; available", before+accepted, "EGP", (before+accepted)*12,
          "same R1 on replay, conflict, inactive site and withdrawal denied")
    return row


def guards(f, db, row):
    saved = snapshot(db)
    for kind, line, qty, error in [
        ("RECEIPT", row, 1, errors.UniqueViolation), ("RECEIPT", None, 1, errors.CheckViolation),
        ("RECEIPT", row, -1, errors.CheckViolation), ("OPENING", row, 1, errors.CheckViolation),
    ]:
        try:
            with db.transaction():
                db.execute("""INSERT INTO inventory_stockmovement
                    (id,balance_id,event_kind,signed_qty,receipt_line_id,created_at)
                    VALUES (%s,%s,%s,%s,%s,now())""", [uuid4(), f.balance, kind, qty, line])
                raise AssertionError("Invalid movement")
        except error:
            pass
    with db.transaction(force_rollback=True):
        db.execute("UPDATE inventory_material SET active=false WHERE id=%s", [f.pin["material"]])
        assert db.execute("SELECT quantity,verified_cost FROM v04.coverage").fetchone() == (90, None)
    # An incomplete set of issued proofs cannot certify the other movement alone.
    with db.transaction(force_rollback=True):
        db.execute("""INSERT INTO d.receipt_version(id,receipt,number,previous,actor,recorded_at,status,note)
            SELECT gen_random_uuid(),receipt,2,id,actor,clock_timestamp(),'SUSPENDED','synthetic'
            FROM d.receipt_version WHERE number=1 ORDER BY recorded_at LIMIT 1""")
        assert db.execute("SELECT count(*) FROM v04.evidence").fetchone() == (1,)
        assert db.execute("SELECT quantity,verified_cost FROM v04.coverage").fetchone() == (90, None)
    try:
        migrate("0004")
        raise AssertionError("Unsafe rollback")
    except IntegrityError as exc:
        assert exc.__cause__.diag.constraint_name == "stock_receipt_rollback_blocked"
    finally:
        connection.close()
    assert saved == snapshot(db)
    assert db.execute("""SELECT to_regclass('uq_stock_movement_receipt_line') IS NOT NULL,
        EXISTS(SELECT FROM django_migrations WHERE app='inventory' AND name LIKE '0005%')""").fetchone() == (True, True)
    stock(f, db, 90, 2)
    print("PASS source/sign/unique, incomplete coverage NULL, populated migration reversal refused before DDL")


def run():
    django.setup()
    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder))
        p.setup(f)
        migrate("0004")
        with connection.cursor() as cur:
            cur.execute("""SELECT count(*) FROM information_schema.columns
                WHERE table_name='inventory_stockmovement' AND column_name='receipt_line_id'""")
            assert cur.fetchone() == (0,)
        migrate("0005")
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            assert db.execute("SELECT to_regnamespace('v04'),to_regnamespace('v03')").fetchone() == (None, None)
            print("PASS clean setup, empty reverse to 0004 and upgrade to 0005 without bridge")
            p.install(f, db)
            install(f, db)
            f.before = untouched(f, db)
            stock(f, db, 0, 0)
            with sync_playwright() as driver:
                f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                    args=[f"--host-resolver-rules=MAP {reader.STAFF} 127.0.0.1, MAP {reader.OWNER} 127.0.0.1",
                          "--no-proxy-server"])
                print("Chromium", f.browser.version)
                with staging(f.env) as (f.origin, f.owner):
                    f.digest = sha256(p.formal(f, db)).hexdigest()
                    f.line = p.current(db, f.key)["rows"][0]["line"]
                    inspect(f, db, 1, 40, 5, 0)
                    row = inspect(f, db, 2, 50, 0, 40)
                f.browser.close()
            guards(f, db, row)
            assert not db.execute("SELECT 1 FROM d.draft").fetchall()
            print("PASS 0 -> 40 -> 90, pending 5 and rejected 5 excluded;", len(f.before),
                  "unaffected tables including other balances; no invoice, allocation or FIN")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

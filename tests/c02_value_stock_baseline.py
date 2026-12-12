"""C02-03. Native SU openings and HTTPS ST confirmations in a fresh lab only."""
from decimal import Decimal as D
import json
import os
from pathlib import Path
from uuid import uuid4

import django
from django.core import signing
from django.db import connection, transaction, IntegrityError
from playwright.sync_api import expect, sync_playwright
from psycopg import errors

from tests import c02a_stock_transfer_browser as st
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import STAFF, OWNER, staging


def part(units, price, direct=0, discount=0, tax=0, overhead=0):
    return dict(id=str(uuid4()), units=units, price=price, direct=direct, discount=discount,
                recoverable_tax=tax, overhead=overhead)


def evidence(balance, quantity, *parts):
    with connection.cursor() as c:
        c.execute("SELECT identity::text FROM v03.location WHERE balance=%s", [balance.pk])
        return dict(document=str(uuid4()), identity=json.loads(c.fetchone()[0]),
                    quantity=f"{D(quantity):.4f}", parts=parts)


INSERT_ORIGIN = """INSERT INTO v03.origin(movement,request_key,document,balance,source,digest)
                   SELECT %s,%s,%s,%s,x,encode(sha256(convert_to(x::text,'UTF8')),'hex')
                   FROM (SELECT %s::jsonb AS x) doc RETURNING digest"""


def opening(balance, key, source):
    from apps.inventory.services import post_opening_stock

    payload = json.dumps(source)
    with transaction.atomic(), connection.cursor() as c:
        c.execute("""SELECT b.quantity,l.identity=%s::jsonb FROM inventory_stocklocationbalance b
                     JOIN v03.location l ON l.balance=b.id JOIN su_scope s ON true
                     JOIN pg_database d ON d.oid=s.db_oid AND d.datname=current_database()
                     WHERE b.id=%s AND pg_get_userbyid(d.datdba)=session_user
                       AND host(inet_server_addr())='127.0.0.1' AND s.expires>clock_timestamp()
                     FOR UPDATE OF b""", [json.dumps(source["identity"]), balance.pk])
        locked = c.fetchone()
        if not locked or not locked[1]:
            raise ValueError("Uncommissioned source")
        c.execute("""SELECT movement,request_key=%s AND balance=%s AND source=%s::jsonb
                     FROM v03.origin WHERE request_key=%s OR document=%s OR balance=%s""",
                  [key, balance.pk, payload, key, source["document"], balance.pk])
        prior = c.fetchall()
        if prior:
            if len(prior) == 1 and prior[0][1]:
                return prior[0][0]
            raise ValueError("Opening conflict")
        if locked[0]:
            raise ValueError("No backfill")
        move = post_opening_stock(balance_id=balance.pk, quantity=D(source["quantity"]))
        c.execute(INSERT_ORIGIN, [move.pk, key, source["document"], balance.pk, payload])
        print("OPENING", source["document"], move.pk, c.fetchone()[0])
        return move.pk


def denied(fn, exception=ValueError):
    try:
        fn()
    except exception:
        return
    raise AssertionError("Expected rejection")


def totals(db, pool):
    return db.execute("SELECT qty,total,average FROM v03.stock WHERE pool=%s", [pool.pk]).fetchone()


def fixture(f):
    from apps.inventory.models import Material, StockLocationBalance, ValuationPool
    from apps.inventory.services import ensure_general_stock_at_location
    from apps.projects.models import Party
    company = Party.objects.get(identity_kind=Party.Kind.COMPANY, active=True)

    material = f.pool.material
    material.valuation_method = "MWA"
    material.save(update_fields=["valuation_method"])
    serial = Material.objects.create(code="V03-S", name="Individual pieces", base_unit=material.base_unit,
                                     valuation_method="SPECIFIC")

    def pair(project, owner, item):
        pool = ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=project, owner=owner, material=item)
        return tuple(StockLocationBalance.objects.create(pool=pool, warehouse=b.warehouse) for b in (f.a, f.b))

    f.serial = pair(f.project, f.pool.owner, serial)
    f.foreign = pair(f.project, company, serial)[0]
    f.company_project = pair(f.project, company, material)[0]
    f.other = pair(f.other_project, f.pool.owner, material)[0]
    _, f.general = ensure_general_stock_at_location(owner_id=company.pk, material_id=material.pk,
                                                   warehouse_id=f.a.warehouse_id)
    with transaction.atomic(), connection.cursor() as c:
        c.execute("SELECT to_regnamespace('v03'), EXISTS(SELECT FROM pg_trigger WHERE tgname='v03_in')")
        assert c.fetchone() == (None, False)
        c.execute(Path("tests/fixtures/c02_value_stock_baseline_lab.sql").read_text())


def seed(db, f):
    from apps.inventory.services import post_opening_stock

    key = uuid4()
    first = evidence(f.a, 10, part(10, 100))
    movement = opening(f.a, key, first)
    assert opening(f.a, key, first) == movement
    denied(lambda: opening(f.a, key, first | {"parts": [part(10, 99)]}))
    denied(lambda: opening(f.b, uuid4(), first))
    second = evidence(f.b, 10, part(10, 125, 5, 10, 14, 7))
    denied(lambda: opening(f.b, uuid4(), second | {"document": first["document"]}))
    opening(f.b, uuid4(), second)
    assert totals(db, f.pool) == (20, 2200, 110)
    print("PASS MWA 10x100 + 10x(125+5-10); 14 tax and 7 overhead excluded", totals(db, f.pool))
    a, _ = f.serial
    pieces = [part(1, 100), part(1, 150)]
    denied(lambda: opening(a, uuid4(), evidence(a, 2, pieces[0])), IntegrityError)
    assert db.execute("SELECT count(*) FROM inventory_stockmovement WHERE balance_id=%s", [a.pk]).fetchone() == (0,)
    both = evidence(a, 2, *pieces)
    key = uuid4()
    assert opening(a, key, both) == opening(a, key, both)
    assert totals(db, a.pool) == (2, 250, None)
    f.pieces = [p["id"] for p in pieces]
    f.outside = part(1, 900)
    opening(f.foreign, uuid4(), evidence(f.foreign, 1, f.outside))
    opening(f.general, uuid4(), evidence(f.general, 3, part(3, 75)))
    opening(f.company_project, uuid4(), evidence(f.company_project, 1, part(1, 80)))
    assert f.general.pool.project_id is None and f.general.pool.scope_type == "GENERAL_COMPANY"
    assert f.general.pool.owner_id == f.company_project.pool.owner_id != f.pool.owner_id
    assert totals(db, f.general.pool) == (3, 225, 75) and totals(db, f.company_project.pool) == (1, 80, 80)
    assert totals(db, f.pool) == (20, 2200, 110)
    outside = post_opening_stock(balance_id=f.other.pk, quantity=D(9))
    stale = evidence(f.other, 9, part(9, 90))
    denied(lambda: opening(f.other, uuid4(), stale))
    denied(lambda: db.execute(INSERT_ORIGIN, [outside.pk, uuid4(), stale["document"], f.other.pk,
                                              json.dumps(stale)]), errors.CheckViolation)
    assert db.execute("SELECT count(*),sum(signed_qty) FROM inventory_stockmovement").fetchone() == (7, 36)
    assert db.execute("SELECT count(*) FROM v03.origin").fetchone() == (6,)
    print("PASS 6 covered openings, 7 parts, one uncovered opening, SQL backfill denied")
    assert totals(db, f.other.pool) == (9, None, None)
    print("PASS replay, conflict, foreign source, split rollback, general 3/225, company project 1/80, other project 9 غير مثبتة")


def scope(db, f, a, b):
    oid = db.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
    pins = {str(x.pk): list(map(str, (x.pool_id, x.pool.owner_id, x.pool.material_id, x.warehouse_id))) for x in (a,b)}
    s = dict(database=db.info.dbname, oid=oid, nonce=str(uuid4()), role="st_web", project=str(f.project.pk),
             sender=f.sender.pk, receiver=f.receiver.pk, pool=str(a.pool_id), owner=str(a.pool.owner_id),
             material=str(a.pool.material_id), src=str(a.pk), dst=str(b.pk), warehouse_a=str(a.warehouse_id),
             warehouse_b=str(b.warehouse_id), state="AVAILABLE")
    with db.transaction():
        db.execute("UPDATE su_scope SET pins=%s", [json.dumps(pins)])
        db.execute("""INSERT INTO st.anchor(binding,expires,sender_active,receiver_active)
                      VALUES(%s,clock_timestamp()+interval '1 hour',true,true)
                      ON CONFLICT(singleton) DO UPDATE SET binding=excluded.binding""", [json.dumps(s)])
    f.scope = s
    return dict(DJANGO_SETTINGS_MODULE="config.c02a_stock_transfer_lab_settings", POSTGRES_DB=s["database"],
                POSTGRES_USER="st_web", POSTGRES_PASSWORD=f.secrets["st_web"], ERP_STAGING_INTERNAL_HOST=STAFF,
                ERP_STAGING_OWNER_HOST=OWNER, ST_COMMISSION=signing.dumps(s, salt="st-lab"))


def pin(db, f, doc, form, pieces):
    db.execute("""INSERT INTO v03.plan(document,version,request_key,binding,pieces)
                  VALUES(%s,%s,%s,%s,%s::uuid[])""",
               [doc.pk, form["version"], form["key"], json.dumps(f.scope), pieces])


def originals(db):
    return db.execute("""SELECT o.movement,o.digest,o.source,p.* FROM v03.origin o
                         JOIN v03.part p ON p.movement=o.movement ORDER BY p.id""").fetchall()


def snapshot(db):
    return db.execute("""SELECT
        (SELECT jsonb_agg(to_jsonb(b) ORDER BY id) FROM inventory_stocklocationbalance b),
        (SELECT jsonb_agg(to_jsonb(c) ORDER BY document_id) FROM st.confirmation c),
        (SELECT jsonb_agg(to_jsonb(l) ORDER BY document_id,direction) FROM st.leg l),
        (SELECT jsonb_agg(to_jsonb(k) ORDER BY document) FROM v03.link k),
        (SELECT jsonb_agg(to_jsonb(s) ORDER BY piece) FROM v03.custody s)""").fetchone()


def transfer(db, f, browser, site, pair, individual):
    a, b = pair
    root = site + f"/employees/projects/{f.project.pk}/stock-transfers/"
    sender = st.login(browser, site, f.sender, f.password)
    sender.locator("#project").click()
    expect(sender).to_have_url(root)
    receiver = st.login(browser, site, f.receiver, f.password)
    receiver.locator("#project").click()

    def pending(amount):
        doc = st.request_transfer(sender, root, amount)
        receiver.goto(root)
        receiver.locator(f'[data-document="{doc.pk}"]').click()
        expect(receiver).to_have_url(doc.url)
        data = st.form(receiver)
        assert data["version"] == doc.version and D(data["quantity"]) == amount
        return doc, data

    pieces = f.pieces[1:] if individual else []
    if individual:
        rival, other = pending(1)
        pin(db, f, rival, other, pieces)
    doc, data = pending(1 if individual else 4)
    before = snapshot(db)
    denied(lambda: pin(db, f, doc, data | {"version": str(uuid4())}, pieces), errors.CheckViolation)
    if individual:
        denied(lambda: pin(db, f, doc, data, [f.outside["id"]]), errors.CheckViolation)
    pin(db, f, doc, data, pieces)
    changed = data | {"key": str(uuid4())}
    denied(lambda: pin(db, f, doc, changed, pieces), errors.UniqueViolation)
    assert st.post(receiver, doc.url, changed).status == 409 and snapshot(db) == before
    assert db.execute("SELECT request_key::text FROM v03.plan WHERE document=%s", [doc.pk]).fetchone() == (data["key"],)
    if individual:
        # Fail after both native legs, the custody change AND the value link.
        db.execute("""CREATE SEQUENCE v03.observed;
            CREATE FUNCTION v03.stop_test() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog AS $$
            BEGIN
                IF EXISTS (SELECT FROM v03.custody c JOIN v03.plan p ON c.piece=ANY(p.pieces)
                           WHERE p.document=NEW.document AND c.balance=(p.binding->>'dst')::uuid)
                THEN PERFORM nextval('v03.observed'); END IF;
                RAISE serialization_failure;
            END $$;
            REVOKE ALL ON FUNCTION v03.stop_test() FROM PUBLIC;
            CREATE TRIGGER stop_test AFTER INSERT ON v03.link FOR EACH ROW EXECUTE FUNCTION v03.stop_test()""")
        assert st.post(receiver, doc.url, data).status == 409
        assert db.execute("SELECT is_called FROM v03.observed").fetchone() == (True,)
        assert snapshot(db) == before
        db.execute("DROP TRIGGER stop_test ON v03.link; DROP FUNCTION v03.stop_test(); DROP SEQUENCE v03.observed")
        print("PASS IN late failure after custody + link; both balances, legs, confirmation, custody and link rolled back")

    receiver.locator("#confirm button").click()
    expect(receiver.locator("#status")).to_have_attribute("data-status", "COMPLETED")
    sender.reload()
    expected = (1, 1) if individual else (6, 14)
    assert tuple(D(page.locator("#current").inner_text()) for page in (sender,receiver)) == expected
    assert totals(db, a.pool) == ((2, 250, None) if individual else (20, 2200, 110))
    assert db.execute("""SELECT count(*) FROM v03.link k JOIN st.confirmation c
            ON c.document_id=k.document AND c.request_key=k.confirmation
            JOIN st.leg l ON l.document_id=k.document WHERE k.document=%s AND c.version=%s
            AND c.receiver=%s AND c.request_key=%s AND k.xmin=c.xmin AND c.xmin=l.xmin""",
            [doc.pk, doc.version, f.receiver.pk, data["key"]]).fetchone() == (2,)
    committed = snapshot(db)
    assert st.post(receiver, doc.url, data).headers["location"] == doc.url.removeprefix(site)
    assert st.post(receiver, doc.url, changed).status == 409 and committed == snapshot(db)
    print("PASS HTTPS ST", doc.pk, doc.version, a.pool_id, a.pool.owner_id, "same transaction, exact replay, conflicting key denied",
          expected, totals(db, a.pool))
    if individual:
        rows = db.execute("""SELECT c.piece::text,c.balance,p.cost FROM v03.custody c
            JOIN v03.part p ON p.id=c.piece WHERE piece=ANY(%s::uuid[]) ORDER BY p.cost""", [f.pieces]).fetchall()
        assert rows == [(f.pieces[0], a.pk, 100), (f.pieces[1], b.pk, 150)]
        # One unit is still available at A, but it is the wrong piece.
        assert st.post(receiver, rival.url, other).status == 409 and snapshot(db) == committed
        print("PASS specific second, no FIFO, foreign and stale custody denied", rows)
    else:
        unbound, plain = pending(1)
        receiver.locator("#confirm button").click()
        expect(receiver.locator("#status")).to_have_attribute("data-status", "COMPLETED")
        assert totals(db, a.pool) == (20, None, None)
        assert not db.execute("SELECT FROM v03.link WHERE document=%s", [unbound.pk]).fetchall()
        denied(lambda: pin(db, f, unbound, plain, []), errors.CheckViolation)
        print("PASS unbound #132 still completes; quantity 20, value غير مثبتة; retrospective pin denied")


def exercise(db, f, settings):
    with st.runtime_connection(settings, "st_web", f.secrets["st_web"]) as web:
        assert web.execute("""SELECT session_user,has_schema_privilege('v03','USAGE'),
            has_function_privilege((SELECT oid FROM pg_proc WHERE pronamespace='v03'::regnamespace AND proname='arrived'),'EXECUTE'),
            pg_has_role('v03_bridge','MEMBER'),
            EXISTS(SELECT FROM pg_class WHERE relkind IN ('r','v') AND relnamespace='v03'::regnamespace
                AND (has_any_column_privilege(oid,'INSERT,UPDATE,SELECT') OR has_table_privilege(oid,'DELETE,TRUNCATE')))
            """).fetchone() == ("st_web", False, False, False, False)
    print("PASS st_web unchanged, no schema access, membership, direct writes or trigger execution")
    before = originals(db)
    denied(lambda: db.execute("UPDATE v03.part SET price=price+1"), errors.CheckViolation)
    denied(lambda: db.execute("DELETE FROM v03.origin"), errors.CheckViolation)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)
        for pair in ((f.a, f.b), f.serial):
            with staging(scope(db, f, *pair)) as (site, _):
                transfer(db, f, browser, site, pair, pair == f.serial)
            for context in browser.contexts:
                context.close()
        browser.close()
    assert originals(db) == before
    assert totals(db, f.general.pool) == (3, 225, 75)
    assert totals(db, f.company_project.pool) == (1, 80, 80)
    assert totals(db, f.foreign.pool) == (1, 900, None)
    assert db.execute("SELECT count(*) FROM v03.link").fetchone() == (2,)
    print("PASS immutable origins and part costs", len(before), "parts, two value links")


def run():
    django.setup()
    f = st.prepare()
    fixture(f)
    settings = connection.settings_dict
    with runtime_connection(settings, settings["USER"], settings["PASSWORD"]) as db:
        db.autocommit = True
        baseline = st.unchanged_domain(db)
        seed(db, f)
        exercise(db, f, settings)
        assert baseline == st.unchanged_domain(db)
        print("PASS unchanged domain tables", len(baseline))


if __name__ == "__main__":
    run()

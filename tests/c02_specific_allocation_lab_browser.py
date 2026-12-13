"""C02-07 isolated PG18/HTTPS. Same owner, specific piece and native openings."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import hashlib
import sys
from types import SimpleNamespace
from uuid import uuid4
from urllib.parse import urljoin

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql, errors

from tests.c02a_stock_transfer_browser import login, form, post, start, unchanged_domain
from tests.c01b_formal_order_inspection_browser import blocked
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging


def prepare(label):
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Project, Party
    from apps.inventory.models import Material, Warehouse, ValuationPool, StockLocationBalance
    from apps.inventory.services import ensure_general_stock_at_location, post_opening_stock
    from tests.test_s1_09_stock_issue import make_employee, make_grantor

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert re.fullmatch("erp_sp_[a-f0-9]{12}", name) and db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),inet_server_port(),
            current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, actual, owner, host, port, version, cluster, count = c.fetchone()
        assert (actual, owner, host, port, version//10000, cluster, count) == (
            name, db["USER"], "127.0.0.1", 5432, 18, "nahda-sp-"+name[-12:], 0)
    print("PG", version, "fresh OID", oid, label)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    company = Party.objects.get(identity_kind="COMPANY")
    project = Project.objects.create(code="A07", name="مشروع الشركة التجريبي", owner_party=company)
    material = Material.objects.create(code="M07", name="خامة تجريبية", base_unit="EA", valuation_method="SPECIFIC")
    a, b = [Warehouse.objects.create(code=k, name=k) for k in ("GENERAL-07", "PROJECT-07")]
    general, src = ensure_general_stock_at_location(owner_id=company.pk, material_id=material.pk, warehouse_id=a.pk)
    assert general.project_id is None and general.owner_id == company.pk
    pool = ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=project, owner=company, material=material)
    dst = StockLocationBalance.objects.create(pool=pool, warehouse=b)
    f = SimpleNamespace(db=db, project=project, src=src.pk, dst=dst.pk, password=token_hex(24),
                        grantor=make_grantor(), secret=token_hex(24))
    for key in ("sender", "receiver"):
        user = make_employee("sp-"+key)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        setattr(f, key, user)
    f.membership = grant_project_access(actor=f.grantor, user=f.receiver, project=project, role="OPERATOR")

    def piece(label, cost):
        return dict(id=str(uuid4()), label=label, cost=cost)

    def source(site, author, *items):
        return dict(document=str(uuid4()), author=author.pk, items=list(items), pool=str(site.pool_id),
                    balance=str(site.pk), material=str(material.pk), owner=str(company.pk), currency="EGP", unit="EA")

    first, second, third = piece("U1", 100), piece("U2", 150), piece("U3", 210)
    f.items = first, second, third
    sources = {str(src.pk): source(src, f.sender, first, second), str(dst.pk): source(dst, f.receiver, third)}
    s = f.scope = dict(database=name, oid=oid, nonce=str(uuid4()), role="sp_web",
        sender=f.sender.pk, receiver=f.receiver.pk, project=str(project.pk), sources=sources, piece=second["id"],
        owner=str(company.pk), material=str(material.pk), general_pool=str(general.pk), project_pool=str(pool.pk),
        src=str(src.pk), dst=str(dst.pk), warehouse_a=str(a.pk), warehouse_b=str(b.pk), state="AVAILABLE",
        currency="EGP", unit="EA")
    with transaction.atomic(), connection.cursor() as c:
        c.execute(sql.SQL("CREATE ROLE sp_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(f.secret)))
        c.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO sp_web;
            GRANT UPDATE(last_login,password) ON auth_user TO sp_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO sp_web""")
        c.execute(Path("tests/fixtures/c02_specific_allocation_lab.sql").read_text())
        c.execute("INSERT INTO sp.anchor(binding,expires) VALUES(%s,clock_timestamp()+interval '1 hour')",
                  [json.dumps(s)])
    for side, site in (("a", src), ("b", dst)):
        proof = sources[str(site.pk)]
        with transaction.atomic(), connection.cursor() as c:
            m = post_opening_stock(balance_id=site.pk, quantity=Decimal(len(proof["items"])))
            if label != "missing-"+side:
                c.execute("""INSERT INTO sp.origin(movement,document,balance,source,digest)
                    SELECT %s,%s,%s,x,encode(sha256(convert_to(x::text,'UTF8')),'hex')
                    FROM (SELECT %s::jsonb x) q""", [m.pk, proof["document"], site.pk, json.dumps(proof)])
        if label == "extra-"+side:
            other = Warehouse.objects.create(code="OTHER", name="Other")
            spare = StockLocationBalance.objects.create(pool=site.pool, warehouse=other)
            post_opening_stock(balance_id=spare.pk, quantity=Decimal(1))
    f.ordinary = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", POSTGRES_USER="sp_web",
                      POSTGRES_PASSWORD=f.secret, ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                      GUNICORN_CMD_ARGS="--workers=3")
    f.lab = f.ordinary | dict(DJANGO_SETTINGS_MODULE="config.c02_specific_allocation_lab_settings",
                              SP_COMMISSION=signing.dumps(s, salt="sp-lab"))
    connection.close()
    return f


def snapshot(db):
    tables = ("sp.origin", "sp.piece", "sp.custody", "sp.document", "sp.confirmation", "sp.leg",
              "inventory_stockmovement", "inventory_stocklocationbalance")
    return {t: db.execute(sql.SQL("SELECT xmin::text,to_jsonb(r) FROM {} r ORDER BY to_jsonb(r)").format(
        sql.Identifier(*t.split(".")))).fetchall() for t in tables}


def check(db, f, page, moved=False):
    # Third connection: raw movements, both acquisition documents and actual
    # locations. No reliance on the application's position or read_scope.
    rows = db.execute("""SELECT m.balance_id,m.signed_qty,o.source::text,o.digest,o.document,
                         m.created_at<=clock_timestamp(),m.event_kind
                         FROM inventory_stockmovement m JOIN sp.origin o ON o.movement=m.id""").fetchall()
    assert len(rows) == 2 and db.execute("SELECT count(*) FROM inventory_stockmovement").fetchone() == (2,)
    for site, qty, data, digest, document, dated, kind in rows:
        expected = f.scope["sources"][str(site)]
        assert json.loads(data) == expected and str(document) == expected["document"]
        assert qty == len(expected["items"]) and kind == "OPENING" and dated
        assert hashlib.sha256(data.encode()).hexdigest() == digest
        if site == f.src:
            expect(page.locator("#digest")).to_have_text(digest)
            expect(page.locator("#origin")).to_have_text(str(document))
    actual = db.execute("""SELECT p.label,p.id::text,o.balance,h.balance,p.cost FROM sp.piece p
        JOIN sp.origin o ON o.movement=p.movement JOIN sp.custody h ON h.piece=p.id ORDER BY p.label""").fetchall()
    assert actual == [(item["label"], item["id"], f.dst if i==2 else f.src,
                       f.dst if i==2 or (i==1 and moved) else f.src, item["cost"]) for i,item in enumerate(f.items)]
    balances = dict(db.execute("SELECT id,quantity FROM inventory_stocklocationbalance").fetchall())
    assert set(balances) == {f.src, f.dst}
    for key, site, original, current in (("src", f.src, 250, 100 if moved else 250),
                                         ("dst", f.dst, 210, 360 if moved else 210)):
        assert sum(row[4] for row in actual if row[2]==site) == original
        held = [row[4] for row in actual if row[3]==site]
        assert len(held) == balances[site] and sum(held) == current
        expect(page.locator(f"#{key} b")).to_have_text(str(len(held)))
        expect(page.locator(f"#{key} strong")).to_have_text(f"{current} جنيه")
    expect(page.locator("#piece")).to_have_text(f.items[1]["id"])
    expect(page.locator("#cost")).to_have_text("150")
    expect(page.locator("#holder")).to_have_text("PROJECT-07" if moved else "GENERAL-07")
    print("PASS independent origin 250/210, U2=150, custody", "100/360" if moved else "250/210", "3/460")


def open_list(browser, origin, f, actor):
    page = login(browser, origin, actor, f.password)
    page.locator("#open").click()
    return page


def unchanged(db, page, url, data, expected=409):
    before = snapshot(db)
    response = post(page, url, data)
    assert response.status == expected, response.status
    if expected == 302 and "version" in data:
        assert urljoin(url, response.headers["location"]) == url
    assert snapshot(db) == before


def send(db, sender, f):
    sender.locator("#new").click()
    url = sender.url
    data = form(sender)
    assert data["piece"] == f.items[1]["id"]
    for item in (f.items[0], f.items[2]):
        unchanged(db, sender, url, data | {"piece": item["id"]})
    sender.locator("button").click()
    doc = sender.locator("#doc").inner_text()
    unchanged(db, sender, url, data, 302)
    sender.locator("#list").click()
    return doc


def rollback(db, page, stage):
    # This signal survives a rollback. Require the entire intended intermediate state.
    db.execute("""CREATE SEQUENCE sp.seen;
        CREATE FUNCTION sp.stop() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE a numeric; b numeric; held uuid; s jsonb;
        BEGIN
            SELECT binding INTO STRICT s FROM sp.anchor;
            SELECT quantity INTO a FROM public.inventory_stocklocationbalance WHERE id=(s->>'src')::uuid;
            SELECT quantity INTO b FROM public.inventory_stocklocationbalance WHERE id=(s->>'dst')::uuid;
            SELECT balance INTO held FROM sp.custody WHERE piece=(s->>'piece')::uuid;
            IF a=1 AND NOT EXISTS(SELECT FROM sp.confirmation) AND
               ((TG_TABLE_SCHEMA='public' AND b=1 AND held=(s->>'src')::uuid)
                OR (TG_TABLE_SCHEMA='sp' AND b=2 AND held=(s->>'dst')::uuid))
            THEN PERFORM nextval('sp.seen'); END IF;
            RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION sp.stop FROM PUBLIC""")
    if stage == "debit":
        db.execute("""CREATE TRIGGER stop AFTER UPDATE ON inventory_stocklocationbalance
                      FOR EACH ROW EXECUTE FUNCTION sp.stop()""")
    else:
        db.execute("""CREATE TRIGGER stop BEFORE INSERT ON sp.confirmation
                      FOR EACH ROW EXECUTE FUNCTION sp.stop()""")
    unchanged(db, page, page.url, form(page))
    assert db.execute("SELECT is_called FROM sp.seen").fetchone() == (True,)
    target = "inventory_stocklocationbalance" if stage == "debit" else "sp.confirmation"
    db.execute(sql.SQL("DROP TRIGGER stop ON {}").format(sql.Identifier(*target.split("."))))
    db.execute("DROP FUNCTION sp.stop(); DROP SEQUENCE sp.seen")
    print("PASS observed rollback after", stage, "all balances, custody, documents and events unchanged")


def journey(f, db, browser, origin, sender):
    from apps.access_control.services import grant_project_access, revoke_project_access

    check(db, f, sender)
    docs = [send(db, sender, f) for _ in range(2)]
    assert len(set(docs)) == 2
    pages = []
    for doc in docs:
        page = open_list(browser, origin, f, f.receiver)
        page.get_by_text(doc, exact=True).click()
        expect(page.locator("#doc")).to_have_text(doc)
        check(db, f, page)
        pages.append(page)
    first, second = pages
    data = form(first)
    assert data["version"] == first.locator("#version").inner_text()
    unchanged(db, first, first.url, data | {"version": form(second)["version"]})
    unchanged(db, first, first.url, data | {"piece": f.items[2]["id"]})
    for stage in ("debit", "custody"):
        rollback(db, first, stage)
        check(db, f, first)

    before = snapshot(db)
    ready, release = Event(), Event()

    def membership(hold=False, restore=False):
        try:
            with transaction.atomic():
                if restore:
                    grant_project_access(actor=f.grantor, user=f.receiver, project=f.project, role="OPERATOR")
                else:
                    revoke_project_access(actor=f.grantor, membership_id=f.membership.pk)
                if hold:
                    f.blocker = connection.connection.info.backend_pid
                    ready.set()
                    assert release.wait(12)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(membership, hold=True)
        try:
            assert ready.wait(6)
            start(first)
            waiting = blocked(db, "sp_web", f.blocker)
        finally:
            release.set()
        pending.result()
        assert first.evaluate("window.result")[:2] == [404, False]
        assert snapshot(db) == before
        print("PASS membership revoked while confirming behind authorization lock", waiting)
        pool.submit(membership, restore=True).result()
    check(db, f, sender)
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance ORDER BY id LIMIT 1 FOR UPDATE")
        start(first)
        one = blocked(db, "sp_web", db.info.backend_pid)
        start(second)
        two = blocked(db, "sp_web", one)
        assert len({db.info.backend_pid, one, two}) == 3
    assert first.evaluate("window.result")[:2] == [200, True]
    assert second.evaluate("window.result")[:2] == [409, False]
    first.reload()
    second.reload()
    expect(first.locator("#done")).to_be_visible()
    expect(second.locator("#lost")).to_be_visible()
    check(db, f, first, True)
    assert db.execute("""SELECT document_id::text,version::text,piece::text,cost,request_key::text,receiver
        FROM sp.confirmation""").fetchall() == [(docs[0], data["version"], f.scope["piece"], 150,
                                                 data["key"], f.receiver.pk)]
    assert db.execute("""SELECT direction,balance_id,delta,amount,l.xmin=c.xmin AND c.xmin=b.xmin AND b.xmin=h.xmin
        FROM sp.leg l JOIN sp.confirmation c USING(document_id)
        JOIN inventory_stocklocationbalance b ON b.id=l.balance_id JOIN sp.custody h ON h.piece=c.piece
        ORDER BY direction""").fetchall() == [("IN", f.dst, 1, 150, True), ("OUT", f.src, -1, -150, True)]
    print("PASS two waiting writers", one, two, "one confirmation and two legs in same transaction")
    unchanged(db, first, first.url, data, 302)
    unchanged(db, first, first.url, data | {"key": str(uuid4())})
    unchanged(db, first, first.url, data | {"piece": f.items[0]["id"]})
    history = snapshot(db)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(membership).result()
    unchanged(db, first, first.url, data, 404)
    assert first.request.get(first.url).status == 404 and snapshot(db) == history
    sender.reload()
    check(db, f, sender, True)
    print("PASS exact replay, conflict and revoked replay, history preserved")


def run(label):
    django.setup()
    f = prepare(label)
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        before = unchanged_domain(db)
        assert db.execute("""SELECT count(*) FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace='sp'::regnamespace AND r.rolname='sp_bridge' AND NOT r.rolcanlogin
              AND NOT r.rolsuper AND p.prosecdef AND has_function_privilege('sp_web',p.oid,'EXECUTE')
              AND p.proname IN ('send','confirm','read_scope')""").fetchone() == (3,)
        with runtime_connection(f.db, "sp_web", f.secret) as web:
            for change in (dict(owner=str(uuid4())), dict(piece=f.items[2]["id"]), dict(oid=0)):
                assert web.execute("SELECT sp.read_scope(%s,%s)", [
                    json.dumps(f.scope | change), f.sender.pk]).fetchone() == (None,)
        assert db.execute("""SELECT count(*) FROM pg_namespace
            WHERE nspname IN ('st','v03','tr','a07') OR to_regclass('public.su_scope') IS NOT NULL""").fetchone() == (0,)
        with staging(f.lab) as (origin, _):
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            print("Chromium", browser.version)
            sender = open_list(browser, origin, f, f.sender)
            if label == "journey":
                with staging(f.ordinary) as (ordinary, _):
                    page = login(browser, ordinary, f.receiver, f.password)
                    assert page.request.get(ordinary+f"/employees/projects/{f.project.pk}/specific-allocations/").status == 404
                print("PASS ordinary route OFF")
                journey(f, db, browser, origin, sender)
            else:
                bad = "src" if label.endswith("-a") else "dst"
                expect(sender.locator(f"#{bad} strong")).to_have_text("غير مثبتة")
                expect(sender.locator("#new")).to_have_count(0)
                with runtime_connection(f.db, "sp_web", f.secret) as web:
                    try:
                        web.execute("SELECT sp.send(%s,%s,%s,%s)", [
                            json.dumps(f.scope), f.sender.pk, uuid4(), f.scope["piece"]])
                    except errors.CheckViolation:
                        web.rollback()
                    else:
                        raise AssertionError("Unverified source accepted")
                assert not db.execute("SELECT FROM sp.document").fetchall()
                print("PASS", label, "unverified, blocked in UI and writer")
            browser.close()
        assert before == unchanged_domain(db)
        print("PASS", label, len(before), "unrelated domain tables unchanged")


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in ([x] for x in ("journey","missing-a","missing-b","extra-a","extra-b")):
        raise SystemExit("Run via isolated runner")
    run(sys.argv[1])

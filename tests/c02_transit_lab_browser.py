"""C02-07 isolated PG18/HTTPS. Existing #118 SU and native opening services."""
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c02_value_stock_baseline import evidence, opening, part
from tests.c02_same_owner_allocation_browser import native_provision
from tests.c02a_stock_transfer_browser import login, form, post, start, unchanged_domain
from tests.c01b_formal_order_inspection_browser import blocked
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging


def prepare():
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Project, Party, WorkNode
    from apps.inventory.models import Material, Warehouse, ValuationPool, StockLocationBalance
    from tests.test_s1_09_stock_issue import make_employee, make_grantor

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert re.fullmatch("erp_su_[a-f0-9]{12}", name) and db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),inet_server_port(),
            current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, actual, owner, host, port, version, cluster, count = c.fetchone()
        assert (actual, owner, host, port, version//10000, cluster, count) == (
            name, db["USER"], "127.0.0.1", 5432, 18, "nahda-c02a-"+name[-12:], 0)
    print("PG", version, "fresh OID", oid, "transit")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    company = Party.objects.get(identity_kind="COMPANY")
    project = Project.objects.create(code="TR07", name="مشروع الشركة التجريبي", owner_party=company)
    parent = WorkNode.objects.create(project=project, code="S07", name="نطاق", node_type="SCOPE")
    node = WorkNode.objects.create(project=project, parent=parent, parent_type="SCOPE",
                                   code="N03", name="بند التنفيذ", node_type="ITEM")
    material = Material.objects.create(code="M07", name="خامة تجريبية", base_unit="EA", valuation_method="MWA")
    a, b = [Warehouse.objects.create(code=k, name=k) for k in ("TR-A", "TR-B")]
    pool = ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=project, owner=company, material=material)
    src, dst = [StockLocationBalance.objects.create(pool=pool, warehouse=w) for w in (a, b)]
    f = SimpleNamespace(db=db, project=project, src=src.pk, dst=dst.pk, password=token_hex(24))
    grantor = make_grantor()
    for key in ("sender", "receiver", "employee", "manager"):
        actor = make_employee("tr07-"+key)
        actor.set_password(f.password)
        actor.save(update_fields=["password"])
        grant_project_access(actor=grantor, user=actor, project=project,
                             role="MANAGER" if key == "manager" else "OPERATOR")
        setattr(f, key, actor)
    f.secrets = {role: token_hex(24) for role in ("su_review", "su_writer", "su_ordinary", "tr_web", "st_web")}
    native_provision(db, f.secrets)
    pins = {str(src.pk): list(map(str, (pool.pk, company.pk, material.pk, a.pk)))}
    su = dict(database=name, oid=oid, nonce=str(uuid4()), employee=f.employee.pk, manager=f.manager.pk,
              project=str(project.pk), node=str(node.pk), pins_json=json.dumps(pins))
    s = f.scope = su | dict(role="tr_web", sender=f.sender.pk, receiver=f.receiver.pk,
        owner=str(company.pk), material=str(material.pk), pool=str(pool.pk), src=str(src.pk), dst=str(dst.pk),
        warehouse_a=str(a.pk), warehouse_b=str(b.pk), state="AVAILABLE", currency="EGP", unit="EA")
    with transaction.atomic(), connection.cursor() as c:
        c.execute(Path("tests/fixtures/c02a_su_lab.sql").read_text())
        c.execute("""INSERT INTO su_scope(db_oid,nonce,expires,project,node,employee,manager,pins)
            VALUES (%s,%s,clock_timestamp()+interval '1 hour',%s,%s,%s,%s,%s)""",
            [oid, su["nonce"], project.pk, node.pk, f.employee.pk, f.manager.pk, su["pins_json"]])
        c.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO tr_web;
            GRANT UPDATE(last_login,password) ON auth_user TO tr_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO tr_web""")
        for script in ("c02a_stock_transfer_lab", "c02_value_stock_baseline_lab", "c02_transit_lab"):
            c.execute(Path(f"tests/fixtures/{script}.sql").read_text())
        c.execute("INSERT INTO tr.anchor(binding,expires) VALUES(%s,clock_timestamp()+interval '1 hour')",
                  [json.dumps(s)])
    for site, qty, price, actor in ((src, 15, 100, f.sender), (dst, 5, 140, f.receiver)):
        with transaction.atomic(), connection.cursor() as c:
            source = evidence(site, qty, part(qty, price))
            source["author"] = actor.pk
            movement = opening(site, uuid4(), source)
            c.execute("""SELECT m.signed_qty,p.cost,o.source->>'author',m.created_at<=clock_timestamp(),
                            m.created_at>=transaction_timestamp(),pg_xact_status(m.xmin::text::xid8)='in progress' FROM inventory_stockmovement m
                         JOIN v03.origin o ON m.id=o.movement JOIN v03.part p USING(movement)
                         WHERE m.id=%s AND o.document=%s""", [movement, source["document"]])
            assert c.fetchone() == (qty, qty*price, str(actor.pk), True, True, True)

    def profile(role, module, **extra):
        return dict(DJANGO_SETTINGS_MODULE="config."+module, POSTGRES_USER=role,
                    POSTGRES_PASSWORD=f.secrets[role], ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                    GUNICORN_CMD_ARGS="--workers=3", **extra)

    f.lab = profile("tr_web", "c02_transit_lab_settings",
                    TR_COMMISSION=signing.dumps(s, salt="tr-lab"))
    f.su = profile("su_review", "c02a_su_lab_settings", SU_WRITER_PASSWORD=f.secrets["su_writer"],
                   SU_COMMISSION=signing.dumps(su, salt="su-lab"))
    f.ordinary = profile("su_ordinary", "staging_settings")
    connection.close()
    return f


def isolation(f):
    for role, secret in f.secrets.items():
        with runtime_connection(f.db, role, secret) as conn:
            web = role == "tr_web"
            assert conn.execute("""SELECT has_schema_privilege('tr','USAGE'),
                has_any_column_privilege('inventory_stocklocationbalance','UPDATE'),
                has_function_privilege('su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE'),
                has_any_column_privilege('inventory_stockmovement','INSERT'),pg_has_role('tr_bridge','MEMBER')
                """).fetchone() == (web, role in ("su_review", "su_ordinary"), role == "su_writer",
                                    role in ("su_review", "su_ordinary"), False)
            assert not conn.execute("""SELECT FROM pg_class WHERE relnamespace='tr'::regnamespace
                AND relkind IN ('r','v') AND (has_any_column_privilege(oid,'SELECT,INSERT,UPDATE')
                    OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
            grants = {name for name, in conn.execute("""SELECT proname FROM pg_proc
                WHERE pronamespace='tr'::regnamespace AND has_function_privilege(oid,'EXECUTE')""")}
            assert grants == ({"act", "read_scope"} if web else set())
            if web:
                for change in (dict(oid=0), dict(nonce=str(uuid4())), dict(warehouse_a=str(uuid4())),
                               dict(owner=str(uuid4())), dict(project=str(uuid4()))):
                    assert conn.execute("SELECT tr.read_scope(%s,%s)",
                        [json.dumps(f.scope | change), f.sender.pk]).fetchone() == (None,)
                assert conn.execute("SELECT tr.read_scope(%s,%s)",
                    [json.dumps(f.scope), f.employee.pk]).fetchone() == (None,)
    for change in ({"TR_COMMISSION": ""}, {"POSTGRES_USER": "su_ordinary"},
                   {"TR_COMMISSION": signing.dumps(f.scope | {"oid": 0}, salt="tr-lab")}):
        probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                               env=os.environ | f.lab | change, capture_output=True)
        assert probe.returncode and b"Isolated TR lab required" in probe.stderr
    print("PASS restricted web, original SU roles, membership alone insufficient, wrong settings and scope refused")


def issue(browser, origin, f):
    page = login(browser, origin, f.employee, f.password)
    page.get_by_role("link").filter(has_text=f.project.code).click()
    page.get_by_text("صرف الخامات التجريبي").click()
    page.get_by_text("طلب صرف جديد").click()
    page.locator("#id_first").select_option(str(f.src))
    page.locator("#id_qty").fill("8")
    page.get_by_text("حفظ المسودة").click()
    number = page.locator("#number").inner_text()
    manager = login(browser, origin, f.manager, f.password)
    manager.get_by_role("link").filter(has_text=f.project.code).click()
    manager.get_by_text("صرف الخامات التجريبي").click()
    manager.get_by_text(number, exact=True).click()
    expect(manager.get_by_text("اعتماد الصرف")).to_be_visible()
    return manager


def snapshot(db):
    tables = ("tr.document", "tr.request", "tr.proof", "tr.leg", "inventory_stocklocationbalance",
              "inventory_stockmovement", "inventory_stockissue", "inventory_stockissueline",
              "v03.origin", "v03.part", "test_transactions_auditevent")
    return {t: db.execute(sql.SQL("SELECT xmin::text,to_jsonb(r) FROM {} r ORDER BY to_jsonb(r)").format(
        sql.Identifier(*t.split(".")))).fetchall() for t in tables}


def unchanged(db, page, data, expected=404):
    before = snapshot(db)
    response = post(page, page.url, data)
    assert response.status == expected, response.status
    assert snapshot(db) == before


def position(db, page, f, a, b, t, count):
    for name, value in zip(("a", "b", "transit", "transit-value", "total", "average"),
                           (a, b, t, t*110, 2200, 110), strict=True):
        expect(page.locator("#"+name)).to_have_text(str(value))
    assert dict(db.execute("SELECT id,quantity FROM inventory_stocklocationbalance").fetchall()) == {
        f.src: a, f.dst: b}
    rows = db.execute("""SELECT kind,balance,l.quantity,amount,j.actor,p.reference FROM tr.leg l
                         JOIN tr.request j ON j.id=l.id LEFT JOIN tr.proof p ON p.id=l.proof
                         WHERE l.doc=(SELECT id FROM tr.document) ORDER BY l.prior""").fetchall()
    assert rows == [("OUT", f.src, 8, 880, f.sender.pk, None),
                    ("IN", f.dst, 3, 330, f.receiver.pk, "LAB-IN-1"),
                    ("IN", f.dst, 5, 550, f.receiver.pk, "LAB-IN-2")][:count]
    assert a+b+t == 20 and (a+b)*110+t*110 == 2200
    expect(page.locator(".leg")).to_have_count(count)
    print("PASS A/B/T", a, b, t, "in transit", t*110, "group 20/2200/110", count, "legs")


def rollback(db, page, balance, after):
    # Sequences survive rollback. Signal only if the trigger saw the actual new quantity.
    db.execute("""CREATE SEQUENCE tr.probe;
        CREATE FUNCTION tr.stop() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF NEW.balance=TG_ARGV[0]::uuid AND (SELECT quantity FROM public.inventory_stocklocationbalance
                WHERE id=NEW.balance)=TG_ARGV[1]::numeric THEN PERFORM nextval('tr.probe'); END IF;
            RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION tr.stop FROM PUBLIC""")
    db.execute(sql.SQL("CREATE TRIGGER stop BEFORE INSERT ON tr.leg FOR EACH ROW EXECUTE FUNCTION tr.stop({},{})")
               .format(sql.Literal(str(balance)), sql.Literal(str(after))))
    unchanged(db, page, form(page))
    assert db.execute("SELECT is_called FROM tr.probe").fetchone() == (True,)
    db.execute("DROP TRIGGER stop ON tr.leg; DROP FUNCTION tr.stop(); DROP SEQUENCE tr.probe")
    print("PASS failure after native UPDATE to", after, "seen in trigger, separate observer verified rollback")


def save(db, page, selector):
    data = form(page)
    with page.expect_response(lambda r: r.request.method == "POST") as res:
        page.locator(selector+" button").click()
    assert res.value.status == 302, res.value.status
    page.wait_for_load_state()
    unchanged(db, page, data, 302)
    return data


def journey(f, db, browser, origin, manager):
    sender = login(browser, origin, f.sender, f.password)
    sender.locator("#open-transit").click()
    sender.locator("[name=qty]").fill("8")
    draft = save(db, sender, "#create")
    unchanged(db, sender, draft | {"qty": "9"})
    doc = sender.locator("#doc").inner_text()
    position(db, sender, f, 15, 5, 0, 0)
    unchanged(db, sender, form(sender) | {"dst": str(f.src)})
    unchanged(db, sender, form(sender) | {"receiver": str(f.sender.pk)})
    receiver = login(browser, origin, f.receiver, f.password)
    receiver.locator("#open-transit").click()
    expect(receiver.locator("#doc")).to_have_text(doc)
    expect(receiver.locator("form")).to_have_count(0)
    rollback(db, sender, f.src, 7)
    save(db, sender, "#send")
    position(db, sender, f, 7, 5, 8, 1)
    before = snapshot(db)
    start(manager)
    denied = manager.evaluate("window.result")
    assert denied[:2] == [409, False] and ("لا يكفي" in denied[2] or "غير كاف" in denied[2])
    assert snapshot(db) == before
    assert db.execute("""SELECT h.status,l.qty,l.balance_id FROM inventory_stockissue h
        JOIN inventory_stockissueline l ON l.issue_id=h.id""").fetchall() == [("DRAFT", 8, f.src)]
    print("PASS #118 SU 8 refused HTTP 409 at A=7, DRAFT unchanged")

    receiver.reload()
    for i, (qty, b, t) in enumerate(((3, 8, 5), (5, 13, 0)), 1):
        expect(receiver.locator("#doc")).to_have_text(doc)
        reference = f"LAB-IN-{i}"
        if i == 2:
            unchanged(db, receiver, form(receiver) | {"qty": "5", "ref": "LAB-IN-1"})
        unchanged(db, receiver, form(receiver) | {"qty": str(t+qty+1), "ref": reference})
        receiver.locator("[name=qty]").fill(str(qty))
        receiver.locator("[name=ref]").fill(reference)
        proof = save(db, receiver, "#proof")
        unchanged(db, receiver, proof | {"ref": reference+"X"})
        expect(receiver.locator(".proof")).to_contain_text(reference)
        expect(receiver.locator("#b")).to_have_text(str(b-qty))
        stale = form(receiver)
        receiver.reload()
        assert stale["ticket"] != form(receiver)["ticket"]
        rollback(db, receiver, f.dst, b)
        if i == 2:
            before = snapshot(db)
            with db.transaction():
                db.execute("UPDATE tr.anchor SET receiver_active=false")
                start(receiver)
                pid = blocked(db, "tr_web", db.info.backend_pid)
            assert receiver.evaluate("window.result")[:2] == [404, False]
            unchanged(db, receiver, first)
            assert snapshot(db) == before
            db.execute("UPDATE tr.anchor SET receiver_active=true")
            print("PASS receiver revoked while waiting", pid, "no IN2, IN1 retained, replay refused")
        receipt = save(db, receiver, ".receive")
        if i == 1:
            first = receipt
        unchanged(db, receiver, stale)
        position(db, receiver, f, 7, b, t, i+1)
    unchanged(db, receiver, first, 302)
    # Verify the receipt identity returned below HTTP, with the same signed inputs.
    stamp = signing.loads(first["ticket"], salt="tr-lab-action", max_age=3600)
    original = db.execute("SELECT id FROM tr.leg WHERE prior=2").fetchone()
    before = snapshot(db)
    with runtime_connection(f.db, "tr_web", f.secrets["tr_web"]) as web:
        returned = web.execute("SELECT tr.act(%s,%s,%s,%s,%s,%s,%s,NULL,'')", [
            json.dumps(f.scope), stamp["actor"], stamp["key"], stamp["action"],
            stamp["doc"], stamp["version"], stamp["proof"]]).fetchone()
        assert original and returned == original
        web.commit()
    assert snapshot(db) == before
    print("PASS IN1 replay returned same receipt after completion", original[0])
    expect(receiver.locator("form")).to_have_count(0)
    assert db.execute("SELECT count(*),count(DISTINCT digest) FROM tr.request").fetchone() == (6, 6)
    assert db.execute("SELECT count(DISTINCT reference) FROM tr.proof").fetchone() == (2,)
    assert db.execute("SELECT count(*) FROM inventory_stockmovement WHERE event_kind='OPENING'").fetchone() == (2,)
    print("PASS single document, two independent originals, exact retries, stale and excess refused")


def run():
    django.setup()
    f = prepare()
    isolation(f)
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        before = unchanged_domain(db)
        with staging(f.lab) as (origin, owner):
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            print("Chromium", browser.version)
            with staging(f.ordinary) as (ordinary, _):
                page = login(browser, ordinary, f.employee, f.password)
                assert page.request.get(ordinary+f"/employees/projects/{f.project.pk}/stock-transit/").status == 404
            print("PASS ordinary route OFF")
            with staging(f.su) as (su, _):
                manager = issue(browser, su, f)
                journey(f, db, browser, origin, manager)
            browser.close()
        assert before == unchanged_domain(db)
        print("PASS transit", len(before), "unrelated domain tables unchanged")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

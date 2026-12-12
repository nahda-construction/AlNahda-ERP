"""C02-07 isolated PG18/HTTPS. Existing #118 SU and native opening services."""
from decimal import Decimal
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
from django.db import connection, transaction, IntegrityError
from playwright.sync_api import expect, sync_playwright
from psycopg import sql, errors

from tests.c02a_stock_transfer_browser import login, form, post, start, unchanged_domain
from tests.c01b_formal_order_inspection_browser import blocked
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging


def prepare(label):
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Project, Party, WorkNode
    from apps.inventory.models import Material, Warehouse, ValuationPool, StockLocationBalance, POOL_UNIQUE_CONSTRAINT
    from apps.inventory.services import ensure_general_stock_at_location, post_opening_stock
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
    print("PG", version, "fresh OID", oid, label)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    company = Party.objects.get(identity_kind="COMPANY")
    project = Project.objects.create(code="A07", name="مشروع الشركة التجريبي", owner_party=company)
    parent = WorkNode.objects.create(project=project, code="S07", name="نطاق", node_type="SCOPE")
    node = WorkNode.objects.create(project=project, parent=parent, parent_type="SCOPE",
                                   code="N03", name="بند التنفيذ", node_type="ITEM")
    material = Material.objects.create(code="M07", name="خامة تجريبية", base_unit="EA", valuation_method="MWA")
    a, b = [Warehouse.objects.create(code=k, name=k) for k in ("GENERAL-07", "PROJECT-07")]
    (general, src), (same, spare) = [
        ensure_general_stock_at_location(owner_id=company.pk, material_id=material.pk, warehouse_id=w.pk)
        for w in (a, b)]
    assert general == same and general.project_id is None and src.pk != spare.pk
    try:
        with transaction.atomic():
            ValuationPool.objects.create(scope_type="GENERAL_COMPANY", material=material,
                                         owner=company, general_owner_kind="COMPANY")
            raise AssertionError("Duplicate general pool")
    except IntegrityError as exc:
        assert exc.__cause__.diag.constraint_name == POOL_UNIQUE_CONSTRAINT
    print("PASS UAT-INV-17 one NULL-project pool, two native locations, duplicate rejected")
    pool = ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=project, owner=company, material=material)
    dst = StockLocationBalance.objects.create(pool=pool, warehouse=b)
    f = SimpleNamespace(db=db, project=project, src=src.pk, dst=dst.pk, spare=spare.pk, password=token_hex(24))
    grantor = make_grantor()
    for key in ("sender", "receiver", "employee", "manager"):
        actor = make_employee("a07-"+key)
        actor.set_password(f.password)
        actor.save(update_fields=["password"])
        if key != "sender":
            grant_project_access(actor=grantor, user=actor, project=project,
                                 role="MANAGER" if key == "manager" else "OPERATOR")
        setattr(f, key, actor)
    f.secrets = {role: token_hex(24) for role in ("su_review", "su_writer", "su_ordinary", "a07_web")}
    native_provision(db, f.secrets)
    pins = {str(dst.pk): list(map(str, (pool.pk, company.pk, material.pk, b.pk)))}
    su = dict(database=name, oid=oid, nonce=str(uuid4()), employee=f.employee.pk, manager=f.manager.pk,
              project=str(project.pk), node=str(node.pk), pins_json=json.dumps(pins))
    batches = [(src, 100, 200), (dst, 50, 240)]
    if label == "split":
        batches = [(src, 20, 200), (spare, 80, 200), (dst, 50, 240)]
    origins = {str(site.pk): dict(document=str(uuid4()), quantity=q, price=price, currency="EGP", unit="EA")
               for site, q, price in batches if label != "missing" or site != src}
    s = f.scope = su | dict(role="a07_web", sender=f.sender.pk, receiver=f.receiver.pk,
        owner=str(company.pk), material=str(material.pk), general_pool=str(general.pk), project_pool=str(pool.pk),
        src=str(src.pk), dst=str(dst.pk), warehouse_a=str(a.pk), warehouse_b=str(b.pk), state="AVAILABLE",
        currency="EGP", unit="EA", origins=origins)
    with transaction.atomic(), connection.cursor() as c:
        c.execute(Path("tests/fixtures/c02a_su_lab.sql").read_text())
        c.execute("""INSERT INTO su_scope(db_oid,nonce,expires,project,node,employee,manager,pins)
            VALUES (%s,%s,clock_timestamp()+interval '1 hour',%s,%s,%s,%s,%s)""",
            [oid, su["nonce"], project.pk, node.pk, f.employee.pk, f.manager.pk, su["pins_json"]])
        c.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO a07_web;
            GRANT UPDATE(last_login,password) ON auth_user TO a07_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO a07_web""")
        c.execute(Path("tests/fixtures/c02_same_owner_allocation_lab.sql").read_text())
        c.execute("INSERT INTO a07.anchor(binding,expires) VALUES(%s,clock_timestamp()+interval '1 hour')",
                  [json.dumps(s)])
    for site, qty, price in batches:
        m = post_opening_stock(balance_id=site.pk, quantity=Decimal(qty))
        with connection.cursor() as c:
            c.execute("""SELECT m.signed_qty,c.amount,c.opening::text,c.xmin=m.xmin
                         FROM inventory_stockmovement m LEFT JOIN a07.cost c ON c.movement=m.id
                         WHERE m.id=%s AND m.event_kind='OPENING'""", [m.pk])
            proof = origins.get(str(site.pk))
            assert c.fetchone() == ((qty, qty*price, proof["document"], True) if proof else (qty, None, None, None))
        print("OPENING", m.pk, qty, qty*price if proof else "unverified")

    def profile(role, module, **extra):
        return dict(DJANGO_SETTINGS_MODULE="config."+module, POSTGRES_USER=role,
                    POSTGRES_PASSWORD=f.secrets[role], ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                    GUNICORN_CMD_ARGS="--workers=3", **extra)

    f.lab = profile("a07_web", "c02_same_owner_allocation_lab_settings",
                    A07_COMMISSION=signing.dumps(s, salt="a07-lab"))
    f.su = profile("su_review", "c02a_su_lab_settings", SU_WRITER_PASSWORD=f.secrets["su_writer"],
                   SU_COMMISSION=signing.dumps(su, salt="su-lab"))
    f.ordinary = profile("su_ordinary", "staging_settings")
    connection.close()
    return f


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


def isolation(f):
    for role, secret in f.secrets.items():
        with runtime_connection(f.db, role, secret) as conn:
            web = role == "a07_web"
            assert conn.execute("""SELECT has_schema_privilege('a07','USAGE'),
                has_any_column_privilege('inventory_stocklocationbalance','UPDATE'),
                has_function_privilege('su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE'),
                has_any_column_privilege('inventory_stockmovement','INSERT'),pg_has_role('a07_bridge','MEMBER')
                """).fetchone() == (web, role in ("su_review", "su_ordinary"), role == "su_writer",
                                    role in ("su_review", "su_ordinary"), False)
            assert not conn.execute("""SELECT FROM pg_class WHERE relnamespace='a07'::regnamespace
                AND relkind IN ('r','v') AND (has_any_column_privilege(oid,'SELECT,INSERT,UPDATE')
                    OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
            grants = {name for name, in conn.execute("""SELECT proname FROM pg_proc
                WHERE pronamespace='a07'::regnamespace AND has_function_privilege(oid,'EXECUTE')""")}
            assert grants == ({"send", "confirm", "read_scope"} if web else set())
            if web:
                for change in (dict(oid=0), dict(nonce=str(uuid4())), dict(warehouse_a=str(uuid4())),
                               dict(owner=str(uuid4())), dict(project=str(uuid4()))):
                    assert conn.execute("SELECT a07.read_scope(%s,%s)",
                        [json.dumps(f.scope | change), f.sender.pk]).fetchone() == (None,)
                assert conn.execute("SELECT a07.read_scope(%s,%s)",
                    [json.dumps(f.scope), f.employee.pk]).fetchone() == (None,)
    for change in ({"A07_COMMISSION": ""}, {"POSTGRES_USER": "su_ordinary"},
                   {"A07_COMMISSION": signing.dumps(f.scope | {"oid": 0}, salt="a07-lab")}):
        probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                               env=os.environ | f.lab | change, capture_output=True)
        assert probe.returncode and b"Isolated A07 lab required" in probe.stderr
    print("PASS restricted web, original SU roles, membership alone insufficient, wrong settings and scope refused")


def state(db):
    tables = ("inventory_stocklocationbalance", "inventory_stockmovement", "inventory_stockissue",
              "inventory_stockissueline", "su_request", "test_transactions_auditevent",
              "a07.envelope", "a07.document", "a07.confirmation", "a07.leg", "a07.cost")
    return [db.execute(f"SELECT xmin::text,* FROM {table} ORDER BY 2,3").fetchall() for table in tables]


def balances(db, f, src, dst, cost_a, cost_b):
    for site, qty, cost in ((f.src, src, cost_a), (f.dst, dst, cost_b)):
        assert db.execute("""SELECT b.quantity,(a07.position_at(b.id)->>'value')::numeric
            FROM inventory_stocklocationbalance b WHERE b.id=%s""", [site]).fetchone() == (qty, cost)


def issue(browser, origin, f):
    page = login(browser, origin, f.employee, f.password)
    page.get_by_role("link").filter(has_text=f.project.code).click()
    page.get_by_text("صرف الخامات التجريبي").click()
    page.get_by_text("طلب صرف جديد").click()
    page.locator("#id_first").select_option(str(f.dst))
    page.locator("#id_qty").fill("10")
    page.get_by_text("حفظ المسودة").click()
    number = page.locator("#number").inner_text()
    manager = login(browser, origin, f.manager, f.password)
    manager.get_by_role("link").filter(has_text=f.project.code).click()
    manager.get_by_text("صرف الخامات التجريبي").click()
    manager.get_by_text(number, exact=True).click()
    expect(manager.get_by_text("اعتماد الصرف")).to_be_visible()
    return manager


def failures(db, f, page, data):
    before = state(db)
    # The worker must observe changes committed while waiting on the actual balance.
    for table, field, key in (("a07.anchor", "receiver_active", "singleton"),
                              ("inventory_warehouse", "active", "id='"+f.scope["warehouse_b"]+"'")):
        with db.transaction():
            db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [f.dst])
            start(page)
            blocked(db, "a07_web", db.info.backend_pid)
            db.execute(f"UPDATE {table} SET {field}=false WHERE {key}")
        assert page.evaluate("window.result")[0] == 404
        assert state(db) == before
        db.execute(f"UPDATE {table} SET {field}=true WHERE {key}")
    print("PASS right and warehouse lost while waiting, both 404, no debit")
    for direction in ("OUT", "IN"):
        db.execute("""CREATE SEQUENCE a07.seen;
            CREATE FUNCTION a07.stop() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog AS $$
            BEGIN
                IF NEW.direction=TG_ARGV[0] THEN
                    IF NEW.direction='OUT' AND NEW.amount=-6000 OR NEW.direction='IN' AND
                        (SELECT sum(amount)=0 AND count(*)=2 FROM a07.leg)
                    THEN PERFORM nextval('a07.seen'); END IF;
                    RAISE serialization_failure;
                END IF;
                RETURN NULL;
            END $$;
            REVOKE ALL ON FUNCTION a07.stop FROM PUBLIC;
            CREATE TRIGGER stop AFTER INSERT ON a07.leg FOR EACH ROW EXECUTE FUNCTION a07.stop('"""
            + direction + "')")
        assert post(page, page.url, data).status == 409
        assert db.execute("SELECT is_called FROM a07.seen").fetchone() == (True,) and state(db) == before
        db.execute("DROP TRIGGER stop ON a07.leg; DROP FUNCTION a07.stop(); DROP SEQUENCE a07.seen")
        print("PASS rollback after", direction, "document and both openings retained")


def guard_failure(db, manager):
    before = state(db)
    # In this disposable transaction only, simulate a missing unit of the final debit.
    # The test probe never raises. Only the deferred completeness check rejects it.
    db.execute("""CREATE SEQUENCE a07.seen;
        CREATE FUNCTION a07.short_debit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
            IF EXISTS(SELECT FROM a07.cost WHERE issue=NEW.stock_issue_id AND amount=-2250) THEN
                UPDATE public.inventory_stocklocationbalance SET quantity=quantity+1
                    WHERE id=(SELECT balance_id FROM a07.su WHERE id=NEW.stock_issue_id) AND quantity=70;
                IF FOUND THEN PERFORM nextval('a07.seen'); END IF;
            END IF;
            RETURN NULL;
        END $$;
        REVOKE ALL ON FUNCTION a07.short_debit FROM PUBLIC;
        CREATE TRIGGER short_debit AFTER INSERT ON test_transactions_auditevent
        FOR EACH ROW EXECUTE FUNCTION a07.short_debit()""")
    assert post(manager, manager.url, form(manager) | {"approve": "yes"}).status == 500
    assert db.execute("SELECT is_called FROM a07.seen").fetchone() == (True,)
    assert state(db) == before
    db.execute("""DROP TRIGGER short_debit ON test_transactions_auditevent;
        DROP FUNCTION a07.short_debit(); DROP SEQUENCE a07.seen""")
    print("PASS deferred failure at commit, HTTP 500 in unchanged SU, entire DRAFT snapshot retained")


def verify_allocation(db, f, doc):
    assert db.execute("""SELECT direction,delta,amount,balance_id,c.xmin=l.xmin
        FROM a07.confirmation c JOIN a07.leg l USING(document_id)
        WHERE c.document_id=%s AND c.receiver=%s ORDER BY direction""", [doc, f.receiver.pk]).fetchall() == [
            ("IN", 30, 6000, f.dst, True), ("OUT", -30, -6000, f.src, True)]
    assert db.execute("""SELECT d.sender,d.version=c.version,d.quantity=c.quantity
        FROM a07.document d JOIN a07.confirmation c ON c.document_id=d.id""").fetchall() == [(f.sender.pk, True, True)]
    assert db.execute("SELECT count(*) FROM a07.leg").fetchone() == (2,)
    assert db.execute("SELECT count(*) FROM inventory_stockmovement WHERE event_kind<>'ISSUE'").fetchone() == (2,)


def verify_su(db, f, manager):
    balances(db, f, 70, 70, 14000, 15750)
    rows = db.execute("""SELECT m.id,e.issue,encode(e.fingerprint,'hex'),m.signed_qty,c.amount,
            c.basis_qty,c.basis_value,b.quantity,h.approved_by_id,a.actor_id,a.prior_state,a.next_state,
            m.xmin=c.xmin AND m.xmin=b.xmin AND m.xmin=h.xmin AND m.xmin=a.xmin
        FROM inventory_stockmovement m JOIN a07.cost c ON c.movement=m.id
        JOIN a07.envelope e ON e.issue=c.issue AND e.line=m.issue_line_id
        JOIN inventory_stockissue h ON h.id=e.issue AND h.status='APPROVED'
        JOIN test_transactions_auditevent a ON a.stock_issue_id=h.id AND a.event_type='APPROVED'
        JOIN inventory_stocklocationbalance b ON b.id=m.balance_id
        WHERE m.event_kind='ISSUE' AND b.id=%s""", [f.dst]).fetchall()
    assert len(rows) == 1 and rows[0][3:] == (-10, -2250, 80, 18000, 70, f.manager.pk, f.manager.pk,
                                            "DRAFT", "APPROVED", True), rows
    assert db.execute("SELECT count(*) FROM inventory_stockmovement").fetchone() == (3,)
    assert db.execute("SELECT sum(amount) FROM a07.cost").fetchone() == (29750,)
    saved = state(db)
    assert post(manager, manager.url, f.approval).status == 409
    assert saved == state(db)
    print("PASS N03 native ISSUE", *rows[0][:3], "80/18000 -> 70/15750, 2250; audit and approval same xid, replay 409")


def journey(f, db, browser, origin, owner, label):
    sender = login(browser, origin, f.sender, f.password)
    sender.locator("#open-allocations").click()
    root = sender.url
    assert sender.request.get(root.replace(origin, owner)).status == 404
    assert sender.request.get(root.replace(str(f.project.pk), str(uuid4()))).status == 404
    if label in ("missing", "split"):
        expect(sender.locator("#src-value")).to_have_text("غير مثبتة")
        expect(sender.locator("#src-qty")).to_have_text("20" if label == "split" else "100")
        before = state(db)
        sender.locator("#new").click()
        sender.locator("[name=quantity]").fill("30")
        assert post(sender, sender.url, form(sender)).status == 409 and state(db) == before
        print("PASS", label, "known site quantity, value unverified; no pooled fallback or document")
        return
    balances(db, f, 100, 50, 20000, 12000)
    sender.locator("#new").click()
    send_url = sender.url
    sender.locator("[name=quantity]").fill("30")
    payload = form(sender)
    assert post(sender, send_url, payload | {"quantity": "101"}).status == 409
    sender.locator("#send button").click()
    doc = sender.locator("#doc-id").inner_text()
    version = sender.locator("#version").inner_text()
    expect(sender.locator("#status")).to_have_attribute("data-status", "PENDING_RECEIPT")
    assert db.execute("SELECT count(*) FROM a07.leg").fetchone() == (0,)
    balances(db, f, 100, 50, 20000, 12000)
    saved = state(db)
    replay = post(sender, send_url, payload)
    assert replay.status == 302 and doc in replay.headers["location"]
    assert post(sender, send_url, payload | {"quantity": "29"}).status == 409
    with runtime_connection(f.db, "a07_web", f.secrets["a07_web"]) as web:
        try:
            web.execute("SELECT a07.send(%s,%s,%s,30)",
                        [json.dumps(f.scope | {"src": str(f.spare)}), f.sender.pk, payload["key"]])
            raise AssertionError("Cross-site replay")
        except errors.InsufficientPrivilege:
            web.rollback()
    receiver = login(browser, origin, f.receiver, f.password)
    receiver.locator("#open-allocations").click()
    assert receiver.request.get(send_url).status == 404
    receiver.locator(f'a[data-document="{doc}"]').click()
    expect(receiver.locator("#version")).to_have_text(version)
    expect(receiver.locator("#quantity")).to_have_text("30")
    data = form(receiver)
    assert post(receiver, receiver.url, data | {"quantity": "29"}).status == 409
    assert post(receiver, receiver.url, data | {"version": str(uuid4())}).status == 409
    assert saved == state(db)
    print("PASS pending", doc, version, "no reservation; issue replay, quantity/version/site conflicts")
    if label == "race":
        sender.goto(root)
        sender.locator("#new").click()
        sender.locator("[name=quantity]").fill("90")
        sender.locator("#send button").click()
        other = sender.locator("#doc-id").inner_text()
        stale = login(browser, origin, f.receiver, f.password)
        stale.locator("#open-allocations").click()
        stale.locator(f'a[data-document="{other}"]').click()
        prior = form(stale)
    with staging(f.su) as (su_site, _):
        if label == "journey":
            failures(db, f, receiver, data)
            receiver.locator("#confirm button").click()
            expect(receiver.locator("#cost")).to_have_text("6000.00")
            expect(receiver.locator("#dst-average")).to_have_text("225.0000")
            verify_allocation(db, f, doc)
            balances(db, f, 70, 80, 14000, 18000)
            assert db.execute("""SELECT count(*) FROM a07.leg l JOIN inventory_stocklocationbalance b
                ON b.id=l.balance_id WHERE l.xmin=b.xmin""").fetchone() == (2,)
            print("PASS UAT-INV-03 70/14000 + 80/18000, 150/32000; OUT/IN and balances same xid")
            manager = issue(browser, su_site, f)
            f.approval = form(manager) | {"approve": "yes"}
            guard_failure(db, manager)
            manager.get_by_text("اعتماد الصرف").click()
            expect(manager.locator(".movement")).to_be_visible()
        else:
            # The draft predates allocation in this independent race. Both actors wait
            # for the actual project balance. SU must re-read the post-allocation MWA.
            manager = issue(browser, su_site, f)
            f.approval = form(manager) | {"approve": "yes"}
            with db.transaction():
                db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [f.dst])
                start(receiver)
                first = blocked(db, "a07_web", db.info.backend_pid)
                start(manager)
                second = blocked(db, "su_review", first)
            assert receiver.evaluate("window.result")[:2] == [200, True]
            assert manager.evaluate("window.result")[:2] == [200, True]
            print("PASS allocation -> SU wait chain", first, second, "no stale 50/12000 basis")
        verify_su(db, f, manager)
    verify_allocation(db, f, doc)
    if label == "race":
        unchanged = state(db)
        assert post(stale, stale.url, prior).status == 409 and unchanged == state(db)
        print("PASS pending 90 now exceeds 70; no partial allocation")
    receiver.reload()
    expect(receiver.locator("#src-value")).to_have_text("14000.00")
    expect(receiver.locator("#dst-value")).to_have_text("15750.00")
    expect(receiver.locator("#dst-qty")).to_have_text("70")
    saved = state(db)
    same = post(receiver, receiver.url, data)
    assert same.status == 302 and doc in same.headers["location"]
    assert post(receiver, receiver.url, data | {"key": str(uuid4())}).status == 409
    assert post(receiver, receiver.url, data | {"version": str(uuid4())}).status == 409
    db.execute("UPDATE a07.anchor SET receiver_active=false")
    assert post(receiver, receiver.url, data).status == 404 and saved == state(db)
    print("PASS replay after SU, mismatched key/version and revoked replay refused; original records unchanged")


def run(label):
    django.setup()
    f = prepare(label)
    if label == "journey":
        isolation(f)
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        before = unchanged_domain(db)
        with staging(f.lab) as (origin, owner):
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            print("Chromium", browser.version)
            if label == "journey":
                with staging(f.ordinary) as (ordinary, _):
                    page = login(browser, ordinary, f.employee, f.password)
                    assert page.request.get(ordinary+f"/employees/projects/{f.project.pk}/stock-allocations/").status == 404
                with db.transaction(force_rollback=True):
                    db.execute("""UPDATE projects_project SET owner_party_id=(
                        SELECT owner_party_id FROM projects_project WHERE code='DEMO-A') WHERE id=%s""", [f.project.pk])
                    assert db.execute("SELECT count(*) FROM a07.route").fetchone() == (0,)
                print("PASS ordinary URL absent, actual owner mismatch invalidates route")
            journey(f, db, browser, origin, owner, label)
            browser.close()
        assert before == unchanged_domain(db)
        print("PASS", label, len(before), "unrelated domain tables unchanged")


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in (["journey"], ["race"], ["missing"], ["split"]):
        raise SystemExit("Run with assertions enabled via the isolated runner")
    run(sys.argv[1])

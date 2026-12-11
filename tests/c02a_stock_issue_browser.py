"""Run only via run_c02a_stock_issue_browser.sh against its new PG18 container."""
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from secrets import token_hex
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, OWNER, STAFF, staging


def provision(db, passwords):
    from django.db import connection

    with connection.cursor() as c:
        c.execute("CREATE ROLE su_insert NOLOGIN")
        for name, password in passwords.items():
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)))
    for role in ("su_review", "su_ordinary"):
        for script in ("s1_05_runtime_grants.sql", "s1_08_inventory_runtime_grants.sql"):
            subprocess.run(["docker", "exec", "-i", os.environ["SU_CONTAINER"], "psql", "-Xq",
                            "-v", "ON_ERROR_STOP=1", "-U", db["USER"], "-d", db["NAME"],
                            "-v", f"runtime_role={role}"], input=(Path("ops/postgres") / script).read_bytes(),
                           stdout=subprocess.DEVNULL, check=True)


def run():
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.models import ProjectAccess
    from apps.access_control.services import grant_project_access, revoke_project_access
    from apps.inventory.models import StockLocationBalance, ValuationPool
    from apps.inventory.services import post_opening_stock
    from tests.test_s1_07_inventory_constraints import create_material
    from tests.test_s1_08_stock_rollback import seed_stock
    from tests.test_s1_09_stock_issue import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert re.fullmatch("erp_su_[a-f0-9]{12}", db["NAME"]) and db["HOST"] == "127.0.0.1"
    assert os.environ["SU_CONTAINER"] == "nahda-c02a-" + db["NAME"][-12:]
    with connection.cursor() as c:
        c.execute("""SELECT current_database(), oid, pg_get_userbyid(datdba), host(inet_server_addr()),
            current_setting('server_version_num')::int, (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, oid, owner, host, pg, tables = c.fetchone()
        assert (name, owner, host, pg // 10000, tables) == (db["NAME"], db["USER"], "127.0.0.1", 18, 0)
    print("PG", pg, "empty loopback fixture OID", oid)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    sample = SimpleNamespace()
    seed_stock(sample)
    first = sample.balance
    second = StockLocationBalance.objects.create(
        warehouse=sample.other_balance.warehouse,
        pool=ValuationPool.objects.create(scope_type="PROJECT_STOCK", project=sample.project,
                                         owner=sample.pool.owner, material=create_material("SU-SECOND")))
    for b, q in ((first, 13), (second, 14), (sample.other_balance, 9)):
        post_opening_stock(balance_id=b.pk, quantity=Decimal(q))

    grantor = make_grantor()
    employee, manager, outsider = [make_employee("su-" + name) for name in ("operator", "manager", "other")]
    password = token_hex(24)

    def grant(actor):
        return grant_project_access(actor=grantor, user=actor, project=sample.project,
                                    role="MANAGER" if actor == manager else "OPERATOR")

    for actor in (employee, manager, outsider):
        actor.set_password(password)
        actor.save(update_fields=["password"])
        grant(actor)
    grant_project_access(actor=grantor, user=employee, project=sample.other_project, role="OPERATOR")
    passwords = {role: token_hex(24) for role in ("su_review", "su_writer", "su_ordinary")}
    provision(db, passwords)
    pins = {str(b.pk): list(map(str, (b.pool_id, b.pool.owner_id, b.pool.material_id, b.warehouse_id)))
            for b in (first, second)}
    scope = dict(database=name, oid=oid, nonce=str(uuid4()), employee=employee.pk, manager=manager.pk,
                 project=str(sample.project.pk), node=str(sample.node.pk), pins_json=json.dumps(pins))
    with transaction.atomic(), connection.cursor() as c:
        c.execute(Path("tests/fixtures/c02a_su_lab.sql").read_text())
        c.execute("""INSERT INTO su_scope(db_oid,nonce,expires,project,node,employee,manager,pins)
            VALUES (%s,%s,clock_timestamp()+interval '1 hour',%s,%s,%s,%s,%s)""",
                  [oid, scope["nonce"], sample.project.pk, sample.node.pk, employee.pk, manager.pk, scope["pins_json"]])
    for role, secret in passwords.items():
        with runtime_connection(db, role, secret) as conn:
            assert conn.execute("""SELECT current_user=session_user,
                has_any_column_privilege('inventory_stockissue','INSERT'),
                has_any_column_privilege('inventory_stockissueline','INSERT'),
                has_function_privilege('su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE'),
                has_any_column_privilege('inventory_stocklocationbalance','UPDATE'),
                has_table_privilege('inventory_stockmovement','INSERT'),
                has_table_privilege('su_request','INSERT,UPDATE,DELETE')""").fetchone() == (
                    True, False, False, role == "su_writer", role != "su_writer", role != "su_writer", False)
    print("ACL: ordinary and review no writer, all no direct draft INSERT, writer no movement/balance")
    env = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
               ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="su_ordinary", POSTGRES_PASSWORD=passwords["su_ordinary"])
    lab = env | dict(DJANGO_SETTINGS_MODULE="config.c02a_su_lab_settings", POSTGRES_USER="su_review",
                     POSTGRES_PASSWORD=passwords["su_review"], SU_WRITER_PASSWORD=passwords["su_writer"],
                     SU_COMMISSION=signing.dumps(scope, salt="su-lab"), GUNICORN_CMD_ARGS="--workers=3")
    for rejected in (db["USER"], "su_ordinary"):
        probe = subprocess.run([sys.executable, "-c", "import django; django.setup(); import config.c02a_su_lab_urls"],
                               env=os.environ | lab | {"POSTGRES_USER": rejected}, capture_output=True)
        assert probe.returncode and b"Isolated SU lab required" in probe.stderr
    project = f"/employees/projects/{sample.project.pk}/"
    root = project + "stock-issues/"
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as evidence, sync_playwright() as driver:
        evidence.autocommit = True
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)

        def login(actor):
            page = browser.new_context(ignore_https_errors=True).new_page()
            page.set_default_timeout(5000)
            page.goto(origin + LOGIN)
            page.locator('[name=username]').fill(actor.username)
            page.locator('[name=password]').fill(password)
            page.locator('button[type=submit]').click()
            page.get_by_role("link").filter(has_text=sample.project.code).click()
            expect(page).to_have_url(origin + project)
            return page

        with staging(env) as (origin, _):
            ordinary = login(employee)
            expect(ordinary.get_by_text("صرف الخامات التجريبي")).to_have_count(0)
            assert ordinary.request.get(origin + root).status == 404
            ordinary.context.close()
            print("Ordinary project HTTPS no link, direct 404, owner and ordinary lab settings rejected")
        with staging(lab) as (origin, _):
            cycle(origin, login, evidence, sample, first, second, employee, manager, outsider,
                  grant, grantor, revoke_project_access, ProjectAccess)
        browser.close()


def cycle(origin, login, db, sample, a, b, employee, manager, outsider, grant, grantor, revoke, access):
    project = origin + f"/employees/projects/{sample.project.pk}/"
    root = project + "stock-issues/"
    new = root + "new/"

    def state():
        return db.execute("""
            SELECT (SELECT quantity FROM inventory_stocklocationbalance WHERE id=%s),
                   (SELECT quantity FROM inventory_stocklocationbalance WHERE id=%s),
                   (SELECT count(*) FROM inventory_stockmovement WHERE event_kind='ISSUE'),
                   (SELECT count(*) FROM test_transactions_auditevent WHERE stock_issue_id IS NOT NULL),
                   (SELECT count(*) FROM inventory_stockissue),
                   (SELECT count(*) FROM inventory_stockissueline),
                   (SELECT count(*) FROM su_request)
        """, [a.pk, b.pk]).fetchone()

    def post(page, url, values):
        return page.request.post(url, form=values, headers={"Referer": url}, max_redirects=0)

    def form(page):
        return page.locator("form").evaluate("f => Object.fromEntries(new FormData(f))")

    def enter(actor):
        page = login(actor)
        page.get_by_text("صرف الخامات التجريبي").click()
        expect(page).to_have_url(root)
        return page

    def draft(q, extra=None, first=a, second=b):
        op.goto(root)
        op.get_by_text("طلب صرف جديد").click()
        expect(op).to_have_url(new)
        op.locator("#id_first").select_option(str(first.pk))
        op.locator("#id_qty").fill(str(q))
        if extra:
            op.locator("#id_second").select_option(str(second.pk))
            op.locator("#id_extra").fill(str(extra))
        data = form(op)
        op.get_by_text("حفظ المسودة").click()
        expect(op.get_by_role("status")).to_have_text("مسودة")
        expect(op.locator(".movement")).to_have_count(0)
        return op.locator("#number").inner_text(), op.url, data

    def open_issue(page, issue):
        page.goto(root)
        page.get_by_text(issue[0], exact=True).click()
        expect(page).to_have_url(issue[1])
        return form(page) | {"approve": "yes"}

    def revoke_now(actor):
        @owner_db
        def change():
            revoke(actor=grantor, membership_id=access.objects.get(user=actor, project=sample.project).pk)
        change()

    def wait_for_stock(n):
        end = monotonic() + 6
        while monotonic() < end:
            db.execute("SELECT pg_stat_clear_snapshot()")
            if db.execute("""SELECT count(*) FROM pg_stat_activity WHERE usename='su_review'
                AND wait_event_type='Lock' AND query LIKE '%%inventory_stocklocationbalance%%'
                AND cardinality(pg_blocking_pids(pid))>0""").fetchone()[0] >= n:
                return
            sleep(.05)
        raise AssertionError("missing stock lock wait")

    def pending(page):
        page.evaluate("""() => {
            const f = document.querySelector('form');
            window.suResult = fetch(f.action, {method:'POST',body:new FormData(f,f.querySelector('button'))})
                .then(r => r.status);
        }""")

    op = enter(employee)
    assert state() == (13, 14, 0, 0, 0, 0, 0)
    pair = draft(2, 4)
    ref, detail, data = pair
    assert state() == (13, 14, 0, 0, 1, 2, 1)
    op.goto(root)
    op.get_by_text(ref).click()
    expect(op.locator(".current")).to_have_text(["13,0000", "14,0000"])
    assert post(op, new, data).headers["location"] == detail.removeprefix(origin)
    assert post(op, new, data | {"qty": "1"}).status == 409
    assert post(op, new, data | {"node": str(sample.other_node.pk)}).status == 400
    local_node = db.execute("SELECT id FROM projects_worknode WHERE code='A-ACT-1' AND project_id=%s",
                            [sample.project.pk]).fetchone()[0]
    assert post(op, new, data | {"node": str(local_node)}).status == 400
    assert post(op, new, data | {"first": str(sample.other_balance.pk)}).status == 400
    assert post(op, new, data | {"key": str(uuid4()), "first": str(sample.other_balance.pk)}).status == 400
    assert op.request.get(root.replace(str(sample.project.pk), str(sample.other_project.pk))).status == 404
    assert post(op, detail, {"approve": "yes", "csrfmiddlewaretoken": data["csrfmiddlewaretoken"]}).status == 404
    other = login(outsider)
    expect(other.get_by_text("صرف الخامات التجريبي")).to_have_count(0)
    assert other.request.get(detail).status == 404
    other.context.close()
    mgr = enter(manager)
    assert mgr.request.get(new).status == 404
    decision = open_issue(mgr, pair)
    assert state() == (13, 14, 0, 0, 1, 2, 1)
    print("Two-line browser DRAFT, reopen, replay/conflict, direct scope and role refusals PASS")

    # Only the disposable fixture changes here, never a line or an approved record.
    for pos in range(4):
        db.execute("UPDATE su_scope SET pins=jsonb_set(pins,%s,to_jsonb(%s::text))",
                   [[str(a.pk), str(pos)], str(uuid4())])
        assert mgr.request.get(detail).status == 404
        assert post(mgr, detail, decision).status == 404
        assert post(op, new, data).status == 404
        assert mgr.request.get(root).status == 404
        db.execute("UPDATE su_scope SET pins=jsonb_set(pins,%s,to_jsonb(%s::text))",
                   [[str(a.pk), str(pos)], str((a.pool_id, a.pool.owner_id, a.pool.material_id, a.warehouse_id)[pos])])
    # Commit a narrower assignment while the decision is waiting for stock.
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [b.pk])
        pending(mgr)
        wait_for_stock(1)
        pins = db.execute("SELECT pins FROM su_scope").fetchone()[0]
        db.execute("UPDATE su_scope SET pins=pins-%s::text", [str(b.pk)])
    assert mgr.evaluate("window.suResult") == 404
    assert state() == (13, 14, 0, 0, 1, 2, 1)
    db.execute("UPDATE su_scope SET pins=%s", [json.dumps(pins)])
    print("Scope narrowed during confirmed balance wait: 404, unchanged")

    # Fail once at the last write of each transaction.
    db.execute("""CREATE FUNCTION su_test_fail() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'SU intentional rollback'; END $$;
        CREATE TRIGGER su_draft_stop AFTER INSERT ON su_request
        FOR EACH ROW EXECUTE FUNCTION su_test_fail()""")
    assert post(op, new, data | {"key": str(uuid4())}).status == 500
    db.execute("DROP TRIGGER su_draft_stop ON su_request")
    assert state() == (13, 14, 0, 0, 1, 2, 1)
    db.execute("""CREATE TRIGGER su_test_stop AFTER INSERT ON test_transactions_auditevent
        FOR EACH ROW WHEN (NEW.stock_issue_id IS NOT NULL) EXECUTE FUNCTION su_test_fail()""")
    assert post(mgr, detail, decision).status == 500
    db.execute("DROP TRIGGER su_test_stop ON test_transactions_auditevent; DROP FUNCTION su_test_fail()")
    assert state() == (13, 14, 0, 0, 1, 2, 1)
    mgr.get_by_text("اعتماد الصرف").click()
    expect(mgr.get_by_role("status")).to_have_text("معتمد")
    expect(mgr.locator(".movement")).to_have_text(["-2,0000", "-4,0000"])
    expect(mgr.locator(".current")).to_have_text(["11,0000", "10,0000"])
    assert post(mgr, detail, decision).status == 409
    assert post(op, new, data).status == 302
    assert state() == (11, 10, 2, 1, 1, 2, 1)
    assert db.execute("""SELECT h.created_by_id,h.approved_by_id,e.actor_id,l.balance_id,m.signed_qty
        FROM inventory_stockissue h JOIN test_transactions_auditevent e ON e.stock_issue_id=h.id
        JOIN inventory_stockissueline l ON l.issue_id=h.id JOIN inventory_stockmovement m ON m.issue_line_id=l.id
        WHERE h.document_no=%s AND h.status='APPROVED' ORDER BY l.line_no""", [ref]).fetchall() == [
            (employee.pk, manager.pk, manager.pk, a.pk, -2), (employee.pk, manager.pk, manager.pk, b.pk, -4)]
    print("Late rollback, retry, two movements one approval, no duplicate", state())

    combined = draft(6, 5, second=a)
    single = draft(1)
    confirm = open_issue(mgr, single)
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [a.pk])
        pending(mgr)
        wait_for_stock(1)
        revoke_now(manager)
    assert mgr.evaluate("window.suResult") == 404
    assert mgr.request.get(detail).status == 404
    assert state() == (11, 10, 2, 1, 3, 5, 3)
    owner_db(lambda: grant(manager))()
    revoke_now(employee)
    assert post(op, new, data).status == 404
    assert post(op, new, data | {"key": str(uuid4())}).status == 404
    assert op.request.get(detail).status == 404
    assert post(mgr, single[1], confirm).status == 302
    owner_db(lambda: grant(employee))()
    open_issue(mgr, combined)
    mgr.get_by_text("اعتماد الصرف").click()
    expect(mgr.get_by_role("alert")).to_contain_text("بلا خصم")
    assert state() == (10, 10, 3, 2, 3, 5, 3)
    assert post(op, new, combined[2] | {"key": str(uuid4())}).status == 409
    print("Manager revocation during lock blocked, preparer revocation independent, 6+5 on 10 refused")

    short = draft(2, 5)
    left, right = draft(7, first=b), draft(7, first=b)
    concurrent = enter(manager)
    open_issue(mgr, left)
    open_issue(concurrent, right)
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance WHERE id=%s FOR UPDATE", [b.pk])
        pending(mgr)
        pending(concurrent)
        wait_for_stock(2)
    assert sorted(page.evaluate("window.suResult") for page in (mgr, concurrent)) == [200, 409]
    assert state() == (10, 3, 4, 3, 6, 9, 6)
    open_issue(mgr, short)
    mgr.get_by_text("اعتماد الصرف").click()
    expect(mgr.get_by_role("alert")).to_contain_text("بلا خصم")
    expect(mgr.get_by_role("status")).to_have_text("مسودة")
    expect(mgr.locator(".movement")).to_have_count(0)
    assert state() == (10, 3, 4, 3, 6, 9, 6)
    op.goto(detail)
    expect(op.locator(".current")).to_have_text(["10,0000", "3,0000"])
    expect(op.locator(".movement")).to_have_text(["-2,0000", "-4,0000"])
    assert db.execute("""SELECT count(*) FROM inventory_stockissue
                       WHERE status='DRAFT' AND approved_at IS NULL AND approved_by_id IS NULL""").fetchone() == (3,)
    assert db.execute("SELECT quantity FROM inventory_stocklocationbalance WHERE id=%s",
                      [sample.other_balance.pk]).fetchone() == (9,)
    print("Two blocked sessions 7/10: one winner; multi-line shortage all-or-none; history and current", state())


if __name__ == "__main__":
    run()

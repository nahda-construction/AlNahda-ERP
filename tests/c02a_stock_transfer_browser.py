"""Synthetic ST: two HTTPS staff sessions, real SU and a separate PG observer."""
from contextlib import ExitStack
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c02a_stock_issue_browser import provision
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import LOGIN, OWNER, STAFF, staging


def prepare():
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.services import grant_project_access
    from tests.test_s1_08_stock_rollback import seed_stock
    from tests.test_s1_09_stock_issue import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert re.fullmatch("erp_su_[a-f0-9]{12}", db["NAME"]) and db["HOST"] == "127.0.0.1"
    assert os.environ["SU_CONTAINER"] == "nahda-c02a-" + db["NAME"][-12:]
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),inet_server_port(),
            current_setting('server_version_num')::int,(SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, owner, host, port, pg, tables = c.fetchone()
        assert (name, owner, host, port, pg//10000, tables) == (db["NAME"], db["USER"], "127.0.0.1", 5432, 18, 0)
    print("Empty PG", pg, "loopback")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    f = SimpleNamespace()
    seed_stock(f)
    grantor = make_grantor()
    f.password = token_hex(24)
    for label in ("sender", "receiver", "employee", "manager"):
        actor = make_employee("synthetic-" + label)
        actor.set_password(f.password)
        actor.save(update_fields=["password"])
        grant_project_access(actor=grantor, user=actor, project=f.project,
                             role="MANAGER" if label == "manager" else "OPERATOR")
        setattr(f, label, actor)
    f.secrets = {role: token_hex(24) for role in ("su_review", "su_writer", "su_ordinary", "st_web")}
    provision(db, f.secrets)
    f.a, f.b = f.balance, f.other_balance
    f.pins = {str(b.pk): list(map(str, (b.pool_id, b.pool.owner_id, b.pool.material_id, b.warehouse_id)))
              for b in (f.a, f.b)}
    with transaction.atomic(), connection.cursor() as c:
        c.execute(Path("tests/fixtures/c02a_su_lab.sql").read_text())
        c.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO st_web;
            GRANT UPDATE(last_login,password) ON auth_user TO st_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO st_web""")
        c.execute("SELECT oid FROM pg_database WHERE datname=current_database()")
        c.execute("""INSERT INTO su_scope(db_oid,nonce,expires,project,node,employee,manager,pins)
            VALUES (%s,%s,clock_timestamp()+interval '1 hour',%s,%s,%s,%s,%s)""",
                  [c.fetchone()[0], uuid4(), f.project.pk, f.node.pk, f.employee.pk, f.manager.pk, json.dumps(f.pins)])
        c.execute(Path("tests/fixtures/c02a_stock_transfer_lab.sql").read_text())

    # Clone the empty fixture before opening stock. Identical UUIDs, independent
    # databases and commissions. Never reset a balance or truncate an effect.
    f.databases = {"journey": name}
    with connection.cursor() as c:
        for label in ("first-ST", "second-ST", "ST-before-SU", "SU-before-ST"):
            target = "erp_su_" + token_hex(6)
            c.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(name)))
            f.databases[label] = target
    return f


def commission(f, label):
    from django.db import connection, transaction
    from apps.inventory.services import post_opening_stock

    connection.close()
    db = connection.settings_dict
    db["NAME"] = f.databases[label]
    with transaction.atomic(), connection.cursor() as c:
        c.execute("""SELECT current_database(),oid,pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int/10000,
            (SELECT count(*) FROM inventory_stockmovement),(SELECT count(*) FROM st.document)
            FROM pg_database WHERE datname=current_database()""")
        name, oid, *identity = c.fetchone()
        assert name == db["NAME"] and identity == [db["USER"], "127.0.0.1", 5432, 18, 0, 0]
        su = dict(database=name, oid=oid, nonce=str(uuid4()), employee=f.employee.pk, manager=f.manager.pk,
                  project=str(f.project.pk), node=str(f.node.pk), pins_json=json.dumps(f.pins))
        c.execute("UPDATE su_scope SET db_oid=%s,nonce=%s", [oid, su["nonce"]])
        s = dict(database=name, oid=oid, role="st_web", nonce=str(uuid4()), project=str(f.project.pk),
                 pool=str(f.pool.pk), owner=str(f.pool.owner_id), material=str(f.pool.material_id),
                 src=str(f.a.pk), dst=str(f.b.pk), warehouse_a=str(f.a.warehouse_id),
                 warehouse_b=str(f.b.warehouse_id), state="AVAILABLE", sender=f.sender.pk, receiver=f.receiver.pk)
        c.execute("""INSERT INTO st.anchor(binding,expires,sender_active,receiver_active)
                     VALUES(%s,clock_timestamp()+interval '1 hour',true,true)""", [json.dumps(s)])
        post_opening_stock(balance_id=f.a.pk, quantity=Decimal(35 if label == "journey" else 10))
        post_opening_stock(balance_id=f.b.pk, quantity=Decimal(5))
    print(label, "OID", oid, "balances", f.a.pk, f.b.pk)

    def profile(role, settings, **extra):
        return dict(DJANGO_SETTINGS_MODULE="config." + settings, POSTGRES_DB=name, POSTGRES_USER=role,
                    POSTGRES_PASSWORD=f.secrets[role], ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                    GUNICORN_CMD_ARGS="--workers=3", **extra)

    f.st = profile("st_web", "c02a_stock_transfer_lab_settings", ST_COMMISSION=signing.dumps(s, salt="st-lab"))
    f.su = profile("su_review", "c02a_su_lab_settings", SU_WRITER_PASSWORD=f.secrets["su_writer"],
                   SU_COMMISSION=signing.dumps(su, salt="su-lab"))
    f.ordinary = profile("su_ordinary", "staging_settings")
    f.scope = s
    return db


def isolation(db, f):
    for role, secret in f.secrets.items():
        with runtime_connection(db, role, secret) as conn:
            st = role == "st_web"
            assert conn.execute("""SELECT has_schema_privilege('st','USAGE'),
                has_any_column_privilege('inventory_stocklocationbalance','UPDATE'),
                has_function_privilege('su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE'),
                has_table_privilege('inventory_stockmovement','INSERT')""").fetchone() == (
                    st, role in ("su_ordinary", "su_review"), role == "su_writer", role in ("su_ordinary", "su_review"))
            assert not conn.execute("""SELECT FROM pg_class WHERE relnamespace='st'::regnamespace AND relkind='r'
                AND (has_any_column_privilege(oid,'SELECT,INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE'))
                """).fetchall()
            grants = {name for name, in conn.execute("""SELECT proname FROM pg_proc
                WHERE pronamespace='st'::regnamespace AND has_function_privilege(oid,'EXECUTE')""")}
            assert grants == ({"send", "confirm", "read_scope"} if st else set()), grants
    for change in ({"ST_COMMISSION": ""}, {"POSTGRES_USER": "su_ordinary"},
                   {"ST_COMMISSION": signing.dumps(f.scope | {"oid": 0}, salt="st-lab")}):
        probe = subprocess.run([sys.executable, "-c",
            "import django; django.setup(); import config.c02a_stock_transfer_lab_urls"],
            env=os.environ | f.st | change, capture_output=True)
        assert probe.returncode and b"ImproperlyConfigured" in probe.stderr
    # Even a matching fixture and signed input cannot turn the wrong warehouse
    # into the real destination. Use a separate process, never a client field.
    wrong = f.scope | {"warehouse_b": str(uuid4())}
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as operator:
        operator.execute("UPDATE st.anchor SET binding=%s", [json.dumps(wrong)])
    f.wrong_site = f.st | {"ST_COMMISSION": signing.dumps(wrong, salt="st-lab")}
    print("PASS ordinary/SU denied ST, existing SU grants intact, ST no direct rights, wrong settings refused")


def login(browser, site, actor, password):
    page = browser.new_context(ignore_https_errors=True).new_page()
    page.set_default_timeout(7000)
    page.goto(site + LOGIN)
    page.locator("[name=username]").fill(actor.username)
    page.locator("[name=password]").fill(password)
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(site + "/employees/projects/")
    return page


def form(page):
    return page.locator("form").evaluate("f => Object.fromEntries(new FormData(f))")


def post(page, url, data):
    return page.request.post(url, form=data, headers={"Referer": url}, max_redirects=0)


def start(page):
    # Submit the actual ST or SU form without blocking Playwright on the row lock.
    page.evaluate("""() => {
        const f = document.querySelector('form');
        window.result = fetch(f.action, {method:'POST', body:new URLSearchParams(
            new FormData(f, f.querySelector('button')))})
            .then(async r => [r.status, r.redirected, await r.text()]);
    }""")


def waiting(db, role, blocker):
    until = monotonic() + 6
    while monotonic() < until:
        db.execute("SELECT pg_stat_clear_snapshot()")
        row = db.execute("""SELECT pid FROM pg_stat_activity WHERE datname=current_database()
            AND usename=%s AND wait_event_type='Lock' AND %s=ANY(pg_blocking_pids(pid))
            AND (query LIKE '%%st.confirm%%' OR query LIKE '%%inventory_stocklocationbalance%%')""",
                         [role, blocker]).fetchone()
        if row:
            return row[0]
        sleep(.04)
    raise AssertionError("No verified wait behind the intended transaction")


def state(db, f, expected, documents, transfers, issues=0):
    # Third connection: match both real location balances to opening + SU + ST.
    rows = db.execute("""SELECT b.id,b.quantity,
        (SELECT sum(m.signed_qty) FROM inventory_stockmovement m WHERE m.balance_id=b.id),
        coalesce((SELECT sum(l.delta) FROM st.leg l WHERE l.balance_id=b.id),0)
        FROM inventory_stocklocationbalance b""").fetchall()
    assert {pk: q for pk, q, _, _ in rows} == dict(zip((f.a.pk, f.b.pk), expected)), rows
    assert all(q == movement + delta for _, q, movement, delta in rows)
    counts = db.execute("""SELECT (SELECT count(*) FROM st.document),(SELECT count(*) FROM st.confirmation),
        (SELECT count(*) FROM st.leg),(SELECT coalesce(sum(delta),0) FROM st.leg),
        (SELECT count(*) FROM inventory_stockmovement),
        (SELECT count(*) FROM inventory_stockmovement WHERE event_kind='ISSUE'),
        (SELECT count(*) FROM test_transactions_auditevent WHERE stock_issue_id IS NOT NULL)""").fetchone()
    assert counts == (documents, transfers, transfers*2, 0, 2+issues, issues, issues), counts
    assert db.execute("""SELECT count(*) FROM st.confirmation c
        JOIN st.document d ON d.id=c.document_id AND d.version=c.version AND d.quantity=c.quantity
        JOIN st.leg a ON a.document_id=d.id AND a.direction='OUT' AND a.delta=-d.quantity
        JOIN st.leg b ON b.document_id=d.id AND b.direction='IN' AND b.delta=d.quantity
        WHERE a.balance_id=%s AND b.balance_id=%s AND d.sender=%s AND c.receiver=%s
            AND c.confirmed_at>=d.created_at AND d.binding=%s::jsonb""",
        [f.a.pk, f.b.pk, f.sender.pk, f.receiver.pk, json.dumps(f.scope)]).fetchone() == (transfers,)


def unchanged_domain(db):
    names = [n for n, in db.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
        AND (tablename ~ '^(accounting_|costing_|treasury_|purchasing_)'
             OR tablename IN ('inventory_material','inventory_valuationpool','inventory_warehouse'))
        ORDER BY tablename""")]
    assert {"inventory_valuationpool", "accounting_ledgerposting", "costing_costeffect"} <= set(names)
    query = sql.SQL(" UNION ALL ").join(sql.SQL(
        "SELECT {}, jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t"
    ).format(sql.Literal(n), sql.Identifier(n)) for n in names)
    return dict(db.execute(query).fetchall())


def request_transfer(page, root, quantity):
    page.goto(root)
    page.locator("#new").click()
    page.locator("#send [name=quantity]").fill(str(quantity))
    data = form(page)
    page.locator("#send button").click()
    expect(page.locator("#status")).to_have_attribute("data-status", "PENDING_RECEIPT")
    identity = page.locator("#identity").inner_text()
    assert page.url == root + identity + "/"
    expect(page.locator("#number")).to_have_text("ST-" + identity)
    expect(page.locator("form")).to_have_count(0)
    return SimpleNamespace(pk=identity, url=page.url, version=page.locator("#version").inner_text(), data=data)


def receive(browser, site, f, doc):
    page = login(browser, site, f.receiver, f.password)
    page.locator("#project").click()
    expect(page.locator("#new")).to_have_count(0)
    page.locator(f'[data-document="{doc.pk}"]').click()
    expect(page).to_have_url(doc.url)
    expect(page.locator("#version")).to_have_text(doc.version)
    expect(page.locator("#number")).to_have_text("ST-" + doc.pk)
    assert Decimal(page.locator("#quantity").inner_text()) == Decimal(doc.data["quantity"])
    assert Decimal(page.locator("#current").inner_text()) == 5
    assert form(page)["version"] == doc.version
    return page


def journey(browser, site, root, sender, db, f):
    from datetime import datetime

    doc = request_transfer(sender, root, 20)
    assert Decimal(sender.locator("#current").inner_text()) == 35
    assert sender.request.get(root.replace("stock-transfers/", "stock-issues/")).status == 404
    original = db.execute("SELECT * FROM st.document").fetchall()
    assert post(sender, root+"new/", doc.data).headers["location"] == doc.url.removeprefix(site)
    assert post(sender, root+"new/", doc.data | {"quantity": "19"}).status == 409
    receiver = receive(browser, site, f, doc)
    confirmation = form(receiver)
    assert receiver.request.get(root+"new/").status == 404
    assert post(sender, doc.url, confirmation | {"csrfmiddlewaretoken": doc.data["csrfmiddlewaretoken"]}).status == 404
    assert post(receiver, doc.url, confirmation | {"quantity": "19"}).status == 409
    assert post(receiver, doc.url, confirmation | {"version": str(uuid4())}).status == 409
    assert receiver.request.get(doc.url.replace(str(f.project.pk), str(f.other_project.pk))).status == 404
    outsider = login(browser, site, f.employee, f.password)
    for url in (root, doc.url, root+"new/"):
        assert outsider.request.get(url).status == 404
    db.execute("UPDATE st.anchor SET binding=%s", [json.dumps(f.scope | {"warehouse_b": f.scope["warehouse_a"]})])
    assert post(receiver, doc.url, confirmation).status == 404
    assert sender.request.get(root).status == 404
    db.execute("UPDATE st.anchor SET binding=%s", [json.dumps(f.scope)])
    state(db, f, (35, 5), 1, 0)
    print("PASS one immutable pending request, no reservation, role/location/version/quantity/replay checks")

    # Instrument the disposable DB only. nextval survives the abort and proves
    # execution reached the first leg before PostgreSQL rolled it all back.
    db.execute("""CREATE SEQUENCE st.fault_seen;
        CREATE FUNCTION st.fail_after_out() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          PERFORM nextval('st.fault_seen');
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION st.fail_after_out() FROM PUBLIC;
        CREATE TRIGGER fail_after_out AFTER INSERT ON st.leg FOR EACH ROW
            WHEN (NEW.direction='OUT') EXECUTE FUNCTION st.fail_after_out()""")
    result = post(receiver, doc.url, confirmation)
    assert result.status == 409 and "تعذر" in result.text()
    assert db.execute("SELECT is_called FROM st.fault_seen").fetchone() == (True,)
    db.execute("DROP TRIGGER fail_after_out ON st.leg")
    state(db, f, (35, 5), 1, 0)
    print("PASS observed OUT insert, transaction rolled back both balances, legs and confirmation")

    # Wait for the stock lock first. The operator changes only the ST anchor.
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance ORDER BY id LIMIT 1 FOR UPDATE")
        start(receiver)
        waiting(db, "st_web", db.info.backend_pid)
        db.execute("UPDATE st.anchor SET receiver_active=false")
    assert receiver.evaluate("window.result")[0] == 404
    assert receiver.request.get(doc.url).status == 404
    assert receiver.request.get(root).status == 404
    state(db, f, (35, 5), 1, 0)
    db.execute("UPDATE st.anchor SET receiver_active=true,sender_active=false")
    for url in (root, doc.url, root+"new/", site+"/employees/projects/"):
        assert sender.request.get(url).status == 404
    assert post(sender, root+"new/", doc.data).status == 404
    print("PASS receiver withdrawn during observed wait, then sender withdrawn with original pending")

    receiver.locator("#confirm button").click()
    expect(receiver.locator("#status")).to_have_attribute("data-status", "COMPLETED")
    expect(receiver.locator("form")).to_have_count(0)
    expect(receiver.locator("#identity")).to_have_text(doc.pk)
    expect(receiver.locator("#version")).to_have_text(doc.version)
    expect(receiver.locator("#receiver")).to_have_text(str(f.receiver.pk))
    assert Decimal(receiver.locator("#current").inner_text()) == 25
    state(db, f, (15, 25), 1, 1)
    receipt = db.execute("SELECT * FROM st.confirmation").fetchall()
    saved = db.execute("""SELECT d.created_at,c.confirmed_at FROM st.document d
        JOIN st.confirmation c ON c.document_id=d.id""").fetchone()
    assert tuple(datetime.fromisoformat(receiver.locator("#"+k).inner_text())
                 for k in ("created", "confirmed")) == saved
    assert post(receiver, doc.url, confirmation).headers["location"] == doc.url.removeprefix(site)
    assert post(receiver, doc.url, confirmation | {"quantity": "18"}).status == 409
    db.execute("UPDATE st.anchor SET sender_active=true,receiver_active=false")
    assert post(receiver, doc.url, confirmation).status == 404
    for url in (root, doc.url):
        assert receiver.request.get(url).status == 404
    assert post(sender, root+"new/", doc.data).headers["location"] == doc.url.removeprefix(site)
    sender.reload()
    expect(sender.locator("#status")).to_have_attribute("data-status", "COMPLETED")
    assert Decimal(sender.locator("#current").inner_text()) == 15
    assert original == db.execute("SELECT * FROM st.document").fetchall()
    assert receipt == db.execute("SELECT * FROM st.confirmation").fetchall()
    state(db, f, (15, 25), 1, 1)
    print("PASS 35/5 -> 15/25, 40 preserved, -20/+20, one receipt, post-revoke history intact")


def issue(browser, origin, f):
    page = login(browser, origin, f.employee, f.password)
    page.get_by_role("link").filter(has_text=f.project.code).click()
    page.get_by_text("صرف الخامات التجريبي").click()
    page.get_by_text("طلب صرف جديد").click()
    page.locator("#id_first").select_option(str(f.a.pk))
    page.locator("#id_qty").fill("7")
    page.get_by_text("حفظ المسودة").click()
    number = page.locator("#number").inner_text()
    manager = login(browser, origin, f.manager, f.password)
    manager.get_by_role("link").filter(has_text=f.project.code).click()
    manager.get_by_text("صرف الخامات التجريبي").click()
    manager.get_by_text(number, exact=True).click()
    expect(manager.get_by_text("اعتماد الصرف")).to_be_visible()
    return manager


def race(browser, site, root, sender, db, f, label, su_site):
    doc = request_transfer(sender, root, 7)
    candidates = [(receive(browser, site, f, doc), "st_web", doc.pk)]
    if su_site:
        manager = issue(browser, su_site, f)
        assert manager.request.get(su_site + root.removeprefix(site)).status == 404
        candidates.append((manager, "su_review", None))
    else:
        second = request_transfer(sender, root, 7)
        candidates.append((receive(browser, site, f, second), "st_web", second.pk))
    state(db, f, (10, 5), 1 if su_site else 2, 0)
    if label in ("second-ST", "SU-before-ST"):
        candidates.reverse()
    (winner, role1, key), (loser, role2, _) = candidates
    with db.transaction():
        db.execute("SELECT id FROM inventory_stocklocationbalance ORDER BY id LIMIT 1 FOR UPDATE")
        start(winner)
        pid1 = waiting(db, role1, db.info.backend_pid)
        start(loser)
        pid2 = waiting(db, role2, pid1)
        assert len({db.info.backend_pid, pid1, pid2}) == 3
    success = winner.evaluate("window.result")
    rejected = loser.evaluate("window.result")
    assert success[:2] == [200, True] and rejected[:2] == [409, False], (success[:2], rejected[:2])
    assert "لا يكفي" in rejected[2] or "غير كاف" in rejected[2]
    result = (3, 12 if key else 5)
    state(db, f, result, 1 if su_site else 2, int(bool(key)), int(not key))
    if role2 == "st_web":
        assert 'data-status="PENDING_RECEIPT"' in rejected[2]
    assert db.execute("SELECT document_id::text FROM st.confirmation").fetchall() == ([(key,)] if key else [])
    if su_site:
        assert db.execute("SELECT status FROM inventory_stockissue").fetchone() == ("DRAFT" if key else "APPROVED",)
    loser.reload()
    if role2 == "st_web":
        expect(loser.locator("#status")).to_have_attribute("data-status", "PENDING_RECEIPT")
    print("PASS", label, "blocked chain", db.info.backend_pid, pid1, pid2, "winner", role1,
          "loser 409, observer balances", result, "ST legs", 2 if key else 0, "SU issues", int(not key))


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    f = prepare()
    scenarios = {}
    for label in f.databases:
        db = commission(f, label)
        scenarios[label] = (db.copy(), f.st, f.su, f.ordinary, f.scope)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)
        path = f"/employees/projects/{f.project.pk}/stock-transfers/"
        for label in f.databases:
            settings, f.st, f.su, f.ordinary, f.scope = scenarios[label]
            with ExitStack() as stack:
                db = stack.enter_context(runtime_connection(settings, settings["USER"], settings["PASSWORD"]))
                db.autocommit = True
                stable = unchanged_domain(db)
                if label == "journey":
                    isolation(settings, f)
                    with staging(f.wrong_site) as (wrong, _):
                        page = login(browser, wrong, f.sender, f.password)
                        assert page.request.get(wrong + path).status == 404
                        assert page.request.get(wrong + path + "new/").status == 404
                    db.execute("UPDATE st.anchor SET binding=%s", [json.dumps(f.scope)])
                    print("PASS wrong destination rejected even with matching signed anchor")
                    with staging(f.ordinary) as (plain, _):
                        ordinary = login(browser, plain, f.sender, f.password)
                        assert ordinary.request.get(plain + path).status == 404
                        assert ordinary.request.get(plain + path + "new/").status == 404
                site, owner = stack.enter_context(staging(f.st))
                sender = login(browser, site, f.sender, f.password)
                sender.locator("#project").click()
                expect(sender).to_have_url(site + path)
                assert sender.request.get(owner + path).status == 404
                if label == "journey":
                    journey(browser, site, site+path, sender, db, f)
                else:
                    su = stack.enter_context(staging(f.su))[0] if "SU" in label else None
                    race(browser, site, site+path, sender, db, f, label, su)
                assert stable == unchanged_domain(db)
                print("PASS unchanged domain tables", len(stable))
                for context in browser.contexts:
                    context.close()
        browser.close()


if __name__ == "__main__":
    run()

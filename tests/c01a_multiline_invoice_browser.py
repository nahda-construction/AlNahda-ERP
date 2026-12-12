"""Run only from the dedicated PG18 loopback runner. No financial workflow."""
import json
import os
import re
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from time import monotonic, sleep
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, OWNER, STAFF, staging


def pdfs():
    # Three independently rendered documents, not three names for a blank PDF.
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"])
        page = browser.new_page()
        docs = []
        for text in (
            "Supplier SYN-115 / Invoice ML-115 / EGP<br>Service A: 40 EA x 15 = 600<br>"
            "Service B: 40 EA x 10 = 400<br>Total 1000",
            "Acceptance REC-A / BUY-A / Service A / Received 50 EA / Accepted 40 / Rejected 10",
            "Acceptance REC-B / BUY-B / Service B / Received 50 EA / Accepted 40 / Rejected 10",
        ):
            page.set_content("<h1>Synthetic only</h1><p>" + text + "</p>")
            docs.append(page.pdf())
        browser.close()
    assert len(set(docs)) == 3
    return docs


def run():
    if not __debug__ or not re.fullmatch("erp_ml_[0-9a-f]{12}", os.environ["POSTGRES_DB"]):
        raise SystemExit("Fresh multiline test container required")
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.services import grant_project_access, revoke_project_access
    from apps.projects.models import Party, Project, WorkNode
    from apps.purchasing import models as p
    from tests.test_s1_05_http import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),oid,pg_get_userbyid(datdba),host(inet_server_addr()),
            current_setting('server_version_num')::int,(SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, oid, owner, host, pg, count = c.fetchone()
        assert (name, owner, host, pg // 10000, count) == (db["NAME"], db["USER"], "127.0.0.1", 18, 0)
    print("PG", pg, "fresh loopback", oid)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    project = Project.objects.get(code="DEMO-A")
    other = Project.objects.get(code="DEMO-B")
    supplier = Party.objects.create(code="SYN-115", name="Supplier SYN-115", identity_kind="EXTERNAL")
    node = WorkNode.objects.get(project=project, code="A-ITEM")
    grantor = make_grantor()
    password, db_password, ordinary_password = token_hex(24), token_hex(24), token_hex(24)
    users = {}
    for label in ("preparer", "manager", "unnamed", "foreign"):
        user = make_employee("ml-" + label)
        user.set_password(password)
        user.save(update_fields=["password"])
        users[label] = user
        access = grant_project_access(actor=grantor, user=user, project=other if label == "foreign" else project,
                                      role="MANAGER" if label == "manager" else "OPERATOR")
        if label == "manager":
            manager_access = access.pk

    @owner_db
    def revoke():
        revoke_project_access(actor=grantor, membership_id=manager_access)

    @owner_db
    def restore():
        grant_project_access(actor=grantor, user=users["manager"], project=project, role="MANAGER")

    docs = pdfs()
    scope = dict(database=name, oid=oid, nonce=token_hex(20), project=str(project.pk), supplier=str(supplier.pk),
                 node=str(node.pk), preparer=users["preparer"].pk, manager=users["manager"].pk,
                 invoice=str(uuid4()), number="ML-115", sha=sha256(docs[0]).hexdigest(), sources=[])
    for i, (suffix, price) in enumerate((("A", 15), ("B", 10)), 1):
        purchase = p.PurchaseEvidence.objects.create(project=project, supplier=supplier, identity="SYN-" + suffix,
            route="DIRECT", currency="EGP", document_reference="BUY-" + suffix)
        line = p.PurchaseLine.objects.create(purchase=purchase, number=1, item_code="Service " + suffix,
            work_node=node, kind="SERVICE", quantity=100, unit="EA", unit_price=price)
        receipt = p.ReceiptEvidence.objects.create(purchase=purchase, document_reference="REC-" + suffix)
        proof = p.ReceiptLine.objects.create(receipt=receipt, purchase_line=line,
            coverage_reference=f"SYN-SVC-ACCEPT:{receipt.pk}", unit="EA", received=50, accepted=40, rejected=10)
        scope["sources"].append(dict(line=str(uuid4()), purchase=str(line.pk), receipt=str(proof.pk),
                                     file="PDF-" + suffix, sha=sha256(docs[i]).hexdigest()))

    with transaction.atomic(), connection.cursor() as c:
        c.execute("CREATE ROLE ml_append NOLOGIN")
        c.execute(sql.SQL("CREATE ROLE ml_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(db_password)))
        c.execute(sql.SQL("CREATE ROLE ml_plain LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(ordinary_password)))
        c.execute("""
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups,
                public.projects_project,public.access_control_projectaccess,
                public.test_transactions_testtransaction TO ml_web, ml_plain;
            GRANT UPDATE(last_login,password) ON public.auth_user TO ml_web, ml_plain;
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO ml_web, ml_plain;
        """)
        c.execute(Path("tests/fixtures/c01a_multiline_invoice_lab.sql").read_text())
        c.execute("INSERT INTO ml_scope(binding,expires) VALUES (%s,clock_timestamp()+interval '1 hour')",
                  [json.dumps(scope)])
        c.executemany("INSERT INTO ml_file VALUES (%s,%s)",
                      list(zip([scope["invoice"], *(x["receipt"] for x in scope["sources"])], docs, strict=True)))
    with runtime_connection(db, "ml_plain", ordinary_password) as ordinary:
        assert ordinary.execute("""SELECT has_function_privilege(
            'ml_review(jsonb,integer,text,integer,text,uuid,jsonb)','EXECUTE'),
            has_any_column_privilege('ml_event','SELECT,INSERT,UPDATE')""").fetchone() == (False, False)
    with runtime_connection(db, "ml_web", db_password) as web:
        assert web.execute("""SELECT current_user=session_user,
            has_any_column_privilege('ml_event','SELECT,INSERT,UPDATE'),
            has_table_privilege('ml_event','DELETE'),has_table_privilege('ml_file','SELECT'),
            has_table_privilege('purchasing_receiptline','SELECT'),
            has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE'),
            has_function_privilege('public','ml_review(jsonb,integer,text,integer,text,uuid,jsonb)','EXECUTE'),
            has_table_privilege('ml_append','ml_event','UPDATE,DELETE'),
            has_table_privilege('ml_append','ml_event','INSERT'),
            (SELECT rolcanlogin FROM pg_roles WHERE rolname='ml_append')""").fetchone() == (
                True, False, False, False, False, False, False, False, True, False)
        assert not web.execute("""SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
            AND relkind='r' AND relname ~ '^(accounting_|purchasing_|ml_)'
            AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE'))""").fetchall()
    print("ACL web: no business DML/source SELECT, no PUBLIC review or match EXECUTE; append NOLOGIN")
    env = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
               ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="ml_plain", POSTGRES_PASSWORD=ordinary_password)
    lab = env | dict(DJANGO_SETTINGS_MODULE="config.c01a_multiline_lab_settings",
                     POSTGRES_USER="ml_web", POSTGRES_PASSWORD=db_password,
                     ML_COMMISSION=signing.dumps(scope, salt="ml-115"), GUNICORN_CMD_ARGS="--workers=3")
    base = f"/employees/projects/{project.pk}/"
    path = base + f"service-review/{scope['invoice']}/"
    with runtime_connection(db, owner, db["PASSWORD"]) as evidence, sync_playwright() as driver:
        evidence.autocommit = True
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)

        def login(label):
            page = browser.new_context(ignore_https_errors=True).new_page()
            page.set_default_timeout(6000)
            page.goto(origin + LOGIN)
            page.locator('[name=username]').fill(users[label].username)
            page.locator('[name=password]').fill(password)
            page.locator('button[type=submit]').click()
            page.get_by_role("link").filter(has_text=other.code if label == "foreign" else project.code).click()
            return page

        with staging(env) as (origin, _):
            ordinary = login("preparer")
            expect(ordinary.get_by_text("ML-115", exact=False)).to_have_count(0)
            assert ordinary.request.get(origin + path).status == 404
            ordinary.context.close()
            print("Ordinary HTTPS no project link, route 404")
        with staging(lab) as (origin, owner_origin):
            cycle(evidence, login, origin + base, origin + path, owner_origin + path, scope, docs, revoke, restore)
        browser.close()


def cycle(db, login, project, url, owner_url, scope, docs, revoke, restore):
    tables = [name for name, in db.execute("""SELECT tablename FROM pg_tables
        WHERE schemaname='public' AND tablename ~ '^(purchasing_|accounting_)' ORDER BY tablename""")]
    assert {"purchasing_supplierinvoice", "purchasing_invoiceline", "purchasing_matchdecision",
            "purchasing_matchallocation", "accounting_ledgerposting", "accounting_ledgerline",
            "accounting_suppliermovement"} <= set(tables)

    def business():
        return {name: db.execute(sql.SQL("SELECT count(*),jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t")
                                 .format(sql.Identifier(name))).fetchone() for name in tables}

    original = business()
    assert {name: row[0] for name, row in original.items() if row[0]} == {
        "purchasing_" + k: 2 for k in ("purchaseevidence", "purchaseline", "receiptevidence", "receiptline")}
    history = []

    def check(states):
        current = db.execute("SELECT * FROM ml_event ORDER BY revision").fetchall()
        assert current[:len(history)] == history
        assert [row[4] for row in current] == states.split()
        for index, row in enumerate(current, 1):
            assert (str(row[0]), row[1], row[2]) == (scope["invoice"], index,
                scope["manager" if row[4] in ("RETURNED", "REVIEWED") else "preparer"])
            assert row[7]["binding"] == scope
            assert [x["line"] for x in row[8]] == [s["line"] for s in scope["sources"]]
        history[:] = current
        assert business() == original

    def enter(label):
        page = login(label)
        page.get_by_text("ML-115", exact=False).click()
        expect(page).to_have_url(url)
        expect(page.locator("article")).to_have_count(2)
        return page

    def file_links(page):
        links = page.locator("a[target=_blank]").evaluate_all("links=>links.map(a=>a.href)")
        assert len(links) == 3
        for path, doc in zip(links, docs, strict=True):
            response = page.request.get(path)
            assert response.status == 200 and response.body() == doc
            assert "no-store" in response.headers["cache-control"]
        return links

    def fill(page, i, q, price, net):
        for name, value in (("qty", q), ("price", price), ("net", net)):
            page.locator(f"input[name^={name}_]").nth(i).fill(str(value))

    def form(page, cmd):
        return page.locator("form").first.evaluate("f=>Object.fromEntries(new FormData(f))") | {"command": cmd}

    def post(page, data):
        return page.request.post(url, form=data, headers={"Referer": url}, max_redirects=0).status

    def click(page, cmd):
        page.locator(f'button[value="{cmd}"]').click()

    def change(key, pdf):
        db.execute("UPDATE ml_file SET body=%s WHERE id=%s", [pdf, key])

    def under_lock(page, cmd, action, second=None):
        # Hold the same invoice key until PostgreSQL observes the HTTP writer(s).
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,115))", [scope["invoice"]])
            for tab in ([page, second] if second else [page]):
                tab.evaluate("""cmd=>{
                    const button=document.querySelector('button[value="'+cmd+'"]');
                    window.result=fetch(location.href,{method:'POST',
                        body:new FormData(button.form,button)}).then(r=>r.status);
                }""", cmd)
            end = monotonic() + 6
            while monotonic() < end:
                db.execute("SELECT pg_stat_clear_snapshot()")
                waiting = db.execute("""SELECT count(*) FROM pg_stat_activity
                    WHERE usename='ml_web' AND wait_event='advisory' AND cardinality(pg_blocking_pids(pid))>0
                    AND query LIKE '%%ml_review%%'""").fetchone()[0]
                if waiting == (2 if second else 1):
                    break
                sleep(.04)
            else:
                raise AssertionError("No observed invoice wait")
            action()
        return [tab.evaluate("window.result") for tab in ([page, second] if second else [page])]

    check("")
    print("Case", os.environ["ML_CASE"], "baseline tables",len(tables))
    op = enter("preparer")
    assert op.request.get(owner_url).status == 404
    links = file_links(op)
    for label in ("unnamed", "foreign", "manager"):
        other = login(label)
        expect(other.get_by_text("ML-115", exact=False)).to_have_count(0)
        assert other.request.get(url).status == 404
        assert other.request.get(links[0]).status == 404
        other.context.close()
    expect(op.locator("input[name^=net_]").first).to_have_value("600.00")
    expect(op.locator("input[name^=net_]").last).to_have_value("400.00")
    print("Project menu, three distinct PDFs, unnamed/foreign/manager and owner isolated")
    if os.environ.get("ML_CASE") == "clean":
        click(op, "save")
        expect(op.locator("#total")).to_have_text("1000.00")
        check("DRAFT")
        click(op, "send")
        check("DRAFT SENT")
        mgr = enter("manager")
        file_links(mgr)
        click(mgr, "review")
        expect(mgr.get_by_role("status")).to_contain_text("تمت المراجعة")
        check("DRAFT SENT REVIEWED")
        print("Clean 600+400 unchanged inputs > ONE review, no business writes")
        return

    fill(op, 0, 40, "16.25", 650)
    fill(op, 1, 40, "8.75", 350)
    initial = form(op, "save")
    click(op, "save")
    assert post(op, initial) == 302
    assert post(op, initial | {"net_" + scope["sources"][0]["line"]: "601"}) == 409
    expect(op.locator("#total")).to_have_text("1000.00")
    assert list(map(Decimal, op.locator(".difference").all_text_contents())) == [50, -50]
    assert op.request.get(links[0]).status == 404
    mgr = login("manager")

    def blocked(count):
        expect(op.locator(".problem")).to_have_count(count)
        expect(op.locator("button[value=send]")).to_have_count(0)
        assert post(op, form(op, "send")) == 409
        mgr.goto(project)
        expect(mgr.get_by_text("ML-115", exact=False)).to_have_count(0)
        assert mgr.request.get(url).status == 404

    blocked(2)
    check("DRAFT")
    op.get_by_text("تصحيح المسودة").click()
    fill(op, 0, 40, 15, 600)
    fill(op, 1, 40, 10, 350)
    click(op, "save")
    blocked(1)
    check("DRAFT DRAFT")
    op.get_by_text("تصحيح المسودة").click()
    fill(op, 1, 41, 10, 410)
    click(op, "save")
    blocked(1)
    check("DRAFT DRAFT DRAFT")
    print("Equal totals +50/-50, single arithmetic error, quantity overflow blocked before manager")
    op.get_by_text("تصحيح المسودة").click()
    fill(op, 0, 20, 15, 300)
    fill(op, 1, 40, 10, 400)
    concurrent = enter("preparer")
    concurrent.get_by_text("تصحيح المسودة").click()
    fill(concurrent, 0, 20, 15, 300)
    fill(concurrent, 1, 40, 10, 400)
    assert sorted(under_lock(op, "save", lambda: None, concurrent)) == [200, 409]
    concurrent.context.close()
    op.goto(url)
    expect(op.locator("#total")).to_have_text("700.00")
    states = "DRAFT DRAFT DRAFT DRAFT"
    check(states)
    send = form(op, "send")
    proof = scope["sources"][0]["receipt"]
    change(proof, docs[2])
    assert post(op, send) == 409
    check(states)
    change(proof, docs[1])
    change(scope["invoice"], docs[1])
    assert post(op, send) == 409
    check(states)
    change(scope["invoice"], docs[0])
    click(op, "send")
    assert post(op, send) == 302
    states += " SENT"
    check(states)
    print("Concurrent same-version forms serialized; stale acceptance or original denied; partial 700 sent once")
    mgr.goto(project)
    mgr.get_by_text("ML-115", exact=False).click()
    old_files = file_links(mgr)
    old_decision = form(mgr, "review")
    assert post(mgr, form(mgr, "send")) == 404
    assert post(op, form(op, "review")) == 404
    change(scope["invoice"], docs[2])
    assert post(mgr, old_decision) == 409
    assert mgr.request.get(old_files[0]).status == 404
    change(scope["invoice"], docs[0])
    change(proof, docs[2])
    assert post(mgr, old_decision) == 409
    check(states)
    mgr.reload()
    original_link = mgr.get_by_text("أصل الفاتورة PDF").get_attribute("href")
    assert mgr.request.get(project.split("/employees/")[0] + original_link).body() == docs[0]
    expect(mgr.locator("button[value=review]")).to_have_count(0)
    assert post(mgr, form(mgr, "return") | {"note": " "}) == 400
    mgr.locator("[name=note]").fill("راجع دليل القبول وكمية الأصل")
    click(mgr, "return")
    expect(mgr).to_have_url(project)
    states += " RETURNED"
    check(states)
    change(proof, docs[1])
    op.context.close()
    op = enter("preparer")
    expect(op.get_by_text("راجع دليل القبول", exact=False)).to_be_visible()
    fill(op, 0, 40, 15, 600)
    click(op, "save")
    click(op, "send")
    states += " DRAFT SENT"
    check(states)
    assert post(mgr, old_decision) == 409
    assert mgr.request.get(old_files[0]).status == 404
    mgr.goto(project)
    mgr.get_by_text("ML-115", exact=False).click()
    current = file_links(mgr)
    expect(mgr.locator("#total")).to_have_text("1000.00")

    def narrow():
        db.execute("UPDATE ml_scope SET binding=binding-'sources'")

    assert under_lock(mgr, "review", narrow) == [404]
    db.execute("UPDATE ml_scope SET binding=%s", [json.dumps(scope)])
    check(states)
    assert under_lock(mgr, "review", revoke) == [404]
    assert mgr.request.get(current[0]).status == 404
    assert mgr.request.get(url).status == 404
    check(states)
    restore()
    mgr.reload()
    decision = form(mgr, "review")
    click(mgr, "review")
    expect(mgr.get_by_role("status")).to_contain_text("تمت المراجعة")
    assert post(mgr, decision) == 302
    assert post(mgr, old_decision) == 409
    check(states + " REVIEWED")
    print("Return, fresh login, corrected same ID, old version refused, scope and ACL after wait refused")
    print("One review, immutable events", len(history), "business tables unchanged", len(tables))


if __name__ == "__main__":
    run()

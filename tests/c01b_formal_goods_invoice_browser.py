"""Fresh PG18 per case. Reuse the original #135 screens, never seed an order or a receipt."""
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests import c01b_formal_order_inspection_browser as fo
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import STAFF, OWNER, staging

MENU = "/employees/formal-goods-invoices/"


def source(f, db):
    fo.counts(db, 0, 0, 0, 0)
    with staging(f.lab) as (f.site, _), staging(f.reader) as (f.gr, _):
        f.root = f.site + fo.MENU + f.scope["project"] + "/"
        employee = fo.staff(f, f.proposer)
        employee.locator("[name=q1]").fill("100")
        employee.locator("[name=q2]").fill("20")
        employee.locator("[name=reference]").check()
        employee.locator("#submit button").click()
        fo.status(employee, "SUBMITTED")
        director = fo.staff(f, f.manager)
        director.locator("button[value=approve]").click()
        fo.status(director, "APPROVED")
        f.approval = director.locator("#approval").inner_text()
        fo.counts(db, 1, 1, 1, 0)
        receiving = fo.staff(f, f.inspector)
        expect(receiving.locator("#approval")).to_have_text(f.approval)
        for i, amounts in enumerate(fo.QUANTITIES, 1):
            for name, amount in zip(("received", "accepted", "rejected"), amounts):
                receiving.locator(f"[name={name}{i}]").fill(amount)
        receiving.locator("[name=reason1]").fill("تلف في العينة")
        receiving.locator("[name=pdf]").set_input_files(f.pdf)
        receiving.locator("#inspect button").click()
        fo.status(receiving, "INSPECTED")
        fo.counts(db, 1, 1, 1, 1)
        fo.commissioning(db, f, "inspector", False)
        fo.commissioning(db, f, "manager", False)
        assert receiving.request.get(f.root).status == 404
        reader = fo.login(f, f.gr, f.accountant)
        reader.locator("main a").click()
        expect(reader.locator("li")).to_have_count(2)
        reader.locator("li a").first.click()
        expect(reader.locator("main")).to_contain_text(f.approval)
        expect(reader.locator("article")).to_contain_text(fo.RECEIPT)
        assert reader.request.get(f.gr+reader.locator("article a").get_attribute("href")).body() == f.pdf.read_bytes()
        print("PASS #135 zero -> approved -> inspected via browser; #123 accountant sees R1 after FO withdrawal")
        for context in f.browser.contexts:
            context.close()


def prior_fixture(f):
    """Only the second DB, only before the invoice baseline: #34's actual test path."""
    from django.db import transaction
    from apps.purchasing.models import MatchAllocation, PurchaseLine
    from apps.purchasing.services import match_invoice
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    first = f.scope["comparison"]["lines"][0]
    with transaction.atomic():
        line = PurchaseLine.objects.select_related("purchase__supplier").get(pk=first["line"])
        fixture = PurchasingMatchTests()
        fixture.project, fixture.vendor = f.project, line.purchase.supplier
        prior = fixture.invoice_line(line, quantity=Decimal(5), item_code=line.item_code,
                                     unit=line.unit, unit_price=line.unit_price)
        results = match_invoice(f.proposer, prior.invoice_id)
        assert [(r.invoice_line_id, r.reason) for r in results] == [(prior.pk, "MATCHED")]
        allocation = MatchAllocation.objects.get(decision_id=prior.pk)
        assert str(allocation.receipt_line_id) == first["row"] and allocation.quantity == 5
    print("PASS separate prior fixture #34 MATCHED 5 on first receipt row before baseline")


def snapshot(db):
    tables = db.execute("""SELECT schemaname,tablename FROM pg_tables
        WHERE schemaname IN ('gr','fo') OR (schemaname='public' AND
          tablename ~ '^(purchasing_|accounting_|inventory_|costing_|treasury_|projects_)')
        ORDER BY schemaname,tablename""").fetchall()
    assert {"purchasing_matchallocation", "purchasing_matchdecision", "purchasing_supplierinvoice",
            "purchasing_invoiceline", "accounting_ledgerposting", "accounting_suppliermovement",
            "inventory_stockmovement", "revision", "decision", "inspection"} <= {t for _, t in tables}
    query = sql.SQL(" UNION ALL ").join(sql.SQL(
        "SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t"
    ).format(sql.Literal(schema+"."+name), sql.Identifier(schema, name)) for schema, name in tables)
    return dict(db.execute(query).fetchall())


def install(f, db):
    original = [dict(line=str(uuid4()), quantity=q, price=p) for q, p in (("40", "70"), ("6", "50"))]
    printer = f.browser.new_page()
    printer.set_content(f"<h1>INV-SYN-136</h1><p>PO-{f.order} / {fo.RECEIPT} / EGP</p>"
        + "".join(f"<p>{item['code']} / {item['unit']} / {row['quantity']} x {row['price']}</p>"
                  for item, row in zip(f.scope["comparison"]["lines"], original))
        + "<p>3100 EGP / Synthetic invoice for internal review</p>")
    f.invoice_pdf = printer.pdf()
    printer.close()
    s = f.ticket = dict(database=f.scope["database"], oid=f.scope["oid"], nonce=str(uuid4()), role="gi_web",
        project=f.scope["project"], manager=f.manager.pk, accountant=f.accountant.pk, source=f.scope,
        invoice=str(uuid4()), number="INV-SYN-136", digest=sha256(f.invoice_pdf).hexdigest(), original=original)
    assert s["digest"] != f.scope["pdf_digest"]
    secret = token_hex(24)
    with db.transaction():
        db.execute(sql.SQL("CREATE ROLE gi_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        db.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO gi_web;
            GRANT UPDATE(last_login,password) ON auth_user TO gi_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO gi_web""")
        db.execute(Path("tests/fixtures/c01b_formal_goods_invoice_lab.sql").read_text())
        db.execute("""INSERT INTO gi.anchor(binding,expires,accountant_active,manager_active,source_active)
            VALUES (%s,clock_timestamp()+interval '1 hour',true,true,true)""", [json.dumps(s)])
        db.execute("INSERT INTO gi.original(body) VALUES (%s)", [f.invoice_pdf])
    f.env = dict(DJANGO_SETTINGS_MODULE="config.c01b_formal_goods_invoice_lab_settings",
                 ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                 GUNICORN_CMD_ARGS="--workers=2",
                 POSTGRES_USER="gi_web",
                 POSTGRES_PASSWORD=secret,
                 GI_COMMISSION=signing.dumps(s, salt="gi-lab"))
    rights(f, db)


def rights(f, db):
    fo.rights(f, db)
    assert not db.execute("""SELECT r.rolname FROM pg_roles r WHERE r.rolname IN
        ('gr_plain','gr_reader','gr_web','fo_web','fo_approve','fo_inspect') AND (
          has_schema_privilege(r.oid,'gi','USAGE') OR EXISTS (SELECT FROM pg_proc p
            WHERE p.pronamespace='gi'::regnamespace AND has_function_privilege(r.oid,p.oid,'EXECUTE')))""").fetchall()
    assert not db.execute("""SELECT rolname FROM pg_roles r WHERE rolname ~ '^gi_' AND (
            has_function_privilege(r.oid,'purch_match_invoice(uuid,integer)','EXECUTE')
            OR EXISTS (SELECT FROM pg_class t WHERE t.relkind='r' AND t.relnamespace='public'::regnamespace
               AND t.relname ~ '^(purchasing_|accounting_|inventory_|costing_)'
               AND (has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE')
                    OR has_table_privilege(r.oid,t.oid,'DELETE,TRUNCATE'))))""").fetchall()
    print("PASS ordinary, FO and GR outside GI; GI has no matching or operational writes")


def fixture(f):
    printer = f.browser.new_page()
    printer.set_content(f"<h1>{fo.RECEIPT} / PO-{f.order}</h1><p>Received, accepted, rejected</p>"
        + "".join(f"<p>SYN-FO-{code} ({unit}): {' / '.join(q)}</p>"
                  for (code, unit), q in zip((('A', 'm²'), ('B', 'piece')), fo.QUANTITIES)))
    printer.pdf(path=str(f.pdf))
    printer.close()
    owner_db(lambda: fo.setup(f))()


def run():
    if not __debug__ or sys.argv[1:] not in (["main"], ["prior"]):
        raise SystemExit("Use the isolated runner with assertions enabled")
    django.setup()
    prior = sys.argv[1] == "prior"
    with TemporaryDirectory() as folder, sync_playwright() as driver:
        f = SimpleNamespace(order=str(uuid4()), pdf=Path(folder)/"receipt.pdf", private=Path(folder)/"private")
        f.private.mkdir(mode=0o700)
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version)
        fixture(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            print("Database", f.db["NAME"], "scenario", sys.argv[1])
            source(f, db)
            if prior:
                owner_db(lambda: prior_fixture(f))()
            baseline = snapshot(db)
            assert db.execute("""SELECT (SELECT count(*) FROM purchasing_supplierinvoice),
                (SELECT count(*) FROM purchasing_invoiceline),(SELECT count(*) FROM purchasing_matchdecision),
                (SELECT count(*) FROM purchasing_matchallocation)""").fetchone() == (int(prior),)*4
            install(f, db)
            if not prior:
                for change in ({"GI_COMMISSION": ""}, {"POSTGRES_USER": "gr_plain"}):
                    probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                        env=os.environ | f.env | change, capture_output=True)
                    assert probe.returncode and b"ImproperlyConfigured" in probe.stderr
                with staging(f.plain) as (ordinary, _):
                    page = fo.login(f, ordinary, f.accountant)
                    expect(page).to_have_url(ordinary+"/employees/projects/")
                    assert page.request.get(ordinary+MENU).status == 404
                    page.context.close()
            with staging(f.env) as (f.origin, owner):
                f.menu = f.origin+MENU
                f.detail = f.menu+f.scope["project"]+"/"+f.ticket["invoice"]+"/"
                exercise(f, db, prior, owner)
            assert snapshot(db) == baseline
            assert not list(f.private.rglob("*.tmp"))
            rights(f, db)
            print("PASS full unchanged rows after baseline", len(baseline), "tables, prior", int(prior))
        f.browser.close()


def open_invoice(f, actor, status):
    page = fo.login(f, f.origin, actor)
    expect(page).to_have_url(f.menu)
    page.locator("#invoice").click()
    expect(page).to_have_url(f.detail)
    fo.status(page, status)
    expect(page.locator("#number")).to_have_text(f.ticket["number"])
    return page


def documents(f, page):
    expect(page.locator("#approval")).to_have_text(f.approval)
    expect(page.locator("#receipt-ref")).to_have_text(fo.RECEIPT)
    expect(page.locator("#order-ref")).to_contain_text(f.order)
    urls = []
    for kind, original in (("receipt", f.pdf.read_bytes()), ("invoice", f.invoice_pdf)):
        link = page.locator("#"+kind+"-pdf")
        url = f.origin+link.get_attribute("href")
        assert sha256(original).hexdigest() in url
        with page.context.expect_event("response", predicate=lambda r: r.url == url) as opened:
            link.click()
        assert opened.value.status == 200
        response = page.request.get(url)
        assert response.body() == original and "no-store" in response.headers["cache-control"]
        urls.append(url)
    return urls


def values(page, form, action):
    return page.locator("#"+form).evaluate("f=>Object.fromEntries(new FormData(f))") | {"action": action}


def change(f, db, field, active, waiting=None):
    with db.transaction():
        db.execute("SELECT erp_lock_authorization()")
        db.execute("SELECT id FROM projects_project WHERE id=%s FOR NO KEY UPDATE", [f.project.pk])
        db.execute("SELECT singleton FROM fo.anchor FOR SHARE")
        db.execute("SELECT singleton FROM gr.commission FOR SHARE")
        assert db.execute(sql.SQL("UPDATE gi.anchor SET {}=%s").format(sql.Identifier(field)), [active]).rowcount == 1
        if waiting:
            waiting.evaluate("""() => {
              const form=document.querySelector('#decision');
              const data=new FormData(form,form.querySelector('button[value=review]'));
              window.pending=fetch(location.href,{method:'POST',body:data}).then(r=>r.status);
            }""")
            fo.blocked(db, "gi_web", db.info.backend_pid)
    if waiting:
        result = waiting.evaluate("window.pending")
        assert result == (404 if field == "manager_active" else 409), result
        print("PASS observed gi_web lock wait, then", field, active, "review HTTP", result)


def denied(page, urls):
    for url in urls:
        assert page.request.get(url).status == 404, url


def invalid(f, page, blind, pdfs, problems):
    expect(page.locator("#send")).to_have_count(0)
    for n in (1, 2):
        expect(page.locator(f"#problem{n}")).to_have_count(int(n in problems))
    # Check the transition itself, with the current authenticated draft version.
    draft = values(page, "save", "save")
    token = {k: draft[k] for k in ("ticket", "csrfmiddlewaretoken")}
    assert fo.post(page, f.detail, token | {"action":"send"}) == 409
    blind.reload()
    expect(blind.locator("#invoice")).to_have_count(0)
    denied(blind, [f.detail, *pdfs])


def save(page, **fields):
    for name, value in fields.items():
        page.locator(f"[name={name}]").fill(value)
    params = values(page, "save", "save")
    page.locator("button[value=save]").click()
    fo.status(page, "DRAFT")
    return params


def exercise(f, db, prior, owner):
    page = open_invoice(f, f.accountant, "EMPTY")
    pdfs = documents(f, page)
    for name, value in (("q1", "40"), ("p1", "70"), ("q2", "6"), ("p2", "50")):
        expect(page.locator(f"[name={name}]")).to_have_value(value)
    for n, (received, accepted, available) in enumerate(((55, 40, 35 if prior else 40), (8, 6, 6)), 1):
        for field, value in (("received", received), ("accepted", accepted), ("available", available)):
            expect(page.locator(f"#{field}{n}")).to_have_text(str(value))
    denied(page, [url.replace(f.scope["project"], str(uuid4())) for url in [f.detail, *pdfs]])
    denied(page, [owner+MENU])
    if not prior:
        print("PASS ordinary settings closed, wrong role, missing commission, owner and other project denied")
    outsider = fo.login(f, f.origin, f.proposer)
    denied(outsider, [f.menu, f.detail, *pdfs])
    outsider.context.close()
    blind = fo.login(f, f.origin, f.manager)
    expect(blind).to_have_url(f.menu)
    if prior:
        save(page)
        invalid(f, page, blind, pdfs, {1})
        expect(page.locator("#problem1")).to_contain_text("تتجاوز")
        assert db.execute("SELECT status,items#>>'{0,available}',items#>>'{0,valid}' FROM gi.event").fetchall() == [
            ("DRAFT", "35", "false")]
        print("PASS received 55 accepted 40 prior 5 available 35; 40 blocked before manager")
        return

    original = save(page, p1="68.5", p2="60")
    assert Decimal(page.locator("#total").inner_text()) == 3100
    assert list(map(Decimal, page.locator(".difference").all_inner_texts())) == [-60, 60]
    assert fo.post(page, f.detail, original) == 302
    assert fo.post(page, f.detail, original | {"p1":"70"}) == 409
    invalid(f, page, blind, pdfs, {1, 2})
    save(page, q1="41", p1="70", p2="50")
    invalid(f, page, blind, pdfs, {1})
    save(page, q1="40", q2="7")
    invalid(f, page, blind, pdfs, {2})
    print("PASS 3100 offsetting errors -60/+60, 41>40, 7>6; send 409, manager hidden")
    save(page, q2="6", note="INDEX-01")
    expect(page.locator("#total")).to_have_text("3100")
    submit = values(page, "send", "send")
    page.locator("#send button").click()
    expect(page).to_have_url(f.menu)
    assert fo.post(page, f.detail, submit) == 302
    decisions(f, db, pdfs)


def decisions(f, db, pdfs):
    director = open_invoice(f, f.manager, "SUBMITTED")
    first = director.locator("#version").inner_text()
    expect(director.locator("#note")).to_have_text("INDEX-01")
    assert documents(f, director) == pdfs
    old = values(director, "decision", "review")
    reason = "أعد التحقق من المحضر وصحح مرجع الفهرسة"
    assert fo.post(director, f.detail, old | {"action":"return"}) == 400
    change(f, db, "manager_active", False, director)
    denied(director, [f.menu, f.detail, *pdfs])
    assert fo.post(director, f.detail, old | {"action":"return", "reason":reason}) == 404
    change(f, db, "manager_active", True)
    director.reload()
    change(f, db, "source_active", False, director)
    director.reload()
    expect(director.locator("#version")).to_have_text(first)
    expect(director.locator("button[value=review],#invoice-pdf,#receipt-pdf,article")).to_have_count(0)
    denied(director, pdfs)
    director.locator("[name=reason]").fill(reason)
    back = values(director, "decision", "return")
    director.locator("button[value=return]").click()
    expect(director).to_have_url(f.menu)
    assert fo.post(director, f.detail, back) == 302
    assert fo.post(director, f.detail, back | {"reason":"اختلاف"}) == 409
    change(f, db, "source_active", True)
    corrected = open_invoice(f, f.accountant, "RETURNED")
    expect(corrected.locator("#reason")).to_have_text(reason)
    assert documents(f, corrected) == pdfs
    save(corrected, note="INDEX-02")
    send = values(corrected, "send", "send")
    corrected.locator("#send button").click()
    expect(corrected).to_have_url(f.menu)
    assert fo.post(director, f.detail, old) == 409
    current = open_invoice(f, f.manager, "SUBMITTED")
    second = current.locator("#version").inner_text()
    assert first != second and documents(f, current) == pdfs
    expect(current.locator("#note")).to_have_text("INDEX-02")
    expect(current.locator("#total")).to_have_text("3100")
    change(f, db, "accountant_active", False)
    denied(corrected, [f.menu, f.detail, *pdfs])
    assert fo.post(corrected, f.detail, send) == 404
    action = values(current, "decision", "review")
    current.locator("button[value=review]").click()
    fo.status(current, "REVIEWED")
    assert fo.post(current, f.detail, action) == 302
    assert fo.post(current, f.detail, action | {"action":"return", "reason":reason}) == 409
    change(f, db, "manager_active", False)
    assert fo.post(current, f.detail, action) == 404
    denied(current, [f.detail, *pdfs])
    print("PASS return-only without source, reason, same R1 and both PDFs, corrected reference; stale 409")
    audit(f, db, first, second, reason)


def audit(f, db, first, second, reason):
    events = db.execute("""SELECT id::text,previous::text,invoice::text,actor,status,evidence,items,note,reason
        FROM gi.event ORDER BY created_at""").fetchall()
    assert [r[4] for r in events] == ["DRAFT"]*4+["SUBMITTED", "RETURNED", "DRAFT", "SUBMITTED", "REVIEWED"]
    assert [i["entered_price"] for i in events[0][6]] == ["68.5", "60"]
    assert events[4][0] == first and events[7][0] == second
    assert events[5][8] == reason and events[4][6] == events[5][6] == events[-1][6]
    assert [r[7] for r in events[3:]] == ["INDEX-01"]*3+["INDEX-02"]*3
    previous = None
    for ident, parent, invoice, actor, status, evidence, items, _, _ in events:
        assert parent == previous and invoice == f.ticket["invoice"]
        previous = ident
        assert actor == (f.manager.pk if status in ("RETURNED", "REVIEWED") else f.accountant.pk)
        assert evidence["fingerprint"] == f.scope["fingerprint"]
        assert evidence == events[0][5] and evidence["approval"] == f.approval
        assert evidence["invoice_digest"] == f.ticket["digest"] and evidence["receipt_version"] == 1
        assert evidence["receipt_digest"] == f.scope["pdf_digest"] and evidence["order_id"] == f.order
        for item, pin, orig in zip(items, f.scope["comparison"]["lines"], f.ticket["original"], strict=True):
            assert item["invoice_line"] == orig["line"] and item["purchase_line"] == pin["line"]
            assert item["receipt_line"] == pin["row"] and item["original_qty"] == orig["quantity"]
            assert item["original_price"] == orig["price"] and item["receipt_id"] == f.scope["receipt"]
    assert [[item["valid"] for item in e[6]] for e in events] == [
        [False, False], [False, True], [True, False]]+[[True, True]]*6
    print("PASS 1 invoice, 9 linked events, 1 nonfinancial review; replay 302, conflict 409, withdrawn 404")


if __name__ == "__main__":
    run()

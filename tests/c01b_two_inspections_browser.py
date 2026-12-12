"""#116. Four independent, complete browser samples on fresh loopback PG18."""
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests import c01b_formal_order_inspection_browser as fo
from tests import c01b_formal_goods_invoice_browser as gi
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging

MENU = "/employees/two-inspections/"
ORIGINALS = {"valid": ("65", "6"), "overA": ("66", "6"), "overB": ("65", "7"), "loss": ("40", "6")}
TOTALS = ((85, 65, 12, 8, 15), (8, 6, 0, 2, 12))


def install(f, db):
    # Pin the recipient, document slots and all three independent originals
    # before the first user action. No order, inspection or coverage created here.
    second_id = str(uuid4())
    row = str(uuid4())
    printer = f.browser.new_page()
    printer.set_content(f"<h1>SYN-REC-116 / {second_id}</h1><p>PO-{f.order}</p>"
                        "<p>SYN-FO-A (m²) received 30 / accepted 25 / rejected 2 / pending 3</p>")
    f.second_pdf = printer.pdf()
    f.second = dict(receipt=second_id, row=row, reference="SYN-REC-116", coverage="COV-"+row,
                    inspector=f.inspector.pk, allowed=f.accountant.pk, digest=sha256(f.second_pdf).hexdigest())
    original = [dict(line=str(uuid4()), quantity=q, price=p)
                for q, p in zip(ORIGINALS[f.label], ("70", "50"), strict=True)]
    printer.set_content(f"<h1>INV-SYN-116</h1><p>PO-{f.order} / {fo.RECEIPT} / SYN-REC-116</p>"
                        + "".join(f"<p>{line['code']} ({line['unit']}): {item['quantity']} x {item['price']} EGP</p>"
                                  for line, item in zip(f.scope["comparison"]["lines"], original, strict=True)))
    f.invoice_pdf = printer.pdf()
    printer.close()
    s = f.ticket = dict(database=f.scope["database"], oid=f.scope["oid"], nonce=str(uuid4()),
                        project=f.scope["project"], manager=f.manager.pk, accountant=f.accountant.pk,
                        source=f.scope, second=f.second, role="ti_web", invoice=str(uuid4()), number="INV-SYN-116",
                        digest=sha256(f.invoice_pdf).hexdigest(), original=original)
    assert len({s["digest"], f.second["digest"], f.scope["pdf_digest"]}) == 3
    secret = token_hex(24)
    with db.transaction():
        db.execute(sql.SQL("CREATE ROLE ti_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        db.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO ti_web;
            GRANT UPDATE(last_login,password) ON auth_user TO ti_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO ti_web""")
        db.execute(Path("tests/fixtures/c01b_two_inspections_lab.sql").read_text())
        db.execute("""INSERT INTO ti.anchor(binding,expires,accountant_active,manager_active,source_active,
                     inspector_active,second_active)
                     VALUES (%s,clock_timestamp()+interval '1 hour',true,true,true,true,true)""", [json.dumps(s)])
        db.execute("INSERT INTO ti.original(body) VALUES (%s)", [f.invoice_pdf])
    f.env = dict(DJANGO_SETTINGS_MODULE="config.c01b_two_inspections_lab_settings",
                 ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                 ERP_PRIVATE_ROOT=str(f.private), GUNICORN_CMD_ARGS="--workers=2",
                 POSTGRES_USER="ti_web",
                 POSTGRES_PASSWORD=secret,
                 TI_COMMISSION=signing.dumps(s, salt="ti-lab"))
    rights(f, db)


def rights(f, db):
    fo.rights(f, db)
    assert not db.execute("""SELECT rolname FROM pg_roles r WHERE
        (rolname IN ('gr_plain','gr_web','gr_reader','fo_web','fo_inspect','fo_approve')
          AND has_schema_privilege(r.oid,'ti','USAGE'))
        OR (rolname ~ '^ti_' AND (has_function_privilege(r.oid,'purch_match_invoice(uuid,integer)','EXECUTE')
          OR EXISTS (SELECT FROM pg_class t WHERE t.relkind='r' AND t.relnamespace='public'::regnamespace
               AND t.relname ~ '^(purchasing_|accounting_|inventory_|costing_)'
               AND t.relname NOT IN ('purchasing_receiptevidence','purchasing_receiptline')
               AND (has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE')
                    OR has_table_privilege(r.oid,t.oid,'DELETE,TRUNCATE')))))""").fetchall()


def first(f, db):
    fo.counts(db, 0, 0, 0, 0)
    with staging(f.lab) as (f.site, _):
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
    for context in f.browser.contexts:
        context.close()
    print("PASS #135 browser from zero to decision, order A+B and first inspection")


def rollback(f, db, page, params):
    baseline = gi.snapshot(db)
    db.execute("""CREATE SEQUENCE ti.rollback_seen;
        CREATE FUNCTION ti.fail_commit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF (SELECT count(*) FROM gr.allowed_row)=3 AND (SELECT count(*) FROM gr.effective)=2
             AND (SELECT count(*) FROM gr.revision)=2
          THEN PERFORM nextval('ti.rollback_seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION ti.fail_commit() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER abort_fixture AFTER INSERT ON ti.inspection
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ti.fail_commit()""")
    result = fo.post(page, page.url, params, f.second_pdf)
    assert result == 409, result
    assert db.execute("SELECT is_called FROM ti.rollback_seen").fetchone() == (True,)
    assert db.execute("SELECT count(*) FROM ti.inspection").fetchone() == (0,)
    assert gi.snapshot(db) == baseline
    db.execute("DROP TRIGGER abort_fixture ON ti.inspection")
    print("PASS late failure after second PDF, effective version and access: all source rows rolled back")


def second(f, db):
    page = fo.login(f, f.origin, f.inspector)
    page.locator("#inspect-link").click()
    fo.status(page, "OPEN")
    url = page.url
    expect(page.locator("#approval")).to_have_text(f.approval)
    expect(page.locator("#order-ref")).to_have_text("PO-"+f.order)
    expect(page.locator("#receipt-ref")).to_have_text(fo.RECEIPT)
    gi.denied(page, [f.detail])
    for name, value in dict(reference=f.second["reference"], received="30", accepted="25",
                            rejected="2", reason="تلف عند الاستلام").items():
        page.locator(f"[name={name}]").fill(value)
    params = fo.form(page)
    if f.label == "valid":
        rollback(f, db, page, params)
    pdf = f.pdf.with_name("second.pdf")
    pdf.write_bytes(f.second_pdf)
    page.locator("[name=pdf]").set_input_files(pdf)
    page.locator("#inspect button").click()
    fo.status(page, "INSPECTED")
    expect(page.locator("#second-ref")).to_have_text(f.second["reference"])
    committed = gi.snapshot(db)
    assert fo.post(page, url, params, f.second_pdf) == 302
    assert fo.post(page, url, params, f.pdf.read_bytes()) == 409
    for delta in ({"reference": fo.RECEIPT}, {"reason": "تعديل"}, {"accepted": "24"}):
        assert fo.post(page, url, params | delta, f.second_pdf) == 409
    change(f, db, "inspector_active", False)
    assert fo.post(page, url, params, f.second_pdf) == 404
    assert gi.snapshot(db) == committed
    assert db.execute("""SELECT i.receipt::text,i.approval::text,i.actor,v.body,v.manifest
        FROM ti.inspection i JOIN gr.revision v ON i.receipt=v.receipt AND i.digest=v.digest
        JOIN gr.effective e ON e.receipt=v.receipt AND e.version=v.version
        JOIN fo.decision d ON d.id=i.approval JOIN fo.inspection a ON a.version=d.version
        WHERE v.version=1 AND v.parent IS NULL AND a.created_at<=i.created_at""").fetchall() == [
            (f.second["receipt"], f.approval, f.inspector.pk, f.second_pdf,
             {f.second["row"]: [f.order, f.scope["comparison"]["lines"][0]["line"], f.second["receipt"],
                                f.second["row"], f.second["coverage"]]})]
    assert db.execute("SELECT count(*) FROM fo.inspection").fetchone() == (1,)
    print("PASS separate A-only R1, exact replay, changed reference/reason/quantity denied; recorder withdrawn")


def read_both(f):
    page = fo.login(f, f.gr, f.accountant)
    page.locator("main a").click()
    for index, line in enumerate(f.scope["comparison"]["lines"]):
        page.get_by_role("link").filter(has_text=line["code"]).click()
        expect(page.locator("#totals td")).to_have_text(list(map(str, TOTALS[index])))
        expect(page.locator("article")).to_have_count(2-index)
        for ref, body in [(fo.RECEIPT, f.pdf.read_bytes()), (f.second["reference"], f.second_pdf)][:2-index]:
            link = page.locator("article").filter(has_text=ref).locator("a")
            url = f.gr+link.get_attribute("href")
            assert page.request.get(url).body() == body
            if ref == fo.RECEIPT and index == 0:
                f.first_url = url
            if ref == f.second["reference"]:
                f.reader_url = url
        page.locator("main > a").click()
    f.reader_page = page
    print("PASS unchanged #123: A 85/65/12/8/15 two PDFs; B 8/6/0/2/12 first PDF only")


def change(f, db, field, active, waiting=None):
    assert field in ("inspector_active", "manager_active", "second_row")
    with db.transaction():
        db.execute("SELECT erp_lock_authorization()")
        db.execute("SELECT id FROM projects_project WHERE id=%s FOR NO KEY UPDATE", [f.project.pk])
        db.execute("SELECT singleton FROM fo.anchor FOR SHARE")
        db.execute("SELECT singleton FROM gr.commission FOR UPDATE")
        db.execute("SELECT singleton FROM ti.anchor FOR UPDATE")
        if field != "second_row":
            assert db.execute(sql.SQL("UPDATE ti.anchor SET {}=%s").format(sql.Identifier(field)), [active]).rowcount == 1
        db.execute("SELECT id FROM ti.event ORDER BY id FOR UPDATE")
        # Only the second row's actual grant is withdrawn. Both source flags stay true,
        # so a reader which sums only what it sees would incorrectly accept A=40.
        if field == "second_row":
            params = [f.second["row"], f.second["receipt"]]
            if active:
                db.execute("INSERT INTO gr.allowed_row(id,receipt,version) VALUES(%s,%s,1)", params)
            else:
                assert db.execute("DELETE FROM gr.allowed_row WHERE id=%s AND receipt=%s AND version=1",
                                  params).rowcount == 1
        if waiting:
            waiting.evaluate("""() => {
              const form=document.querySelector('#decision');
              const data=new FormData(form,form.querySelector('button[value=review]'));
              window.pending=fetch(location.href,{method:'POST',body:data}).then(r=>r.status);
            }""")
            pid = fo.blocked(db, "ti_web", db.info.backend_pid)
    if waiting:
        status = waiting.evaluate("window.pending")
        assert status == (404 if field == "manager_active" else 409), status
        print("PASS observed lock wait", pid, field, active, "review HTTP", status)


def run():
    if not __debug__ or len(sys.argv) != 2 or sys.argv[1] not in ORIGINALS:
        raise SystemExit("Use the isolated runner with assertions enabled")
    django.setup()
    with TemporaryDirectory() as folder, sync_playwright() as driver:
        f = SimpleNamespace(order=str(uuid4()), pdf=Path(folder)/"receipt.pdf", private=Path(folder)/"private",
                            label=sys.argv[1])
        f.private.mkdir(mode=0o700)
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version, f.label)
        gi.fixture(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            install(f, db)
            if f.label == "valid":
                for invalid in ({"TI_COMMISSION": ""}, {"POSTGRES_USER": "gr_plain"}):
                    probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                                           env=os.environ | f.env | invalid, capture_output=True)
                    assert probe.returncode and b"ImproperlyConfigured" in probe.stderr
                with staging(f.plain) as (ordinary, _):
                    regular = fo.login(f, ordinary, f.accountant)
                    expect(regular).to_have_url(ordinary+"/employees/projects/")
                    gi.denied(regular, [ordinary+MENU])
                    regular.context.close()
                print("PASS ordinary route closed, absent commission and ordinary role rejected")
            first(f, db)
            with staging(f.env) as (f.origin, owner), staging(f.reader) as (f.gr, _):
                f.menu = f.origin+MENU
                f.detail = f.menu+f.scope["project"]+"/"+f.ticket["invoice"]+"/"
                assert f.browser.new_context(ignore_https_errors=True).request.get(owner+MENU).status == 404
                if f.label == "valid":
                    incomplete = gi.open_invoice(f, f.accountant, "EMPTY")
                    expect(incomplete.locator("#save, #send, article, #invoice-pdf")).to_have_count(0)
                    gi.denied(incomplete, [f.menu+f.scope["project"]+"/inspect/"])
                    incomplete.context.close()
                    print("PASS no invoice entry while second inspection missing")
                second(f, db)
                baseline = gi.snapshot(db)
                metadata = db.execute("SELECT * FROM ti.inspection CROSS JOIN ti.original").fetchall()
                assert len(metadata) == 1
                read_both(f)
                invoice(f, db)
                assert db.execute("SELECT * FROM ti.inspection CROSS JOIN ti.original").fetchall() == metadata
                assert gi.snapshot(db) == baseline
                assert not any(baseline["public.purchasing_"+table] for table in
                               ("supplierinvoice", "invoiceline", "matchdecision", "matchallocation"))
                print("PASS", f.label, "unchanged", len(baseline), "tables, zero operational invoice/match/allocation")
            rights(f, db)
            assert not list(f.private.rglob("*.tmp"))
        f.browser.close()


def documents(f, page):
    urls = gi.documents(f, page)
    expect(page.locator("#second-ref")).to_have_text(f.second["reference"])
    link = page.locator("#second-pdf")
    url = f.origin+link.get_attribute("href")
    assert f.second["digest"] in url
    with page.context.expect_event("response", predicate=lambda r: r.url == url) as opened:
        link.click()
    assert opened.value.status == 200
    response = page.request.get(url)
    assert response.body() == f.second_pdf and "no-store" in response.headers["cache-control"]
    for n, amounts in enumerate(TOTALS, 1):
        for field, value in zip(("received", "accepted", "rejected", "pending", "unreceived"), amounts, strict=True):
            expect(page.locator(f"#{field}{n}")).to_have_text(str(value))
        expect(page.locator(f"#available{n}")).to_have_text(str(amounts[1]))
        src = page.locator(f"#sources{n} .source")
        expect(src).to_have_count(3-n)
        expect(src.first).to_have_attribute("data-receipt", f.scope["receipt"])
        if n == 1:
            expect(src.last).to_have_attribute("data-receipt", f.second["receipt"])
    return urls+[url]


def audit(f, db, statuses):
    events = db.execute("""SELECT id::text,previous::text,invoice::text,actor,status,evidence,items,note,reason
        FROM ti.event ORDER BY created_at""").fetchall()
    assert [e[4] for e in events] == statuses
    previous = None
    for ident, parent, invoice_id, actor, status, evidence, items, note, reason in events:
        assert parent == previous and invoice_id == f.ticket["invoice"]
        previous = ident
        assert actor == (f.manager.pk if status in ("RETURNED", "REVIEWED") else f.accountant.pk)
        assert evidence == events[0][5] and items == events[0][6]
        assert evidence["approval"] == f.approval and evidence["order_id"] == f.order
        assert evidence["invoice_digest"] == f.ticket["digest"] and evidence["fingerprint"] == f.scope["fingerprint"]
        for n, (item, pin, orig) in enumerate(zip(items, f.scope["comparison"]["lines"], f.ticket["original"], strict=True)):
            assert item["invoice_line"] == orig["line"] and item["purchase_line"] == pin["line"]
            assert item["entered_qty"] == item["original_qty"] == orig["quantity"]
            assert item["entered_price"] == item["original_price"] == orig["price"]
            assert item["valid"] == (int(orig["quantity"]) <= TOTALS[n][1])
            sources = [(a["receipt_id"], a["receipt_line"], a["version"], a["digest"]) for a in item["sources"]]
            assert sources == [(f.scope["receipt"], pin["row"], 1, f.scope["pdf_digest"]),
                               (f.second["receipt"], f.second["row"], 1, f.second["digest"])][:2-n]
    return events


def invoice(f, db):
    page = gi.open_invoice(f, f.accountant, "EMPTY")
    urls = documents(f, page)
    for n, qty in enumerate(ORIGINALS[f.label], 1):
        expect(page.locator(f"[name=q{n}]")).to_have_value(qty)
    gi.save(page, note="INDEX-01")
    if f.label in ("overA", "overB"):
        bad = 1 if f.label == "overA" else 2
        director = fo.login(f, f.origin, f.manager)
        expect(director).to_have_url(f.menu)
        gi.invalid(f, page, director, urls, {bad})
        expect(page.locator(f"#problem{bad}")).to_have_text("الكمية تتجاوز المتاح للفوترة")
        audit(f, db, ["DRAFT"])
        print("PASS original equals input", ORIGINALS[f.label], "only capacity exceeded, 409 before manager")
        return
    page.locator("#send button").click()
    expect(page).to_have_url(f.menu)
    director = gi.open_invoice(f, f.manager, "SUBMITTED")
    assert documents(f, director) == urls
    stages = ["DRAFT", "SUBMITTED"]
    submitted = audit(f, db, stages)
    expect(director.locator("#version")).to_have_text(submitted[-1][0])
    stale = gi.values(director, "decision", "review")
    reason = "مراجعة مرجع الفهرسة والمصدرين"
    assert fo.post(director, f.detail, stale | {"action": "return"}) == 400
    if f.label == "loss":
        change(f, db, "manager_active", False, director)
        assert fo.post(director, f.detail, stale | {"action": "return", "reason": reason}) == 404
        gi.denied(director, [f.detail, *urls])
        change(f, db, "manager_active", True)
        director.reload()
        change(f, db, "second_row", False, director)
        assert audit(f, db, stages) == submitted
        director.reload()
        expect(director.locator("#version")).to_have_text(submitted[-1][0])
        expect(director.locator("button[value=review],article")).to_have_count(0)
        gi.denied(director, urls)
        gi.denied(page, urls)
        gi.denied(f.reader_page, [f.reader_url])
        assert f.reader_page.request.get(f.first_url).body() == f.pdf.read_bytes()
        assert db.execute("SELECT count(*) FROM gr.allowed_row").fetchone() == (2,)
    director.locator("[name=reason]").fill(reason)
    back = gi.values(director, "decision", "return")
    director.locator("button[value=return]").click()
    expect(director).to_have_url(f.menu)
    assert fo.post(director, f.detail, back) == 302
    stages.append("RETURNED")
    assert audit(f, db, stages)[-1][8] == reason
    if f.label == "loss":
        change(f, db, "second_row", True)
        assert f.reader_page.request.get(f.reader_url).body() == f.second_pdf
        assert fo.post(director, f.detail, stale) == 409
        audit(f, db, stages)
        print("PASS A=40 wait, source lost, no fallback or decision, return only; restored same PDF, stale 409")
        return
    corrected = gi.open_invoice(f, f.accountant, "RETURNED")
    expect(corrected.locator("#reason")).to_have_text(reason)
    assert documents(f, corrected) == urls
    gi.save(corrected, note="INDEX-02")
    corrected.locator("#send button").click()
    expect(corrected).to_have_url(f.menu)
    assert fo.post(director, f.detail, stale) == 409
    current = gi.open_invoice(f, f.manager, "SUBMITTED")
    assert documents(f, current) == urls
    expect(current.locator("#note")).to_have_text("INDEX-02")
    version = current.locator("#version").inner_text()
    action = gi.values(current, "decision", "review")
    current.locator("button[value=review]").click()
    fo.status(current, "REVIEWED")
    assert fo.post(current, f.detail, action) == 302
    assert fo.post(current, f.detail, action | {"action": "return", "reason": reason}) == 409
    events = audit(f, db, stages+["DRAFT", "SUBMITTED", "REVIEWED"])
    assert events[-1][1] == version and [e[7] for e in events] == ["INDEX-01"]*3+["INDEX-02"]*3
    print("PASS invoice", f.ticket["invoice"], "order", f.order, "approval", f.approval)
    print("PASS SHA256 first/second/invoice", f.scope["pdf_digest"], f.second["digest"], f.ticket["digest"])
    print("PASS 65/6 same invoice, 3 originals, 6 linked events, stale 409, one nonfinancial review")


if __name__ == "__main__":
    run()

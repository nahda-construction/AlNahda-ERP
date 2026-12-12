"""C01-12. Each run starts empty. Only assignments and mode are provisioned after #155."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import errors

from tests import c01_durable_source_invoice_browser as b1
from tests import c01_ordinary_procurement_browser as purchase
from tests import c01b_formal_order_inspection_browser as fo
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import staging


def write_source(f, db):
    key = f.cases["FORMAL"]
    employee = purchase.open_case(f, "submit", "FORMAL")
    request, _ = purchase.execute(employee, "submit", reference="REQ-12", quantity="100")
    offers = []
    for vendor, price in zip(f.vendors, ("150", "120"), strict=True):
        original = b1.pdf(f, "REQ-12 / "+vendor+" / 100 EA x "+price+" EGP")
        purchase.execute(employee, "quote", original, reference="Q-"+price, supplier=vendor, price=price)
        offers.append(original)
    manager = purchase.open_case(f, "approve", "FORMAL")
    for row, original in zip(manager.locator("#offers tbody tr").all(), offers, strict=True):
        b1.read_file(manager, row.locator("a"), original)
    decision, _ = purchase.execute(manager, "approve", supplier=f.vendors[1], reference="PO-12")
    source = purchase.current(db, key)
    assert source["authority"] == decision and source["record"] == request and source["supplier"] == f.vendors[1]
    line, = source["rows"]
    assert (line["ordered"], line["price"], line["unit"]) == ("100", "120", "EA")
    files = [offers[1]]
    for index, qty in enumerate(("40", "60"), 1):
        ref = "REC-FORMAL-"+str(index)
        body = b1.pdf(f, ref+" / PO-12 / "+qty+" EA")
        receiver = purchase.open_case(f, "receive", "FORMAL")
        arrival, _ = purchase.execute(receiver, "receive", body, reference=ref, received=qty)
        assert purchase.current(db, key) == source
        inspector = purchase.open_case(f, "inspect", "FORMAL")
        b1.read_file(inspector, inspector.locator("#inspect a"), body)
        accepted, _ = purchase.execute(inspector, "inspect", accepted=qty, rejected="0", reason="مطابق")
        files.append(body)
        source = purchase.current(db, key)
        receipt = source["receipts"][-1]
        assert [v["version"] for v in receipt["history"]] == [arrival, accepted]
        assert receipt["digest"] == sha256(body).hexdigest() and receipt["status"] == "ACCEPTED"
        assert source["rows"][0]["line"] == line["line"]
        print("PASS #155", qty, "EA on", line["line"], "R0", arrival, "R1", accepted, receipt["digest"])
    page = purchase.home(f, "accountant")
    expect(page.locator(".dur-invoice,.dur-draft")).to_have_count(0)
    panel = page.locator(f'[data-source="{key}"]')
    expect(panel).to_contain_text("وارد 100 • لم يصل 0 • مقبول 100")
    panel.locator("a").click()
    expect(page.locator(".available")).to_have_text("100")
    for link, original in zip(page.locator("#order-pdf,.receipt-pdf").all(), files, strict=True):
        b1.read_file(page, link, original)
    assert not db.execute("SELECT 1 FROM d.draft").fetchall()
    assert db.execute("SELECT id::text FROM d.task WHERE purchase=%s", [source["purchase"]]).fetchall() == [(key,)]
    return SimpleNamespace(task=key, users=f.people, base=f.base, path=f.base+"evidence/"+key+"/",
                           source=source, files=files, rows=sorted(source["rows"][0]["receipts"],
                                                                 key=lambda r: r["reference"]))


def commission(db, s, partial):
    # Administrator on this disposable database only, never the web connections.
    s.author = "approve" if partial else "accountant"
    s.sender = "issue" if partial else "accountant"
    rights = {"manager": "read original review return"}
    if partial:
        rights.update(approve="read original create prepare review return", issue="read original send review return")
    else:
        rights.update(accountant="read create prepare send")  # original already bound through #155
    with db.transaction():
        db.execute("INSERT INTO d.receipt_mode(task) VALUES (%s)", [s.task])
        for name, actions in rights.items():
            for action in actions.split():
                for channel in (("direct", "team") if name != "accountant" else ("direct",)):
                    db.execute("INSERT INTO d.assignment(task,actor,action,channel) VALUES (%s,%s,%s,%s)",
                               [s.task, s.users[name].pk, action, channel])


def verify_page(page, s):
    expect(page.locator("article")).to_have_count(2)
    expect(page.locator(".available")).to_have_text(["40", "60"])
    for article, row in zip(page.locator("article").all(), s.rows, strict=True):
        expect(article).to_have_attribute("data-line", s.source["rows"][0]["line"])
        for field in ("row", "receipt", "version", "digest"):
            expect(article).to_have_attribute("data-"+field, row[field])
        expect(article.locator(".source-unit")).to_have_text("EA")
    for link, body in zip(page.locator(".source-pdf").all(), s.files, strict=True):
        b1.read_file(page, link, body)
    if hasattr(s, "invoice"):
        expect(page.locator("#reference")).to_have_text(s.ref)
        b1.read_file(page, page.locator("#invoice-pdf"), s.pdf)


def saved_items(db, s):
    return db.execute("""SELECT i.line::text,i.receipt_row::text,l.receipt_version::text,
         i.available,i.quantity,i.price,i.unit,i.source_unit,i.valid FROM d.item i
         JOIN d.item_source l ON (l.revision,l.position,l.receipt_row)=(i.revision,i.position,i.receipt_row)
         WHERE i.revision=%s ORDER BY i.position""", [b1.events(db, s)[-1][3]]).fetchall()


def blocked(f, db, s, page):
    expect(page.locator("#send")).to_have_count(0)
    b1.transition_blocked(f, s, s.sender, "send")
    b1.visit(f, s, "manager", visible=False)
    assert all(event[1] == "DRAFT" for event in b1.events(db, s))


def reject_ambiguous_items(f, s):
    actor = s.users[s.author].pk
    line = dict(line=s.source["rows"][0]["line"], quantity="1", price="120")
    row = dict(line, row=s.rows[0]["row"], unit="EA")
    with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as web:
        state = web.execute("SELECT d.invoice(%s,%s,%s)", [s.task, actor, s.invoice]).fetchone()[0]
        assert "prepare" in state["actions"]
        for items in ([row, row], [row, line], [line], [row | {"row": str(uuid4())}]):
            try:
                with web.transaction():
                    web.execute("SELECT d.act(%s,%s,%s,'prepare',%s,%s,%s,NULL,%s,NULL,NULL)",
                                [s.task, actor, s.invoice, uuid4(), state["version"],
                                 state["fingerprint"], json.dumps(items)])
            except (errors.InvalidParameterValue, errors.CheckViolation):
                continue
            raise AssertionError("Expected unambiguous native receipt identities")
    print("PASS duplicate, mixed, aggregate-only and unrelated receipt selections denied")


def prepare(f, db, s, partial):
    page = b1.visit(f, s, s.author)
    verify_page(page, s)
    for index, qty in enumerate(("40", "60"), 1):
        expect(page.locator(f"[name=q{index}]")).to_have_value(qty)
        expect(page.locator(f"[name=p{index}]")).to_have_value("120")
        expect(page.locator(f"[name=u{index}]")).to_have_value("EA")
        expect(page.locator(f"[name=choose{index}]")).to_have_value(s.rows[index-1]["row"])
    s.ref = "INV-12-P" if partial else "INV-12"
    first = "39" if partial else "40"
    s.pdf = b1.pdf(f, s.ref+" / PO-12 / REC-FORMAL-1 "+first+" EA x 120 / REC-FORMAL-2 60 EA x 120 EGP")
    form = page.locator("#create")
    form.locator("[name=reference]").fill(s.ref)
    b1.attach(form, s.pdf)
    form.locator("[name=q1]").fill("39")
    if not partial:
        form.locator("[name=q2]").fill("61")
    data = b1.form_data(form)
    create_url = page.url
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    verify_page(page, s)
    first_event = b1.events(db, s)
    assert fo.post(page, create_url, data, s.pdf) == 302
    assert fo.post(page, create_url, data | {"q1": "38"}, s.pdf) == 409
    assert len(first_event) == 1 and b1.events(db, s) == first_event
    if partial:
        expect(page.locator("#entered-total")).to_have_text("11880")
        assert [i[4:] for i in saved_items(db, s)] == [(39, 120, "EA", "EA", True), (60, 120, "EA", "EA", True)]
        print("PASS independent 39+60, original 11880; exact creation replay, conflicting quantity denied")
        return
    reject_ambiguous_items(f, s)
    assert b1.events(db, s) == first_event
    expect(page.locator("#original-total")).to_have_text("12000")
    expect(page.locator("#entered-total")).to_have_text("12000")
    expect(page.locator(".value-diff")).to_have_text(["-120", "+120"])
    expect(page.locator("article").nth(1).locator(".problem")).to_be_visible()
    assert [i[3:] for i in saved_items(db, s)] == [(40, 39, 120, "EA", "EA", True), (60, 61, 120, "EA", "EA", False)]
    blocked(f, db, s, page)
    print("PASS 39+61 total 12000, -120/+120; 61 blocked before manager, 39 valid")
    page.locator("[name=q1]").fill("40")
    page.locator("[name=q2]").fill("60")
    page.locator("[name=p1]").fill("121")
    page.locator("#prepare button").click()
    expect(page.locator(".value-diff")).to_have_text(["+40", "0"])
    assert saved_items(db, s)[0][5:] == (121, "EA", "EA", False)
    blocked(f, db, s, page)
    page.locator("[name=p1]").fill("120")
    page.locator("[name=u2]").fill("KG")
    page.locator("#prepare button").click()
    expect(page.locator("[name=u2]")).to_have_value("KG")
    expect(page.locator("article").nth(1).locator(".problem")).to_be_visible()
    assert saved_items(db, s)[1][5:] == (120, "KG", "EA", False)
    blocked(f, db, s, page)
    page.locator("[name=u2]").fill("EA")
    page.locator("#prepare button").click()
    expect(page.locator("#send")).to_be_visible()
    verify_page(page, s)
    expect(page.locator(".value-diff")).to_have_text(["0", "0"])
    print("PASS price 121 and unit KG separately stored and blocked, corrected on same invoice and original")


def submit(f, db, s):
    sender = b1.visit(f, s, s.sender)
    form = sender.locator("#send")
    data = b1.form_data(form)
    url = sender.url
    form.locator("button").click()
    expect(sender).to_have_url(f.origin+s.base)
    sent = b1.events(db, s)
    assert sent[-1][1:3] == ("SUBMITTED", s.users[s.sender].pk)
    assert fo.post(sender, url, data) == 302 and b1.events(db, s) == sent
    manager = b1.visit(f, s, "manager")
    verify_page(manager, s)
    expect(manager.locator("#review")).to_be_visible()
    expect(manager.locator("#return")).to_have_count(1)
    return manager


def decide(f, db, s, partial):
    manager = submit(f, db, s)
    if partial:
        for actor in (s.author, s.sender):
            page = b1.visit(f, s, actor)
            expect(page.locator("#review,#return")).to_have_count(0)
            for op in ("review", "return"):
                b1.transition_blocked(f, s, actor, op)
        print("PASS overlapping manager channels do not permit preparer or separate sender to decide")
    else:
        old = b1.form_data(manager.locator("#review"))
        reason = "مراجعة مرجعي المحضرين"
        manager.locator("#return [name=reason]").fill(reason)
        manager.locator("#return button").click()
        expect(manager).to_have_url(f.origin+s.base)
        page = b1.visit(f, s, s.author)
        fo.status(page, "RETURNED")
        expect(page.locator("#history")).to_contain_text(reason)
        verify_page(page, s)
        page.locator("#prepare button").click()
        fo.status(page, "DRAFT")
        manager = submit(f, db, s)
        old["csrfmiddlewaretoken"] = b1.form_data(manager.locator("#review"))["csrfmiddlewaretoken"]
        assert fo.post(manager, manager.url, old) == 409
        expect(manager.locator(".entered-net")).to_have_text(["4800", "7200"])
        print("PASS reasoned return, same invoice and originals, previous review denied")
    grant = [s.task, s.users["manager"].pk]
    db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND actor=%s AND channel='direct'", grant)
    manager.reload()
    expect(manager.locator("#review")).to_have_count(1)
    expect(manager.locator("#prepare,#send,#create")).to_have_count(0)
    before = b1.events(db, s)
    data = b1.form_data(manager.locator("#review"))
    manager.locator("#review button").click()
    fo.status(manager, "REVIEWED")
    verify_page(manager, s)
    final = b1.events(db, s)
    assert final[:-1] == before and final[-1][1:4] == ("REVIEWED", grant[1], before[-1][3])
    assert [event[1] for event in final] == (["DRAFT"] if partial else ["DRAFT"]*4 + ["SUBMITTED", "RETURNED", "DRAFT"]) + ["SUBMITTED", "REVIEWED"]
    assert all(e[6] == sha256(s.pdf).hexdigest() for e in final)
    assert fo.post(manager, manager.url, data) == 302
    assert fo.post(manager, manager.url, data | {"action": "return", "reason": "طلب مختلف"}) == 409
    assert b1.events(db, s) == final
    line = s.source["rows"][0]
    items = saved_items(db, s)
    for item, row in zip(items, s.rows, strict=True):
        assert item[:4] == (line["line"], row["row"], row["version"], int(row["accepted"]))
        assert item[5:] == (120, "EA", "EA", True)
    assert final[-1][5]["rows"] == s.source["rows"]
    for saved, row in zip(final[-1][5]["receipt_rows"], s.rows, strict=True):
        assert saved["receipts"] == [row] and saved["row"] == row["row"]
        assert saved["available"] == row["accepted"] and saved["line_available"] == "100"
        print("PASS decision row", row["row"], row["version"], row["digest"], saved["available"])
    assert db.execute("SELECT id::text FROM d.draft").fetchall() == [(s.invoice,)]
    db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND actor=%s AND channel='team'", grant)
    assert manager.request.get(manager.url).status == 404
    assert fo.post(manager, manager.url, data) == 404
    assert b1.events(db, s) == final
    print("PASS one review via team", s.invoice, final[-1][0], "replayed, conflict denied; withdrawal 404, history retained")


def run(partial):
    django.setup()
    from django.db import connection
    from apps.projects.models import Project
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder))
        purchase.setup(f)
        reviewer = PurchasingMatchTests.employee("lab12-reviewer", Project.objects.get(pk=f.project), "MANAGER")
        reviewer.set_password(f.password)
        reviewer.save(update_fields=["password"])
        f.people["manager"] = reviewer
        connection.close()
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
            db.autocommit = True
            purchase.install(f, db)
            before = purchase.unaffected(db)
            f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {b1.STAFF} 127.0.0.1, MAP {b1.OWNER} 127.0.0.1", "--no-proxy-server"])
            with staging(f.env) as (f.origin, f.owner):
                s = write_source(f, db)
                baseline = b1.snapshot(db)
                assert not db.execute("SELECT FROM d.receipt_mode").fetchall()
                commission(db, s, partial)
                prepare(f, db, s, partial)
                decide(f, db, s, partial)
            f.browser.close()
            assert purchase.current(db, s.task) == s.source and b1.snapshot(db) == baseline
            assert before == purchase.unaffected(db) and not list(f.private.rglob("*.tmp"))
            print("PASS Chromium", f.browser.version, len(before), "tables stable end-to-end;",
                  len(baseline), "including purchase stable across B1; no allocation, stock or FIN")


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in (["complete"], ["partial"]):
        raise SystemExit("Use the isolated C01-12 runner with assertions enabled")
    run(sys.argv[1] == "partial")

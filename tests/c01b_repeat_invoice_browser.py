"""#116: consume a committed #34 result in the unchanged #142 browser journey."""
import os
import sys
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright

from tests import c01b_formal_goods_invoice_browser as gi
from tests import c01b_formal_order_inspection_browser as fo
from tests import c01b_two_inspections_browser as ti
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import STAFF, OWNER, staging

SAMPLES = {"fits": ("20", "6"), "excess": ("21", "6")}


def prior(f):
    """#139 fixture pattern. Both web servers stopped, no review draft yet."""
    from django.db import transaction
    from apps.purchasing.models import PurchaseLine
    from apps.purchasing.services import match_invoice
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    with transaction.atomic():
        a = f.scope["comparison"]["lines"][0]
        line = PurchaseLine.objects.select_related("purchase__supplier").get(pk=a["line"])
        fixture = PurchasingMatchTests()
        fixture.project, fixture.vendor = f.project, line.purchase.supplier
        row = fixture.invoice_line(line, quantity=Decimal(45), item_code=line.item_code,
                                   unit=line.unit, unit_price=line.unit_price)
        assert str(row.invoice_id) != f.ticket["invoice"]
        assert row.invoice.supplier_reference != f.ticket["number"]
        results = match_invoice(f.proposer, row.invoice_id)
        assert [(r.invoice_line_id, r.reason) for r in results] == [(row.pk, "MATCHED")]
        return str(row.pk)


def baseline_after_commit(f, db):
    before = gi.snapshot(db)
    assert db.execute("SELECT count(*) FROM ti.event").fetchone() == (0,)
    key = owner_db(lambda: prior(f))()
    after = gi.snapshot(db)
    delta = {"public.purchasing_"+name: count for name, count in (
        ("supplierinvoice", 1), ("invoiceline", 1), ("matchdecision", 1), ("matchallocation", 2))}
    assert before.keys() == after.keys()
    assert {t for t in before if before[t] != after[t]} == delta.keys()
    assert all(before[t] is None and len(after[t]) == count for t, count in delta.items())
    assert db.execute("SELECT invoice_line_id::text,reason FROM purchasing_matchdecision").fetchall() == [
        (key, "MATCHED")]
    a, b = f.scope["comparison"]["lines"]
    used = dict(db.execute("""SELECT receipt_line_id::text,quantity FROM purchasing_matchallocation
                              WHERE decision_id=%s""", [key]).fetchall())
    assert set(used) == {a["row"], f.second["row"]} and b["row"] not in used
    assert all(q > 0 for q in used.values()) and sum(used.values()) == 45
    print("PASS committed #34 MATCHED", key, "A", {r: str(q) for r, q in used.items()},
          "B zero; only prior invoice, line, decision and two allocations added")
    return after, used


def access(f, db):
    ti.rights(f, db)
    with runtime_connection(f.db, f.env["POSTGRES_USER"], f.env["POSTGRES_PASSWORD"]) as web:
        assert web.execute("""SELECT session_user,current_user,current_setting('transaction_isolation'),
            has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE')""").fetchone() == (
                "ti_web", "ti_web", "read committed", False)
        functions = web.execute("""SELECT oid FROM pg_proc WHERE has_function_privilege(oid,'EXECUTE')
            AND pronamespace IN ('public'::regnamespace,'ti'::regnamespace,'fo'::regnamespace,
                                 'gr'::regnamespace) ORDER BY oid""").fetchall()
        columns = web.execute("""SELECT table_schema,table_name,column_name,privilege_type
            FROM information_schema.column_privileges WHERE grantee=current_user
            ORDER BY 1,2,3,4""").fetchall()
        return functions, columns


def originals(f, page):
    urls = gi.documents(f, page)
    expect(page.locator("#second-ref")).to_have_text(f.second["reference"])
    url = f.origin+page.locator("#second-pdf").get_attribute("href")
    response = page.request.get(url)
    assert f.second["digest"] in url and response.status == 200 and response.body() == f.second_pdf
    for n, (accepted, available) in enumerate((("65", "20"), ("6", "6")), 1):
        expect(page.locator(f"#accepted{n}")).to_have_text(accepted)
        expect(page.locator(f"#available{n}")).to_have_text(available)
        expect(page.locator(f"#sources{n} .source")).to_have_count(3-n)
    return urls+[url]


def audit(f, db, used, statuses):
    events = db.execute("""SELECT id::text,previous::text,invoice::text,actor,status,evidence,items
                           FROM ti.event ORDER BY created_at""").fetchall()
    assert [e[4] for e in events] == statuses
    previous = None
    for ident, parent, invoice, actor, status, proof, items in events:
        assert parent == previous and invoice == f.ticket["invoice"]
        previous = ident
        assert actor == (f.manager.pk if status == "REVIEWED" else f.accountant.pk)
        assert (proof, items) == events[0][5:]
        assert proof["order_id"] == f.order and proof["approval"] == f.approval
        assert proof["number"] == f.ticket["number"] and proof["invoice_digest"] == f.ticket["digest"]
        for n, (item, pin, orig) in enumerate(zip(items, f.scope["comparison"]["lines"],
                                                 f.ticket["original"], strict=True)):
            assert item["purchase_line"] == pin["line"] and item["invoice_line"] == orig["line"]
            assert item["entered_qty"] == item["original_qty"] == orig["quantity"] == SAMPLES[f.label][n]
            assert item["entered_price"] == item["original_price"] == orig["price"] == item["price"]
            assert item["available"] == ("20", "6")[n]
            assert item["valid"] is (n == 1 or f.label == "fits")
            expected = [(f.scope["receipt"], pin["row"], f.scope["pdf_digest"], ("40", "6")[n]),
                        (f.second["receipt"], f.second["row"], f.second["digest"], "25")]
            for src, row in zip(item["sources"], expected[:2-n], strict=True):
                assert (src["receipt_id"], src["receipt_line"], src["digest"], src["accepted"]) == row
                assert src["version"] == 1 and src["coverage"] == "COV-"+row[1]
                assert Decimal(src["used"]) == used.get(row[1], 0)
    return previous


def review(f, db, used):
    page = gi.open_invoice(f, f.accountant, "EMPTY")
    urls = originals(f, page)
    for n, qty in enumerate(SAMPLES[f.label], 1):
        expect(page.locator(f"[name=q{n}]")).to_have_value(qty)
    gi.save(page, note="SYN-REPEAT")
    audit(f, db, used, ["DRAFT"])
    if f.label == "excess":
        director = fo.login(f, f.origin, f.manager)
        expect(director).to_have_url(f.menu)
        gi.invalid(f, page, director, urls, {1})
        expect(page.locator("#problem1")).to_have_text("الكمية تتجاوز المتاح للفوترة")
        audit(f, db, used, ["DRAFT"])
        print("PASS 21/6 exact original, A alone above 20, send 409, manager list/detail/PDFs closed")
        return
    page.locator("#send button").click()
    expect(page).to_have_url(f.menu)
    director = gi.open_invoice(f, f.manager, "SUBMITTED")
    assert originals(f, director) == urls
    stages = ["DRAFT", "SUBMITTED"]
    expect(director.locator("#version")).to_have_text(audit(f, db, used, stages))
    action = gi.values(director, "decision", "review")
    # Hold only the existing fence, changing no data. Observe the actual browser wait.
    with db.transaction():
        db.execute("SELECT singleton FROM ti.anchor FOR UPDATE")
        director.evaluate("() => setTimeout(() => document.querySelector('button[value=review]').click(), 0)")
        fo.blocked(db, "ti_web", db.info.backend_pid)
    fo.status(director, "REVIEWED")
    assert fo.post(director, f.detail, action) == 302
    audit(f, db, used, stages+["REVIEWED"])
    print("PASS 20/6 exact original, observed lock wait, one nonfinancial REVIEWED including replay")


def run():
    if not __debug__ or len(sys.argv) != 2 or sys.argv[1] not in SAMPLES:
        raise SystemExit("Use the isolated runner with assertions enabled")
    django.setup()
    with TemporaryDirectory() as folder, sync_playwright() as driver:
        f = SimpleNamespace(order=str(uuid4()), pdf=Path(folder)/"receipt.pdf", private=Path(folder)/"private",
                            label=sys.argv[1])
        f.private.mkdir(mode=0o700)
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        gi.fixture(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            print(f.label, f.db["NAME"], db.execute("SHOW server_version").fetchone(), "Chromium", f.browser.version)
            # Extend only the PDF generator's input in this process, before any server starts.
            with patch.dict(ti.ORIGINALS, {f.label: SAMPLES[f.label]}):
                ti.install(f, db)
            rights = access(f, db)
            ti.first(f, db)
            with staging(f.env) as (f.origin, _), staging(f.reader) as (f.gr, _):
                f.detail = f.origin+ti.MENU+f.scope["project"]+"/"+f.ticket["invoice"]+"/"
                ti.second(f, db)
                ti.read_both(f)
            for context in f.browser.contexts:
                context.close()
            sql = "SELECT * FROM ti.inspection CROSS JOIN ti.original CROSS JOIN ti.anchor"
            fixed = db.execute(sql).fetchall()
            assert len(fixed) == 1
            baseline, used = baseline_after_commit(f, db)
            assert access(f, db) == rights
            with staging(f.env) as (f.origin, _):
                f.menu = f.origin+ti.MENU
                f.detail = f.menu+f.scope["project"]+"/"+f.ticket["invoice"]+"/"
                review(f, db, used)
            assert db.execute(sql).fetchall() == fixed
            assert gi.snapshot(db) == baseline and access(f, db) == rights
            assert not list(f.private.rglob("*.tmp"))
            print("PASS receipt SHA256", f.scope["pdf_digest"], f.second["digest"])
            print("PASS", f.label, "unchanged", len(baseline), "tables, both allocations, originals,",
                  "ti_web READ COMMITTED without match EXECUTE; invoice SHA256", f.ticket["digest"])
        f.browser.close()


if __name__ == "__main__":
    run()

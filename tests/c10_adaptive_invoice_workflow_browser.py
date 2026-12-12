"""C10-02. Independent PG clusters, one synthetic supplier PDF and the #158 source journey."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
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
from tests import c01_invoice_from_written_receipts_browser as native
from tests import c01_ordinary_procurement_browser as purchase
from tests import c01b_formal_order_inspection_browser as fo
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import staging


def assign(db, s, name, actions, channel="direct"):
    for action in actions.split():
        db.execute("INSERT INTO d.assignment(task,actor,action,channel) VALUES (%s,%s,%s,%s)",
                   [s.task, s.users[name].pk, action, channel])


def toggle(db, s, name, action, active, channel="direct"):
    assert db.execute("""UPDATE d.assignment SET active=%s
        WHERE task=%s AND actor=%s AND action=%s AND channel=%s""",
        [active, s.task, s.users[name].pk, action, channel]).rowcount == 1


def matrix_snapshot(db):
    return (
        db.execute("""SELECT oid,proacl FROM pg_proc WHERE pronamespace='public'::regnamespace
                       AND proname LIKE 'perm_matrix_%' ORDER BY oid""").fetchall(),
        db.execute("SELECT * FROM access_control_permissionmatrixaudit ORDER BY id").fetchall(),
        db.execute("SELECT * FROM auth_user_user_permissions ORDER BY id").fetchall(),
    )


def records(db):
    return b1.durable(db) | {
        "workflow": db.execute("SELECT * FROM d.workflow").fetchall(),
        "bundle": db.execute("SELECT * FROM d.bundle ORDER BY final_event").fetchall(),
    }


def existing(f, db, s, distributed):
    s.author = "accountant"
    s.sender = "issue" if distributed else s.author
    with db.transaction():
        db.execute("INSERT INTO d.receipt_mode(task) VALUES (%s)", [s.task])
        assign(db, s, s.author, "read create prepare")
        assign(db, s, "manager", "read original review return")
        assign(db, s, s.sender, "read send" if distributed else "send")
        assign(db, s, s.sender, "send", "team")
    page = b1.visit(f, s, s.author)
    native.verify_page(page, s)
    s.ref = "INV-C10-02"
    original = Path(os.environ["C10_PDF"])
    if not distributed:
        original.write_bytes(b1.pdf(f, s.ref+" / PO-12 / REC-FORMAL-1 40 EA x 120 / REC-FORMAL-2 60 EA x 120 EGP"))
    s.pdf = original.read_bytes()
    form = page.locator("#create")
    expect(page.locator("#combine")).to_have_count(0)
    form.locator("[name=reference]").fill(s.ref)
    b1.attach(form, s.pdf)
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    native.verify_page(page, s)
    s.initial, = b1.events(db, s)
    assert s.initial[6] == sha256(s.pdf).hexdigest()
    old_save = b1.form_data(page.locator("#prepare"))
    s.version, = db.execute("INSERT INTO d.workflow(invoice,manager) VALUES (%s,%s) RETURNING version",
                            [s.invoice, s.users["manager"].pk]).fetchone()
    assert fo.post(page, page.url, old_save) == 409
    assert b1.events(db, s) == [s.initial]
    s.url = f.origin+s.path+"invoice/"+s.invoice+"/"
    s.preview = "/employees/permissions/?workflow="+s.task+"&invoice="+s.invoice
    s.chosen = f"&prepare={s.users[s.author].pk}&send={s.users[s.sender].pk}&review={s.users['manager'].pk}"
    print("PASS existing #158 DRAFT", s.invoice, "workflow", s.version, "original", s.initial[6])


def preview(f, db, s, distributed):
    page = fo.login(f, f.origin, s.users["manager"])
    path = f.origin+s.preview
    assert page.request.get(path.replace(s.task, str(uuid4()))).status == 404
    assert page.request.get(path.replace(s.invoice, str(uuid4()))).status == 404
    assert fo.login(f, f.origin, s.users[s.author]).request.get(path).status == 404
    assert page.request.get(f.owner+s.preview).status == 404

    toggle(db, s, "manager", "review", False)
    assert page.request.get(path).status == 404
    toggle(db, s, "manager", "review", True)

    def check(ready, message, note=False):
        before = records(db)
        response = page.goto(path+s.chosen+("&note=1" if note else ""))
        assert response.status == 200 and "no-store" in response.headers["cache-control"]
        expect(page.locator("#current")).to_be_visible()
        expect(page.locator("#preview-plan")).to_be_visible()
        expect(page.locator("form[method=post],#id_subject,#invoice-pdf")).to_have_count(0)
        expect(page.locator("#plan-status")).to_have_attribute("data-ready", str(ready).lower())
        expect(page.locator("body")).to_contain_text(message)
        if ready:
            expect(page.locator("#proposal")).to_contain_text(message)
            assert ("تذكير داخلي" in page.locator("#proposal").inner_text()) == note
        assert s.ref not in page.content() and s.initial[6] not in page.content()
        assert records(db) == before

    if distributed:
        check(False, "حق الأصل ناقص")
        missing = b1.visit(f, s, s.sender, visible=False)
        with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as web:
            assert web.execute("SELECT d.invoice(%s,%s,%s)",
                               [s.task, s.users[s.sender].pk, s.invoice]).fetchone() == (None,)
            fingerprint = web.execute("SELECT d.invoice(%s,%s,%s)->>'fingerprint'",
                                      [s.task, s.users[s.author].pk, s.invoice]).fetchone()[0]
            try:
                with web.transaction():
                    web.execute("SELECT d.act(%s,%s,%s,'send',%s,%s,%s,NULL,NULL,NULL,NULL)",
                                [s.task, s.users[s.sender].pk, s.invoice, uuid4(), s.initial[0], fingerprint])
            except errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("Send without original must fail authorization")
        assert s.ref not in missing.content() and b1.events(db, s) == [s.initial]
        assign(db, s, s.sender, "original")
        print("PASS missing original hidden by B1, GET explains gap; separate fixture adds original to same sender")
    combined = "تسليم إلى المرسل" if distributed else "حفظ وإرسال"
    check(True, combined)
    expect(page.locator('#current [data-step="send"] [data-actor]')).to_have_count(1)
    current = page.locator("#current").inner_text()
    check(True, combined, True)
    assert current == page.locator("#current").inner_text()
    toggle(db, s, s.sender, "send", False)
    check(True, combined)
    toggle(db, s, s.sender, "send", False, "team")
    check(False, "لا يوجد شخص مؤهل")
    toggle(db, s, s.sender, "send", True, "team")
    check(True, combined)
    print("PASS manager-only GET current/proposal, optional note, alternate channel and last source; no writes")


def mismatch(f, db, s, distributed):
    page = b1.visit(f, s, s.author)
    expect(page.locator("#combine")).to_have_count(int(not distributed))
    expect(page.locator("#send")).to_have_count(0)
    page.locator("[name=q1]").fill("39")
    page.locator("[name=q2]").fill("61")
    if not distributed:
        before = records(db)
        data = b1.form_data(page.locator("#prepare"))
        assert data["action"] == "prepare_send"
        assert fo.post(page, page.url, data) == 409 and records(db) == before
        print("PASS 39+61 composite rejected without partial draft")
    page.locator("#save-draft").click()
    expect(page.locator(".value-diff")).to_have_text(["-120", "+120"])
    for total in ("#original-total", "#entered-total"):
        expect(page.locator(total)).to_have_text("12000")
    assert [x[3:5] for x in native.saved_items(db, s)] == [(40, 39), (60, 61)]
    native.blocked(f, db, s, page)
    plan = fo.login(f, f.origin, s.users["manager"])
    plan.goto(f.origin+s.preview+s.chosen)
    expect(plan.locator('#current [data-step="send"] td').last).to_have_text("غير متاحة الآن")
    assert s.ref not in plan.content()
    expect(b1.visit(f, s, s.sender).locator("#send")).to_have_count(0)
    print("PASS explicit draft 39+61 total 12000, no send or manager visibility")
    page.locator("[name=q1]").fill("40")
    page.locator("[name=q2]").fill("60")
    return page


def compound(f, db, s, page):
    before = records(db)
    data = b1.form_data(page.locator("#prepare"))
    assert data["action"] == "prepare_send"
    # Synthetic failure at the second event. Sequence state survives the rollback.
    db.execute("""CREATE SEQUENCE d.c10_seen;
        CREATE FUNCTION d.c10_fault() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF EXISTS(SELECT FROM d.event prior WHERE prior.id=NEW.previous
                    AND prior.invoice=NEW.invoice AND prior.status='DRAFT' AND prior.revision=NEW.revision
                    AND pg_xact_status(prior.xmin::text::xid8)='in progress')
          THEN PERFORM nextval('d.c10_seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION d.c10_fault() FROM PUBLIC;
        CREATE TRIGGER c10_fault BEFORE INSERT ON d.event FOR EACH ROW
          WHEN (NEW.status='SUBMITTED') EXECUTE FUNCTION d.c10_fault()""")
    assert fo.post(page, s.url, data) == 409
    assert db.execute("SELECT is_called FROM d.c10_seen").fetchone() == (True,)
    db.execute("DROP TRIGGER c10_fault ON d.event; DROP FUNCTION d.c10_fault(); DROP SEQUENCE d.c10_seen")
    assert records(db) == before
    print("PASS observed fresh prepare before injected submission failure; full rollback")
    with db.transaction():
        toggle(db, s, s.sender, "send", False, "team")
        b1.pending(page, "#prepare")
        fo.blocked(db, "d_web", db.info.backend_pid)
    assert page.evaluate("window.outcome")[0] == 404
    toggle(db, s, s.sender, "send", True, "team")
    assert records(db) == before
    print("PASS withdrawal wins authorization lock; no preparation or submission")

    # Hold the task only. d.fence takes the shared authorization anchor first.
    # The assignment change must then wait on the actual HTTP writer.
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as operator, ThreadPoolExecutor(1) as pool:
        operator.autocommit = True
        with db.transaction():
            db.execute("SELECT id FROM d.task WHERE id=%s FOR UPDATE", [s.task])
            b1.pending(page, "#prepare")
            writer = fo.blocked(db, "d_web", db.info.backend_pid)
            future = pool.submit(toggle, operator, s, s.sender, "send", False, "team")
            assert fo.blocked(db, f.db["USER"], writer) == operator.info.backend_pid
        future.result(timeout=10)
    assert page.evaluate("window.outcome") == [200, ""]
    events = b1.events(db, s)
    assert [e[1] for e in events] == ["DRAFT", "DRAFT", "DRAFT", "SUBMITTED"]
    print("PASS compound", events[-2][0], "->", events[-1][0], "actor", events[-1][2])
    assert events[-1][3] == events[-2][3] and events[-1][4] == events[-2][0]
    assert db.execute("""SELECT b.final_event::text,p.xmin=e.xmin FROM d.bundle b JOIN d.event e ON e.id=b.final_event
                         JOIN d.event p ON p.id=e.previous WHERE b.invoice=%s""", [s.invoice]).fetchall() == [(events[-1][0], True)]
    assert fo.post(page, s.url, data) == 404
    toggle(db, s, s.sender, "send", True, "team")
    saved = records(db)
    assert fo.post(page, s.url, data) == 302
    assert fo.post(page, s.url, data | {"q1": "38"}) == 409
    assert records(db) == saved
    for action, channel in (("read", "direct"), ("prepare", "direct"), ("original", "p11")):
        toggle(db, s, s.author, action, False, channel)
        assert fo.post(page, s.url, data) == 404
        toggle(db, s, s.author, action, True, channel)
        assert records(db) == saved
    print("PASS command wins lock, prepare+send same transaction; final replay, mismatch and revocations checked")
    return page, data


def separate(f, db, s, page):
    page.locator("#save-draft").click()
    expect(page.locator(".value-diff")).to_have_text(["0", "0"])
    expect(page.locator("#combine,#send")).to_have_count(0)
    before = b1.events(db, s)
    assert [e[1] for e in before] == ["DRAFT"]*3
    # Two eligible senders, neither can change any invoice field.
    assign(db, s, "buy", "read original send")
    plan = fo.login(f, f.origin, s.users["manager"])
    plan.goto(f.origin+s.preview+s.chosen)
    saved = records(db)
    current = plan.locator("#current").inner_text()
    step = plan.locator('#preview-plan [name="send"]')
    step.select_option(str(s.users["buy"].pk))
    plan.locator("#preview-plan button").click()
    expect(step).to_have_value(str(s.users["buy"].pk))
    expect(plan.locator("#plan-status")).to_have_attribute("data-ready", "true")
    assert current == plan.locator("#current").inner_text()
    step.select_option("")
    plan.locator("#preview-plan button").click()
    expect(plan.locator("#plan-status")).to_have_attribute("data-ready", "false")
    assert records(db) == saved
    print("PASS alternate sender proposal and required-step omission changed no assignment, workflow or event")
    senders = [b1.visit(f, s, name) for name in (s.sender, "buy")]
    for sender in senders:
        native.verify_page(sender, s)
        expect(sender.locator("#prepare,#combine")).to_have_count(0)
        expect(sender.locator("#send")).to_have_count(1)
        expect(sender.locator(".entered-net")).to_have_text(["4800", "7200"])
    requests = [b1.form_data(sender.locator("#send")) for sender in senders]
    index = b1.race(db, senders, "#send")
    winner = senders[index]
    after = b1.events(db, s)
    assert after[:-1] == before and after[-1][1:4] == (
        "SUBMITTED", s.users[(s.sender, "buy")[index]].pk, before[-1][3])
    assert not records(db)["bundle"]
    assert fo.post(winner, s.url, requests[index]) == 302 and b1.events(db, s) == after
    print("PASS handoff without re-entry, two eligible senders waiting, one submission, 409 loser, exact replay")
    return return_without_original(f, db, s, winner, requests[index], (s.sender, "buy")[index])


def return_without_original(f, db, s, sender, request, name):
    manager = b1.visit(f, s, "manager")
    submitted = b1.events(db, s)
    current = submitted[-1]
    review = b1.form_data(manager.locator("#review"))
    links = manager.locator("#invoice-pdf,.source-pdf").evaluate_all("links => links.map(a => a.href)")
    assert len(links) == 4
    assert manager.request.get(f.origin+s.preview).status == 200
    toggle(db, s, name, "original", False)
    toggle(db, s, "manager", "original", False)
    saved = records(db)
    assert sender.request.get(s.url).status == 404
    assert fo.post(sender, s.url, request) == 404
    manager.reload()
    fo.status(manager, "SUBMITTED")
    expect(manager.locator("#version")).to_have_text(current[0])
    expect(manager.locator("form")).to_have_count(1)
    expect(manager.locator("#invoice-pdf,.source-pdf,#review,a[href*='?workflow=']")).to_have_count(0)
    for url in [*links, f.origin+s.preview]:
        assert manager.request.get(url).status == 404
    assert fo.post(manager, s.url, review) == 404
    assert records(db) == saved
    manager.locator("#return input[name=reason]").fill("SYN-RETURN")
    decision = b1.form_data(manager.locator("#return"))
    manager.locator("#return button").click()
    expect(manager).to_have_url(f.origin+s.base)
    events = b1.events(db, s)
    assert events[:-1] == submitted
    assert events[-1][1:] == ("RETURNED", s.users["manager"].pk, current[3], current[0],
                              current[5], current[6], "SYN-RETURN")
    saved = records(db)
    assert manager.request.get(s.url).status == 404
    assert fo.post(manager, s.url, decision) == 404 and records(db) == saved
    print("PASS after submission without original: sender hidden, manager files/preview/review denied, "
          "one exact return, replay denied")
    toggle(db, s, name, "original", True)
    toggle(db, s, "manager", "original", True)
    author = b1.visit(f, s, s.author)
    fo.status(author, "RETURNED")
    author.locator("#save-draft").click()
    fo.status(author, "DRAFT")
    sender.goto(s.url)
    resend = b1.form_data(sender.locator("#send"))
    sender.locator("#send button").click()
    expect(sender).to_have_url(f.origin+s.base)
    assert fo.post(manager, s.url, decision) == 409
    return sender, resend


def decide(f, db, s, sender, request):
    manager = b1.visit(f, s, "manager")
    native.verify_page(manager, s)
    expect(manager.locator("#workflow-version")).to_have_text(str(s.version))
    expect(manager.locator(".entered-net")).to_have_text(["4800", "7200"])
    expect(manager.locator("#return")).to_have_count(1)
    expect(manager.locator("#prepare,#send,#combine")).to_have_count(0)
    for actor in (sender, b1.visit(f, s, s.author)):
        actor.reload()
        expect(actor.locator("#return,#review")).to_have_count(0)
    action = b1.form_data(manager.locator("#review"))
    manager.locator("#review button").click()
    fo.status(manager, "REVIEWED")
    native.verify_page(manager, s)
    saved = records(db)
    assert fo.post(manager, manager.url, action) == 302
    assert fo.post(sender, s.url, request) == 409
    assert records(db) == saved
    events = b1.events(db, s)
    assert events[0] == s.initial
    correction = ["SUBMITTED", "RETURNED", "DRAFT"] if s.sender != s.author else []
    assert [e[1] for e in events] == ["DRAFT"]*3 + correction + ["SUBMITTED", "REVIEWED"]
    assert events[-1][2:4] == (s.users["manager"].pk, events[-2][3])
    assert all(e[6] == s.initial[6] and e[5]["rows"] == s.source["rows"] for e in events)
    assert db.execute("SELECT id::text, body FROM d.draft").fetchall() == [(s.invoice, s.pdf)]
    assert db.execute("SELECT version FROM d.workflow").fetchall() == [(s.version,)]
    print("PASS same initial event, file and route, one nonfinancial review, late replay refused", events[-1][0])


def run(distributed):
    django.setup()
    from django.db import connection
    from apps.projects.models import Project
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder))
        purchase.setup(f)
        reviewer = PurchasingMatchTests.employee("lab10-reviewer", Project.objects.get(pk=f.project), "MANAGER")
        reviewer.set_password(f.password)
        reviewer.save(update_fields=["password"])
        f.people["manager"] = reviewer
        connection.close()
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
            db.autocommit = True
            matrix = matrix_snapshot(db)
            assert matrix[0]
            purchase.install(f, db)
            before = purchase.unaffected(db)
            f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {b1.STAFF} 127.0.0.1, MAP {b1.OWNER} 127.0.0.1", "--no-proxy-server"])
            with staging(f.env | {"ERP_ADAPTIVE_INVOICE": "1"}) as (f.origin, f.owner):
                s = native.write_source(f, db)
                baseline = b1.snapshot(db)
                existing(f, db, s, distributed)
                if not distributed:
                    with staging(f.env) as (off, _):
                        admin = fo.login(f, off, s.users["manager"])
                        assert admin.request.get(off+s.preview).status == 404
                        user = fo.login(f, off, s.users[s.author])
                        user.goto(off+s.url.removeprefix(f.origin))
                        fo.status(user, "DRAFT")
                        expect(user.locator("#combine")).to_have_count(0)
                        print("PASS flag off: no preview or composite button on the same draft")
                preview(f, db, s, distributed)
                author = mismatch(f, db, s, distributed)
                send = separate if distributed else compound
                decide(f, db, s, *send(f, db, s, author))
            f.browser.close()
            assert matrix == matrix_snapshot(db)
            print("PASS #33 public function ACLs, grants and matrix audit unchanged")
            assert purchase.current(db, s.task) == s.source and b1.snapshot(db) == baseline
            assert before == purchase.unaffected(db) and not list(f.private.rglob("*.tmp"))
            print("PASS Chromium", f.browser.version, len(before), "tables unchanged end-to-end;",
                  len(baseline), "across B1 including procurement; no allocations, stock or FIN")


if __name__ == "__main__":
    if not __debug__ or sys.argv[1:] not in (["combined"], ["distributed"]):
        raise SystemExit("Use the isolated C10-02 runner with assertions enabled")
    run(sys.argv[1] == "distributed")

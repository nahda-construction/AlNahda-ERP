"""Synthetic native identities first. A and B1 are created only through the staff UI."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import errors, sql

from tests import c01b_formal_order_inspection_browser as fo
from tests.c01_ordinary_invoice_staging_browser import snapshot
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging


def setup(f):
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from apps.projects.models import Party, Project, WorkNode
    from apps.purchasing import models as p
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    f.db = settings.DATABASES["default"]
    assert re.fullmatch("erp_durable_[a-f0-9]{12}", f.db["NAME"]) and f.db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, name, owner, host, port, version, tables = c.fetchone()
        assert (name, owner, host, port, version//10000, tables) == (f.db["NAME"], f.db["USER"], "127.0.0.1", 5432, 18, 0)
        print("Fresh PG", version, name, oid)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    supplier = Party.objects.create(code="SYN-D", identity_kind="EXTERNAL", name="Synthetic D")
    f.samples, f.password = {}, token_hex(24)
    labels = ("formal",) if f.exhausted else ("formal", "direct", "service", "rejected")
    for label in labels:
        code = "B" if label == "service" else "A"
        project = Project.objects.get(code="DEMO-"+code)
        node = WorkNode.objects.get(project=project, code=code+"-ITEM")
        doc = p.PurchaseEvidence.objects.create(project=project, supplier=supplier, identity="SYN-"+label,
            route="FORMAL" if label == "formal" else "DIRECT", currency="EGP", document_reference="BUY-"+label)
        lines = [p.PurchaseLine.objects.create(purchase=doc, work_node=node, number=n, item_code="SYN-"+str(n),
            kind="SERVICE" if label == "service" else "GOODS", quantity=100, unit_price=price, unit="EA")
            for n, price in enumerate((15, 10), 1)]
        sample = f.samples[label] = SimpleNamespace(task=str(uuid4()), project=str(project.pk), label=label,
            purchase=str(doc.pk), receipts=[], users={}, files={}, base=f"/employees/projects/{project.pk}/")
        sample.path = sample.base+"evidence/"+sample.task+"/"
        for i in range(2 if label == "formal" else 1):
            receipt = p.ReceiptEvidence.objects.create(purchase=doc, document_reference=f"REC-{label}-{i}")
            sample.receipts.append(str(receipt.pk))
            for line in lines[:1 if i else 2]:
                qty = 42+i if label == "formal" and line.number == 1 else 40
                if label == "rejected" and line.number == 2:
                    qty = 0
                p.ReceiptLine.objects.create(receipt=receipt, purchase_line=line, unit=line.unit,
                    coverage_reference="COV-"+uuid4().hex, received=qty+5, accepted=qty, rejected=3)
        for who in ("buyer", "authority", "inspector", "acceptor", "author", "manager", "sender", "peer"):
            manager = who in ("authority", "manager", "peer") or (who in ("author","sender") and label == "formal")
            if label != "formal" and who in ("peer", "sender"):
                continue
            user = PurchasingMatchTests.employee(label+"-"+who, project, "MANAGER" if manager else "VIEWER")
            user.set_password(f.password)
            user.save(update_fields=["password"])
            sample.users[who] = user
    f.prior_operator = PurchasingMatchTests.employee("prior-only", Project.objects.get(code="DEMO-A"))
    connection.close()
    f.scope = dict(database=name, oid=oid, role="d_web", nonce=str(uuid4()))


def prior(f, db):
    """Like #146. Dedicated setup actor, before installing d or starting any server."""
    from decimal import Decimal
    from django.db import connection
    from apps.purchasing.models import PurchaseLine
    from apps.purchasing.services import match_invoice
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    before = snapshot(db)
    s = f.samples["formal"]
    line = PurchaseLine.objects.get(purchase_id=s.purchase, number=1)
    fixture = PurchasingMatchTests()
    fixture.project, fixture.vendor = line.purchase.project, line.purchase.supplier
    prior_quantity = 85 if f.exhausted else 45
    row = fixture.invoice_line(line, quantity=Decimal(prior_quantity), item_code=line.item_code,
                               unit=line.unit, unit_price=line.unit_price)
    result = match_invoice(f.prior_operator, row.invoice_id)
    assert [(r.invoice_line_id, r.reason) for r in result] == [(row.pk, "MATCHED")]
    connection.close()
    after = snapshot(db)
    delta = {"public.purchasing_"+key: count for key, count in (
        ("supplierinvoice", 1), ("invoiceline", 1), ("matchdecision", 1), ("matchallocation", 2))}
    assert {t for t in after if before[t] != after[t]} == delta.keys()
    assert all(not before[t] and len(after[t]) == count for t, count in delta.items())
    s.used = db.execute("""SELECT m.receipt_line_id::text, m.id::text, m.decision_id::text, m.quantity
        FROM purchasing_matchallocation m JOIN purchasing_receiptline r ON r.id=m.receipt_line_id
        WHERE m.decision_id=%s AND r.purchase_line_id=%s""", [row.pk,line.pk]).fetchall()
    assert len(s.used)==2 and sum(q for _,_,_,q in s.used)==prior_quantity
    print("PASS before A/B1 committed #34", row.pk, "MATCHED", s.used)
    return after


def commission(f, db):
    secret = token_hex(24)
    with db.transaction():
        db.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(sql.Identifier(f.db["NAME"])))
        db.execute(sql.SQL("CREATE ROLE d_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        db.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups,projects_project,
            access_control_projectaccess,test_transactions_testtransaction TO d_web;
            GRANT UPDATE(last_login,password) ON auth_user TO d_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO d_web""")
        db.execute(Path("tests/fixtures/c01_durable_source_invoice.sql").read_text())
        db.execute("INSERT INTO d.anchor(binding,expires) VALUES (%s,clock_timestamp()+interval '1 hour')",
                   [json.dumps(f.scope)])
        for s in f.samples.values():
            db.execute("INSERT INTO d.task VALUES(%s,%s,%s,%s)",
                       [s.task, s.project, s.purchase, s.users["buyer"].pk])
            suffix = "_service" if s.label == "service" else ""
            grants = dict(buyer="source_read original record", authority="source_read original approve",
                          inspector="source_read original inspect"+suffix,
                          acceptor="source_read original describe suspend accept"+suffix,
                          author="read original create prepare send", manager="read original return review")
            if s.label != "formal":
                grants["authority"] = "source_read original issue"
            if s.label == "formal":
                grants.update(author="read original create prepare review return", sender="read original send review return",
                              peer="read original prepare review return")
            for who, rights in grants.items():
                for permission in rights.split():
                    for channel in (["direct", "team"] if who == "manager" and s.label == "formal" else ["direct"]):
                        db.execute("INSERT INTO d.assignment(task,actor,action,channel) VALUES(%s,%s,%s,%s)",
                                   [s.task, s.users[who].pk, permission, channel])
    f.env = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                 ERP_STAGING_OWNER_HOST=OWNER, ERP_PRIVATE_ROOT=str(f.private), ERP_DURABLE_INVOICE="1",
                 GUNICORN_CMD_ARGS="--workers=3", POSTGRES_USER="d_web",
                 POSTGRES_PASSWORD=secret,
                 ERP_DURABLE_SCOPE=signing.dumps(f.scope, salt="durable.c01.v1"))
    with runtime_connection(f.db, "d_web", secret) as web:
        assert web.execute("""SELECT d.ready(%s),d.ready(%s),has_schema_privilege('d','CREATE'),
            has_database_privilege(current_database(),'TEMP,CREATE'),
            has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE'),
            has_function_privilege('d.facts(uuid)','EXECUTE'),
            has_function_privilege('public','d.invoice(uuid,integer,uuid)','EXECUTE')""",
            [json.dumps(f.scope), json.dumps(f.scope | {"oid": f.scope["oid"]+1})]).fetchone() == (
                True, False, False, False, False, False, False)
        assert not web.execute("""SELECT relname FROM pg_class WHERE relkind='r' AND
            (relnamespace='d'::regnamespace OR relname ~ '^(purchasing_|accounting_|inventory_|costing_|treasury_|access_control_)')
            AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
    print("PASS attested non-owner role, wrong OID denied, no direct writes, self-grants or match")


def visit(f, s, actor, screen="invoice", visible=True):
    page = fo.login(f, f.origin, s.users[actor])
    expect(page).to_have_url(f.origin+"/employees/projects/")
    page.locator(f'a[href="{s.base}"]').click()
    if screen == "invoice" and hasattr(s, "invoice"):
        screen += "/" + s.invoice
    link = page.locator(f'a[href="{s.path}{screen}/"]')
    expect(link).to_have_count(int(visible))
    if visible:
        link.click()
        expect(page).to_have_url(f.origin+s.path+screen+"/")
    else:
        assert page.request.get(f.origin+s.path+screen+"/").status == 404
    return page


def form_data(form):
    return form.evaluate("f=>Object.fromEntries([...new FormData(f,f.querySelector('button'))].filter(([k,v])=>typeof v==='string'))")


def pdf(f, text):
    printer = f.browser.new_page()
    printer.set_content("<h1>Synthetic C01</h1><p>"+text+"</p>")
    body = printer.pdf()
    printer.close()
    return body


def attach(form, body):
    form.locator("[name=pdf]").set_input_files(dict(name="synthetic.pdf", mimeType="application/pdf", buffer=body))


def command(page, selector, note, body=None):
    form = page.locator(selector)
    form.locator("[name=note]").fill(note)
    if body:
        attach(form, body)
    form.locator("button").click()
    expect(page.locator("#eligibility")).to_be_visible()


def read_file(page, link, body):
    url = link.get_attribute("href")
    assert sha256(body).hexdigest() in url
    response = page.request.get(page.url.split("/employees/")[0]+url)
    assert response.status == 200 and response.body() == body and "no-store" in response.headers["cache-control"]
    return url


def facts(db, s):
    return db.execute("SELECT d.facts(%s)", [s.task]).fetchone()[0]


def source(f, db, s):
    buyer = visit(f, s, "buyer", "source")
    manager = visit(f, s, "authority", "source")
    if s.label != "formal":
        assert facts(db, s)["blocker"] == "PRIOR_PERMIT"
        expect(buyer.locator("#record,#issue")).to_have_count(0)
        visit(f, s, "author", visible=False)
        s.files["permit"] = pdf(f, "Prior authorization "+s.purchase+" A 100 x 15 B 100 x 10 EGP")
        with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as web:
            actor = s.users["buyer"].pk
            state = web.execute("SELECT d.source(%s,%s)", [s.task,actor]).fetchone()[0]
            try:
                with web.transaction():
                    web.execute("SELECT d.record(%s,%s,'record',NULL,%s,%s,%s,%s)",
                                [s.task,actor,s.purchase,"SYN-BUYER",s.files["permit"],state["seen"]])
            except errors.CheckViolation:
                pass
            else:
                raise AssertionError("Buyer cannot record without a prior authorization")
        command(manager, "#issue", "SYN-PERMIT-"+s.label, s.files["permit"])
        buyer.reload()
        read_file(buyer, buyer.locator("#permit-pdf"), s.files["permit"])
        assert not facts(db, s)["eligible"]
    s.files["order"] = pdf(f, s.label+" "+s.purchase+" A 100 EA x 15 / B 100 EA x 10")
    if s.label != "formal":
        data = form_data(buyer.locator("#record")) | {"note": "SYN-BUYER"}
        assert fo.post(buyer, buyer.url, data, s.files["permit"]) == 409
    command(buyer, "#record", "SYN-BUYER-"+s.label, s.files["order"])
    manager.reload()
    read_file(manager, manager.locator("#order-pdf"), s.files["order"])
    if s.label == "formal":
        assert facts(db, s)["blocker"] == "AUTHORITY"
        visit(f, s, "author", visible=False)
        command(manager, "#approve", "SYN-AUTH-"+s.label)
    else:
        assert db.execute("""SELECT p.id::text,p.digest FROM d.permit p
            JOIN d.order_record o ON p.id=o.permit JOIN d.authority a ON o.id=a.submission
            WHERE p.task=%s AND p.issued_at<o.recorded_at AND p.issuer<>o.actor AND p.version=1
              AND p.basis=o.basis AND p.basis=d.order_basis(p.task) AND a.actor=p.issuer
              AND p.id=a.id AND p.issuer=%s AND p.issued_at=a.decided_at AND p.digest<>o.digest""",
            [s.task, s.users["authority"].pk]).fetchone() == (
                facts(db,s)["permit_id"],sha256(s.files["permit"]).hexdigest())
        print("PASS independent prior permit", s.label, facts(db,s)["permit_id"])
    assert facts(db, s)["authority"]
    inspector = visit(f, s, "inspector", "source")
    suffix = "_service" if s.label == "service" else ""
    for receipt in s.receipts:
        rows = [r for line in facts(db, s)["rows"] for r in line["receipts"] if r["receipt"] == receipt]
        body = s.files[receipt] = pdf(f, receipt+" "+str([(r["received"],r["accepted"],r["rejected"]) for r in rows]))
        command(inspector, f'[data-receipt="{receipt}"] .inspect'+suffix, "SYN-R", body)
    assert facts(db, s)["blocker"] == "NOT_ACCEPTED"
    acceptor = visit(f, s, "acceptor", "source")
    for receipt in s.receipts:
        selector = f'[data-receipt="{receipt}"]'
        read_file(acceptor, acceptor.locator(selector+" .receipt-pdf"), s.files[receipt])
        command(acceptor, selector+" .accept"+suffix, "R1")
    current = facts(db, s)
    assert all(r["status"] == "ACCEPTED" and r["number"] == 1 for r in current["receipts"])
    assert current["eligible"] == (s.label != "rejected")
    if not current["eligible"]:
        assert current["blocker"] == "UNACCEPTED"
        visit(f, s, "author", visible=False)
    else:
        assert [row["available"] for row in current["rows"]] == ["0" if f.exhausted else "40", "40"]
    print("PASS A", s.label, current["authority"], "R1", len(s.receipts), current["blocker"] or "eligible")


def events(db, s):
    return db.execute("""SELECT e.id::text,e.status,e.actor,e.revision,e.previous::text,e.facts,e.digest,e.reason
                         FROM d.event e WHERE invoice=%s ORDER BY created_at""", [getattr(s,"invoice",None)]).fetchall()


def pending(page, selector):
    page.evaluate("""selector => {
        const form = document.querySelector(selector);
        const data = new FormData(form, form.querySelector('button'));
        window.outcome = fetch(location.href, {method:'POST', body:data})
           .then(async r => [r.status, r.ok ? '' : await r.text()]);
    }""", selector)


def two_waiters(db):
    until = monotonic()+8
    while monotonic() < until:
        db.execute("SELECT pg_stat_clear_snapshot()")
        if db.execute("""SELECT count(*) FROM pg_stat_activity WHERE usename='d_web'
            AND wait_event_type='Lock'""").fetchone() == (2,):
            break
        sleep(.04)
    else:
        raise AssertionError("Both requests must reach the lock")


def race(db, pages, selector):
    with db.transaction():
        db.execute("SELECT singleton FROM access_control_authorization_anchor WHERE singleton FOR UPDATE")
        for page in pages:
            pending(page, selector)
        two_waiters(db)
    outcomes = [p.evaluate("window.outcome") for p in pages]
    assert sorted(outcomes) == [[200, ""], [409, "تعذر حفظ الطلب. راجع المرجع والنسخة الحالية."]], outcomes
    return outcomes.index([200, ""])


def fill(f, s, page, reference):
    s.ref = reference.strip(" ")
    s.invoice_pdf = pdf(f, s.ref+" / "+s.purchase+" / A 40 x 15, B 40 x 10 / 1000 EGP")
    form = page.locator("#create")
    form.locator("[name=reference]").fill(reference)
    attach(form, s.invoice_pdf)
    expect(page.locator(".available")).to_have_text(["40", "40"])
    return form


def originals(s, page):
    invoice_url = read_file(page, page.locator("#invoice-pdf"), s.invoice_pdf)
    links = page.locator(".source-pdf")
    expect(links).to_have_count(len(s.files))
    return [invoice_url]+[read_file(page, link, body) for link, body in zip(links.all(), s.files.values(), strict=True)]


def create_pair(f, db):
    pair = [f.samples["direct"], f.samples["service"]]
    pages = [visit(f, s, "author") for s in pair]
    for i, (s, page) in enumerate(zip(pair, pages, strict=True)):
        fill(f, s, page, " SYN-SHARED " if i else "SYN-SHARED")
    winner = race(db, pages, "#create")
    assert db.execute("SELECT task::text,reference FROM d.draft WHERE reference='SYN-SHARED'").fetchall() == [(pair[winner].task,"SYN-SHARED")]
    pair[winner].invoice = db.execute("SELECT id::text FROM d.draft WHERE reference='SYN-SHARED'").fetchone()[0]
    assert db.execute("SELECT count(*) FROM d.draft WHERE task=%s",[pair[1-winner].task]).fetchone()==(0,)
    assert len(events(db, pair[winner])) == 1 and not events(db, pair[1-winner])
    print("PASS cross-project concurrent same supplier/reference, one winner and generic 409")
    loser = pair[1-winner]
    page = pages[1-winner]
    fill(f, loser, page, "SYN-SECOND").locator("button").click()
    fo.status(page, "DRAFT")
    loser.invoice = page.url.rstrip("/").split("/")[-1]
    for s in pair:
        page = visit(f, s, "author")
        fo.status(page, "DRAFT")
        expect(page.locator("#reference")).to_have_text(s.ref)
        originals(s, page)
        page.locator("#send button").click()
        expect(page).to_have_url(f.origin+s.base)
        reviewer = visit(f, s, "manager")
        originals(s, reviewer)
        if s.label == "service":
            reviewer.locator("#return [name=reason]").fill("تأكيد القيم")
            reviewer.locator("#return button").click()
            expect(reviewer).to_have_url(f.origin+s.base)
            corrected = visit(f, s, "author")
            fo.status(corrected, "RETURNED")
            corrected.locator("#prepare button").click()
            fo.status(corrected, "DRAFT")
            corrected.locator("#send button").click()
            expect(corrected).to_have_url(f.origin+s.base)
            reviewer = visit(f, s, "manager")
        replay = form_data(reviewer.locator("#review"))
        reviewer.locator("#review button").click()
        fo.status(reviewer, "REVIEWED")
        assert fo.post(reviewer, reviewer.url, replay) == 302
        assert [e[1] for e in events(db, s)].count("REVIEWED") == 1
        print("PASS B1 pair", s.label, s.invoice, "one review including replay")


def verify_usage(db, s, snapshot):
    a,b = snapshot["rows"]
    assert (a["accepted"],a["available"],b["available"]) == ("85","40","40")
    linked = {(r["row"], alloc, decision, int(qty)) for r in a["receipts"]
              for alloc, decision, qty in r["allocations"]}
    assert linked == set(s.used) and not any(r["allocations"] for r in b["receipts"])
    # Preserve the ambiguity checks without manufacturing allocation data.
    for rows, expected in [(a["receipts"][::-1],40),(a["receipts"]*2,None)]:
        assert db.execute("SELECT d.capacity(100,%s)",[json.dumps(rows)]).fetchone()==(expected,)
    assert db.execute("SELECT count(*) FROM purchasing_matchallocation").fetchone()==(2,)
    print("PASS A 85-45=40, B 40, same two persisted allocations",snapshot["blocker"] or "eligible")


def fail_commit(db, page, form, body):
    # No operational trigger. Fail after all draft bytes and items are present.
    db.execute("""CREATE SEQUENCE d.seen;
        CREATE FUNCTION d.abort_test() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF EXISTS(SELECT FROM d.draft WHERE id=NEW.invoice AND octet_length(body)>5)
             AND (SELECT count(*) FROM d.item WHERE revision=NEW.revision)=2
          THEN PERFORM nextval('d.seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION d.abort_test() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER fail_test AFTER INSERT ON d.event
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION d.abort_test()""")
    assert fo.post(page, page.url, form_data(form), body) == 409
    assert db.execute("SELECT is_called FROM d.seen").fetchone() == (True,)
    db.execute("DROP TRIGGER fail_test ON d.event; DROP FUNCTION d.abort_test(); DROP SEQUENCE d.seen")
    for name in ("draft", "revision", "item", "item_source", "event"):
        assert db.execute(sql.SQL("SELECT count(*) FROM d.{}").format(sql.Identifier(name))).fetchone() == (0,)
    print("PASS injected late transaction failure: no draft, original, item, link or event")


def transition_blocked(f, s, actor, action):
    with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as web:
        who = s.users[actor].pk
        ctx = web.execute("SELECT d.invoice(%s,%s,%s)", [s.task, who, s.invoice]).fetchone()[0]
        assert action not in ctx["actions"]
        try:
            with web.transaction():
                web.execute("SELECT d.act(%s,%s,%s,%s,%s,%s,%s,NULL,NULL,%s,NULL)",
                            [s.task, who, s.invoice, action, uuid4(), ctx["version"], ctx["fingerprint"],
                             "مراجعة البند" if action=="return" else None])
        except errors.CheckViolation:
            return
        raise AssertionError(action)


def mismatch(f, db, s):
    verify_usage(db, s, facts(db,s))
    page = visit(f, s, "author")
    form = fill(f, s, page, "SYN-TEAM")
    assert fo.post(page, page.url, form_data(form), b"not a PDF") == 400
    fail_commit(db, page, form, s.invoice_pdf)
    form.locator("[name=p1]").fill("16")
    form.locator("[name=p2]").fill("9")
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    assert s.invoice != s.task
    expect(page.locator(".available")).to_have_text(["40", "40"])
    expect(page.locator(".consumed")).to_have_text(["45", "0"])
    old_file = originals(s, page)[0]
    expect(page.locator(".original-net")).to_have_text(["600","400"])
    expect(page.locator(".entered-net")).to_have_text(["640","360"])
    expect(page.locator(".value-diff")).to_have_text(["+40","-40"])
    for selector in ("#original-total", "#entered-total"):
        expect(page.locator(selector)).to_have_text("1000")
    sender = visit(f, s, "sender")
    expect(sender.locator("#send")).to_have_count(0)
    transition_blocked(f, s, "sender", "send")
    visit(f, s, "manager", visible=False)
    assert [e[1] for e in events(db, s)] == ["DRAFT"]
    print("PASS 640/360 vs 600/400 total 1000, no sender action or manager task")
    return old_file


def team(f, db, s, old_file):
    page = visit(f, s, "author")
    fo.status(page, "DRAFT")
    expect(page.locator(".entered-net")).to_have_text(["640", "360"])
    expect(page.locator("#version")).to_have_text(events(db, s)[0][0])
    assert originals(s, page)[0] == old_file
    sender = visit(f, s, "sender")
    expect(sender.locator("#send")).to_have_count(0)
    print("PASS restarted with unsent DRAFT, original, same blocked items", s.invoice)
    page.locator("[name=p1]").fill("15")
    page.locator("[name=p2]").fill("10")
    page.locator("#prepare button").click()
    expect(page.locator(".value-diff")).to_have_text(["0","0"])
    expect(page.locator("#send")).to_have_count(0)
    assert page.request.get(f.origin+old_file).status == 404
    sender.reload()
    sender.locator("#send button").click()
    expect(sender).to_have_url(f.origin+s.base)
    page.reload()
    expect(page.locator("#review")).to_have_count(0)
    lead = visit(f, s, "manager")
    transition_blocked(f, s, "author", "review")
    first = events(db, s)
    verify_usage(db, s, first[-1][5])
    old_request = form_data(lead.locator("#review"))
    protected = originals(s, lead)
    actor = visit(f, s, "acceptor", "source")
    section = actor.locator("section[data-receipt]").first
    describe = section.locator(".describe")
    describe.locator("[name=note]").fill("وصف لاحق")
    data = form_data(describe)
    assert fo.post(actor, actor.url, data | {"quantity": "99"}) == 400
    assert fo.post(actor, actor.url, data, s.invoice_pdf) == 400
    initial = facts(db, s)
    with db.transaction():
        # The source writer holds the project while queued on the task. Review waits on that writer.
        db.execute("SELECT id FROM d.task WHERE id=%s FOR UPDATE", [s.task])
        pending(actor, ".describe")
        writer = fo.blocked(db, "d_web", db.info.backend_pid)
        pending(lead, "#review")
        fo.blocked(db, "d_web", writer)
    assert actor.evaluate("window.outcome")[0] == 200
    assert lead.evaluate("window.outcome")[0] == 409
    revised = facts(db, s)
    assert revised["eligible"] and revised["authority"] == initial["authority"]
    assert revised["receipts"][0]["number"] == 2 and revised["receipts"][1] == initial["receipts"][1]
    assert revised["receipts"][0]["digest"] == initial["receipts"][0]["digest"]
    assert events(db, s) == first
    assert fo.post(lead, lead.url, old_request) == 409
    verify_usage(db, s, facts(db,s))
    db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND actor=%s AND action='original'",
               [s.task, s.users["manager"].pk])
    lead.reload()
    expect(lead.locator("#review,#invoice-pdf,.source-pdf")).to_have_count(0)
    for path in protected:
        assert lead.request.get(f.origin+path).status == 404
    lead.locator("#return [name=reason]").fill("راجع الإصدار الوصفي")
    lead.locator("#return button").click()
    expect(lead).to_have_url(f.origin+s.base)
    print("PASS R1 -> metadata R2 alone invalidated pending decision; originals withdrawn, reasoned return")
    db.execute("UPDATE d.assignment SET active=true WHERE task=%s AND actor=%s AND action='original'",
               [s.task, s.users["manager"].pk])
    again = visit(f, s, "author")
    fo.status(again, "RETURNED")
    expect(again.locator("#history")).to_contain_text("راجع الإصدار الوصفي")
    originals(s, again)
    again.locator("#prepare button").click()
    fo.status(again, "DRAFT")
    sender = visit(f, s, "sender")
    sender.locator("#send button").click()
    expect(sender).to_have_url(f.origin+s.base)
    lead = visit(f, s, "manager")
    old_request["csrfmiddlewaretoken"] = form_data(lead.locator("#review"))["csrfmiddlewaretoken"]
    assert fo.post(lead, lead.url, old_request) == 409
    expect(lead.locator(".entered-net")).to_have_text(["600","400"])
    grant = [s.task, s.users["manager"].pk]
    db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND actor=%s AND channel='direct'", grant)
    lead.reload()
    expect(lead.locator("#review")).to_be_visible()
    with db.transaction():
        db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND actor=%s AND channel='team'", grant)
        pending(lead, "#review")
        fo.blocked(db, "d_web", db.info.backend_pid)
    assert lead.evaluate("window.outcome")[0] == 404
    assert events(db, s)[-1][1] == "SUBMITTED"
    db.execute("UPDATE d.assignment SET active=true WHERE task=%s AND actor=%s AND channel='team'", grant)
    lead.reload()
    peer = visit(f, s, "peer")
    race(db, [lead, peer], "#review")
    end = events(db, s)
    assert [e[1] for e in end] == ["DRAFT","DRAFT","SUBMITTED","RETURNED","DRAFT","SUBMITTED","REVIEWED"]
    assert end[:3] == first and end[-1][3:6] == (end[-2][3], end[-2][0], end[-2][5])
    assert first[-1][5] != end[-1][5] and first[-1][3] != end[-1][3]
    assert db.execute("SELECT count(*) FROM d.item_source WHERE revision=%s", [end[-1][3]]).fetchone() == (3,)
    verify_usage(db, s, end[-1][5])
    print("PASS B1 team", s.invoice, "last grant lost under lock 404, two managers one decision", end[-1][0])


def second_draft(f, db, first):
    original_events = events(db, first)
    s = SimpleNamespace(**vars(first))
    del s.invoice
    page = visit(f, s, "author")
    form = fill(f, s, page, "SYN-B-ONLY")
    s.invoice_pdf = pdf(f, s.ref+" / "+s.purchase+" / B 40 x 10 / 400 EGP")
    attach(form, s.invoice_pdf)
    form.locator("[name=choose1]").uncheck()
    form.locator("[name=choose2]").uncheck()
    assert fo.post(page, page.url, form_data(form), s.invoice_pdf) == 400
    form.locator("[name=choose2]").check()
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    assert s.invoice not in (first.invoice, s.task)
    expect(page.locator("#entered-total")).to_have_text("400")
    originals(s, page)
    b = facts(db,s)["rows"][1]
    with runtime_connection(f.db, "d_web", f.env["POSTGRES_PASSWORD"]) as web:
        who = s.users["author"].pk
        ctx = web.execute("SELECT d.invoice(%s,%s,%s)",[s.task,who,s.invoice]).fetchone()[0]
        item = {"line": b["line"], "quantity": "40", "price": "10"}
        for items in ([item,item], [item | {"line":str(uuid4())}]):
            try:
                with web.transaction():
                    web.execute("SELECT d.act(%s,%s,%s,'prepare',%s,%s,%s,NULL,%s,NULL,NULL)",
                                [s.task,who,s.invoice,uuid4(),ctx["version"],ctx["fingerprint"],json.dumps(items)])
            except (errors.InvalidParameterValue, errors.CheckViolation):
                continue
            raise AssertionError("Only distinct source lines may be selected")
    print("PASS empty, duplicate and unrelated lines denied")
    for n, preparer in enumerate(("author","peer","peer")):
        if n:
            page = visit(f,s,preparer)
            fo.status(page,"RETURNED")
            expect(page.locator("[name=choose1]")).not_to_be_checked()
            page.locator("#prepare button").click()
            fo.status(page,"DRAFT")
        sender = visit(f,s,"sender")
        sender.locator("#send button").click()
        expect(sender).to_have_url(f.origin+s.base)
        for actor in (preparer,"sender"):
            for action in ("review","return"):
                transition_blocked(f,s,actor,action)
        who = "author" if n else "manager"
        manager = visit(f,s,who)
        expect(manager.locator(".entered-net")).to_have_text(["400"])
        expect(manager.locator("#review")).to_be_visible()
        if n < 2:
            manager.locator("#return [name=reason]").fill("مراجعة البند المختار")
            manager.locator("#return button").click()
            expect(manager).to_have_url(f.origin+s.base)
        else:
            manager.locator("#review button").click()
            fo.status(manager,"REVIEWED")
    history = events(db,s)
    assert [e[1] for e in history] == ["DRAFT","SUBMITTED","RETURNED"]*2+["DRAFT","SUBMITTED","REVIEWED"]
    assert history[0][2] == history[5][2] == history[8][2] == s.users["author"].pk
    assert history[3][2] == history[6][2] == s.users["peer"].pk
    assert all(e[6] == sha256(s.invoice_pdf).hexdigest() for e in history)
    for e in history[::3]:
        assert db.execute("""SELECT i.line::text,r.receipt_row::text FROM d.item i JOIN d.item_source r
            USING(revision,position) WHERE i.revision=%s""",[e[3]]).fetchall()==[(b["line"],b["receipts"][0]["row"])]
    assert events(db,first)==original_events
    assert db.execute("SELECT count(*) FROM d.draft WHERE task=%s",[s.task]).fetchone()==(2,)
    f.other = s
    print("PASS same source",s.task,"independent drafts",first.invoice,s.invoice,
          "B only, current preparer/sender blocked, previous preparer returned then reviewed")


def exhausted_line(f, db, s):
    state = facts(db, s)
    a, b = state["rows"]
    assert state["eligible"] and a["accepted"] == a["consumed"] == "85"
    assert {(r["row"], key, decision, int(qty)) for r in a["receipts"]
            for key, decision, qty in r["allocations"]} == set(s.used)
    page = visit(f, s, "author")
    form = page.locator("#create")
    expect(form.locator(".available")).to_have_text(["0", "40"])
    expect(form.locator(".consumed")).to_have_text(["85", "0"])
    expect(form.locator(".exhausted")).to_be_visible()
    expect(form.locator("[name=choose1]")).to_have_count(0)
    expect(form.locator("[name=choose2]")).to_be_checked()
    expect(form.locator("#entered-total")).to_have_text("400")
    s.ref = "SYN-REMAINING-B"
    s.invoice_pdf = pdf(f, s.ref+" / "+s.purchase+" / B 40 x 10 / 400 EGP")
    form.locator("[name=reference]").fill(s.ref)
    attach(form, s.invoice_pdf)

    # Check the locked writer too. Even the smallest positive A invalidates the whole request.
    attempt = form_data(form) | {"choose1": a["line"], "q1": "0.0001", "p1": a["price"]}
    assert fo.post(page, page.url, attempt, s.invoice_pdf) == 409
    assert db.execute("SELECT count(*) FROM d.draft").fetchone() == (0,)
    print("PASS exhausted A 85-85=0, B 40 available; A 0.0001 plus B refused 409, no draft")

    # An over-limit quantity remains correctable but cannot be sent.
    form.locator("[name=q2]").fill("41")
    form.locator("button").click()
    fo.status(page, "DRAFT")
    s.invoice = page.url.rstrip("/").split("/")[-1]
    expect(page.locator(".problem")).to_have_count(1)
    sender = visit(f, s, "sender")
    expect(sender.locator("#send")).to_have_count(0)
    transition_blocked(f, s, "sender", "send")
    visit(f, s, "manager", visible=False)
    assert [e[1] for e in events(db, s)] == ["DRAFT"]
    print("PASS B 41/40 rejected by send writer; no manager task")

    page.locator("[name=q2]").fill("40")
    page.locator("#prepare button").click()
    expect(page.locator(".problem")).to_have_count(0)
    sender.reload()
    sender.locator("#send button").click()
    expect(sender).to_have_url(f.origin+s.base)
    lead = visit(f, s, "manager")
    expect(lead.locator("article")).to_have_count(1)
    expect(lead.locator("article h2")).to_contain_text(b["code"])
    expect(lead.locator(".entered-net")).to_have_text(["400"])
    originals(s, lead)
    lead.locator("#review button").click()
    fo.status(lead, "REVIEWED")
    history = events(db, s)
    assert [e[1] for e in history] == ["DRAFT", "DRAFT", "SUBMITTED", "REVIEWED"]
    assert history[-1][5] == history[-2][5]
    assert facts(db, s) == state
    # Django serializes timestamptz in UTC. Compare all fields, including receipt times,
    # in that same zone without changing either the app or the cluster settings.
    with db.transaction():
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        assert history[-1][5] == facts(db, s)
    assert db.execute("""SELECT i.line::text,i.quantity,i.valid,r.receipt_row::text
        FROM d.item i JOIN d.item_source r USING(revision,position)
        ORDER BY i.quantity""").fetchall() == [
            (b["line"], qty, qty == 40, b["receipts"][0]["row"]) for qty in (40, 41)]
    print("PASS B only, same draft corrected and reviewed once", s.invoice, history[-1][0])


def gates(f):
    s = f.samples["formal"]
    with staging(f.env | {"ERP_DURABLE_INVOICE": "0"}) as (f.origin, _):
        visit(f, s, "buyer", "source", visible=False)
        visit(f, s, "author", visible=False)
    for diff in ({"ERP_DURABLE_SCOPE": ""}, {"POSTGRES_USER": f.db["USER"]},
                 {"ERP_STAGING_INTERNAL_HOST": "other.localhost"}, {"POSTGRES_DB": "other"}):
        result = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                                env=os.environ | f.env | diff, capture_output=True)
        assert result.returncode and b"ImproperlyConfigured" in result.stderr
    print("PASS ordinary Staging OFF and wrong signature, database, host and role closed")


def suspend(f, db, s):
    before = facts(db, s)
    page = visit(f, s, "acceptor", "source")
    first = page.locator("section[data-receipt]").first
    old = form_data(first.locator(".describe")) | {"note": "obsolete"}
    command(page, f'[data-receipt="{s.receipts[0]}"] .suspend', "إيقاف الدليل")
    expect(first.locator(".describe")).to_have_count(0)
    assert fo.post(page, page.url, old) == 409
    after = facts(db, s)
    verify_usage(db, s, after)
    assert not after["eligible"] and after["receipts"][0]["status"] == "SUSPENDED"
    assert after["receipts"][0]["history"][:-1] == before["receipts"][0]["history"]
    assert after["receipts"][1] == before["receipts"][1]
    for a, b in zip(before["rows"], after["rows"], strict=True):
        assert a["available"] == b["available"]
        for x, y in zip(a["receipts"], b["receipts"], strict=True):
            assert x | {"version": y["version"]} == y
    print("PASS R1 retained, R2 metadata -> suspended, unchanged bytes/rows, no reopening")


def durable(db):
    return {table: db.execute(sql.SQL("SELECT * FROM d.{} t ORDER BY to_jsonb(t)").format(sql.Identifier(table))).fetchall()
            for table in ("task","assignment","permit","order_record","authority","receipt_record","receipt_version",
                          "draft","revision","item","item_source","event")}


def restart(f, db):
    saved = durable(db)
    for context in f.browser.contexts:
        context.close()
    with staging(f.env) as (f.origin, owner):
        for s in [*f.samples.values(), f.other]:
            current = facts(db, s)
            a = visit(f, s, "authority", "source")
            expect(a.locator("#authority")).to_contain_text(current["authority"])
            if "permit" in s.files:
                read_file(a, a.locator("#permit-pdf"), s.files["permit"])
            read_file(a, a.locator("#order-pdf"), s.files["order"])
            for key in s.receipts:
                read_file(a, a.locator(f'[data-receipt="{key}"] .receipt-pdf'), s.files[key])
            if s.label == "rejected":
                continue
            author = visit(f, s, "author")
            fo.status(author, "REVIEWED")
            expect(author.locator("#history li")).to_have_count(len(events(db, s)))
            expect(author.locator("#reference")).to_have_text(s.ref)
            expect(author.locator("#version")).to_have_text(events(db, s)[-1][0])
            urls = originals(s, author)
            for path in urls:
                assert author.request.get(owner+path).status == 404
                assert a.request.get(f.origin+path).status == 404
                wrong = f.samples["service" if s.label != "service" else "formal"]
                assert author.request.get(f.origin+path.replace(s.base, wrong.base)).status == 404
            print("PASS restart", s.label, current["authority"], s.invoice, sha256(s.invoice_pdf).hexdigest())
    assert durable(db) == saved
    assert not list(f.private.rglob("*.tmp"))
    print("PASS fresh Gunicorn, same database, all A/B1 rows and originals byte-identical",
          {table: len(rows) for table, rows in saved.items()})


def run():
    assert __debug__
    django.setup()
    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder), exhausted=sys.argv[1:] == ["--exhausted"])
        setup(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            before = prior(f, db)
            commission(f, db)
            with sync_playwright() as driver:
                f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                    args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
                print("Chromium", f.browser.version)
                if f.exhausted:
                    with staging(f.env) as (f.origin, _):
                        s = f.samples["formal"]
                        source(f, db, s)
                        exhausted_line(f, db, s)
                    assert snapshot(db) == before
                    print("PASS exhausted scenario unchanged baseline", len(before), "business tables")
                    f.browser.close()
                    return
                gates(f)
                with staging(f.env) as (f.origin, owner):
                    for s in f.samples.values():
                        source(f, db, s)
                    assert snapshot(db) == before
                    old_file = mismatch(f, db, f.samples["formal"])
                    draft_state = durable(db)
                for context in f.browser.contexts:
                    context.close()
                with staging(f.env) as (f.origin, owner):
                    assert durable(db) == draft_state
                    team(f, db, f.samples["formal"], old_file)
                    second_draft(f, db, f.samples["formal"])
                    create_pair(f, db)
                    suspend(f, db, f.samples["formal"])
                restart(f, db)
                assert snapshot(db) == before
                print("PASS unchanged baseline", len(before), "business tables")
                f.browser.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

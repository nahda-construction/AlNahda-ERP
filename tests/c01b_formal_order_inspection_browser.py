"""#133. Fresh PG18 only. Create all business evidence through HTTPS."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, STAFF, OWNER, staging


MENU = "/employees/formal-orders/"
READER = "/employees/preinvoice-goods/"
SOURCES = ("purchasing_purchaseevidence", "purchasing_purchaseline",
           "purchasing_receiptevidence", "purchasing_receiptline")
ROLES = ("fo_web", "fo_approve", "fo_inspect", "gr_web")
RECEIPT = "SYN-REC-133"
QUANTITIES = (("55", "40", "10"), ("8", "6", "0"))


def reader_acl(c):
    c.execute("""SELECT p.oid,p.proowner,p.proacl::text,md5(pg_get_functiondef(p.oid))
        FROM pg_proc p WHERE p.pronamespace='gr'::regnamespace AND proname='read_receipts'""")
    routine = c.fetchone()
    assert routine
    c.execute("""SELECT r.rolname,t.oid,has_table_privilege(r.oid,t.oid,'SELECT'),
        has_any_column_privilege(r.oid,t.oid,'SELECT'),has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE'),
        has_table_privilege(r.oid,t.oid,'DELETE,TRUNCATE')
        FROM pg_roles r CROSS JOIN pg_class t WHERE r.rolname IN ('gr_reader','gr_web','gr_plain')
        AND t.relnamespace IN ('public'::regnamespace,'gr'::regnamespace) AND t.relkind='r'
        ORDER BY r.rolname,t.oid""")
    return routine, c.fetchall()


def setup(f):
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.services import grant_project_access
    from apps.inventory.models import Material
    from apps.projects.models import Party, Project, WorkNode
    from tests.test_s1_05_http import make_employee, make_grantor

    db = f.db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_gr_[0-9a-f]{12}", db["NAME"])
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),oid,pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, oid, owner, host, port, pg, count = c.fetchone()
        assert (name, owner, host, port, pg//10000, count) == (db["NAME"], db["USER"], "127.0.0.1", 5432, 18, 0)
    print("Fresh PG", pg, "OID", oid, "empty loopback")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    f.project = Project.objects.get(code="DEMO-A")
    company = Party.objects.get(identity_kind="COMPANY")
    supplier = Party.objects.create(code="SYN-FO", name="Synthetic supplier", identity_kind="EXTERNAL")
    f.grantor = make_grantor()
    f.password = token_hex(24)
    actors = {}
    for label, role in (("proposer", "OPERATOR"), ("manager", "MANAGER"),
                        ("inspector", "OPERATOR"), ("accountant", "VIEWER")):
        user = make_employee("fo-" + label)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        setattr(f, label, user)
        actors[label] = user.pk
        member = grant_project_access(actor=f.grantor, user=user, project=f.project, role=role)
        if label == "manager":
            f.membership = member.pk
    lines = []
    for suffix, unit, price in (("A", "m²", "70"), ("B", "piece", "50")):
        code = "SYN-FO-" + suffix
        node = WorkNode.objects.create(project=f.project, parent=WorkNode.objects.get(project=f.project, code="A-SCOPE"),
            parent_type="SCOPE", node_type="ITEM", code=code, name=code, unit=unit)
        item = Material.objects.create(code=code, name=code, base_unit=unit, valuation_method="DEMO_METHOD")
        lines.append(dict(node=str(node.pk), material=str(item.pk), code=code, price=price,
                          unit=unit, line=str(uuid4()), row=str(uuid4())))
    comparison = dict(reference="SYN-CMP-133", currency="EGP", lines=lines)
    f.passwords = {role: token_hex(24) for role in (*ROLES, "gr_plain")}
    with transaction.atomic(), connection.cursor() as c:
        c.execute("SELECT encode(sha256(convert_to(%s::jsonb::text,'UTF8')),'hex')", [json.dumps(comparison)])
        s = f.scope = dict(database=name, oid=oid, nonce=str(uuid4()), roles=list(ROLES),
            project=str(f.project.pk), company=str(company.pk), supplier=str(supplier.pk),
            formal=f.order, direct=str(uuid4()), receipt=str(uuid4()), receipt_ref=RECEIPT,
            comparison=comparison, fingerprint=c.fetchone()[0], pdf_digest=sha256(f.pdf.read_bytes()).hexdigest(),
            amounts_digest=sha256("|".join(x for line in QUANTITIES for x in line).encode()).hexdigest(), **actors)
        c.execute("CREATE ROLE gr_reader NOLOGIN")
        for role, secret in f.passwords.items():
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(secret)))
        c.execute("""
            GRANT SELECT ON auth_user,auth_group,auth_user_groups TO gr_web,gr_plain,fo_web;
            GRANT SELECT ON projects_project,access_control_projectaccess TO gr_web,gr_plain;
            GRANT SELECT ON test_transactions_testtransaction TO gr_plain;
            GRANT UPDATE(last_login,password) ON auth_user TO gr_web,gr_plain,fo_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO gr_web,gr_plain,fo_web;
        """)
        c.execute(Path("tests/fixtures/c01b_goods_receipt_lab.sql").read_text())
        c.execute("INSERT INTO gr.commission(binding,expires,active) VALUES (%s,clock_timestamp()+interval '1 hour',true)",
                  [json.dumps(s)])
        f.original_acl = reader_acl(c)
        c.execute(Path("tests/fixtures/c01b_formal_order_inspection_lab.sql").read_text())
        c.execute("""INSERT INTO fo.anchor(binding,expires,proposer_active,manager_active,inspector_active)
            VALUES (%s,clock_timestamp()+interval '1 hour',true,true,true)""", [json.dumps(s)])
        assert reader_acl(c) == f.original_acl

    def profile(settings, role, **more):
        return dict(DJANGO_SETTINGS_MODULE="config."+settings, POSTGRES_USER=role,
                    POSTGRES_PASSWORD=f.passwords[role], ERP_STAGING_INTERNAL_HOST=STAFF,
                    ERP_STAGING_OWNER_HOST=OWNER, ERP_PRIVATE_ROOT=str(f.private), **more)

    f.plain = profile("staging_settings", "gr_plain")
    f.reader = profile("c01b_goods_receipt_lab_settings", "gr_web", GR_COMMISSION=signing.dumps(s, salt="c01b-goods"))
    f.lab = profile("c01b_formal_order_inspection_lab_settings", "fo_web",
                    FO_COMMISSION=signing.dumps(s, salt="fo-lab"), FO_APPROVE_PASSWORD=f.passwords["fo_approve"],
                    FO_INSPECT_PASSWORD=f.passwords["fo_inspect"], GUNICORN_CMD_ARGS="--workers=2")


def rights(f, db):
    for role, password in f.passwords.items():
        with runtime_connection(f.db, role, password) as conn:
            functions = {n for n, in conn.execute("""SELECT proname FROM pg_proc
                WHERE pronamespace='fo'::regnamespace AND has_function_privilege(oid,'EXECUTE')""")}
            expected = {"fo_web": {"read_scope", "submit"}, "fo_approve": {"decide"}, "fo_inspect": {"inspect"}}
            assert functions == expected.get(role, set()), (role, functions)
            assert not conn.execute("""SELECT relname FROM pg_class WHERE relkind IN ('r','p')
                AND relnamespace IN ('public'::regnamespace,'gr'::regnamespace,'fo'::regnamespace)
                AND relname NOT IN ('auth_user','django_session')
                AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
            assert not conn.execute("""SELECT has_function_privilege('erp_lock_authorization()','EXECUTE')""").fetchone()[0]
    with db.cursor() as c:
        assert reader_acl(c) == f.original_acl
    assert db.execute("""SELECT tgenabled FROM pg_trigger WHERE tgrelid='purchasing_receiptline'::regclass
                       AND tgname='purch_approval_lock_receipt'""").fetchall() == [("O",)]
    assert db.execute("""SELECT rolcanlogin,has_column_privilege(oid,'projects_project','id','UPDATE'),
        has_function_privilege(oid,'erp_lock_authorization()','EXECUTE') FROM pg_roles
        WHERE rolname='fo_recorder'""").fetchone() == (False, True, True)
    assert db.execute("""SELECT count(*) FROM pg_roles WHERE rolname IN
        ('fo_guard','fo_reader','fo_submitter','fo_decider','fo_recorder','fo_projector')
        AND NOT rolcanlogin AND NOT rolsuper""").fetchone() == (6,)
    assert not db.execute("""SELECT FROM pg_proc WHERE pronamespace='fo'::regnamespace
        AND has_function_privilege('gr_reader',oid,'EXECUTE')""").fetchall()
    print("PASS restricted sessions, receipt trigger enabled, #123 function and existing role rights unchanged")


def counts(db, versions, decisions, orders, receipts):
    tables = ("fo.submission", "fo.decision", SOURCES[0], SOURCES[1], "gr.route", "gr.allowed_line",
              SOURCES[2], SOURCES[3], "fo.inspection", "gr.document", "gr.revision", "gr.effective", "gr.allowed_row")
    actual = {t: db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(*t.split(".")))).fetchone()[0]
              for t in tables}
    assert tuple(actual.values()) == (versions, decisions, orders, 2*orders, orders, 2*orders,
                                      receipts, 2*receipts, receipts, receipts, receipts, receipts, 2*receipts), actual


def stable(db):
    names = [name for name, in db.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
        AND tablename ~ '^(accounting_|inventory_|costing_|purchasing_|treasury_|projects_)' ORDER BY tablename""")
        if name not in SOURCES]
    assert {"inventory_stockmovement", "accounting_ledgerposting", "purchasing_supplierinvoice",
            "purchasing_matchallocation", "projects_project", "accounting_suppliermovement"} <= set(names)
    query = sql.SQL(" UNION ALL ").join(sql.SQL(
        "SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t"
    ).format(sql.Literal(n), sql.Identifier(n)) for n in names)
    return dict(db.execute(query).fetchall())


def login(f, origin, actor):
    page = f.browser.new_context(ignore_https_errors=True).new_page()
    page.set_default_timeout(6000)
    page.goto(origin + LOGIN)
    page.locator("[name=username]").fill(actor.username)
    page.locator("[name=password]").fill(f.password)
    page.locator("button[type=submit]").click()
    return page


def form(page):
    return page.locator("form").evaluate("""f => Object.fromEntries(
        [...new FormData(f)].filter(([k,v]) => typeof v === 'string'))""")


def post(page, url, values, pdf=None):
    data = {"form": values}
    if pdf:
        data = {"multipart": values | {"pdf": {"name": "receipt.pdf", "mimeType": "application/pdf", "buffer": pdf}}}
    return page.request.post(url, headers={"Referer": url}, max_redirects=0, **data).status


def pending(page):
    page.evaluate("""() => {
        const f = document.querySelector('form');
        window.pending = fetch(f.getAttribute("action"), {method:'POST', body:new FormData(f, f.querySelector('button[type=submit]'))})
            .then(async r => [r.status, r.redirected, await r.text()]);
    }""")


def blocked(db, role, pid):
    until = monotonic()+6
    while monotonic() < until:
        db.execute("SELECT pg_stat_clear_snapshot()")
        row = db.execute("""SELECT pid FROM pg_stat_activity WHERE datname=current_database()
            AND usename=%s AND wait_event_type='Lock' AND %s=ANY(pg_blocking_pids(pid))""", [role, pid]).fetchone()
        if row:
            return row[0]
        sleep(.04)
    raise AssertionError("Writer did not reach the required lock")


def manager_wait(f, db, page):
    from apps.access_control.services import revoke_project_access, grant_project_access
    from django.db import connection, transaction

    ready, release = Event(), Event()

    def revoke():
        try:
            with transaction.atomic(), connection.cursor() as c:
                revoke_project_access(actor=f.grantor, membership_id=f.membership)
                c.execute("SELECT pg_backend_pid()")
                f.blocker = c.fetchone()[0]
                ready.set()
                assert release.wait(10)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(revoke)
        try:
            assert ready.wait(6)
            pending(page)
            writer = blocked(db, "fo_approve", f.blocker)
        finally:
            release.set()
        future.result()
    assert page.evaluate("window.pending")[0] == 404
    assert page.request.get(f.root).status == 404
    counts(db, 2, 1, 0, 0)

    @owner_db
    def restore():
        grant_project_access(actor=f.grantor, user=f.manager, project=f.project, role="MANAGER")

    restore()
    print("PASS manager membership withdrawn before effect, blocked writer", writer)


def commissioning(db, f, label, active, page=None):
    assert label in ("inspector", "manager", "proposer")
    with db.transaction():
        db.execute("SELECT singleton FROM access_control_authorization_anchor FOR UPDATE")
        db.execute("SELECT id FROM projects_project WHERE id=%s FOR NO KEY UPDATE", [f.project.pk])
        db.execute(sql.SQL("UPDATE fo.anchor SET {}=%s").format(sql.Identifier(label+"_active")), [active])
        if page:
            pending(page)
            writer = blocked(db, "fo_inspect", db.info.backend_pid)
    if page:
        assert page.evaluate("window.pending")[0] == 404
        assert page.request.get(f.root).status == 404
        print("PASS inspector commission withdrawn before effect, blocked writer", writer)


def staff(f, actor):
    page = login(f, f.site, actor)
    page.locator("#project").click()
    expect(page).to_have_url(f.root)
    return page


def status(page, stage):
    expect(page.locator("#status")).to_have_attribute("data-status", stage)


def order(f, db):
    proposer = staff(f, f.proposer)
    status(proposer, "EMPTY")
    proposer.locator("[name=q1]").fill("100")
    proposer.locator("[name=q2]").fill("20")
    first = form(proposer)
    proposer.locator("#submit button").click()
    status(proposer, "SUBMITTED")
    request = proposer.locator("#request").inner_text()
    v1 = proposer.locator("#version").inner_text()
    submit = f.root+"submit/"
    decide = f.root+"decision/"
    assert post(proposer, submit, first) == 302
    assert post(proposer, submit, first | {"q1": "99"}) == 409
    manager = staff(f, f.manager)
    expect(manager.locator("#version")).to_have_text(v1)
    expect(manager.locator("#q1")).to_have_text("100")
    expect(manager.locator("#q2")).to_have_text("20")
    invalid = form(manager) | {"action": "approve", "reason": ""}
    assert post(manager, decide, invalid) == 409
    assert post(manager, decide, invalid | {"action": "return"}) == 409
    counts(db, 1, 0, 0, 0)
    reason = "مرجع المقارنة غير مرفق"
    manager.locator("[name=reason]").fill(reason)
    manager.locator("button[value=return]").click()
    status(manager, "RETURNED")
    counts(db, 1, 1, 0, 0)
    proposer.reload()
    expect(proposer.locator("#reason")).to_contain_text(reason)
    proposer.locator("[name=reference]").check()
    second = form(proposer)
    assert (second["previous"], second["q1"], second["q2"]) == (v1, "100", "20")
    proposer.locator("#submit button").click()
    status(proposer, "SUBMITTED")
    expect(proposer.locator("#request")).to_have_text(request)
    v2 = proposer.locator("#version").inner_text()
    assert v1 != v2
    assert post(proposer, submit, second) == 302
    commissioning(db, f, "proposer", False)
    assert post(proposer, submit, second) == 404
    assert post(manager, decide, invalid | {"key": str(uuid4())}) == 409
    manager.reload()
    expect(manager.locator("#version")).to_have_text(v2)
    expect(manager.locator("#reference")).to_contain_text(f.scope["comparison"]["reference"])
    expect(manager.locator("#fingerprint")).to_have_text(f.scope["fingerprint"])
    expect(manager.locator("tbody tr td:last-child")).to_have_text(["70", "50"])
    approval = form(manager) | {"action": "approve"}
    assert approval["fingerprint"] == f.scope["fingerprint"]
    assert post(manager, decide, approval | {"fingerprint": "0"*64}) == 409
    early = staff(f, f.inspector)
    expect(early.locator("#inspect")).to_have_count(0)
    counts(db, 2, 1, 0, 0)
    manager_wait(f, db, manager)
    manager.locator("button[value=approve]").click()
    status(manager, "APPROVED")
    assert post(manager, decide, approval) == 302
    assert post(manager, decide, approval | {"action": "return", "reason": reason}) == 409
    counts(db, 2, 2, 1, 0)
    rows = db.execute("""SELECT v.request::text,v.id::text,v.previous::text,v.actor,v.q1,v.q2,v.reference,
        v.fingerprint,d.action,d.reason,d.actor FROM fo.submission v JOIN fo.decision d ON d.version=v.id
        ORDER BY v.previous NULLS FIRST""").fetchall()
    assert rows == [(request, v1, None, f.proposer.pk, 100, 20, "", f.scope["fingerprint"], "return", reason, f.manager.pk),
                    (request, v2, v1, f.proposer.pk, 100, 20, f.scope["comparison"]["reference"],
                     f.scope["fingerprint"], "approve", "", f.manager.pk)]
    decision = db.execute("""SELECT d.id::text FROM fo.decision d JOIN gr.route r
        ON r.approval=d.id::text AND r.manager=d.actor AND r.approved_on=d.created_at::date
        JOIN purchasing_purchaseevidence p ON p.id=r.purchase WHERE d.version=%s AND d.action='approve'
        AND p.route='FORMAL' AND p.id=%s AND p.supplier_id=%s AND p.project_id=%s AND p.currency='EGP'""",
        [v2, f.order, f.scope["supplier"], f.project.pk]).fetchone()
    assert decision
    f.approval = decision[0]
    expect(manager.locator("#approval")).to_have_text(f.approval)
    expect(manager.locator("#order-ref")).to_have_text("PO-"+f.order)
    assert db.execute("""SELECT l.id::text,l.work_node_id::text,l.item_code,l.unit,l.quantity,l.unit_price
        FROM purchasing_purchaseline l JOIN gr.allowed_line a ON a.line=l.id
        WHERE purchase_id=%s ORDER BY number""", [f.order]).fetchall() == [
            (line["line"], line["node"], line["code"], line["unit"], qty, int(line["price"]))
            for line, qty in zip(f.scope["comparison"]["lines"], (100, 20))]
    commissioning(db, f, "manager", False)
    assert post(manager, decide, approval) == 404
    counts(db, 2, 2, 1, 0)
    print("PASS immutable return -> same request new version -> manager decision -> FORMAL + 2 lines, idempotent")
    return v2


def inspect_and_read(f, db, version):
    inspector = staff(f, f.inspector)
    status(inspector, "APPROVED")
    expect(inspector.locator("#order-ref")).to_have_text("PO-"+f.order)
    expect(inspector.locator("#approval")).to_have_text(f.approval)
    expect(inspector.locator("#version")).to_have_text(version)
    for n, line in enumerate(QUANTITIES, 1):
        for field, value in zip(("received", "accepted", "rejected"), line):
            inspector.locator(f"[name={field}{n}]").fill(value)
    reason = "تلف في العينة"
    inspector.locator("[name=reason1]").fill(reason)
    payload = form(inspector)
    url = f.root+"inspect/"
    pdf = f.pdf.read_bytes()
    assert post(inspector, url, payload) == 400
    assert post(inspector, url, payload | {"unit1": "piece"}, pdf) == 404
    for delta in ({"reason1": ""}, {"received1": "101"}, {"accepted2": "9"},
                  {"accepted2": "5"}, {"version": str(uuid4())}):
        assert post(inspector, url, payload | delta, pdf) == 409
    assert post(inspector, url, payload, pdf+b"\n") in (400, 409)
    inspector.locator("[name=pdf]").set_input_files(f.pdf)
    commissioning(db, f, "inspector", False, inspector)
    counts(db, 2, 2, 1, 0)
    commissioning(db, f, "inspector", True)
    # Deferred test-only error on our private metadata, after both rows and
    # the R1 document have been written. No modification of a #123 trigger.
    db.execute("""CREATE SEQUENCE fo.rollback_seen;
        CREATE FUNCTION fo.fail_commit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF (SELECT count(*) FROM gr.allowed_row)=2 AND EXISTS(SELECT FROM gr.effective)
          THEN PERFORM nextval('fo.rollback_seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION fo.fail_commit() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER abort_fixture AFTER INSERT ON fo.inspection
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fo.fail_commit()""")
    answer = post(inspector, url, payload, pdf)
    assert answer == 409, answer
    assert db.execute("SELECT is_called FROM fo.rollback_seen").fetchone() == (True,)
    counts(db, 2, 2, 1, 0)
    db.execute("DROP TRIGGER abort_fixture ON fo.inspection")
    print("PASS late abort after R1 and both allowed rows: no receipt, keys, PDF or permissions persisted")

    lines = f.scope["comparison"]["lines"]
    observer = login(f, f.gr, f.accountant)
    first_url = f.lines+lines[0]["line"]+"/"
    original = first_url+f'receipt/{f.scope["receipt"]}/1/{f.scope["pdf_digest"]}/'
    with db.transaction():
        # Block only the last projection INSERT. Ordinary #123 SELECT still
        # runs under MVCC while the source/PDF are present but uncommitted.
        db.execute("LOCK TABLE gr.allowed_row IN SHARE MODE")
        inspector.locator("#inspect button").click(no_wait_after=True)
        writer = blocked(db, "fo_inspect", db.info.backend_pid)
        assert observer.goto(first_url).status == 200
        expect(observer.locator("article")).to_have_count(0)
        assert observer.request.get(original).status == 404
        counts(db, 2, 2, 1, 0)
    print("PASS #123 saw no partial document or PDF before writer commit", writer)
    status(inspector, "INSPECTED")
    expect(inspector.locator("#receipt-ref")).to_have_text(RECEIPT)
    counts(db, 2, 2, 1, 1)
    assert post(inspector, url, payload, pdf) == 302
    assert post(inspector, url, payload | {"reason1": "سبب مختلف"}, pdf) == 409
    assert post(inspector, url, payload | {"key": str(uuid4())}, pdf) == 409
    commissioning(db, f, "inspector", False)
    assert post(inspector, url, payload, pdf) == 404
    assert inspector.request.get(f.root).status == 404
    counts(db, 2, 2, 1, 1)
    assert db.execute("""SELECT i.version::text,i.actor,i.reasons,i.digest,v.body,v.manifest
        FROM fo.inspection i JOIN gr.revision v ON v.receipt=i.receipt AND v.digest=i.digest
        JOIN gr.effective e ON e.receipt=v.receipt AND e.version=v.version WHERE v.version=1"""
        ).fetchall() == [(version, f.inspector.pk, [reason,""], f.scope["pdf_digest"], pdf, {
            l["row"]: [f.order, l["line"], f.scope["receipt"], l["row"], "COV-"+l["row"]] for l in lines})]
    accountant = login(f, f.gr, f.accountant)
    expect(accountant).to_have_url(f.gr+READER)
    accountant.locator("main a").click()
    expect(accountant).to_have_url(f.lines)
    expect(accountant.locator("li")).to_have_count(2)
    for item, qty, totals in zip(lines, ("100","20"), ((55,40,10,5,45), (8,6,0,2,12))):
        accountant.get_by_role("link").filter(has_text=item["code"]).click()
        expect(accountant).to_have_url(f.lines+item["line"]+"/")
        expect(accountant.locator("#ordered")).to_have_text(qty)
        expect(accountant.locator("main")).to_contain_text(f.approval)
        expect(accountant.locator("h2")).to_contain_text("PO-"+f.order)
        expect(accountant.locator("#totals td")).to_have_text(list(map(str, totals)))
        expect(accountant.locator("article")).to_have_count(1)
        expect(accountant.locator("article")).to_contain_text(RECEIPT)
        expect(accountant.locator("article")).to_contain_text("COV-"+item["row"])
        link = accountant.locator("article a")
        target = f.gr+link.get_attribute("href")
        assert target == accountant.url+f'receipt/{f.scope["receipt"]}/1/{f.scope["pdf_digest"]}/'
        with accountant.context.expect_event("response", predicate=lambda r: r.url == target) as opened:
            link.click()
        assert opened.value.status == 200 and opened.value.headers["content-type"] == "application/pdf"
        response = accountant.request.get(target)
        assert response.body() == pdf and "no-store" in response.headers["cache-control"]
        print("PASS #123", item["code"], totals, "PDF SHA256", sha256(response.body()).hexdigest())
        accountant.locator("main > a").click()
    assert accountant.request.get(f.gr+MENU).status == 404
    counts(db, 2, 2, 1, 1)


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    with TemporaryDirectory() as folder, sync_playwright() as driver:
        f = SimpleNamespace(order=str(uuid4()), pdf=Path(folder)/"receipt.pdf", private=Path(folder)/"private")
        f.private.mkdir(mode=0o700)
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version)
        printer = f.browser.new_page()
        printer.set_content(f"<h1>{RECEIPT} / PO-{f.order}</h1><p>Lab only / received, accepted, rejected</p>"
            + "".join(f"<p>SYN-FO-{code} ({unit}): {' / '.join(q)}</p>"
                      for (code, unit), q in zip((('A','m²'),('B','piece')), QUANTITIES)))
        printer.pdf(path=str(f.pdf))
        printer.close()
        owner_db(lambda: setup(f))()
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            rights(f, db)
            counts(db, 0, 0, 0, 0)
            before = stable(db)
            for change in ({"FO_COMMISSION": ""}, {"POSTGRES_USER": "gr_plain"}):
                probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                                       env=os.environ | f.lab | change, capture_output=True)
                assert probe.returncode and b"Isolated formal order lab required" in probe.stderr
            print("PASS before first HTTP action: zero submissions, decisions, sources, routes, allowlists or PDFs")
            with staging(f.plain) as (site, _):
                page = login(f, site, f.proposer)
                expect(page).to_have_url(site+"/employees/projects/")
                assert page.request.get(site+MENU).status == 404
                page.context.close()
            with staging(f.lab) as (f.site, owner), staging(f.reader) as (f.gr, _):
                f.root = f.site+MENU+f.scope["project"]+"/"
                f.lines = f.gr+READER+f.scope["project"]+"/"
                assert f.browser.new_context(ignore_https_errors=True).request.get(owner+MENU).status == 404
                wrong = login(f, f.site, f.accountant)
                assert wrong.request.get(f.root).status == 404
                reader = login(f, f.gr, f.accountant)
                assert reader.request.get(f.lines).status == 404
                version = order(f, db)
                inspect_and_read(f, db, version)
            assert not list(f.private.rglob("*.tmp"))
            assert before == stable(db)
            rights(f, db)
            print("PASS private uploads removed, unchanged business tables", len(before))
        f.browser.close()


if __name__ == "__main__":
    run()

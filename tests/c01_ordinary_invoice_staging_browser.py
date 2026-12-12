"""One Staging URL and build. Each source starts in its own fresh PG18 cluster."""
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

from tests import c01b_formal_goods_invoice_browser as gi
from tests import c01b_formal_order_inspection_browser as fo
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging


def record_service(f, oid):
    """Replay #88 only through acceptance. No invoice settings or accounting grants."""
    from django.core import signing
    from django.db import connection
    from tests import direct_service_source_chain_browser as chain
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests
    from apps.projects.models import Party, WorkNode
    from apps.purchasing import models as p

    node = WorkNode.objects.create(project=f.project, node_type="ITEM", code="ACC-LEAF",
        parent=WorkNode.objects.get(project=f.project, code="A-SCOPE"), parent_type="SCOPE",
        name="Synthetic execution item")
    supplier = Party.objects.create(code="S-X", name="Synthetic supplier", identity_kind="EXTERNAL")
    operator = PurchasingMatchTests.employee("purch-operator", f.project)
    password = token_hex(24)
    operator.set_password(password)
    operator.save(update_fields=["password"])
    permit = p.SyntheticDirectPurchaseEntitlement.objects.create(project=f.project,
        company=Party.objects.get(code="DEMO-COMPANY"), supplier=supplier, work_node=node,
        recorder=operator, item_code="SYN-SERVICE", unit="EA")

    def phase(role, provision, entitlement, module, salt, env_name, path, values, message):
        db = f.db
        secret, key = token_hex(24), token_hex(48)
        provision(connection, db, role, secret)
        scope = signing.dumps(dict(project=str(f.project.pk), oid=oid, database=db["NAME"],
            role=role, port=db["PORT"], entitlement=entitlement.pk), key=key, salt=salt)
        with sync_playwright() as driver, chain.serve(module, db["NAME"], role, secret, key,
                                                      **{env_name: scope}) as origin:
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"])
            page = chain.login(browser, origin, operator, password, path, use_next=False)
            for name, value in values.items():
                page.locator(f'[name="{name}"]').fill(value)
            page.locator('button[type="submit"]').click()
            expect(page.get_by_role("status")).to_have_text(message)
            browser.close()

    role = "erp_direct_" + token_hex(5)
    phase(role, chain.provision_purchase, permit, "config.direct_purchase_proof_settings",
          "erp.synthetic-direct-purchase-proof", "ERP_DIRECT_PURCHASE_PROOF_SCOPE", chain.PURCHASE_PAGE,
          dict(reference="SYN-CHAIN-PURCHASE", quantity="100", price="12.5000"), "سُجّل دليل الشراء.")
    record = p.SyntheticDirectPurchaseRecord.objects.get(entitlement=permit, recorded_by=operator)
    connection.close()
    name = "erp_service_receipt_" + f.db["NAME"][-12:]
    chain.handoff(f.db, name, oid, role, from_purchase=True)
    os.environ["POSTGRES_DB"] = connection.settings_dict["NAME"] = name
    f.db["NAME"] = name
    acceptance = p.SyntheticServiceAcceptanceEntitlement.objects.create(project=f.project,
        purchase_line_id=record.purchase_line_id, recorder=operator)
    recorder = "erp_receipt_" + token_hex(5)
    phase(recorder, chain.provision_recorder, acceptance, "config.service_acceptance_settings",
          "erp.synthetic-service-acceptance", "ERP_SERVICE_ACCEPTANCE_SCOPE", chain.RECEIPT_PAGE,
          dict(reference="SYN-RECEIPT-READINESS", received="50", accepted="40", rejected="10",
               reason="رفض 10 وفق المحضر الاصطناعي"), "سُجّل الدليل.")
    with connection.cursor() as c:
        c.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(recorder)))
    witness = p.SyntheticServiceAcceptanceRecord.objects.get(entitlement=acceptance, recorded_by=operator)
    row = witness.receipt_line
    assert (row.purchase_line_id, row.received, row.accepted, row.rejected) == (record.purchase_line_id, 50, 40, 10)
    assert row.receipt.document_reference == "SYN-RECEIPT-READINESS"
    assert row.purchase_line.purchase.document_reference == "SYN-CHAIN-PURCHASE"
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"])
        page = browser.new_page()
        page.set_content(f"<h1>Synthetic transcript of acceptance #{witness.pk}</h1>"
                         f"<p>{row.receipt.document_reference} / {row.receipt_id}</p>"
                         f"<p>{row.purchase_line.purchase.document_reference} / {row.purchase_line_id}</p>"
                         f"<p>SYN-SERVICE EA: received {row.received}, accepted {row.accepted}, "
                         f"rejected {row.rejected}</p>")
        f.assets[str(row.receipt_id)] = page.pdf()
        browser.close()
    f.pins.update(permit=permit.pk, purchase_record=record.pk, acceptance=acceptance.pk, witness=witness.pk)
    print("PASS #88 purchase and acceptance recorded via browser; one row, synthetic transcript", row.pk)
    return [row]


def multiline_services(f):
    """Native #121 synthetic fixture rows only. Neither is an #88 action."""
    from apps.projects.models import Party, WorkNode
    from apps.purchasing import models as p
    from tests.c01a_multiline_invoice_browser import pdfs

    supplier = Party.objects.create(code="SYN-115", name="Supplier SYN-115", identity_kind="EXTERNAL")
    node = WorkNode.objects.get(project=f.project, code="A-ITEM")
    rows = []
    for suffix, price, body in zip(("A", "B"), (15, 10), pdfs()[1:], strict=True):
        buy = p.PurchaseEvidence.objects.create(project=f.project, supplier=supplier, identity="SYN-"+suffix,
            route="DIRECT", currency="EGP", document_reference="BUY-"+suffix)
        line = p.PurchaseLine.objects.create(purchase=buy, number=1, item_code="Service "+suffix,
            work_node=node, kind="SERVICE", quantity=100, unit="EA", unit_price=price)
        receipt = p.ReceiptEvidence.objects.create(purchase=buy, document_reference="REC-"+suffix)
        rows.append(p.ReceiptLine.objects.create(receipt=receipt, purchase_line=line,
            coverage_reference=f"SYN-SVC-ACCEPT:{receipt.pk}", unit="EA", received=50, accepted=40, rejected=10))
        f.assets[str(receipt.pk)] = body
    assert not p.SyntheticServiceAcceptanceRecord.objects.exists()
    print("PASS #121 two independent native synthetic rows, no upstream #88 approvals")
    return rows


def setup_service(f):
    import re
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from apps.projects.models import Project
    from apps.purchasing import models as p

    f.db = settings.DATABASES["default"]
    prefix = {"service": "erp_direct_purchase_", "multi": "erp_ml_"}[f.profile]
    assert re.fullmatch(prefix + r"[a-f0-9]{12}", f.db["NAME"]) and f.db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT oid, current_database(), pg_get_userbyid(datdba), host(inet_server_addr()),
            inet_server_port(), current_setting('server_version_num')::int / 10000,
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, *identity = c.fetchone()
        assert identity == [f.db["NAME"], f.db["USER"], "127.0.0.1", 5432, 18, 0]
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    f.project = Project.objects.get(code="DEMO-A")
    f.assets, f.pins = {}, {}
    rows = record_service(f, oid) if f.profile == "service" else multiline_services(f)
    f.quantities = ("40",)*len(rows)
    f.pins["rows"] = [dict(line=str(r.purchase_line_id), purchase=str(r.purchase_line.purchase_id),
        supplier=str(r.purchase_line.purchase.supplier_id), node=str(r.purchase_line.work_node_id),
        row=str(r.pk), receipt=str(r.receipt_id), digest=sha256(f.assets[str(r.receipt_id)]).hexdigest())
        for r in rows]
    assert not any(m.objects.exists() for m in (p.SupplierInvoice, p.MatchDecision, p.MatchAllocation))
    connection.close()


def setup_goods(f):
    """Finish upstream browser actions and shut down their servers before commissioning."""
    from unittest.mock import patch
    from apps.projects.models import Project
    from tests import c01b_direct_goods_browser as dg
    from tests import c01b_repeat_invoice_browser as repeat
    from tests import c01b_two_inspections_browser as ti
    from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
    from tests.staging_progress_browser import staging

    assert f.profile in ("formal", "direct")
    formal = f.profile == "formal"
    f.label = "fits" if formal else "loss"  # #144's ordinary, matching original without fault injection
    if formal:
        gi.fixture(f)
    else:
        owner_db(lambda: dg.setup(f))()
        dg.originals(f)
        f.project = owner_db(lambda: Project.objects.get(pk=f.ticket["project"]))()
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
        db.autocommit = True
        if formal:
            with patch.dict(ti.ORIGINALS, {"fits": repeat.SAMPLES["fits"]}):
                ti.install(f, db)
            ti.first(f, db)
            with staging(f.env) as (f.origin, _):
                f.detail = f.origin+ti.MENU+f.scope["project"]+"/"+f.ticket["invoice"]+"/"
                ti.second(f, db)
            repeat.baseline_after_commit(f, db)
            version, = db.execute("SELECT version::text FROM fo.decision WHERE id=%s", [f.approval]).fetchone()
            f.pins = dict(purchase=f.order, purchase_ref="PO-"+f.order, supplier=f.scope["supplier"],
                          approval=f.approval, submission=version, fingerprint=f.scope["fingerprint"],
                          lines=f.scope["comparison"]["lines"], receipt=f.scope["receipt"],
                          receipt_digest=f.scope["pdf_digest"], second=f.second["receipt"],
                          second_digest=f.second["digest"], second_row=f.second["row"])
            f.assets = {f.scope["receipt"]: f.pdf.read_bytes(), f.second["receipt"]: f.second_pdf}
            f.quantities = repeat.SAMPLES["fits"]
        else:
            dg.install(f, db)
            with staging(f.env) as (f.origin, _):
                f.menu = f.origin+dg.MENU
                f.project_url = f.menu+f.ticket["project"]+"/"
                f.detail = f.project_url+f.ticket["invoice"]+"/"
                dg.record(f, db, "purchase")
                dg.record(f, db, "receipt")
            f.pins = {key: f.ticket[key] for key in (
                "supplier", "purchase", "purchase_ref", "purchase_digest", "permit_ref", "permit_digest",
                "receipt", "receipt_ref", "receipt_digest", "reason", "lines")}
            f.assets = {f.ticket["purchase"]: f.purchase_pdf, f.ticket["receipt"]: f.receipt_pdf}
            f.quantities = tuple(q for q, _ in dg.VALID)
    for context in f.browser.contexts:
        context.close()


def snapshot(db):
    tables = db.execute("""SELECT schemaname,tablename FROM pg_tables
        WHERE schemaname IN ('fo','gr','ti','dg') OR (schemaname='public' AND
          tablename ~ '^(purchasing_|accounting_|inventory_|costing_|treasury_|projects_)')
        ORDER BY schemaname,tablename""").fetchall()
    assert {"purchasing_matchallocation", "purchasing_matchdecision", "purchasing_supplierinvoice",
            "accounting_ledgerposting", "accounting_suppliermovement", "inventory_stockmovement"} <= {
                t for _, t in tables}
    query = sql.SQL(" UNION ALL ").join(sql.SQL(
        "SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t"
    ).format(sql.Literal(schema+"."+name), sql.Identifier(schema, name)) for schema, name in tables)
    return dict(db.execute(query).fetchall())


def actors(f):
    from apps.projects.models import Project
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    f.password = token_hex(24)
    f.users = {}
    f.other = Project.objects.exclude(pk=f.project.pk).filter(status="ACTIVE").first()
    for name in ("author", "manager", "reader", "second", "foreign", "unassigned", "observer"):
        role = "MANAGER" if name in ("manager", "second") else "VIEWER"
        user = PurchasingMatchTests.employee("ci-"+name, f.other if name == "foreign" else f.project, role)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        f.users[name] = user


def commission(f, db):
    owner_db(lambda: actors(f))()
    secret = token_hex(24)
    oid, version = db.execute("SELECT oid,current_setting('server_version') FROM pg_database "
                              "WHERE datname=current_database()").fetchone()
    print("PG", version, f.db["NAME"], "Chromium", f.browser.version)
    s = f.binding = dict(database=f.db["NAME"], oid=oid, nonce=str(uuid4()), role="ci_web",
                         profile=f.profile, project=str(f.project.pk), invoice=str(uuid4()), original=str(uuid4()),
                         number="SYN-C01-"+f.profile, pins=f.pins)
    with db.transaction():
        # This newly initialized disposable database alone. No inherited TEMP DDL for the web login.
        db.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(sql.Identifier(f.db["NAME"])))
        db.execute(sql.SQL("CREATE ROLE ci_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        db.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups,projects_project,
            access_control_projectaccess,test_transactions_testtransaction TO ci_web;
            GRANT UPDATE(last_login,password) ON auth_user TO ci_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO ci_web""")
        db.execute(Path("tests/fixtures/c01_ordinary_invoice_staging.sql").read_text())
        facts = s["facts"] = db.execute("SELECT ci.facts(%s)", [json.dumps(s)]).fetchone()[0]
        assert facts and tuple(r["available"] for r in facts["rows"]) == f.quantities
        s["lines"] = [dict(quantity=q, price=r["price"]) for q, r in zip(f.quantities, facts["rows"], strict=True)]
        page = f.browser.new_page()
        page.set_content(f"<h1>{s['number']} / EGP</h1><p>Supplier {facts['supplier']}</p>" + "".join(
            f"<p>{r['code']} {r['unit']} {q} x {r['price']} / {r['line']}</p>" +
            "".join(f"<p>{rec['reference']} / {rec['coverage']}</p>" for rec in r["receipts"])
            for q, r in zip(f.quantities, facts["rows"], strict=True)))
        invoice = page.pdf()
        page.close()
        s["digest"] = sha256(invoice).hexdigest()
        f.assets[s["original"]] = invoice
        folder = f.private/s["nonce"]
        folder.mkdir(mode=0o700)
        for key, body in f.assets.items():
            (folder/(key+".pdf")).write_bytes(body)
        db.execute("INSERT INTO ci.anchor(binding,expires) VALUES (%s,clock_timestamp()+interval '1 hour')",
                   [json.dumps(s)])
        for name, action in (("author", "prepare"), ("manager", "review"), ("foreign", "prepare"),
                             ("reader", "prepare"), ("second", "review"), ("observer", "read")):
            if name in ("reader", "second", "observer") and not f.team:
                continue
            actor = f.users[name].pk
            for permission in sorted({"read", "original", action}):
                db.execute("INSERT INTO ci.assignment(actor,action) VALUES(%s,%s)", [actor, permission])
        f.group = str(uuid4())
        db.execute("INSERT INTO ci.member(actor,cohort) VALUES(%s,%s)", [f.users["manager"].pk, f.group])
        for perm in ("read", "original", "review"):
            db.execute("INSERT INTO ci.cohort(id,action) VALUES(%s,%s)", [f.group, perm])
    f.lab_env = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                     ERP_STAGING_OWNER_HOST=OWNER, ERP_PRIVATE_ROOT=str(f.private), ERP_C01_STAGING="1",
                     GUNICORN_CMD_ARGS="--workers=3",
                     POSTGRES_USER="ci_web",
                     POSTGRES_PASSWORD=secret,
                     ERP_C01_BINDING=signing.dumps(s, salt="c01.disposable.v1"))
    f.base = f"/employees/projects/{f.project.pk}/"
    f.path = f.base+"invoice-review/"+s["invoice"]+"/"
    with runtime_connection(f.db, "ci_web", secret) as web:
        assert web.execute("""SELECT has_database_privilege(current_database(),'CREATE,TEMPORARY'),
                              has_schema_privilege('public','CREATE')""").fetchone() == (False, False)
        assert web.execute("""SELECT ci.ready(%s),has_function_privilege('ci.invalidate()','EXECUTE'),
            has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE'),
            has_function_privilege('ci.facts(jsonb)','EXECUTE'),has_schema_privilege('ci','CREATE'),
            has_function_privilege('public','ci.act(jsonb,integer,uuid,uuid,text,jsonb,text,text)','EXECUTE')""",
                           [json.dumps(s)]).fetchone() == (True, False, False, False, False, False)
        assert not web.execute("""SELECT relname FROM pg_class WHERE relkind='r'
            AND (relnamespace='ci'::regnamespace OR relname ~ '^(purchasing_|inventory_|accounting_|treasury_)')
            AND (has_any_column_privilege(oid,'SELECT,INSERT,UPDATE') OR has_table_privilege(oid,'DELETE'))""").fetchall()
    print("PASS signed singleton and web ACL", f.profile, f.quantities)


def visit(f, name, status=None):
    page = fo.login(f, f.origin, f.users[name])
    expect(page).to_have_url(f.origin+"/employees/projects/")
    page.locator(f'a[href="{f.base}"]').click()
    link = page.locator("#ci-link")
    expect(link).to_have_count(int(bool(status)))
    if status:
        link.click()
        expect(page).to_have_url(f.origin+f.path)
        fo.status(page, status)
    else:
        gi.denied(page, [f.origin+f.path])
    return page


def files(f, page):
    links = page.locator("a.original")
    expect(links).to_have_count(len(f.assets))
    seen = {}
    for link in links.all():
        url = f.origin+link.get_attribute("href")
        key = url.split("/")[-3]
        assert sha256(f.assets[key]).hexdigest() in url
        with page.context.expect_event("response", predicate=lambda r: r.url == url) as opened:
            link.click()
        assert opened.value.status == 200
        response = page.request.get(url)
        assert response.body() == f.assets[key] and "no-store" in response.headers["cache-control"]
        seen[key] = url
    assert seen.keys() == f.assets.keys()
    return seen


def stages(f, db, *expected):
    events = db.execute("""SELECT id,previous,invoice::text,status,revision,actor,reason
        FROM ci.event ORDER BY created_at""").fetchall()
    assert [e[3] for e in events] == list(expected)
    assert db.execute("SELECT count(*) FROM ci.draft").fetchone() == (int(bool(events)),)
    assert db.execute("SELECT count(*) FROM ci.revision").fetchone() == (expected.count("DRAFT"),)
    assert db.execute("SELECT count(*) FROM ci.item").fetchone() == (expected.count("DRAFT")*len(f.quantities),)
    previous = revision = None
    for ident, parent, invoice, state, rev, actor, reason in events:
        assert parent == previous and invoice == f.binding["invoice"]
        if state == "DRAFT":
            assert rev != revision
            revision = rev
        assert revision == rev
        if state in ("DRAFT", "SUBMITTED"):
            assert actor == f.users["author"].pk
        else:
            assert actor in (f.users["manager"].pk, f.users["second"].pk)
        if state == "RETURNED":
            assert reason == "مراجعة الأصل"
        previous = ident
    return events


def pending(page):
    page.evaluate("""() => {
        const f=document.querySelector('#review');
        window.pending=fetch(location.href,{method:'POST',body:new FormData(f,f.querySelector('button'))})
          .then(r=>r.status)
    }""")


def guards(f, db):
    env = f.lab_env
    for bad in ({"ERP_C01_BINDING": ""}, {"POSTGRES_USER": f.db["USER"]},
                {"POSTGRES_DB": "other"}, {"ERP_STAGING_INTERNAL_HOST": "other.localhost"}):
        check = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                               env=os.environ | env | bad, capture_output=True)
        assert check.returncode and b"ImproperlyConfigured" in check.stderr
    s = f.binding
    with runtime_connection(f.db, "ci_web", env["POSTGRES_PASSWORD"]) as web:
        for diff in ({"oid": s["oid"]+1}, {"number": "OTHER"}, {"nonce": str(uuid4())},
                     {"facts": s["facts"] | {"supplier": str(uuid4())}}):
            assert web.execute("SELECT ci.ready(%s)", [json.dumps(s | diff)]).fetchone() == (False,)
    with staging(env | {"ERP_C01_STAGING": "0"}) as (f.origin, _):
        visit(f, "author")
    stages(f, db)
    print("PASS normal Staging off, wrong settings, role, DB, tenant, OID, supplier or reference closed")


def check_amounts(page, stage, *, mismatch=False):
    expected = {
        ".original-net": ["600", "400"],
        ".entered-net": ["640", "360"] if mismatch else ["600", "400"],
        ".value-diff": ["+40", "-40"] if mismatch else ["0", "0"],
        "#original-total": ["1000"],
        "#entered-total": ["1000"],
    }
    visible = {}
    for selector, values in expected.items():
        fields = page.locator(selector)
        expect(fields).to_have_text(values)
        for field in fields.all():
            expect(field).to_be_visible()
        visible[selector] = fields.all_inner_texts()
    print("PASS visible amounts", stage, visible)


def exercise(f, db, owner, lost):
    if f.team:
        observer = visit(f, "observer", "EMPTY")
        expect(observer.locator("form")).to_have_count(0)
        files(f, observer)
    page = visit(f, "author", "EMPTY")
    urls = files(f, page)
    expect(page.locator(".available")).to_have_text(list(f.quantities))
    assert page.request.get(owner+f.path).status == 404
    assert page.request.get(owner+f.base).status == 404
    for url in urls.values():
        assert page.request.get(url.replace(f.origin, owner)).status == 404
    assert page.request.get(next(iter(urls.values())).rstrip("/")[:-2]+"zz/").status == 404
    gi.denied(page, [f.origin+f.path.replace(str(f.project.pk), str(f.other.pk)),
                     f.origin+f.path.replace(f.binding["invoice"], str(uuid4()))])
    if f.profile == "multi":
        visit(f, "unassigned")
        foreign = fo.login(f, f.origin, f.users["foreign"])
        gi.denied(foreign, [f.origin+f.path, *urls.values()])
        # Same total, different line prices. Neither invalid item may pass.
        page.locator("[name=p1]").fill("16")
        page.locator("[name=p2]").fill("9")
        gi.save(page)
        check_amounts(page, "blocked draft", mismatch=True)
        expect(page.locator(".problem")).to_have_count(2)
        expect(page.locator("#send")).to_have_count(0)
        params = gi.values(page, "save", "send")
        assert fo.post(page, page.url, {k: params[k] for k in ("ticket","action","csrfmiddlewaretoken")}) == 409
        visit(f, "manager")
        stages(f, db, "DRAFT")
        print("PASS 40*16 + 40*9 = 1000, both wrong lines blocked before manager, send 409")
        for i, item in enumerate(f.binding["lines"], 1):
            page.locator(f"[name=p{i}]").fill(item["price"])
    timeline = ["DRAFT"] if f.profile == "multi" else []
    gi.save(page, note="INDEX-A")
    if f.profile == "multi":
        check_amounts(page, "corrected draft")
    timeline.append("DRAFT")
    page.locator("#send button").click()
    expect(page).to_have_url(f.origin+f.base)
    timeline.append("SUBMITTED")
    manager = visit(f, "manager", "SUBMITTED")
    assert files(f, manager) == urls
    expect(manager.locator("#note")).to_have_text("INDEX-A")
    if f.profile == "multi":
        check_amounts(manager, "manager submitted")
    stale = gi.values(manager, "review", "review")
    initial = stages(f, db, *timeline)
    if lost:
        with db.transaction():
            db.execute("SELECT ci.invalidate()")
            pending(manager)
            fo.blocked(db, "ci_web", db.info.backend_pid)
        assert manager.evaluate("window.pending") == 409
        assert stages(f, db, *timeline) == initial
        manager.reload()
        expect(manager.locator("#review,.original")).to_have_count(0)
        gi.denied(manager, list(urls.values()))
    elif f.team:
        # Losing the direct channel alone cannot hide a valid cohort task.
        db.execute("UPDATE ci.assignment SET active=false WHERE actor=%s", [f.users["manager"].pk])
        manager.reload()
        fo.status(manager, "SUBMITTED")
        with db.transaction():
            db.execute("UPDATE ci.member SET active=false WHERE cohort=%s", [f.group])
            pending(manager)
            fo.blocked(db, "ci_web", db.info.backend_pid)
        assert manager.evaluate("window.pending") == 404
        gi.denied(manager, [manager.url, *urls.values()])
        assert stages(f, db, *timeline) == initial
        manager = visit(f, "second", "SUBMITTED")
        assert files(f, manager) == urls
        stale = gi.values(manager, "review", "review")
        db.execute("UPDATE ci.member SET active=true WHERE cohort=%s", [f.group])
        print("PASS direct withdrawn, cohort active; last right lost under lock 404; independent manager retained")
    manager.locator("[name=reason]").fill("مراجعة الأصل")
    manager.locator("#return button").click()
    expect(manager).to_have_url(f.origin+f.base)
    timeline.append("RETURNED")
    assert stages(f, db, *timeline)[:-1] == initial
    if lost:
        returned = visit(f, "author", "RETURNED")
        expect(returned.locator("#save,.original")).to_have_count(0)
        print("PASS invalidated source under lock 409 without decision; return only, history retained")
        return timeline
    if f.team:
        reader = visit(f, "reader", "RETURNED")
        expect(reader.locator("#save")).to_have_count(0)
        db.execute("UPDATE ci.assignment SET active=false WHERE actor=%s AND action='original'",
                   [f.users["reader"].pk])
        gi.denied(reader, [reader.url, *urls.values()])
    again = visit(f, "author", "RETURNED")
    if f.team:
        grant = [f.users["author"].pk]
        request = gi.values(again, "save", "save")
        db.execute("UPDATE ci.assignment SET active=false WHERE actor=%s AND action='prepare'", grant)
        assert fo.post(again, again.url, request) == 404
        stages(f, db, *timeline)
        db.execute("UPDATE ci.assignment SET active=true WHERE actor=%s AND action='prepare'", grant)
        again.reload()
    expect(again.locator("ol")).to_contain_text("مراجعة الأصل")
    assert files(f, again) == urls
    for i, qty in enumerate(f.quantities, 1):
        expect(again.locator(f"[name=q{i}]")).to_have_value(qty)
    expect(again.locator("[name=note]")).to_have_value("INDEX-A")
    gi.save(again, note="INDEX-B")
    again.locator("#send button").click()
    expect(again).to_have_url(f.origin+f.base)
    timeline.extend(("DRAFT", "SUBMITTED"))
    assert fo.post(manager, f.origin+f.path, stale) == 409
    current = visit(f, "manager", "SUBMITTED")
    assert files(f, current) == urls
    expect(current.locator("#note")).to_have_text("INDEX-B")
    if f.profile == "multi":
        check_amounts(current, "manager resubmitted")
    expect(current.locator("ol")).to_contain_text("INDEX-A")
    request = gi.values(current, "review", "review")
    if f.team:
        path = f.private/f.binding["nonce"]/(f.binding["original"]+".pdf")
        body = path.read_bytes()
        path.unlink()
        assert fo.post(current, current.url, request) == 404
        path.write_bytes(next(iter(f.assets.values())))
        gi.denied(current, [urls[f.binding["original"]]])
        assert fo.post(current, current.url, request) == 404
        path.write_bytes(body)
        stages(f, db, *timeline)
        second = visit(f, "second", "SUBMITTED")
        with db.transaction():
            db.execute("SELECT ci.fence()")
            pending(current)
            fo.blocked(db, "ci_web", db.info.backend_pid)
            pending(second)
            from time import monotonic, sleep
            until = monotonic()+6
            while monotonic() < until:
                db.execute("SELECT pg_stat_clear_snapshot()")
                if db.execute("""SELECT count(*) FROM pg_stat_activity WHERE usename='ci_web'
                        AND wait_event_type='Lock'""").fetchone() == (2,):
                    break
                sleep(.04)
            else:
                raise AssertionError("Both reviewers must actually wait")
        results = [p.evaluate("window.pending") for p in (current, second)]
        assert sorted(results) == [200, 409], results
        assert fo.post(current, current.url, request) == (302 if results[0] == 200 else 409)
        print("PASS missing and wrong original rolled back; two blocked managers then one review", results)
    else:
        current.locator("#review button").click()
        fo.status(current, "REVIEWED")
        assert fo.post(current, current.url, request) == 302
    timeline.append("REVIEWED")
    assert stages(f, db, *timeline)[:len(initial)] == initial
    return timeline


def run(label):
    django.setup()
    with TemporaryDirectory() as folder:
        f = SimpleNamespace(order=str(uuid4()), pdf=Path(folder)/"receipt.pdf", private=Path(folder)/"private",
                            profile="multi" if label == "loss" else label, team=label in ("multi", "direct", "loss"))
        f.private.mkdir(mode=0o700)
        if label.endswith("-team") or label.endswith("-pair"):
            f.profile, mode = label.split("-")
            f.team = mode == "team"
        if f.profile in ("service", "multi"):
            setup_service(f)
        with sync_playwright() as driver:
            f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            if f.profile in ("formal", "direct"):
                setup_goods(f)
            with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
                db.autocommit = True
                baseline = snapshot(db)
                commission(f, db)
                if label == "multi":
                    guards(f, db)
                with staging(f.lab_env) as (f.origin, owner):
                    timeline = exercise(f, db, owner, label == "loss")
                events = stages(f, db, *timeline)
                with staging(f.lab_env) as (f.origin, _):
                    reopened = visit(f, "author", timeline[-1])
                    expect(reopened.locator("ol li")).to_have_count(len(events))
                    if label != "loss":
                        files(f, reopened)
                assert stages(f, db, *timeline) == events
                assert snapshot(db) == baseline
                print("PASS", label, "team" if f.team else "pair", "restart", f.binding["invoice"], timeline, len(baseline), "unchanged tables")
            f.browser.close()


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2 or sys.argv[1] not in ("service", "multi", "formal", "direct", "loss",
            "multi-pair", "formal-team", "direct-pair", "service-team"):
        raise SystemExit("Use isolated runner")
    run(sys.argv[1])

"""#116. Document a prior DIRECT fact in a disposable, empty database."""
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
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
from tests import c01b_formal_goods_invoice_browser as gi
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging

MENU = "/employees/direct-goods/"
VALID = (("6", "125"), ("5", "75"))
SAMPLES = {"valid": VALID, "loss": VALID, "price": (("6", "135"), ("5", "63")),
           "overA": (("7", "125"), ("5", "75")), "overB": (("6", "125"), ("6", "75"))}
RECEIVED = (("8", "6", "1"), ("7", "5", "1"))
REASONS = ("تلف العبوة", "تلف جزء من اللفة")


def setup(f):
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from apps.access_control.services import grant_project_access
    from apps.inventory.models import Material
    from apps.projects.models import Party, Project, WorkNode
    from tests.test_s1_05_http import make_employee, make_grantor

    db = f.db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_dg_[0-9a-f]{12}", db["NAME"])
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
    project = Project.objects.get(code="DEMO-A")
    vendor = Party.objects.create(code="SYN-DG", name="Synthetic supplier", identity_kind="EXTERNAL")
    grantor = make_grantor()
    f.password = token_hex(24)
    s = f.ticket = dict(database=name, oid=oid, nonce=str(uuid4()), role="dg_web",
                        project=str(project.pk), supplier=str(vendor.pk), purchase=str(uuid4()),
                        purchase_ref="SYN-DIRECT-116", reason="شراء محلي لاحتياج عاجل في العينة",
                        permit_ref="SYN-PRIOR-116", receipt=str(uuid4()), receipt_ref="SYN-REC-116",
                        invoice=str(uuid4()), number="SYN-INV-116", lines=[])
    for label, role in (("buyer", "OPERATOR"), ("inspector", "OPERATOR"),
                        ("accountant", "VIEWER"), ("manager", "MANAGER")):
        user = make_employee("dg-"+label)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        setattr(f, label, user)
        s[label] = user.pk
        grant_project_access(actor=grantor, user=user, project=project, role=role)
    for code, unit, qty, price in (("SYN-DG-A", "قطعة", "10", "125"), ("SYN-DG-B", "متر", "8", "75")):
        node = WorkNode.objects.create(project=project, parent=WorkNode.objects.get(project=project, code="A-SCOPE"),
            parent_type="SCOPE", node_type="ITEM", code=code, name=code, unit=unit)
        material = Material.objects.create(code=code, name=code, base_unit=unit, valuation_method="DEMO_METHOD")
        row = str(uuid4())
        s["lines"].append(dict(line=str(uuid4()), row=row, coverage="COV-"+row, node=str(node.pk),
                               material=str(material.pk), code=code, unit=unit, quantity=qty, price=price))


def originals(f):
    """Generate each PDF and the corresponding input from a single immutable sample."""
    s = f.ticket
    printer = f.browser.new_page()

    def document(title, ref, rows):
        printer.set_content(f"<h1>{title} / {ref}</h1><p>Synthetic supplier / {s['purchase_ref']}</p>"
                            + "".join(f"<p>{line['code']} ({line['unit']}) {data}</p>"
                                      for line, data in zip(s["lines"], rows, strict=True)))
        return printer.pdf()

    f.purchase_pdf = document("Recorded DIRECT purchase / "+s["permit_ref"], s["purchase_ref"],
                              [f"{l['quantity']} x {l['price']} EGP" for l in s["lines"]])
    s["purchase_digest"] = sha256(f.purchase_pdf).hexdigest()
    # The commissioning evidence binds the exact prior DIRECT scope. It is
    # independent of the channel explanation and of whoever records it later.
    permit = {key: s[key] for key in ("permit_ref", "project", "supplier", "purchase", "purchase_ref",
                                      "purchase_digest", "lines")}
    f.permit = json.dumps(dict(permit, currency="EGP", route="DIRECT"), sort_keys=True).encode()
    s["permit_digest"] = sha256(f.permit).hexdigest()
    f.receipt_pdf = document("Received / accepted / rejected", s["receipt_ref"],
                             [" / ".join(row) for row in RECEIVED])
    s["receipt_digest"] = sha256(f.receipt_pdf).hexdigest()
    sample = SAMPLES[f.label]
    f.total = sum(Decimal(q)*Decimal(p) for q, p in sample)
    f.invoice_pdf = document(f"Invoice {f.total} EGP", s["number"], [f"{q} x {p} EGP" for q, p in sample])
    s["original"] = [dict(line=str(uuid4()), quantity=q, price=p) for q, p in sample]
    s["digest"] = sha256(f.invoice_pdf).hexdigest()
    assert len({s[k] for k in ("permit_digest", "purchase_digest", "receipt_digest", "digest")}) == 4
    printer.close()


def install(f, db):
    secret = token_hex(24)
    with db.transaction():
        db.execute(sql.SQL("CREATE ROLE dg_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        db.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO dg_web;
            GRANT UPDATE(last_login,password) ON auth_user TO dg_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO dg_web""")
        db.execute(Path("tests/fixtures/c01b_direct_goods_lab.sql").read_text())
        db.execute("""INSERT INTO dg.anchor(binding,expires) VALUES (%s,clock_timestamp()+interval '1 hour')""",
                   [json.dumps(f.ticket)])
        # The signed commissioning already contains a channel reason. Without
        # the independently pinned artifact it is still insufficient.
        ticket = [json.dumps(f.ticket)]
        assert db.execute("SELECT dg.valid_ticket(%s::jsonb)", ticket).fetchone() == (False,)
        db.execute("INSERT INTO dg.permit(body) VALUES (%s)", [f.permit])
        assert db.execute("SELECT dg.valid_ticket(%s::jsonb)", ticket).fetchone() == (True,)
        db.execute("INSERT INTO dg.original(body) VALUES (%s)", [f.invoice_pdf])
    f.env = dict(DJANGO_SETTINGS_MODULE="config.c01b_direct_goods_lab_settings",
                 ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                 ERP_PRIVATE_ROOT=str(f.private), GUNICORN_CMD_ARGS="--workers=2",
                 POSTGRES_USER="dg_web",
                 POSTGRES_PASSWORD=secret,
                 DG_COMMISSION=signing.dumps(f.ticket, salt="dg-lab"))
    assert db.execute("SELECT to_regnamespace('fo'),to_regnamespace('gr'),to_regnamespace('ti')").fetchone() == (
        None, None, None)
    rights(db)
    counts(db, 0, 0)
    print("PASS separate prior evidence and channel reason, zero purchase, receipt and invoice rows")


def rights(db):
    assert not db.execute("""SELECT rolname FROM pg_roles r WHERE rolname ~ '^dg_' AND (
          has_function_privilege(r.oid,'purch_match_invoice(uuid,integer)','EXECUTE')
          OR EXISTS (SELECT FROM pg_class t WHERE t.relkind='r' AND t.relnamespace='public'::regnamespace
               AND t.relname ~ '^(purchasing_|accounting_|inventory_|costing_)'
               AND t.relname NOT IN ('purchasing_receiptevidence','purchasing_receiptline',
                                     'purchasing_purchaseevidence','purchasing_purchaseline')
               AND (has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE')
                    OR has_table_privilege(r.oid,t.oid,'DELETE,TRUNCATE'))))""").fetchall()


def counts(db, purchase, receipt):
    tables = (*fo.SOURCES, "dg.document", "dg.allowed", "dg.event", "purchasing_supplierinvoice",
              "purchasing_invoiceline", "purchasing_matchdecision", "purchasing_matchallocation")
    actual = [db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(*t.split(".")))).fetchone()[0]
              for t in tables]
    assert actual == [purchase, 2*purchase, receipt, 2*receipt, purchase+receipt, 2*(purchase+receipt), 0, 0, 0, 0, 0], actual


def snapshot(db, *, include_events=True):
    # Capture all rows in a single SQL statement, including file bytes, manifests and access.
    tables = db.execute("""SELECT schemaname,tablename FROM pg_tables
        WHERE (schemaname='dg' AND (%s OR tablename<>'event')) OR (schemaname='public' AND
          tablename ~ '^(purchasing_|accounting_|inventory_|costing_|treasury_|projects_)')
        ORDER BY schemaname,tablename""", [include_events]).fetchall()
    assert {"purchasing_matchallocation", "purchasing_matchdecision", "purchasing_supplierinvoice",
            "purchasing_invoiceline", "accounting_ledgerposting", "accounting_suppliermovement",
            "inventory_stockmovement", *fo.SOURCES} <= {t for _, t in tables}
    query = sql.SQL(" UNION ALL ").join(sql.SQL(
        "SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t"
    ).format(sql.Literal(schema+"."+name), sql.Identifier(schema, name)) for schema, name in tables)
    result = dict(db.execute(query).fetchall())
    assert {"dg.permit", "dg.original", "dg.document", "dg.allowed"} <= result.keys()
    return result


def late_failure(f, db, page, kind, params, pdf):
    before = snapshot(db)
    # The nontransactional counter proves the failure was reached *after*
    # the whole document, its hash and both authorised rows were visible.
    db.execute("""CREATE SEQUENCE dg.rollback_seen;
        CREATE FUNCTION dg.abort_complete() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF (SELECT count(*) FROM dg.allowed WHERE kind=NEW.kind)=2
             AND EXISTS (SELECT FROM dg.document WHERE kind=NEW.kind
                         AND manifest IS NOT NULL AND encode(sha256(body),'hex')=digest)
          THEN PERFORM nextval('dg.rollback_seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION dg.abort_complete() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER abort_fixture AFTER INSERT ON dg.allowed
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION dg.abort_complete()""")
    answer = fo.post(page, page.url, params, pdf)
    assert answer == 409, answer
    assert db.execute("SELECT is_called FROM dg.rollback_seen").fetchone() == (True,)
    assert snapshot(db) == before
    db.execute("""DROP TRIGGER abort_fixture ON dg.allowed;
        DROP FUNCTION dg.abort_complete(); DROP SEQUENCE dg.rollback_seen""")
    print("PASS late failure", kind, "after PDF and both grants, exact rollback", len(before), "tables")


def record(f, db, kind):
    s = f.ticket
    buyer = kind == "purchase"
    actor, form, status = ("buyer", "record", "RECORDED") if buyer else ("inspector", "inspect", "INSPECTED")
    page = fo.login(f, f.origin, getattr(f, actor))
    expect(page).to_have_url(f.menu)
    page.locator("#"+form+"-link").click()
    fo.status(page, "OPEN")
    url = page.url
    gi.denied(page, [f.detail, f.project_url+("inspect/" if buyer else "record/")])
    fields = {"reference": s[kind+"_ref"]}
    if buyer:
        expect(page.locator("#permit-ref")).to_have_text(s["permit_ref"])
        fields["reason"] = s["reason"]
        for i, line in enumerate(s["lines"], 1):
            fields.update({f"q{i}": line["quantity"], f"p{i}": line["price"]})
    else:
        expect(page.locator("#purchase-ref")).to_have_text(s["purchase_ref"])
        for i, (row, reason) in enumerate(zip(RECEIVED, REASONS, strict=True), 1):
            fields[f"reason{i}"] = reason
            for name, amount in zip(("received", "accepted", "rejected"), row, strict=True):
                fields[name+str(i)] = amount
    for name, value in fields.items():
        field = page.locator(f"[name={name}]")
        expect(field).to_have_value("")
        field.fill(value)
    params = fo.form(page)
    pdf = getattr(f, kind+"_pdf")
    if f.label == "valid":
        late_failure(f, db, page, kind, params, pdf)
    path = f.private.parent/(kind+".pdf")
    path.write_bytes(pdf)
    page.locator("[name=pdf]").set_input_files(path)
    page.locator("#"+form+" button").click()
    fo.status(page, status)
    expect(page.locator("#"+kind+"-ref")).to_have_text(s[kind+"_ref"])
    counts(db, 1, int(not buyer))
    if buyer:
        assert db.execute("""SELECT route,project_id::text,supplier_id::text,document_reference,currency
            FROM purchasing_purchaseevidence WHERE id=%s""", [s["purchase"]]).fetchall() == [
                ("DIRECT", s["project"], s["supplier"], s["purchase_ref"], "EGP")]
    manifest, = db.execute("SELECT manifest FROM dg.document WHERE kind=%s", [kind]).fetchone()
    assert manifest["id"] == s[kind] and manifest["version"] == 1
    assert manifest["digest"] == s[kind+"_digest"] and manifest["permit_digest"] == s["permit_digest"]
    assert [row["purchase_line"] for row in manifest["rows"]] == [l["line"] for l in s["lines"]]
    if not buyer:
        assert [row["receipt_line"] for row in manifest["rows"]] == [l["row"] for l in s["lines"]]
        assert all("pending" not in row for row in manifest["rows"])
    saved = snapshot(db)
    assert fo.post(page, url, params, pdf) == 302
    for change in ({"reference": "SYN-OTHER"}, {"p2": "74"} if buyer else {"accepted2": "4"}):
        assert fo.post(page, url, params | change, pdf) == 409
    assert fo.post(page, url, params, f.invoice_pdf) == 409
    assert snapshot(db) == saved
    change_access(f, db, actor, False)
    assert fo.post(page, url, params, pdf) == 404
    gi.denied(page, [url])
    after = snapshot(db)
    assert after.pop("dg.anchor") != saved.pop("dg.anchor") and after == saved
    assert db.execute("""SELECT id::text,version,actor,accountant,body,digest
        FROM dg.document WHERE kind=%s""", [kind]).fetchall() == [
            (s[kind], 1, s[actor], s["accountant"], pdf, s[kind+"_digest"])]
    print("PASS", kind, "browser commit once, identical replay, reference/value/file conflict, withdrawn 404")


def change_access(f, db, target, active, waiting=None):
    assert target in ("buyer", "inspector", "manager", "purchase", "receipt")
    with db.transaction():
        db.execute("SELECT erp_lock_authorization()")
        db.execute("SELECT id FROM projects_project WHERE id=%s FOR NO KEY UPDATE", [f.ticket["project"]])
        db.execute("SELECT singleton FROM dg.anchor FOR UPDATE")
        db.execute("SELECT kind FROM dg.document ORDER BY kind FOR SHARE")
        db.execute("SELECT line FROM dg.allowed ORDER BY kind,line FOR UPDATE")
        db.execute("SELECT id FROM dg.event ORDER BY id FOR UPDATE")
        if target in ("purchase", "receipt"):
            params = [target, f.ticket["lines"][1]["line"]]
            if active:
                db.execute("INSERT INTO dg.allowed(kind,line) VALUES(%s,%s)", params)
            else:
                assert db.execute("DELETE FROM dg.allowed WHERE kind=%s AND line=%s", params).rowcount == 1
        else:
            assert db.execute(sql.SQL("UPDATE dg.anchor SET {}=%s").format(
                sql.Identifier(target+"_active")), [active]).rowcount == 1
        if waiting:
            waiting.evaluate("""() => {
              const form=document.querySelector('#decision');
              window.pending=fetch(location.href,{method:'POST',
                body:new FormData(form,form.querySelector('button[value=review]'))}).then(r=>r.status);
            }""")
            pid = fo.blocked(db, "dg_web", db.info.backend_pid)
    if waiting:
        status = waiting.evaluate("window.pending")
        assert status == (404 if target == "manager" else 409), status
        print("PASS blocked dg_web", pid, "withdrawn", target, "decision HTTP", status)


def docs(f, page):
    s = f.ticket
    for key in ("purchase_ref", "receipt_ref", "permit_ref"):
        expect(page.locator("#"+key.replace("_", "-"))).to_have_text(s[key])
    expect(page.locator("#channel-reason")).to_have_text(s["reason"])
    for n, amounts in enumerate(RECEIVED, 1):
        for field, amount in zip(("received", "accepted", "rejected", "pending"), amounts+("1",), strict=True):
            expect(page.locator(f"#{field}{n}")).to_have_text(amount)
        expect(page.locator(f"#available{n}")).to_have_text(amounts[1])
    urls = []
    for kind in ("purchase", "receipt", "invoice"):
        link = page.locator("#"+kind+"-pdf")
        url = f.origin+link.get_attribute("href")
        body = getattr(f, kind+"_pdf")
        assert sha256(body).hexdigest() in url
        with page.context.expect_event("response", predicate=lambda r: r.url == url) as opened:
            link.click()
        assert opened.value.status == 200
        response = page.request.get(url)
        assert response.body() == body and "no-store" in response.headers["cache-control"]
        urls.append(url)
    return urls


def audit(f, db, stages):
    s = f.ticket
    events = db.execute("""SELECT id::text,previous::text,invoice::text,actor,status,evidence,items,note,reason
        FROM dg.event ORDER BY created_at""").fetchall()
    assert [e[4] for e in events] == stages
    previous = None
    for ident, parent, invoice, actor, status, proof, items, note, reason in events:
        assert parent == previous and invoice == s["invoice"]
        previous = ident
        assert actor == (f.manager.pk if status in ("RETURNED", "REVIEWED") else f.accountant.pk)
        assert proof == events[0][5] and items == events[0][6]
        assert proof["channel_reason"] == s["reason"] and proof["permit_ref"] != s["reason"]
        assert proof["invoice_digest"] == s["digest"]
        for key in ("permit_ref", "permit_digest", "purchase_digest", "receipt_digest"):
            assert proof[key] == s[key]
        for kind in ("purchase", "receipt"):
            assert proof[kind+"_id"] == s[kind] and proof[kind+"_version"] == 1
        for index, (item, pin, orig) in enumerate(zip(items, s["lines"], s["original"], strict=True)):
            assert "pending" not in item and "pending" not in proof["rows"][index]
            assert item["invoice_line"] == orig["line"] and item["purchase_line"] == pin["line"]
            assert item["receipt_line"] == pin["row"] and item["coverage"] == pin["coverage"]
            assert item["entered_qty"] == item["original_qty"] == orig["quantity"]
            assert item["entered_price"] == item["original_price"] == orig["price"]
            assert item["price"] == pin["price"] and item["available"] == RECEIVED[index][1]
            assert item["valid"] == (SAMPLES[f.label][index] == VALID[index])
    return events


def invoice(f, db):
    page = gi.open_invoice(f, f.accountant, "EMPTY")
    urls = docs(f, page)
    for n, (qty, price) in enumerate(SAMPLES[f.label], 1):
        expect(page.locator(f"[name=q{n}]")).to_have_value(qty)
        expect(page.locator(f"[name=p{n}]")).to_have_value(price)
    gi.save(page, note="INDEX-01")
    assert Decimal(page.locator("#total").inner_text()) == f.total
    assert list(map(Decimal, page.locator(".difference").all_inner_texts())) == [0, 0]
    if f.label not in ("valid", "loss"):
        blind = fo.login(f, f.origin, f.manager)
        expect(blind).to_have_url(f.menu)
        if f.label == "price":
            assert f.total == 1125
            for n, diff in enumerate(("+60", "-60"), 1):
                expect(page.locator(f"#purchase-difference{n}")).to_have_text(diff)
                expect(page.locator(f"#problem{n}")).to_have_text("السعر يختلف عن سند الشراء")
            print("PASS price variances +60/-60 EGP vs purchase, zero differences vs invoice PDF")
            invalid = {1, 2}
        else:
            bad = 1 if f.label == "overA" else 2
            expect(page.locator(f"#problem{bad}")).to_have_text("الكمية تتجاوز المتاح للفوترة")
            invalid = {bad}
        gi.invalid(f, page, blind, urls, invalid)
        audit(f, db, ["DRAFT"])
        print("PASS", f.label, SAMPLES[f.label], "total", f.total, "original matches; send 409 manager hidden")
        return
    assert f.total == 1125
    send = gi.values(page, "send", "send")
    page.locator("#send button").click()
    expect(page).to_have_url(f.menu)
    assert fo.post(page, f.detail, send) == 302
    director = gi.open_invoice(f, f.manager, "SUBMITTED")
    assert docs(f, director) == urls
    stages = ["DRAFT", "SUBMITTED"]
    submitted = audit(f, db, stages)
    expect(director.locator("#version")).to_have_text(submitted[-1][0])
    stale = gi.values(director, "decision", "review")
    reason = "راجع الأصول وصحح مرجع الفهرسة"
    assert fo.post(director, f.detail, stale | {"action": "return"}) == 400
    if f.label == "loss":
        change_access(f, db, "manager", False, director)
        assert fo.post(director, f.detail, stale | {"action": "return", "reason": reason}) == 404
        gi.denied(director, [f.detail, *urls])
        change_access(f, db, "manager", True)
        director.reload()
        for kind in ("purchase", "receipt"):
            change_access(f, db, kind, False, director)
            assert audit(f, db, stages) == submitted
            director.reload()
            expect(director.locator("#version")).to_have_text(submitted[-1][0])
            expect(director.locator("button[value=review],article,#total")).to_have_count(0)
            gi.denied(director, urls)
            gi.denied(page, urls)
            if kind == "purchase":
                change_access(f, db, kind, True)
                director.reload()
                assert docs(f, director) == urls
    director.locator("[name=reason]").fill(reason)
    back = gi.values(director, "decision", "return")
    director.locator("button[value=return]").click()
    expect(director).to_have_url(f.menu)
    assert fo.post(director, f.detail, back) == 302
    stages.append("RETURNED")
    assert audit(f, db, stages)[-1][8] == reason
    if f.label == "loss":
        change_access(f, db, "receipt", True)
        assert fo.post(director, f.detail, stale) == 409
        restored = gi.open_invoice(f, f.accountant, "RETURNED")
        assert docs(f, restored) == urls
        audit(f, db, stages)
        print("PASS shared PDFs withheld, no partial totals, reasoned return on loss, same sources, stale 409")
        return
    corrected = gi.open_invoice(f, f.accountant, "RETURNED")
    expect(corrected.locator("#reason")).to_have_text(reason)
    assert docs(f, corrected) == urls
    gi.save(corrected, note="INDEX-02")
    corrected.locator("#send button").click()
    expect(corrected).to_have_url(f.menu)
    assert fo.post(director, f.detail, stale) == 409
    current = gi.open_invoice(f, f.manager, "SUBMITTED")
    assert docs(f, current) == urls
    expect(current.locator("#note")).to_have_text("INDEX-02")
    version = current.locator("#version").inner_text()
    action = gi.values(current, "decision", "review")
    current.locator("button[value=review]").click()
    fo.status(current, "REVIEWED")
    assert fo.post(current, f.detail, action) == 302
    assert fo.post(current, f.detail, action | {"action": "return", "reason": reason}) == 409
    events = audit(f, db, stages+["DRAFT", "SUBMITTED", "REVIEWED"])
    assert events[-1][1] == version and [e[7] for e in events] == ["INDEX-01"]*3+["INDEX-02"]*3
    print("PASS DIRECT 1125 EGP same invoice, three originals, six linked events, one review; stale 409 replay 302")
    print("SHA256 permit/purchase/receipt/invoice",
          *(f.ticket[k] for k in ("permit_digest", "purchase_digest", "receipt_digest", "digest")))


def run():
    if not __debug__ or len(sys.argv) != 2 or sys.argv[1] not in SAMPLES:
        raise SystemExit("Use the isolated runner with assertions enabled")
    django.setup()
    with TemporaryDirectory() as folder, sync_playwright() as driver:
        f = SimpleNamespace(private=Path(folder)/"private", label=sys.argv[1])
        f.private.mkdir(mode=0o700)
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version, f.label)
        owner_db(lambda: setup(f))()
        originals(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            install(f, db)
            if f.label == "valid":
                for invalid in ({"DG_COMMISSION": ""}, {"POSTGRES_USER": f.db["USER"]}):
                    probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                                           env=os.environ | f.env | invalid, capture_output=True)
                    assert probe.returncode and b"ImproperlyConfigured" in probe.stderr
                print("PASS missing commission and wrong runtime role refused")
            with staging(f.env) as (f.origin, owner):
                f.menu = f.origin+MENU
                f.project_url = f.menu+f.ticket["project"]+"/"
                f.detail = f.project_url+f.ticket["invoice"]+"/"
                assert f.browser.new_context(ignore_https_errors=True).request.get(owner+MENU).status == 404
                record(f, db, "purchase")
                if f.label == "valid":
                    early = gi.open_invoice(f, f.accountant, "EMPTY")
                    expect(early.locator("#save, #send, article, #invoice-pdf")).to_have_count(0)
                    gi.denied(early, [f.project_url+"inspect/", f.project_url+"record/"])
                    early.context.close()
                record(f, db, "receipt")
                baseline = snapshot(db, include_events=False)
                invoice(f, db)
                assert snapshot(db, include_events=False) == baseline
                assert not any(baseline["public.purchasing_"+table] for table in
                               ("supplierinvoice", "invoiceline", "matchdecision", "matchallocation"))
                print("PASS", f.label, len(baseline), "tables stable after source; zero invoice/match/allocation")
            rights(db)
            assert not list(f.private.rglob("*.tmp"))
        f.browser.close()


if __name__ == "__main__":
    run()

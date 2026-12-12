"""C01-B disposable pre-invoice reader. All provisioning happens outside HTTP."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, STAFF, OWNER, staging

ROOT = "/employees/preinvoice-goods/"


def setup():
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Party, Project
    from apps.purchasing.models import PurchaseEvidence, PurchaseLine
    from tests.test_s1_05_http import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_gr_[0-9a-f]{12}", db["NAME"])
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),oid,pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, oid, owner, host, port, pg, count = c.fetchone()
        assert (name, owner, host, port, pg // 10000, count) == (db["NAME"], db["USER"], "127.0.0.1", 5432, 18, 0)
    print("Fresh PG", pg, "OID", oid, "loopback, empty")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    project, other = (Project.objects.get(code=code) for code in ("DEMO-A", "DEMO-B"))
    supplier = Party.objects.create(code="SYN-GR", name="Synthetic supplier", identity_kind="EXTERNAL")
    grantor = make_grantor()
    password = token_hex(24)
    users = {}
    for label in ("accountant", "colleague", "manager", "foreign"):
        user = make_employee("gr-" + label)
        user.set_password(password)
        user.save(update_fields=["password"])
        users[label] = user
        grant_project_access(actor=grantor, user=user, project=other if label == "foreign" else project,
                             role="MANAGER" if label == "manager" else "VIEWER")
    grant_project_access(actor=grantor, user=users["accountant"], project=other, role="VIEWER")

    def purchase(route, ref):
        return PurchaseEvidence.objects.create(project=project, supplier=supplier, identity=ref,
                                                document_reference=ref, route=route, currency="EGP")

    formal, direct = purchase("FORMAL", "PO-SYN-17"), purchase("DIRECT", "DIRECT-SYN-19")
    lines = {}
    for key, order, no, qty, unit in [("A", formal, 1, 100, "م²"), ("B", formal, 2, 20, "قطعة"),
                                      ("D", direct, 1, 10, "قطعة")]:
        lines[key] = PurchaseLine.objects.create(purchase=order, number=no, kind="GOODS",
            item_code="SYN-" + key, quantity=qty, unit=unit, unit_price=1)
    scope = dict(database=name, oid=oid, nonce=token_hex(24), project=str(project.pk), supplier=str(supplier.pk),
                 formal=str(formal.pk), direct=str(direct.pk), accountant=users["accountant"].pk,
                 manager=users["manager"].pk)
    secrets = {name: token_hex(24) for name in ("gr_plain", "gr_web")}
    with transaction.atomic(), connection.cursor() as c:
        c.execute("CREATE ROLE gr_reader NOLOGIN")
        for role, secret in secrets.items():
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(secret)))
        c.execute("""
            GRANT SELECT ON auth_user,auth_group,auth_user_groups,projects_project,
                access_control_projectaccess TO gr_web,gr_plain;
            GRANT SELECT ON test_transactions_testtransaction TO gr_plain;
            GRANT UPDATE(last_login,password) ON auth_user TO gr_web,gr_plain;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO gr_web,gr_plain;
        """)
        c.execute(Path("tests/fixtures/c01b_goods_receipt_lab.sql").read_text())
        c.execute("INSERT INTO gr.commission(binding,expires,active) VALUES (%s,clock_timestamp()+interval '1 hour',true)",
                  [json.dumps(scope)])
        c.executemany("INSERT INTO gr.allowed_line VALUES (%s)", [(line.id,) for line in lines.values()])
        # Pre-existing synthetic approval with manager provenance, not a route-name inference.
        c.execute("""INSERT INTO gr.route(purchase,approval,manager,approved_on)
                     SELECT %s,'APP-SYN-17',user_id,'2026-01-04' FROM access_control_projectaccess
                     WHERE project_id=%s AND user_id=%s AND role='MANAGER' AND active""",
                  [formal.pk, project.pk, users["manager"].pk])
        assert c.rowcount == 1
    for role, secret in secrets.items():
        with runtime_connection(db, role, secret) as conn:
            assert not conn.execute("""SELECT relname FROM pg_class WHERE relkind IN ('r','p')
                AND relnamespace IN ('public'::regnamespace,'gr'::regnamespace)
                AND relname NOT IN ('django_session','auth_user')
                AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
            assert conn.execute("""SELECT has_schema_privilege('gr','USAGE'),
                      has_function_privilege((SELECT oid FROM pg_proc WHERE pronamespace='gr'::regnamespace
                          AND proname='read_receipts'),'EXECUTE'),
                      has_table_privilege('purchasing_receiptline','SELECT'),
                      has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE')""").fetchone() == (
                          role == "gr_web", role == "gr_web", False, False)
            routines = conn.execute("""SELECT proname FROM pg_proc WHERE pronamespace='public'::regnamespace
                AND provolatile='v' AND prorettype<>'trigger'::regtype AND has_function_privilege(oid,'EXECUTE')
                AND proname ~ '^(purch_|acc_|inventory_|cost_)'""").fetchall()
            assert not routines, routines
    print("No web business DML, no direct receipt SELECT, ordinary role denied lab reader")
    return db, scope, other, lines, users, password, secrets


class Fixture:
    """One trusted fixture operator, separate from the web process."""
    def __init__(self, db, lines, browser):
        self.db, self.lines = db, lines
        self.printer = browser.new_page()

    def pdf(self, title, body):
        self.printer.set_content(f'<main dir="rtl"><h1>{title}</h1><p>عينة اصطناعية</p>{body}</main>')
        return self.printer.pdf()

    def receive(self, ref, day, entries):
        from apps.purchasing.models import ReceiptEvidence, ReceiptLine

        @owner_db
        def source():
            receipt = ReceiptEvidence.objects.create(purchase_id=self.lines[entries[0][0]].purchase_id,
                                                       document_reference=ref)
            for key, qty, accepted, rejected, unit in entries:
                line = self.lines[key]
                ReceiptLine.objects.create(purchase_line=line, receipt=receipt, unit=unit or line.unit,
                    coverage_reference=f"COV-{ref}-{key}", received=qty, accepted=accepted, rejected=rejected)
            return receipt.id

        pk = source()
        self.db.execute("INSERT INTO gr.document VALUES (%s,%s)", [pk, day])
        return pk

    def revision(self, receipt, version, *, incomplete=False):
        rows = self.db.execute("""SELECT l.purchase_id,l.id,r.receipt_id,r.id,r.coverage_reference,
            l.item_code,r.received,r.accepted,r.rejected,r.unit,h.document_reference,d.recorded_on
            FROM purchasing_receiptline r JOIN purchasing_purchaseline l ON l.id=r.purchase_line_id
            JOIN purchasing_receiptevidence h ON h.id=r.receipt_id JOIN gr.document d ON d.receipt=h.id
            WHERE r.receipt_id=%s ORDER BY l.number""", [receipt]).fetchall()
        manifest = {str(row[3]): list(map(str, row[:5])) for row in rows}
        if incomplete:
            manifest.pop(str(rows[-1][3]))
        body = self.pdf(f"{rows[0][10]} / R{version} / {rows[0][11]}", "".join(
            f"<p>{r[4]} | {r[5]} | الوارد {r[6]} {r[9]} | المقبول {r[7]} | المرفوض {r[8]}</p>" for r in rows))
        digest = sha256(body).hexdigest()
        with self.db.transaction():
            self.db.execute("INSERT INTO gr.revision VALUES (%s,%s,%s,%s,%s,%s)",
                            [receipt, version, version-1 or None, json.dumps(manifest), body, digest])
            self.db.execute("""INSERT INTO gr.effective VALUES (%s,%s)
                         ON CONFLICT(receipt) DO UPDATE SET version=excluded.version""", [receipt, version])
            for row in rows:
                self.db.execute("""INSERT INTO gr.allowed_row VALUES (%s,%s,%s)
                    ON CONFLICT(id) DO UPDATE SET version=excluded.version""", [row[3], receipt, version])
        return digest


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    from django.core import signing

    db, scope, other, lines, users, password, secrets = setup()
    ordinary = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                    ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="gr_plain", POSTGRES_PASSWORD=secrets["gr_plain"])
    lab = ordinary | dict(DJANGO_SETTINGS_MODULE="config.c01b_goods_receipt_lab_settings",
                          POSTGRES_USER="gr_web", POSTGRES_PASSWORD=secrets["gr_web"],
                          GR_COMMISSION=signing.dumps(scope, salt="c01b-goods"))
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as audit, sync_playwright() as driver:
        audit.autocommit = True
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)
        fixture = Fixture(audit, lines, browser)
        first = fixture.receive("REC-1", "2026-01-06", [("A", 55, 40, 10, None), ("B", 8, 6, 0, None)])
        direct = fixture.receive("REC-D", "2026-01-07", [("D", 6, 5, 1, None)])
        r1, rd = fixture.revision(first, 1), fixture.revision(direct, 1)
        proof = fixture.pdf("DIRECT-SYN-19", "<p>شراء مباشر لصيانة عاجلة • SYN-D • عشر قطع</p>")
        proof_hash = sha256(proof).hexdigest()
        audit.execute("INSERT INTO gr.route(purchase,reason,original,digest,direct_line) VALUES (%s,%s,%s,%s,%s)",
                      [scope["direct"], "صيانة عاجلة", proof, proof_hash, lines["D"].pk])

        def login(label):
            page = browser.new_context(ignore_https_errors=True).new_page()
            page.set_default_timeout(5000)
            page.goto(origin + LOGIN)
            page.locator('[name=username]').fill(users[label].username)
            page.locator('[name=password]').fill(password)
            page.locator('button[type=submit]').click()
            return page

        with staging(ordinary) as (origin, _), unchanged(audit, "ordinary profile"):
            plain = login("accountant")
            expect(plain).to_have_url(origin + "/employees/projects/")
            assert plain.request.get(origin + ROOT).status == 404
            assert plain.request.get(origin + ROOT + scope["project"] + "/" + str(lines["A"].pk) + "/").status == 404
            plain.context.close()
            print("Ordinary profile login OK, lab menu absent")
        with staging(lab) as (origin, owner):
            cycle(audit, fixture, login, origin, owner, scope, other, first, r1, rd, proof_hash)
        browser.close()


def snapshot(db):
    names = [name for name, in db.execute("""SELECT tablename FROM pg_tables
        WHERE schemaname='public' AND tablename ~ '^(purchasing_|inventory_|accounting_)' ORDER BY tablename""")]
    assert {"purchasing_supplierinvoice", "purchasing_receiptline", "purchasing_matchallocation",
            "inventory_stockmovement", "accounting_ledgerposting", "accounting_suppliermovement"} <= set(names)
    query = sql.SQL(" UNION ALL ").join(
        sql.SQL("SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t").format(
            sql.Literal(name), sql.Identifier(name)) for name in names)
    data = dict(db.execute(query).fetchall())
    assert {k for k, v in data.items() if v} == {
        "purchasing_purchaseevidence", "purchasing_purchaseline",
        "purchasing_receiptevidence", "purchasing_receiptline"}
    return data


@contextmanager
def unchanged(db, label):
    before = snapshot(db)
    yield
    assert snapshot(db) == before
    print("PASS", label, "unchanged business tables", len(before))


def cycle(db, fixture, login, origin, owner, scope, other, first, r1, rd, proof_hash):
    menu = origin + ROOT
    project = menu + scope["project"] + "/"
    paths = {key: project + str(line.pk) + "/" for key, line in fixture.lines.items()}
    normal_a, normal_b = [75, 55, 15, 5, 25], [8, 6, 0, 2, 12]

    def totals(key, values):
        assert page.url == paths[key]
        if values is None:
            expect(page.locator("#unknown")).to_contain_text("غير قابل للتحقق")
            expect(page.locator("#totals")).to_have_count(0)
        else:
            expect(page.locator("#totals td")).to_have_text(list(map(str, values)))

    def follow(key, values):
        assert page.goto(project).status == 200
        page.get_by_role("link").filter(has_text="SYN-" + key).click()
        totals(key, values)

    def pdf(link, expected):
        path = origin + link.get_attribute("href")
        head = page.request.head(path)
        assert head.status == 200 and not head.body()
        response = page.request.get(path)
        assert response.status == 200 and response.headers["content-type"] == "application/pdf"
        assert "no-store" in response.headers["cache-control"]
        assert sha256(response.body()).hexdigest() == expected
        print("PDF matched", expected)
        return path

    def open_pdf(link):
        # Follow the actual target=_blank anchor in Chromium as well as checking
        # bytes with the same context's HTTP client (independent of PDF viewer).
        path = origin + link.get_attribute("href")
        with page.context.expect_event("response", predicate=lambda r: r.url == path) as opened:
            link.click()
        assert opened.value.status == 200 and opened.value.headers["content-type"] == "application/pdf"

    def refused(client, *urls):
        for url in urls:
            assert client.request.get(url).status == 404, url
            assert client.request.head(url).status == 404, url

    with unchanged(db, "fresh menu and shared receipt A=55/40/10/5/45 B=8/6/0/2/12"):
        page = login("accountant")
        expect(page).to_have_url(menu)
        page.locator("a").click()
        expect(page).to_have_url(project)
        follow("A", [55, 40, 10, 5, 45])
        expect(page.locator("#ordered")).to_have_text("100")
        expect(page.locator("main")).to_contain_text("APP-SYN-17")
        expect(page.locator("article")).to_contain_text("2026-01-06")
        expect(page.locator("article")).to_contain_text("COV-REC-1-A")
        expect(page.locator("article td")).to_have_text(["55", "40", "10", "5"])
        open_pdf(page.locator("article a"))
        old = pdf(page.locator("article a"), r1)
        follow("B", normal_b)
        expect(page.locator("#ordered")).to_have_text("20")
        expect(page.locator("article")).to_contain_text("COV-REC-1-B")
        pdf(page.locator("article a"), r1)
        b_before = page.locator("article").inner_text()
        assert page.request.head(project).status == page.request.head(paths["B"]).status == 200
        token = next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")
        for url in (menu, project, paths["A"], old):
            assert page.request.post(url, headers={"Referer": url, "X-CSRFToken": token}).status == 405

    with unchanged(db, "independent direct purchase proof and receipt"):
        follow("D", [6, 5, 1, 0, 4])
        expect(page.locator("main")).to_contain_text("صيانة عاجلة")
        assert "PO-SYN" not in page.content() and proof_hash != rd
        open_pdf(page.locator("#direct"))
        direct_url = pdf(page.locator("#direct"), proof_hash)
        pdf(page.locator("article a"), rd)
        refused(page, direct_url.replace(paths["D"], paths["A"]), old.replace(paths["A"], paths["D"]))

    with unchanged(db, "other project, unnamed viewer, foreign viewer, owner host"):
        for label in ("colleague", "foreign"):
            client = login(label)
            refused(client, menu, project, paths["A"], old, direct_url)
            client.context.close()
        refused(page, *(url.replace(scope["project"], str(other.pk)) for url in (project, paths["A"], old)))
        refused(page, *(url.replace(origin, owner) for url in (menu, project, paths["A"], old)))

    second = fixture.receive("REC-2", "2026-01-09", [("A", 20, 15, 5, None)])
    with unchanged(db, "unregistered receipt not dropped from line completeness"):
        follow("A", None)
        assert "REC-2" not in page.content() and str(second) not in page.content()
        expect(page.locator("article td")).to_have_text(["55", "40", "10", "5"])
        follow("B", normal_b)

    second_hash = fixture.revision(second, 1)
    with unchanged(db, "second receipt A=75/55/15/5/25 B unchanged"):
        follow("A", normal_a)
        expect(page.locator("article")).to_have_count(2)
        expect(page.locator("article").last).to_contain_text("2026-01-09")
        expect(page.locator("article").last.locator("td")).to_have_text(["20", "15", "5", "0"])
        later = pdf(page.locator("article a").last, second_hash)
        follow("B", normal_b)
        assert page.locator("article").inner_text() == b_before
        expect(page.locator("article")).to_have_count(1)

    # Remove the row's permission while the second versioned record still exists.
    hidden = db.execute("DELETE FROM gr.allowed_row WHERE receipt=%s RETURNING id", [second]).fetchone()[0]
    with unchanged(db, "authorized subset is not a total"):
        follow("A", None)
        assert all(x not in page.content() for x in ("REC-2", str(second), str(hidden), second_hash))
        expect(page.locator("article")).to_have_count(1)
        refused(page, later)
        follow("B", normal_b)
    db.execute("INSERT INTO gr.allowed_row VALUES (%s,%s,1)", [hidden, second])

    immutable = snapshot(db)
    r2 = fixture.revision(first, 2)
    assert r2 != r1 and snapshot(db) == immutable
    with unchanged(db, "R1 denied, R2 current, stable coverage and totals"):
        refused(page, old)
        follow("A", normal_a)
        expect(page.locator("article").first).to_contain_text("R2")
        expect(page.locator("article").first).to_contain_text("COV-REC-1-A")
        open_pdf(page.locator("article a").first)
        shared = pdf(page.locator("article a").first, r2)
        follow("B", normal_b)
        shared_b = pdf(page.locator("article a"), r2)
        refused(page, shared.replace(r2, r1))

    db.execute("DELETE FROM gr.allowed_line WHERE line=%s", [fixture.lines["B"].pk])
    with unchanged(db, "whole mixed PDF denied when B alone revoked"):
        refused(page, shared, shared_b, paths["B"])
        page.goto(project)
        assert "SYN-B" not in page.content()
        follow("A", normal_a)
        expect(page.locator("article").first.locator("a")).to_have_count(0)
        assert "COV-REC-1-B" not in page.content()
        pdf(page.locator("article a").last, second_hash)
    db.execute("INSERT INTO gr.allowed_line VALUES (%s)", [fixture.lines["B"].pk])

    db.execute("UPDATE gr.commission SET active=false")
    with unchanged(db, "same authenticated session after independent commission withdrawal"):
        refused(page, menu, project, paths["A"], shared, direct_url)
        assert page.request.get(origin + "/healthz/").status == 200
    db.execute("UPDATE gr.commission SET active=true")
    with unchanged(db, "same session and lab restored"):
        follow("A", normal_a)
        pdf(page.locator("article a").first, r2)

    broken = fixture.revision(first, 3, incomplete=True)
    with unchanged(db, "missing B manifest entry denies PDF and B totals only"):
        follow("B", None)
        follow("A", normal_a)
        expect(page.locator("article").first.locator("a")).to_have_count(0)
        refused(page, shared, shared.replace("/2/", "/3/").replace(r2, broken))
    fixture.revision(first, 4)
    wrong = fixture.receive("REC-UNIT", "2026-01-10", [("A", 1, 1, 0, "قطعة")])
    wrong_hash = fixture.revision(wrong, 1)
    with unchanged(db, "mixed unit denies A totals and wrong PDF only"):
        follow("A", None)
        refused(page, paths["A"] + f"receipt/{wrong}/1/{wrong_hash}/")
        follow("B", normal_b)

    over = fixture.receive("REC-OVER", "2026-01-11", [("D", 5, 5, 0, None)])
    fixture.revision(over, 1)
    with unchanged(db, "over-delivery conflict without negative remainder"):
        follow("D", None)
        expect(page.locator("section")).to_contain_text("الوارد يتجاوز المطلوب")
        follow("B", normal_b)


if __name__ == "__main__":
    run()

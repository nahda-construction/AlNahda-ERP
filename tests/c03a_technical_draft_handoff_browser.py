"""C03-A. The only business commands go through the original #51 HTTPS UI."""
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import urlopen
import ssl
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import LOGIN, STAFF, OWNER, staging
from tests.technical_history_browser import CHECK, PAGE, provision

ROOT = "/employees/technical-drafts/"


def setup():
    from apps.contracts.models import SyntheticTechnicalMeasureAssignment
    from apps.projects.models import Project, WorkNode
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection, transaction
    from apps.access_control.services import grant_project_access
    from tests.test_s1_05_http import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_technical_history_[0-9a-f]{12}", db["NAME"])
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
    grantor = make_grantor()
    password = token_hex(24)
    users = {}
    for label in ("preparer", "checker", "reviewer", "colleague"):
        user = make_employee("td-" + label)
        user.set_password(password)
        user.save(update_fields=["password"])
        users[label] = user
        grant_project_access(actor=grantor, user=user, project=project,
                             role="OPERATOR" if label == "preparer" else "VIEWER")
        if label in ("preparer", "reviewer"):
            grant_project_access(actor=grantor, user=user, project=other, role="VIEWER")
    node = WorkNode.objects.create(project=project, parent=WorkNode.objects.get(project=project, code="A-SCOPE"),
        parent_type="SCOPE", node_type="ITEM", code="SYN-DRAFT-LEAF", name="Synthetic leaf", unit="m²")
    gate = SyntheticTechnicalMeasureAssignment.objects.create(project=project, execution_item=node,
        recorder=users["preparer"], engineer=users["checker"], assignment_reference="SYN-TD-51")
    assert gate.previous == 20
    scope = dict(database=name, oid=oid, role="td_web", nonce=token_hex(24), project=str(project.pk),
                 draft=str(uuid4()), assignment=gate.pk, reference=gate.assignment_reference,
                 item=str(node.pk), unit=gate.unit, preparer=users["preparer"].pk, checker=users["checker"].pk,
                 reviewer=users["reviewer"].pk, subcontract="SYN-TD-CONTRACT", revision="SYN-R1", component="SYN-C1")
    history = "erp_history_" + token_hex(5)
    secrets = {role: token_hex(24) for role in ("td_plain", "td_web", history)}
    provision(connection, db, history, secrets[history])
    with transaction.atomic(), connection.cursor() as c:
        c.execute("CREATE ROLE td_reader NOLOGIN")
        for role in ("td_web", "td_plain"):
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(secrets[role])))
        c.execute("""
            GRANT SELECT ON auth_user,auth_group,auth_user_groups TO td_web,td_plain;
            GRANT SELECT ON projects_project,access_control_projectaccess,test_transactions_testtransaction TO td_plain;
            GRANT UPDATE(last_login,password) ON auth_user TO td_web,td_plain;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO td_web,td_plain;
        """)
        c.execute(Path("tests/fixtures/c03a_technical_draft_handoff_lab.sql").read_text())
        c.execute("INSERT INTO td.anchor(binding,expires,preparer_active,reviewer_active) "
                  "VALUES (%s,clock_timestamp()+interval '1 hour',true,true)", [json.dumps(scope)])
    for role, secret in secrets.items():
        with runtime_connection(db, role, secret) as conn:
            assert conn.execute("""SELECT has_schema_privilege('td','USAGE'),
                has_function_privilege(p.oid,'EXECUTE') FROM pg_proc p
                WHERE p.pronamespace='td'::regnamespace AND proname='read_draft'""").fetchall() == [
                    (role == "td_web", role == "td_web")]
    history_scope = dict(project=scope["project"], oid=oid, entitlement=gate.id, database=name,
                         role=history, port=db["PORT"])
    source = dict(DJANGO_SETTINGS_MODULE="config.technical_history_settings", POSTGRES_USER=history,
                  POSTGRES_PASSWORD=secrets[history],
                  ERP_TECHNICAL_HISTORY_SCOPE=signing.dumps(history_scope, salt="erp.synthetic-technical-history"))
    ordinary = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                    ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="td_plain", POSTGRES_PASSWORD=secrets["td_plain"])
    lab = ordinary | dict(DJANGO_SETTINGS_MODULE="config.c03a_technical_draft_lab_settings",
                          POSTGRES_USER="td_web", POSTGRES_PASSWORD=secrets["td_web"],
                          TD_COMMISSION=signing.dumps(scope, salt="c03a-draft"))
    for change in ({"TD_COMMISSION": ""}, {"TD_COMMISSION": signing.dumps(
            scope | {"reviewer": scope["checker"]}, salt="c03a-draft")}):
        result = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
                                env=os.environ | lab | change, capture_output=True)
        assert result.returncode and b"Dedicated C03-A loopback fixture required" in result.stderr
    print("PASS role isolation, absent/mismatched commission refused")
    return db, scope, other.pk, users, password, source, ordinary, lab


@contextmanager
def history_server(env):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{listener.getsockname()[1]}"
    with TemporaryDirectory() as folder:
        cert, key = (str(Path(folder) / name) for name in ("cert.pem", "key.pem"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert],
                       check=True, capture_output=True)
        with subprocess.Popen([sys.executable, "-m", "gunicorn", "--no-control-socket", "--bind", address,
                               "--certfile", cert, "--keyfile", key, "config.wsgi"], env=os.environ | env) as worker:
            try:
                until = monotonic() + 15
                while True:
                    try:
                        with urlopen("https://" + address + "/healthz/", timeout=2,
                                     context=ssl.create_default_context(cafile=cert, purpose=ssl.Purpose.SERVER_AUTH)) as response:
                            assert response.status == 200
                        break
                    except OSError:
                        if worker.poll() is not None or monotonic() > until:
                            raise
                        sleep(0.1)
                yield "https://" + address
            finally:
                worker.terminate()
                worker.wait(timeout=10)


def snapshot(db):
    names = [name for name, in db.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
        AND tablename ~ '^(contracts_|inventory_|accounting_|costing_|treasury_|purchasing_)' ORDER BY tablename""")]
    assert {"contracts_synthetictechnicalhistorymeasurement", "contracts_synthetictechnicalhistorycheck",
            "inventory_stockmovement", "accounting_ledgerposting", "accounting_suppliermovement"} <= set(names)
    query = sql.SQL(" UNION ALL ").join(
        sql.SQL("SELECT {},jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {} t").format(
            sql.Literal(name), sql.Identifier(name)) for name in names)
    return dict(db.execute(query).fetchall())


@contextmanager
def unchanged(db, label):
    before = snapshot(db)
    yield
    assert snapshot(db) == before
    print("PASS", label, "unchanged tables", len(before))


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    db, s, other, users, password, source, ordinary, lab = setup()
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as audit, sync_playwright() as driver:
        audit.autocommit = True
        browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", browser.version)

        def login(site, label):
            page = browser.new_context(ignore_https_errors=True).new_page()
            page.set_default_timeout(5000)
            page.goto(site + LOGIN)
            page.locator('[name=username]').fill(users[label].username)
            page.locator('[name=password]').fill(password)
            page.locator('button[type=submit]').click()
            return page

        with staging(ordinary) as (site, _), unchanged(audit, "ordinary Staging"):
            page = login(site, "preparer")
            expect(page).to_have_url(site + "/employees/projects/")
            assert page.request.get(site + ROOT).status == 404
            page.context.close()
        with history_server(source) as history, staging(lab) as (origin, owner):
            cycle(audit, s, other, login, origin, owner, history)
        browser.close()


def cycle(db, scope, other, login, origin, owner, history):
    menu = origin + ROOT
    project = menu + scope["project"] + "/"
    draft = project + scope["draft"] + "/"
    baseline = snapshot(db)
    references = ["SYN-TD-FIRST", "SYN-TD-SECOND"]

    def pair_url(measurement, check):
        return f"{draft}source/{measurement}/{check}/"

    def inspect(page, count, label):
        with unchanged(db, label):
            assert page.goto(menu).status == 200
            page.locator("main a").click()
            expect(page).to_have_url(project)
            rows = db.execute("""SELECT m.id,c.id,m.source,m.current,m.recorded_at,c.checked_at,
                m.execution_document_date,m.recorded_by_id,c.checked_by_id
                FROM contracts_synthetictechnicalhistorymeasurement m
                JOIN contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
                WHERE m.assignment_id=%s ORDER BY m.ordinal""", [scope["assignment"]]).fetchall()
            assert len(rows) == count
            if not count:
                expect(page.locator("#draft")).to_have_count(0)
                assert page.request.get(draft).status == 404
                return
            page.locator("#draft").click()
            expect(page).to_have_url(draft)
            expect(page.locator("#identity")).to_have_text(scope["draft"])
            expect(page.locator("article")).to_have_count(count)
            expect(page.locator("form,button")).to_have_count(0)
            total, unit = page.locator("output").inner_text().split()
            assert Decimal(total) == (20 if count == 1 else 35) and unit == scope["unit"]
            for field in ("subcontract", "revision", "component", "reference"):
                expect(page.locator("main")).to_contain_text(scope[field])
            if count == 1:
                assert references[1] not in page.content()
            for i, (m, c, ref, qty, recorded, checked, day, author, engineer) in enumerate(rows):
                assert (author, engineer, ref, qty) == (scope["preparer"], scope["checker"], references[i], [20, 15][i])
                article = page.locator("article").nth(i)
                assert Decimal(article.locator("bdi").inner_text().split()[0]) == qty
                article.get_by_role("link", name=ref).click()
                expect(page).to_have_url(pair_url(m, c))
                expect(page.locator("#measurement")).to_have_text(str(m))
                expect(page.locator("#check")).to_have_text(str(c))
                expect(page.locator("#reference")).to_have_text(ref)
                expect(page.locator("#execution")).to_have_text(str(day) if day else "غير مثبت")
                assert datetime.fromisoformat(page.locator("#recorded").inner_text()) == recorded
                assert datetime.fromisoformat(page.locator("#checked").inner_text()) == checked
                page.locator("main a").click()
                expect(page).to_have_url(draft)
            return [pair_url(m, c) for m, c, *_ in rows]

    with unchanged(db, "initial logins"):
        preparer = login(origin, "preparer")
        recorder = login(history, "preparer")
        checker = login(history, "checker")
        expect(recorder).to_have_url(history + PAGE)
        expect(checker).to_have_url(history + PAGE)
    inspect(preparer, 0, "no assumed previous")
    for i, quantity in enumerate(("20", "15")):
        recorder.goto(history + PAGE)
        recorder.locator("[name=source]").fill(references[i])
        recorder.locator("[name=quantity]").fill(quantity)
        if i:
            recorder.locator("[name=execution_document_date]").fill("2024-02-29")
        recorder.get_by_role("button", name="حفظ الحصر الفني").click()
        measurement = recorder.locator("[data-saved]").get_attribute("data-saved")
        assert db.execute("""SELECT m.current,c.id FROM contracts_synthetictechnicalhistorymeasurement m
            LEFT JOIN contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
            WHERE m.id=%s""", [measurement]).fetchone() == (Decimal(quantity), None)
        inspect(preparer, i, f"pending {quantity} excluded")
        with unchanged(db, "pending measurement has no source view"):
            assert preparer.request.get(pair_url(measurement, 1)).status == 404
        checker.goto(history + PAGE)
        payload = {k: checker.locator(f'[name="{k}"]').input_value() for k in CHECK}
        assert payload["snapshot"] == measurement
        checker.get_by_role("button", name="تحقق فنيًا من النسخة الحالية").click()
        expect(checker.locator("[data-saved]")).to_have_count(1)
        links = inspect(preparer, i+1, "verified total " + ("35" if i else "20"))

    with unchanged(db, "#51 original verification replay"):
        response = checker.request.post(history + PAGE, form=payload, headers={"Referer": history + PAGE},
                                        max_redirects=0)
        assert response.status == 302 and response.headers["location"].endswith("?saved=" + measurement)
    assert inspect(preparer, 2, "same two pairs after replay") == links
    paths = [menu, project, draft, *links]

    def denied(page):
        for url in paths:
            assert page.request.get(url).status == 404
            assert page.request.head(url).status == 404

    with unchanged(db, "other employee, checker, other project, mismatched pair and host"):
        for label in ("colleague", "checker"):
            denied(login(origin, label))
        assert preparer.request.get(menu + str(other) + "/").status == 404
        assert preparer.request.get(draft.replace(scope["project"], str(other))).status == 404
        assert preparer.request.get(project + str(uuid4()) + "/").status == 404
        assert preparer.request.get(pair_url(measurement, links[0].split("/")[-2])).status == 404
        assert preparer.request.get(owner + ROOT).status == 404
        for url in paths:
            head = preparer.request.head(url)
            assert head.status == 200 and "no-store" in head.headers["cache-control"]
        cookie = next(c["value"] for c in preparer.context.cookies() if c["name"] == "csrftoken")
        assert preparer.request.post(draft, headers={"Referer": draft, "X-CSRFToken": cookie}).status == 405
        assert login(history, "reviewer").request.get(history + PAGE).status == 404
        reviewer = login(origin, "reviewer")
        assert reviewer.request.get(origin + PAGE).status == 404
    assert inspect(reviewer, 2, "engineer before withdrawal") == links

    for field, value in dict(assignment=scope["assignment"]+1, item=str(uuid4()), unit="kg",
                             reference="SYN-OTHER", subcontract="", revision="R2", component="SYN-OTHER").items():
        db.execute("UPDATE td.anchor SET binding=%s", [json.dumps(scope | {field: value})])
        with unchanged(db, "reject changed anchor " + field):
            denied(reviewer)
        db.execute("UPDATE td.anchor SET binding=%s", [json.dumps(scope)])

    db.execute("UPDATE td.anchor SET preparer_active=false")
    with unchanged(db, "preparer revoked independently"):
        denied(preparer)
        assert recorder.request.get(history + PAGE).status == 200
        assert db.execute("SELECT active FROM access_control_projectaccess WHERE user_id=%s AND project_id=%s",
                          [scope["preparer"], scope["project"]]).fetchone() == (True,)
        fresh = login(origin, "reviewer")
    assert inspect(fresh, 2, "fresh engineer after withdrawal, 35") == links
    db.execute("UPDATE td.anchor SET reviewer_active=false")
    with unchanged(db, "reviewer revoked in existing sessions"):
        denied(fresh)
        denied(reviewer)
        denied(preparer)
    after = snapshot(db)
    assert {name for name in baseline if after[name] != baseline[name]} == {
        "contracts_synthetictechnicalhistorymeasurement", "contracts_synthetictechnicalhistorycheck"}
    print("PASS only original history tables changed during source preparation")


if __name__ == "__main__":
    run()

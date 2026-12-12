"""C03-02. One real #51 assignment in a fresh synthetic PostgreSQL cluster."""
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c03a_technical_draft_handoff_browser import history_server, snapshot
from tests.c01b_formal_order_inspection_browser import blocked, post
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import LOGIN, STAFF, OWNER, staging
from tests.technical_history_browser import CHECK, PAGE, provision


def setup():
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.projects.models import Project, Party, WorkNode
    from tests.test_s1_05_http import make_employee, make_grantor

    db = settings.DATABASES["default"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_technical_history_[0-9a-f]{12}", db["NAME"])
    with connection.cursor() as c:
        c.execute("""SELECT current_database(),oid,pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        name, oid, owner, host, port, pg, cluster, count = c.fetchone()
        assert (name, owner, host, port, pg//10000, cluster, count) == (
            db["NAME"], db["USER"], "127.0.0.1", 5432, 18, "c03b-"+db["NAME"][-12:], 0)
    print("Fresh PG", pg, "OID", oid, "loopback, empty")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    project = Project.objects.get(code="DEMO-A")
    f = SimpleNamespace(db=db, other=str(Project.objects.get(code="DEMO-B").pk), users={}, password=token_hex(24))
    party = Party.objects.create(code="SYN-SUB-02", name="مقاول العينة الفنية", identity_kind="EXTERNAL")
    node = WorkNode.objects.create(project=project, parent=WorkNode.objects.get(project=project, code="A-SCOPE"),
        parent_type="SCOPE", node_type="ITEM", code="SYN-LEAF-02", name="بند التنفيذ التجريبي", unit="m²")
    grantor = make_grantor()
    for role in ("issuer", "preparer", "recorder", "checker", "reviewer", "colleague"):
        user = f.users[role] = make_employee("tw-"+role)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        grant_project_access(actor=grantor, user=user, project=project,
                             role="VIEWER" if role in ("checker","reviewer") else "OPERATOR")
    f.scope = dict(database=name, oid=oid, role="tw_web", nonce=str(uuid4()), project=str(project.pk),
                   item=str(node.pk), party=str(party.pk), unit=node.unit, limit=80, authority=str(uuid4()),
                   **{k: u.pk for k, u in f.users.items() if k != "colleague"})
    f.history = "erp_history_"+token_hex(5)
    passwords = {role: token_hex(24) for role in (f.history, "tw_plain", "tw_web")}
    provision(connection, db, f.history, passwords[f.history])
    with transaction.atomic(), connection.cursor() as c:
        for role in ("tw_web", "tw_plain"):
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(passwords[role])))
        c.execute("""
            GRANT SELECT ON auth_user,auth_group,auth_user_groups TO tw_web,tw_plain;
            GRANT SELECT ON projects_project,access_control_projectaccess,test_transactions_testtransaction TO tw_plain;
            GRANT UPDATE(last_login,password) ON auth_user TO tw_web,tw_plain;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO tw_web,tw_plain;
        """)
        c.execute(Path("tests/fixtures/c03b_technical_draft_writer_lab.sql").read_text())
        c.execute("""INSERT INTO tw.permit(id,reference,expires,binding)
            VALUES(%s,'SYN-PERMIT-02',clock_timestamp()+interval '45 minutes',%s)""",
            [f.scope["authority"], json.dumps(f.scope)])
        for duty in ("issuer", "preparer", "reviewer"):
            c.execute("INSERT INTO tw.rights(authority,duty,actor) VALUES(%s,%s,%s)",
                      [f.scope["authority"], duty, f.scope[duty]])
        c.execute("""SELECT rolcanlogin,has_any_column_privilege('tw_writer',
            'contracts_synthetictechnicalhistorycheck','INSERT'),
            has_function_privilege('tw_writer','contracts_history_check(bigint,uuid,integer,uuid,uuid)','EXECUTE')
            FROM pg_roles WHERE rolname='tw_writer'""")
        assert c.fetchone() == (False, False, False)
    for role, secret in passwords.items():
        with runtime_connection(db, role, secret) as conn:
            assert conn.execute("""SELECT has_schema_privilege('tw','usage'),pg_has_role('tw_writer','member'),
                EXISTS(SELECT FROM pg_class WHERE relkind IN ('r','v') AND relnamespace IN
                ('tw'::regnamespace,'public'::regnamespace) AND relname NOT IN ('auth_user','django_session')
                AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE')))
                """).fetchone() == (role=="tw_web", False, False)
    f.source = dict(DJANGO_SETTINGS_MODULE="config.technical_history_settings", POSTGRES_USER=f.history,
                    POSTGRES_PASSWORD=passwords[f.history])
    f.ordinary = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                      ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="tw_plain", POSTGRES_PASSWORD=passwords["tw_plain"])
    f.lab = f.ordinary | dict(DJANGO_SETTINGS_MODULE="config.c03b_technical_draft_writer_lab_settings",
        POSTGRES_USER="tw_web", POSTGRES_PASSWORD=passwords["tw_web"], GUNICORN_CMD_ARGS="--workers=3",
        TW_COMMISSION=signing.dumps(f.scope, salt="c03b-draft"))
    for scope in (None, f.scope | {"oid": 0}, f.scope | {"reviewer": f.scope["preparer"]}):
        probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
            env=os.environ | f.lab | {"TW_COMMISSION": signing.dumps(scope, salt="c03b-draft") if scope else ""},
            capture_output=True)
        assert probe.returncode and b"Dedicated C03-B loopback fixture required" in probe.stderr
    connection.close()
    print("PASS isolated roles and rejected missing, wrong OID or overlapping commissioning")
    return f


def login(f, origin, role):
    page = f.browser.new_context(ignore_https_errors=True).new_page()
    page.set_default_timeout(6000)
    page.goto(origin+LOGIN)
    page.locator("[name=username]").fill(f.users[role].username)
    page.locator("[name=password]").fill(f.password)
    page.locator("button[type=submit]").click()
    return page


def open_project(f, role, detail=False):
    page = login(f, f.origin, role)
    page.locator("#open-drafts").click()
    expect(page).to_have_url(f.project)
    if detail:
        page.locator("#draft").click()
        expect(page).to_have_url(f.detail)
    return page


def run():
    if not __debug__:
        raise SystemExit("Assertion checks required")
    django.setup()
    f = setup()
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
        print("Chromium", f.browser.version)
        path = "/employees/projects/"+f.scope["project"]+"/technical-drafts/"
        with staging(f.ordinary) as (plain, _):
            page = login(f, plain, "preparer")
            assert page.request.get(plain+path).status == 404
        with staging(f.lab) as (f.origin, f.owner):
            f.project = f.origin+path
            journey(f, db)
        f.browser.close()



def state(db):
    tables = ("subcontract", "origin", "draft", "version", "component", "pair", "event")
    return [db.execute(f"SELECT xmin::text,* FROM tw.{t} ORDER BY 2,3").fetchall()
            for t in tables] + [snapshot(db)]


def form(page, action):
    return page.locator("#"+action).evaluate("f=>Object.fromEntries(new FormData(f))")


def perform(db, page, action):
    url, data = page.url, form(page, action)
    page.click("#"+action+" button")
    expect(page.locator("#reference")).to_have_text("SYN-02")
    after = state(db)
    assert post(page, url, data) == 302 and state(db) == after
    return data


def rollback(db, page, action):
    # A sequence records arrival at the fault even though the entire write rolls back.
    before = state(db)
    db.execute("""
        CREATE SEQUENCE tw.seen;
        CREATE FUNCTION tw.stop_test() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
            IF (NEW.action='issue' AND EXISTS(SELECT FROM tw.origin o
                JOIN public.contracts_synthetictechnicalmeasureassignment a ON a.id=o.assignment
                JOIN tw.subcontract k ON k.id=o.contract))
               OR (NEW.action='prepare' AND (SELECT count(*) FROM tw.pair WHERE version=NEW.version)=2)
            THEN PERFORM nextval('tw.seen'); END IF;
            RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION tw.stop_test() FROM PUBLIC;
        CREATE TRIGGER stop BEFORE INSERT ON tw.event FOR EACH ROW EXECUTE FUNCTION tw.stop_test()
    """)
    assert post(page, page.url, form(page, action)) == 409
    assert db.execute("SELECT is_called FROM tw.seen").fetchone() == (True,)
    assert state(db) == before
    db.execute("DROP TRIGGER stop ON tw.event; DROP FUNCTION tw.stop_test(); DROP SEQUENCE tw.seen")
    print("PASS rollback before audit", action)


def journey(f, db):
    s = f.scope
    baseline = snapshot(db)
    issuer = open_project(f, "issuer")
    issuer.fill("[name=reference]", "SYN-02")
    old = form(issuer, "issue")
    issuer.reload()
    issuer.fill("[name=reference]", "SYN-02")
    empty = state(db)
    db.execute("UPDATE tw.rights SET active=false WHERE duty='issuer'")
    assert post(issuer, f.project, old) == 404 and state(db) == empty
    db.execute("UPDATE tw.rights SET active=true WHERE duty='issuer'")
    rollback(db, issuer, "issue")
    issued = perform(db, issuer, "issue")
    initial = state(db)
    assert post(issuer, f.project, issued | {"reference": "SYN-03"}) == 409
    assert post(issuer, f.project, old) == 409
    assert state(db) == initial
    gate, digest, same_tx = db.execute("""SELECT o.assignment,o.digest,
        o.xmin=a.xmin AND o.xmin=k.xmin AND o.xmin=e.xmin AND p.issued<o.issued AND p.xmin<>o.xmin
        FROM tw.origin o JOIN tw.subcontract k ON k.id=o.contract JOIN tw.permit p ON p.id=k.authority
        JOIN contracts_synthetictechnicalmeasureassignment a ON a.id=o.assignment
        JOIN tw.event e ON e.origin=o.id""").fetchone()
    assert same_tx and len(initial[0]) == len(initial[1]) == 1
    expect(issuer.locator("#digest")).to_have_text(digest)
    print("PASS prior permit, atomic origin and #51 assignment, same/new keys and changed reference")
    preparer = open_project(f, "preparer")
    expect(preparer.locator("#prepare")).to_have_count(0)
    assert login(f, f.origin, "colleague").request.get(f.project).status == 404
    assert preparer.request.get(f.project.replace(s["project"], f.other)).status == 404
    assert preparer.request.get(f.project.replace(f.origin, f.owner)).status == 404
    assert initial == state(db)
    binding = dict(project=s["project"], oid=s["oid"], entitlement=gate, database=s["database"],
                   role=f.history, port=f.db["PORT"])
    f.source["ERP_TECHNICAL_HISTORY_SCOPE"] = signing.dumps(binding, salt="erp.synthetic-technical-history")
    with history_server(f.source) as site:
        recorder = login(f, site, "recorder")
        checker = login(f, site, "checker")

        def measure(ref, qty):
            recorder.goto(site+PAGE)
            recorder.fill("[name=source]", ref)
            recorder.fill("[name=quantity]", qty)
            if ref == "SYN-B":
                recorder.fill("[name=execution_document_date]", "2024-02-29")
            recorder.get_by_role("button", name="حفظ الحصر الفني").click()
            mid = recorder.locator("[data-saved]").get_attribute("data-saved")
            assert db.execute("""SELECT m.current,c.id FROM contracts_synthetictechnicalhistorymeasurement m
                LEFT JOIN contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
                WHERE m.id=%s AND m.assignment_id=%s""", [mid, gate]).fetchone() == (Decimal(qty), None)
            preparer.reload()
            assert ref not in preparer.content() and mid not in preparer.content()
            return mid

        def check(mid):
            checker.goto(site+PAGE)
            payload = {k: checker.locator(f'[name="{k}"]').input_value() for k in CHECK}
            assert payload["snapshot"] == mid
            checker.get_by_role("button", name="تحقق فنيًا من النسخة الحالية").click()
            expect(checker.locator("[data-saved]")).to_have_count(1)
            return db.execute("""SELECT id FROM contracts_synthetictechnicalhistorycheck
                WHERE measurement_id=%s AND checked_by_id=%s""", [mid, s["checker"]]).fetchone()[0]

        a = measure("SYN-A", "20")
        ca = check(a)
        b = measure("SYN-B", "15")
        expect(preparer.locator("#pairs .pair")).to_have_count(1)
        perform(db, preparer, "prepare")
        draft = preparer.locator("#identity").inner_text()
        f.detail = f.project+draft+"/"
        preparer = open_project(f, "preparer", True)
        assert preparer.request.get(f.detail.replace(draft, str(uuid4()))).status == 404
        assert login(f, f.origin, "reviewer").request.get(f.detail).status == 404
        sent = perform(db, preparer, "send")
        reviewer = open_project(f, "reviewer", True)
        expect(reviewer.locator(".total")).to_have_text(["20", "20"])
        expect(reviewer.locator(f'[data-measurement="{a}"][data-check="{ca}"]')).to_have_count(2)
        assert "SYN-B" not in reviewer.content() and b not in reviewer.content()
        stale = form(reviewer, "decide")
        db.execute("UPDATE tw.rights SET active=false WHERE duty='preparer'")
        frozen = state(db)
        assert post(preparer, f.detail, sent) == preparer.request.get(f.detail).status == 404
        assert post(reviewer, f.detail, form(reviewer, "return")) == 400
        assert state(db) == frozen
        reason = "استكمال التحقق من الحصر"
        reviewer.fill("[name=reason]", reason)
        returned = perform(db, reviewer, "return")
        first = state(db)
        assert post(reviewer, f.detail, returned | {"reason": "تغيير"}) == 409
        assert state(db) == first
        db.execute("UPDATE tw.rights SET active=true WHERE duty='preparer'")
        preparer.reload()
        expect(preparer.locator("#prepare")).to_have_count(0)
        print("PASS R1 A=20, B pending hidden, direct access denied, independent return after withdrawal")
        cb = check(b)
        preparer.reload()
        expect(preparer.locator("#pairs .pair")).to_have_count(2)
        rollback(db, preparer, "prepare")
        perform(db, preparer, "prepare")
        expect(preparer.locator("#identity")).to_have_text(draft)
        perform(db, preparer, "send")
        reviewer.reload()
        expect(reviewer.locator('[data-revision="2"] .total')).to_have_text(["35","35"])
        expect(reviewer.locator(".reason")).to_have_text(reason)
        expect(reviewer.locator(f'[data-measurement="{b}"][data-check="{cb}"]')).to_have_count(2)
        decide(f, db, reviewer, stale)
    final = state(db)
    for i in range(7):
        assert all(row in final[i] for row in first[i])
    assert list(map(len, final[:7])) == [1,1,1,2,2,3,7]
    assert db.execute("""SELECT v.number,v.total,p.measurement::text,p.verification
        FROM tw.version v JOIN tw.component k ON k.version=v.id JOIN tw.pair p ON p.version=v.id
        WHERE k.item=%s AND k.unit='m²' AND v.draft=%s ORDER BY v.number,p.verification""",
        [s["item"], draft]).fetchall() == [(1,20,a,ca),(2,35,a,ca),(2,35,b,cb)]
    assert {key for key in baseline if baseline[key] != final[-1][key]} == {
        "contracts_synthetictechnicalmeasureassignment", "contracts_synthetictechnicalhistorymeasurement",
        "contracts_synthetictechnicalhistorycheck"}
    assert final[:2] == initial[:2]
    print("PASS R1 + return unchanged, one draft, R2 A+B=35, only #51 sources changed in business tables")


def start(page, data):
    page.evaluate("""data=>{window.outcome=fetch(location.href,
        {method:'POST',body:new URLSearchParams(data)}).then(r=>[r.status,r.redirected])}""", data)


def decide(f, db, reviewer, stale):
    before = state(db)
    assert post(reviewer, f.detail, stale) == 409
    vote = form(reviewer, "decide")
    with db.transaction():
        db.execute("UPDATE tw.rights SET active=false WHERE duty='reviewer'")
        start(reviewer, vote)
        blocked(db, "tw_web", db.info.backend_pid)
    assert reviewer.evaluate("window.outcome") == [404, False]
    assert reviewer.request.get(f.detail).status == 404
    assert state(db) == before
    db.execute("UPDATE tw.rights SET active=true WHERE duty='reviewer'")
    print("PASS stale R1 rejected, reviewer withdrawal while blocked, unchanged R2")
    other = open_project(f, "reviewer", True)
    other.fill("[name=reason]", "مراجعة أخرى")
    competing = form(other, "return")
    with db.transaction():
        db.execute("SELECT id FROM tw.draft FOR UPDATE")
        start(reviewer, vote)
        holder = blocked(db, "tw_web", db.info.backend_pid)
        start(other, competing)
        assert blocked(db, "tw_web", holder) != holder
    assert reviewer.evaluate("window.outcome") == [200, True]
    assert other.evaluate("window.outcome") == [409, False]
    after = state(db)
    assert post(reviewer, f.detail, vote) == 302
    assert post(other, f.detail, competing) == 409
    assert post(other, f.detail, form(other, "decide")) == 409
    page = open_project(f, "preparer", True)
    expect(page.locator('[data-action="decide"] .total')).to_have_text("35")
    assert state(db) == after
    assert [r[0] for r in db.execute("SELECT action FROM tw.event ORDER BY at_time")] == [
        "issue", "prepare", "send", "return", "prepare", "send", "decide"]
    print("PASS concurrent decide/return, one technical decision, exact retry and conflict")


if __name__ == "__main__":
    run()

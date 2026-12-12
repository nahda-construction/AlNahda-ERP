"""C03-02. Two independent technical items in a fresh synthetic PostgreSQL cluster."""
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

from tests.c03a_technical_draft_handoff_browser import snapshot
from tests.c01b_formal_order_inspection_browser import blocked, post
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import LOGIN, STAFF, OWNER, staging
from tests.c03b_technical_draft_writer_browser import login, open_project, start, form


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
        parent_type="SCOPE", node_type="ITEM", code="SYN-LEAF-02", name="محارة", unit="m²")
    trim = WorkNode.objects.create(project=project, parent=node.parent, parent_type="SCOPE",
        node_type="ITEM", code="SYN-LEAF-03", name="وزرة", unit="م ط")
    grantor = make_grantor()
    for role in ("issuer", "preparer", "recorder", "checker", "reviewer", "colleague"):
        user = f.users[role] = make_employee("tw-"+role)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        grant_project_access(actor=grantor, user=user, project=project,
                             role="VIEWER" if role in ("checker","reviewer") else "OPERATOR")
    f.scope = dict(database=name, oid=oid, role="tw_web", nonce=str(uuid4()), project=str(project.pk),
                   items=[dict(item=str(n.pk), unit=n.unit) for n in (node, trim)],
                   party=str(party.pk), mode="two", authority=str(uuid4()),
                   **{k: u.pk for k, u in f.users.items() if k != "colleague"})
    passwords = {role: token_hex(24) for role in ("tw_plain", "tw_web")}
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
        c.execute("SET LOCAL tw.install_mode = 'two'")
        c.execute(Path("tests/fixtures/c03b_technical_draft_writer_lab.sql").read_text())
        c.execute("""INSERT INTO tw.permit(id,reference,expires,binding)
            VALUES(%s,'SYN-PERMIT-02',clock_timestamp()+interval '45 minutes',%s)""",
            [f.scope["authority"], json.dumps(f.scope)])
        for duty in ("issuer", "preparer", "reviewer", "checker", "recorder"):
            c.execute("INSERT INTO tw.rights(authority,duty,actor) VALUES(%s,%s,%s)",
                      [f.scope["authority"], duty, f.scope[duty]])
        c.execute("""SELECT rolcanlogin,has_any_column_privilege('tw_writer',
            'contracts_synthetictechnicalhistorycheck','INSERT'),
            has_any_column_privilege('tw_writer','contracts_synthetictechnicalmeasureassignment','INSERT'),
            has_function_privilege('tw_writer','contracts_history_check(bigint,uuid,integer,uuid,uuid)','EXECUTE')
            FROM pg_roles WHERE rolname='tw_writer'""")
        assert c.fetchone() == (False, False, False, False)
    for role, secret in passwords.items():
        with runtime_connection(db, role, secret) as conn:
            assert conn.execute("""SELECT has_schema_privilege('tw','usage'),pg_has_role('tw_writer','member'),
                EXISTS(SELECT FROM pg_class WHERE relkind IN ('r','v') AND relnamespace IN
                ('tw'::regnamespace,'public'::regnamespace) AND relname NOT IN ('auth_user','django_session')
                AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE')))
                """).fetchone() == (role=="tw_web", False, False)
    with runtime_connection(db, "tw_web", passwords["tw_web"]) as conn:
        assert conn.execute("SELECT tw.read_scope(%s::jsonb,%s)", [json.dumps(f.scope), f.scope["issuer"]]).fetchone()[0]
    f.ordinary = dict(DJANGO_SETTINGS_MODULE="config.staging_settings", ERP_STAGING_INTERNAL_HOST=STAFF,
                      ERP_STAGING_OWNER_HOST=OWNER, POSTGRES_USER="tw_plain", POSTGRES_PASSWORD=passwords["tw_plain"])
    f.lab = f.ordinary | dict(DJANGO_SETTINGS_MODULE="config.c03c_technical_two_item_lab_settings",
        POSTGRES_USER="tw_web", POSTGRES_PASSWORD=passwords["tw_web"], GUNICORN_CMD_ARGS="--workers=3",
        TW_COMMISSION=signing.dumps(f.scope, salt="c03c-draft"))
    for scope in (None, f.scope | {"mode": "single"}, f.scope | {"oid": 0}, f.scope | {"reviewer": f.scope["preparer"]}):
        probe = subprocess.run([sys.executable, "-c", "import django; django.setup()"],
            env=os.environ | f.lab | {"TW_COMMISSION": signing.dumps(scope, salt="c03c-draft") if scope else ""},
            capture_output=True)
        assert probe.returncode and b"Dedicated C03-C loopback fixture required" in probe.stderr
    connection.close()
    print("PASS isolated roles and rejected missing, wrong OID or overlapping commissioning")
    return f


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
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
    return {t: db.execute(f"SELECT xmin::text,* FROM tw.{t} ORDER BY 2,3").fetchall()
            for t in ("work_order","line","measure","verification","sheet","revision","part","step")}


def perform(db, page, action):
    url, data = page.url, form(page, action)
    page.click("#"+action+" button")
    expect(page.locator("#reference")).to_have_text("SYN-ORDER")
    after = state(db)
    assert post(page, url, data) == 302 and state(db) == after
    return data


def journey(f, db):
    before = snapshot(db)
    issuer = open_project(f, "issuer")
    issuer.fill("[name=reference]", "SYN-ORDER")
    db.execute("UPDATE tw.rights SET active=false WHERE duty='issuer'")
    assert post(issuer, f.project, form(issuer, "issue")) == 404 and not any(state(db).values())
    db.execute("UPDATE tw.rights SET active=true WHERE duty='issuer'")
    perform(db, issuer, "issue")
    assert db.execute("""SELECT count(*),bool_and(o.xmin=l.xmin AND e.xmin=o.xmin
        AND p.issued<o.issued AND p.xmin<>o.xmin) FROM tw.work_order o JOIN tw.line l ON l.origin=o.id
        JOIN tw.permit p ON p.id=o.authority JOIN tw.step e ON e.origin=o.id""").fetchone() == (2, True)
    print("PASS earlier permit, one original order with two lines in one transaction")
    recorder = open_project(f, "recorder")
    for index, qty in ((1,"20"),(2,"15")):
        key = f"record-{index}"
        recorder.fill(f"#{key} [name=reference]", f"SYN-M-{index}")
        recorder.fill(f"#{key} [name=quantity]", qty)
        data = perform(db, recorder, key)
        frozen = state(db)
        assert post(recorder, f.project, data | {"quantity": "21"}) == 409 and state(db) == frozen
    checker = open_project(f, "checker")
    expect(checker.locator("#check-2")).to_have_count(0)
    perform(db, checker, "check-1")
    preparer = open_project(f, "preparer")
    stale = form(preparer, "prepare")
    preparer.reload()
    perform(db, preparer, "prepare")
    draft = preparer.locator("#identity").inner_text()
    f.detail = f.project+draft+"/"
    first = state(db)
    expect(preparer.locator("#history .pending")).to_have_count(1)
    expect(preparer.locator("#send")).to_have_count(0)
    assert post(preparer, f.project, stale) == 409
    hidden = login(f, f.origin, "reviewer")
    assert hidden.request.get(f.detail).status == hidden.request.get(f.project).status == 404
    assert state(db) == first
    print("PASS R1 pending B, blocked before engineer, stale key refused")
    assert preparer.request.get(f.detail.replace(f.scope["project"], f.other)).status == 404
    assert login(f, f.origin, "colleague").request.get(f.detail).status == 404
    checker.reload()
    perform(db, checker, "check-2")
    preparer.reload()
    rollback_cases(db, preparer)
    assert hidden.request.get(f.detail).status == 404
    perform(db, preparer, "prepare")
    assert hidden.request.get(f.detail).status == 404
    expect(preparer.locator("#identity")).to_have_text(draft)
    expect(preparer.locator("#history .pending")).to_have_count(1)
    perform(db, preparer, "send")
    reviewer = open_project(f, "reviewer", True)
    expect(reviewer.locator("article[data-action=send] .quantity")).to_have_text(["20", "15"])
    expect(reviewer.locator("article[data-action=send] .unit")).to_have_text(["m²", "م ط"])
    expect(reviewer.locator(".total, .pending, [data-revision='1']")).to_have_count(0)
    decision(f, db, reviewer)
    immutable(db, first)
    assert before == snapshot(db)
    print("PASS R2 same draft, 20 m² and 15 م ط, one decision, public business tables unchanged")


def rollback_cases(db, page):
    # Inject a wrong B link into the real second save. No faulty rows may
    # survive. A nontransactional counter proves the request reached each fault.
    frozen = state(db)
    data = form(page, "prepare")
    db.execute("""
        CREATE SEQUENCE tw.reached;
        CREATE FUNCTION tw.inject() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
            IF TG_TABLE_NAME='step' THEN
                IF (SELECT count(*) FROM tw.part WHERE revision=NEW.revision)=2 THEN
                    PERFORM nextval('tw.reached');
                END IF;
                RAISE serialization_failure;
            END IF;
            IF NEW.unit='م ط' THEN
                PERFORM nextval('tw.reached');
                CASE TG_ARGV[0]
                    WHEN 'unit' THEN NEW.unit:='m²';
                    WHEN 'origin' THEN NEW.origin:=gen_random_uuid();
                    WHEN 'measurement' THEN
                        SELECT m.id INTO NEW.measurement FROM tw.measure m JOIN tw.line l ON l.id=m.line
                            WHERE l.position=1;
                    WHEN 'verification' THEN
                        SELECT v.id INTO NEW.verification FROM tw.verification v JOIN tw.measure m ON v.measurement=m.id
                            JOIN tw.line l ON l.id=m.line WHERE l.position=1;
                END CASE;
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION tw.inject() FROM PUBLIC
    """)
    for n, fault in enumerate(("unit","origin","measurement","verification","audit"), 1):
        table = "step" if fault == "audit" else "part"
        db.execute(sql.SQL("CREATE TRIGGER fault BEFORE INSERT ON tw.{} FOR EACH ROW "
                           "EXECUTE FUNCTION tw.inject({})").format(sql.Identifier(table), sql.Literal(fault)))
        assert post(page, page.url, data) == 409
        assert db.execute("SELECT last_value,is_called FROM tw.reached").fetchone() == (n, True)
        assert state(db) == frozen
        db.execute(sql.SQL("DROP TRIGGER fault ON tw.{}").format(sql.Identifier(table)))
    db.execute("DROP FUNCTION tw.inject(); DROP SEQUENCE tw.reached")
    print("PASS B wrong unit/order/measurement/check and fault before audit roll back R2")


def decision(f, db, reviewer):
    frozen = state(db)
    vote = form(reviewer, "decide")
    with db.transaction():
        db.execute("UPDATE tw.rights SET active=false WHERE duty='reviewer'")
        start(reviewer, vote)
        blocked(db, "tw_web", db.info.backend_pid)
    assert reviewer.evaluate("window.outcome") == [404, False]
    assert state(db) == frozen
    db.execute("UPDATE tw.rights SET active=true WHERE duty='reviewer'")
    other = open_project(f, "reviewer", True)
    second = form(other, "decide")
    with db.transaction():
        db.execute("SELECT id FROM tw.sheet FOR UPDATE")
        start(reviewer, vote)
        pid = blocked(db, "tw_web", db.info.backend_pid)
        start(other, second)
        assert blocked(db, "tw_web", pid) != pid
    assert reviewer.evaluate("window.outcome") == [200, True]
    assert other.evaluate("window.outcome") == [409, False]
    final = state(db)
    assert post(reviewer, f.detail, vote) == 302
    assert post(other, f.detail, second) == 409
    db.execute("UPDATE tw.rights SET active=false WHERE duty='reviewer'")
    assert post(reviewer, f.detail, vote) == reviewer.request.get(f.detail).status == 404
    assert state(db) == final
    print("PASS blocked withdrawal, competing decisions, replay and post-decision withdrawal")


def immutable(db, first):
    final = state(db)
    for name, rows in first.items():
        assert all(row in final[name] for row in rows)
    assert {table: len(rows) for table, rows in final.items()} == dict(
        work_order=1, line=2, measure=2, verification=2, sheet=1, revision=2, part=4, step=9)
    assert [r[0] for r in db.execute("SELECT action FROM tw.step ORDER BY at_time")] == [
        "issue","record","record","check","prepare","check","prepare","send","decide"]
    assert db.execute("""SELECT o.digest=tw.hash(jsonb_build_array(p.binding,o.contract,o.id,o.reference,
        o.actor,extract(epoch FROM o.issued),(SELECT jsonb_agg(id ORDER BY position) FROM tw.line)))
        FROM tw.work_order o JOIN tw.permit p ON p.id=o.authority""").fetchone() == (True,)
    assert db.execute("""SELECT count(*) FROM tw.revision r JOIN tw.work_order o ON o.id=r.origin
        WHERE r.source=tw.hash(jsonb_build_array(o.digest,
        (SELECT jsonb_agg(row_data ORDER BY position) FROM tw.evidence WHERE revision=r.id)))""").fetchone() == (2,)
    a1, b1, a2, b2 = [r[0] for r in db.execute("""SELECT row_data FROM tw.evidence e
        JOIN tw.revision r ON r.id=e.revision ORDER BY r.number,e.position""")]
    assert a1 == a2 and a1["verification"] and not b1["verification"] and b2["verification"]
    assert all(b1[k] == b2[k] for k in b1 if k not in ("verification","checker","verified"))
    assert a1["item"] != b1["item"] and a1["measurement"] != b1["measurement"]
    print("PASS immutable R1 and A, verified both ordered digests, only B verification changed")


if __name__ == "__main__":
    run()

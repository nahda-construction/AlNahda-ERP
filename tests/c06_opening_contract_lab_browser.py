"""C06-01. Owner provisions and observes; only restricted HTTPS sessions prepare."""
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c01b_formal_order_inspection_browser import blocked
from tests.c02a_stock_transfer_browser import form, login, post, start
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import OWNER, STAFF, staging

PREVIEW = "/employees/openings/"
HISTORY = PREVIEW + "history/"

# Three distinct synthetic documents. Neither confirmation is summed from the import.
DETAIL = [
    ("D01", "Till", "32.00"), ("D02", "Bank", "75.00"),
    ("D03", "Vendor-X", "70.00"), ("D04", "Vendor-X", "30.00"),
    ("D05", "Vendor-Y", "60.00"), ("D06", "Builder", "83.00"),
    ("D07", "Client", "120.00"), ("D08", "Loan", "15.00"),
    ("D09", "Staff", "11.00"), ("D10", "Float", "25.00"),
    ("D11", "Own", "45.00"), ("D12", "Other", "46.00"),
    ("D13", "Piece-1", "50.00"), ("D14", "Piece-2", "51.00"),
]
CONFIRMATIONS = [
    ("K01", "Client", "120.00"), ("K02", "Vendor-Y", "60.00"),
    ("K03", "Vendor-X", "100.00"), ("K04", "Builder", "83.00"),
    ("K05", "Staff", "11.00"), ("K06", "Float", "25.00"),
    ("K07", "Own", "45.00"), ("K08", "Other", "46.00"),
    ("K09", "Piece-1", "50.00"), ("K10", "Piece-2", "51.00"),
    ("K11", "Loan", "15.00"), ("K12", "Till", "32.00"), ("K13", "Bank", "75.00"),
]
STATEMENT = [
    ("G01", "SC", "146.00"), ("G02", "SO", "46.00"), ("G03", "AP", "160.00"),
    ("G04", "AR", "120.00"), ("G05", "CT", "83.00"), ("G06", "EM", "11.00"),
    ("G07", "CU", "25.00"), ("G08", "AD", "15.00"), ("G09", "CA", "32.00"),
    ("G10", "BA", "75.00"),
]


def registry(f, c):
    from apps.accounting.models import Account, CostCenter, SupplierEnrollment
    from apps.inventory.models import Material, ValuationPool
    from apps.projects.models import Party

    company, project = f.company, f.project
    centers = {kind: CostCenter.objects.create(
        company=company, code=kind, name=kind, kind=kind, project=project if kind == "PROJECT" else None,
    ) for kind in ("PROJECT", "DEPARTMENT", "SHARED")}
    accounts = {}
    for kind, nature, codes in (("ASSET", "DEBIT", "CA BA AR AD EM CU SC SO"),
                                ("LIABILITY", "CREDIT", "AP CT")):
        group = Account.objects.create(company=company, code=kind, name=kind, kind=kind, nature=nature)
        for code in codes.split():
            accounts[code] = Account.objects.create(company=company, code=code, name=code, parent=group,
                kind=kind, nature=nature, posting=True, control_kind="SUPPLIER" if code == "AP" else "")

    def member(key, book, code, scope="PROJECT", *, party=None, employee=None, pool=None,
               piece=None, instrument=None):
        c.execute("INSERT INTO oc.member VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", [
            key, book, accounts[code].pk, centers[scope].pk, scope, party, employee, pool, piece, instrument])

    for key in ("Vendor-X", "Vendor-Y", "Builder"):
        party = Party.objects.create(code=key, name=key, identity_kind="EXTERNAL")
        if key == "Builder":
            member(key, "CONTRACTOR", "CT", party=party.pk)
        else:
            SupplierEnrollment.objects.create(company=company, party=party)
            member(key, "SUPPLIER", "AP", party=party.pk)
    member("Client", "CUSTOMER", "AR", party=project.owner_party_id)
    member("Till", "CASH", "CA", "DEPARTMENT", instrument="SAFE-1")
    member("Bank", "BANK", "BA", "SHARED", instrument="BANK-1")
    member("Staff", "EMPLOYEE", "EM", "DEPARTMENT", employee=f.staff.pk)
    member("Float", "CUSTODY", "CU", employee=f.staff.pk, instrument="CUSTODY-1")
    member("Loan", "ADVANCE", "AD", employee=f.staff.pk, instrument="ADVANCE-1")
    for method in ("MWA", "SPECIFIC"):
        mat = Material.objects.create(code=method, name=method, base_unit="EA", valuation_method=method)
        pool = ValuationPool.objects.create(scope_type="PROJECT_STOCK", owner=company, project=project, material=mat)
        if method == "MWA":
            member("Own", "STOCK", "SC", pool=pool.pk)
            other = ValuationPool.objects.create(scope_type="PROJECT_STOCK", owner=project.owner_party,
                                                 project=project, material=mat)
            member("Other", "STOCK", "SO", pool=other.pk)
        else:
            for key in ("Piece-1", "Piece-2"):
                member(key, "STOCK", "SC", pool=pool.pk, piece=key)

    # Resolve the shared master keys, never the values, from the fixed directory.
    for ref, code, value in DETAIL:
        c.execute("INSERT INTO oc.detail SELECT %s,code,dimensions,%s FROM oc.targets WHERE code=%s",
                  [ref, value, code])
    for ref, code, value in CONFIRMATIONS:
        c.execute("INSERT INTO oc.confirmation SELECT %s,code,dimensions,%s FROM oc.targets WHERE code=%s",
                  [ref, value, code])
    for ref, code, value in STATEMENT:
        c.execute("INSERT INTO oc.gl SELECT %s,%s,header,%s FROM oc.bounds", [ref, accounts[code].pk, value])


def prepare():
    from django.conf import settings
    from apps.access_control.services import grant_project_access
    from apps.accounting.models import AnalysisWindow
    from apps.projects.models import Project, Party
    from tests.test_s1_05_http import make_employee, make_grantor, access_permission

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert re.fullmatch("erp_oc_[a-f0-9]{12}", name) and db["HOST"] == "127.0.0.1"
    with connection.cursor() as c:
        c.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),inet_server_port(),
            current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, actual, owner, host, port, version, cluster, count = c.fetchone()
        assert (actual, owner, host, port, version//10000, cluster, count) == (
            name, "erp_synthetic", "127.0.0.1", 5432, 18, "nahda-oc-"+name[-12:], 0)
    print("PG", version, "fresh OID", oid)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    f = SimpleNamespace(db=db, company=Party.objects.get(code="DEMO-COMPANY"),
                        project=Project.objects.get(code="DEMO-A"), password=token_hex(24))
    grantor = make_grantor()
    for key in ("first", "second", "reader", "staff"):
        user = make_employee("oc-"+key)
        user.set_password(f.password)
        user.save(update_fields=["password"])
        if key != "staff":
            grant_project_access(actor=grantor, user=user, project=f.project, role="OPERATOR")
            user.user_permissions.add(access_permission("acc_view"), access_permission("acc_company"))
            if key != "reader":
                user.user_permissions.add(access_permission("acc_prepare"))
        setattr(f, key, user)

    window = AnalysisWindow.objects.create(company=f.company, starts_on=date(2026, 11, 1), ends_on=date(2026, 12, 1))
    origin = uuid4()
    secret = token_hex(24)
    with transaction.atomic(), connection.cursor() as c:
        c.execute("SELECT public.acc_create_cutoff(%s)", [window.pk])
        cutoff, = c.fetchone()
        c.execute(sql.SQL("CREATE ROLE oc_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
        c.execute("""GRANT SELECT ON auth_user,auth_group,auth_user_groups TO oc_web;
            GRANT UPDATE(last_login) ON auth_user TO oc_web;
            GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO oc_web""")
        c.execute(Path("tests/fixtures/c06_opening_contract_lab.sql").read_text())
        c.execute("""INSERT INTO oc.origin VALUES(%s,%s,%s,%s,'OPENING','SYN-OPEN-01','ALL',1,
                   '2026-11-30 23:45:00+02','EGP')""", [origin, f.company.pk, f.project.pk, cutoff])
        registry(f, c)
        c.execute("SELECT problem,digest FROM oc.preview")
        problem, digest = c.fetchone()
        assert not problem, problem
        scope = dict(database=name, oid=oid, nonce=str(uuid4()), project=str(f.project.pk), company=str(f.company.pk),
                     origin=str(origin), digest=digest, writers=[f.first.pk, f.second.pk])
        c.execute("INSERT INTO oc.gate(binding,expires) VALUES(%s,clock_timestamp()+interval '45 minutes')",
                  [json.dumps(scope)])
        c.execute("INSERT INTO oc.access VALUES(%s,true,true),(%s,true,true),(%s,true,false)",
                  [f.first.pk, f.second.pk, f.reader.pk])
        for actor, channel in ((f.first, "REGISTER"), (f.second, "HANDOFF")):
            c.execute("INSERT INTO oc.incoming VALUES(%s,%s,%s,%s,1,%s)",
                      [uuid4(), channel, actor.pk, origin, digest])
    f.env = dict(DJANGO_SETTINGS_MODULE="config.c06_opening_contract_lab_settings",
                 POSTGRES_USER="oc_web", POSTGRES_PASSWORD=secret,
                 ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER,
                 GUNICORN_CMD_ARGS="--workers=3", OC_SCOPE=signing.dumps(scope, salt="oc.lab"))
    connection.close()
    return f


def snapshot(db):
    result = {}
    tables = db.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
        AND tablename NOT IN ('django_session','auth_user') ORDER BY tablename""").fetchall()
    for table, in tables:
        result[table] = db.execute(sql.SQL("""SELECT count(*),
            sha256(convert_to(coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t))::text,''),'UTF8'))
            FROM public.{} t""").format(sql.Identifier(table))).fetchone()
    result["auth_user"] = db.execute("""SELECT count(*),sha256(convert_to(jsonb_agg(to_jsonb(t)-'last_login'
        ORDER BY id)::text,'UTF8')) FROM auth_user t""").fetchone()
    for kind, query in {
        "relations": """SELECT relname,relowner,relacl FROM pg_class
            WHERE relnamespace IN ('public'::regnamespace,'oc'::regnamespace)""",
        "columns": """SELECT attrelid,attname,attacl FROM pg_attribute
            WHERE attacl IS NOT NULL""",
        "functions": """SELECT oid,proowner,proacl FROM pg_proc
            WHERE pronamespace IN ('public'::regnamespace,'oc'::regnamespace)""",
        "memberships": "SELECT * FROM pg_auth_members",
        "roles": """SELECT rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
            rolreplication,rolbypassrls FROM pg_roles""",
        "schemas": "SELECT nspname,nspowner,nspacl FROM pg_namespace WHERE nspname IN ('public','oc')",
    }.items():
        result[kind] = db.execute(f"""SELECT count(*),sha256(convert_to(coalesce(
            jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t))::text,''),'UTF8')) FROM ({query}) t""").fetchone()
    return result


def counts(db):
    return db.execute("SELECT (SELECT count(*) FROM oc.batch),(SELECT count(*) FROM oc.link)").fetchone()


def prove_denials(db, page, ticket):
    # Each probe changes only an isolated input, restores it before the next.
    cases = [
        ("100+60 vs 170", "UPDATE oc.gl SET amount=170 WHERE ref='G03'",
         "UPDATE oc.gl SET amount=160 WHERE ref='G03'", "CONTROL_AMOUNT"),
        ("penny", "UPDATE oc.detail SET amount=70.01 WHERE ref='D03'",
         "UPDATE oc.detail SET amount=70 WHERE ref='D03'", "MEMBER_AMOUNT"),
        ("same account total", "UPDATE oc.confirmation SET amount=160-amount WHERE ref IN ('K02','K03')",
         "UPDATE oc.confirmation SET amount=160-amount WHERE ref IN ('K02','K03')", "MEMBER_AMOUNT"),
        ("empty reference", "UPDATE oc.detail SET ref='' WHERE ref='D01'",
         "UPDATE oc.detail SET ref='D01' WHERE ref=''", "REFERENCE"),
    ]
    for key, ref in (("currency","D01"), ("party","D03"), ("owner","D11"), ("pool","D12"),
                     ("material","D13"), ("piece","D14"), ("window","D07"), ("company","D08"),
                     ("center","D02"), ("scope","D01"), ("account","D10"), ("project","D03"),
                     ("day","D01"), ("cutoff","D05"), ("book","D09"), ("employee","D10")):
        cases.append((key, f"""UPDATE oc.detail SET dimensions=dimensions||jsonb_build_object('{key}','other')
                                WHERE ref='{ref}'""",
                      f"""UPDATE oc.detail d SET dimensions=t.dimensions FROM oc.targets t
                          WHERE t.code=d.member AND d.ref='{ref}'""", "DIMENSION"))
    for name, change, restore, problem in cases:
        with db.transaction():
            db.execute("SELECT FROM oc.gate FOR UPDATE")
            assert db.execute(change).rowcount
        response = post(page, page.url, ticket)
        assert response.status == 409 and problem in response.text(), (name, response.status)
        assert counts(db) == (0, 0)
        with db.transaction():
            db.execute("SELECT FROM oc.gate FOR UPDATE")
            assert db.execute(restore).rowcount
        print("REFUSED", name, problem)


def fault(db, page, ticket):
    # A deferred trigger sees both rows. Sequence advancement survives transaction abort.
    db.execute("""CREATE SEQUENCE oc.marker;
        CREATE FUNCTION oc.fault() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
            IF EXISTS (SELECT FROM oc.batch b JOIN oc.link l ON l.batch=b.id WHERE b.id=NEW.id) THEN
                PERFORM nextval('oc.marker');
                RAISE serialization_failure;
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION oc.fault FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER oc_fault AFTER INSERT ON oc.batch DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION oc.fault()""")
    assert post(page, page.url, ticket).status == 409
    assert db.execute("SELECT is_called,last_value FROM oc.marker").fetchone() == (True, 1)
    assert counts(db) == (0, 0)
    db.execute("DROP TRIGGER oc_fault ON oc.batch; DROP FUNCTION oc.fault(); DROP SEQUENCE oc.marker")
    print("PASS deferred rollback marker=1 batch=0 links=0")


def isolation(db):
    for role in ("oc_web", "oc_bridge"):
        assert db.execute("""SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR
            rolbypassrls OR rolreplication),rolcanlogin,NOT EXISTS(SELECT FROM pg_auth_members WHERE member=r.oid)
            FROM pg_roles r WHERE rolname=%s""", [role]).fetchone() == (True, role == "oc_web", True)
        assert not db.execute("""SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
            AND relkind IN ('r','p','v','m') AND relname NOT IN ('auth_user','django_session')
            AND (has_any_column_privilege(%s,oid,'INSERT,UPDATE') OR has_table_privilege(%s,oid,'DELETE,TRUNCATE'))
            """, [role, role]).fetchall()
        assert not db.execute("""SELECT proname FROM pg_proc WHERE pronamespace='public'::regnamespace
            AND prosecdef AND proname<>'acc_lock_report_access' AND has_function_privilege(%s,oid,'EXECUTE')
            """, [role]).fetchall()
        assert not db.execute("""SELECT relname FROM pg_class WHERE relnamespace='oc'::regnamespace
            AND relkind='r' AND (has_table_privilege(%s,oid,'DELETE,TRUNCATE')
            OR (has_any_column_privilege(%s,oid,'UPDATE') AND relname<>'gate')
            OR (has_any_column_privilege(%s,oid,'INSERT') AND relname NOT IN ('batch','link')))""",
            [role, role, role]).fetchall()
    assert not db.execute("""SELECT FROM pg_class WHERE relnamespace='oc'::regnamespace AND relkind IN ('r','v')
        AND has_any_column_privilege('oc_web',oid,'SELECT,INSERT,UPDATE')""").fetchall()
    assert not db.execute("""SELECT actor FROM oc.access WHERE public.acc_has_permission(actor,'acc_post')""").fetchall()
    assert db.execute("""SELECT count(DISTINCT request),count(DISTINCT channel),count(DISTINCT actor),
        count(DISTINCT origin),count(DISTINCT digest) FROM oc.incoming""").fetchone() == (2, 2, 2, 1, 1)
    print("PASS restricted web / non-login bridge, no business writer, no ACC_POST")


def recorded(db):
    return db.execute("""SELECT b.id,b.xmin,b.state,b.revision,b.digest,b.prepared_at,b.payload,
        l.request,l.actor,l.channel,l.xmin FROM oc.batch b JOIN oc.link l ON l.batch=b.id
        ORDER BY l.channel""").fetchall()


def journey(f, db, browser, origin, owner):
    isolation(db)
    a, b = [login(browser, origin, user, f.password) for user in (f.first, f.second)]
    for page in (a, b):
        page.locator("a").first.click()
        expect(page.locator("section")).to_have_count(8)
        expect(page.locator("[data-aux]")).to_have_count(2)
        expect(page.locator("body")).to_contain_text("2026-11-30")
        for ref, _, _ in DETAIL + CONFIRMATIONS + STATEMENT:
            expect(page.locator("article")).to_contain_text(ref)
    content = a.locator("article").inner_text()
    assert b.locator("article").inner_text() == content
    assert {row[0] for row in db.execute("SELECT DISTINCT book FROM oc.membership")} == {
        "CASH", "BANK", "CUSTOMER", "CONTRACTOR", "SUPPLIER", "ADVANCE", "EMPLOYEE", "CUSTODY", "STOCK"}
    assert db.execute("""SELECT code,account_code,total FROM oc.membership
        WHERE book='STOCK' ORDER BY code""").fetchall() == [
            ("Other","SO",46), ("Own","SC",45), ("Piece-1","SC",50), ("Piece-2","SC",51)]
    assert db.execute("SELECT count(DISTINCT account) FROM oc.member WHERE employee IS NOT NULL").fetchone() == (3,)
    assert a.request.get(owner+PREVIEW).status == 404
    tickets = form(a), form(b)
    assert post(b, b.url, tickets[1] | {"ticket": tickets[0]["ticket"]}).status == 404
    prove_denials(db, a, tickets[0])
    fault(db, a, tickets[0])

    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        start(a)
        pid = blocked(db, "oc_web", db.info.backend_pid)
        db.execute("UPDATE oc.access SET prepare=false WHERE actor=%s", [f.first.pk])
    assert a.evaluate("window.result")[0] == 404 and counts(db) == (0, 0)
    print("PASS revoked behind gate", pid)
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.access SET prepare=true WHERE actor=%s", [f.first.pk])
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        start(a)
        one = blocked(db, "oc_web", db.info.backend_pid)
        start(b)
        two = blocked(db, "oc_web", one)
        assert one != two
    assert counts_after_redirects(a, b, db) == (1, 2)
    saved = recorded(db)
    assert len(saved) == 2 and saved[0][:7] == saved[1][:7]
    batch, _, status, version, digest, prepared, payload = saved[0][:7]
    assert (status, version) == ("PREPARED", 1)
    assert payload["source"]["header"]["day"] == "2026-11-30"
    db.execute("SET TIME ZONE 'Africa/Cairo'")
    assert db.execute("""SELECT b.digest=p.digest AND b.payload=p.payload AND b.origin=p.id
            FROM oc.batch b CROSS JOIN oc.preview p""").fetchone() == (True,)
    assert db.execute("""SELECT count(*) FROM oc.link l JOIN oc.incoming i USING(request,actor,channel)
        JOIN oc.batch b ON b.id=l.batch AND b.digest=i.digest AND b.origin=i.origin""").fetchone() == (2,)
    print("PASS locks", one, two, "one PREPARED", batch, prepared, "source", payload["source"]["id"], digest)
    for page, ticket in zip((a, b), tickets):
        assert post(page, page.url, ticket).status == 302
        page.goto(origin+HISTORY)
        expect(page.locator("#saved")).to_contain_text(str(batch))

    # Mismatched event from the other channel is not a new business identity.
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.incoming SET revision=2 WHERE actor=%s", [f.second.pk])
    response = post(b, origin+PREVIEW, tickets[1])
    assert response.status == 409 and "SOURCE_CHANGED" in response.text()
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.incoming SET revision=1 WHERE actor=%s", [f.second.pk])
        db.execute("UPDATE oc.access SET prepare=false WHERE actor=%s", [f.first.pk])
    assert post(a, origin+PREVIEW, tickets[0]).status == 404
    assert a.reload().status == 200
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.access SET history=false WHERE actor=%s", [f.first.pk])
    assert a.reload().status == 404 and post(a, origin+PREVIEW, tickets[0]).status == 404
    reader = login(browser, origin, f.reader, f.password)
    reader.locator("a").click()
    assert reader.request.get(origin+PREVIEW).status == 404
    assert reader.locator("article").inner_text() == content
    assert reader.locator("form").count() == 0
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.access SET history=false WHERE actor=%s", [f.reader.pk])
        db.execute("UPDATE oc.gate SET accepting=false")
    assert reader.reload().status == 404
    assert post(b, origin+PREVIEW, tickets[1]).status == 404
    fresh = login(browser, origin, f.second, f.password)
    fresh.locator('a[href="'+HISTORY+'"]').click()
    expect(fresh.locator("#saved")).to_contain_text(str(batch))
    expect(fresh.locator("body")).to_contain_text(digest)
    assert fresh.locator("article").inner_text() == content
    assert not db.execute("SELECT accepting FROM oc.gate").fetchone()[0]
    assert recorded(db) == saved
    isolation(db)
    print("PASS 8 templates, 6 auxiliaries, retries, version conflict, history only, withdrawal, closed lab intake")


def counts_after_redirects(a, b, db):
    for page in (a, b):
        status, redirected, body = page.evaluate("window.result")
        assert (status, redirected) == (200, True) and "PREPARED" in body, (status, redirected)
    return counts(db)


def run():
    django.setup()
    f = prepare()
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        before = snapshot(db)
        assert all(before[t][0] for t in ("accounting_account", "accounting_analysiswindow",
            "accounting_analysiscutoff", "inventory_valuationpool", "access_control_projectaccess"))
        with staging(f.env) as (origin, owner):
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            print("Chromium", browser.version)
            ordinary = dict(f.env, DJANGO_SETTINGS_MODULE="config.staging_settings")
            ordinary.pop("OC_SCOPE")
            with staging(ordinary) as (normal, _):
                assert browser.new_context(ignore_https_errors=True).request.get(normal+PREVIEW).status == 404
            print("PASS ordinary URL absent")
            journey(f, db, browser, origin, owner)
            browser.close()
        assert before == snapshot(db)
        print("PASS unchanged", len(before), "tables and ACL sets", sum(n for n, _ in before.values()),
              "rows", sha256(repr(before).encode()).hexdigest())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

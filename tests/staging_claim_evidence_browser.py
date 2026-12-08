"""Native browser acceptance against an isolated, signed staff staging instance."""
from datetime import date
import os
import re
from secrets import token_hex
from urllib.parse import urlsplit
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, LOGOUT, OWNER, STAFF, post, staging

INDEX = "/employees/claim-evidence/"
RECORD = INDEX + "record/"
DOC_DATE = date(2026, 1, 20)


def signin(browser, origin, user, pw, *, allowed=True):
    page = browser.new_context(ignore_https_errors=True).new_page()
    page.goto(origin + LOGIN + "?next=" + INDEX)
    page.locator('[name="username"]').fill(user.username)
    page.locator('[name="password"]').fill(pw)
    with page.expect_response(lambda response: response.request.method == "POST") as pending:
        page.locator('button[type="submit"]').click()
    assert pending.value.status == (302 if allowed else 200)
    if allowed:
        assert next(c for c in page.context.cookies() if c["name"] == "sessionid")["secure"]
        expect(page).to_have_url(origin + INDEX)
    return page


def run():
    verify_status = os.environ.get("CLAIM_COMPONENT_STATUS_CASE")=="1"
    name = os.environ.get("POSTGRES_DB", "")
    if not re.fullmatch(r"erp_claim_stage_[a-f0-9]{12}", name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Require a disposable loopback claim staging database.")
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.utils import timezone

    from apps.access_control.models import ProjectAccess
    from apps.accounting.models import LedgerPosting
    from apps.claim_evidence.models import FixtureEvidence, FixtureScope, FixtureSource
    from apps.contracts.models import ContractComponent, ContractRevision, OwnerContract
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project

    db = settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
          FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE datname=current_database()""")
        oid, host, port, owner = cursor.fetchone()
    assert (host, port, owner) == ("127.0.0.1", 5432, db["USER"]) and connection.pg_version // 10000 == 18
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    a, b = (Project.objects.get(code=code) for code in ("DEMO-A", "DEMO-B"))
    group, _ = Group.objects.get_or_create(name="ERP_EMPLOYEE")
    pw = token_hex(16)

    def user(name, staff=True):
        item = get_user_model().objects.create_user(username=name, password=pw)
        if staff:
            item.groups.add(group)
        return item

    preparer, other, ordinary, external = user("claim-recorder-a"), user("claim-recorder-b"), user("plain-operator"), user("claim-owner-no-access", False)
    for actor, project in ((preparer, a), (other, b), (ordinary, a)):
        ProjectAccess.objects.create(user=actor, project=project, role="OPERATOR", granted_by=preparer,
                                     granted_at=timezone.now())
    cp = ContractComponent.objects.select_related("revision__contract").get(component_code="MGMT")
    unit = ContractComponent.objects.select_related("revision__contract").get(component_code="UNITS", revision__revision_no=1)
    lump = ContractComponent.objects.select_related("revision__contract").get(component_code="STAGE", revision__revision_no=1)
    future = ContractComponent.objects.select_related("revision__contract").get(component_code="UNITS", revision__revision_no=2)
    assert lump.revision_id == unit.revision_id != future.revision_id
    ContractRevision.objects.filter(pk__in=(cp.revision_id, unit.revision_id)).update(
        status="APPROVED", approved_by=preparer, approved_at=timezone.now())
    scope_a = FixtureScope.objects.create(employee=preparer, project=a, component=cp)
    scope_b = FixtureScope.objects.create(employee=other, project=b, component=unit)
    future_scope = FixtureScope.objects.create(employee=other, project=b, component=future)
    if verify_status:
        FixtureScope.objects.create(employee=other, project=b, component=lump)

    def fixture(project, component, reference, *, revision=None, kind="MEASURE_DOCUMENT"):
        return FixtureSource.objects.create(project=project, component=component,
            revision_id=revision or component.revision_id, reference=reference, source_type=kind,
            source_date=DOC_DATE)

    good_a = fixture(a, cp, "COST-EVIDENCE-A", kind="COST_DOCUMENT")
    good_b = fixture(b, unit, "MEASURE-EVIDENCE-B")
    pending_b = fixture(b, unit, "DISTINCT-MEASURE-EVIDENCE") if verify_status else None
    wrong_same = fixture(b, lump, "WRONG-COMPONENT",revision=future.revision_id if verify_status else None)
    wrong_project = fixture(b, cp, "WRONG-PROJECT")
    wrong_rev = fixture(b, unit, "WRONG-REVISION", revision=future.revision_id)
    not_configured = fixture(b, future, "UNAPPROVED-REVISION")
    role, role_pw, secret = "erp_claim_" + token_hex(5), token_hex(16), token_hex(48)
    with connection.cursor() as cursor:
        role_id = sql.Identifier(role)
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(role_id, sql.Literal(role_pw)))
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), role_id))
        cursor.execute(sql.SQL("""
            GRANT USAGE ON SCHEMA public TO {};
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
            GRANT EXECUTE ON FUNCTION public.claim_fixture_read(integer,uuid),
              public.claim_fixture_record(integer,uuid,uuid) TO {};
        """).format(role_id, role_id, role_id, role_id, role_id))
    with runtime_connection(db, role, role_pw) as target:
        for table in ("claim_evidence_fixturesource", "claim_evidence_fixtureevidence", "claim_evidence_fixturescope",
                      "contracts_ownercontract", "contracts_contractrevision", "contracts_contractcomponent",
                      "accounting_ledgerposting"):
            assert target.execute("SELECT has_table_privilege(current_user,%s,'SELECT,INSERT,UPDATE,DELETE')",
                                  (table,)).fetchone() == (False,)
        assert target.execute("""SELECT has_function_privilege(current_user,
                                'public.claim_fixture_scope_rows(integer)','EXECUTE')""").fetchone() == (False,)

    @owner_db
    def originals():
        return tuple(list(model.objects.order_by("pk").values()) for model in
                     (FixtureSource, OwnerContract, ContractRevision, ContractComponent, LedgerPosting, StockMovement))

    @owner_db
    def recorded():
        return list(FixtureEvidence.objects.order_by("id"))

    @owner_db
    def revoke():
        FixtureScope.objects.filter(pk=scope_a.pk).update(active=False)

    initial = originals()
    manifest = signing.dumps({"name": name, "role": role, "oid": oid}, key=secret, salt="erp.claim-evidence.synthetic")
    env = {"DJANGO_SETTINGS_MODULE": "config.staging_settings", "DJANGO_SECRET_KEY": secret,
           "ERP_STAGING_INTERNAL_HOST": STAFF, "ERP_STAGING_OWNER_HOST": OWNER,
           "ERP_STAGING_CLAIM_EVIDENCE": "1", "ERP_STAGING_CLAIM_EVIDENCE_SCOPE": manifest,
           "POSTGRES_USER": role, "POSTGRES_PASSWORD": role_pw}
    with sync_playwright() as playwright:
        options = {"args": [f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"]}
        if os.environ.get("FLOW_CHROMIUM"):
            options["executable_path"] = os.environ["FLOW_CHROMIUM"]
        browser = playwright.chromium.launch(**options)
        with staging(env) as (origin, owner_origin):
            out = browser.new_context(ignore_https_errors=True).new_page()
            assert out.goto(origin + INDEX).status == 200 and urlsplit(out.url).path == LOGIN
            assert out.goto(owner_origin + INDEX).status == 404
            signin(browser, origin, external, pw, allowed=False)
            stray = signin(browser, origin, ordinary, pw)
            assert stray.reload().status == 404
            a_page, b_page = signin(browser, origin, preparer, pw), signin(browser, origin, other, pw)
            assert good_b.reference not in a_page.content() and good_a.reference not in b_page.content()
            status_section='section[aria-labelledby="claim-source-status"]'
            if verify_status:
                section=b_page.locator(status_section)
                expect(section.locator('[data-component-status]')).to_have_count(2)
                expect(section.locator('[data-component-status="UNITS"]')).to_contain_text("مصدر مسجل ينتظر ربط الدليل")
                expect(section.locator('[data-component-status="STAGE"]')).to_contain_text("مصدر غير جاهز")
                expect(a_page.locator(status_section).locator('[data-component-status="STAGE"]')).to_have_count(0)
                expect(section.locator('[data-component-status="MGMT"]')).to_have_count(0)
                for source in (good_b, pending_b):
                    expect(b_page.get_by_role("button", name="تسجيل دليل "+source.reference, exact=True)).to_have_count(1)
                assert recorded()==[] and originals()==initial
            for excluded in (wrong_same, wrong_project, wrong_rev, not_configured):
                assert excluded.reference not in a_page.content() and excluded.reference not in b_page.content()

            def payload(scope, source):
                return {"scope": str(scope.pk), "source": str(source.pk)}

            for page, form in ((a_page,payload(scope_a,good_b)), (a_page,payload(scope_b,good_b)),
                               (a_page,payload(scope_a,wrong_project)), (b_page,payload(scope_b,wrong_same)),
                               (b_page,payload(scope_b,wrong_rev)),
                               (b_page,payload(future_scope,not_configured)),
                               (b_page,{"scope":str(scope_b.pk),"source":str(uuid4())}),
                               (stray,payload(scope_a,good_a))):
                assert post(page, origin, RECORD, form) == 404
            missing_csrf = a_page.evaluate("""([route, form]) => fetch(route,
                {method:'POST',body:new URLSearchParams(form)}).then(r=>r.status)""",
                [RECORD, payload(scope_a,good_a)])
            assert missing_csrf == 403 and recorded() == []
            paths = []
            for page, actor, scope, source, component in ((a_page,preparer,scope_a,good_a,cp),
                                                            (b_page,other,scope_b,good_b,unit)):
                page.get_by_role("button", name="تسجيل دليل " + source.reference).click()
                expect(page.get_by_role("status")).to_have_text("قيد مراجعة الأدلة")
                expect(page.locator("#source-reference")).to_have_text(source.reference)
                expect(page.locator("#source-type")).to_have_text(source.source_type)
                expect(page.locator("#source-date")).to_have_text(DOC_DATE.isoformat())
                path = urlsplit(page.url).path
                assert path.startswith(INDEX) and path != RECORD
                paths.append(path)
                before_replay = [(row.pk, row.scope_id, row.source_id, row.recorded_at, row.identity_snapshot)
                                 for row in recorded()]
                assert post(page, origin, RECORD, payload(scope,source)) == 200
                assert [(row.pk, row.scope_id, row.source_id, row.recorded_at, row.identity_snapshot)
                        for row in recorded()] == before_replay
                row = next(obj for obj in recorded() if obj.scope_id == scope.pk)
                assert row.status == "EVIDENCE_REVIEW" and row.source_id == source.pk and row.recorded_at
                assert row.identity_snapshot == {
                    "project_id":str(scope.project_id), "project_code":scope.project.code,
                    "contract_id":str(component.revision.contract_id), "contract_code":component.revision.contract.code,
                    "component_id":str(component.pk), "component_code":component.component_code,
                    "revision_id":str(component.revision_id),"revision_no":component.revision.revision_no,
                    "pricing_method":component.pricing_method,"source_id":str(source.pk), "reference":source.reference,
                    "source_type":source.source_type,"source_date":source.source_date.isoformat(),
                }
                assert all(value not in page.content() for value in ("17.0000", "250.0000", "5000.00", "fee_rate"))
                assert str(row.pk) in path
                assert post(page, origin, LOGOUT, {}) == 200
                fresh = signin(browser, origin, actor, pw)
                if verify_status and scope==scope_b:
                    section=fresh.locator(status_section)
                    expect(section.locator('[data-component-status="UNITS"]')).to_contain_text("الدليل مرتبط بالمكوّن")
                    expect(section.locator('[data-component-status="STAGE"]')).to_contain_text("مصدر غير جاهز")
                    expect(section.locator('[data-component-status]')).to_have_count(2)
                    fresh.reload()
                    expect(fresh.locator(status_section).locator('[data-component-status="UNITS"]')).to_contain_text("الدليل مرتبط بالمكوّن")
                    assert len(recorded())==2 and originals()==initial
                expect(fresh.get_by_role("button", name="تسجيل دليل "+source.reference, exact=True)).to_have_count(0)
                if verify_status and scope==scope_b:
                    expect(fresh.get_by_role("button", name="تسجيل دليل "+pending_b.reference, exact=True)).to_have_count(1)
                    expect(fresh.get_by_role("link", name=pending_b.reference, exact=True)).to_have_count(0)
                fresh.get_by_role("link", name=source.reference).click()
                expect(fresh).to_have_url(origin+path)
                assert fresh.locator("#source-reference").inner_text()==source.reference
            assert len(recorded()) == 2
            assert out.goto(owner_origin + paths[0]).status == 404
            a_page, b_page = signin(browser, origin, preparer, pw), signin(browser, origin, other, pw)
            assert a_page.goto(origin + paths[1]).status == 404 and b_page.goto(origin + paths[0]).status == 404
            a_page.goto(origin + INDEX)
            cookie = next(c["value"] for c in a_page.context.cookies() if c["name"]=="sessionid")
            revoke()
            assert a_page.goto(origin + paths[0]).status == 404
            assert post(a_page, origin, RECORD, payload(scope_a,good_a)) == 404
            assert next(c["value"] for c in a_page.context.cookies() if c["name"]=="sessionid")==cookie
            assert b_page.goto(origin + paths[1]).status == 200
        with staging(env | {"ERP_STAGING_CLAIM_EVIDENCE":"0"}) as (origin, owner_origin):
            page = signin(browser, origin, other, pw)
            assert page.reload().status == 404 and page.goto(origin + paths[1]).status == 404
            assert page.goto(owner_origin + paths[1]).status == 404
        assert len(recorded()) == 2 and originals() == initial
        print(f"Chromium {browser.version}; PostgreSQL 18.7 OID {oid}; actual HTTPS Django staging, two independent contract scopes")
        print("COST_PLUS and mixed UNIT_PRICE identity-only evidence persisted after fresh login; wrong project/component/revision, missing source, ordinary role, owner, invalid CSRF, same-session revocation and OFF denied; no amount, contract or ledger effects.")
        if verify_status:
            print("Exact already linked source leaves the candidate list; distinct same-component source remains actionable, and original exact replay keeps one immutable receipt.")
            print("Mixed same-revision contract: scoped UNITS ready-to-link → linked; scoped STAGE missing exact revision source stays unavailable; no change from display/reload.")
        browser.close()


if __name__ == "__main__":
    run()

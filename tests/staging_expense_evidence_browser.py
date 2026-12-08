"""Native HTTPS Django administrative voucher acceptance."""
from datetime import date
from decimal import Decimal
import json
import os
import re
from secrets import token_hex
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import Error, sql

from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.staging_progress_browser import LOGIN, LOGOUT, OWNER, STAFF, post, staging

INDEX="/employees/expense-evidence/"
NEW=INDEX+"new/"
REFERENCE="SYN-EXP-RECEIPT-A"
REASON="مصروف اختبار مبرر <b>كنص فقط</b>"


def signin(browser, origin, user, password, allowed=True):
    page=browser.new_context(ignore_https_errors=True).new_page()
    page.goto(origin+LOGIN+"?next="+INDEX)
    page.locator('[name="username"]').fill(user)
    page.locator('[name="password"]').fill(password)
    with page.expect_response(lambda r:r.request.method=="POST") as logged:
        page.locator('button[type="submit"]').click()
    assert logged.value.status==(302 if allowed else 200)
    if allowed:
        expect(page).to_have_url(origin+INDEX)
        assert next(c for c in page.context.cookies() if c["name"]=="sessionid")["secure"]
    return page


def run():
    name=os.environ.get("POSTGRES_DB","")
    if not re.fullmatch(r"erp_expense_stage_[a-f0-9]{12}",name) or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Require an empty disposable synthetic expense staging database.")
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.utils import timezone
    from apps.access_control.models import ProjectAccess
    from apps.accounting.models import JournalDraft, LedgerLine, LedgerPosting, PostingReceipt, SupplierMovement
    from apps.expense_evidence.models import FixtureExpenseEvent,FixtureExpenseScope,FixtureExpenseVoucher
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing.models import InvoicePayableWitness,SyntheticWorkflowFirstPayable

    db=settings.DATABASES["default"]
    with connection.cursor() as c:
        c.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),owner.rolname
            FROM pg_database d JOIN pg_roles owner ON owner.oid=d.datdba WHERE d.datname=current_database()""")
        oid,host,port,owner=c.fetchone()
    assert (host,port,owner)==("127.0.0.1",5432,db["USER"]) and connection.pg_version//10000==18
    assert not Project.objects.exists()
    call_command("loaddata","s1_03_demo",verbosity=0)
    a,b=(Project.objects.get(code=code) for code in ("DEMO-A","DEMO-B"))
    staff,_=Group.objects.get_or_create(name="ERP_EMPLOYEE")
    pw=token_hex(16)

    def account(username, employee=True, active=True):
        row=get_user_model().objects.create_user(username=username,password=pw,is_active=active)
        if employee:
            row.groups.add(staff)
        return row

    author,manager,outsider,plain=[account(w) for w in ("expense-prep-a","expense-manager-a","expense-manager-b","expense-plain")]
    external,inactive=account("expense-owner",employee=False),account("expense-inactive",active=False)
    for actor,project,access in ((author,a,"OPERATOR"),(manager,a,"MANAGER"),(outsider,b,"MANAGER"),
                                 (plain,a,"OPERATOR"),(inactive,a,"OPERATOR")):
        ProjectAccess.objects.create(user=actor,project=project,role=access,granted_by=manager,granted_at=timezone.now())
    prep=FixtureExpenseScope.objects.create(employee=author,project=a,lane="PREPARE")
    grant=FixtureExpenseScope.objects.create(employee=manager,project=a,lane="REVIEW")
    outside_grant=FixtureExpenseScope.objects.create(employee=outsider,project=b,lane="REVIEW")
    FixtureExpenseScope.objects.create(employee=inactive,project=a,lane="PREPARE")
    role,role_pw,secret="erp_expense_"+token_hex(5),token_hex(16),token_hex(48)
    with connection.cursor() as c:
        role_key=sql.Identifier(role)
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(role_key,sql.Literal(role_pw)))
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name),role_key))
        c.execute(sql.SQL("""
            GRANT USAGE ON SCHEMA public TO {};
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
            GRANT EXECUTE ON FUNCTION public.expense_fixture_read(integer,uuid),
             public.expense_fixture_create(integer,bigint,uuid,date,numeric,text,text),
             public.expense_fixture_advance(integer,uuid,text) TO {};
        """).format(*(role_key,)*5))
    def reader_identity():
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT p.oid, p.proowner, p.proacl::text,
                       NOT EXISTS (
                           SELECT FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner)))
                           WHERE grantee = 0 AND privilege_type = 'EXECUTE'
                       ),
                       has_function_privilege(%s, p.oid, 'EXECUTE')
                FROM pg_proc p
                WHERE p.oid = 'public.expense_fixture_read(integer,uuid)'::regprocedure
            """, [role])
            return cursor.fetchone()

    identity = reader_identity()
    assert identity[2] is not None and identity[3:] == (True, True)
    for target in ("0002", "0003"):
        call_command("migrate", "expense_evidence", target, interactive=False, verbosity=0)
        assert reader_identity() == identity
        print(f"Expense reader {target}: OID {identity[0]}, owner OID {identity[1]}, ACL unchanged;"
              " PUBLIC EXECUTE denied, existing Staging EXECUTE retained.")

    with runtime_connection(db,role,role_pw) as restricted:
        for table in ("expense_evidence_fixtureexpensevoucher","expense_evidence_fixtureexpensescope",
                      "expense_evidence_fixtureexpenseevent","accounting_ledgerposting","inventory_stockmovement"):
            assert restricted.execute("SELECT has_table_privilege(current_user,%s,'SELECT,INSERT,UPDATE,DELETE')",
                                      (table,)).fetchone()==(False,)
    try:
        with runtime_connection(db,role,role_pw) as restricted:
            restricted.execute("SELECT public.expense_fixture_create(%s,%s,%s,%s,%s,%s,%s)",
                  (author.pk,prep.pk,uuid4(),date(2026,1,20),Decimal("3450.751"),REASON,REFERENCE))
    except Error as exc:
        assert exc.sqlstate=="22023"
    else:
        raise AssertionError("Unexpected rounding of a third fractional digit")

    @owner_db
    def snapshots():
        return tuple(list(model.objects.order_by("pk").values()) for model in
            (FixtureExpenseVoucher,FixtureExpenseEvent,LedgerPosting,StockMovement,InvoicePayableWitness,
             SyntheticWorkflowFirstPayable, JournalDraft, LedgerLine, PostingReceipt, SupplierMovement))

    def set_grant(active):
        @owner_db
        def apply():
            FixtureExpenseScope.objects.filter(pk=grant.pk).update(active=active)
        apply()

    baseline=snapshots()
    assert baseline[:2]==([],[])
    manifest=signing.dumps({"name":name,"role":role,"oid":oid},key=secret,salt="erp.expense-evidence.synthetic")
    env={"DJANGO_SETTINGS_MODULE":"config.staging_settings","DJANGO_SECRET_KEY":secret,
         "ERP_STAGING_INTERNAL_HOST":STAFF,"ERP_STAGING_OWNER_HOST":OWNER,"ERP_STAGING_EXPENSE_EVIDENCE":"1",
         "ERP_STAGING_EXPENSE_EVIDENCE_SCOPE":manifest,"POSTGRES_USER":role,"POSTGRES_PASSWORD":role_pw}
    def session_key(page):
        return next(cookie["value"] for cookie in page.context.cookies() if cookie["name"] == "sessionid")

    def read_evidence(page, voucher_id=None, *, host=STAFF, listing=False):
        result = subprocess.run(
            [sys.executable, "-c", """
import json
import sys
from uuid import UUID

import django
django.setup()
from django.contrib.auth import get_user
from django.contrib.sessions.backends.db import SessionStore
from django.http import Http404
from django.test import RequestFactory
from apps.expense_evidence.services import eligibility_for, read

request = RequestFactory().get("/", secure=True, HTTP_HOST=sys.argv[3])
request.session = SessionStore(session_key=sys.argv[1])
request.user = get_user(request)
assert request.user.is_authenticated
try:
    result = read(request) if sys.argv[4] == "list" else eligibility_for(request, UUID(sys.argv[2]))
    print(json.dumps(result))
except Http404:
    print(json.dumps({"denied": True}))
""", session_key(page), str(voucher_id), host, "list" if listing else "detail"],
            env=os.environ | env, check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)

    with sync_playwright() as driver:
        opts={"args":[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"]}
        if os.environ.get("FLOW_CHROMIUM"):
            opts["executable_path"]=os.environ["FLOW_CHROMIUM"]
        browser=driver.chromium.launch(**opts)
        with staging(env) as (origin, owner_origin):
            anon=browser.new_context(ignore_https_errors=True).new_page()
            assert anon.goto(origin+INDEX).status==200 and urlsplit(anon.url).path==LOGIN
            signin(browser,origin,external.username,pw,False)
            signin(browser,origin,inactive.username,pw,False)
            assert signin(browser,origin,plain.username,pw).reload().status==404
            reviewer=signin(browser,origin,manager.username,pw)
            foreign=signin(browser,origin,outsider.username,pw)
            preparer=signin(browser,origin,author.username,pw)
            preparer.get_by_role("link",name="سند مصروف جديد").click()
            expect(preparer.locator("html")).to_have_attribute("dir","rtl")
            fields={"scope":str(prep.pk),"evidence_day":"2026-01-20","amount":"3450.75",
                    "reason":REASON,"reference":REFERENCE,
                    "request_key":preparer.locator('[name="request_key"]').input_value()}
            assert preparer.locator('[name="scope"] option').count()==1
            for invalid in ({"amount":"0"},{"amount":"3450.751"},{"reason":" "},{"reference":"UNKNOWN"},
                            {"scope":str(outside_grant.pk)},{"evidence_day":"2026-02-30"}):
                assert post(preparer,origin,NEW,fields|invalid)==400
            assert post(preparer,origin,NEW,fields|{"paid":"yes"})==404
            assert post(reviewer,origin,NEW,fields)==404
            assert preparer.evaluate("""([p,d])=>fetch(p,{method:'POST',
                  body:new URLSearchParams(d)}).then(r=>r.status)""",[NEW,fields])==403
            assert snapshots()==baseline
            for key,value in fields.items():
                if key not in ("scope","request_key"):
                    preparer.locator(f'[name="{key}"]').fill(value)
            preparer.get_by_role("button",name="حفظ مسودة السند").click()
            exact=urlsplit(preparer.url).path
            expect(preparer.get_by_role("status")).to_have_text("مسودة ثابتة")
            expect(preparer.locator("#approval-reference")).to_have_count(0)
            expect(preparer.locator("#reason")).to_have_text(REASON)
            expect(preparer.locator("#reason b")).to_have_count(0)
            row=snapshots()[0][0]
            assert str(row["id"]) in exact and row["scope_id"]==prep.pk
            assert row["evidence_amount"]==Decimal("3450.75") and row["evidence_date"]==date(2026,1,20)
            assert read_evidence(preparer, row["id"]) is None
            assert post(preparer,origin,NEW,fields)==200
            assert post(preparer,origin,NEW,fields|{"amount":"3450.76"})==400 and snapshots()[0]==[row]
            assert reviewer.goto(origin+exact).status==404
            assert post(reviewer,origin,exact+"approve/",{})==404
            assert post(foreign,origin,exact+"approve/",{})==404
            assert anon.goto(owner_origin+exact).status==404 and REFERENCE not in anon.content()
            assert post(preparer,origin,exact+"approve/",{})==404
            preparer.get_by_role("button",name="تقديم نفس السند للمراجعة").click()
            expect(preparer.get_by_role("status")).to_have_text("قيد المراجعة الإدارية")
            assert post(preparer,origin,exact+"submit/",{})==200
            assert foreign.goto(origin+exact).status==404
            assert reviewer.goto(origin+exact).status==200
            expect(reviewer.locator("#amount")).to_contain_text("3450.75")
            expect(reviewer.locator("#approval-reference")).to_have_count(0)
            expect(preparer.locator("#approval-reference")).to_have_count(0)
            pending = snapshots()
            assert read_evidence(reviewer, row["id"]) is None
            assert read_evidence(foreign, row["id"]) == {"denied": True}
            pending_list = read_evidence(reviewer, listing=True)
            assert set(pending_list) == {"choices", "vouchers"}
            assert len(pending_list["vouchers"]) == 1
            assert set(pending_list["vouchers"][0]) == {
                "id", "project", "day", "amount", "reference", "status", "can_submit", "can_approve",
            }
            assert snapshots() == pending
            cookie=next(c["value"] for c in reviewer.context.cookies() if c["name"]=="sessionid")
            set_grant(False)
            assert post(reviewer,origin,exact+"approve/",{})==404 and reviewer.reload().status==404
            assert next(c["value"] for c in reviewer.context.cookies() if c["name"]=="sessionid")==cookie
            assert len(snapshots()[1])==1
            set_grant(True)
            assert reviewer.goto(origin+exact).status==200
            reviewer.get_by_role("button",name="اعتماد إداري لهذا السند فقط").click()
            expect(reviewer.get_by_role("status")).to_have_text("اعتُمد إداريًا فقط")
            assert post(reviewer,origin,exact+"approve/",{})==200
            final=snapshots()
            assert final[0]==[row] and final[2:]==baseline[2:]
            events=sorted(final[1],key=lambda event:event["occurred_at"])
            assert [(entry["voucher_id"],entry["actor_id"],entry["kind"]) for entry in events]==[
                (row["id"],author.pk,"SUBMITTED"),(row["id"],manager.pk,"ADMIN_OK")]
            expected = {"voucher_id": str(row["id"]), "project": a.code,
                        "approval_event_id": str(events[1]["id"])}
            assert read_evidence(reviewer, row["id"]) == expected
            assert read_evidence(reviewer, row["id"]) == expected
            assert read_evidence(foreign, row["id"]) == {"denied": True}
            approved_list = read_evidence(reviewer, listing=True)
            assert approved_list == pending_list | {
                "vouchers": [pending_list["vouchers"][0] | {"status": "ADMIN_OK", "can_approve": False}],
            }
            expect(reviewer.get_by_text("مرجع الاعتماد الإداري", exact=True)).to_be_visible()
            expect(reviewer.locator("#approval-reference")).to_have_text(expected["approval_event_id"])
            expect(reviewer.get_by_text("اعتماد المستند لا يعني السداد أو إنشاء قيد محاسبي", exact=False)).to_be_visible()
            assert preparer.reload().status == 200
            expect(preparer.locator("#approval-reference")).to_have_text(expected["approval_event_id"])
            assert foreign.goto(origin + exact).status == 404
            assert expected["approval_event_id"] not in foreign.content()
            assert read_evidence(reviewer, row["id"], host=OWNER) == {"denied": True}
            for path in (INDEX, exact):
                assert anon.goto(owner_origin + path).status == 404
                assert expected["approval_event_id"] not in anon.content()
            assert expected["approval_event_id"] not in reviewer.goto(origin + INDEX).text()
            assert reviewer.goto(origin + exact).status == 200
            expect(reviewer.locator("#approval-reference")).to_have_text(expected["approval_event_id"])
            set_grant(False)
            assert reviewer.reload().status == 404
            assert session_key(reviewer) == cookie
            assert read_evidence(reviewer, row["id"]) == {"denied": True}
            assert read_evidence(reviewer, listing=True) == {"denied": True}
            assert expected["approval_event_id"] not in reviewer.content()
            assert snapshots() == final
            print("Expense visibility: list contract unchanged, owner denied, same session denied after revocation.")
            print("Expense eligibility: pending, foreign scope denied, same stored approval on repeated reads;"
                  " voucher, events, GL and AP unchanged.")
            assert post(preparer,origin,LOGOUT,{})==200
            fresh=signin(browser,origin,author.username,pw)
            fresh.get_by_role("link",name=re.compile(REFERENCE)).click()
            expect(fresh).to_have_url(origin+exact)
            expect(fresh.get_by_role("status")).to_have_text("اعتُمد إداريًا فقط")
            expect(fresh.locator("#reason")).to_have_text(REASON)
            expect(fresh.locator("#approval-reference")).to_have_text(expected["approval_event_id"])
            print("Expense details: exact administrative approval reference visible to reviewer and preparer,"
                  " including after fresh login; absent before approval, from list, owner and foreign project,"
                  " and after same-session revocation.")
            assert fresh.locator('form[action$="approve/"], form[action$="submit/"]').count()==0
        with staging(env|{"ERP_STAGING_EXPENSE_EVIDENCE":"0"}) as (origin,owner_origin):
            off=signin(browser,origin,author.username,pw)
            assert off.reload().status==404 and off.goto(origin+exact).status==404
            assert off.goto(owner_origin+exact).status==404
        assert snapshots()==final
        print(f"Chromium {browser.version}; PostgreSQL 18.7 OID {oid}; signed native HTTPS staff sandbox.")
        print("Expense evidence: precise EGP and immutable synthetic draft, submission and separate administrative approval on the same UUID, denied access/revocation, safe replays and fresh session, unchanged ledger/stock/payables.")
        browser.close()


if __name__=="__main__":
    run()

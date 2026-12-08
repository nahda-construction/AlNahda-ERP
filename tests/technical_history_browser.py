"""Reproduce the isolated S4 technical measurement history and named engineer verification."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
import re
from secrets import token_hex
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import errors, sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/contracts/technical-history/"
FUNCTIONS = (
    "contracts_history_read(bigint,uuid,integer)",
    "contracts_history_record(bigint,uuid,integer,uuid,smallint,uuid,text,text)",
    "contracts_history_check(bigint,uuid,integer,uuid,uuid)",
)
RECORD = ("action","ordinal","predecessor","source","quantity","request_key","csrfmiddlewaretoken")
DOCUMENT_DATE = "execution_document_date"
CHECK = ("action","snapshot","request_key","csrfmiddlewaretoken")


def provision(connection, db, role, password):
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password),
        ))
        name = sql.Identifier(role)
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]), name))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        cursor.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user, public.auth_group, public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(name, name, name))
        for signature in FUNCTIONS:
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public." + signature + " TO {}").format(name))
    with runtime_connection(db, role, password) as runtime:
        assert runtime.execute("""
            SELECT has_table_privilege(current_user,'purchasing_receiptevidence','SELECT,INSERT'),
                   has_function_privilege(current_user,'public.contracts_technical_record(bigint,uuid,integer,uuid,text,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.contracts_technical_check(bigint,uuid,integer,uuid,uuid)','EXECUTE'),
                   has_table_privilege(current_user,'purchasing_receiptline','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalmeasureassignment','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalhistorycheck','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalhistorymeasurement','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_supplierinvoice','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_match_invoice(uuid,integer)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE')
        """).fetchone() == (False,) * 12


def concurrent_action(page, db, role, project_id, payload, phase):
    """Test-only barrier: see both real HTTP workers contest one PostgreSQL row."""
    locked = Event()

    def release():
        with runtime_connection(db, db["USER"], db["PASSWORD"]) as gate:
            gate.execute("SELECT id FROM public.projects_project WHERE id=%s FOR UPDATE", [project_id])
            locked.set()
            with runtime_connection(db, db["USER"], db["PASSWORD"]) as monitor:
                monitor.autocommit = True
                timeout = monotonic() + 10
                while monotonic() < timeout:
                    if monitor.execute("""
                        SELECT count(*) FROM pg_stat_activity
                        WHERE datname=current_database() AND usename=%s AND state='active'
                          AND wait_event_type='Lock' AND query LIKE %s
                    """, [role, f"SELECT public.contracts_history_{phase}(%"]).fetchone()[0] == 2:
                        return
                    sleep(0.05)
                raise AssertionError("Both browser requests were not observed waiting on the project row.")

    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(release)
        assert locked.wait(timeout=4)
        result = page.evaluate(
            """payload => Promise.all([0,1].map(async () => {
                const response = await fetch(location.pathname, {method: "POST", body: new URLSearchParams(payload)});
                const rendered = new DOMParser().parseFromString(await response.text(), "text/html");
                return [response.status,response.redirected,rendered.querySelector("[data-saved]")?.dataset.saved];
            }))""", payload,
        )
        waiting.result()
    assert result[0] == result[1] and result[0][:2] == [200,True] and result[0][2], result
    return result[0][2]
def run():
    db_name=os.environ.get("POSTGRES_DB","")
    if not __debug__ or not re.fullmatch(r"erp_technical_history_[a-f0-9]{12}",db_name) or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Use only a fresh uniquely named local synthetic PostgreSQL 18 database.")
    scenario=os.environ.get("TECH_HISTORY_CASE","save")
    assert scenario in {"save","concurrent"}
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    os.environ["GUNICORN_CMD_ARGS"]="--workers 2"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve
    from apps.accounting import models as acc
    from apps.contracts import models as contracts
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for routes in ("config.urls","config.owner_urls","config.technical_measure_urls","config.invoice_workflow_urls"):
        try:
            resolve(PAGE,urlconf=routes)
        except Resolver404:
            pass
        else:
            raise AssertionError("History route leaked into existing apps.")
    db=settings.DATABASES["default"]
    assert connection.pg_version//10000==18 and not Project.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
                      FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()""")
        oid,host,port,owner=cursor.fetchone()
    assert (host,port,owner)==("127.0.0.1",int(db["PORT"]),db["USER"])
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture=AtomicInvoicePayableTests()
    fixture.setUp()
    case=fixture.case
    engineer=fixture.employee("syn-history-engineer",case.project,role="VIEWER")
    unrelated_viewer=fixture.employee("syn-history-unentitled-viewer",case.project,role="VIEWER")
    gate=contracts.SyntheticTechnicalMeasureAssignment.objects.create(project=case.project,execution_item=case.node,
        recorder=fixture.operator,engineer=engineer,assignment_reference="SYN-ASSIGN-HISTORY")
    assert gate.previous==20  # Existing #50 scalar is expressly not history.
    password=token_hex(16)
    for user in (fixture.operator,engineer,unrelated_viewer,fixture.other):
        user.set_password(password)
        user.save(update_fields=["password"])

    @owner_db
    def state():
        assert not any(model.objects.exists() for model in (
            purch.PurchaseEvidence,purch.ReceiptEvidence,purch.SupplierInvoice,purch.MatchDecision,
            purch.SupplierInvoiceApproval,purch.AtomicInvoiceRule,acc.JournalDraft,acc.LedgerPosting,
            acc.LedgerLine,acc.SupplierMovement,acc.PostingReceipt,acc.ServiceAccrualClaim,StockMovement,CostEffect,
            contracts.SyntheticTechnicalMeasurement,contracts.SyntheticTechnicalMeasureCheck,
        ))
        return (
            list(contracts.SyntheticTechnicalHistoryMeasurement.objects.order_by("ordinal").values_list(
                "id","ordinal","predecessor_id","source","current","recorded_by_id","recorded_at","replay_key",DOCUMENT_DATE)),
            list(contracts.SyntheticTechnicalHistoryCheck.objects.order_by("measurement__ordinal").values_list(
                "id","measurement_id","checked_by_id","checked_at","replay_key")),
        )

    assert state()==([],[])
    role,role_password,secret="erp_history_"+token_hex(5),token_hex(16),token_hex(48)
    provision(connection,db,role,role_password)
    scope=signing.dumps({"project":str(case.project.id),"oid":oid,"entitlement":gate.id,"database":db_name,"role":role,
        "port":db["PORT"]},key=secret,salt="erp.synthetic-technical-history")

    def form_data(page,fields):
        return {key:page.locator(f'[name="{key}"]').input_value() for key in fields}

    def csrf(page,data):
        token=next(cookie["value"] for cookie in page.context.cookies() if cookie["name"]=="csrftoken")
        return data|{"csrfmiddlewaretoken":token}

    def expect_total(page,quantity):
        expect(page.locator("#reviewed")).to_have_text(re.compile(rf"{quantity}(?:[.,]0+)?\s*m²"))

    with serve("config.technical_history_settings",db_name,role,role_password,secret,
               ERP_TECHNICAL_HISTORY_SCOPE=scope) as origin:
        url=origin+PAGE
        with sync_playwright() as playwright:
            executable=os.environ.get("FLOW_CHROMIUM")
            browser=playwright.chromium.launch(**({"executable_path":executable} if executable else {}))
            assert browser.new_page().goto(url).status==404
            operator=login(browser,origin,fixture.operator,password,PAGE,use_next=False)
            reviewer=login(browser,origin,engineer,password,PAGE,use_next=False)
            expect_total(operator,0)
            assert reviewer.locator('form').count()==0
            expect(operator.locator("#next-step")).to_contain_text("سجّل الحصر الفني للنسخة 1")
            expect(reviewer.locator("#next-step")).to_contain_text("بانتظار تسجيل الحصر")
            for field in ("source","quantity","predecessor"):
                expect(operator.locator(f'[name="{field}"]')).to_have_value("")
            expect(operator.locator('[name="ordinal"]')).to_have_value("1")
            operator.locator('[name="source"]').fill("SYN-HIST-FIRST")
            operator.locator('[name="quantity"]').fill("20")
            first=form_data(operator,RECORD)
            assert operator.request.post(url,form=first|{"ordinal":"2"}).status==409
            assert reviewer.request.post(url,form=csrf(reviewer,first)).status==404
            assert state()==([],[])
            if scenario=="concurrent":
                first_id=concurrent_action(operator,db,role,case.project.id,first,"record")
                operator.goto(url)
            else:
                operator.get_by_role("button",name="حفظ الحصر الفني").click()
                first_id=operator.locator("[data-saved]").get_attribute("data-saved")
            expect_total(operator,0)
            expect(operator.get_by_role("button",name="حفظ الحصر الفني")).to_have_count(0)
            expect(operator.locator(f'[data-snapshot="{first_id}"]')).to_contain_text("تاريخ التنفيذ غير مثبت")
            expect(operator.locator("#next-step")).to_contain_text("بانتظار المهندس المخوّل")
            expect(operator.locator(f'[data-snapshot="{first_id}"] time[data-evidence="recorded"]')).to_have_count(1)
            expect(operator.locator(f'[data-snapshot="{first_id}"] time[data-evidence="checked"]')).to_have_count(0)
            before=state()
            assert len(before[0])==1 and len(before[1])==0 and before[0][0][-1] is None
            assert str(before[0][0][0])==first_id and before[0][0][1:6]==(1,None,"SYN-HIST-FIRST",Decimal(20),fixture.operator.id)
            next_attempt=first|{"ordinal":"2","predecessor":first_id,"request_key":str(uuid4()),"source":"SYN-HIST-SECOND","quantity":"15"}
            assert operator.request.post(url,form=next_attempt).status==409
            reviewer.goto(url)
            expect(reviewer.locator("#next-step")).to_contain_text("تحقق فنيًا من النسخة المعلّقة")
            check_first=form_data(reviewer,CHECK)
            assert check_first["snapshot"]==first_id
            assert reviewer.request.post(url,form=check_first|{"snapshot":str(uuid4())}).status==409
            for user in (unrelated_viewer,fixture.other):
                denied=login(browser,origin,user,password,PAGE)
                assert denied.goto(url).status==404
                assert denied.request.post(url,form=csrf(denied,check_first)).status==404
            assert operator.request.post(url,form=csrf(operator,check_first)).status==404
            assert state()==before
            reviewer.get_by_role("button",name="تحقق فنيًا من النسخة الحالية").click()
            expect_total(reviewer,20)
            expect(reviewer.locator("#next-step")).to_contain_text("بانتظار تسجيل الحصر التالي")
            operator.goto(url)
            expect_total(operator,20)
            for field in ("source","quantity"):
                expect(operator.locator(f'[name="{field}"]')).to_have_value("")
            expect(operator.locator("#next-step")).to_contain_text("سجّل الحصر الفني للنسخة 2")
            expect(operator.locator('[name="ordinal"]')).to_have_value("2")
            expect(operator.locator('[name="predecessor"]')).to_have_value(first_id)
            operator.locator('[name="source"]').fill("SYN-HIST-SECOND")
            operator.locator('[name="quantity"]').fill("15")
            expect(operator.locator(f'[name="{DOCUMENT_DATE}"]')).to_have_value("")
            operator.locator(f'[name="{DOCUMENT_DATE}"]').fill("2024-02-29")
            second=form_data(operator,(*RECORD,DOCUMENT_DATE))
            assert operator.request.post(url,form=second|{DOCUMENT_DATE:"2025-02-29"}).status==400
            assert operator.request.post(url,form=second|{"quantity":"2024-02-29|15"}).status==400
            before_second=state()
            # Exercise legitimate restricted SQL caller input validation, not a privileged owner write.
            for invalid in ("2025-02-29|15","2024-02-29||15","0000-01-01|15"):
                with runtime_connection(db,role,role_password) as restricted:
                    try:
                        restricted.execute(
                            "SELECT public.contracts_history_record(%s,%s,%s,%s,2::smallint,%s,%s,%s)",
                            [gate.id,case.project.id,fixture.operator.id,second["request_key"],
                             first_id,second["source"],invalid],
                        )
                    except errors.InvalidParameterValue:
                        restricted.rollback()
                    else:
                        raise AssertionError("Malformed documentary data accepted by SQL")
            assert state()==before_second
            for bad,code in (({"predecessor":str(uuid4())},409),({"source":"SYN-HIST-FIRST"},409),({"quantity":"80.0001"},400)):
                assert operator.request.post(url,form=second|bad).status==code, bad
            operator.get_by_role("button",name="حفظ الحصر الفني").click()
            second_id=operator.locator("[data-saved]").get_attribute("data-saved")
            assert second_id!=first_id
            expect_total(operator,20)
            expect(operator.locator(f'[data-snapshot="{second_id}"]')).to_contain_text("في انتظار التحقق الفني")
            expect(operator.locator(f'[data-snapshot="{second_id}"]')).to_contain_text(re.compile(r"15(?:[.,]0+)?\s*m²"))
            reviewer.goto(url)
            check_second=form_data(reviewer,CHECK)
            assert check_second["snapshot"]==second_id
            assert reviewer.request.post(url,form=check_second|{"snapshot":first_id}).status==409
            assert reviewer.request.post(url,form=check_second|{"request_key":check_first["request_key"]}).status==409
            if scenario=="concurrent":
                assert concurrent_action(reviewer,db,role,case.project.id,check_second,"check")==second_id
                reviewer.goto(url)
            else:
                reviewer.get_by_role("button",name="تحقق فنيًا من النسخة الحالية").click()
            expect_total(reviewer,35)
            checked_item=reviewer.locator(f'[data-snapshot="{second_id}"]')
            expect(checked_item).to_contain_text("تم التحقق الفني")
            expect(checked_item.locator('time[data-evidence="execution"]')).to_have_attribute("datetime","2024-02-29")
            expect(reviewer.locator("#next-step")).to_contain_text("تم التحقق فنيًا من كل النسخ")
            expect(checked_item.locator('time[data-evidence="recorded"]')).to_contain_text(re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"))
            expect(checked_item.locator('time[data-evidence="checked"]')).to_contain_text(re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"))
            expect(checked_item).to_contain_text("SYN-HIST-SECOND")
            after=state()
            assert len(after[0])==len(after[1])==2 and after[0][0]==before[0][0]
            assert datetime.fromisoformat(
                checked_item.locator('time[data-evidence="recorded"]').get_attribute("datetime")
            ) == after[0][1][6]
            assert datetime.fromisoformat(
                checked_item.locator('time[data-evidence="checked"]').get_attribute("datetime")
            ) == after[1][1][3]
            assert after[0][1][1:6]==(2,after[0][0][0],"SYN-HIST-SECOND",Decimal(15),fixture.operator.id)
            assert after[0][1][-1]==date(2024,2,29)
            assert [str(row[1]) for row in after[1]]==[first_id,second_id] and all(row[2]==engineer.id for row in after[1])
            for page,old,expected in ((operator,first,first_id),(operator,second,second_id),
                                      (reviewer,check_first,first_id),(reviewer,check_second,second_id)):
                replay=page.request.post(url,form=old,max_redirects=0)
                assert replay.status==302 and replay.headers["location"].endswith(f"?saved={expected}"),replay.headers
            assert operator.request.post(url,form=first|{"quantity":"21"}).status==409
            for change in ({DOCUMENT_DATE:"2024-03-01"},{DOCUMENT_DATE:""},{"source":"SYN-HIST-CONFLICT"}):
                assert operator.request.post(url,form=second|change).status==409
            assert operator.request.post(url,form=first|{DOCUMENT_DATE:"2024-03-01"}).status==409
            # A previously viewed snapshot deep-link is a selection, not a claimed fresh write.
            reviewer.goto(url + f"?saved={first_id}")
            expect(reviewer.locator("[data-saved]")).to_contain_text("النسخة المحددة في السجل: 1")
            expect(reviewer.locator("#next-step")).to_contain_text("تم التحقق فنيًا من كل النسخ")
            assert state()==after
            print(f"{scenario}: Chromium {browser.version}; 0→20→35 m² reviewed, pending 15 preserves 20; "
                  "legacy undated and documentary date+reference checked; immutable exact replay, denied malformed/conflicts/scope, no financial effects")
            browser.close()


if __name__=="__main__":
    run()

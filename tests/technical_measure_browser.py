"""Reproduce the isolated S4 technical measurement and named engineer verification."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import os
import re
from secrets import token_hex
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/contracts/technical-measure/"
FUNCTIONS = (
    "contracts_technical_read(bigint,uuid,integer)",
    "contracts_technical_record(bigint,uuid,integer,uuid,text,text)",
    "contracts_technical_check(bigint,uuid,integer,uuid,uuid)",
)
INPUTS = ("action", "source", "quantity", "request_key", "csrfmiddlewaretoken")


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
                   has_table_privilege(current_user,'purchasing_receiptline','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalmeasureassignment','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalmeasurecheck','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalmeasurement','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_supplierinvoice','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_match_invoice(uuid,integer)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE')
        """).fetchone() == (False,) * 10


def concurrent_action(page, db, role, project_id, payload, phase, expected):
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
                    """, [role, f"SELECT public.contracts_technical_{phase}(%"]).fetchone()[0] == 2:
                        return
                    sleep(0.05)
                raise AssertionError("Both browser requests were not observed waiting on the project row.")

    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(release)
        assert locked.wait(timeout=4)
        result = page.evaluate(
            """payload => Promise.all([0,1].map(async () => {
                const response = await fetch(location.href, {method: "POST", body: new URLSearchParams(payload)});
                const rendered = new DOMParser().parseFromString(await response.text(), "text/html");
                return [response.status,response.redirected,rendered.querySelector("[role=status]")?.textContent];
            }))""", payload,
        )
        waiting.result()
    assert result == [[200,True,expected]]*2, result

def run():
    db_name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or not re.fullmatch(r"erp_technical_measure_[a-f0-9]{12}", db_name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use only a uniquely named disposable PostgreSQL 18 loopback database.")
    scenario = os.environ.get("TECH_MEASURE_CASE","save")
    assert scenario in {"save","concurrent","fraction"}
    quantity = "15.0001" if scenario == "fraction" else "15"
    total = Decimal("20") + Decimal(quantity)
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["GUNICORN_CMD_ARGS"] = "--workers 2"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve
    from django.utils import timezone
    from apps.accounting import models as acc
    from apps.contracts import models as contracts
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for routes in ("config.urls","config.owner_urls","config.invoice_workflow_urls","config.service_acceptance_urls"):
        try:
            resolve(PAGE,urlconf=routes)
        except Resolver404:
            pass
        else:
            raise AssertionError("Technical measurement leaked into the site's ordinary routes.")
    db = settings.DATABASES["default"]
    assert connection.pg_version // 10000 == 18 and not Project.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
                        FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()""")
        oid,host,port,owner=cursor.fetchone()
    assert (host,port,owner)==("127.0.0.1",int(db["PORT"]),db["USER"])
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture=AtomicInvoicePayableTests()
    fixture.setUp()
    case=fixture.case
    engineer=fixture.employee("syn-technical-engineer",case.project,role="VIEWER")
    unrelated_viewer=fixture.employee("syn-other-viewer",case.project,role="VIEWER")
    unrelated_operator=fixture.employee("syn-other-operator",case.project)
    gate=contracts.SyntheticTechnicalMeasureAssignment.objects.create(project=case.project,execution_item=case.node,
        recorder=fixture.operator,engineer=engineer,assignment_reference="SYN-ASSIGN-100")
    password=token_hex(16)
    for user in (fixture.operator,engineer,unrelated_viewer,unrelated_operator,fixture.other):
        user.set_password(password)
        user.save(update_fields=["password"])

    @owner_db
    def state():
        assert not any(model.objects.exists() for model in (
            purch.PurchaseEvidence,purch.ReceiptEvidence,purch.SupplierInvoice,purch.MatchDecision,
            purch.SupplierInvoiceApproval,purch.AtomicInvoiceRule,acc.JournalDraft,acc.LedgerPosting,
            acc.LedgerLine,acc.SupplierMovement,acc.PostingReceipt,acc.ServiceAccrualClaim,StockMovement,CostEffect,
        ))
        return (contracts.SyntheticTechnicalMeasurement.objects.count(),contracts.SyntheticTechnicalMeasureCheck.objects.count())

    @owner_db
    def proof():
        row=contracts.SyntheticTechnicalMeasurement.objects.get()
        assert (row.assignment_id,row.source,row.current,row.recorded_by_id)==(
            gate.id,"SYN-MEASURE-REFERENCE",Decimal(quantity),fixture.operator.id)
        assert started<=row.recorded_at<=timezone.now()+timedelta(seconds=1)
        check_id=None
        if contracts.SyntheticTechnicalMeasureCheck.objects.exists():
            review=contracts.SyntheticTechnicalMeasureCheck.objects.get()
            assert (review.measurement_id,review.checked_by_id)==(row.id,engineer.id)
            assert row.recorded_at<=review.checked_at<=timezone.now()+timedelta(seconds=1)
            check_id=review.id
        return (row.id,row.recorded_at,check_id)

    assert state()==(0,0)
    role,role_password,secret="erp_measure_"+token_hex(5),token_hex(16),token_hex(48)
    provision(connection,db,role,role_password)
    scope=signing.dumps({"project":str(case.project.id),"oid":oid,"entitlement":gate.id,"database":db_name,"role":role,
        "port":db["PORT"]},key=secret,salt="erp.synthetic-technical-measure")
    started=timezone.now()

    def payload_for(page, fields):
        return {name:page.locator(f'[name="{name}"]').input_value() for name in fields}

    def with_csrf(page, payload):
        csrf=next(cookie["value"] for cookie in page.context.cookies() if cookie["name"]=="csrftoken")
        return payload | {"csrfmiddlewaretoken":csrf}

    with serve("config.technical_measure_settings",db_name,role,role_password,secret,
               ERP_TECHNICAL_MEASURE_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            executable=os.environ.get("FLOW_CHROMIUM")
            browser=playwright.chromium.launch(**({"executable_path":executable} if executable else {}))
            assert browser.new_page().goto(origin+PAGE).status==404
            recorder=login(browser,origin,fixture.operator,password,PAGE,use_next=False)
            reviewer=login(browser,origin,engineer,password,PAGE,use_next=False)
            expect(recorder.get_by_text("كمية سابقة مفترضة في الاختبار",exact=True)).to_have_count(1)
            expect(recorder.locator('[name="source"]')).to_have_value("")
            expect(recorder.locator('[name="quantity"]')).to_have_value("")
            expect(reviewer.get_by_role("button",name="تحقق فنيًا من نسخة الحصر")).to_have_count(0)
            recorder.locator('[name="source"]').fill("SYN-MEASURE-REFERENCE")
            recorder.locator('[name="quantity"]').fill(quantity)
            data=payload_for(recorder,INPUTS)
            assert recorder.request.post(origin+PAGE,form={k:v for k,v in data.items() if k!="csrfmiddlewaretoken"}).status==403
            for invalid in ({"quantity":"0"},{"quantity":"80.0001"},{"quantity":"1.00001"},{"source":"  "},{"unit":"m"}):
                assert recorder.request.post(origin+PAGE,form=data|invalid).status==400, invalid
            assert reviewer.request.post(origin+PAGE,form=with_csrf(reviewer,data)).status==404
            assert state()==(0,0)
            if scenario=="concurrent":
                concurrent_action(recorder,db,role,case.project.id,data,"record",
                    "الحصر محفوظ ولم يتحقق منه المهندس بعد.")
                recorder.reload()
            else:
                recorder.get_by_role("button",name="حفظ الحصر الفني").click()
            expect(recorder.locator('p[role="status"]')).to_have_text("الحصر محفوظ ولم يتحقق منه المهندس بعد.")
            assert state()==(1,0)
            snap,entered,not_checked=proof()
            assert not_checked is None
            assert recorder.request.post(origin+PAGE,form=data|{"quantity":format(Decimal(quantity),".4f")}).status==200
            assert recorder.request.post(origin+PAGE,form=data|{"quantity":"16"}).status==409
            assert recorder.request.post(origin+PAGE,form=data|{"request_key":str(uuid4())}).status==409
            reviewer.reload()
            check=payload_for(reviewer,("action","snapshot","request_key","csrfmiddlewaretoken"))
            assert check["snapshot"]==str(snap)
            assert reviewer.request.post(origin+PAGE,form=check|{"snapshot":str(uuid4())}).status==409
            assert recorder.request.post(origin+PAGE,form=with_csrf(recorder,check)).status==404
            for user in (fixture.other,unrelated_viewer,unrelated_operator):
                denied=login(browser,origin,user,password,PAGE)
                assert denied.goto(origin+PAGE).status==404
                for unauthorized in (data,check):
                    assert denied.request.post(origin+PAGE,form=with_csrf(denied,unauthorized)).status==404
            expect(reviewer.locator("output")).to_have_count(0)
            assert state()==(1,0)
            if scenario=="concurrent":
                concurrent_action(reviewer,db,role,case.project.id,check,"check","تم التحقق الفني من نسخة الحصر.")
                reviewer.reload()
            else:
                reviewer.get_by_role("button",name="تحقق فنيًا من نسخة الحصر").click()
            expect(reviewer.locator('p[role="status"]')).to_have_text("تم التحقق الفني من نسخة الحصر.")
            expect(reviewer.get_by_text("التراكمي الفني على أساس سابق مفترض",exact=True)).to_have_count(1)
            rendered_total = r"35[.,]0001\s*m²" if scenario == "fraction" else r"35(?:[.,]0+)?\s*m²"
            expect(reviewer.locator("output")).to_have_text(re.compile(rendered_total))
            if scenario == "fraction":
                expect(reviewer.get_by_text(re.compile(r"^15[.,]0001 m²$"))).to_have_count(1)
            assert reviewer.request.post(origin+PAGE,form=check).status==200
            assert reviewer.request.post(origin+PAGE,form=check|{"request_key":str(uuid4())}).status==409
            recorder.reload()
            expect(recorder.locator('p[role="status"]')).to_have_text("تم التحقق الفني من نسخة الحصر.")
            assert state()==(1,1)
            actual=proof()
            assert actual[:2]==(snap,entered) and actual[2]
            print(f"{scenario}: Chromium {browser.version}; 20 + {quantity} = {total} m² technically verified; immutable snapshot and named checker; no finance/stock")
            browser.close()


if __name__ == "__main__":
    run()

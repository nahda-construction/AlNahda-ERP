"""Reproduce the isolated S4 milestone documentary reference and named engineer review."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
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

PAGE = "/employees/contracts/milestone-reference/"
FUNCTIONS = (
    "contracts_milestone_read(bigint,uuid,integer)",
    "contracts_milestone_record(bigint,uuid,integer,uuid,text)",
    "contracts_milestone_check(bigint,uuid,integer,uuid,text,uuid)",
)
RECORD = ("action","source","request_key","csrfmiddlewaretoken")
CHECK = ("action","snapshot","version","request_key","csrfmiddlewaretoken")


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
                   has_table_privilege(current_user,'contracts_syntheticmilestoneassignment','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_syntheticmilestonereview','SELECT,INSERT'),
                   has_table_privilege(current_user,'contracts_syntheticmilestonereference','SELECT,INSERT'),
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
                    """, [role, f"SELECT public.contracts_milestone_{phase}(%"]).fetchone()[0] == 2:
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
                return [response.status,response.redirected,rendered.querySelector("[data-snapshot]")?.dataset.snapshot];
            }))""", payload,
        )
        waiting.result()
    assert result[0] == result[1] and result[0][:2] == [200,True] and result[0][2], result
    return result[0][2]


def run():
    name=os.environ.get("POSTGRES_DB","")
    if not __debug__ or not re.fullmatch(r"erp_milestone_ref_[a-f0-9]{12}",name) or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Use only a fresh uniquely named local synthetic PostgreSQL database.")
    case_name=os.environ.get("MILESTONE_REFERENCE_CASE","save")
    assert case_name in {"save","concurrent"}
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    os.environ["GUNICORN_CMD_ARGS"]="--workers 2"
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
    from apps.projects.models import Project, WorkNode
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for routes in ("config.urls","config.owner_urls","config.technical_measure_urls","config.technical_history_urls"):
        try:
            resolve(PAGE,urlconf=routes)
        except Resolver404:
            pass
        else:
            raise AssertionError("Milestone reference leaked into existing app routes.")
    db=settings.DATABASES["default"]
    assert connection.pg_version//10000==18 and not Project.objects.exists()
    with connection.cursor() as c:
        c.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
                FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE datname=current_database()""")
        oid,host,port,owner=c.fetchone()
    assert (host,port,owner)==("127.0.0.1",int(db["PORT"]),db["USER"])
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture=AtomicInvoicePayableTests()
    fixture.setUp()
    case=fixture.case
    engineer=fixture.employee("synthetic-milestone-engineer",case.project,role="VIEWER")
    unrelated=fixture.employee("synthetic-milestone-viewer",case.project,role="VIEWER")
    scope_model=contracts.SyntheticMilestoneAssignment.objects.create(project=case.project,execution_item=case.node,
        recorder=fixture.operator,engineer=engineer,milestone_code="SYN-PLASTER-01",evidence_version="V1")
    outside_parent=WorkNode.objects.create(project=fixture.other_project,node_type="SCOPE",
        code="SYN-OUTSIDE-SCOPE",name="Other synthetic scope")
    outside_item=WorkNode.objects.create(project=fixture.other_project,parent=outside_parent,parent_type="SCOPE",
        node_type="ITEM",code="SYN-OUTSIDE-LEAF",name="Other synthetic item")
    outside_engineer=fixture.employee("synthetic-other-stage-engineer",fixture.other_project,role="VIEWER")
    outside_scope=contracts.SyntheticMilestoneAssignment.objects.create(project=fixture.other_project,
        execution_item=outside_item,recorder=fixture.other,engineer=outside_engineer,
        milestone_code="SYN-OUTSIDE-01",evidence_version="V1")
    password=token_hex(16)
    for user in (fixture.operator,engineer,unrelated,fixture.other,outside_engineer):
        user.set_password(password)
        user.save(update_fields=["password"])

    @owner_db
    def proofs():
        assert not any(m.objects.exists() for m in (
            purch.PurchaseEvidence,purch.ReceiptEvidence,purch.SupplierInvoice,purch.MatchDecision,purch.SupplierInvoiceApproval,
            acc.JournalDraft,acc.LedgerPosting,acc.LedgerLine,acc.SupplierMovement,acc.PostingReceipt,acc.ServiceAccrualClaim,
            StockMovement,CostEffect,contracts.SyntheticTechnicalMeasurement,contracts.SyntheticTechnicalMeasureCheck,
            contracts.SyntheticTechnicalHistoryMeasurement,contracts.SyntheticTechnicalHistoryCheck,
        ))
        assert not contracts.SyntheticMilestoneReference.objects.filter(assignment_id=outside_scope.id).exists()
        return (
            list(contracts.SyntheticMilestoneReference.objects.values_list(
                "id","assignment_id","source","recorded_by_id","recorded_at","replay_key")),
            list(contracts.SyntheticMilestoneReview.objects.values_list(
                "id","reference_id","reviewed_by_id","reviewed_at","replay_key")),
        )

    assert proofs()==([],[])
    role,role_password,secret="erp_milestone_"+token_hex(5),token_hex(16),token_hex(48)
    provision(connection,db,role,role_password)
    scope=signing.dumps({"project":str(case.project.id),"oid":oid,"entitlement":scope_model.id,"database":name,"role":role,
        "port":db["PORT"]},key=secret,salt="erp.synthetic-milestone-reference")
    started=timezone.now()

    def fields(page,keys):
        return {key:page.locator(f'[name="{key}"]').input_value() for key in keys}

    def csrf(page,data):
        token=next(cookie["value"] for cookie in page.context.cookies() if cookie["name"]=="csrftoken")
        return data|{"csrfmiddlewaretoken":token}

    with serve("config.milestone_reference_settings",name,role,role_password,secret,
               ERP_MILESTONE_REFERENCE_SCOPE=scope) as origin:
        url=origin+PAGE
        with sync_playwright() as playwright:
            executable=os.environ.get("FLOW_CHROMIUM")
            browser=playwright.chromium.launch(**({"executable_path":executable} if executable else {}))
            assert browser.new_page().goto(url).status==404
            recorder=login(browser,origin,fixture.operator,password,PAGE,use_next=False)
            reviewer=login(browser,origin,engineer,password,PAGE,use_next=False)
            expect(recorder.locator('[name="source"]')).to_have_value("")
            expect(recorder.get_by_text("SYN-PLASTER-01",exact=True)).to_have_count(1)
            expect(reviewer.get_by_role("button",name="راجع المرجع فنيًا")).to_have_count(0)
            assert recorder.locator('input:not([type="hidden"])').count()==1
            recorder.locator('[name="source"]').fill("SYN-EVIDENCE-EXT-514")
            record=fields(recorder,RECORD)
            assert recorder.request.post(url,form={k:v for k,v in record.items() if k!="csrfmiddlewaretoken"}).status==403
            assert recorder.request.post(url,form=record|{"source":"  "}).status==400
            for excess in ({"amount":"1"},{"quantity":"1"},{"completion":"100"},{"project":str(fixture.other_project.id)},
                           {"assignment":str(outside_scope.id)},{"weight":"1"}):
                assert recorder.request.post(url,form=record|excess).status==400
            assert reviewer.request.post(url,form=csrf(reviewer,record)).status==404
            for user in (fixture.other,outside_engineer,unrelated):
                rejected=login(browser,origin,user,password,PAGE)
                assert rejected.goto(url).status==404
                assert rejected.request.post(url,form=csrf(rejected,record)).status==404
            assert proofs()==([],[])
            if case_name=="concurrent":
                snapshot=concurrent_action(recorder,db,role,case.project.id,record,"record")
                recorder.goto(url)
            else:
                recorder.get_by_role("button",name="حفظ مرجع الدليل").click()
                snapshot=recorder.locator("[data-snapshot]").get_attribute("data-snapshot")
            expect(recorder.locator("p[role=status]")).to_have_text("المرجع محفوظ وينتظر المراجعة الفنية")
            before=proofs()
            assert len(before[0])==1 and not before[1]
            assert str(before[0][0][0])==snapshot and before[0][0][1:4]==(
                scope_model.id,"SYN-EVIDENCE-EXT-514",fixture.operator.id)
            assert started<=before[0][0][4]<=timezone.now()+timedelta(seconds=1)
            assert recorder.request.post(url,form=record|{"source":"SYN-REPLACEMENT"}).status==409
            assert recorder.request.post(url,form=record|{"request_key":str(uuid4())}).status==409
            reviewer.goto(url)
            check=fields(reviewer,CHECK)
            assert (check["snapshot"],check["version"])==(snapshot,"V1")
            assert reviewer.request.post(url,form=check|{"version":"V2"}).status==409
            assert reviewer.request.post(url,form=check|{"snapshot":str(uuid4())}).status==409
            assert recorder.request.post(url,form=csrf(recorder,check)).status==404
            for user in (fixture.other,outside_engineer,unrelated):
                rejected=login(browser,origin,user,password,PAGE)
                assert rejected.request.post(url,form=csrf(rejected,check)).status==404
            assert proofs()==before
            if case_name=="concurrent":
                assert concurrent_action(reviewer,db,role,case.project.id,check,"check")==snapshot
                reviewer.goto(url)
            else:
                reviewer.get_by_role("button",name="راجع المرجع فنيًا").click()
            expect(reviewer.locator("p[role=status]")).to_have_text("تمت مراجعة مرجع دليل المرحلة فنيًا")
            expect(reviewer.get_by_text(re.compile("لا يثبت صحة المستند أو إنجاز المرحلة"))).to_have_count(1)
            after=proofs()
            assert after[0]==before[0] and len(after[1])==1
            assert str(after[1][0][1])==snapshot and after[1][0][2]==engineer.id
            assert before[0][0][4]<=after[1][0][3]<=timezone.now()+timedelta(seconds=1)
            for page,request in ((recorder,record),(reviewer,check)):
                reply=page.request.post(url,form=request,max_redirects=0)
                assert reply.status==302 and reply.headers["location"].endswith(f"?saved={snapshot}")
            assert reviewer.request.post(url,form=check|{"request_key":str(uuid4())}).status==409
            assert proofs()==after
            print(f"{case_name}: Chromium {browser.version}; exact predefined milestone/reference and review witness, zero downstream effect")
            browser.close()


if __name__=="__main__":
    run()

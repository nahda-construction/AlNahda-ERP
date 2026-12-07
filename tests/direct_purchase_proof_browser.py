"""Reproduce the isolated browser recording of external direct-service purchase proof."""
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

PAGE = "/employees/purchasing/direct-purchase-proof/"
FUNCTIONS = (
    "purch_direct_proof_read(bigint,uuid,integer)",
    "purch_direct_proof_record(bigint,uuid,integer,uuid,text,text,text)",
)
INPUTS = ("reference", "quantity", "price", "replay_key", "csrfmiddlewaretoken")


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
                   has_table_privilege(current_user,'purchasing_purchaseevidence','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_purchaseline','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_syntheticdirectpurchaserecord','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_supplierinvoice','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_match_invoice(uuid,integer)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE')
        """).fetchone() == (False,) * 10


def concurrent_record(page, db, role, project_id, payload):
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
                          AND wait_event_type='Lock' AND query LIKE 'SELECT public.purch_direct_proof_record(%%'
                    """, [role]).fetchone()[0] == 2:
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
    assert result == [[200,True,"سُجّل دليل الشراء."]]*2, result

def run():
    db_name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or not re.fullmatch(r"erp_direct_purchase_[a-f0-9]{12}", db_name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use a fresh disposable loopback PostgreSQL 18 database.")
    scenario = os.environ.get("DIRECT_PROOF_CASE", "save")
    assert scenario in {"save", "concurrent", "prior", "nonleaf"}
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
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project, WorkNode
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for routes in ("config.urls","config.owner_urls","config.service_acceptance_urls","config.invoice_workflow_urls"):
        try:
            resolve(PAGE,urlconf=routes)
        except Resolver404:
            pass
        else:
            raise AssertionError("Synthetic capture route leaked into another application.")
    db = settings.DATABASES["default"]
    assert connection.pg_version // 10000 == 18 and not Project.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
                        FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()""")
        oid, host, port, owner = cursor.fetchone()
    assert (host,port,owner)==("127.0.0.1",int(db["PORT"]),db["USER"])
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    named = purch.SyntheticDirectPurchaseEntitlement.objects.create(
        project=case.project,company=case.company,supplier=case.vendor,work_node=case.node,
        recorder=fixture.operator,item_code="SYN-SERVICE",unit="EA",
    )
    other = fixture.employee("same-scope-no-direct-entitlement", case.project)
    password = token_hex(16)
    for user in (fixture.operator, fixture.other, other):
        user.set_password(password)
        user.save(update_fields=["password"])
    reference = "SYN-ORIGINAL-DIRECT-A17"
    if scenario == "prior":
        prior = fixture.purchase(route="FORMAL",kind="SERVICE",supplier=case.vendor,document_reference=reference)
    else:
        prior = None

    @owner_db
    def state():
        effects = (
            purch.ReceiptEvidence,purch.ReceiptLine,purch.SupplierInvoice,purch.InvoiceLine,
            purch.InvoiceNetEvidence,purch.MatchDecision,purch.MatchAllocation,purch.SupplierInvoiceApproval,
            purch.AtomicInvoiceRule,acc.JournalDraft,acc.LedgerPosting,acc.LedgerLine,acc.SupplierMovement,
            acc.PostingReceipt,acc.ServiceAccrualClaim,StockMovement,CostEffect,
        )
        assert not any(model.objects.exists() for model in effects)
        return tuple(model.objects.count() for model in (
            purch.PurchaseEvidence,purch.PurchaseLine,purch.SyntheticDirectPurchaseRecord,
        ))

    @owner_db
    def archive_child_fixture():
        WorkNode.objects.create(project=case.project,parent=case.node,parent_type="ITEM",node_type="ACTIVITY_1",
            code="SYN-ARCHIVED-CHILD",name="Synthetic archived child",status="ARCHIVED")

    @owner_db
    def proof():
        from hashlib import sha256
        row = purch.SyntheticDirectPurchaseRecord.objects.select_related("purchase_line__purchase").get()
        line = row.purchase_line
        source = line.purchase
        assert (source.project_id,source.supplier_id,source.document_reference,source.route,source.currency) == (
            case.project.id,case.vendor.id,reference,"DIRECT","EGP")
        assert source.identity == "SYN-DIRECT-PROOF/v1:" + sha256(reference.encode()).hexdigest()
        assert (line.number,line.item_code,line.kind,line.work_node_id,line.quantity,line.unit,line.unit_price) == (
            1,"SYN-SERVICE","SERVICE",case.node.id,Decimal(100),"EA",Decimal("12.5000"))
        assert row.entitlement_id==named.id and row.recorded_by_id==fixture.operator.id
        assert started<=row.recorded_at<=timezone.now() + timedelta(seconds=1)
        return (source.id,line.id,row.pk,row.recorded_at,row.request_digest)

    baseline = state()
    assert baseline == ((1,1,0) if prior else (0,0,0))
    role, role_password, secret = "erp_direct_"+token_hex(5),token_hex(16),token_hex(48)
    provision(connection,db,role,role_password)
    scope = signing.dumps({"project":str(case.project.id),"oid":oid,"entitlement":named.id,
        "database":db_name,"role":role,"port":db["PORT"]},key=secret,salt="erp.synthetic-direct-purchase-proof")
    started=timezone.now()
    with serve("config.direct_purchase_proof_settings",db_name,role,role_password,secret,
               ERP_DIRECT_PURCHASE_PROOF_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            executable=os.environ.get("FLOW_CHROMIUM")
            chromium=playwright.chromium.launch(**({"executable_path":executable} if executable else {}))
            assert chromium.new_page().goto(origin+PAGE).status==404
            operator=login(chromium,origin,fixture.operator,password,PAGE,use_next=False)
            expect(operator.locator('[name="reference"]')).to_have_value("")
            assert operator.locator('input[type="file"]').count()==0
            for field,value in {"reference":reference,"quantity":"100","price":"12.5000"}.items():
                operator.locator(f'[name="{field}"]').fill(value)
            payload={field:operator.locator(f'[name="{field}"]').input_value() for field in INPUTS}
            assert operator.request.post(origin+PAGE,form={k:v for k,v in payload.items() if k!="csrfmiddlewaretoken"}).status==403
            for user in (fixture.other,other):
                denied=login(chromium,origin,user,password,PAGE)
                assert denied.goto(origin+PAGE).status==404
                csrf=next(cookie["value"] for cookie in denied.context.cookies() if cookie["name"]=="csrftoken")
                assert denied.request.post(origin+PAGE,form=payload|{"csrfmiddlewaretoken":csrf}).status==404
            for bad in ({"reference":"   "},{"quantity":"0"},{"quantity":"-1"},{"price":"0"},
                        {"price":"1.00001"},{"currency":"USD"},{"supplier":str(fixture.other_project.id)}):
                assert operator.request.post(origin+PAGE,form=payload|bad).status==400, bad
            assert state()==baseline
            if scenario=="nonleaf":
                archive_child_fixture()
                assert operator.request.post(origin+PAGE,form=payload).status==404
                assert operator.goto(origin+PAGE).status==404
                assert state()==baseline
            elif prior:
                assert operator.request.post(origin+PAGE,form=payload).status==409
                assert state()==baseline
            else:
                if scenario=="concurrent":
                    concurrent_record(operator,db,role,case.project.id,payload)
                    operator.reload()
                else:
                    operator.get_by_role("button",name="حفظ دليل الشراء").click()
                expect(operator.get_by_role("status")).to_have_text("سُجّل دليل الشراء.")
                assert state()==(1,1,1)
                original=proof()
                for replay in (payload,payload|{"quantity":"100.0000","price":"12.50"}):
                    assert operator.request.post(origin+PAGE,form=replay).status==200
                for bad in ({"quantity":"101"},{"replay_key":str(uuid4())},{"reference":"SYN-CHANGED"}):
                    assert operator.request.post(origin+PAGE,form=payload|bad).status==409
                operator.reload()
                expect(operator.get_by_text(reference,exact=True)).to_have_count(1)
                assert proof()==original and state()==(1,1,1)
            print(f"{scenario}: Chromium {chromium.version}; exact references, provenance, scoped role, zero operational/financial effects")
            chromium.close()


if __name__ == "__main__":
    run()

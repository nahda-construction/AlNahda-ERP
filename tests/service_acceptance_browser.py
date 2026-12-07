"""Reproduce the isolated browser recording of an external partial service acceptance."""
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

PAGE = "/employees/purchasing/service-acceptance/"
FUNCTIONS = (
    "purch_service_acceptance_read(bigint,uuid,integer)",
    "purch_service_acceptance_record(bigint,uuid,integer,uuid,text,text,text,text,text)",
)
INPUTS = ("reference", "received", "accepted", "rejected", "reason", "replay_key", "csrfmiddlewaretoken")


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
                   has_table_privilege(current_user,'purchasing_syntheticserviceacceptancerecord','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_supplierinvoice','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_match_invoice(uuid,integer)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE')
        """).fetchone() == (False,) * 8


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
                          AND wait_event_type='Lock' AND query LIKE 'SELECT public.purch_service_acceptance_record(%%'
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
    assert result == [[200,True,"سُجّل الدليل."]]*2, result


def run():
    name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or not re.fullmatch(r"erp_service_receipt_[a-f0-9]{12}", name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use a fresh disposable PostgreSQL 18 database on loopback.")
    scenario = os.environ.get("SERVICE_ACCEPTANCE_CASE", "partial")
    if scenario not in {"partial", "pending", "duplicate-reference", "older-evidence"}:
        raise SystemExit("Unsupported acceptance evidence scenario.")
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
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    for urls in (
        "config.urls", "config.owner_urls", "config.invoice_entry_urls",
        "config.invoice_pilot_urls", "config.invoice_workflow_urls",
    ):
        try:
            resolve(PAGE, urlconf=urls)
        except Resolver404:
            pass
        else:
            raise AssertionError("New recorder route leaked into an existing application route tree.")

    db = settings.DATABASES["default"]
    version = connection.pg_version
    assert version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute("SELECT oid,host(inet_server_addr()),inet_server_port() FROM pg_database WHERE datname=current_database()")
        oid, host, port = cursor.fetchone()
    assert (host, port) == ("127.0.0.1", int(db["PORT"]))
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = PurchasingMatchTests()
    fixture.setUp()
    line = fixture.purchase(route="DIRECT", kind="SERVICE", quantity=100)
    grant = purch.SyntheticServiceAcceptanceEntitlement.objects.create(
        project=fixture.project, purchase_line=line, recorder=fixture.operator,
    )
    colleague = fixture.employee("no-service-record-entitlement", fixture.project)
    password = token_hex(16)
    for user in (fixture.operator, fixture.other, colleague):
        user.set_password(password)
        user.save(update_fields=["password"])
    reference = "SYN-EXTERNAL-ACCEPT-514"
    if scenario == "duplicate-reference":
        unrelated = fixture.purchase(route="DIRECT",kind="SERVICE",project=fixture.other_project)
        # The existing #34 evidence is created directly by the preflight owner, not overwritten.
        ref = purch.ReceiptEvidence.objects.create(purchase=unrelated.purchase,document_reference=reference)
        old = purch.ReceiptLine.objects.create(receipt=ref,purchase_line=unrelated,coverage_reference="SYN-OLDER-CERT",
            received=6,accepted=5,rejected=1,unit=unrelated.unit)
    elif scenario == "older-evidence":
        old = fixture.receipt(line, 5)
    else:
        old = None

    @owner_db
    def state():
        counts = tuple(model.objects.count() for model in (
            purch.PurchaseEvidence, purch.ReceiptEvidence, purch.ReceiptLine, purch.SyntheticServiceAcceptanceRecord,
            purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence, purch.MatchDecision, purch.MatchAllocation,
            purch.SupplierInvoiceApproval, purch.AtomicInvoiceRule, acc.JournalDraft, acc.LedgerPosting, acc.SupplierMovement,
            acc.PostingReceipt, acc.ServiceAccrualClaim, StockMovement, CostEffect,
        ))
        return (counts,list(purch.ReceiptLine.objects.order_by("id").values_list("id","receipt__document_reference",
                "purchase_line_id","received","accepted","rejected","service_effect_id")))

    @owner_db
    def proof():
        recorded = purch.SyntheticServiceAcceptanceRecord.objects.select_related("receipt_line__receipt").get()
        actual = recorded.receipt_line
        assert (recorded.entitlement_id,recorded.recorded_by_id,actual.purchase_line_id,actual.receipt.purchase_id) == (
            grant.id,fixture.operator.id,line.id,line.purchase_id,
        )
        assert actual.receipt.document_reference == reference and actual.unit == line.unit and actual.service_effect_id is None
        assert recorded.rejection_reason == "رفض 10 وحدات وفق المحضر الاصطناعي"
        assert (actual.received,actual.accepted,actual.rejected) == (
            Decimal("50"),Decimal(30 if scenario=="pending" else 40),Decimal("10"),
        )
        assert started <= recorded.recorded_at <= timezone.now() + timedelta(seconds=1)
        return recorded.pk,recorded.recorded_at,actual.id

    baseline = state()
    assert baseline[0][3:] == (0,) * 15
    role, role_password, key = "erp_receipt_" + token_hex(5),token_hex(16),token_hex(48)
    provision(connection,db,role,role_password)
    scope=signing.dumps({"project":str(fixture.project.id),"oid":oid,"entitlement":grant.id,
        "database":db["NAME"],"role":role,"port":db["PORT"]},key=key,salt="erp.synthetic-service-acceptance")
    started=timezone.now()
    with serve("config.service_acceptance_settings", db["NAME"], role, role_password, key,
               ERP_SERVICE_ACCEPTANCE_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            executable=os.environ.get("SERVICE_ACCEPTANCE_CHROMIUM")
            browser=playwright.chromium.launch(**({"executable_path":executable} if executable else {}))
            assert browser.new_page().goto(origin+PAGE).status==404
            operator=login(browser,origin,fixture.operator,password,PAGE,use_next=False)
            entries={"reference":reference,"received":"50","accepted":"30" if scenario=="pending" else "40",
                     "rejected":"10","reason":"رفض 10 وحدات وفق المحضر الاصطناعي"}
            for user in (fixture.other,colleague):
                denied=login(browser,origin,user,password,PAGE)
                assert denied.goto(origin+PAGE).status==404
                csrf=next(cookie["value"] for cookie in denied.context.cookies() if cookie["name"]=="csrftoken")
                assert denied.request.post(origin+PAGE,form=entries|{
                    "replay_key":str(uuid4()),"csrfmiddlewaretoken":csrf,
                }).status==404
            assert state()==baseline
            if scenario=="older-evidence":
                expect(operator.locator('[role="status"]')).to_contain_text("يوجد إثبات سابق")
                expect(operator.locator("form")).to_have_count(0)
                csrf=next(cookie["value"] for cookie in operator.context.cookies() if cookie["name"]=="csrftoken")
                refused=operator.request.post(origin+PAGE,form=entries|{"replay_key":str(uuid4()),"csrfmiddlewaretoken":csrf})
                assert refused.status==409 and state()==baseline
            else:
                expect(operator.locator('[name="reference"]')).to_have_value("")
                assert operator.locator('input[type="file"]').count()==0
                for field,value in entries.items():
                    operator.locator(f'[name="{field}"]').fill(value)
                payload={field:operator.locator(f'[name="{field}"]').input_value() for field in INPUTS}
                assert operator.request.post(origin+PAGE,form=entries).status==403
                for override in (
                    {"received":"101"},{"accepted":"45"},{"accepted":"-1"},{"received":"50.00001"},
                    {"reason":""},{"reference":""},{"rejected":"0"},{"unit":"FALSE"},{"purchase_line":str(uuid4())},
                ):
                    invalid=operator.request.post(origin+PAGE,form=payload|override)
                    assert invalid.status==400,(override,invalid.status)
                assert state()==baseline
                if scenario=="duplicate-reference":
                    with operator.expect_response(lambda response: response.url==origin+PAGE) as clash:
                        operator.get_by_role("button",name="حفظ دليل القبول الجزئي").click()
                    assert clash.value.status==409 and state()==baseline
                else:
                    if scenario=="pending":
                        concurrent_record(operator,db,role,fixture.project.id,payload)
                        operator.reload()
                        print("PASS two Chrome requests overlapped at the PostgreSQL project lock and returned the same evidence.")
                    else:
                        operator.get_by_role("button",name="حفظ دليل القبول الجزئي").click()
                    expect(operator.locator('[role="status"]')).to_have_text("سُجّل الدليل.")
                    expect(operator.locator("#proof-received")).to_have_text("50")
                    expect(operator.locator("#proof-accepted")).to_have_text(entries["accepted"])
                    expect(operator.locator("#proof-rejected")).to_have_text("10")
                    expect(operator.locator("#proof-pending")).to_have_text("10" if scenario=="pending" else "0")
                    expect(operator.locator("#proof-not-received")).to_have_text("50")
                    expect(operator.locator("time")).to_have_count(1)
                    recorded=proof()
                    assert state()[0]==(1,1,1,1)+(0,)*14
                    operator.reload()
                    expect(operator.locator('[role="status"]')).to_have_text("سُجّل الدليل.")
                    assert operator.request.post(origin+PAGE,form=payload).status==200
                    assert proof()==recorded
                    for changed in ({"reference":"SYN-NEW-REF"},{"reason":"سبب مختلف"},{"replay_key":str(uuid4())}):
                        assert operator.request.post(origin+PAGE,form=payload|changed).status==409
                    assert proof()==recorded and state()[0]==(1,1,1,1)+(0,)*14
            print(f"PASS {scenario}: Chromium {browser.version}, PostgreSQL {version}; scoped #34 evidence only, "
                  "no invoice, matching, approval, stock or accounting effects.")
            browser.close()


if __name__ == "__main__":
    run()

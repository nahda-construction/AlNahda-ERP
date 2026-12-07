"""Test the independent policy-bound entry and readiness portion in real Chromium."""
import os
import re
from secrets import token_hex

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import INPUTS, login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/purchasing/invoice-workflow/"
QUEUE = PAGE + "review/"
FUNCTIONS = (
    "purch_workflow_sources(bigint,uuid,integer)", "purch_workflow_queue(bigint,uuid,integer)",
    "purch_workflow_read(bigint,uuid,integer,uuid)",
    "purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text)",
)


def provision(connection, db, role, password):
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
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
            SELECT has_table_privilege(current_user,'purchasing_supplierinvoice','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_atomicinvoicerule','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.acc_approve_and_post(uuid,integer,integer,uuid)','EXECUTE')
        """).fetchone() == (False,) * 6


def run():
    name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or not re.fullmatch(r"erp_invoice_entry_policy_[a-f0-9]{12}", name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use only a fresh uniquely named PostgreSQL 18 database in a disposable loopback cluster.")
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve

    from apps.accounting import models as acc
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for urls in ("config.urls", "config.owner_urls", "config.invoice_pilot_urls", "config.invoice_entry_urls"):
        for path in (PAGE, QUEUE, PAGE + "start/"):
            try:
                resolve(path, urlconf=urls)
            except Resolver404:
                pass
            else:
                raise AssertionError("Synthetic workflow opened in another app route set.")

    db = settings.DATABASES["default"]
    version = connection.pg_version
    assert version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute("SELECT oid,host(inet_server_addr()),inet_server_port() FROM pg_database WHERE datname=current_database()")
        oid, host, port = cursor.fetchone()
    assert (host, port) == ("127.0.0.1", int(db["PORT"]))
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    policy = purch.SyntheticInvoiceWorkflowPolicy.objects.create(project=case.project, company=case.company,
        expense=case.direct, payable=case.control, center=case.center)

    def evidence(kind, supplemental=False):
        base = fixture.purchase(route="DIRECT", kind=kind, supplier=case.vendor)
        item = purch.PurchaseLine.objects.create(
            purchase=base.purchase, number=2, item_code=base.item_code, kind=kind,
            work_node=case.node, quantity=80, unit="EA", unit_price="12.5000",
        )
        proof = fixture.receipt(item, 80)
        if supplemental:
            fixture.receipt(item, 80)
        return proof

    accepted = [evidence("SERVICE"), evidence("SERVICE")]
    excluded = [evidence("GOODS"), evidence("SERVICE", supplemental=True)]
    password = token_hex(16)
    for actor in (fixture.operator, fixture.manager, fixture.other):
        actor.set_password(password)
        actor.save(update_fields=["password"])

    @owner_db
    def counts():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence, purch.SyntheticInvoiceEntry,
            purch.SyntheticInvoiceWorkflowDraft, purch.AtomicInvoiceRule, purch.SupplierInvoiceApproval,
            acc.JournalDraft, acc.LedgerPosting, acc.SupplierMovement, acc.PostingReceipt, StockMovement,
        ))

    @owner_db
    def verify_witnesses():
        rows = list(purch.SyntheticInvoiceWorkflowDraft.objects.order_by(
            "invoice__invoice__supplier_reference").values_list(
                "policy_id", "invoice__receipt_line_id", "invoice__preparer_id"))
        assert rows == [(policy.id, proof.id, fixture.operator.id) for proof in accepted], rows
        assert purch.MatchAllocation.objects.count() == 2

    assert counts() == (0,) * 12
    role, role_password, key = "erp_entry_" + token_hex(5), token_hex(16), token_hex(48)
    provision(connection, db, role, role_password)
    shared = {"project": str(case.project.id), "oid": oid, "database": db["NAME"], "role": role, "port": db["PORT"]}
    entry = signing.dumps(shared, key=key, salt="erp.synthetic-invoice-entry")
    scope = signing.dumps(shared | {"id": policy.id}, key=key, salt="erp.synthetic-invoice-workflow")
    with serve("config.invoice_workflow_settings", db["NAME"], role, role_password, key,
        ERP_INVOICE_ENTRY_SCOPE=entry, ERP_INVOICE_WORKFLOW_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            executable = os.environ.get("FLOW_CHROMIUM")
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            operator = login(browser, origin, fixture.operator, password, PAGE, use_next=False)
            manager = login(browser, origin, fixture.manager, password, QUEUE, use_next=False)
            for rejected in excluded:
                expect(operator.locator(f'option[value="{rejected.id}"]')).to_have_count(0)
            for i, proof in enumerate(accepted, start=1):
                operator.goto(origin + PAGE)
                assert operator.locator('[name="supplier_reference"]').input_value() == ""
                for name, value in {"supplier_reference": f"SYN-POLICY-{i}", "quantity": "80",
                                    "price": "12.5000", "net": "1000.00", "document": f"SYN-NET-{i}"}.items():
                    operator.locator(f'[name="{name}"]').fill(value)
                operator.locator('[name="acceptance"]').select_option(str(proof.id))
                payload = {key: operator.locator(f'[name="{key}"]').input_value() for key in INPUTS}
                for rejected in excluded:
                    bad = operator.request.post(origin + PAGE, form=payload | {"acceptance": str(rejected.id)})
                    assert bad.status == 400, bad.status
                assert counts() == (i - 1,) * 5 + (0,) * 7
                operator.get_by_role("button", name="حفظ الفاتورة للمراجعة").click()
                expect(operator.get_by_role("status")).to_have_text("جاهزة للمراجعة")
                assert operator.request.post(origin + PAGE, form=payload).url == operator.url
                manager.goto(origin + QUEUE)
                manager.get_by_role("link", name=f"SYN-POLICY-{i}").click()
                expect(manager.get_by_role("status")).to_have_text("جاهزة للمراجعة")
                assert manager.get_by_role("button").count() == 0
                assert manager.request.post(manager.url, form={"action": "approve"}).status in {403, 405}
                assert counts() == (i,) * 5 + (0,) * 7
            verify_witnesses()
            print(f"PASS: Chromium {browser.version}, PostgreSQL {version}; two fresh restricted browser drafts under one policy; "
                  "excluded goods/multiple acceptance rejected, replay safe, no enrollment, approval or financial effects.")
            browser.close()


if __name__ == "__main__":
    run()

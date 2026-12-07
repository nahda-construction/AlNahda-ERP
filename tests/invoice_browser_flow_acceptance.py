"""Synthetic #42 entry → local setup → #40 manager posting; never use a shared database."""
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
import os
import re
from secrets import token_hex
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen
from uuid import UUID

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_entry_browser_acceptance import PAGE, QUEUE, login, provision
from tests.invoice_pilot_browser_acceptance import (
    PILOT, form_data, owner_db, pin_fixture, provision_runtime, runtime_connection,
)


@contextmanager
def serve(settings_module, database, runtime_role, password, secret, **scope):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    host = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--no-control-socket", "--bind", f"127.0.0.1:{port}", "config.wsgi"],
        env=os.environ | {"DJANGO_SETTINGS_MODULE": settings_module, "POSTGRES_DB": database,
                          "DJANGO_SECRET_KEY": secret, "POSTGRES_USER": runtime_role,
                          "POSTGRES_PASSWORD": password} | scope,
    ) as server:
        try:
            deadline = monotonic() + 15
            while True:
                try:
                    with urlopen(host + "/healthz/", timeout=1) as health:
                        assert health.status == 200
                    break
                except (URLError, TimeoutError):
                    if server.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(0.1)
            yield host
        finally:
            server.terminate()
            server.wait(timeout=10)


def rename_exact_synthetic_database(db, old_name, new_name, db_oid, retired_role):
    # Caller closes all phase-1 HTTP and Django connections before this step.
    expected = re.fullmatch(r"erp_invoice_entry_flow_([a-f0-9]{12})", old_name)
    if not (
        expected and new_name == "erp_invoice_pilot_flow_" + expected.group(1)
        and re.fullmatch(r"erp_entry_[a-f0-9]{10}", retired_role)
        and db["HOST"] == "127.0.0.1" and db["NAME"] == old_name
    ):
        raise RuntimeError("Refusing to operate outside this scenario's disposable database.")
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as setup:
        assert setup.execute(
            "SELECT oid FROM pg_database WHERE datname=current_database() AND datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)"
        ).fetchone() == (db_oid,)
        assert setup.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datid=%s AND pid<>pg_backend_pid()", [db_oid],
        ).fetchone() == (0,)
        # This per-run login has only grants, not objects. Refuse unexpected ownership.
        assert setup.execute(
            "SELECT count(*) FROM pg_shdepend JOIN pg_roles ON refobjid=oid "
            "WHERE rolname=%s AND deptype='o' AND refclassid='pg_authid'::regclass", [retired_role],
        ).fetchone() == (0,)
        setup.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(retired_role)))
        setup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(retired_role)))
        setup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(retired_role)))
    maintenance = db | {"NAME": "postgres"}
    with runtime_connection(maintenance, db["USER"], db["PASSWORD"]) as setup:
        setup.autocommit = True
        assert setup.execute(
            "SELECT oid FROM pg_database WHERE datname=%s", [old_name],
        ).fetchone() == (db_oid,)
        assert setup.execute("SELECT count(*) FROM pg_stat_activity WHERE datid=%s", [db_oid]).fetchone() == (0,)
        assert setup.execute("SELECT to_regrole(%s)", [retired_role]).fetchone() == (None,)
        assert setup.execute("SELECT oid FROM pg_database WHERE datname=%s", [new_name]).fetchone() is None
        setup.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
            sql.Identifier(old_name), sql.Identifier(new_name),
        ))
        assert setup.execute("SELECT oid FROM pg_database WHERE datname=%s", [new_name]).fetchone() == (db_oid,)


def run():
    old_name = os.environ.get("POSTGRES_DB", "")
    tagged = re.fullmatch(r"erp_invoice_entry_flow_([a-f0-9]{12})", old_name)
    if not __debug__ or not tagged or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use the required uniquely named, fresh disposable PostgreSQL database on literal loopback.")
    scenario = os.environ.get("FLOW_SCENARIO", "posting")
    if scenario not in {"posting", "stale", "closed"}:
        raise SystemExit("FLOW_SCENARIO must be posting, stale or closed.")
    new_name = "erp_invoice_pilot_flow_" + tagged.group(1)
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection, connections
    from django.utils import timezone
    from apps.accounting import models as acc
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from apps.purchasing.services import invoice_readiness
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    db = settings.DATABASES["default"]
    version = connection.pg_version
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT d.oid, host(inet_server_addr()), inet_server_port(), r.rolname
            FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()
        """)
        db_oid, pg_host, pg_port, db_owner = cursor.fetchone()
    assert (version // 10000, pg_host, pg_port, db_owner) == (18, "127.0.0.1", int(db["PORT"]), db["USER"])
    assert not Project.objects.exists() and not purch.SupplierInvoice.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    purchase = fixture.purchase(route="DIRECT", kind="SERVICE", supplier=case.vendor)
    item = purch.PurchaseLine.objects.create(
        purchase=purchase.purchase, number=2, item_code=purchase.item_code, kind="SERVICE",
        work_node=case.node, quantity=100, unit="EA", unit_price="12.5000",
    )
    acceptance = fixture.receipt(item, 80)
    day = timezone.localdate()
    window = case.window
    if not window.starts_on <= day < window.ends_on:
        window = acc.AnalysisWindow.objects.create(company=case.company, starts_on=day, ends_on=day + timedelta(days=1))
    fixture.manager.user_permissions.add(case.permission("acc_view"))
    password = token_hex(12)
    for user in (fixture.operator, fixture.manager):
        user.set_password(password)
        user.save(update_fields=["password"])

    @owner_db
    def effects():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoiceApproval, purch.AtomicInvoicePosting, acc.JournalDraft, acc.LedgerPosting,
            acc.LedgerLine, acc.SupplierMovement, acc.PostingReceipt, StockMovement,
        ))

    @owner_db
    def identity():
        invoice = purch.SupplierInvoice.objects.get()
        line = purch.InvoiceLine.objects.get(invoice=invoice)
        net = purch.InvoiceNetEvidence.objects.get(invoice=invoice, revision=1)
        marker = purch.SyntheticInvoiceEntry.objects.get(invoice=invoice)
        assert (invoice.id, invoice.project_id, invoice.supplier_id, invoice.currency, invoice.supplier_reference) == (
            invoice_id, fixture.project.id, case.vendor.id, "EGP", "SYN-FLOW-001")
        assert (line.number, line.purchase_line_id, line.quantity, line.unit_price) == (1, item.id, 80, Decimal("12.50"))
        assert (marker.receipt_line_id, marker.preparer_id, net.prepared_by_id, net.documented_net, net.reference) == (
            acceptance.id, fixture.operator.id, fixture.operator.id, "1000.00", "SYN-DOC-FLOW-001")
        assert purch.MatchAllocation.objects.filter(decision_id=line.id, receipt_line_id=acceptance.id, quantity=80).exists()
        return (invoice.id, line.id, net.id, marker.request_key)

    assert not any(model.objects.exists() for model in (
        purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence, purch.SyntheticInvoiceEntry,
        purch.AtomicInvoiceRule, purch.SupplierInvoiceApproval, acc.LedgerPosting,
    ))
    assert effects() == (0,) * 8
    entry_role, entry_key = "erp_entry_" + token_hex(5), token_hex(16)
    provision(connection, db, entry_role, entry_key)
    with runtime_connection(db, entry_role, entry_key) as restricted:
        assert restricted.execute("""
            SELECT has_table_privilege(current_user,'purchasing_atomicinvoicerule','INSERT'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE')
        """).fetchone() == (False, False)
    entry_secret = token_hex(48)
    entry_manifest = signing.dumps({"project": str(fixture.project.id), "oid": db_oid, "database": old_name,
        "role": entry_role, "port": db["PORT"]}, key=entry_secret, salt="erp.synthetic-invoice-entry")

    executable = os.environ.get("FLOW_CHROMIUM")
    with serve("config.invoice_entry_settings", old_name, entry_role, entry_key, entry_secret,
               ERP_INVOICE_ENTRY_SCOPE=entry_manifest) as host:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            operator = login(browser, host, fixture.operator, password, use_next=False)
            assert operator.locator('[name="supplier_reference"]').input_value() == ""
            operator.locator('[name="acceptance"]').select_option(str(acceptance.id))
            for field, value in {
                "supplier_reference": "SYN-FLOW-001", "quantity": "80", "price": "12.5000",
                "net": "1000.00", "document": "SYN-DOC-FLOW-001",
            }.items():
                operator.locator(f'[name="{field}"]').fill(value)
            operator.get_by_role("button", name="حفظ الفاتورة للمراجعة").click()
            expect(operator.get_by_role("status")).to_have_text("جاهزة للمراجعة")
            invoice_id = UUID(operator.url.rstrip("/").rsplit("/", 1)[1])
            before = identity()
            manager = login(browser, host, fixture.manager, password, QUEUE, use_next=False)
            manager.get_by_role("link", name="SYN-FLOW-001").click()
            assert manager.url == operator.url
            expect(manager.get_by_role("status")).to_have_text("جاهزة للمراجعة")
            assert not manager.get_by_role("button").count()
            assert effects() == (0,) * 8
            chromium = browser.version
            browser.close()

    assert identity() == before
    connections.close_all()
    rename_exact_synthetic_database(db, old_name, new_name, db_oid, entry_role)
    db["NAME"] = new_name
    connection.settings_dict["NAME"] = new_name
    os.environ["POSTGRES_DB"] = new_name
    assert identity() == before
    assert effects() == (0,) * 8
    assert not purch.AtomicInvoiceRule.objects.exists()
    (
        supplier_id, source_project, source_receipt
    ) = purch.SyntheticInvoiceEntry.objects.values_list("invoice__supplier_id", "invoice__project_id", "receipt_line_id").get(
        invoice_id=invoice_id,
    )
    assert (supplier_id, source_project, source_receipt) == (case.vendor.id, fixture.project.id, acceptance.id)
    ready = invoice_readiness(fixture.operator, invoice_id)
    assert ready["ready"]
    purch.AtomicInvoiceRule.objects.create(
        invoice_id=invoice_id, company=case.company, project=fixture.project, supplier=case.vendor,
        expense=case.direct, payable=case.control, center=case.center, window=window,
        document_date=day, service_date=day, accepted_on=day, entry_date=day,
        readiness_fingerprint=ready["fingerprint"], rule_version="S2-PURCH-INVOICE-PAYABLE-01/v1",
        maker=get_user_model().objects.create_user(username="flow-fixture-maker", is_active=False),
        publisher=get_user_model().objects.create_user(username="flow-fixture-publisher", is_active=False),
    )
    assert identity() == before and purch.AtomicInvoiceRule.objects.get().invoice_id == invoice_id
    pilot_role, pilot_key = "erp_pilot_" + token_hex(5), token_hex(16)
    provision_runtime(connection, db, pilot_role, pilot_key)
    with runtime_connection(db, pilot_role, pilot_key) as restricted:
        assert restricted.execute("""
            SELECT has_table_privilege(current_user,'purchasing_atomicinvoicerule','INSERT'),
                   has_function_privilege(current_user,'public.purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE')
        """).fetchone() == (False, False, True)
    pilot_secret = token_hex(48)
    pilot_manifest = pin_fixture(connection, db, pilot_role, invoice_id, fixture.project.id, pilot_secret)

    @owner_db
    def change_after_display():
        if scenario == "closed":
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.acc_close_company_window(%s)", [window.id])
        else:
            fixture.net(purch.SupplierInvoice.objects.get(pk=invoice_id), "1000.00", revision=2)

    @owner_db
    def ledger():
        approval = purch.SupplierInvoiceApproval.objects.get()
        link = purch.AtomicInvoicePosting.objects.get()
        receipt = acc.PostingReceipt.objects.get()
        assert (approval.invoice_id, approval.approver_id, link.rule_id, link.approval_id) == (
            invoice_id, fixture.manager.id, invoice_id, approval.id,
        )
        assert acc.SupplierMovement.objects.get().signed_amount == 1000
        assert list(acc.LedgerLine.objects.order_by("position").values_list("side", "account_id", "amount")) == [
            ("DEBIT", case.direct.id, Decimal("1000.00")), ("CREDIT", case.control.id, Decimal("1000.00")),
        ]
        assert acc.JournalAudit.objects.filter(actor=fixture.manager, event="APPROVED").exists()
        return receipt.id

    with serve("config.invoice_pilot_settings", new_name, pilot_role, pilot_key, pilot_secret,
               ERP_INVOICE_PILOT_MANIFEST=pilot_manifest) as host:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            manager = login(browser, host, fixture.manager, password, PILOT)
            assert manager.goto(host + PAGE).status == 404
            manager.goto(host + PILOT)
            manager.locator('button[value="prepare"]').click()
            expect(manager.get_by_role("status")).to_contain_text("مستوفاة")
            submitted = form_data(manager, "approve")
            assert effects() == (0,) * 8
            if scenario == "posting":
                manager.locator('button[value="approve"]').click()
                expect(manager.get_by_role("status")).to_contain_text("حُفظ الاعتماد وقيد الذمة معًا")
                href = manager.get_by_role("link", name="عرض إيصال القيد").get_attribute("href")
                receipt_id = ledger()
                assert str(receipt_id) in href and manager.goto(host + href).status == 200
                replay = manager.request.post(host + PILOT, form=submitted)
                assert replay.ok and str(receipt_id) in replay.text()
                assert ledger() == receipt_id and effects() == (1, 1, 1, 1, 2, 1, 1, 0)
            else:
                change_after_display()
                with manager.expect_response(lambda response: response.url == host + PILOT) as blocked:
                    manager.locator('button[value="approve"]').click()
                assert blocked.value.status == 409
                expect(manager.get_by_role("status")).not_to_contain_text("حُفظ")
                assert effects() == (0,) * 8
            assert identity() == before
            browser.close()
    print(f"PASS {scenario}: Chromium {chromium}; PostgreSQL {version}; same OID {db_oid}, invoice {invoice_id}; "
          "distinct restricted runtimes, one authorized synthetic fixture handoff; "
          + ("one EGP 1000 balanced posting/receipt and safe replay, no stock." if scenario == "posting"
             else "blocked after readiness display, no approval, journal, ledger, payable, receipt, or stock."))


if __name__ == "__main__":
    run()

"""Follow a browser-created synthetic purchase, receipt and invoice through the selected acceptance scenario."""
from datetime import timedelta
from decimal import Decimal
import os
import re
from secrets import token_hex
from uuid import UUID

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.direct_purchase_proof_browser import PAGE as PURCHASE_PAGE, provision as provision_purchase
from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.invoice_policy_browser_acceptance import PAGE, QUEUE, provision as provision_posting
from tests.service_acceptance_browser import PAGE as RECEIPT_PAGE, provision as provision_recorder


READINESS_FUNCTIONS = (
    "purch_workflow_sources(bigint,uuid,integer)",
    "purch_workflow_queue(bigint,uuid,integer)",
    "purch_workflow_read(bigint,uuid,integer,uuid)",
    "purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text)",
    "purch_workflow_offer(bigint,uuid,integer,uuid)",
)


def handoff(db, name, oid, role, *, from_purchase=False):
    prefixes = (("erp_direct_purchase_", "erp_service_receipt_", "erp_direct_") if from_purchase
                else ("erp_service_receipt_", "erp_invoice_entry_policy_", "erp_receipt_"))
    old, new, retired = prefixes
    tag = re.fullmatch(old + r"([a-f0-9]{12})", db["NAME"])
    if not (tag and name == new + tag[1] and db["HOST"] == "127.0.0.1"
            and re.fullmatch(retired + r"[a-f0-9]{10}", role)):
        raise RuntimeError("Only the current disposable receipt DB may be renamed.")
    with runtime_connection(db, db["USER"], db["PASSWORD"]) as setup:
        assert setup.execute("""
            SELECT oid FROM pg_database WHERE datname=current_database()
              AND datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
        """).fetchone() == (oid,)
        assert setup.execute("SELECT count(*) FROM pg_stat_activity WHERE datid=%s AND pid<>pg_backend_pid()", [oid]).fetchone() == (0,)
        assert setup.execute("""
            SELECT count(*) FROM pg_shdepend JOIN pg_roles ON refobjid=oid
            WHERE rolname=%s AND deptype='o' AND refclassid='pg_authid'::regclass
        """, [role]).fetchone() == (0,)
        for statement in ("ALTER ROLE {} NOLOGIN", "DROP OWNED BY {}", "DROP ROLE {}"):
            setup.execute(sql.SQL(statement).format(sql.Identifier(role)))
    with runtime_connection(db | {"NAME": "postgres"}, db["USER"], db["PASSWORD"]) as maintenance:
        maintenance.autocommit = True
        assert maintenance.execute("SELECT oid FROM pg_database WHERE datname=%s", [db["NAME"]]).fetchone() == (oid,)
        assert maintenance.execute("SELECT count(*) FROM pg_stat_activity WHERE datid=%s", [oid]).fetchone() == (0,)
        assert maintenance.execute("SELECT to_regrole(%s)", [role]).fetchone() == (None,)
        assert maintenance.execute("SELECT oid FROM pg_database WHERE datname=%s", [name]).fetchone() is None
        maintenance.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
            sql.Identifier(db["NAME"]), sql.Identifier(name)))
        assert maintenance.execute("SELECT oid FROM pg_database WHERE datname=%s", [name]).fetchone() == (oid,)


def provision_readiness(connection, db, role, password):
    name = sql.Identifier(role)
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(name, sql.Literal(password)))
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]), name))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        cursor.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user, public.auth_group, public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(name, name, name))
        for signature in READINESS_FUNCTIONS:
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public." + signature + " TO {}").format(name))
    with runtime_connection(db, role, password) as runtime:
        assert runtime.execute("""
            SELECT has_function_privilege(current_user,'public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.acc_approve_and_post(uuid,integer,integer,uuid)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_service_acceptance_record(bigint,uuid,integer,uuid,text,text,text,text,text)','EXECUTE'),
                   has_table_privilege(current_user,'purchasing_receiptline','INSERT'),
                   has_table_privilege(current_user,'purchasing_supplierinvoice','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT')
        """).fetchone() == (False,) * 7


def run():
    name = os.environ.get("POSTGRES_DB", "")
    match = re.fullmatch(r"erp_direct_purchase_([a-f0-9]{12})", name)
    if not __debug__ or not match or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use a fresh unique PostgreSQL 18 database on a disposable loopback cluster.")
    scenario = os.environ.get("PURCHASE_TO_INVOICE_CASE", "cap")
    accepted, billed = {"cap": (40, 40), "over": (40, 41), "post": (40, 40)}[scenario]
    posting = scenario == "post"
    ready = billed == accepted
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()

    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.utils import timezone
    from apps.accounting import models as acc
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    db = settings.DATABASES["default"]
    assert connection.pg_version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT d.oid, host(inet_server_addr()), inet_server_port(), r.rolname
            FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()
        """)
        oid, host, port, db_owner = cursor.fetchone()
    assert (host, port, db_owner) == ("127.0.0.1", int(db["PORT"]), db["USER"])
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    purchase_grant = purch.SyntheticDirectPurchaseEntitlement.objects.create(project=case.project,
        company=case.company,supplier=case.vendor,work_node=case.node,recorder=fixture.operator,
        item_code="SYN-SERVICE",unit="EA")
    day = timezone.localdate()
    if not case.window.starts_on <= day < case.window.ends_on:
        acc.AnalysisWindow.objects.create(company=case.company, starts_on=day, ends_on=day + timedelta(days=1))
    fixture.operator.user_permissions.add(case.permission("acc_view"), case.permission("acc_prepare"))
    fixture.manager.user_permissions.add(case.permission("acc_view"), case.permission("acc_review"))
    if posting:
        # Reuse the exact #44 synthetic manager profile.
        fixture.manager.user_permissions.add(case.permission("acc_post"))
    password = token_hex(16)
    for actor in (fixture.operator, fixture.manager):
        actor.set_password(password)
        actor.save(update_fields=["password"])

    @owner_db
    def effects():
        assert not any(model.objects.exists() for model in (
            purch.SupplierInvoiceApproval, purch.AtomicInvoiceRule, purch.AtomicInvoicePosting,
            acc.JournalDraft, acc.LedgerPosting, acc.LedgerLine, acc.SupplierMovement, acc.PostingReceipt,
            acc.ServiceAccrualClaim, StockMovement, CostEffect,
        ))
        with connection.cursor() as cursor:
            for table in ("purchasing_workflow_first_payable", "purchasing_workflow_post_intent"):
                cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
                assert cursor.fetchone() == (0,)

    @owner_db
    def evidence():
        assert purch.ReceiptEvidence.objects.count() == purch.ReceiptLine.objects.count() == 1
        row = purch.SyntheticServiceAcceptanceRecord.objects.select_related("receipt_line__receipt").get()
        line = row.receipt_line
        assert (line.received, line.accepted, line.rejected, line.purchase_line_id, line.unit, line.service_effect_id) == (
            Decimal(50), Decimal(accepted), Decimal(10), item.id, item.unit, None)
        assert line.received - line.accepted - line.rejected == 0
        assert (line.receipt.document_reference,row.recorded_by_id,row.entitlement_id) == (
            "SYN-RECEIPT-READINESS",fixture.operator.id,grant.id)
        return (line.receipt_id, line.id, row.pk, row.recorded_at, row.request_key, row.request_digest)

    @owner_db
    def invoice_proof():
        invoice = purch.SupplierInvoice.objects.get()
        line = purch.InvoiceLine.objects.get(invoice=invoice)
        net = purch.InvoiceNetEvidence.objects.get(invoice=invoice)
        source = purch.SyntheticInvoiceEntry.objects.get(invoice=invoice)
        assert (invoice.project_id, invoice.supplier_id, invoice.currency) == (case.project.pk, case.vendor.pk, "EGP")
        assert (line.purchase_line_id, line.quantity, line.unit_price, source.receipt_line_id) == (
            item.pk, Decimal("40"), Decimal("12.5000"), witness[1],
        )
        assert Decimal(net.documented_net) == Decimal("500.00")
        return invoice.pk, line.pk, net.pk, source.request_digest

    def empty_invoice():
        assert not any(model.objects.exists() for model in (
            purch.SupplierInvoice, purch.InvoiceLine, purch.MatchDecision, purch.MatchAllocation,
            purch.InvoiceNetEvidence, purch.SyntheticInvoiceEntry, purch.SyntheticInvoiceWorkflowDraft,
        ))

    empty_invoice()
    effects()
    assert not any(model.objects.exists() for model in (
        purch.ReceiptEvidence, purch.ReceiptLine, purch.SyntheticServiceAcceptanceRecord,
    ))
    @owner_db
    def purchase_proof():
        assert purch.PurchaseEvidence.objects.count()==purch.PurchaseLine.objects.count()==1
        row=purch.SyntheticDirectPurchaseRecord.objects.select_related("purchase_line__purchase").get()
        line=row.purchase_line
        header=line.purchase
        assert (header.project_id,header.supplier_id,header.route,header.currency,header.document_reference) == (
            case.project.id,case.vendor.id,"DIRECT","EGP","SYN-CHAIN-PURCHASE")
        assert (line.work_node_id,line.kind,line.number,line.unit,line.quantity,line.unit_price) == (
            case.node.id,"SERVICE",1,"EA",Decimal(100),Decimal("12.5000"))
        assert (row.entitlement_id,row.recorded_by_id)==(purchase_grant.id,fixture.operator.id)
        return (header.id,line.id,row.pk,row.recorded_at,row.request_key,row.request_digest)

    assert not any(model.objects.exists() for model in (
        purch.PurchaseEvidence,purch.PurchaseLine,purch.SyntheticDirectPurchaseRecord,
    ))
    executable = os.environ.get("FLOW_CHROMIUM")
    purchase_role, purchase_password, purchase_secret = "erp_direct_"+token_hex(5),token_hex(16),token_hex(48)
    os.environ["GUNICORN_CMD_ARGS"] = "--workers 2"
    provision_purchase(connection,db,purchase_role,purchase_password)
    purchase_manifest=signing.dumps({"project":str(case.project.id),"oid":oid,"database":name,
        "role":purchase_role,"port":db["PORT"],"entitlement":purchase_grant.id},
        key=purchase_secret,salt="erp.synthetic-direct-purchase-proof")
    with sync_playwright() as playwright:
        chromium=playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
        with serve("config.direct_purchase_proof_settings",name,purchase_role,purchase_password,purchase_secret,
                   ERP_DIRECT_PURCHASE_PROOF_SCOPE=purchase_manifest) as origin:
            operator=login(chromium,origin,fixture.operator,password,PURCHASE_PAGE,use_next=False)
            expect(operator.locator('[name="reference"]')).to_have_value("")
            for field,value in {"reference":"SYN-CHAIN-PURCHASE","quantity":"100","price":"12.5000"}.items():
                operator.locator(f'[name="{field}"]').fill(value)
            operator.get_by_role("button",name="حفظ دليل الشراء").click()
            expect(operator.get_by_role("status")).to_have_text("سُجّل دليل الشراء.")
            operator.context.close()
        chromium.close()
    original_purchase=purchase_proof()
    empty_invoice()
    effects()
    assert not any(model.objects.exists() for model in (
        purch.ReceiptEvidence,purch.ReceiptLine,purch.SyntheticServiceAcceptanceRecord,
    ))
    connection.close()
    receipt_db=f"erp_service_receipt_{match[1]}"
    handoff(db,receipt_db,oid,purchase_role,from_purchase=True)
    db=db|{"NAME":receipt_db}
    connection.settings_dict["NAME"]=name=receipt_db
    assert purchase_proof()==original_purchase
    item=purch.PurchaseLine.objects.get(id=original_purchase[1])
    grant=purch.SyntheticServiceAcceptanceEntitlement.objects.create(
        project=case.project,purchase_line=item,recorder=fixture.operator,
    )
    role, role_password, key = "erp_receipt_" + token_hex(5), token_hex(16), token_hex(48)
    provision_recorder(connection, db, role, role_password)
    identity = {"project": str(case.project.id), "oid": oid, "database": name, "role": role, "port": db["PORT"]}
    scope = signing.dumps(identity | {"entitlement": grant.id}, key=key, salt="erp.synthetic-service-acceptance")
    executable = os.environ.get("FLOW_CHROMIUM")
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
        with serve("config.service_acceptance_settings", name, role, role_password, key,
                   ERP_SERVICE_ACCEPTANCE_SCOPE=scope) as origin:
            operator = login(chromium, origin, fixture.operator, password, RECEIPT_PAGE, use_next=False)
            expect(operator.locator('[name="reference"]')).to_have_value("")
            for field, value in {"reference": "SYN-RECEIPT-READINESS", "received": "50", "accepted": str(accepted),
                                 "rejected": "10", "reason": "رفض 10 وفق المحضر الاصطناعي"}.items():
                operator.locator(f'[name="{field}"]').fill(value)
            operator.locator('button[type="submit"]').click()
            expect(operator.get_by_role("status")).to_have_text("سُجّل الدليل.")
            operator.context.close()
        chromium.close()
    witness = evidence()
    assert purchase_proof()==original_purchase
    empty_invoice()
    effects()
    connection.close()
    replacement = f"erp_invoice_entry_policy_{match[1]}"
    handoff(db, replacement, oid, role)
    db = db | {"NAME": replacement}
    connection.settings_dict["NAME"] = replacement
    assert evidence() == witness and purchase_proof()==original_purchase
    empty_invoice()
    policy = purch.SyntheticInvoiceWorkflowPolicy.objects.create(project=case.project, company=case.company,
        expense=case.direct, payable=case.control, center=case.center)
    runtime, new_password, secret = "erp_entry_" + token_hex(5), token_hex(16), token_hex(48)
    provision = provision_posting if posting else provision_readiness
    provision(connection, db, runtime, new_password)
    connection.close()
    identity |= {"database": replacement, "role": runtime}
    entry = signing.dumps(identity, key=secret, salt="erp.synthetic-invoice-entry")
    workflow = signing.dumps(identity | {"id": policy.id}, key=secret, salt="erp.synthetic-invoice-workflow")
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
        with serve("config.invoice_workflow_settings", replacement, runtime, new_password, secret,
                   ERP_INVOICE_ENTRY_SCOPE=entry, ERP_INVOICE_WORKFLOW_SCOPE=workflow) as origin:
            operator = login(chromium, origin, fixture.operator, password, PAGE, use_next=False)
            manager = login(chromium, origin, fixture.manager, password, QUEUE, use_next=False)
            expect(operator.locator('[name="supplier_reference"]')).to_have_value("")
            expect(operator.locator('select[name="acceptance"] option[value]:not([value=""])')).to_have_count(1)
            operator.locator('[name="acceptance"]').select_option(str(witness[1]))
            for field, value in {"supplier_reference": "SYN-CAP-INVOICE", "quantity": str(billed),
                "price": "12.5000", "net": str(Decimal(billed) * Decimal("12.50")), "document": "SYN-CAP-NET"}.items():
                operator.locator(f'[name="{field}"]').fill(value)
            operator.get_by_role("button", name="حفظ الفاتورة للمراجعة").click()
            expect(operator.get_by_role("status")).to_have_text(
                "جاهزة للمراجعة" if ready else "محفوظة وموقوفة للمراجعة")
            manager.goto(origin + QUEUE)
            record = manager.get_by_role("link", name="SYN-CAP-INVOICE")
            expect(record.locator("..")).to_contain_text("جاهزة للمراجعة" if ready else "موقوفة للمراجعة")
            record.click()
            expect(manager.get_by_text("SYN-RECEIPT-READINESS", exact=True)).to_have_count(1)
            button = manager.get_by_role("button", name="اعتماد وترحيل")
            if posting:
                expect(button).to_be_visible()
                effects()
                original_invoice = invoice_proof()
                assert evidence() == witness and purchase_proof() == original_purchase
                print(f"DIR-CHAIN-POST-01 before approval: DB OID {oid}; zero approval, AP/GL or stock", flush=True)
                button.click()
                expect(manager.locator('p[role="status"]')).to_have_text("حُفظ الاعتماد وقيد الذمة معًا")
                posted_receipt = UUID(manager.locator("output").text_content())
            else:
                expect(button).to_have_count(0)
        version = chromium.version
        chromium.close()
    assert evidence() == witness and purchase_proof()==original_purchase
    invoice = purch.SupplierInvoice.objects.get()
    invoice_line = purch.InvoiceLine.objects.get(invoice=invoice)
    marker = purch.SyntheticInvoiceEntry.objects.get(invoice=invoice)
    assert (invoice.currency, invoice_line.quantity, marker.receipt_line_id, marker.preparer_id) == (
        "EGP", billed, witness[1], fixture.operator.id)
    assert purch.SyntheticInvoiceWorkflowDraft.objects.get().policy_id == policy.id
    decision = purch.MatchDecision.objects.get(invoice_line=invoice_line)
    assert decision.reason == ("MATCHED" if ready else "ACCEPTED_QUANTITY")
    allocations = list(decision.allocations.values_list("receipt_line_id", "quantity"))
    assert allocations == ([(witness[1], Decimal(billed))] if ready else [])
    if posting:
        assert invoice_proof() == original_invoice
        approval = purch.SupplierInvoiceApproval.objects.get(invoice=invoice)
        receipt = acc.PostingReceipt.objects.select_related("posting__journal").get(pk=posted_receipt)
        journal = receipt.posting.journal
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT invoice_id, approval_id, journal_id, posting_id, receipt_id
                FROM public.purchasing_workflow_first_payable
            """)
            assert cursor.fetchall() == [(invoice.pk, approval.pk, journal.pk, receipt.posting_id, receipt.pk)]
            cursor.execute("SELECT count(*) FROM public.purchasing_workflow_post_intent")
            assert cursor.fetchone() == (0,)
        assert purch.SupplierInvoiceApproval.objects.count() == acc.JournalDraft.objects.count() == 1
        assert acc.PostingReceipt.objects.count() == acc.LedgerPosting.objects.count() == 1
        assert journal.created_by_id == fixture.operator.pk and approval.approver_id == fixture.manager.pk
        assert acc.JournalAudit.objects.filter(journal=journal, actor=fixture.manager,
                                               event="APPROVED", approval_witnessed=True).exists()
        amount = Decimal("500.00")
        assert list(acc.LedgerLine.objects.order_by("position").values_list(
            "posting_id", "side", "amount", "account_id",
        )) == [
            (receipt.posting_id, "DEBIT", amount, case.direct.pk),
            (receipt.posting_id, "CREDIT", amount, case.control.pk),
        ]
        movement = acc.SupplierMovement.objects.get()
        assert (movement.ledger_line.posting_id, movement.supplier_id, movement.signed_amount,
                movement.currency, movement.payable_reference) == (
            receipt.posting_id, case.vendor.pk, amount, "EGP", invoice.supplier_reference,
        )
        assert not any(model.objects.exists() for model in (
            StockMovement, CostEffect, acc.ServiceAccrualClaim, purch.AtomicInvoicePosting,
        ))
        print(f"PASS DIR-CHAIN-POST-01: Chromium {version}, PostgreSQL {connection.pg_version}; "
              f"DB OID {oid}; purchase line {item.pk}; source receipt line {witness[1]}; "
              f"invoice {invoice.pk}; allocation 40; accounting receipt {receipt.pk}; one EGP 500.00 payable")
        return
    effects()
    print(f"{scenario}: Chromium {version}, DB OID {oid}; same receipt={witness[0]} "
          f"line={witness[1]} and witness={witness[2]}; accepted={accepted} billed={billed}; "
          f"purchase={original_purchase[:3]}; decision={decision.reason}; "
          f"allocations={len(allocations)}; no approval/posting/stock")


if __name__ == "__main__":
    run()

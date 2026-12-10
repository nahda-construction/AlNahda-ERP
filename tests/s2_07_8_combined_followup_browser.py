"""Runnable PostgreSQL 18 + Chromium harness for unified package 07.8 (95ebccc + 5abf6af + #46).

Modes (fresh disposable loopback PostgreSQL 18 database per run):
1. Single-stage `#46` proof (`COMBINED_FOLLOWUP_MODE=service`, default):
     export POSTGRES_HOST=127.0.0.1
     export POSTGRES_DB=erp_service_receipt_<12 lowercase hex>
     python manage.py migrate --noinput
     COMBINED_FOLLOWUP_MODE=service SERVICE_FOLLOWUP_CASE=partial python -m tests.s2_07_8_combined_followup_browser
   (repeat with SERVICE_FOLLOWUP_CASE=pending and SERVICE_FOLLOWUP_CASE=older-evidence)

2. Combined `#48 -> #46` proof (`COMBINED_FOLLOWUP_MODE=chain`):
     export POSTGRES_HOST=127.0.0.1
     export POSTGRES_DB=erp_direct_purchase_<12 lowercase hex>
     python manage.py migrate --noinput
     COMBINED_FOLLOWUP_MODE=chain SERVICE_FOLLOWUP_CASE=partial python -m tests.s2_07_8_combined_followup_browser
   (repeat with SERVICE_FOLLOWUP_CASE=pending)

Optionally set `FLOW_CHROMIUM` or `SERVICE_ACCEPTANCE_CHROMIUM` to the Chromium binary path.
Does NOT widen SQL grants, enable multi-row lists, hand off to accounting, or touch live/office DBs.
"""
from __future__ import annotations

from decimal import Decimal
import os
import re
from secrets import token_hex

import django
from playwright.sync_api import expect, sync_playwright

from tests.direct_purchase_proof_browser import (
    PAGE as PURCHASE_PAGE,
    provision as provision_purchase,
)
from tests.direct_service_source_chain_browser import handoff
from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db
from tests.service_acceptance_browser import (
    PAGE as RECEIPT_PAGE,
    provision as provision_recorder,
)


def _chromium_executable() -> str | None:
    return os.environ.get("FLOW_CHROMIUM") or os.environ.get("SERVICE_ACCEPTANCE_CHROMIUM")


def _assert_normal_path_unaffected():
    from django.conf import settings
    from django.urls import Resolver404, resolve

    assert not getattr(settings, "ERP_STAGING_GOODS_RECEIPT_PREVIEW", False)
    for route, urlconfs in (
        (
            RECEIPT_PAGE,
            ("config.urls", "config.owner_urls", "config.invoice_entry_urls", "config.invoice_workflow_urls"),
        ),
        (
            PURCHASE_PAGE,
            ("config.urls", "config.owner_urls", "config.service_acceptance_urls", "config.invoice_workflow_urls"),
        ),
    ):
        for urlconf in urlconfs:
            try:
                resolve(route, urlconf=urlconf)
            except Resolver404:
                pass
            else:
                raise AssertionError(f"Opt-in route {route} leaked into {urlconf}.")


def _assert_service_followup_panel(
    operator,
    *,
    purchase_ref: str,
    receipt_ref: str,
    accepted: str,
    rejected: str,
    pending: str,
    not_received: str,
    reason: str,
):
    panel = operator.locator("#service-acceptance-followup")
    expect(panel).to_be_visible()
    expect(panel).to_have_attribute("data-stage", "PARTIAL_RECEIPT_FOLLOWUP_READY")
    expect(panel).to_have_attribute("data-blocker", "SINGLE_PARTIAL_RECEIPT_CAP")
    expect(panel).to_have_attribute("data-quantities-verified", "true")
    expect(panel).to_have_attribute("data-line-remaining-verified", "true")
    expect(panel).to_have_attribute("data-has-other-receipt", "false")
    expect(panel).to_have_attribute("data-single-record", "true")

    expect(operator.locator("#followup-purchase-ref")).to_have_text(purchase_ref)
    expect(operator.locator("#followup-purchased")).to_have_text("100")
    expect(operator.locator("#followup-receipt-ref")).to_have_text(receipt_ref)
    expect(operator.locator("#followup-received")).to_have_text("50")
    expect(operator.locator("#followup-accepted")).to_have_text(accepted)
    expect(operator.locator("#followup-rejected")).to_have_text(rejected)
    expect(operator.locator("#followup-rejection-reason")).to_have_text(reason)
    expect(operator.locator("#followup-pending")).to_have_text(pending)
    expect(operator.locator("#followup-not-received")).to_have_text(not_received)
    expect(operator.locator("#followup-receipt-scope")).to_contain_text(receipt_ref)
    expect(operator.locator("#followup-next-step")).to_contain_text(accepted)
    expect(operator.locator("#followup-next-step")).to_contain_text("لا ينشئ فاتورة")
    expect(operator.locator("#followup-blocker")).to_contain_text("لا يوجد زر استلام ثانٍ")
    expect(operator.locator("#followup-accountant-boundary")).to_be_visible()

    # Original #46 locators & strict absence of any second-receipt form/button
    expect(operator.locator('[role="status"]')).to_have_text("سُجّل الدليل.")
    expect(operator.locator("#proof-received")).to_have_text("50")
    expect(operator.locator("#proof-accepted")).to_have_text(accepted)
    expect(operator.locator("#proof-rejected")).to_have_text(rejected)
    expect(operator.locator("#proof-pending")).to_have_text(pending)
    expect(operator.locator("#proof-not-received")).to_have_text(not_received)
    expect(operator.locator("time")).to_have_count(1)
    expect(operator.locator("form")).to_have_count(0)
    expect(operator.locator("button")).to_have_count(0)


def _run_service_stage(
    *,
    db: dict,
    oid: int,
    project_id,
    purchase_line,
    operator_user,
    password: str,
    scenario: str,
    receipt_ref: str,
):
    from django.core import signing
    from django.db import connection
    from apps.accounting import models as acc
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.purchasing import models as purch

    grant = purch.SyntheticServiceAcceptanceEntitlement.objects.create(
        project_id=project_id,
        purchase_line=purchase_line,
        recorder=operator_user,
    )
    if scenario == "older-evidence":
        older = purch.ReceiptEvidence.objects.create(
            purchase=purchase_line.purchase,
            document_reference="SYN-OLDER-078-REF",
        )
        purch.ReceiptLine.objects.create(
            receipt=older,
            purchase_line=purchase_line,
            coverage_reference="SYN-OLDER-078-COV",
            received=Decimal("5"),
            accepted=Decimal("5"),
            rejected=Decimal("0"),
            unit=purchase_line.unit,
        )

    @owner_db
    def nonfinancial_counts():
        return tuple(
            model.objects.count()
            for model in (
                purch.PurchaseEvidence,
                purch.ReceiptEvidence,
                purch.ReceiptLine,
                purch.SyntheticServiceAcceptanceRecord,
                purch.SupplierInvoice,
                purch.MatchDecision,
                purch.SupplierInvoiceApproval,
                acc.JournalDraft,
                acc.LedgerPosting,
                acc.SupplierMovement,
                StockMovement,
                CostEffect,
            )
        )

    role, role_password, key = "erp_receipt_" + token_hex(5), token_hex(16), token_hex(48)
    provision_recorder(connection, db, role, role_password)
    scope = signing.dumps(
        {
            "project": str(project_id),
            "oid": oid,
            "entitlement": grant.id,
            "database": db["NAME"],
            "role": role,
            "port": db["PORT"],
        },
        key=key,
        salt="erp.synthetic-service-acceptance",
    )
    accepted = "30" if scenario == "pending" else "40"
    pending = "10" if scenario == "pending" else "0"
    reason = "رفض 10 وحدات وفق محضر 07.8 التجريبي"
    entries = {
        "reference": receipt_ref,
        "received": "50",
        "accepted": accepted,
        "rejected": "10",
        "reason": reason,
    }
    executable = _chromium_executable()

    with serve(
        "config.service_acceptance_settings",
        db["NAME"],
        role,
        role_password,
        key,
        ERP_SERVICE_ACCEPTANCE_SCOPE=scope,
    ) as origin:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {})
            )
            assert browser.new_page().goto(origin + RECEIPT_PAGE).status == 404
            operator = login(browser, origin, operator_user, password, RECEIPT_PAGE, use_next=False)

            if scenario == "older-evidence":
                for _ in range(2):
                    panel = operator.locator("#service-acceptance-followup")
                    expect(panel).to_have_attribute("data-stage", "BLOCKED_OLDER_RECEIPT_EXISTS")
                    expect(panel).to_have_attribute("data-blocker", "SINGLE_PARTIAL_RECEIPT_CAP")
                    expect(panel).to_have_attribute("data-quantities-verified", "false")
                    expect(panel).to_have_attribute("data-line-remaining-verified", "false")
                    expect(panel).to_have_attribute("data-has-other-receipt", "true")
                    expect(operator.locator("#followup-purchase-ref")).to_have_text(
                        purchase_line.purchase.document_reference
                    )
                    expect(operator.locator("#followup-purchased")).to_have_text("100")
                    expect(operator.locator("#followup-received")).to_have_text("غير متاح")
                    expect(operator.locator("#followup-accepted")).to_have_text("غير متاح")
                    expect(operator.locator("#followup-rejected")).to_have_text("غير متاح")
                    expect(operator.locator("#followup-pending")).to_have_text("غير متاح")
                    expect(operator.locator("#followup-not-received")).to_have_text("غير متاح")
                    expect(operator.locator("#followup-blocker")).to_contain_text("لا يظهر زر استلام ثانٍ")
                    expect(operator.locator("form")).to_have_count(0)
                    expect(operator.locator("button")).to_have_count(0)
                    operator.reload()
                assert nonfinancial_counts() == (1, 1, 1, 0) + (0,) * 8
            else:
                expect(operator.locator("#service-acceptance-followup")).to_have_attribute(
                    "data-stage", "AWAITING_FIRST_PARTIAL_RECEIPT"
                )
                for field, value in entries.items():
                    operator.locator(f'[name="{field}"]').fill(value)
                operator.get_by_role("button", name="حفظ دليل القبول الجزئي").click()

                _assert_service_followup_panel(
                    operator,
                    purchase_ref=purchase_line.purchase.document_reference,
                    receipt_ref=receipt_ref,
                    accepted=accepted,
                    rejected="10",
                    pending=pending,
                    not_received="50",
                    reason=reason,
                )
                operator.reload()
                _assert_service_followup_panel(
                    operator,
                    purchase_ref=purchase_line.purchase.document_reference,
                    receipt_ref=receipt_ref,
                    accepted=accepted,
                    rejected="10",
                    pending=pending,
                    not_received="50",
                    reason=reason,
                )
                assert nonfinancial_counts() == (1, 1, 1, 1) + (0,) * 8
                if os.environ.get("TWO_RECEIPT_FIXTURE") == "1":
                    @owner_db
                    def add_existing_delivery_fixture():
                        other = purch.ReceiptEvidence.objects.create(
                            purchase=purchase_line.purchase, document_reference="SYN-OTHER-RECEIPT-0841",
                        )
                        purch.ReceiptLine.objects.create(
                            receipt=other, purchase_line=purchase_line, coverage_reference="SYN-OTHER-COVERAGE-0841",
                            received=Decimal("7"), accepted=Decimal("7"), rejected=Decimal("0"),
                            unit=purchase_line.unit,
                        )
                    add_existing_delivery_fixture()
                    operator.reload()
                    panel = operator.locator("#service-acceptance-followup")
                    expect(panel).to_have_attribute("data-has-other-receipt", "true")
                    expect(panel).to_have_attribute("data-line-remaining-verified", "false")
                    expect(operator.locator("#followup-purchased")).to_have_text("100")
                    expect(operator.locator("#followup-receipt-ref")).to_have_text(receipt_ref)
                    expect(operator.locator("#followup-receipt-scope")).to_contain_text("لا تمثل إجمالي بند الشراء")
                    expect(operator.locator("#followup-accepted")).to_have_text(accepted)
                    expect(operator.locator("#followup-received")).to_have_text("50")
                    expect(operator.locator("#followup-not-received")).to_have_text("غير متاح")
                    expect(operator.locator("#proof-not-received")).to_have_text("غير متاح")
                    expect(operator.get_by_text("SYN-OTHER-RECEIPT-0841", exact=False)).to_have_count(0)
                    expect(operator.locator("form")).to_have_count(0)
                    assert nonfinancial_counts() == (1, 2, 2, 1) + (0,) * 8
                    print("PASS two-receipt UI: original receipt attributed, both remaining values unavailable, no extra receipt action or effects.")



            version = browser.version
            browser.close()
    return version


def run():
    mode = os.environ.get("COMBINED_FOLLOWUP_MODE", "service")
    scenario = os.environ.get("SERVICE_FOLLOWUP_CASE", "partial")
    db_name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use a fresh disposable loopback PostgreSQL 18 database.")
    if mode not in {"service", "chain"}:
        raise SystemExit("COMBINED_FOLLOWUP_MODE must be 'service' or 'chain'.")
    if mode == "service" and scenario not in {"partial", "pending", "older-evidence"}:
        raise SystemExit("SERVICE_FOLLOWUP_CASE must be partial, pending, or older-evidence.")
    if mode == "chain" and scenario not in {"partial", "pending"}:
        raise SystemExit("Chain mode supports SERVICE_FOLLOWUP_CASE=partial or pending.")

    expected_prefix = "erp_service_receipt_" if mode == "service" else "erp_direct_purchase_"
    match = re.fullmatch(expected_prefix + r"([a-f0-9]{12})", db_name)
    if not match:
        raise SystemExit(f"POSTGRES_DB must match ^{expected_prefix}[a-f0-9]{{12}}$.")

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["GUNICORN_CMD_ARGS"] = "--workers 2"
    django.setup()

    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from apps.projects.models import Project
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    _assert_normal_path_unaffected()
    db = settings.DATABASES["default"]
    pg_version = connection.pg_version
    assert pg_version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT oid, host(inet_server_addr()), inet_server_port() FROM pg_database WHERE datname=current_database()"
        )
        oid, host, port = cursor.fetchone()
    assert (host, port) == ("127.0.0.1", int(db["PORT"]))
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    password = token_hex(16)

    if mode == "service":
        fixture = PurchasingMatchTests()
        fixture.setUp()
        fixture.operator.set_password(password)
        fixture.operator.save(update_fields=["password"])
        line = fixture.purchase(route="DIRECT", kind="SERVICE", quantity=100)
        chromium_ver = _run_service_stage(
            db=db,
            oid=oid,
            project_id=fixture.project.id,
            purchase_line=line,
            operator_user=fixture.operator,
            password=password,
            scenario=scenario,
            receipt_ref="SYN-078-ACCEPT-514",
        )
        print(
            f"PASS 07.8 service/{scenario}: Chromium {chromium_ver}, PostgreSQL {pg_version}, "
            f"DB OID {oid}; single-record #46 followup separated accepted/rejected/pending/not_received "
            "with blocker & zero second-receipt button, zero widened grants, zero accounting/stock effects."
        )
        return

    # mode == "chain": Stage 1 (#48 from 95ebccc) -> DB handoff -> Stage 2 (#46 unified 95ebccc+5abf6af)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    fixture.operator.set_password(password)
    fixture.operator.save(update_fields=["password"])
    purchase_grant = purch.SyntheticDirectPurchaseEntitlement.objects.create(
        project=case.project,
        company=case.company,
        supplier=case.vendor,
        work_node=case.node,
        recorder=fixture.operator,
        item_code="SYN-SERVICE",
        unit="EA",
    )
    purchase_role, purchase_password, purchase_secret = (
        "erp_direct_" + token_hex(5),
        token_hex(16),
        token_hex(48),
    )
    provision_purchase(connection, db, purchase_role, purchase_password)
    purchase_manifest = signing.dumps(
        {
            "project": str(case.project.id),
            "oid": oid,
            "database": db_name,
            "role": purchase_role,
            "port": db["PORT"],
            "entitlement": purchase_grant.id,
        },
        key=purchase_secret,
        salt="erp.synthetic-direct-purchase-proof",
    )
    executable = _chromium_executable()
    with serve(
        "config.direct_purchase_proof_settings",
        db_name,
        purchase_role,
        purchase_password,
        purchase_secret,
        ERP_DIRECT_PURCHASE_PROOF_SCOPE=purchase_manifest,
    ) as origin:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {})
            )
            operator = login(browser, origin, fixture.operator, password, PURCHASE_PAGE, use_next=False)
            for field, value in {
                "reference": "SYN-CHAIN-078-PURCHASE",
                "quantity": "100",
                "price": "12.5000",
            }.items():
                operator.locator(f'[name="{field}"]').fill(value)
            operator.get_by_role("button", name="حفظ دليل الشراء").click()
            expect(operator.get_by_role("status")).to_have_text("سُجّل دليل الشراء.")
            expect(operator.locator("#direct-purchase-followup")).to_have_attribute(
                "data-followup-stage", "DIRECT_PROOF_RECORDED_AWAITING_FOLLOWUP"
            )
            browser.close()

    saved_purchase = purch.SyntheticDirectPurchaseRecord.objects.select_related("purchase_line__purchase").get()
    line_id = saved_purchase.purchase_line_id
    connection.close()

    receipt_db = f"erp_service_receipt_{match[1]}"
    handoff(db, receipt_db, oid, purchase_role, from_purchase=True)
    db = db | {"NAME": receipt_db}
    connection.settings_dict["NAME"] = receipt_db
    line = purch.PurchaseLine.objects.select_related("purchase").get(id=line_id)

    chromium_ver = _run_service_stage(
        db=db,
        oid=oid,
        project_id=case.project.id,
        purchase_line=line,
        operator_user=fixture.operator,
        password=password,
        scenario=scenario,
        receipt_ref="SYN-CHAIN-078-RECEIPT",
    )
    print(
        f"PASS 07.8 chain/{scenario}: Chromium {chromium_ver}, PostgreSQL {pg_version}, "
        f"DB OID {oid}; #48 -> #46 combined followup verified without re-entry, "
        "zero second-receipt button, zero widened grants, zero accounting/stock effects."
    )


if __name__ == "__main__":
    run()

"""Tests for S2 direct-purchase journey into Follow-up & Remaining lists + operational blocker proof on 27b8429d."""
from __future__ import annotations

import dataclasses
from decimal import Decimal
import importlib.util
from pathlib import Path
import unittest

from apps.purchasing._direct_purchase_journey import (
    BLOCKER_ISOLATED_STAGE_DB_AND_URLCONF,
    BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT,
    BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
    DIRECT_PURCHASE_RUNTIME_BLOCKERS,
    EXC_DISPOSITION_EXCEEDS_RECEIVED,
    EXC_DUPLICATE_PURCHASE_REF,
    EXC_DUPLICATE_RECEIPT_REF,
    EXC_FORBIDDEN_FIELD,
    EXC_INVALID_INPUT,
    EXC_NON_DIRECT_ROUTE,
    EXC_ORPHAN_RECEIPT,
    EXC_RECEIVED_EXCEEDS_PURCHASED,
    EXC_REJECTION_REASON_REQUIRED,
    EXC_SINGLE_PARTIAL_RECEIPT_CAP,
    EXC_UNEXPECTED_REJECTION_REASON,
    FOLLOWUP_ACCEPTED_AND_REJECTED,
    FOLLOWUP_ACCEPTED_REJECTED_PENDING,
    FOLLOWUP_FULLY_ACCEPTED,
    FOLLOWUP_FULLY_REJECTED,
    REMAINING_AWAITING_FIRST_RECEIPT,
    REMAINING_UNRECEIVED_AND_PENDING,
    REMAINING_UNRECEIVED_ONLY,
    DirectPurchaseJourneyError,
    build_direct_purchase_lists,
    build_goods_receipt_followup_summary,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
_HAS_DJANGO = importlib.util.find_spec("django") is not None


class TestS2DirectPurchaseFollowupAndRemaining(unittest.TestCase):
    def _sample_purchases(self):
        return [
            {
                "purchase_reference": "DP-SYN-001",
                "supplier_name": "مورد خدمات تجريبي أ",
                "item_code": "SYN-SVC-01",
                "unit": "EA",
                "purchased_quantity": "100",
                "route": "DIRECT",
            },
            {
                "purchase_reference": "DP-SYN-002",
                "supplier_name": "مورد خدمات تجريبي ب",
                "item_code": "SYN-SVC-02",
                "unit": "M2",
                "purchased_quantity": "100",
                "route": "DIRECT",
            },
            {
                "purchase_reference": "DP-SYN-003",
                "supplier_name": "مورد خدمات تجريبي ج",
                "item_code": "SYN-SVC-03",
                "unit": "HR",
                "purchased_quantity": "60",
                "route": "DIRECT",
            },
            {
                "purchase_reference": "DP-SYN-004",
                "supplier_name": "مورد خدمات تجريبي د",
                "item_code": "SYN-SVC-04",
                "unit": "EA",
                "purchased_quantity": "80",
                "route": "DIRECT",
            },
            {
                "purchase_reference": "DP-SYN-005",
                "supplier_name": "مورد خدمات تجريبي هـ",
                "item_code": "SYN-SVC-05",
                "unit": "EA",
                "purchased_quantity": "40",
                "route": "DIRECT",
            },
            {
                "purchase_reference": "DP-SYN-006",
                "supplier_name": "مورد خدمات تجريبي و",
                "item_code": "SYN-SVC-06",
                "unit": "EA",
                "purchased_quantity": "25",
                "route": "DIRECT",
            },
        ]

    def _sample_receipts(self):
        return [
            # Partial receipt: 100 purchased, 50 received (40 accepted, 10 rejected, 0 pending)
            {
                "purchase_reference": "DP-SYN-001",
                "receipt_reference": "RCP-SYN-001",
                "received_quantity": "50",
                "accepted_quantity": "40",
                "rejected_quantity": "10",
                "rejection_reason": "رفض 10 وحدات لعدم مطابقة المواصفة التجريبية",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:00:00Z",
            },
            # Partial receipt with pending inspection: 100 purchased, 50 received (30 acc, 10 rej, 10 pend)
            {
                "purchase_reference": "DP-SYN-002",
                "receipt_reference": "RCP-SYN-002",
                "received_quantity": "50",
                "accepted_quantity": "30",
                "rejected_quantity": "10",
                "rejection_reason": "رفض 10 م2 لتلف التنفيذ التجريبي",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:15:00Z",
            },
            # DP-SYN-003 has NO receipt yet -> Remaining List only
            # Full receipt with partial rejection: 80 purchased, 80 received (70 acc, 10 rej, 0 pend)
            {
                "purchase_reference": "DP-SYN-004",
                "receipt_reference": "RCP-SYN-004",
                "received_quantity": "80",
                "accepted_quantity": "70",
                "rejected_quantity": "10",
                "rejection_reason": "رفض 10 وحدات عند الاستلام النهائي",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:30:00Z",
            },
            # Fully accepted complete: 40 purchased, 40 received (40 acc, 0 rej, 0 pend)
            {
                "purchase_reference": "DP-SYN-005",
                "receipt_reference": "RCP-SYN-005",
                "received_quantity": "40",
                "accepted_quantity": "40",
                "rejected_quantity": "0",
                "rejection_reason": "",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:45:00Z",
            },
            # Fully rejected partial receipt: 25 purchased, 15 received (0 acc, 15 rej, 0 pend)
            {
                "purchase_reference": "DP-SYN-006",
                "receipt_reference": "RCP-SYN-006",
                "received_quantity": "15",
                "accepted_quantity": "0",
                "rejected_quantity": "15",
                "rejection_reason": "رفض كامل الدفعة المستلمة",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T11:00:00Z",
            },
        ]

    def test_direct_purchase_to_followup_and_remaining_lists_matching_journey(self):
        board = build_direct_purchase_lists(
            purchases=self._sample_purchases(),
            receipts=self._sample_receipts(),
        )

        # Follow-up list includes all 5 received purchases (excludes DP-SYN-003 which has no receipt)
        followup_by_ref = {row.purchase_reference: row for row in board.followup_list}
        self.assertEqual(
            list(followup_by_ref.keys()),
            ["DP-SYN-001", "DP-SYN-002", "DP-SYN-004", "DP-SYN-005", "DP-SYN-006"],
        )

        f1 = followup_by_ref["DP-SYN-001"]
        self.assertEqual(f1.receipt_reference, "RCP-SYN-001")
        self.assertEqual(f1.accepted_quantity, Decimal("40.0000"))
        self.assertEqual(f1.rejected_quantity, Decimal("10.0000"))
        self.assertEqual(f1.pending_inspection_quantity, Decimal("0.0000"))
        self.assertEqual(f1.excluded_from_accepted_quantity, Decimal("10.0000"))
        self.assertEqual(f1.disposition_status, FOLLOWUP_ACCEPTED_AND_REJECTED)
        self.assertIn("عدم مطابقة", f1.rejection_reason)
        self.assertTrue(f1.derived_without_reentry)
        self.assertFalse(f1.has_invoice_or_accounting_effect)

        f2 = followup_by_ref["DP-SYN-002"]
        self.assertEqual(f2.disposition_status, FOLLOWUP_ACCEPTED_REJECTED_PENDING)
        self.assertEqual(f2.pending_inspection_quantity, Decimal("10.0000"))
        self.assertEqual(f2.excluded_from_accepted_quantity, Decimal("20.0000"))

        self.assertEqual(followup_by_ref["DP-SYN-004"].disposition_status, FOLLOWUP_ACCEPTED_AND_REJECTED)
        self.assertEqual(followup_by_ref["DP-SYN-005"].disposition_status, FOLLOWUP_FULLY_ACCEPTED)
        self.assertEqual(followup_by_ref["DP-SYN-006"].disposition_status, FOLLOWUP_FULLY_REJECTED)
        self.assertEqual(followup_by_ref["DP-SYN-006"].accepted_quantity, Decimal("0.0000"))

        # Remaining list includes only lines with not_received > 0 OR pending > 0
        # Excludes DP-SYN-004 (80/80, 0 pending) and DP-SYN-005 (40/40, 0 pending)
        remaining_by_ref = {row.purchase_reference: row for row in board.remaining_list}
        self.assertEqual(
            list(remaining_by_ref.keys()),
            ["DP-SYN-001", "DP-SYN-002", "DP-SYN-003", "DP-SYN-006"],
        )

        r1 = remaining_by_ref["DP-SYN-001"]
        self.assertEqual(r1.not_received_quantity, Decimal("50.0000"))
        self.assertEqual(r1.pending_inspection_quantity, Decimal("0.0000"))
        self.assertEqual(r1.remaining_reason_code, REMAINING_UNRECEIVED_ONLY)
        self.assertTrue(r1.second_receipt_blocked_by_single_receipt_cap)

        r2 = remaining_by_ref["DP-SYN-002"]
        self.assertEqual(r2.not_received_quantity, Decimal("50.0000"))
        self.assertEqual(r2.pending_inspection_quantity, Decimal("10.0000"))
        self.assertEqual(r2.remaining_reason_code, REMAINING_UNRECEIVED_AND_PENDING)
        self.assertTrue(r2.second_receipt_blocked_by_single_receipt_cap)

        r3 = remaining_by_ref["DP-SYN-003"]
        self.assertIsNone(r3.receipt_reference)
        self.assertEqual(r3.not_received_quantity, Decimal("60.0000"))
        self.assertEqual(r3.remaining_reason_code, REMAINING_AWAITING_FIRST_RECEIPT)
        self.assertFalse(r3.second_receipt_blocked_by_single_receipt_cap)

        r6 = remaining_by_ref["DP-SYN-006"]
        self.assertEqual(r6.not_received_quantity, Decimal("10.0000"))
        self.assertTrue(r6.second_receipt_blocked_by_single_receipt_cap)

        # Strict quantity conservation identity across entire board
        self.assertEqual(board.total_purchases, 6)
        self.assertEqual(board.total_purchased, Decimal("405.0000"))
        self.assertEqual(board.total_received, Decimal("235.0000"))
        self.assertEqual(board.total_accepted, Decimal("180.0000"))
        self.assertEqual(board.total_rejected, Decimal("45.0000"))
        self.assertEqual(board.total_pending, Decimal("10.0000"))
        self.assertEqual(board.total_not_received, Decimal("170.0000"))
        self.assertEqual(
            board.total_accepted
            + board.total_rejected
            + board.total_pending
            + board.total_not_received,
            board.total_purchased,
        )
        self.assertFalse(board.has_invoice_or_accounting_effect)
        self.assertFalse(board.grants_modified)
        self.assertEqual(board.runtime_blockers, DIRECT_PURCHASE_RUNTIME_BLOCKERS)

        # Frozen immutability
        with self.assertRaises(dataclasses.FrozenInstanceError):
            board.total_purchases = 99  # type: ignore[misc]

    def test_exception_cases_fail_closed(self):
        base_purchase = self._sample_purchases()[:1]
        base_receipt = self._sample_receipts()[:1]

        # 1. Rejected > 0 without reason
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[dict(base_receipt[0], rejection_reason="   ")],
            )
        self.assertEqual(ctx.exception.code, EXC_REJECTION_REASON_REQUIRED)

        # 2. Rejected == 0 with non-empty reason (exact SQL contract parity)
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[
                    dict(
                        base_receipt[0],
                        accepted_quantity="50",
                        rejected_quantity="0",
                        rejection_reason="سبب غير مسموح بدون رفض",
                    )
                ],
            )
        self.assertEqual(ctx.exception.code, EXC_UNEXPECTED_REJECTION_REASON)

        # 3. Received > purchased
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[dict(base_receipt[0], received_quantity="101")],
            )
        self.assertEqual(ctx.exception.code, EXC_RECEIVED_EXCEEDS_PURCHASED)

        # 4. Accepted + rejected > received
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[dict(base_receipt[0], accepted_quantity="45", rejected_quantity="10")],
            )
        self.assertEqual(ctx.exception.code, EXC_DISPOSITION_EXCEEDS_RECEIVED)

        # 5. Second partial receipt on same purchase line -> SINGLE_PARTIAL_RECEIPT_CAP
        second_receipt = dict(base_receipt[0], receipt_reference="RCP-SYN-001-B")
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[base_receipt[0], second_receipt],
            )
        self.assertEqual(ctx.exception.code, EXC_SINGLE_PARTIAL_RECEIPT_CAP)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[dict(base_receipt[0], has_other_receipt=True)],
            )
        self.assertEqual(ctx.exception.code, EXC_SINGLE_PARTIAL_RECEIPT_CAP)

        # 6. Duplicate purchase / duplicate receipt / orphan receipt / non-direct route
        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(purchases=[base_purchase[0], base_purchase[0]], receipts=[])
        self.assertEqual(ctx.exception.code, EXC_DUPLICATE_PURCHASE_REF)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=self._sample_purchases()[:2],
                receipts=[
                    base_receipt[0],
                    dict(base_receipt[0], purchase_reference="DP-SYN-002"),
                ],
            )
        self.assertEqual(ctx.exception.code, EXC_DUPLICATE_RECEIPT_REF)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=base_purchase,
                receipts=[dict(base_receipt[0], purchase_reference="DP-UNKNOWN")],
            )
        self.assertEqual(ctx.exception.code, EXC_ORPHAN_RECEIPT)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_direct_purchase_lists(
                purchases=[dict(base_purchase[0], route="FORMAL")],
                receipts=[],
            )
        self.assertEqual(ctx.exception.code, EXC_NON_DIRECT_ROUTE)

        # 7. Forbidden vendor-invoice / accounting / stock keys
        for bad_key in ("invoice_id", "net_amount", "ledger_posting_id", "stock_movement_id"):
            with self.assertRaises(DirectPurchaseJourneyError) as ctx:
                build_direct_purchase_lists(
                    purchases=base_purchase,
                    receipts=[dict(base_receipt[0], **{bad_key: "forbidden"})],
                )
            self.assertEqual(ctx.exception.code, EXC_FORBIDDEN_FIELD)

    def test_goods_receipt_followup_summary_from_existing_preview_payload(self):
        # Exact payload shape from staging_goods_receipt_preview_browser.py (100/55/40/10/5).
        # `goods_witness_test.read_preview` proves ONE receipt line only and does not prove
        # whether other receipts exist on the same purchase line; full line remaining MUST be unavailable.
        summary = build_goods_receipt_followup_summary(
            {
                "project": "DEMO-A",
                "owner": "Owner Party",
                "warehouse": "Synthetic receiving warehouse",
                "reference": "SYN-RECEIPT-PREVIEW",
                "unit": "EA",
                "purchased": "100.0000",
                "received": "55.0000",
                "accepted": "40.0000",
                "rejected": "10.0000",
                "pending": "5.0000",
            }
        )
        self.assertEqual(summary.reference, "SYN-RECEIPT-PREVIEW")
        self.assertEqual(summary.purchased, Decimal("100.0000"))
        self.assertEqual(summary.received, Decimal("55.0000"))
        self.assertEqual(summary.accepted, Decimal("40.0000"))
        self.assertEqual(summary.rejected, Decimal("10.0000"))
        self.assertEqual(summary.pending, Decimal("5.0000"))
        self.assertIsNone(summary.not_received)
        self.assertEqual(summary.not_received_display, "غير متاح")
        self.assertNotEqual(summary.not_received_display, "45.0000")
        self.assertFalse(summary.line_remaining_verified_by_reader)
        self.assertTrue(summary.followup_needed)
        self.assertIsNone(summary.remaining_needed)
        self.assertTrue(summary.single_record_only)
        self.assertEqual(summary.list_blocker_code, BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT)
        self.assertIn("SYN-RECEIPT-PREVIEW", summary.receipt_scope_note)
        self.assertIn("محضر استلام واحدًا فقط", summary.line_remaining_note)

        # Even when received == purchased on one receipt, without proof of all receipts on the line
        # the single-receipt reader still does not verify full purchase-line remaining.
        single_full = build_goods_receipt_followup_summary(
            {
                "reference": "SYN-SINGLE-FULL",
                "unit": "EA",
                "purchased": "50.0000",
                "received": "50.0000",
                "accepted": "50.0000",
                "rejected": "0.0000",
                "pending": "0.0000",
            }
        )
        self.assertIsNone(single_full.not_received)
        self.assertEqual(single_full.not_received_display, "غير متاح")
        self.assertFalse(single_full.line_remaining_verified_by_reader)
        self.assertFalse(single_full.followup_needed)
        self.assertIsNone(single_full.remaining_needed)

        # Explicit all_receipts_proven=True computes verified full purchase-line remaining.
        proven_partial = build_goods_receipt_followup_summary(
            {
                "reference": "SYN-PROVEN-ALL",
                "unit": "EA",
                "purchased": "100.0000",
                "received": "55.0000",
                "accepted": "40.0000",
                "rejected": "10.0000",
                "pending": "5.0000",
            },
            all_receipts_proven=True,
        )
        self.assertEqual(proven_partial.not_received, Decimal("45.0000"))
        self.assertEqual(proven_partial.not_received_display, "45.0000")
        self.assertTrue(proven_partial.line_remaining_verified_by_reader)
        self.assertTrue(proven_partial.followup_needed)
        self.assertTrue(proven_partial.remaining_needed)
        self.assertEqual(
            proven_partial.accepted
            + proven_partial.rejected
            + proven_partial.pending
            + proven_partial.not_received,
            proven_partial.purchased,
        )

        proven_settled = build_goods_receipt_followup_summary(
            {
                "reference": "SYN-SETTLED",
                "unit": "EA",
                "purchased": "50.0000",
                "received": "50.0000",
                "accepted": "50.0000",
                "rejected": "0.0000",
                "pending": "0.0000",
            },
            all_receipts_proven=True,
        )
        self.assertEqual(proven_settled.not_received, Decimal("0.0000"))
        self.assertEqual(proven_settled.not_received_display, "0.0000")
        self.assertTrue(proven_settled.line_remaining_verified_by_reader)
        self.assertFalse(proven_settled.followup_needed)
        self.assertFalse(proven_settled.remaining_needed)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_goods_receipt_followup_summary(
                {
                    "reference": "SYN-BAD-FLAG",
                    "unit": "EA",
                    "purchased": "50.0000",
                    "received": "50.0000",
                    "accepted": "50.0000",
                    "rejected": "0.0000",
                    "pending": "0.0000",
                },
                all_receipts_proven="yes",  # type: ignore[arg-type]
            )
        self.assertEqual(ctx.exception.code, EXC_INVALID_INPUT)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_goods_receipt_followup_summary(
                {
                    "reference": "SYN-BAD",
                    "unit": "EA",
                    "purchased": "50.0000",
                    "received": "50.0000",
                    "accepted": "40.0000",
                    "rejected": "5.0000",
                    "pending": "0.0000",
                }
            )
        self.assertEqual(ctx.exception.code, EXC_DISPOSITION_EXCEEDS_RECEIVED)

    def test_operational_blockers_proven_in_27b8429d_codebase(self):
        # Blocker 1: Isolated DB/role prefixes & URLConfs + offline DB rename handoff
        dp_settings = (REPO_ROOT / "config/direct_purchase_proof_settings.py").read_text(encoding="utf-8")
        sa_settings = (REPO_ROOT / "config/service_acceptance_settings.py").read_text(encoding="utf-8")
        chain_test = (REPO_ROOT / "tests/direct_service_source_chain_browser.py").read_text(encoding="utf-8")
        self.assertIn("erp_direct_purchase_[a-f0-9]{12}", dp_settings)
        self.assertIn("erp_direct_[a-f0-9]{10}", dp_settings)
        self.assertIn('ROOT_URLCONF = "config.direct_purchase_proof_urls"', dp_settings)
        self.assertIn("erp_service_receipt_[a-f0-9]{12}", sa_settings)
        self.assertIn("erp_receipt_[a-f0-9]{10}", sa_settings)
        self.assertIn('ROOT_URLCONF = "config.service_acceptance_urls"', sa_settings)
        self.assertIn("ALTER DATABASE {} RENAME TO {}", chain_test)

        # Blocker 2: No employee follow-up/remaining list in config/urls.py; singleton entitlements/witness
        main_urls = (REPO_ROOT / "config/urls.py").read_text(encoding="utf-8")
        self.assertNotIn("direct-purchase-proof", main_urls)
        self.assertNotIn("service-acceptance", main_urls)
        self.assertIn("employees/purchasing/goods-receipt-preview/", main_urls)
        models_src = (REPO_ROOT / "apps/purchasing/models.py").read_text(encoding="utf-8")
        self.assertIn('project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)', models_src)
        self.assertIn("purchase_line = models.OneToOneField(PurchaseLine, on_delete=models.PROTECT)", models_src)
        goods_sql = (REPO_ROOT / "tests/fixtures/goods_witness.sql").read_text(encoding="utf-8")
        self.assertIn("singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton)", goods_sql)

        # Blocker 3: Single partial receipt cap in synthetic_service_acceptance.sql
        sa_sql = (
            REPO_ROOT / "apps/purchasing/migrations/synthetic_service_acceptance.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("Existing evidence cannot be adopted or added to by this single-receipt pilot", sa_sql)
        self.assertIn("((rejected_qty>0)=(reason_text<>''))", sa_sql)

        blocker_codes = {code for code, _ in DIRECT_PURCHASE_RUNTIME_BLOCKERS}
        self.assertEqual(
            blocker_codes,
            {
                BLOCKER_ISOLATED_STAGE_DB_AND_URLCONF,
                BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT,
                BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
            },
        )

    def test_goods_receipt_preview_non_regression_and_zero_overlap(self):
        view_src = (REPO_ROOT / "apps/purchasing/goods_receipt_preview.py").read_text(encoding="utf-8")
        self.assertEqual(view_src.count("build_goods_receipt_followup_summary"), 2)
        self.assertIn("goods_witness_test.read_preview(%s,%s)::text", view_src)
        self.assertNotIn("all_receipts_proven=True", view_src)
        self.assertNotIn("purch_direct_proof", view_src)
        self.assertNotIn("purch_service_acceptance", view_src)
        self.assertNotIn("SupplierInvoice", view_src)

        tmpl = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/goods_receipt_preview.html"
        ).read_text(encoding="utf-8")
        for fid in ("goods-purchased", "goods-received", "goods-accepted", "goods-rejected", "goods-pending"):
            self.assertIn(f'id="{fid}"', tmpl)
        self.assertIn('id="goods-followup-remaining-summary"', tmpl)
        self.assertIn('id="goods-receipt-scope-note"', tmpl)
        self.assertIn('id="goods-not-received"', tmpl)
        self.assertIn('id="goods-line-remaining-note"', tmpl)
        self.assertIn("data-line-remaining-verified=", tmpl)
        self.assertIn("followup_summary.line_remaining_verified_by_reader", tmpl)
        self.assertNotIn("<form", tmpl)
        self.assertNotIn("<button", tmpl)
        self.assertNotIn("<a ", tmpl)
        self.assertNotIn('role="status"', tmpl)

        browser_test = (
            REPO_ROOT / "tests/staging_goods_receipt_preview_browser.py"
        ).read_text(encoding="utf-8")
        self.assertIn("SYN-RECEIPT-SECOND", browser_test)
        self.assertIn("data-line-remaining-verified", browser_test)
        self.assertIn("غير متاح", browser_test)
        self.assertIn('not_to_contain_text("45.0000")', browser_test)

    @unittest.skipUnless(
        _HAS_DJANGO,
        "Django is not installed in this VM; run HTML template rendering verification on Django host.",
    )
    def test_django_renders_goods_preview_without_unverified_line_remaining(self):
        from django.template import Context, Template

        goods_html = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/goods_receipt_preview.html"
        ).read_text(encoding="utf-8")
        receipt = {
            "project": "DEMO-A",
            "owner": "Owner Party",
            "warehouse": "Synthetic receiving warehouse",
            "reference": "SYN-RECEIPT-PREVIEW",
            "unit": "EA",
            "purchased": "100.0000",
            "received": "55.0000",
            "accepted": "40.0000",
            "rejected": "10.0000",
            "pending": "5.0000",
        }
        summary = build_goods_receipt_followup_summary(receipt)
        rendered = Template(goods_html).render(
            Context({"receipt": receipt, "followup_summary": summary})
        )
        self.assertIn('<dd id="goods-purchased">100.0000</dd>', rendered)
        self.assertIn('<dd id="goods-received">55.0000</dd>', rendered)
        self.assertIn('<dd id="goods-accepted">40.0000</dd>', rendered)
        self.assertIn('<dd id="goods-rejected">10.0000</dd>', rendered)
        self.assertIn('<dd id="goods-pending">5.0000</dd>', rendered)
        self.assertIn("SYN-RECEIPT-PREVIEW", rendered)
        self.assertIn('data-line-remaining-verified="false"', rendered)
        self.assertIn("المتبقي غير المستلم من كامل بند الشراء: غير متاح.", rendered)
        self.assertNotIn("45.0000", rendered)
        self.assertNotIn("<form", rendered)
        self.assertNotIn("<button", rendered)


if __name__ == "__main__":
    unittest.main()

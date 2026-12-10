"""Integration verification for unified 07.8 candidate (95ebccc + 5abf6af + #46) on 27b8429d."""
from __future__ import annotations

import ast
import dataclasses
from decimal import Decimal
import importlib.util
from pathlib import Path
import re
import unittest

from apps.purchasing._direct_purchase_journey import (
    BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
    EXC_DISPOSITION_EXCEEDS_RECEIVED,
    EXC_FORBIDDEN_FIELD,
    EXC_RECEIVED_EXCEEDS_PURCHASED,
    EXC_REJECTION_REASON_REQUIRED,
    EXC_UNEXPECTED_REJECTION_REASON,
    FOLLOWUP_ACCEPTED_AND_REJECTED,
    FOLLOWUP_ACCEPTED_REJECTED_PENDING,
    FOLLOWUP_FULLY_ACCEPTED,
    FOLLOWUP_FULLY_REJECTED,
    REMAINING_AWAITING_FIRST_RECEIPT,
    REMAINING_UNRECEIVED_AND_PENDING,
    REMAINING_UNRECEIVED_ONLY,
    STAGE_AWAITING_FIRST_PARTIAL_RECEIPT,
    STAGE_BLOCKED_OLDER_RECEIPT_EXISTS,
    STAGE_FULL_RECEIPT_COMPLETE,
    STAGE_PARTIAL_RECEIPT_FOLLOWUP_READY,
    STAGE_PARTIAL_RECEIPT_NO_ACCEPTED_ELIGIBLE,
    STAGE_RECEIPT_WITH_OTHER_RECEIPTS_UNEXPOSED,
    UNAVAILABLE_QUANTITY_LABEL,
    DirectPurchaseJourneyError,
    build_service_acceptance_followup,
)
from apps.purchasing._internal_followup import (
    ACCOUNTANT_HANDOFF_BLOCKED_CODE,
    PurchasingFollowupError,
    STAGE_DIRECT_PROOF_RECORDED,
    build_direct_purchase_followup,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
_HAS_DJANGO = importlib.util.find_spec("django") is not None


class TestS2078CombinedDirectServiceFollowup(unittest.TestCase):
    def _direct_proof_payload(self):
        return {
            "supplier": "مورد خدمات مباشرة تجريبي",
            "item": "SYN-SERVICE",
            "unit": "EA",
            "proof": {
                "reference": "SYN-CHAIN-078-PURCHASE",
                "quantity": Decimal("100.0000"),
                "price": Decimal("12.5000"),
                "recorder": "op_user",
                "recorded_at": "2026-12-08T09:00:00+00:00",
            },
        }

    def _service_state(
        self,
        *,
        purchase_ref: str = "SYN-CHAIN-078-PURCHASE",
        has_other_receipt: bool = False,
        proof: dict | None = None,
    ):
        return {
            "item": "SYN-SERVICE",
            "unit": "EA",
            "purchased": Decimal("100.0000"),
            "purchase": purchase_ref,
            "has_other_receipt": has_other_receipt,
            "proof": proof,
        }

    def _assert_purchasing_only_wording(self, projection):
        self.assertIn("متابعة مشتريات داخلية فقط", projection.next_step)
        for forbidden_phrase in (
            "تنتقل الكمية المقبولة",
            "إلى مسار متابعة الفاتورة",
            "لمتابعة خطوة إدخال الفاتورة",
            "المقبول المؤهل للخطوة التالية",
        ):
            self.assertNotIn(forbidden_phrase, projection.next_step)
            self.assertNotIn(forbidden_phrase, projection.stage_label)

    def test_combined_95ebccc_and_5abf6af_flow_from_direct_proof_into_46_partial_and_pending(self):
        # Step 1 (#48 via 95ebccc): direct purchase proof produces source reference without re-entry
        direct_card = build_direct_purchase_followup(self._direct_proof_payload())
        self.assertEqual(direct_card.stage_code, STAGE_DIRECT_PROOF_RECORDED)
        self.assertEqual(direct_card.purchase_reference, "SYN-CHAIN-078-PURCHASE")
        self.assertFalse(direct_card.has_financial_effect)

        # Step 2a (#46 no receipt at all: has_other_receipt=False, proof=None -> zeros ARE proven)
        awaiting = build_service_acceptance_followup(
            self._service_state(purchase_ref=direct_card.purchase_reference, has_other_receipt=False, proof=None)
        )
        self.assertEqual(awaiting.stage_code, STAGE_AWAITING_FIRST_PARTIAL_RECEIPT)
        self.assertEqual(awaiting.purchase_reference, direct_card.purchase_reference)
        self.assertEqual(awaiting.purchased_quantity, Decimal("100.0000"))
        self.assertEqual(awaiting.purchased_display, "100")
        self.assertIsNone(awaiting.receipt_reference)
        self.assertTrue(awaiting.quantities_verified_by_reader)
        self.assertEqual(awaiting.received_quantity, Decimal("0.0000"))
        self.assertEqual(awaiting.accepted_quantity, Decimal("0.0000"))
        self.assertEqual(awaiting.rejected_quantity, Decimal("0.0000"))
        self.assertEqual(awaiting.pending_inspection_quantity, Decimal("0.0000"))
        self.assertEqual(awaiting.not_received_quantity, Decimal("100.0000"))
        self.assertEqual(
            (awaiting.accepted_display, awaiting.rejected_display, awaiting.pending_display, awaiting.not_received_display),
            ("0", "0", "0", "100"),
        )
        self.assertEqual(awaiting.remaining_reason_code, REMAINING_AWAITING_FIRST_RECEIPT)
        self.assertIsNone(awaiting.blocker_code)
        self.assertFalse(awaiting.second_receipt_button_allowed)
        self.assertTrue(awaiting.single_record_only)
        self.assertFalse(awaiting.multi_row_list_enabled)
        self._assert_purchasing_only_wording(awaiting)

        # Step 2b (#46 partial: 100 purchased, 50 received, 40 accepted, 10 rejected, 0 pending, 50 not_received)
        partial = build_service_acceptance_followup(
            self._service_state(
                purchase_ref=direct_card.purchase_reference,
                proof={
                    "ref": "SYN-CHAIN-078-RECEIPT",
                    "received": Decimal("50.0000"),
                    "accepted": Decimal("40.0000"),
                    "rejected": Decimal("10.0000"),
                    "pending": Decimal("0.0000"),
                    "not_received": Decimal("50.0000"),
                    "reason": "رفض 10 وحدات وفق المحضر الاصطناعي",
                    "recorder": "op_user",
                    "recorded_at": "2026-12-08T09:15:00+00:00",
                },
            )
        )
        self.assertEqual(partial.stage_code, STAGE_PARTIAL_RECEIPT_FOLLOWUP_READY)
        self.assertEqual(partial.purchase_reference, "SYN-CHAIN-078-PURCHASE")
        self.assertEqual(partial.purchased_display, "100")
        self.assertEqual(partial.receipt_reference, "SYN-CHAIN-078-RECEIPT")
        self.assertTrue(partial.quantities_verified_by_reader)
        self.assertEqual(
            (partial.accepted_display, partial.rejected_display, partial.pending_display, partial.not_received_display),
            ("40", "10", "0", "50"),
        )
        self.assertEqual(partial.disposition_status, FOLLOWUP_ACCEPTED_AND_REJECTED)
        self.assertEqual(partial.remaining_reason_code, REMAINING_UNRECEIVED_ONLY)
        self.assertEqual(partial.blocker_code, BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP)
        self.assertIn("40 EA", partial.next_step)
        self.assertIn("SYN-CHAIN-078-PURCHASE", partial.next_step)
        self.assertIn("SYN-CHAIN-078-RECEIPT", partial.next_step)
        self.assertIn("لا ينشئ فاتورة", partial.next_step)
        self.assertIn("لا يوجد زر استلام ثانٍ", partial.blocker_note or "")
        self.assertEqual(partial.accountant_handoff_status, ACCOUNTANT_HANDOFF_BLOCKED_CODE)
        self.assertFalse(partial.second_receipt_button_allowed)
        self.assertFalse(partial.has_financial_effect)
        self.assertFalse(partial.grants_modified)
        self.assertEqual(
            partial.accepted_quantity
            + partial.rejected_quantity
            + partial.pending_inspection_quantity
            + partial.not_received_quantity,
            partial.purchased_quantity,
        )
        self._assert_purchasing_only_wording(partial)

        # Step 2c (#46 pending: 100 purchased, 50 received, 30 accepted, 10 rejected, 10 pending, 50 not_received)
        pending = build_service_acceptance_followup(
            self._service_state(
                purchase_ref=direct_card.purchase_reference,
                proof={
                    "ref": "SYN-CHAIN-078-PENDING",
                    "received": Decimal("50.0000"),
                    "accepted": Decimal("30.0000"),
                    "rejected": Decimal("10.0000"),
                    "pending": Decimal("10.0000"),
                    "not_received": Decimal("50.0000"),
                    "reason": "رفض 10 وبانتظار فحص 10",
                    "recorder": "op_user",
                    "recorded_at": "2026-12-08T09:20:00+00:00",
                },
            )
        )
        self.assertEqual(pending.stage_code, STAGE_PARTIAL_RECEIPT_FOLLOWUP_READY)
        self.assertEqual(
            (pending.accepted_display, pending.rejected_display, pending.pending_display, pending.not_received_display),
            ("30", "10", "10", "50"),
        )
        self.assertEqual(pending.disposition_status, FOLLOWUP_ACCEPTED_REJECTED_PENDING)
        self.assertEqual(pending.remaining_reason_code, REMAINING_UNRECEIVED_AND_PENDING)
        self.assertEqual(pending.blocker_code, BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP)
        self.assertIn("30 EA", pending.next_step)
        self.assertIn("10 EA", pending.blocker_note or "")
        self._assert_purchasing_only_wording(pending)

        with self.assertRaises(dataclasses.FrozenInstanceError):
            pending.blocker_code = None  # type: ignore[misc]

    def test_older_evidence_unexposed_quantities_return_null_and_unavailable_never_zeros(self):
        # Simulates real #46 older-evidence sample (e.g., 100 purchased with 5 already received/accepted
        # in DB, where purch_service_acceptance_read returns has_other_receipt=True and proof=None).
        older = build_service_acceptance_followup(self._service_state(has_other_receipt=True, proof=None))
        self.assertEqual(older.stage_code, STAGE_BLOCKED_OLDER_RECEIPT_EXISTS)
        self.assertFalse(older.quantities_verified_by_reader)

        # Known purchased quantity stays separate and intact
        self.assertEqual(older.purchased_quantity, Decimal("100.0000"))
        self.assertEqual(older.purchased_display, "100")

        # Unverified receipt quantities MUST be None (null), NEVER 0 or 100
        self.assertIsNone(older.receipt_reference)
        self.assertIsNone(older.received_quantity)
        self.assertIsNone(older.accepted_quantity)
        self.assertIsNone(older.rejected_quantity)
        self.assertIsNone(older.pending_inspection_quantity)
        self.assertIsNone(older.not_received_quantity)

        # Display labels MUST be "غير متاح", NEVER "0" or "100"
        for shown in (
            older.accepted_display,
            older.rejected_display,
            older.pending_display,
            older.not_received_display,
        ):
            self.assertEqual(shown, UNAVAILABLE_QUANTITY_LABEL)
            self.assertNotEqual(shown, "0")
            self.assertNotEqual(shown, "100")

        self.assertEqual(older.blocker_code, BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP)
        self.assertIn("لا يظهر زر استلام ثانٍ", older.blocker_note or "")
        self.assertFalse(older.second_receipt_button_allowed)
        self._assert_purchasing_only_wording(older)

        # Verify no-receipt case (has_other_receipt=False, proof=None) stays cleanly separated
        no_receipt = build_service_acceptance_followup(self._service_state(has_other_receipt=False, proof=None))
        self.assertTrue(no_receipt.quantities_verified_by_reader)
        self.assertEqual(no_receipt.accepted_quantity, Decimal("0.0000"))
        self.assertEqual(no_receipt.not_received_quantity, Decimal("100.0000"))

        # fully rejected partial receipt (accepted=0)
        rejected_only = build_service_acceptance_followup(
            self._service_state(
                proof={
                    "ref": "SYN-078-REJ-ONLY",
                    "received": Decimal("50.0000"),
                    "accepted": Decimal("0.0000"),
                    "rejected": Decimal("50.0000"),
                    "pending": Decimal("0.0000"),
                    "not_received": Decimal("50.0000"),
                    "reason": "رفض كامل الدفعة التجريبية",
                    "recorder": "op_user",
                    "recorded_at": "2026-12-08T09:30:00+00:00",
                }
            )
        )
        self.assertEqual(rejected_only.stage_code, STAGE_PARTIAL_RECEIPT_NO_ACCEPTED_ELIGIBLE)
        self.assertEqual(rejected_only.disposition_status, FOLLOWUP_FULLY_REJECTED)
        self.assertEqual(rejected_only.blocker_code, BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP)
        self.assertIn("0 EA", rejected_only.next_step)
        self._assert_purchasing_only_wording(rejected_only)

        # fully accepted complete (100/100/100/0/0/0) -> no remaining blocker
        full = build_service_acceptance_followup(
            self._service_state(
                proof={
                    "ref": "SYN-078-FULL",
                    "received": Decimal("100.0000"),
                    "accepted": Decimal("100.0000"),
                    "rejected": Decimal("0.0000"),
                    "pending": Decimal("0.0000"),
                    "not_received": Decimal("0.0000"),
                    "reason": "",
                    "recorder": "op_user",
                    "recorded_at": "2026-12-08T09:40:00+00:00",
                }
            )
        )
        self.assertEqual(full.stage_code, STAGE_FULL_RECEIPT_COMPLETE)
        self.assertEqual(full.disposition_status, FOLLOWUP_FULLY_ACCEPTED)
        self.assertIsNone(full.blocker_code)
        self.assertIsNone(full.remaining_reason_code)
        self._assert_purchasing_only_wording(full)

    def test_46_projection_fail_closed_exceptions(self):
        valid_proof = {
            "ref": "SYN-078-ERR",
            "received": Decimal("50.0000"),
            "accepted": Decimal("40.0000"),
            "rejected": Decimal("10.0000"),
            "pending": Decimal("0.0000"),
            "not_received": Decimal("50.0000"),
            "reason": "سبب مرفوض",
            "recorder": "op_user",
            "recorded_at": "2026-12-08T09:50:00+00:00",
        }

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_service_acceptance_followup(self._service_state(proof=dict(valid_proof, reason="")))
        self.assertEqual(ctx.exception.code, EXC_REJECTION_REASON_REQUIRED)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_service_acceptance_followup(
                self._service_state(proof=dict(valid_proof, accepted=Decimal("50"), rejected=Decimal("0")))
            )
        self.assertEqual(ctx.exception.code, EXC_UNEXPECTED_REJECTION_REASON)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_service_acceptance_followup(self._service_state(proof=dict(valid_proof, pending=Decimal("5"))))
        self.assertEqual(ctx.exception.code, EXC_DISPOSITION_EXCEEDS_RECEIVED)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_service_acceptance_followup(
                self._service_state(proof=dict(valid_proof, not_received=Decimal("40")))
            )
        self.assertEqual(ctx.exception.code, EXC_RECEIVED_EXCEEDS_PURCHASED)

        with self.assertRaises(DirectPurchaseJourneyError) as ctx:
            build_service_acceptance_followup(
                self._service_state(proof=dict(valid_proof, ledger_posting_id="bad"))
            )
        self.assertEqual(ctx.exception.code, EXC_FORBIDDEN_FIELD)

    def test_proof_with_other_receipt_attributes_to_read_receipt_and_hides_line_remaining(self):
        # Normal contract from synthetic_service_acceptance.sql:43-53 where `proof` is readable
        # AND `has_other_receipt=True` (another receipt line exists on the same purchase line).
        state = self._service_state(
            has_other_receipt=True,
            proof={
                "ref": "SYN-READ-ONE-OF-TWO",
                "received": Decimal("50.0000"),
                "accepted": Decimal("40.0000"),
                "rejected": Decimal("10.0000"),
                "pending": Decimal("0.0000"),
                "not_received": Decimal("50.0000"),
                "reason": "رفض 10 في المحضر المقروء",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:00:00+00:00",
            },
        )
        proj = build_service_acceptance_followup(state)

        self.assertEqual(proj.stage_code, STAGE_RECEIPT_WITH_OTHER_RECEIPTS_UNEXPOSED)
        self.assertTrue(proj.has_other_receipt)
        self.assertTrue(proj.quantities_verified_by_reader)
        self.assertFalse(proj.line_remaining_verified_by_reader)

        # Known purchase quantity stays separate
        self.assertEqual(proj.purchased_quantity, Decimal("100.0000"))
        self.assertEqual(proj.purchased_display, "100")

        # Read receipt quantities are preserved and attributed strictly to THIS read receipt
        self.assertEqual(proj.receipt_reference, "SYN-READ-ONE-OF-TWO")
        self.assertEqual(proj.received_quantity, Decimal("50.0000"))
        self.assertEqual(proj.accepted_quantity, Decimal("40.0000"))
        self.assertEqual(proj.rejected_quantity, Decimal("10.0000"))
        self.assertEqual(proj.pending_inspection_quantity, Decimal("0.0000"))
        self.assertEqual(
            (proj.received_display, proj.accepted_display, proj.rejected_display, proj.pending_display),
            ("50", "40", "10", "0"),
        )
        self.assertIn("SYN-READ-ONE-OF-TWO", proj.receipt_scope_note)
        self.assertIn("لا تمثل إجمالي بند الشراء", proj.receipt_scope_note)

        # Purchase-line remaining MUST NOT be computed by subtracting this single receipt
        self.assertIsNone(proj.not_received_quantity)
        self.assertEqual(proj.not_received_display, UNAVAILABLE_QUANTITY_LABEL)
        self.assertNotEqual(proj.not_received_display, "50")
        self.assertIsNone(proj.remaining_reason_code)

        # Blocker, no second-receipt button, purchasing-only wording
        self.assertEqual(proj.blocker_code, BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP)
        self.assertIn("لا يوجد زر استلام ثانٍ", proj.blocker_note or "")
        self.assertFalse(proj.second_receipt_button_allowed)
        self._assert_purchasing_only_wording(proj)

    def test_normal_path_unaffected_and_46_ui_has_no_second_receipt_button(self):
        # Normal URLs remain completely default-off / untouched
        main_urls = (REPO_ROOT / "config/urls.py").read_text(encoding="utf-8")
        self.assertNotIn("service-acceptance", main_urls)
        self.assertNotIn("direct-purchase-proof", main_urls)
        self.assertIn('if getattr(settings,"ERP_STAGING_GOODS_RECEIPT_PREVIEW",False):', main_urls)

        # #46 view uses ONLY original single read + single record call (original 23505 handling preserved)
        sa_view = (REPO_ROOT / "apps/purchasing/service_acceptance.py").read_text(encoding="utf-8")
        self.assertEqual(sa_view.count("build_service_acceptance_followup"), 2)
        self.assertEqual(sa_view.count("SELECT public.purch_service_acceptance_read("), 1)
        self.assertEqual(sa_view.count("SELECT public.purch_service_acceptance_record("), 1)
        self.assertNotIn("GRANT ", sa_view)

        # #46 template preserves every Playwright locator, hides line remaining when has_other_receipt=True,
        # attributes quantities to the read receipt, and adds ZERO buttons/forms/links/time/status
        sa_html = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/service_acceptance.html"
        ).read_text(encoding="utf-8")
        for marker in (
            'id="proof-received"',
            'id="proof-accepted"',
            'id="proof-rejected"',
            'id="proof-pending"',
            '<dd id="proof-not-received">{% if state.has_other_receipt %}غير متاح{% else %}{{ state.proof.not_received|floatformat:"-4" }}{% endif %}</dd>',
            'id="service-acceptance-followup"',
            'data-quantities-verified="{{ followup.quantities_verified_by_reader|yesno:\'true,false\' }}"',
            'data-line-remaining-verified="{{ followup.line_remaining_verified_by_reader|yesno:\'true,false\' }}"',
            'data-has-other-receipt="{{ followup.has_other_receipt|yesno:\'true,false\' }}"',
            'id="followup-receipt-scope"',
            'id="followup-purchase-ref"',
            'id="followup-purchased"',
            'id="followup-receipt-ref"',
            'id="followup-received"',
            'id="followup-accepted"',
            'id="followup-rejected"',
            'id="followup-pending"',
            'id="followup-not-received"',
            'id="followup-next-step"',
            'id="followup-blocker"',
        ):
            self.assertIn(marker, sa_html)
        self.assertNotIn("المقبول المؤهل للخطوة التالية", sa_html)
        followup_block = sa_html.split('id="service-acceptance-followup"', 1)[1]
        for forbidden_tag in ("<form", "<button", "<a ", "<input", "<time", 'role="status"'):
            self.assertNotIn(forbidden_tag, followup_block)

        # Runnable PG18+Chromium harness uses ONLY normal forms/GET (zero manual POST / bypass attempts)
        harness_src = (REPO_ROOT / "tests/s2_07_8_combined_followup_browser.py").read_text(encoding="utf-8")
        ast.parse(harness_src)
        self.assertIn("_assert_normal_path_unaffected", harness_src)
        self.assertIn("provision_recorder(connection, db, role, role_password)", harness_src)
        self.assertIn('expect(operator.locator("button")).to_have_count(0)', harness_src)
        self.assertIn('expect(operator.locator("#followup-accepted")).to_have_text("غير متاح")', harness_src)
        self.assertNotIn(".request.post", harness_src)

    def test_not_accountant_handoff_and_not_normal_operational_cycle_proof(self):
        # 1. Pre-invoice accountant handoff remains blocked (#103 requires approved invoice & omits accepted qty)
        acct_fixture = (REPO_ROOT / "tests/accounting_source_review_fixture.py").read_text(encoding="utf-8")
        self.assertIn("purchasing_supplierinvoiceapproval", acct_fixture)
        self.assertIn("'invoice_reference',i.supplier_reference", acct_fixture)
        self.assertNotIn("purchasing_receiptline", acct_fixture)
        self.assertNotIn("accepted", acct_fixture)

        # 2. Direct purchase proof view/template remain read-only, non-financial, and reject posting keys
        direct_src = (REPO_ROOT / "apps/purchasing/direct_purchase_proof.py").read_text(encoding="utf-8")
        self.assertIn("build_direct_purchase_followup", direct_src)
        self.assertNotIn("GRANT ", direct_src)
        self.assertNotIn("apps.accounting", direct_src)

        direct_html = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/direct_purchase_proof.html"
        ).read_text(encoding="utf-8")
        self.assertEqual(direct_html.count('role="status"'), 1)
        direct_section = re.search(
            r'<section id="direct-purchase-followup".*?</section>', direct_html, flags=re.DOTALL
        )
        self.assertIsNotNone(direct_section)
        self.assertNotRegex(direct_section.group(0), r"<(form|input|button|a)\b")
        self.assertNotIn("state.proof.reference", direct_section.group(0))

        for bad_key in ("ledger_posting_id", "payment_id", "journal_id", "approval_id"):
            with self.assertRaises(PurchasingFollowupError):
                build_direct_purchase_followup(
                    {"supplier": "مورد", "item": "SYN-1", "unit": "EA", "proof": None, bad_key: "forbidden"}
                )

        # 3. Invoice entry files remain completely excluded / reverted to 27b8429d (outside this narrow candidate)
        entry_src = (REPO_ROOT / "apps/purchasing/invoice_entry.py").read_text(encoding="utf-8")
        entry_html = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/invoice_entry.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("build_purchasing_followup_queue", entry_src)
        self.assertNotIn("build_purchasing_followup_detail", entry_src)
        self.assertNotIn("purchasing-followup-summary", entry_html)
        self.assertNotIn("purchasing-followup-trace", entry_html)

        # 4. Lab-only synthetic staging isolation: NOT proof of a normal operational cycle
        dp_settings = (REPO_ROOT / "config/direct_purchase_proof_settings.py").read_text(encoding="utf-8")
        sa_settings = (REPO_ROOT / "config/service_acceptance_settings.py").read_text(encoding="utf-8")
        self.assertIn("erp_direct_purchase_[a-f0-9]{12}", dp_settings)
        self.assertIn("erp_service_receipt_[a-f0-9]{12}", sa_settings)

    @unittest.skipUnless(
        _HAS_DJANGO,
        "Django is not installed in this VM; run HTML template rendering verification on Django host.",
    )
    def test_django_renders_older_evidence_without_fabricating_zeros_or_full_remaining(self):
        from django.template import Context, Template

        sa_html = (
            REPO_ROOT / "apps/purchasing/templates/purchasing/service_acceptance.html"
        ).read_text(encoding="utf-8")

        # Case A: older-evidence (has_other_receipt=True, proof=None)
        older_state = self._service_state(has_other_receipt=True, proof=None)
        older_followup = build_service_acceptance_followup(older_state)
        rendered_older = Template(sa_html).render(
            Context({"state": older_state, "form": None, "followup": older_followup})
        )
        self.assertIn('data-stage="BLOCKED_OLDER_RECEIPT_EXISTS"', rendered_older)
        self.assertIn('data-quantities-verified="false"', rendered_older)
        self.assertIn('data-line-remaining-verified="false"', rendered_older)
        self.assertIn('<dd id="followup-purchased">100</dd>', rendered_older)
        self.assertIn('<dd id="followup-received">غير متاح</dd>', rendered_older)
        self.assertIn('<dd id="followup-accepted">غير متاح</dd>', rendered_older)
        self.assertIn('<dd id="followup-rejected">غير متاح</dd>', rendered_older)
        self.assertIn('<dd id="followup-pending">غير متاح</dd>', rendered_older)
        self.assertIn('<dd id="followup-not-received">غير متاح</dd>', rendered_older)
        self.assertNotIn('<dd id="followup-accepted">0</dd>', rendered_older)
        self.assertNotIn('<dd id="followup-not-received">100</dd>', rendered_older)
        self.assertNotIn("<form", rendered_older)
        self.assertNotIn("<button", rendered_older)

        # Case B: proof present + has_other_receipt=True (read receipt shown, line remaining unavailable)
        mixed_state = self._service_state(
            has_other_receipt=True,
            proof={
                "ref": "SYN-READ-ONE-OF-TWO",
                "received": Decimal("50.0000"),
                "accepted": Decimal("40.0000"),
                "rejected": Decimal("10.0000"),
                "pending": Decimal("0.0000"),
                "not_received": Decimal("50.0000"),
                "reason": "رفض 10 في المحضر المقروء",
                "recorder": "op_user",
                "recorded_at": "2026-12-08T10:00:00+00:00",
            },
        )
        mixed_followup = build_service_acceptance_followup(mixed_state)
        rendered_mixed = Template(sa_html).render(
            Context({"state": mixed_state, "form": None, "followup": mixed_followup})
        )
        self.assertIn('data-stage="RECEIPT_RECORDED_WITH_OTHER_UNEXPOSED_RECEIPTS"', rendered_mixed)
        self.assertIn('data-line-remaining-verified="false"', rendered_mixed)
        self.assertIn('data-has-other-receipt="true"', rendered_mixed)
        self.assertIn('<dd id="proof-not-received">غير متاح</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-purchased">100</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-received">50</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-accepted">40</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-rejected">10</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-pending">0</dd>', rendered_mixed)
        self.assertIn('<dd id="followup-not-received">غير متاح</dd>', rendered_mixed)
        self.assertNotIn('<dd id="followup-not-received">50</dd>', rendered_mixed)
        self.assertNotIn("<form", rendered_mixed)
        self.assertNotIn("<button", rendered_mixed)


if __name__ == "__main__":
    unittest.main()

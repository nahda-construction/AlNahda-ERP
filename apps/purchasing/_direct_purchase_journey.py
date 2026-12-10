"""Pure-Python direct-purchase journey engine & operational blocker contract (S2 Purchasing).

Strictly within `apps/purchasing/` (no vendor invoice, technical dossier, accounting,
stock mutation, or permission/grant changes), and non-overlapping with:
- `e9e838b` (`service_acceptance.*` — pre-accounting service approval dossier)
- `95ebccc` (`direct_purchase_proof.*`, `invoice_entry.*` — direct-purchase-to-invoice followup)
- `657d4a7` (`invoice_entry.*`, `invoice_workflow.*` — single-source invoice entry)

Models and proves two things on `27b8429d`:
1. The exact deterministic projection from documented direct-purchase proofs and partial
   receipts into:
   - Follow-up List (`قائمة المتابعة`): accepted, rejected (with mandatory reason), and
     pending-inspection disposition per received direct-purchase line without re-entry.
   - Remaining List (`قائمة المتبقي`): unreceived remainder (`purchased - received`) and
     pending-inspection remainder (`received - accepted - rejected`), flagging lines
     blocked from a second partial receipt by the current single-receipt pilot cap.
2. The exact read-only summary adapter for the existing employee preview
   (`goods_receipt_preview.py`), plus code-verifiable operational blocker constants
   explaining why a live multi-row journey cannot run across current isolated staging
   URLs/roles without explicit scope/contract authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

BLOCKER_ISOLATED_STAGE_DB_AND_URLCONF = "ISOLATED_STAGE_DB_AND_URLCONF"
BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT = (
    "MISSING_PURCHASING_FOLLOWUP_AND_REMAINING_LIST_CONTRACT"
)
BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP = "SINGLE_PARTIAL_RECEIPT_CAP"

DIRECT_PURCHASE_RUNTIME_BLOCKERS: tuple[tuple[str, str], ...] = (
    (
        BLOCKER_ISOLATED_STAGE_DB_AND_URLCONF,
        "دليل الشراء المباشر (erp_direct_purchase_* / erp_direct_*) والاستلام الجزئي "
        "(erp_service_receipt_* / erp_receipt_*) معزولان في قاعدتي بيانات ودورين وURLConf "
        "منفصلين وغير مُدرجين في config/urls.py، ويتطلب الانتقال بينهما إعادة تسمية القاعدة وإيقاف الدور.",
    ),
    (
        BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT,
        "لا توجد على 27b8429d واجهة قائمة موظف أو دالة SQL متعددة الصفوف لـ«قائمة المتابعة» "
        "أو «قائمة المتبقي» داخل المشتريات؛ جميع قراءات المشتريات القائمة محصورة في سجل مفرد "
        "(purch_direct_proof_read / purch_service_acceptance_read / goods_witness_test.read_preview).",
    ),
    (
        BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
        "عقد purch_service_acceptance_record يقيد بند الشراء باستلام جزئي أول واحد فقط "
        "(SQLSTATE 23505 عند أي استلام ثانٍ)، ما يمنع استكمال استلام الكمية المتبقية على الواجهة الحالية.",
    ),
)

EXC_INVALID_INPUT = "INVALID_INPUT"
EXC_NON_DIRECT_ROUTE = "NON_DIRECT_ROUTE"
EXC_DUPLICATE_PURCHASE_REF = "DUPLICATE_PURCHASE_REFERENCE"
EXC_DUPLICATE_RECEIPT_REF = "DUPLICATE_RECEIPT_REFERENCE"
EXC_ORPHAN_RECEIPT = "ORPHAN_RECEIPT"
EXC_SINGLE_PARTIAL_RECEIPT_CAP = "SINGLE_PARTIAL_RECEIPT_CAP"
EXC_RECEIVED_EXCEEDS_PURCHASED = "RECEIVED_EXCEEDS_PURCHASED"
EXC_DISPOSITION_EXCEEDS_RECEIVED = "DISPOSITION_EXCEEDS_RECEIVED"
EXC_REJECTION_REASON_REQUIRED = "REJECTION_REASON_REQUIRED"
EXC_UNEXPECTED_REJECTION_REASON = "UNEXPECTED_REJECTION_REASON"
EXC_FORBIDDEN_FIELD = "FORBIDDEN_OUT_OF_SCOPE_FIELD"

FOLLOWUP_FULLY_ACCEPTED = "FULLY_ACCEPTED_COMPLETE"
FOLLOWUP_ACCEPTED_AND_REJECTED = "ACCEPTED_AND_REJECTED_PARTIAL"
FOLLOWUP_ACCEPTED_REJECTED_PENDING = "ACCEPTED_REJECTED_AND_PENDING"
FOLLOWUP_FULLY_REJECTED = "FULLY_REJECTED_FOLLOWUP"
FOLLOWUP_PENDING_ONLY = "PENDING_INSPECTION_ONLY"

REMAINING_AWAITING_FIRST_RECEIPT = "AWAITING_FIRST_RECEIPT"
REMAINING_UNRECEIVED_ONLY = "UNRECEIVED_REMAINDER_ONLY"
REMAINING_PENDING_ONLY = "PENDING_INSPECTION_ONLY"
REMAINING_UNRECEIVED_AND_PENDING = "UNRECEIVED_AND_PENDING_INSPECTION"

FORBIDDEN_OUT_OF_SCOPE_KEYS = frozenset(
    {
        "accountant_role",
        "approval_id",
        "cost_effect_id",
        "invoice_id",
        "invoice_line_id",
        "journal_id",
        "ledger_posting_id",
        "net_amount",
        "payment_id",
        "posting_receipt_id",
        "stock_movement_id",
        "supplier_invoice",
        "supplier_invoice_reference",
    }
)


class DirectPurchaseJourneyError(ValueError):
    """Raised when a direct-purchase or partial-receipt record violates purchasing invariants."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _reject_forbidden_keys(payload: Any, path: str = "root") -> None:
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if str(key).strip().lower() in FORBIDDEN_OUT_OF_SCOPE_KEYS:
                raise DirectPurchaseJourneyError(
                    EXC_FORBIDDEN_FIELD,
                    f"Out-of-scope invoice/accounting/stock key '{key}' at '{path}'.",
                )
            _reject_forbidden_keys(value, f"{path}.{key}")
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            _reject_forbidden_keys(item, f"{path}[{idx}]")


def _require_str(value: Any, field: str, *, code: str = EXC_INVALID_INPUT) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DirectPurchaseJourneyError(code, f"{field} must be a non-empty string.")
    return value.strip()


def _parse_decimal(
    value: Any,
    field: str,
    *,
    strictly_positive: bool = False,
    code: str = EXC_INVALID_INPUT,
) -> Decimal:
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise DirectPurchaseJourneyError(code, f"{field} must be a valid decimal.") from exc
    if not dec.is_finite():
        raise DirectPurchaseJourneyError(code, f"{field} must be finite.")
    if strictly_positive and dec <= 0:
        raise DirectPurchaseJourneyError(code, f"{field} must be strictly positive.")
    if not strictly_positive and dec < 0:
        raise DirectPurchaseJourneyError(code, f"{field} cannot be negative.")
    return dec.quantize(Decimal("0.0001"))


def format_qty(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return "0" if text == "-0" else text


@dataclass(frozen=True)
class FollowupListRow:
    purchase_reference: str
    receipt_reference: str
    supplier_name: str
    item_code: str
    unit: str
    purchased_quantity: Decimal
    received_quantity: Decimal
    accepted_quantity: Decimal
    rejected_quantity: Decimal
    pending_inspection_quantity: Decimal
    excluded_from_accepted_quantity: Decimal
    rejection_reason: str
    disposition_status: str
    recorder: str
    recorded_at: str
    derived_without_reentry: bool = True
    has_invoice_or_accounting_effect: bool = False


@dataclass(frozen=True)
class RemainingListRow:
    purchase_reference: str
    receipt_reference: str | None
    supplier_name: str
    item_code: str
    unit: str
    purchased_quantity: Decimal
    received_quantity: Decimal
    not_received_quantity: Decimal
    pending_inspection_quantity: Decimal
    remaining_reason_code: str
    second_receipt_blocked_by_single_receipt_cap: bool
    has_invoice_or_accounting_effect: bool = False


@dataclass(frozen=True)
class DirectPurchaseTrackingBoard:
    followup_list: tuple[FollowupListRow, ...]
    remaining_list: tuple[RemainingListRow, ...]
    total_purchases: int
    total_purchased: Decimal
    total_received: Decimal
    total_accepted: Decimal
    total_rejected: Decimal
    total_pending: Decimal
    total_not_received: Decimal
    runtime_blockers: tuple[tuple[str, str], ...] = DIRECT_PURCHASE_RUNTIME_BLOCKERS
    has_invoice_or_accounting_effect: bool = False
    grants_modified: bool = False


UNAVAILABLE_QUANTITY_LABEL = "غير متاح"


@dataclass(frozen=True)
class GoodsReceiptFollowupSummary:
    reference: str
    unit: str
    purchased: Decimal
    received: Decimal
    accepted: Decimal
    rejected: Decimal
    pending: Decimal
    not_received: Decimal | None
    not_received_display: str
    followup_needed: bool
    remaining_needed: bool | None
    line_remaining_verified_by_reader: bool = False
    receipt_scope_note: str = ""
    line_remaining_note: str = ""
    single_record_only: bool = True
    list_blocker_code: str = BLOCKER_MISSING_FOLLOWUP_REMAINING_LIST_CONTRACT
    list_blocker_note: str = (
        "هذه الشاشة تعرض سجل استلام خامات مفردًا مأذونًا فقط ولا تمثل قائمة متابعة أو "
        "قائمة متبقي متعددة البنود للشراء المباشر بالأدوار القائمة."
    )


def build_direct_purchase_lists(
    *,
    purchases: Sequence[Mapping[str, Any]],
    receipts: Sequence[Mapping[str, Any]],
) -> DirectPurchaseTrackingBoard:
    """Project direct-purchase proofs & partial receipts into Follow-up and Remaining lists."""
    parsed_purchases: dict[str, dict[str, Any]] = {}
    purchase_order: list[str] = []

    for idx, row in enumerate(purchases or ()):
        _reject_forbidden_keys(row, f"purchases[{idx}]")
        ref = _require_str(row.get("purchase_reference"), "purchase_reference")
        if ref in parsed_purchases:
            raise DirectPurchaseJourneyError(
                EXC_DUPLICATE_PURCHASE_REF,
                f"Duplicate direct purchase reference '{ref}'.",
            )
        route = _require_str(row.get("route", "DIRECT"), "route")
        if route != "DIRECT":
            raise DirectPurchaseJourneyError(
                EXC_NON_DIRECT_ROUTE,
                f"Purchase '{ref}' has route '{route}'; only DIRECT purchases are in scope.",
            )
        parsed_purchases[ref] = {
            "purchase_reference": ref,
            "supplier_name": _require_str(row.get("supplier_name"), "supplier_name"),
            "item_code": _require_str(row.get("item_code"), "item_code"),
            "unit": _require_str(row.get("unit"), "unit"),
            "purchased": _parse_decimal(
                row.get("purchased_quantity"), "purchased_quantity", strictly_positive=True
            ),
        }
        purchase_order.append(ref)

    receipt_by_purchase: dict[str, dict[str, Any]] = {}
    seen_receipt_refs: set[str] = set()

    for idx, rec in enumerate(receipts or ()):
        _reject_forbidden_keys(rec, f"receipts[{idx}]")
        purchase_ref = _require_str(rec.get("purchase_reference"), "purchase_reference")
        if purchase_ref not in parsed_purchases:
            raise DirectPurchaseJourneyError(
                EXC_ORPHAN_RECEIPT,
                f"Receipt references unknown direct purchase '{purchase_ref}'.",
            )
        if purchase_ref in receipt_by_purchase or bool(rec.get("has_other_receipt", False)):
            raise DirectPurchaseJourneyError(
                EXC_SINGLE_PARTIAL_RECEIPT_CAP,
                f"Purchase '{purchase_ref}' already has a partial receipt; second receipt is blocked.",
            )
        receipt_ref = _require_str(rec.get("receipt_reference"), "receipt_reference")
        if receipt_ref in seen_receipt_refs:
            raise DirectPurchaseJourneyError(
                EXC_DUPLICATE_RECEIPT_REF,
                f"Duplicate receipt reference '{receipt_ref}'.",
            )
        seen_receipt_refs.add(receipt_ref)

        purchased = parsed_purchases[purchase_ref]["purchased"]
        received = _parse_decimal(
            rec.get("received_quantity"), "received_quantity", strictly_positive=True
        )
        accepted = _parse_decimal(rec.get("accepted_quantity"), "accepted_quantity")
        rejected = _parse_decimal(rec.get("rejected_quantity"), "rejected_quantity")

        if received > purchased:
            raise DirectPurchaseJourneyError(
                EXC_RECEIVED_EXCEEDS_PURCHASED,
                f"Received quantity {received} exceeds purchased {purchased} for '{purchase_ref}'.",
            )
        if accepted + rejected > received:
            raise DirectPurchaseJourneyError(
                EXC_DISPOSITION_EXCEEDS_RECEIVED,
                f"Accepted ({accepted}) + rejected ({rejected}) exceeds received ({received}) for '{purchase_ref}'.",
            )

        raw_reason = rec.get("rejection_reason")
        reason = raw_reason.strip() if isinstance(raw_reason, str) else ""
        if rejected > 0 and not reason:
            raise DirectPurchaseJourneyError(
                EXC_REJECTION_REASON_REQUIRED,
                f"Rejection reason is required when rejected quantity > 0 for '{purchase_ref}'.",
            )
        if rejected == 0 and reason:
            raise DirectPurchaseJourneyError(
                EXC_UNEXPECTED_REJECTION_REASON,
                f"Rejection reason must be empty when rejected quantity == 0 for '{purchase_ref}'.",
            )

        receipt_by_purchase[purchase_ref] = {
            "receipt_reference": receipt_ref,
            "received": received,
            "accepted": accepted,
            "rejected": rejected,
            "pending": (received - accepted - rejected).quantize(Decimal("0.0001")),
            "rejection_reason": reason,
            "recorder": _require_str(rec.get("recorder"), "recorder"),
            "recorded_at": _require_str(rec.get("recorded_at"), "recorded_at"),
        }

    followup_rows: list[FollowupListRow] = []
    remaining_rows: list[RemainingListRow] = []

    zero = Decimal("0.0000")
    total_purchased = zero
    total_received = zero
    total_accepted = zero
    total_rejected = zero
    total_pending = zero
    total_not_received = zero

    for purchase_ref in purchase_order:
        p = parsed_purchases[purchase_ref]
        purchased = p["purchased"]
        rec = receipt_by_purchase.get(purchase_ref)

        if rec is None:
            received = zero
            accepted = zero
            rejected = zero
            pending = zero
            not_received = purchased
            remaining_rows.append(
                RemainingListRow(
                    purchase_reference=purchase_ref,
                    receipt_reference=None,
                    supplier_name=p["supplier_name"],
                    item_code=p["item_code"],
                    unit=p["unit"],
                    purchased_quantity=purchased,
                    received_quantity=zero,
                    not_received_quantity=not_received,
                    pending_inspection_quantity=zero,
                    remaining_reason_code=REMAINING_AWAITING_FIRST_RECEIPT,
                    second_receipt_blocked_by_single_receipt_cap=False,
                )
            )
        else:
            received = rec["received"]
            accepted = rec["accepted"]
            rejected = rec["rejected"]
            pending = rec["pending"]
            not_received = (purchased - received).quantize(Decimal("0.0001"))

            if accepted == purchased and rejected == zero and pending == zero:
                disposition = FOLLOWUP_FULLY_ACCEPTED
            elif accepted == zero and rejected == received:
                disposition = FOLLOWUP_FULLY_REJECTED
            elif accepted == zero and rejected == zero and pending > zero:
                disposition = FOLLOWUP_PENDING_ONLY
            elif pending > zero:
                disposition = FOLLOWUP_ACCEPTED_REJECTED_PENDING
            else:
                disposition = FOLLOWUP_ACCEPTED_AND_REJECTED

            followup_rows.append(
                FollowupListRow(
                    purchase_reference=purchase_ref,
                    receipt_reference=rec["receipt_reference"],
                    supplier_name=p["supplier_name"],
                    item_code=p["item_code"],
                    unit=p["unit"],
                    purchased_quantity=purchased,
                    received_quantity=received,
                    accepted_quantity=accepted,
                    rejected_quantity=rejected,
                    pending_inspection_quantity=pending,
                    excluded_from_accepted_quantity=(rejected + pending).quantize(Decimal("0.0001")),
                    rejection_reason=rec["rejection_reason"],
                    disposition_status=disposition,
                    recorder=rec["recorder"],
                    recorded_at=rec["recorded_at"],
                )
            )

            if not_received > zero or pending > zero:
                if not_received > zero and pending > zero:
                    rem_code = REMAINING_UNRECEIVED_AND_PENDING
                elif not_received > zero:
                    rem_code = REMAINING_UNRECEIVED_ONLY
                else:
                    rem_code = REMAINING_PENDING_ONLY

                remaining_rows.append(
                    RemainingListRow(
                        purchase_reference=purchase_ref,
                        receipt_reference=rec["receipt_reference"],
                        supplier_name=p["supplier_name"],
                        item_code=p["item_code"],
                        unit=p["unit"],
                        purchased_quantity=purchased,
                        received_quantity=received,
                        not_received_quantity=not_received,
                        pending_inspection_quantity=pending,
                        remaining_reason_code=rem_code,
                        second_receipt_blocked_by_single_receipt_cap=not_received > zero,
                    )
                )

        total_purchased += purchased
        total_received += received
        total_accepted += accepted
        total_rejected += rejected
        total_pending += pending
        total_not_received += not_received

    return DirectPurchaseTrackingBoard(
        followup_list=tuple(followup_rows),
        remaining_list=tuple(remaining_rows),
        total_purchases=len(purchase_order),
        total_purchased=total_purchased.quantize(Decimal("0.0001")),
        total_received=total_received.quantize(Decimal("0.0001")),
        total_accepted=total_accepted.quantize(Decimal("0.0001")),
        total_rejected=total_rejected.quantize(Decimal("0.0001")),
        total_pending=total_pending.quantize(Decimal("0.0001")),
        total_not_received=total_not_received.quantize(Decimal("0.0001")),
    )


def build_goods_receipt_followup_summary(
    receipt: Mapping[str, Any],
    *,
    all_receipts_proven: bool = False,
) -> GoodsReceiptFollowupSummary:
    """Adapt existing `goods_witness_test.read_preview` payload into a read-only summary.

    `goods_witness_test.read_preview` proves only one commissioned receipt line
    (`r.id = w.source_line`) and does not prove whether other receipts exist on the
    same purchase line. Therefore `all_receipts_proven` defaults to `False` and
    purchase-line remaining (`not_received`) stays `None` / `غير متاح` unless proof
    covering all receipts on the purchase line is explicitly provided.
    """
    _reject_forbidden_keys(receipt, "receipt")
    if not isinstance(all_receipts_proven, bool):
        raise DirectPurchaseJourneyError(
            EXC_INVALID_INPUT,
            "all_receipts_proven must be a boolean.",
        )
    reference = _require_str(receipt.get("reference"), "reference")
    unit = _require_str(receipt.get("unit"), "unit")
    purchased = _parse_decimal(receipt.get("purchased"), "purchased", strictly_positive=True)
    received = _parse_decimal(receipt.get("received"), "received", strictly_positive=True)
    accepted = _parse_decimal(receipt.get("accepted"), "accepted")
    rejected = _parse_decimal(receipt.get("rejected"), "rejected")
    pending = _parse_decimal(receipt.get("pending"), "pending")

    if received > purchased:
        raise DirectPurchaseJourneyError(
            EXC_RECEIVED_EXCEEDS_PURCHASED,
            "Preview received quantity exceeds purchased quantity.",
        )
    if (accepted + rejected + pending).quantize(Decimal("0.0001")) != received:
        raise DirectPurchaseJourneyError(
            EXC_DISPOSITION_EXCEEDS_RECEIVED,
            "Preview accepted + rejected + pending must equal received quantity.",
        )

    if all_receipts_proven:
        not_received: Decimal | None = (purchased - received).quantize(Decimal("0.0001"))
        not_received_display = f"{not_received:.4f}"
        remaining_needed: bool | None = not_received > 0 or pending > 0
        receipt_scope_note = (
            f"الكميات المعروضة (مستلم {received:.4f}، مقبول {accepted:.4f}، مرفوض {rejected:.4f}، "
            f"بانتظار الفحص {pending:.4f} {unit}) تخص محضر الاستلام ({reference}) "
            "وهو مثبت بصفته كل الاستلامات المسجّلة على بند الشراء."
        )
        line_remaining_note = (
            f"المتبقي غير المستلم من كامل بند الشراء مثبت من القارئ ({not_received_display} {unit})."
        )
    else:
        not_received = None
        not_received_display = UNAVAILABLE_QUANTITY_LABEL
        remaining_needed = None
        receipt_scope_note = (
            f"الكميات المعروضة (مستلم {received:.4f}، مقبول {accepted:.4f}، مرفوض {rejected:.4f}، "
            f"بانتظار الفحص {pending:.4f} {unit}) تخص محضر الاستلام المفرد ({reference}) "
            "وحده ولا تمثل إجمالي الاستلامات على بند الشراء."
        )
        line_remaining_note = (
            "متبقي كامل بند الشراء غير متاح لأن قارئ المعاينة الحالي (goods_witness_test.read_preview) "
            "يثبت محضر استلام واحدًا فقط ولا يثبت وجود أو غياب محاضر أخرى على نفس بند الشراء؛ "
            "لذا لا يُحسب متبقي البند بطرح كمية محضر واحد من كمية الشراء."
        )

    return GoodsReceiptFollowupSummary(
        reference=reference,
        unit=unit,
        purchased=purchased,
        received=received,
        accepted=accepted,
        rejected=rejected,
        pending=pending,
        not_received=not_received,
        not_received_display=not_received_display,
        followup_needed=rejected > 0 or pending > 0,
        remaining_needed=remaining_needed,
        line_remaining_verified_by_reader=all_receipts_proven,
        receipt_scope_note=receipt_scope_note,
        line_remaining_note=line_remaining_note,
    )


STAGE_AWAITING_FIRST_PARTIAL_RECEIPT = "AWAITING_FIRST_PARTIAL_RECEIPT"
STAGE_BLOCKED_OLDER_RECEIPT_EXISTS = "BLOCKED_OLDER_RECEIPT_EXISTS"
STAGE_PARTIAL_RECEIPT_FOLLOWUP_READY = "PARTIAL_RECEIPT_FOLLOWUP_READY"
STAGE_PARTIAL_RECEIPT_NO_ACCEPTED_ELIGIBLE = "PARTIAL_RECEIPT_NO_ACCEPTED_ELIGIBLE"
STAGE_FULL_RECEIPT_COMPLETE = "FULL_RECEIPT_COMPLETE"
STAGE_RECEIPT_WITH_OTHER_RECEIPTS_UNEXPOSED = "RECEIPT_RECORDED_WITH_OTHER_UNEXPOSED_RECEIPTS"


@dataclass(frozen=True)
class ServiceAcceptanceFollowupProjection:
    """Single-record #46 purchasing follow-up projection derived strictly from purch_service_acceptance_read."""

    purchase_reference: str
    receipt_reference: str | None
    item_code: str
    unit: str
    stage_code: str
    stage_label: str
    purchased_quantity: Decimal
    purchased_display: str
    received_quantity: Decimal | None
    accepted_quantity: Decimal | None
    rejected_quantity: Decimal | None
    pending_inspection_quantity: Decimal | None
    not_received_quantity: Decimal | None
    received_display: str
    accepted_display: str
    rejected_display: str
    pending_display: str
    not_received_display: str
    rejection_reason: str
    disposition_status: str | None
    remaining_reason_code: str | None
    next_step: str
    blocker_code: str | None
    blocker_note: str | None
    accountant_handoff_status: str
    accountant_handoff_note: str
    receipt_scope_note: str = ""
    has_other_receipt: bool = False
    quantities_verified_by_reader: bool = True
    line_remaining_verified_by_reader: bool = True
    derived_without_reentry: bool = True
    single_record_only: bool = True
    multi_row_list_enabled: bool = False
    second_receipt_button_allowed: bool = False
    has_financial_effect: bool = False
    grants_modified: bool = False


def build_service_acceptance_followup(
    state: Mapping[str, Any],
) -> ServiceAcceptanceFollowupProjection:
    """Project `public.purch_service_acceptance_read` output into a single-record purchasing follow-up view.

    Unifies `95ebccc` (pre-accounting follow-up boundary) and `5abf6af` (accepted / rejected /
    pending / not-received separation and single-receipt cap) on `#46` (`service_acceptance`)
    using only existing system-read data without re-entry, extra SQL, or widened grants.

    Handles all four `synthetic_service_acceptance.sql:43-53` contract states:
    - `proof=None, has_other_receipt=False`: no receipts exist; zeros and full unreceived are proven.
    - `proof=None, has_other_receipt=True`: prior receipt unexposed; all receipt/remaining fields are `None` (`غير متاح`).
    - `proof!=None, has_other_receipt=False`: sole receipt on purchase line; receipt and line remaining are proven.
    - `proof!=None, has_other_receipt=True`: read quantities belong strictly to this receipt (not line totals),
      and purchase-line remaining stays `None` (`غير متاح`) because subtracting one receipt is invalid.
    """
    from ._internal_followup import (
        ACCOUNTANT_HANDOFF_BLOCKED_CODE,
        ACCOUNTANT_HANDOFF_BLOCKED_NOTE,
    )

    _reject_forbidden_keys(state, "service_acceptance_state")
    purchase_ref = _require_str(state.get("purchase"), "purchase")
    item_code = _require_str(state.get("item"), "item")
    unit = _require_str(state.get("unit"), "unit")
    purchased = _parse_decimal(state.get("purchased"), "purchased", strictly_positive=True)
    purchased_display = format_qty(purchased)
    has_other_receipt = bool(state.get("has_other_receipt", False))
    proof = state.get("proof")
    zero = Decimal("0.0000")

    if proof is None:
        if has_other_receipt:
            return ServiceAcceptanceFollowupProjection(
                purchase_reference=purchase_ref,
                receipt_reference=None,
                item_code=item_code,
                unit=unit,
                stage_code=STAGE_BLOCKED_OLDER_RECEIPT_EXISTS,
                stage_label="موقوف: يوجد محضر استلام سابق لا يكشف هذا القارئ كمياته",
                purchased_quantity=purchased,
                purchased_display=purchased_display,
                received_quantity=None,
                accepted_quantity=None,
                rejected_quantity=None,
                pending_inspection_quantity=None,
                not_received_quantity=None,
                received_display=UNAVAILABLE_QUANTITY_LABEL,
                accepted_display=UNAVAILABLE_QUANTITY_LABEL,
                rejected_display=UNAVAILABLE_QUANTITY_LABEL,
                pending_display=UNAVAILABLE_QUANTITY_LABEL,
                not_received_display=UNAVAILABLE_QUANTITY_LABEL,
                rejection_reason="",
                disposition_status=None,
                remaining_reason_code=None,
                next_step=(
                    f"متابعة مشتريات داخلية فقط: كمية الشراء المعروفة ({purchased_display} {unit})، "
                    "لكن يوجد محضر استلام سابق لا يثبت هذا القارئ كمياته؛ لذا لا تُحسب الكميات "
                    "كصفر ولا يُعدّ كامل الشراء متبقيًا، ولا يُنشأ استلام ثانٍ."
                ),
                blocker_code=BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
                blocker_note=(
                    "يوجد إثبات استلام سابق على هذا البند ولا يتيح القارئ الحالي قراءة كمياته، "
                    "وعقد الاستلام الجزئي المفرد (purch_service_acceptance_record) يمنع إضافة "
                    "استلام ثانٍ (SQLSTATE 23505)؛ لذا لا يظهر زر استلام ثانٍ."
                ),
                accountant_handoff_status=ACCOUNTANT_HANDOFF_BLOCKED_CODE,
                accountant_handoff_note=ACCOUNTANT_HANDOFF_BLOCKED_NOTE,
                receipt_scope_note="يوجد محضر استلام سابق لا يتيح القارئ الحالي قراءة كمياته.",
                has_other_receipt=True,
                quantities_verified_by_reader=False,
                line_remaining_verified_by_reader=False,
            )

        return ServiceAcceptanceFollowupProjection(
            purchase_reference=purchase_ref,
            receipt_reference=None,
            item_code=item_code,
            unit=unit,
            stage_code=STAGE_AWAITING_FIRST_PARTIAL_RECEIPT,
            stage_label="بانتظار تسجيل دليل القبول الجزئي الأول (لا يوجد استلام سابق)",
            purchased_quantity=purchased,
            purchased_display=purchased_display,
            received_quantity=zero,
            accepted_quantity=zero,
            rejected_quantity=zero,
            pending_inspection_quantity=zero,
            not_received_quantity=purchased,
            received_display="0",
            accepted_display="0",
            rejected_display="0",
            pending_display="0",
            not_received_display=purchased_display,
            rejection_reason="",
            disposition_status=None,
            remaining_reason_code=REMAINING_AWAITING_FIRST_RECEIPT,
            next_step=(
                "متابعة مشتريات داخلية فقط: لا يوجد استلام سابق لهذا البند؛ سجّل دليل القبول "
                "الجزئي الأول من النموذج أعلاه لفرز المقبول والمرفوض والمنتظر للفحص والمتبقي "
                "غير المستلم من مرجع الشراء نفسه دون إعادة إدخال."
            ),
            blocker_code=None,
            blocker_note=None,
            accountant_handoff_status=ACCOUNTANT_HANDOFF_BLOCKED_CODE,
            accountant_handoff_note=ACCOUNTANT_HANDOFF_BLOCKED_NOTE,
            receipt_scope_note="لا يوجد أي محضر استلام مسجّل على بند الشراء في هذا القارئ.",
            has_other_receipt=False,
            quantities_verified_by_reader=True,
            line_remaining_verified_by_reader=True,
        )

    if not isinstance(proof, Mapping):
        raise DirectPurchaseJourneyError(EXC_INVALID_INPUT, "proof must be a mapping or None.")
    _reject_forbidden_keys(proof, "service_acceptance_state.proof")

    # Validate this single read receipt's own arithmetic & invariants without failing when
    # `has_other_receipt=True` (valid under synthetic_service_acceptance.sql:43-53).
    board = build_direct_purchase_lists(
        purchases=[
            {
                "purchase_reference": purchase_ref,
                "supplier_name": "DIRECT_SCOPED_SUPPLIER",
                "item_code": item_code,
                "unit": unit,
                "purchased_quantity": purchased,
                "route": "DIRECT",
            }
        ],
        receipts=[
            {
                "purchase_reference": purchase_ref,
                "receipt_reference": proof.get("ref"),
                "received_quantity": proof.get("received"),
                "accepted_quantity": proof.get("accepted"),
                "rejected_quantity": proof.get("rejected"),
                "rejection_reason": proof.get("reason") or "",
                "recorder": proof.get("recorder"),
                "recorded_at": proof.get("recorded_at"),
                "has_other_receipt": False,
            }
        ],
    )
    followup_row = board.followup_list[0]
    remaining_row = board.remaining_list[0] if board.remaining_list else None
    single_receipt_diff = (purchased - followup_row.received_quantity).quantize(Decimal("0.0001"))

    if proof.get("pending") is not None:
        reported_pending = _parse_decimal(proof.get("pending"), "proof.pending")
        if reported_pending != followup_row.pending_inspection_quantity:
            raise DirectPurchaseJourneyError(
                EXC_DISPOSITION_EXCEEDS_RECEIVED,
                "Reported pending quantity does not match received - accepted - rejected.",
            )
    if proof.get("not_received") is not None:
        reported_not_received = _parse_decimal(proof.get("not_received"), "proof.not_received")
        if reported_not_received != single_receipt_diff:
            raise DirectPurchaseJourneyError(
                EXC_RECEIVED_EXCEEDS_PURCHASED,
                "Reported not_received quantity does not match purchased - received.",
            )

    received = followup_row.received_quantity
    accepted = followup_row.accepted_quantity
    rejected = followup_row.rejected_quantity
    pending = followup_row.pending_inspection_quantity
    received_display = format_qty(received)
    accepted_display = format_qty(accepted)
    rejected_display = format_qty(rejected)
    pending_display = format_qty(pending)

    if has_other_receipt:
        receipt_scope_note = (
            f"الكميات المعروضة (مستلم {received_display}، مقبول {accepted_display}، "
            f"مرفوض {rejected_display}، منتظر للفحص {pending_display} {unit}) تخص المحضر "
            f"المقروء ({followup_row.receipt_reference}) وحده ولا تمثل إجمالي بند الشراء "
            "لوجود محضر استلام آخر غير مكشوف الكميات في هذا القارئ."
        )
        return ServiceAcceptanceFollowupProjection(
            purchase_reference=purchase_ref,
            receipt_reference=followup_row.receipt_reference,
            item_code=item_code,
            unit=unit,
            stage_code=STAGE_RECEIPT_WITH_OTHER_RECEIPTS_UNEXPOSED,
            stage_label="محضر مقروء مع وجود محضر آخر غير مكشوف الكميات على نفس البند",
            purchased_quantity=purchased,
            purchased_display=purchased_display,
            received_quantity=received,
            accepted_quantity=accepted,
            rejected_quantity=rejected,
            pending_inspection_quantity=pending,
            not_received_quantity=None,
            received_display=received_display,
            accepted_display=accepted_display,
            rejected_display=rejected_display,
            pending_display=pending_display,
            not_received_display=UNAVAILABLE_QUANTITY_LABEL,
            rejection_reason=followup_row.rejection_reason,
            disposition_status=followup_row.disposition_status,
            remaining_reason_code=None,
            next_step=(
                f"متابعة مشتريات داخلية فقط: الكميات المعروضة منسوبة للمحضر المقروء "
                f"({followup_row.receipt_reference}) وحده لمرجع الشراء ({purchase_ref}) ولا تمثل "
                "إجمالي البند؛ المتبقي من البند «غير متاح» لأنه لا يُحسب بطرح محضر واحد مع وجود "
                "محضر آخر غير مكشوف الكميات، وهذا العرض لا ينشئ فاتورة ولا يحوّل شيئًا للمحاسب."
            ),
            blocker_code=BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP,
            blocker_note=(
                "يوجد محضر استلام آخر على نفس بند الشراء لا يكشف هذا القارئ كمياته، لذلك يظل "
                "المتبقي من البند «غير متاح» دون طرح من محضر واحد، وعقد السجل المفرد يمنع إضافة "
                "استلام إضافي أو دمج محاضر (SQLSTATE 23505)؛ ولا يوجد زر استلام ثانٍ."
            ),
            accountant_handoff_status=ACCOUNTANT_HANDOFF_BLOCKED_CODE,
            accountant_handoff_note=ACCOUNTANT_HANDOFF_BLOCKED_NOTE,
            receipt_scope_note=receipt_scope_note,
            has_other_receipt=True,
            quantities_verified_by_reader=True,
            line_remaining_verified_by_reader=False,
        )

    not_received = single_receipt_diff
    not_received_display = format_qty(not_received)
    receipt_scope_note = (
        f"الكميات المعروضة تخص المحضر المقروء ({followup_row.receipt_reference}) وهو المحضر "
        "الوحيد المسجّل على بند الشراء في هذا القارئ."
    )

    if accepted == purchased and rejected == zero and pending == zero and not_received == zero:
        stage_code = STAGE_FULL_RECEIPT_COMPLETE
        stage_label = "اكتمل القبول لكامل كمية بند الشراء (متابعة مشتريات فقط)"
        next_step = (
            f"متابعة مشتريات داخلية فقط: الكمية المقبولة بالكامل ({accepted_display} {unit}) "
            f"موثّقة لمرجع الشراء ({purchase_ref}) ومحضر الاستلام ({followup_row.receipt_reference}) "
            "ولا متبقٍ غير مستلم أو منتظر للفحص؛ هذا العرض لا ينشئ فاتورة ولا يحوّل شيئًا للمحاسب."
        )
        blocker_code = None
        blocker_note = None
    elif accepted > zero:
        stage_code = STAGE_PARTIAL_RECEIPT_FOLLOWUP_READY
        stage_label = "دليل استلام جزئي مسجّل مع فصل المقبول والمرفوض والمنتظر والمتبقي"
        next_step = (
            f"متابعة مشتريات داخلية فقط: الكمية المقبولة المسجّلة ({accepted_display} {unit}) "
            f"لمرجع الشراء ({purchase_ref}) ومحضر الاستلام ({followup_row.receipt_reference}) مفصولة عن "
            f"المرفوض ({rejected_display} {unit}) والمنتظر للفحص ({pending_display} {unit}) "
            f"وغير المستلم ({not_received_display} {unit})؛ هذا الفصل لمتابعة المشتريات فقط "
            "ولا ينشئ فاتورة ولا يثبت تحويلًا للفاتورة أو المحاسب."
        )
        if not_received > zero or pending > zero:
            blocker_code = BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP
            blocker_note = (
                f"يتبقى ({not_received_display} {unit}) غير مستلم و({pending_display} {unit}) "
                "بانتظار الفحص؛ عقد الاستلام الجزئي المفرد يمنع تسجيل استلام ثانٍ على نفس البند "
                "(SQLSTATE 23505) ولا يوجد زر استلام ثانٍ."
            )
        else:
            blocker_code = None
            blocker_note = None
    else:
        stage_code = STAGE_PARTIAL_RECEIPT_NO_ACCEPTED_ELIGIBLE
        stage_label = "لا توجد كمية مقبولة مسجّلة في هذا المحضر (متابعة مشتريات فقط)"
        next_step = (
            f"متابعة مشتريات داخلية فقط: الكمية المقبولة المسجّلة (0 {unit}) لمرجع الشراء ({purchase_ref}) "
            f"ومحضر الاستلام ({followup_row.receipt_reference})؛ جميع الكميات المسجّلة مرفوضة أو "
            "منتظرة للفحص، وهذا العرض لا ينشئ فاتورة ولا يحوّل شيئًا للمحاسب."
        )
        blocker_code = BLOCKER_SINGLE_PARTIAL_RECEIPT_CAP
        blocker_note = (
            f"المسجّل: مرفوض ({rejected_display} {unit})، بانتظار الفحص ({pending_display} {unit})، "
            f"وغير مستلم ({not_received_display} {unit})؛ عقد السجل المفرد يمنع تعديل المحضر "
            "أو إضافة استلام ثانٍ (SQLSTATE 23505) ولا يوجد زر استلام ثانٍ."
        )

    return ServiceAcceptanceFollowupProjection(
        purchase_reference=purchase_ref,
        receipt_reference=followup_row.receipt_reference,
        item_code=item_code,
        unit=unit,
        stage_code=stage_code,
        stage_label=stage_label,
        purchased_quantity=purchased,
        purchased_display=purchased_display,
        received_quantity=received,
        accepted_quantity=accepted,
        rejected_quantity=rejected,
        pending_inspection_quantity=pending,
        not_received_quantity=not_received,
        received_display=received_display,
        accepted_display=accepted_display,
        rejected_display=rejected_display,
        pending_display=pending_display,
        not_received_display=not_received_display,
        rejection_reason=followup_row.rejection_reason,
        disposition_status=followup_row.disposition_status,
        remaining_reason_code=remaining_row.remaining_reason_code if remaining_row else None,
        next_step=next_step,
        blocker_code=blocker_code,
        blocker_note=blocker_note,
        accountant_handoff_status=ACCOUNTANT_HANDOFF_BLOCKED_CODE,
        accountant_handoff_note=ACCOUNTANT_HANDOFF_BLOCKED_NOTE,
        receipt_scope_note=receipt_scope_note,
        has_other_receipt=False,
        quantities_verified_by_reader=True,
        line_remaining_verified_by_reader=True,
    )

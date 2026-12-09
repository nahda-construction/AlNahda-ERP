"""Pure-Python internal purchasing follow-up from direct purchase proof to review queue (S2).

Operates strictly within existing purchasing views, SQL contracts, and roles:
- Consumes `public.purch_direct_proof_read`, `public.purch_entry_queue`, and
  `public.purch_entry_read` outputs without extra SQL, new routes, or new grants.
- Carries direct purchase and acceptance source references cleanly through the
  internal follow-up list without re-entry and without touching `service_acceptance.*`
  (already covered by `e9e838b`).
- Explicitly records the pre-accounting boundary: direct pre-invoice handoff of
  (purchase ref, acceptance ref, read-only accepted quantity) to an accounting role
  is NOT authorized on current `main` (`#103` requires an approved invoice and omits
  purchase/acceptance refs and accepted quantity).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

STAGE_AWAITING_DIRECT_PROOF = "AWAITING_DIRECT_PURCHASE_PROOF"
STAGE_DIRECT_PROOF_RECORDED = "DIRECT_PROOF_RECORDED_AWAITING_FOLLOWUP"

QUEUE_STATUS_READY = "READY_FOR_INTERNAL_REVIEW"
QUEUE_STATUS_HELD = "HELD_FOR_INTERNAL_FOLLOWUP"

ACCOUNTANT_HANDOFF_BLOCKED_CODE = "BLOCKED_PENDING_ACCOUNTANT_PRE_INVOICE_READ_CONTRACT"
ACCOUNTANT_HANDOFF_BLOCKED_NOTE = (
    "لم تُسلَّم الكمية المقبولة للمحاسب هنا: مسار مراجعة المصادر المحاسبي (#103) يشترط "
    "فاتورة مورد معتمدة ولا يعرض مرجع الشراء أو مرجع القبول أو الكمية المقبولة، ولا توجد "
    "صلاحية قراءة محاسبية مسبقة على جداول الشراء/القبول بالأدوار الحالية."
)

FORBIDDEN_FINANCIAL_EFFECT_KEYS = frozenset(
    {
        "approval_id",
        "journal_id",
        "ledger_posting_id",
        "payment_id",
        "posting_receipt_id",
        "supplier_movement_id",
    }
)


class PurchasingFollowupError(ValueError):
    """Raised when internal purchasing follow-up inputs violate scope or immutability rules."""


def _require_nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PurchasingFollowupError(f"{name} must be a non-empty string.")
    return value.strip()


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise PurchasingFollowupError(f"{name} must be an explicit boolean.")
    return value


def _require_positive_decimal(value: Any, name: str) -> Decimal:
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PurchasingFollowupError(f"{name} must be a valid decimal.") from exc
    if not dec.is_finite() or dec <= 0:
        raise PurchasingFollowupError(f"{name} must be strictly positive.")
    return dec


def _reject_forbidden_keys(payload: Any, path: str = "root") -> None:
    if isinstance(payload, Mapping):
        for key, val in payload.items():
            if str(key).strip().lower() in FORBIDDEN_FINANCIAL_EFFECT_KEYS:
                raise PurchasingFollowupError(
                    f"Forbidden financial/posting field '{key}' at '{path}' in internal purchasing follow-up."
                )
            _reject_forbidden_keys(val, f"{path}.{key}")
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            _reject_forbidden_keys(item, f"{path}[{idx}]")


@dataclass(frozen=True)
class DirectPurchaseFollowupCard:
    supplier: str
    item_code: str
    unit: str
    stage_code: str
    stage_label: str
    next_step: str
    ready_for_downstream_followup: bool
    purchase_reference: str | None = None
    recorded_quantity: Decimal | None = None
    recorded_by: str | None = None
    has_financial_effect: bool = False
    has_accounting_posting: bool = False


@dataclass(frozen=True)
class PurchasingFollowupQueueItem:
    item_id: str
    reference: str
    ready: bool
    stage_code: str
    stage_label: str


@dataclass(frozen=True)
class PurchasingFollowupQueueSummary:
    total_count: int
    ready_count: int
    held_count: int
    items: tuple[PurchasingFollowupQueueItem, ...]
    notice: str
    accountant_handoff_status: str = ACCOUNTANT_HANDOFF_BLOCKED_CODE
    has_financial_effect: bool = False


@dataclass(frozen=True)
class PurchasingFollowupDetailTrace:
    item_id: str
    invoice_reference: str
    purchase_reference: str
    receipt_reference: str
    document_reference: str
    preparer: str
    ready: bool
    stage_code: str
    stage_label: str
    blocking_reason_codes: tuple[str, ...]
    lineage_summary: str
    accountant_handoff_status: str = ACCOUNTANT_HANDOFF_BLOCKED_CODE
    accountant_handoff_note: str = ACCOUNTANT_HANDOFF_BLOCKED_NOTE
    entered_accounting: bool = False
    reentry_required: bool = False


def build_direct_purchase_followup(state: Mapping[str, Any]) -> DirectPurchaseFollowupCard:
    """Adapt public.purch_direct_proof_read output into an internal follow-up status card."""
    _reject_forbidden_keys(state, "direct_purchase_state")
    supplier = _require_nonempty_str(state.get("supplier"), "supplier")
    item_code = _require_nonempty_str(state.get("item"), "item")
    unit = _require_nonempty_str(state.get("unit"), "unit")
    proof = state.get("proof")

    if proof is None:
        return DirectPurchaseFollowupCard(
            supplier=supplier,
            item_code=item_code,
            unit=unit,
            stage_code=STAGE_AWAITING_DIRECT_PROOF,
            stage_label="بانتظار تسجيل دليل الشراء المباشر",
            next_step=(
                "لم يُسجّل مرجع الشراء المباشر بعد؛ بعد الحفظ ينتقل المرجع تلقائيًا لمرحلة "
                "المتابعة الداخلية دون إعادة إدخال ودون أثر مالي أو محاسبي."
            ),
            ready_for_downstream_followup=False,
        )

    if not isinstance(proof, Mapping):
        raise PurchasingFollowupError("proof must be a mapping or None.")
    ref = _require_nonempty_str(proof.get("reference"), "proof.reference")
    qty = _require_positive_decimal(proof.get("quantity"), "proof.quantity")
    recorder = _require_nonempty_str(proof.get("recorder"), "proof.recorder")
    return DirectPurchaseFollowupCard(
        supplier=supplier,
        item_code=item_code,
        unit=unit,
        stage_code=STAGE_DIRECT_PROOF_RECORDED,
        stage_label="دليل الشراء المباشر مسجّل وجاهز لسلسلة المتابعة الداخلية",
        next_step=(
            "اكتمل تسجيل مرجع الشراء المباشر من المصدر مرة واحدة، وهو جاهز لمتابعة الاستلام "
            "وقائمة المراجعة الداخلية بالأدوار القائمة دون ترحيل أو اعتماد مالي."
        ),
        ready_for_downstream_followup=True,
        purchase_reference=ref,
        recorded_quantity=qty,
        recorded_by=recorder,
    )


def build_purchasing_followup_queue(
    queue_rows: Sequence[Mapping[str, Any]],
) -> PurchasingFollowupQueueSummary:
    """Adapt public.purch_entry_queue rows into a structured internal follow-up summary."""
    seen_ids: set[str] = set()
    items: list[PurchasingFollowupQueueItem] = []
    ready_count = 0
    held_count = 0

    for row in queue_rows or ():
        _reject_forbidden_keys(row, "queue_row")
        item_id = _require_nonempty_str(str(row.get("id") or ""), "id")
        if item_id in seen_ids:
            raise PurchasingFollowupError(f"Duplicate queue item id: {item_id}")
        seen_ids.add(item_id)
        reference = _require_nonempty_str(row.get("reference"), "reference")
        ready = _require_bool(row.get("ready"), "ready")
        if ready:
            ready_count += 1
            code = QUEUE_STATUS_READY
            label = "جاهزة للمراجعة"
        else:
            held_count += 1
            code = QUEUE_STATUS_HELD
            label = "موقوفة للمراجعة"
        items.append(
            PurchasingFollowupQueueItem(
                item_id=item_id,
                reference=reference,
                ready=ready,
                stage_code=code,
                stage_label=label,
            )
        )

    return PurchasingFollowupQueueSummary(
        total_count=len(items),
        ready_count=ready_count,
        held_count=held_count,
        items=tuple(items),
        notice=(
            "متابعة داخلية لقائمة المراجعة بالأدوار القائمة فقط؛ لا اعتماد مالي ولا ترحيل "
            "ولا تسليم محاسبي آلي في هذه القائمة."
        ),
    )


def build_purchasing_followup_detail(
    entry_row: Mapping[str, Any],
) -> PurchasingFollowupDetailTrace:
    """Adapt public.purch_entry_read output into a single-source follow-up trace."""
    _reject_forbidden_keys(entry_row, "entry_row")
    item_id = _require_nonempty_str(str(entry_row.get("id") or ""), "id")
    invoice_ref = _require_nonempty_str(entry_row.get("reference"), "reference")
    purchase_ref = _require_nonempty_str(entry_row.get("purchase"), "purchase")
    receipt_ref = _require_nonempty_str(entry_row.get("receipt"), "receipt")
    doc_ref = _require_nonempty_str(entry_row.get("document"), "document")
    preparer = _require_nonempty_str(entry_row.get("preparer"), "preparer")
    ready = _require_bool(entry_row.get("ready"), "ready")

    raw_reasons: list[str] = []
    for reason in entry_row.get("reasons") or ():
        raw_reasons.append(_require_nonempty_str(reason, "reason"))
    for line in entry_row.get("lines") or ():
        if not isinstance(line, Mapping):
            raise PurchasingFollowupError("entry line must be a mapping.")
        line_reason = _require_nonempty_str(line.get("current_reason"), "line.current_reason")
        if line_reason != "MATCHED":
            raw_reasons.append(line_reason)
    unique_reasons = tuple(dict.fromkeys(raw_reasons))

    if ready:
        stage_code = QUEUE_STATUS_READY
        stage_label = "سلسلة المتابعة الداخلية مكتملة وجاهزة للمراجعة (دون اعتماد مالي أو ترحيل)"
    else:
        stage_code = QUEUE_STATUS_HELD
        stage_label = "سلسلة المتابعة الداخلية موقوفة بانتظار استيفاء سبب التعليق"

    lineage_summary = (
        f"سلسلة مرجعية من مصدر واحد دون إعادة إدخال: مستند الشراء المباشر ({purchase_ref}) ← "
        f"إثبات القبول ({receipt_ref}) ← مستند المتابعة ({doc_ref})."
    )

    return PurchasingFollowupDetailTrace(
        item_id=item_id,
        invoice_reference=invoice_ref,
        purchase_reference=purchase_ref,
        receipt_reference=receipt_ref,
        document_reference=doc_ref,
        preparer=preparer,
        ready=ready,
        stage_code=stage_code,
        stage_label=stage_label,
        blocking_reason_codes=unique_reasons,
        lineage_summary=lineage_summary,
    )


class InternalPurchasingFollowupChain:
    """Deterministic end-to-end synthetic tracker: direct purchase request -> follow-up queue."""

    def __init__(self, *, project_code: str, supplier: str, item_code: str, unit: str) -> None:
        self.project_code = _require_nonempty_str(project_code, "project_code")
        self.supplier = _require_nonempty_str(supplier, "supplier")
        self.item_code = _require_nonempty_str(item_code, "item_code")
        self.unit = _require_nonempty_str(unit, "unit")
        self._direct_state: dict[str, Any] = {
            "supplier": self.supplier,
            "item": self.item_code,
            "unit": self.unit,
            "proof": None,
        }
        self._queue_entries: dict[str, dict[str, Any]] = {}

    def direct_followup_card(self) -> DirectPurchaseFollowupCard:
        return build_direct_purchase_followup(self._direct_state)

    def record_direct_purchase(
        self,
        *,
        reference: str,
        quantity: Decimal | str,
        price: Decimal | str,
        recorder: str,
        recorded_at: str,
    ) -> DirectPurchaseFollowupCard:
        clean_ref = _require_nonempty_str(reference, "reference")
        qty = _require_positive_decimal(quantity, "quantity")
        unit_price = _require_positive_decimal(price, "price")
        clean_recorder = _require_nonempty_str(recorder, "recorder")
        clean_ts = _require_nonempty_str(recorded_at, "recorded_at")

        existing = self._direct_state["proof"]
        if existing is not None:
            if (
                existing["reference"] == clean_ref
                and existing["quantity"] == qty
                and existing["price"] == unit_price
                and existing["recorder"] == clean_recorder
            ):
                return self.direct_followup_card()
            raise PurchasingFollowupError("Recorded direct purchase proof is immutable.")

        self._direct_state["proof"] = {
            "reference": clean_ref,
            "quantity": qty,
            "price": unit_price,
            "recorder": clean_recorder,
            "recorded_at": clean_ts,
        }
        return self.direct_followup_card()

    def register_followup_item(
        self,
        *,
        item_id: str,
        invoice_reference: str,
        receipt_reference: str,
        document_reference: str,
        preparer: str,
        ready: bool,
        reasons: Sequence[str] = (),
        line_reason: str = "MATCHED",
    ) -> PurchasingFollowupDetailTrace:
        if self._direct_state["proof"] is None:
            raise PurchasingFollowupError(
                "Direct purchase proof must be recorded before entering the internal follow-up queue."
            )
        clean_id = _require_nonempty_str(item_id, "item_id")
        if clean_id in self._queue_entries:
            raise PurchasingFollowupError(f"Duplicate follow-up item id: {clean_id}")
        _require_bool(ready, "ready")
        if not ready and not reasons and line_reason == "MATCHED":
            raise PurchasingFollowupError("Held follow-up item must carry an explicit reason code.")

        row = {
            "id": clean_id,
            "reference": _require_nonempty_str(invoice_reference, "invoice_reference"),
            "purchase": self._direct_state["proof"]["reference"],
            "receipt": _require_nonempty_str(receipt_reference, "receipt_reference"),
            "document": _require_nonempty_str(document_reference, "document_reference"),
            "preparer": _require_nonempty_str(preparer, "preparer"),
            "ready": ready,
            "reasons": list(reasons),
            "lines": [{"current_reason": line_reason}],
        }
        trace = build_purchasing_followup_detail(row)
        self._queue_entries[clean_id] = row
        return trace

    def followup_queue_summary(self) -> PurchasingFollowupQueueSummary:
        rows = [
            {"id": row["id"], "reference": row["reference"], "ready": row["ready"]}
            for row in self._queue_entries.values()
        ]
        return build_purchasing_followup_queue(rows)

    def followup_detail(self, item_id: str) -> PurchasingFollowupDetailTrace:
        if item_id not in self._queue_entries:
            raise PurchasingFollowupError(f"Unknown follow-up item id: {item_id}")
        return build_purchasing_followup_detail(self._queue_entries[item_id])

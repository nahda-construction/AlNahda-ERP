"""Workflow for direct non-stock services, scoped to employee projects."""

import hashlib
import json
import uuid
from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Q, Sum
from django.http import Http404
from django.utils.translation import gettext_lazy as _

from apps.access_control.policies import COST_ACTION_ROLES, COST_APPROVAL_ACTIONS, Action, projects_for
from apps.projects.models import Project, WorkNode

from . import calculations
from .models import (
    AnalysisWindow,
    CostEffect,
    CostMovement,
    CostReceipt,
    CostRequest,
    PeriodAuthorization,
    ServiceScope,
)


UNALLOCATED = "unallocated"


class TransitionConflict(Exception):
    """A submitted revision or workflow transition became stale."""


class IdempotencyConflict(TransitionConflict):
    """An existing request key was used for a different command."""


class Held(Exception):
    """The evidence cannot support this operation without manual review."""


def visible_scopes(actor, project_id):
    return ServiceScope.objects.filter(
        project_id=project_id, project__in=projects_for(actor, Action.COST_VIEW),
    )


def visible_requests(actor, project_id):
    return CostRequest.objects.filter(scope__in=visible_scopes(actor, project_id))


def get_scope(actor, project_id, scope_id):
    try:
        return visible_scopes(actor, project_id).get(pk=_uuid(scope_id))
    except ServiceScope.DoesNotExist:
        raise Http404 from None


def get_request(actor, project_id, draft_id):
    try:
        return visible_requests(actor, project_id).select_related("scope").get(pk=_uuid(draft_id))
    except CostRequest.DoesNotExist:
        raise Http404 from None


def _db(command, args, casts):
    placeholders = ", ".join(f"%s::{cast}" for cast in casts.split())
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"SELECT public.{command}({placeholders})", args)
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        sqlstate = getattr(exc.__cause__, "sqlstate", None)
        if sqlstate == "42501":
            raise PermissionDenied from None
        if sqlstate in {"23505", "23514", "23P01", "40001"}:
            raise TransitionConflict(_("تعارض الطلب مع الحالة الحالية.")) from None
        if sqlstate in {"22023", "22003", "22P02"}:
            raise ValidationError(_("البيانات لا تستوفي قواعد العملية.")) from None
        raise


def _project(actor, project_id, action):
    try:
        project = projects_for(actor, action).get(pk=project_id)
    except Project.DoesNotExist:
        raise PermissionDenied from None
    if project.status != Project.Status.ACTIVE:
        raise ValidationError(_("المشروع مؤرشف ولا يقبل التعديل."))
    return project


def _lock_scope(actor, scope, action):
    roles = list(COST_ACTION_ROLES[action])
    _db("cst_lock_scope", [scope.pk, actor.pk, roles], "uuid integer text[]")
    _project(actor, scope.project_id, Action.COST_VIEW)
    _project(actor, scope.project_id, action)


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise ValidationError(_("المعرّف غير صالح.")) from None


def _text(value, *, required=True, max_length=250):
    if not isinstance(value, str) or len(value.strip()) > max_length or "\x00" in value:
        raise ValidationError(_("المرجع أو الوصف غير صالح."))
    value = value.strip()
    if required and not value:
        raise ValidationError(_("أدخل المرجع أو السبب المطلوب."))
    return value


def _decimal(value, parser, *, positive=False):
    try:
        amount = parser(value)
    except ValueError:
        raise ValidationError(_("القيمة خارج السعة أو الدقة المسموحة.")) from None
    if amount < 0 or (positive and amount == 0):
        raise ValidationError(_("القيمة خارج النطاق المسموح."))
    return format(amount, "f")


def _civil_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ValidationError(_("تاريخ الأداء غير صالح.")) from None


def _flag(value):
    if type(value) is not bool:
        raise ValidationError(_("قيمة التأكيد غير صالحة."))
    return value


def _amount(value, *, positive=False):
    return _decimal(value, calculations.parse_amount, positive=positive)


def _quantity(value, *, positive=False):
    return _decimal(value, calculations.parse_quantity, positive=positive)


def _canonical_items(values, parser, *, allow_unallocated=False):
    if not isinstance(values, dict):
        raise ValidationError(_("بيانات التوزيع غير صالحة."))
    result = {}
    for key, value in values.items():
        normalized = UNALLOCATED if allow_unallocated and key == UNALLOCATED else str(_uuid(key))
        if normalized in result:
            raise ValidationError(_("الوجهة مكررة."))
        result[normalized] = parser(value, positive=True)
    return result


def _payload(kind, supplied):
    if not isinstance(supplied, dict):
        raise ValidationError(_("بيانات الطلب غير صالحة."))
    if kind == "PROOF":
        return {
            "part_reference": _text(supplied.get("part_reference", "")),
            "begin": _quantity(supplied.get("begin")),
            "end": _quantity(supplied.get("end"), positive=True),
            "evidence_reference": _text(supplied.get("evidence_reference", ""), required=False),
            "evidence_revision": _text(supplied.get("evidence_revision", ""), required=False),
            "performance_date": _civil_date(supplied.get("performance_date")),
            "accepted": _flag(supplied.get("accepted", False)),
            "non_stock": _flag(supplied.get("non_stock", False)),
            "net": _amount(supplied.get("net")),
            "net_evidence_reference": _text(supplied.get("net_evidence_reference", ""), required=False),
        }
    canonical = {"part_id": str(_uuid(supplied.get("part_id")))}
    if kind == "INVOICE":
        predecessor = supplied.get("previous_invoice_id")
        return canonical | {
            "invoice_line_reference": _text(supplied.get("invoice_line_reference", ""), max_length=160),
            "invoice_revision": _text(supplied.get("invoice_revision", ""), max_length=160),
            "previous_invoice_id": str(_uuid(predecessor)) if predecessor else None,
            "net": _amount(supplied.get("net")),
            "coverage_evidence_reference": _text(
                supplied.get("coverage_evidence_reference", ""), required=False,
            ),
            "negative_assignments": _canonical_items(
                supplied.get("negative_assignments", {}), _amount, allow_unallocated=True,
            ),
            "negative_evidence_reference": _text(
                supplied.get("negative_evidence_reference", ""), required=False,
            ),
        }
    if kind == "ALLOCATE":
        return canonical | {
            "distribution_reference": _text(supplied.get("distribution_reference", "")),
            "amount": _amount(supplied.get("amount")),
            "weights": _canonical_items(supplied.get("weights", {}), _quantity),
        }
    if kind == "CORRECT":
        return canonical | {
            "quantity": _quantity(supplied.get("quantity"), positive=True),
            "correction_evidence_reference": _text(supplied.get("correction_evidence_reference", "")),
        }
    if kind == "REVERSE":
        return canonical | {
            "movement_id": str(_uuid(supplied.get("movement_id"))),
            "reversal_evidence_reference": _text(supplied.get("reversal_evidence_reference", "")),
        }
    raise ValidationError(_("نوع الطلب غير صالح."))


@transaction.atomic
def create_scope(actor, project_id, *, reference, agreement_revision, unit, cap, indivisible=False):
    _project(actor, project_id, Action.COST_VIEW)
    _project(actor, project_id, Action.COST_SCOPE)
    scope_id = uuid.uuid4()
    cap = _quantity(cap, positive=True)
    if _flag(indivisible) and Decimal(cap) != 1:
        raise ValidationError(_("سقف المخرج غير القابل للتقسيم يساوي وحدة واحدة."))
    _db("cst_create_scope", [
        scope_id, _uuid(project_id), actor.pk, _text(reference, max_length=160),
        _text(agreement_revision, max_length=240), _text(unit, max_length=24), cap, indivisible,
    ], "uuid uuid integer text text text numeric boolean")
    return ServiceScope.objects.get(pk=scope_id)


@transaction.atomic
def save_draft(actor, project_id, scope_id, *, kind, content, draft_id=None, expected_revision=None):
    scope = get_scope(actor, project_id, scope_id)
    _lock_scope(actor, scope, Action.COST_PREPARE)
    kind = {"PROVE": "PROOF", "SETTLE": "INVOICE"}.get(kind, kind)
    payload = _payload(kind, content)
    if kind != "PROOF":
        basis = CostEffect.objects.filter(scope=scope).filter(
            Q(pk=payload["part_id"]) | Q(proof_id=payload["part_id"]),
        ).order_by("-sequence").values_list("pk", flat=True).first()
    else:
        basis = CostEffect.objects.filter(
            scope=scope, request__kind="PROOF",
            request__payload__part_reference=payload["part_reference"],
            coverage_start=payload["begin"], coverage_end=payload["end"],
        ).values_list("pk", flat=True).first()
    if basis:
        payload["basis_effect"] = str(basis)
    if draft_id is None:
        draft_id = uuid.uuid4()
        expected_revision = 0
    else:
        existing = get_request(actor, project_id, draft_id)
        if existing.scope_id != scope.pk or existing.kind != kind:
            raise Http404
        _verify_revision(existing, expected_revision)
        if existing.created_by_id != actor.pk:
            raise PermissionDenied
        if existing.status != "DRAFT":
            raise TransitionConflict(_("لا يقبل التعديل إلا على مسودة."))
    _db("cst_save_request", [
        _uuid(draft_id), scope.pk, actor.pk, kind, expected_revision, json.dumps(payload),
    ], "uuid uuid integer text integer jsonb")
    return get_request(actor, project_id, draft_id)


def _verify_revision(draft, expected_revision):
    if type(expected_revision) is not int or expected_revision != draft.revision:
        raise TransitionConflict(_("نسخة الطلب الحالية تختلف عن النسخة المعروضة."))


def _transition(draft, actor, status, reason="", key=None, fingerprint=None):
    _db("cst_transition", [
        draft.pk, actor.pk, draft.revision, status, reason, key, fingerprint,
    ], "uuid integer integer text text uuid text")
    return CostRequest.objects.get(pk=draft.pk)


def _prepare_transition(actor, project_id, draft_id, expected_revision, source, target, reason=""):
    initial = get_request(actor, project_id, draft_id)
    _lock_scope(actor, initial.scope, Action.COST_PREPARE)
    draft = get_request(actor, project_id, draft_id)
    _verify_revision(draft, expected_revision)
    if draft.created_by_id != actor.pk:
        raise PermissionDenied
    if draft.status != source:
        raise TransitionConflict(_("حالة الطلب لا تسمح بالإجراء."))
    return _transition(draft, actor, target, reason)


@transaction.atomic
def submit(actor, project_id, draft_id, *, expected_revision):
    return _prepare_transition(
        actor, project_id, draft_id, expected_revision, "DRAFT", "SUBMITTED",
    )


@transaction.atomic
def return_for_edit(actor, project_id, draft_id, *, expected_revision, reason):
    return _prepare_transition(
        actor, project_id, draft_id, expected_revision, "SUBMITTED", "DRAFT", _text(reason),
    )


@transaction.atomic
def authorize_alternate_period(actor, project_id, draft_id, *, expected_revision, period_id, reason):
    initial = get_request(actor, project_id, draft_id)
    _lock_scope(actor, initial.scope, Action.COST_PERIOD)
    draft = get_request(actor, project_id, draft_id)
    _verify_revision(draft, expected_revision)
    if draft.status not in {"SUBMITTED", "HELD"}:
        raise TransitionConflict(_("لا يصرح بفترة بديلة لهذه الحالة."))
    _db("cst_grant_period", [
        draft.pk, actor.pk, draft.revision, _uuid(period_id), _text(reason),
    ], "uuid integer integer uuid text")
    return draft


def _unit_decimal(value, scale):
    whole, fraction = divmod(abs(value), 10**scale)
    sign = "-" if value < 0 else ""
    return f"{sign}{whole}.{fraction:0{scale}d}"


def _posted_period(draft, performance, *, has_original):
    project_id = draft.scope.project_id
    windows = AnalysisWindow.objects.filter(project_id=project_id)
    matches = list(windows.filter(starts_on__lte=performance, ends_on__gt=performance)[:2])
    if len(matches) != 1:
        raise Held(_("تاريخ الأداء لا يطابق نافذة تحليلية واحدة."))
    period = matches[0]
    if _window_closed(period):
        authorization = PeriodAuthorization.objects.filter(
            request=draft, revision=draft.revision,
        ).select_related("window").first()
        if not authorization or _window_closed(authorization.window):
            if has_original:
                raise Held(_("التسوية تحتاج تصريحًا بفترة تحليلية بديلة مفتوحة."))
            raise Held(_("الإثبات المتأخر يحتاج تصريحًا بفترة تحليلية بديلة مفتوحة."))
        return authorization.window, "SETTLEMENT" if has_original else "LATE"
    return period, "SETTLEMENT" if has_original else "ORIGINAL"


def _window_closed(window):
    return window.closed or bool(getattr(window, "reportsnapshot", None))


def _make_body(
    draft, *, performance, quantity, amount, movements, snapshot, original=None,
    coverage_start=None, coverage_end=None, invoice_series="", invoice_revision="",
):
    period, classification = _posted_period(draft, performance, has_original=original is not None)
    if sum(movements.values()) != amount:
        raise ValidationError(_("مجموع أثر الوجهات يختلف عن أثر المصدر."))
    return {
        "window": str(period.pk),
        "original": str(original.pk) if original else None,
        "invoice_series": invoice_series,
        "invoice_revision": invoice_revision,
        "coverage_start": coverage_start,
        "coverage_end": coverage_end,
        "quantity": _unit_decimal(quantity, 4),
        "amount": _unit_decimal(amount, 2),
        "performance_date": performance,
        "classification": classification,
        "snapshot": snapshot,
        "movements": [
            {
                "destination": None if destination == UNALLOCATED else destination,
                "amount": _unit_decimal(delta, 2),
            }
            for destination, delta in sorted(movements.items())
            if delta
        ],
    }


def _prove(draft):
    payload = draft.payload
    if not all(payload[key] for key in (
        "accepted", "non_stock", "evidence_reference", "evidence_revision", "net_evidence_reference",
    )):
        raise Held(_("يلزم دليل الإنجاز والقبول ودليل صافي خدمة مباشرة غير مخزنية."))
    start, end = map(calculations.quantity_to_units, (payload["begin"], payload["end"]))
    ceiling = calculations.quantity_to_units(draft.scope.ceiling)
    if start >= end or end > ceiling:
        raise Held(_("حدود الجزء خارج السقف المثبت لنطاق الخدمة."))
    if draft.scope.indivisible and (start, end) != (0, 10_000):
        raise Held(_("يُثبّت المخرج غير القابل للتقسيم مرة واحدة وبكمية واحدة."))
    if CostEffect.objects.filter(scope=draft.scope, request__kind="PROOF").filter(
        Q(request__payload__part_reference=payload["part_reference"])
        | Q(coverage_start__lt=payload["end"], coverage_end__gt=payload["begin"]),
    ).exists():
        raise Held(_("الجزء مثبت سابقًا أو يتداخل مع تغطية مثبتة."))
    net = calculations.amount_to_cents(payload["net"])
    return _make_body(
        draft, performance=payload["performance_date"], quantity=end - start, amount=net,
        movements={UNALLOCATED: net},
        snapshot={"unit": draft.scope.unit, "agreement_evidence": draft.scope.agreement_evidence},
        coverage_start=payload["begin"], coverage_end=payload["end"],
    )


def _part_history(draft):
    part_id = draft.payload["part_id"]
    effects = list(CostEffect.objects.filter(scope=draft.scope).filter(
        Q(pk=part_id, request__kind="PROOF") | Q(proof_id=part_id),
    ).select_related("request", "scope").order_by("sequence"))
    if not effects:
        raise Held(_("لا يوجد أثر أصلي مثبت للتغطية المطلوبة في نطاق الخدمة."))
    return effects[0], effects


def _active_corrections(effects):
    reversed_ids = {
        effect.original_id for effect in effects if effect.request.kind == "REVERSE"
    }
    return [
        effect for effect in effects
        if effect.request.kind == "CORRECT" and effect.pk not in reversed_ids
    ]


def _balances(effects):
    rows = CostMovement.objects.filter(effect__in=effects).values("destination_id").annotate(
        total=Sum("amount"),
    )
    return {
        str(row["destination_id"]) if row["destination_id"] else UNALLOCATED:
        calculations.amount_to_cents(row["total"])
        for row in rows
    }


def _supported_balances(balances, changes):
    return all(balances.get(key, 0) + value >= 0 for key, value in changes.items())


def _contemporary_dependency(draft, effects, kinds, *, statuses=("HELD",)):
    active_basis = str(effects[-1].pk)
    return CostRequest.objects.filter(
        scope=draft.scope, kind__in=kinds, status__in=statuses,
        payload__part_id=draft.payload["part_id"], payload__basis_effect=active_basis,
    ).exclude(pk=draft.pk).exists()


def _invoice(draft, proof, effects):
    data = draft.payload
    if not data["coverage_evidence_reference"]:
        raise Held(_("تعذّر إثبات مطابقة سطر الفاتورة لحصة مستقلة."))
    if any(effect.request.kind == "CORRECT" for effect in effects):
        raise Held(_("تغطية الفاتورة تمس حصة سبق تصحيح كميتها."))
    if _contemporary_dependency(draft, effects, ("CORRECT", "REVERSE")):
        raise Held(_("هناك قرار معلق مرتبط بإصدار الحصة نفسها."))
    invoices = [effect for effect in effects if effect.request.kind == "INVOICE"]
    series = data["invoice_line_reference"]
    revision = data["invoice_revision"]
    if any(effect.invoice_series != series for effect in invoices):
        raise Held(_("توجد سلسلة فاتورة أخرى مثبتة على نفس التغطية."))
    if any(effect.invoice_revision == revision for effect in invoices):
        raise Held(_("إصدار الفاتورة مثبت لهذه التغطية بالفعل."))
    previous = invoices[-1] if invoices else proof
    predecessor = str(previous.pk) if invoices else None
    if data["previous_invoice_id"] != predecessor:
        raise Held(_("يلزم ربط تعديل الفاتورة بآخر تخصيص مثبت صراحة."))
    previous_net = (
        calculations.amount_to_cents(previous.snapshot["invoice_net"])
        if invoices else calculations.amount_to_cents(proof.amount)
    )
    net = calculations.amount_to_cents(data["net"])
    adjustment = net - previous_net
    supplement = _unallocated_invoice_supplement(previous, effects) if invoices else 0
    if adjustment < 0:
        movements = {
            key: -calculations.amount_to_cents(value)
            for key, value in data["negative_assignments"].items()
        }
        if (
            not data["negative_evidence_reference"]
            or sum(movements.values()) != adjustment
            or not _supported_balances(_balances(effects), movements)
        ):
            raise Held(_("لا يوجد إسناد مؤيد بقيمة الخصم الكاملة ضمن أرصدة الحصة."))
        if invoices and previous_net > calculations.amount_to_cents(proof.amount):
            if set(movements) != {UNALLOCATED} or -adjustment > supplement:
                raise Held(_("تعذّر تتبع الزيادة السابقة إلى مستقرها المؤيد."))
    else:
        if data["negative_assignments"]:
            raise Held(_("إسناد الخصم لا يطابق فرق الفاتورة."))
        movements = {UNALLOCATED: adjustment}
    snapshot = {
        "invoice_net": data["net"],
        "unallocated_supplement": _unit_decimal(max(0, supplement + adjustment), 2),
    }
    return adjustment, movements, snapshot, previous


def _unallocated_invoice_supplement(invoice, effects):
    supplement = calculations.amount_to_cents(invoice.snapshot["unallocated_supplement"])
    withdrawals = CostMovement.objects.filter(
        effect__in=effects[effects.index(invoice) + 1:], destination__isnull=True, amount__lt=0,
    ).values_list("amount", flat=True)
    return max(0, supplement + sum(calculations.amount_to_cents(value) for value in withdrawals))


def eligible_work_nodes(project_id):
    return WorkNode.objects.filter(
        project_id=project_id, status=Project.Status.ACTIVE,
        node_type__in=(WorkNode.NodeType.ITEM, WorkNode.NodeType.ACTIVITY_1, WorkNode.NodeType.ACTIVITY_2),
        children__isnull=True,
    )


def _allocation(draft, proof, effects):
    if _active_corrections(effects):
        raise Held(_("التوزيع يتداخل مع تصحيح كمي نشط."))
    balances = _balances(effects)
    assignable = calculations.amount_to_cents(draft.payload["amount"])
    weights = {
        key: calculations.quantity_to_units(value)
        for key, value in draft.payload["weights"].items()
    }
    valid_nodes = eligible_work_nodes(draft.scope.project_id).filter(pk__in=weights)
    if {str(key) for key in valid_nodes.values_list("pk", flat=True)} != set(weights):
        raise ValidationError(_("كل وجهة يجب أن تكون ورقة تنفيذ مؤهلة في المشروع."))
    total = sum(balances.values())
    if assignable > total or (assignable and not weights):
        raise Held(_("التخصيص يتجاوز الصافي المتاح أو يفتقر إلى أوزان مؤيدة."))
    target = calculations.allocate_cents(assignable, weights)
    target[UNALLOCATED] = total - assignable
    movements = {
        key: target.get(key, 0) - balances.get(key, 0)
        for key in target.keys() | balances.keys()
    }
    return movements, proof


def _correct(draft, proof, effects):
    if proof.scope.indivisible:
        raise Held(_("لا يُطبّق تصحيح كمي على مخرج غير قابل للتقسيم."))
    if any(effect.request.kind == "INVOICE" for effect in effects):
        raise Held(_("الحصة لها تسوية فاتورة معتمدة."))
    if _contemporary_dependency(draft, effects, ("INVOICE", "ALLOCATE")):
        raise Held(_("هناك تسوية أو توزيع معلق لإصدار الحصة نفسها."))
    first = next((effect for effect in effects if effect.request.kind == "CORRECT"), None)
    if first is None:
        historical = dict(_balances(effects))
    else:
        historical = first.snapshot["historical_balances"]
        later_allocations = [
            effect for effect in effects[effects.index(first) + 1:]
            if effect.request.kind == "ALLOCATE"
        ]
        if CostMovement.objects.filter(effect__in=later_allocations).exists():
            raise Held(_("تغيرت وجهات اللقطة التاريخية بعد عكس تصحيحات الحصة."))

    quantity = calculations.quantity_to_units(draft.payload["quantity"])
    original_qty = calculations.quantity_to_units(proof.quantity)
    original_cents = calculations.amount_to_cents(proof.amount)
    old_qty = -sum(calculations.quantity_to_units(item.quantity) for item in _active_corrections(effects))
    new_qty = old_qty + quantity
    if new_qty > original_qty or sum(historical.values()) != original_cents:
        raise Held(_("كمية التصحيح أو لقطة توزيع الحصة لا تطابق الأصل."))
    old = calculations.correction_value_cents(original_cents, old_qty, original_qty)
    new = calculations.correction_value_cents(original_cents, new_qty, original_qty)
    old_vector = calculations.correction_vector_cents(historical, old)
    new_vector = calculations.correction_vector_cents(historical, new)
    movements = {key: old_vector[key] - new_vector[key] for key in historical}
    if not _supported_balances(_balances(effects), movements):
        raise Held(_("أرصدة الحصة لا تطابق أثر التصحيح التاريخي."))
    allocation = next(
        (effect for effect in reversed(effects) if effect.request.kind == "ALLOCATE"), None,
    )
    snapshot = {
        "historical_balances": historical,
        "historical_value": _unit_decimal(original_cents, 2),
        "historical_quantity": _unit_decimal(original_qty, 4),
        "historical_allocation_id": (
            first.snapshot["historical_allocation_id"] if first is not None
            else str(allocation.pk) if allocation is not None else None
        ),
        "unit": proof.snapshot["unit"],
    }
    return -quantity, old - new, movements, snapshot, proof


def _reverse(draft, effects):
    corrections = _active_corrections(effects)
    if not corrections or str(corrections[-1].pk) != draft.payload["movement_id"]:
        raise Held(_("لا يمكن عكس سوى أحدث تصحيح نشط للحصة."))
    target = corrections[-1]
    if any(
        effect.request.kind in {"INVOICE", "ALLOCATE"}
        for effect in effects[effects.index(target) + 1:]
    ) or _contemporary_dependency(
        draft, effects, ("INVOICE", "ALLOCATE", "CORRECT"), statuses=("SUBMITTED", "HELD"),
    ):
        raise Held(_("هناك أثر تابع أو طلب معلق يعتمد على التصحيح."))
    movements = {key: -value for key, value in _balances([target]).items()}
    return (
        -calculations.quantity_to_units(target.quantity),
        -calculations.amount_to_cents(target.amount),
        movements,
        target,
    )


def _effect_body(draft):
    if draft.kind == "PROOF":
        return _prove(draft)
    proof, effects = _part_history(draft)
    performance = proof.performance_date.isoformat()
    base_snapshot = {"part_id": str(proof.pk), "basis_effect": str(effects[-1].pk)}
    body_options = {
        "performance": performance,
        "quantity": 0,
        "amount": 0,
        "snapshot": base_snapshot,
    }
    if draft.kind == "INVOICE":
        amount, moves, invoice_snapshot, original = _invoice(draft, proof, effects)
        body_options.update(
            amount=amount, movements=moves, original=original,
            snapshot=base_snapshot | invoice_snapshot,
            invoice_series=draft.payload["invoice_line_reference"],
            invoice_revision=draft.payload["invoice_revision"],
        )
    elif draft.kind == "ALLOCATE":
        moves, original = _allocation(draft, proof, effects)
        body_options.update(movements=moves, original=original)
    elif draft.kind == "CORRECT":
        quantity, amount, moves, historical_snapshot, original = _correct(draft, proof, effects)
        body_options.update(
            quantity=quantity, amount=amount, movements=moves, original=original,
            snapshot=base_snapshot | historical_snapshot,
        )
    else:
        quantity, amount, moves, original = _reverse(draft, effects)
        body_options.update(quantity=quantity, amount=amount, movements=moves, original=original)
    return _make_body(draft, **body_options)


def _fingerprint(draft, revision, decision, reason):
    command = [str(draft.pk), revision, decision, reason]
    return hashlib.sha256(
        json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode(),
    ).hexdigest()


@transaction.atomic
def decide(actor, project_id, draft_id, *, expected_revision, request_key, decision="APPROVE", reason=""):
    draft = get_request(actor, project_id, draft_id)
    if decision == "APPROVE":
        action = COST_APPROVAL_ACTIONS[draft.kind]
    elif decision in {"REJECT", "CANCEL"}:
        action = Action.COST_REJECT
    else:
        raise ValidationError(_("قرار الاعتماد غير صالح."))
    _lock_scope(actor, draft.scope, action)
    draft = get_request(actor, project_id, draft_id)
    if draft.created_by_id == actor.pk:
        raise PermissionDenied(_("لا يجوز اعتماد أو رفض الأثر الذي أعددته."))
    key = _uuid(request_key)
    reason = _text(reason, required=decision != "APPROVE")
    fingerprint = _fingerprint(draft, expected_revision, decision, reason)
    receipt = CostReceipt.objects.filter(scope=draft.scope, actor_id=actor.pk, key=key).first()
    if receipt is not None:
        if receipt.fingerprint != fingerprint:
            raise IdempotencyConflict(_("المفتاح نفسه مرتبط بطلب مختلف."))
        return receipt.request

    _verify_revision(draft, expected_revision)
    if decision != "APPROVE":
        if draft.status not in {"SUBMITTED", "HELD"}:
            raise TransitionConflict(_("حالة الطلب لا تسمح بالرفض أو الإلغاء."))
        return _transition(
            draft, actor, {"REJECT": "REJECTED", "CANCEL": "CANCELLED"}[decision],
            reason, key, fingerprint,
        )
    if draft.status not in {"SUBMITTED", "HELD"}:
        raise TransitionConflict(_("النسخة ليست مثبتة للاعتماد."))
    _db("cst_lock_request_windows", [draft.pk, actor.pk], "uuid integer")
    if draft.status == "HELD" and not PeriodAuthorization.objects.filter(
        request=draft, revision=draft.revision,
    ).exists():
        raise TransitionConflict(_("يلزم حسم الطلب المعلق قبل إعادة الاعتماد."))
    try:
        body = _effect_body(draft)
    except Held as hold:
        if draft.status == "HELD":
            raise TransitionConflict(str(hold)) from None
        return _transition(draft, actor, "HELD", str(hold), key, fingerprint)
    _db("cst_post", [
        draft.pk, actor.pk, draft.revision, key, fingerprint, json.dumps(body),
    ], "uuid integer integer uuid text jsonb")
    return CostRequest.objects.get(pk=draft.pk)

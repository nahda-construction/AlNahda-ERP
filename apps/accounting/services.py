"""Scoped preparation and review for the approved synthetic accrual sample."""

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.http import Http404

from apps.access_control.policies import Action, can_access_accounting_scope, projects_for
from apps.projects.models import Party, Project

from .draft_models import JournalDraft, JournalLine, JournalRevision


MAX_LINE_AMOUNT = Decimal("1000000000000.00")
MAX_SIDE_TOTAL = Decimal("100000000000000.00")
MAX_LINES = 1000


class TransitionConflict(ValidationError):
    """The requested accounting draft or revision has moved on."""


def _identifier(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        raise ValidationError("المعرّف غير صالح.") from None


def _date(value):
    try:
        if type(value) is date:
            return value.isoformat()
        if isinstance(value, str):
            return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    raise ValidationError("تاريخ القيد أو المستند غير صالح.")


def _text(value, max_length, *, required=True):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError("المرجع أو المبرر غير صالح.")
    stripped = value.strip()
    if len(stripped) > max_length or (required and not stripped):
        raise ValidationError("راجع المرجع والمبرر والطول المسموح.")
    return stripped


def parse_amount(value):
    """Reject excess scale before the database's numeric column can round it."""
    if type(value) not in (str, Decimal, int):
        raise ValidationError("أدخل مبلغًا عشريًا دقيقًا.")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValidationError("أدخل مبلغًا عشريًا دقيقًا.") from None
    if not amount.is_finite() or amount.as_tuple().exponent < -2 or not (
        Decimal("0.01") <= amount <= MAX_LINE_AMOUNT
    ):
        raise ValidationError("المبلغ خارج السعة أو يتجاوز منزلتين عشريتين.")
    return amount.quantize(Decimal("0.01"))


def _line_payload(line):
    if not isinstance(line, dict) or line.get("side") not in JournalLine.Side.values:
        raise ValidationError("حدد طرفًا واحدًا للسطر.")
    if line.get("currency", "EGP") != "EGP":
        raise ValidationError("عملة هذه العينة هي الجنيه المصري.")
    payload = {
        "account_id": str(_identifier(line.get("account_id"))),
        "side": line["side"],
        "currency": "EGP",
        "amount": format(parse_amount(line.get("amount")), "f"),
        "cost_element": _text(line.get("cost_element", ""), 40, required=False),
        "payable_reference": _text(line.get("payable_reference", ""), 160, required=False),
    }
    for field in ("project_id", "center_id", "work_node_id", "vendor_id"):
        value = line.get(field)
        payload[field] = str(_identifier(value)) if value else None
    return payload


def _positive_revision(value):
    if type(value) is not int or value < 1:
        raise ValidationError("رقم المراجعة غير صالح.")
    return value


def _exec(command, args, types):
    sql = f"SELECT public.{command}({', '.join(f'%s::{kind}' for kind in types.split())})"
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()[0]
    except DatabaseError as exc:
        state = getattr(exc.__cause__, "sqlstate", None)
        if state == "42501":
            raise PermissionDenied from None
        if state in {"23505", "40001"}:
            raise TransitionConflict("هذه الهوية مثبتة أو تغيّرت نسخة القيد.") from None
        if state in {"22023", "22001", "22003", "22007", "22008", "22P02", "23503", "23514"}:
            raise ValidationError("راجع الأبعاد والمبلغ والفترة وإثبات الذمة.") from None
        raise


def _require_scope(actor, company_id, project_id, operation):
    if not can_access_accounting_scope(actor, Action.ACC_VIEW, project_id) or not can_access_accounting_scope(
        actor, operation, project_id,
    ):
        raise PermissionDenied
    if not Party.objects.filter(pk=company_id, identity_kind=Party.Kind.COMPANY, active=True).exists():
        raise PermissionDenied
    if project_id and not Project.objects.filter(pk=project_id, status=Project.Status.ACTIVE).exists():
        raise PermissionDenied


def journals_for(actor):
    accessible = Q(project__in=projects_for(actor, Action.ACC_VIEW))
    if can_access_accounting_scope(actor, Action.ACC_VIEW, None):
        accessible |= Q(project__isnull=True)
    return JournalDraft.objects.filter(
        accessible, company__identity_kind=Party.Kind.COMPANY, company__active=True,
    )


def journal_for(actor, journal_id):
    try:
        return journals_for(actor).select_related("company", "project", "created_by").get(pk=_identifier(journal_id))
    except JournalDraft.DoesNotExist:
        raise Http404 from None


def _read_current(actor, journal_id, expected_revision, operation):
    journal = journal_for(actor, journal_id)
    _require_scope(actor, journal.company_id, journal.project_id, operation)
    if journal.revision != _positive_revision(expected_revision):
        raise TransitionConflict("تغيّرت نسخة القيد.")
    return journal


def _balance(journal):
    revision = JournalRevision.objects.get(journal=journal, number=journal.revision)
    totals = dict.fromkeys(JournalLine.Side.values, Decimal(0))
    lines = list(revision.lines.values_list("side", "amount"))
    for side, amount in lines:
        totals[side] += amount
    debit = totals[JournalLine.Side.DEBIT]
    credit = totals[JournalLine.Side.CREDIT]
    if not 2 <= len(lines) <= MAX_LINES or debit != credit or not Decimal(0) < debit <= MAX_SIDE_TOTAL:
        raise ValidationError("يجب أن يتوازن القيد ضمن السعة الاصطناعية ويلزم طرفان على الأقل.")


@transaction.atomic
def prepare(
    actor, *, company_id, project_id, voucher_reference, document_date, entry_date, service_date,
    accepted_on, evidence_reference, recognition_reason, rule_version, supplier_id, payable_reference,
    lines, draft_id=None, expected_revision=None, supplier_invoice_approval_id=None,
):
    company_id = _identifier(company_id)
    project_id = _identifier(project_id) if project_id else None
    _require_scope(actor, company_id, project_id, Action.ACC_PREPARE)
    if draft_id is None:
        draft_id = uuid4()
        expected_number = 0
    else:
        draft_id = _identifier(draft_id)
        expected_number = _positive_revision(expected_revision)
    if not isinstance(lines, (tuple, list)) or not 1 <= len(lines) <= MAX_LINES:
        raise ValidationError("أدخل من سطر واحد إلى ألف سطر للمسودة.")
    header = {
        "document_date": _date(document_date),
        "entry_date": _date(entry_date),
        "service_date": _date(service_date),
        "accepted_on": _date(accepted_on),
        "supplier_id": str(_identifier(supplier_id)),
        "payable_reference": _text(payable_reference, 160),
        "evidence_reference": _text(evidence_reference, 160),
        "recognition_reason": _text(recognition_reason, 500),
        "rule_version": _text(rule_version, 40),
    }
    if supplier_invoice_approval_id is not None:
        header["supplier_invoice_approval_id"] = str(_identifier(supplier_invoice_approval_id))
    _exec(
        "acc_prepare",
        [draft_id, company_id, project_id, actor.pk, expected_number, _text(voucher_reference, 160),
         json.dumps(header), json.dumps([_line_payload(line) for line in lines])],
        "uuid uuid uuid integer integer text jsonb jsonb",
    )
    return journal_for(actor, draft_id)


@transaction.atomic
def submit(actor, journal_id, *, expected_revision):
    journal = _read_current(actor, journal_id, expected_revision, Action.ACC_PREPARE)
    if journal.created_by_id != actor.pk:
        raise PermissionDenied
    _balance(journal)
    _exec("acc_submit", [journal.pk, actor.pk, expected_revision], "uuid integer integer")
    return journal_for(actor, journal.pk)


@transaction.atomic
def review(actor, journal_id, *, expected_revision, approve, reason=""):
    journal = _read_current(actor, journal_id, expected_revision, Action.ACC_REVIEW)
    if journal.created_by_id == actor.pk:
        raise PermissionDenied
    if type(approve) is not bool:
        raise ValidationError("حدد قرار المراجعة.")
    reason = _text(reason, 500, required=not approve)
    if approve:
        _balance(journal)
    _exec("acc_review", [journal.pk, actor.pk, expected_revision, approve, reason], "uuid integer integer boolean text")
    return journal_for(actor, journal.pk)


@transaction.atomic
def withdraw(actor, journal_id, *, expected_revision, reason):
    journal = _read_current(actor, journal_id, expected_revision, Action.ACC_PREPARE)
    if journal.created_by_id != actor.pk:
        raise PermissionDenied
    _exec("acc_withdraw", [journal.pk, actor.pk, expected_revision, _text(reason, 500)], "uuid integer integer text")
    return journal_for(actor, journal.pk)


def _posting_command(function, actor, journal_id, expected_revision, request_key):
    from .ledger_models import PostingReceipt

    journal = _read_current(actor, journal_id, expected_revision, Action.ACC_POST)
    if journal.created_by_id == actor.pk:
        raise PermissionDenied
    receipt_id = _exec(function, [
        journal.pk, actor.pk, _positive_revision(expected_revision), _identifier(request_key),
    ], "uuid integer integer uuid")
    return PostingReceipt.objects.select_related("posting").get(pk=receipt_id)


@transaction.atomic
def bind_service_witness(actor, journal_id, *, expected_revision, candidate_id, source_fingerprint):
    """Attest one registered service candidate against this exact approved revision."""
    journal = _read_current(actor, journal_id, expected_revision, Action.ACC_REVIEW)
    return _exec("acc_bind_service_witness", [
        _identifier(candidate_id), _text(source_fingerprint, 64), journal.pk,
        actor.pk, _positive_revision(expected_revision),
    ], "uuid text uuid integer integer")


@transaction.atomic
def post(actor, journal_id, *, expected_revision, request_key):
    return _posting_command("acc_post", actor, journal_id, expected_revision, request_key)


@transaction.atomic
def approve_and_post(actor, journal_id, *, expected_revision, request_key):
    return _posting_command("acc_approve_and_post", actor, journal_id, expected_revision, request_key)


@transaction.atomic
def receipt_for(actor, receipt_id):
    from .ledger_models import PostingReceipt

    if not actor.is_authenticated:
        raise PermissionDenied
    authorized = _exec("acc_receipt", [_identifier(receipt_id), actor.pk], "uuid integer")
    return PostingReceipt.objects.select_related("posting__journal").get(pk=authorized)


def reversal_receipt_for(actor, original_receipt):
    """Resolve the posted reversal of an already authorized receipt."""
    from .ledger_models import PostingReceipt

    journal = original_receipt.posting.journal
    receipt_id = PostingReceipt.objects.filter(
        posting__reversal_of_id=original_receipt.posting_id,
        posting__journal__company_id=journal.company_id,
        posting__journal__project_id=journal.project_id,
    ).values_list("pk", flat=True).first()
    if receipt_id is not None:
        try:
            return receipt_for(actor, receipt_id)
        except PermissionDenied:
            return None
    return None


@transaction.atomic
def prepare_reversal(actor, posting_id, *, entry_date, reason, voucher_reference):
    if not actor.is_authenticated:
        raise PermissionDenied
    journal_id = _exec("acc_prepare_reversal", [
        _identifier(posting_id), actor.pk, _date(entry_date), _text(reason, 500), _text(voucher_reference, 160),
    ], "uuid integer date text text")
    return journal_for(actor, journal_id)

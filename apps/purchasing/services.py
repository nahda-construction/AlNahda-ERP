import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from .models import MatchDecision


@dataclass(frozen=True)
class LineMatch:
    invoice_line_id: UUID
    reason: str
    actor_id: int
    checked_at: datetime

    @property
    def reason_label(self):
        return MatchDecision.Reason(self.reason).label


@transaction.atomic
def match_invoice(actor, invoice_id):
    """Match immutable synthetic evidence without approving a supplier invoice."""
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    try:
        identity = UUID(str(invoice_id))
    except (AttributeError, TypeError, ValueError):
        raise ValidationError("Invalid supplier invoice identity.") from None

    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT * FROM public.purch_match_invoice(%s, %s)", [identity, actor.pk])
            return [LineMatch(*row) for row in cursor.fetchall()]
    except DatabaseError as error:
        state = getattr(error.__cause__, "sqlstate", None)
        if state == "42501":
            raise PermissionDenied from None
        if state == "22023":
            raise ValidationError("Supplier invoice evidence is incomplete.") from None
        raise

@transaction.atomic
def invoice_readiness(actor, invoice_id, *, expected_fingerprint=None):
    """Evaluate current evidence and line outcomes without approving an invoice."""
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    try:
        identity = UUID(str(invoice_id))
    except (AttributeError, TypeError, ValueError):
        raise ValidationError("Invalid supplier invoice identity.") from None
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.purch_invoice_readiness(%s, %s, %s)::text",
                [identity, actor.pk, expected_fingerprint],
            )
            return json.loads(cursor.fetchone()[0], parse_float=Decimal)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) == "42501":
            raise PermissionDenied from None
        raise

@transaction.atomic
def approve_invoice(actor, invoice_id, *, readiness_fingerprint=None):
    """Record a manager decision against the exact displayed readiness version."""
    if not isinstance(readiness_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", readiness_fingerprint):
        raise ValidationError("An exact readiness fingerprint is required.")
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    try:
        identity = UUID(str(invoice_id))
    except (AttributeError, TypeError, ValueError):
        raise ValidationError("Invalid supplier invoice identity.") from None
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.purch_approve_invoice(%s, %s, %s)::text",
                [identity, actor.pk, readiness_fingerprint],
            )
            return json.loads(cursor.fetchone()[0], parse_float=Decimal)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) == "42501":
            raise PermissionDenied from None
        raise


@transaction.atomic
def prepare_invoice_payable(actor, invoice_id):
    """Expose current invoice and finance blockers using the existing project scope."""
    if not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT public.purch_prepare_atomic_payable(%s,%s)::text", [UUID(str(invoice_id)), actor.pk])
            return json.loads(cursor.fetchone()[0], parse_float=Decimal)
    except (TypeError, ValueError, AttributeError):
        raise ValidationError("Invalid supplier invoice identity.") from None
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) == "42501":
            raise PermissionDenied from None
        raise

from dataclasses import dataclass
from datetime import datetime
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

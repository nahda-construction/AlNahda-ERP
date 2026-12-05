from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from .models import MatchDecision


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
            cursor.execute("SELECT public.purch_match_invoice(%s, %s)", [identity, actor.pk])
    except DatabaseError as error:
        state = getattr(error.__cause__, "sqlstate", None)
        if state == "42501":
            raise PermissionDenied from None
        if state == "22023":
            raise ValidationError("Supplier invoice evidence is incomplete.") from None
        raise
    return list(MatchDecision.objects.filter(invoice_line__invoice_id=identity).order_by("invoice_line__number"))

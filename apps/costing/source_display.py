"""Read-only trace of a follow-on request's existing approved costing source."""
from uuid import UUID

from . import calculations
from .models import CostEffect, CostRequest


def approved_parts(scope):
    return CostEffect.objects.filter(
        scope=scope, request__scope=scope,
        request__kind=CostRequest.Kind.PROOF, request__status=CostRequest.Status.APPROVED,
    ).select_related("request")


def _identity(value):
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def linked_source(entry):
    """Resolve exact stored IDs within the already-authorized request's scope."""
    if entry.kind == CostRequest.Kind.PROOF:
        return None
    part_id = _identity(entry.payload.get("part_id"))
    proof = approved_parts(entry.scope).filter(pk=part_id).first() if part_id else None
    if proof is None:
        return {"unavailable": True}

    source = {
        "proof": proof,
        "unit": proof.snapshot.get("unit"),
        "part_reference": proof.request.payload.get("part_reference"),
        "proof_reference": proof.request.payload.get("evidence_reference"),
        "proof_revision": proof.request.payload.get("evidence_revision"),
        "net_reference": proof.request.payload.get("net_evidence_reference"),
    }
    if entry.kind != CostRequest.Kind.INVOICE:
        return source

    # The stored series is whitespace-trimmed, case-sensitive canonical text,
    # as in services._payload(). Do not normalize a malformed stored claim into
    # a match or substitute a different, newer approved invoice.
    series = entry.payload.get("invoice_line_reference")
    if not isinstance(series, str) or not 1 <= len(series) <= 160 or series != series.strip() or "\x00" in series:
        return source | {"comparison_unavailable": True}
    predecessor = entry.payload.get("previous_invoice_id")
    previous_net = proof.amount
    previous = None
    if predecessor is not None:
        predecessor_id = _identity(predecessor)
        previous = CostEffect.objects.filter(
            pk=predecessor_id, scope=entry.scope, request__scope=entry.scope, proof=proof,
            invoice_series=series, request__kind=CostRequest.Kind.INVOICE,
            request__status=CostRequest.Status.APPROVED,
        ).exclude(request_id=entry.pk).first() if predecessor_id else None
        if previous is None:
            return source | {"comparison_unavailable": True}
        previous_net = previous.snapshot.get("invoice_net")
    try:
        current = calculations.parse_amount(entry.payload.get("net"))
        reference = calculations.parse_amount(previous_net)
    except ValueError:
        return source | {"comparison_unavailable": True}
    return source | {"comparison": {
        "previous": previous,
        "reference": format(reference, ".2f"),
        "entered": format(current, ".2f"),
        "difference": format(current - reference, ".2f"),
    }}

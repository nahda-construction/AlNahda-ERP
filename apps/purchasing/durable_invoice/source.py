"""The same versioned A rows feed the inspection and the invoice screens."""
from decimal import Decimal, InvalidOperation
from typing import TypedDict
from uuid import UUID

from django.http import Http404


class ReceiptRow(TypedDict):
    receipt: str
    row: str
    version: str | None
    digest: str | None
    accepted: str
    received: str
    pending: str
    rejected: str
    used: str


class Line(TypedDict):
    line: str
    code: str
    unit: str
    price: str
    available: str | None
    receipts: list[ReceiptRow]


class Facts(TypedDict):
    project: str
    purchase: str
    supplier: str
    authority: str | None
    eligible: bool
    blocker: str
    rows: list[Line]


def validate_facts(facts: Facts) -> Facts:
    try:
        for field in ("project", "purchase", "supplier"):
            UUID(facts[field])
        if not facts["rows"] or len({r["line"] for r in facts["rows"]}) != len(facts["rows"]):
            raise Http404
        if facts["eligible"]:
            UUID(facts["authority"])
            if not any(Decimal(row["available"]) > 0 for row in facts["rows"]):
                raise Http404
            for row in facts["rows"]:
                UUID(row["line"])
                if not row["receipts"] or Decimal(row["available"]) < 0:
                    raise Http404
                for source in row["receipts"]:
                    UUID(source["version"])
                    if not source["digest"] or Decimal(source["accepted"]) <= 0:
                        raise Http404
        return facts
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
        raise Http404 from None

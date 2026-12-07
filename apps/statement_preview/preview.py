"""Strict preview for the bundled fixtures, not a bank parser or account import."""
import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import StringIO
import re
from uuid import UUID


HEADER = ["statement_id","project_id","currency","from_date","to_date","opening","declared_closing"]
MOVEMENTS = ["date","row_id","direction","amount","currency"]
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,11})\.[0-9]{2}")
ROW_ID = re.compile(r"SYN-ROW-[A-Z0-9]{1,24}")
DIRECTIONS = {"CREDIT":1,"DEBIT":-1}


class HeldStatement(ValueError):
    """Malformed or ambiguous fixture: do not expose any partial result."""


@dataclass(frozen=True)
class StatementRow:
    day: str
    row_id: str
    direction: str
    signed: Decimal


@dataclass(frozen=True)
class StatementPreview:
    statement_id: str
    first: str
    last: str
    opening: Decimal
    declared: Decimal
    computed: Decimal
    rows: tuple[StatementRow,...]

    @property
    def matches(self):
        return self.declared == self.computed


def fixture_day(value):
    if not DAY.fullmatch(value):
        raise HeldStatement("invalid fixture date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HeldStatement("invalid fixture date") from exc


def fixture_amount(value, *, signed=False):
    if not AMOUNT.fullmatch(value.removeprefix("-") if signed else value) or value=="-0.00":
        raise HeldStatement("invalid fixture amount")
    return Decimal(value)


def preview_fixed_csv(text, *, statement_id: str, project_id: UUID):
    if not re.fullmatch(r"SYN-STMT-[A-Z0-9-]{1,24}", statement_id) or len(text)>12000:
        raise HeldStatement("invalid fixture")
    try:
        records=list(csv.reader(StringIO(text,newline=""),strict=True))
    except csv.Error as exc:
        raise HeldStatement("invalid CSV") from exc
    if not 4<=len(records)<=23 or records[0]!=HEADER or records[2]!=MOVEMENTS or len(records[1])!=7:
        raise HeldStatement("invalid shape")
    key, project, currency, first, last, starting, ending=records[1]
    if (key,project,currency)!=(statement_id,str(project_id),"EGP"):
        raise HeldStatement("invalid scope or currency")
    opening_day,closing_day=fixture_day(first),fixture_day(last)
    if opening_day>closing_day:
        raise HeldStatement("invalid statement range")
    opening,declared=fixture_amount(starting,signed=True),fixture_amount(ending,signed=True)
    used=set()
    rows=[]
    for record in records[3:]:
        if len(record)!=5:
            raise HeldStatement("invalid movement shape")
        day,row_id,direction,amount,currency=record
        if (currency!="EGP" or direction not in DIRECTIONS or not ROW_ID.fullmatch(row_id)
                or row_id in used or not opening_day<=fixture_day(day)<=closing_day):
            raise HeldStatement("ambiguous movement")
        value=fixture_amount(amount)
        if value<=0:
            raise HeldStatement("zero movement")
        rows.append(StatementRow(day,row_id,direction,value*DIRECTIONS[direction]))
        used.add(row_id)
    return StatementPreview(statement_id,first,last,opening,declared,
                            opening+sum((row.signed for row in rows),Decimal("0.00")),tuple(rows))

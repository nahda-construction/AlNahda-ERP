"""Non-posting comparison for one commissioned synthetic source, never a ledger."""
from collections import Counter, defaultdict
from datetime import datetime, time
from decimal import Decimal
import re
from zoneinfo import ZoneInfo


HEADERS = (
    "revision", "source", "ref", "document", "book", "code", "company", "project", "item",
    "account", "center", "party", "instrument", "scope", "owner", "pool", "material",
    "historical_method", "method", "piece", "location", "unit", "quantity", "amount", "currency", "cutoff", "observed",
)
CAIRO = ZoneInfo("Africa/Cairo")
BOOKS = {
    "CASH": "خزينة", "BANK": "بنك", "SUPPLIER": "مورد", "CONTRACTOR": "مقاول",
    "CUSTOMER": "عميل", "ADVANCE": "سلفة", "STOCK": "مخزون", "GL": "أستاذ",
    "CUSTODY": "عهدة", "EMPLOYEE": "موظف", "CLAIM": "مطالبة", "COST": "تكلفة",
    "COMMITMENT": "التزام مفتوح", "RETENTION": "محتجز", "NET": "ذمة صافية",
}
# Independent synthetic exhibits, not accounts or subledgers added to #190.
# The register identifies the document, group and location separately. Locations
# do not change the (scope, project, owner, material) valuation identity.
STOCK_REGISTER = {
    # ref     document       scope               material  pool        location
    "M1": ("MIG-01", "PROJECT_STOCK", "AGG", "GROUP-01", "SITE-A"),
    "R5": ("REC-05", "PROJECT_STOCK", "CEM", "GROUP-02", "SITE-A"),
    "M2C": ("MIG-02", "GENERAL_COMPANY", "PIPE", "GROUP-03", "CENTRAL"),
    "M2O": ("MIG-02", "PROJECT_STOCK", "PIPE", "GROUP-04", "SITE-A"),
}
OPEN_REGISTER = {
    "N1": ("NET", "MIG-03", "NET-01"),
    "C1": ("CLAIM", "CLAIM-01", "CERT-01"),
    "H1": ("RETENTION", "RET-01", "HOLD-01"),
    "T1": ("COST", "COST-01", "JOB-01"),
    "O1": ("COMMITMENT", "ORDER-01", "PO-01"),
}
# Reconciliation statements supplied separately from both the generated files
# and the #190 confirmation and GL amounts. No default account or balancing row.
CONFIRMED = {
    "M1": ("100", "10500.00"), "R5": ("60", "6600.00"),
    "M2C": ("200", "20000.00"), "M2O": ("100", "10000.00"),
    "N1": ("", "12000.00"), "C1": ("", "840.00"), "H1": ("", "42.00"),
    "T1": ("", "360.00"), "O1": ("", "260.00"),
}
# Archive only. Even a payment in the window is not a second opening.
PAYMENTS = {
    "P1": ("2026-10-31T23:59:59+02:00", "30.00"),
    "P2": ("2026-11-01T00:00:00+02:00", "40.00"),
    "P3": ("2026-11-01T00:00:01+02:00", "50.00"),
    "P4": ("2026-11-30T23:59:59+02:00", "60.00"),
    "P5": ("2026-12-01T00:00:00+02:00", "70.00"),
    "P6": ("2026-12-01T00:00:01+02:00", "80.00"),
}


def _directory(payload):
    """Index the sealed control packet, never keys or totals from an upload."""
    source = payload["source"]
    common = dict(source=source["reference"], company=source["company"], currency=source["currency"],
                  cutoff=source["cutoff"], observed=source["observed"])
    project = source["project"]
    index = {}

    def register(ref, **values):
        fields = {**common, **values, "ref": ref}
        index[ref] = {key: str(fields.get(key) or "") for key in HEADERS}

    for member in payload["members"]:
        dims = member["dimensions"]
        for line in member["lines"]:
            register(line["ref"], document=source["reference"], code=member["code"],
                     book=member["book"], account=member["account_code"],
                     party=dims["party"] or dims["employee"],
                     **{k: dims[k] for k in ("center", "scope", "instrument", "project", "owner",
                                            "pool", "material", "method", "piece")})
    for gl in payload["gl"]:
        register(gl["ref"], document=source["reference"], code=gl["account_code"],
                 book="GL", account=gl["account_code"])

    owner = next(m["dimensions"]["owner"] for m in payload["members"] if m["code"] == "Other")
    for ref, (doc, scope, material, pool, location) in STOCK_REGISTER.items():
        register(ref, document=doc, code=material, book="STOCK", scope=scope, material=material,
                 project=project if scope == "PROJECT_STOCK" else "", pool=pool, location=location,
                 owner=owner if ref == "M2O" else source["company"], method="MWA", unit="EA",
                 historical_method="FIFO" if ref == "M1" else "")
    for ref, (book, doc, code) in OPEN_REGISTER.items():
        register(ref, book=book, document=doc, code=code, project=project, item="A-ITEM")
    for ref, (observed, _) in PAYMENTS.items():
        register(ref, book="PAYMENT_HISTORY", document="PAY-"+ref, code="NET-01",
                 project=project, item="A-ITEM", observed=observed)
    return index


def rows(payload, case):
    """Fixtures for both transports. #190 lines and GL are original documents."""
    revision = {"mixed": "1", "corrected": "2", "conflict": "2"}[case]
    index = _directory(payload)
    for member in payload["members"]:
        for line in member["lines"]:
            index[line["ref"]]["amount"] = format(line["amount"], ".2f")
    for gl in payload["gl"]:
        index[gl["ref"]]["amount"] = format(gl["amount"], ".2f")
    for ref, (quantity, amount) in {
        "M1": ("100", "10500.00"), "R5": ("60", "6600.00"),
        "M2C": ("200", "20000.00"), "M2O": ("100", "10000.00"),
        "N1": ("", "12000.00"), "C1": ("", "840.00"), "H1": ("", "42.00"),
        "T1": ("", "360.00"), "O1": ("", "260.00"),
    }.items():
        index[ref].update(quantity=quantity, amount=amount)
    for ref, (_, value) in PAYMENTS.items():
        index[ref]["amount"] = value
    for row in index.values():
        row["revision"] = revision
    if case == "conflict":
        index["N1"]["amount"] = "12000.01"
    if case == "mixed":
        # Swap supplier balances while preserving AP 160. Remove one detail
        # and compensate within its member: aggregate checks alone cannot see it.
        index["D03"]["amount"] = "60.00"
        del index["D04"]
        index["D05"]["amount"] = "100.00"
        index["D06"].update(project="", account="", document="", source="")
        index["G01"]["amount"] = "146.01"
        index["M1"]["quantity"] = "101"
        index["M2O"].update(owner=index["M2C"]["owner"], pool="GROUP-03", location="CENTRAL")
        index["M2C"]["project"] = payload["source"]["project"]
        index["R5"]["unit"] = "KG"
        index["C1"].update(book="COST", code="UNKNOWN", item="")
        index["D13"]["piece"] = "Piece-2"
        index["H1"]["amount"] = "42.01"
        index["O1"]["observed"] = PAYMENTS["P5"][0]
        index["duplicate"] = index["T1"].copy()
    return list(index.values())


def _window(source):
    header = source["header"]
    return tuple(datetime.combine(datetime.fromisoformat(header[key]).date(), time.min, CAIRO)
                 for key in ("start", "end"))


def _position(value, start, end):
    point = datetime.fromisoformat(value)
    if point.utcoffset() is None:
        raise ValueError("timezone required")
    return "BEFORE" if point < start else "AFTER" if point >= end else "INSIDE"


def reconcile(payload, records):
    """Compare all rows, including exceptions. No subset is approved or posted."""
    source = payload["source"]
    directory = _directory(payload)
    start, end = _window(source)
    errors, warnings, checks = [], [], [
        f"القطع {source['cutoff']} · القاهرة من {start.isoformat()} إلى {end.isoformat()} حصريًا",
        f"مرجع {source['reference']} · مشروع DEMO-A {source['project']} · بند A-ITEM",
    ]
    result = dict(errors=errors, warnings=warnings, checks=checks)
    if not records or any(set(r) != set(HEADERS) for r in records):
        errors.append("HEADERS أعمدة الملف ناقصة أو غير مطابقة")
        return result
    if {r["revision"] for r in records} not in ({"1"}, {"2"}):
        errors.append("REVISION رقم الإصدار مفقود أو مختلط")
    frequencies = Counter(row["ref"] for row in records)
    for ref in sorted(directory.keys() - frequencies.keys()):
        errors.append(f"MISSING_ROW ref السطر المطلوب غير موجود {ref}")
    matched = {}
    totals = defaultdict(Decimal)
    member_amounts = defaultdict(Decimal)
    ledger = {}
    for number, row in enumerate(records, 2):
        ref = row["ref"]
        label = f"صف {number} [{ref}]"
        if frequencies[ref] > 1:
            errors.append(f"DUPLICATE {label} مرجع مكرر ref")
            continue
        if ref not in directory:
            errors.append(f"REFERENCE {label} مرجع غير مسجل ref")
            continue
        if ref == "R5":
            warnings.append(f"HISTORY_GAP {label} نقص التاريخ في REC-05، لا إنشاء طبقات FIFO")
        expected = directory[ref]
        invalid = False
        for field in HEADERS:
            if field in ("quantity", "amount", "revision"):
                continue
            if row[field] != expected[field]:
                errors.append(f"{field.upper()} {label} {field} المدخل {row[field] or 'فارغ'} "
                              f"والمرجع {expected[field] or 'بلا قيمة'}")
                invalid = True
        try:
            position = _position(row["observed"], start, end)
        except (ValueError, OverflowError):
            errors.append(f"TIME {label} observed توقيت غير موثق")
            continue
        if position != "INSIDE" and ref not in PAYMENTS:
            errors.append(f"WINDOW {label} observed خارج نافذة القطع {position}")
            invalid = True
        if not re.fullmatch(r"[0-9]{1,16}\.[0-9]{2}", row["amount"]):
            errors.append(f"AMOUNT {label} amount القيمة ناقصة أو دقتها غير صحيحة")
            continue
        amount = Decimal(row["amount"])
        quantity, value = CONFIRMED.get(ref, ("", ""))
        if row["quantity"] != quantity:
            errors.append(f"QUANTITY {label} quantity المدخل {row['quantity'] or 'فارغ'} "
                          f"والمرجع {quantity or 'بلا كمية'}")
            invalid = True
        if ref in PAYMENTS:
            value = PAYMENTS[ref][1]
        if value and amount != Decimal(value):
            errors.append(f"VALUE {label} amount {amount} مقابل {value} الفرق {amount - Decimal(value)}")
            invalid = True
        if invalid:
            continue
        matched[ref] = amount
        book, code = row["book"], row["code"]
        if ref in PAYMENTS:
            checks.append(f"{label} {position} {row['observed']} دفعة مؤرشفة {amount} خارج جمع الافتتاح")
        elif ref in STOCK_REGISTER:
            avg = amount / Decimal(row["quantity"])
            checks.append(f"{label} {row['document']} {row['scope']} {row['quantity']} {amount} {avg:.2f} "
                          f"كمية وقيمة ومتوسط · {row['pool']} · {row['location']} · المالك {row['owner']}")
            if ref == "M1":
                checks.append(f"{label} FIFO تاريخي للأرشيف فقط · التقييم MWA")
            if ref == "M2O":
                checks.append(f"{label} مخزون المالك منفصل عن أصول الشركة")
        elif ref in OPEN_REGISTER:
            checks.append(f"{label} {book} {BOOKS[book]} {row['document']} {amount} · A-ITEM")
        elif book == "GL":
            ledger[row["account"]] = amount
        else:
            member_amounts[code] += amount
            totals[row["account"]] += amount
            if row["piece"]:
                checks.append(f"{label} SPECIFIC {row['piece']} تكلفة محددة {amount}")

    # Detect a substitution within the same member even when all totals agree.
    for member in payload["members"]:
        code, book = member["code"], member["book"]
        for line in member["lines"]:
            ref = line["ref"]
            if ref in matched and matched[ref] != line["amount"]:
                errors.append(f"DETAIL {ref} amount {matched[ref]} مقابل {line['amount']}")
        expected = member["expected"]
        actual = member_amounts.get(code)
        message = (f"{book} {BOOKS[book]} {code} {member['confirmation']} "
                   f"amount {actual if actual is not None else 'ناقص'} مقابل {expected}")
        if actual != expected:
            errors.append(f"MEMBER_AMOUNT {message}")
        else:
            checks.append(message)
    for gl in payload["gl"]:
        account = gl["account_code"]
        actual = ledger.get(account)
        total = totals.get(account)
        message = (f"GL أستاذ {gl['ref']} {account} amount {actual if actual is not None else 'ناقص'} "
                   f"مجموع التفاصيل {total if total is not None else 'ناقص'} مقابل {gl['amount']}")
        if actual != gl["amount"] or total != gl["amount"]:
            errors.append(f"GL_AMOUNT {message}")
        else:
            checks.append(message)
    return result

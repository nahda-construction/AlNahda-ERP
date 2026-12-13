"""Closed fixture vocabulary. Verification uses the independent issuer's sealed records."""
from datetime import date
from hashlib import sha256

from tests.c03_03.domain import Conflict, digest, require

QUALITY = "c27b4a0c923a3ba481c02fb9f9f3c77c92fa18cb7ec0c33e0933c93c21761267"
KINDS = ("acceptance", "asbuilt", "warranty", "test", "manual", "safety")
CATEGORIES = ("statements", "claims", "balances", "commitments")


def check_scope(annex, label):
    scope = annex["scopes"][label]
    require(scope["scope"] != annex["scopes"]["B" if label=="A" else "A"]["scope"])
    certificate = scope["certificate"]
    require(certificate and certificate["scope"]==scope["scope"] and certificate["item"]==scope["item"]
            and certificate["contract"]==annex["binding"] and certificate["approved"] is True
            and certificate["version"]==scope["required"] and certificate["source"]==
            ("P/W2/L1" if label=="A" else "LAB/B/INSPECT-2"), "دليل فني مختلف أو قديم")
    if label=="A":
        require(certificate["sha"]==QUALITY and certificate["consultant"]=="approved-L1")
    require(date.fromisoformat(scope["start"]) < date.fromisoformat(scope["end"])
            and scope["trigger"]=="minutes", "ملحق ضمان غير صالح")
    return scope


def in_warranty(scope, day):
    require(scope["start"]<=day<=scope["end"], "خارج مدة الملحق")


def read_file(db, annex, code):
    meta = annex["files"].get(code)
    require(meta and meta["binding"]==annex["binding"], "مرجع الملف غير مطابق")
    if code in {"quality","punch","repair","warranty-job"}:
        label,kind = "A",code
    else:
        label,_,kind = code.partition("-")
        require(label in ("A","B") and kind in KINDS)
    scope = check_scope(annex,label)
    require(meta["scope"]==scope["scope"] and meta["kind"]==kind
            and meta["version"]==scope["required"], "مرفق قديم أو خارج النطاق")
    if code=="quality":
        require(meta["sha"]==QUALITY, "مرجع الجودة غير مطابق")
    row = db.execute("SELECT payload FROM asset WHERE code=%s",(code,)).fetchone()
    require(row and sha256(row[0]).hexdigest()==meta["sha"], "ملف مفقود أو متغير")
    return row[0]


def package(db, annex):
    expected = {label+"-"+kind for label in ("A","B") for kind in KINDS}
    require(set(annex["required"])==expected, "نقص قائمة العقد")
    for code in sorted(expected):
        read_file(db,annex,code)
    return {code:annex["files"][code]["sha"] for code in sorted(expected)}


def check_cut(binding, report, prior=None):
    """No caller-entered balance. One open item and its full dedicated allocation only."""
    num = 2 if prior else 1
    require(binding["currency"]=="EGP" and report["binding"]==binding and report["seq"]==num and report["approval"]==f"CTRL-{num}"
            and report["issuer"]=="synthetic-clearing-register"
            and report["date"]==("2026-12-29" if prior else "2026-12-13"), "قطع غير مؤهل")
    rows = report["categories"]
    require(len(rows)==4 and {r["kind"] for r in rows}==set(CATEGORIES), "حصر غير مكتمل")
    for row in rows:
        kind = row["kind"]
        require(row["proof"]==f"C{num}/{kind}" and row["binding"]==binding)
        if kind=="balances":
            require(row["item"]=="OPEN-01" and row["status"]==("cleared" if prior else "open")
                    and row["amount"]==("0.00" if prior else "4000.00"), "رصيد غير مؤيد")
        else:
            require(row["item"] is None and row["status"]==("na" if kind=="claims" else "clear") and row["amount"]=="0.00")
    if prior:
        check_cut(binding,prior)
        require(report["previous"]==digest(prior) and prior["date"]<report["date"]
                and report["allocation"]==dict(ref="SET-01", source="OPEN-01", amount="4000.00",
                                                binding=binding, day="2026-12-28", approved="CTRL-SET"),
                "التسوية غير مخصصة")
    else:
        require(not report["previous"] and not report["allocation"])
    return num==2

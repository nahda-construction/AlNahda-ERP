"""Commissioned, wholly synthetic source facts. Files and register have separate origins."""

from tests.c11_formats import dump

OWNER = "SYN-OWNER"
PROJECT = "SYN-PROJECT"
WINDOW = "2026-11"
HEADERS = ("row", "description", "account", "owner", "project", "currency",
           "window", "day", "direction", "amount", "move")


def _row(identity, description, reference, amount, day, *, account="SYN-BANK", direction="IN"):
    return dict(zip(HEADERS, (identity, description, account, OWNER, PROJECT, "EGP",
                              WINDOW, day, direction, amount, reference), strict=True))


BANK_ROWS = (
    _row("B-CLEAR-OUT", "صرف شيك صادر", "BNK-113", "8000.00", "2026-11-19", direction="OUT"),
    _row("B-CLEAR-IN", "تحصيل شيك وارد", "BNK-147", "2500.00", "2026-11-20"),
    _row("B-DIFF", "مبلغ الكشف قبل تصحيح المصدر", "BNK-185", "99.00", "2026-11-21"),
    _row("B-UNMATCHED", "إيداع بلا مرجع مسجل", "BNK-999", "31.00", "2026-11-21"),
    _row("B-WRONG", "مرجع من خزينة مختلفة", "CASH-102", "150.00", "2026-11-21"),
    _row("B-WINDOW", "مرجع من نافذة سابقة", "BNK-OCT-19", "52.00", "2026-11-21"),
    _row("B-AMB", "مرجع غير فريد رغم تطابق المبلغ", "BNK-AMB", "13.00", "2026-11-21"),
)
CASH_ROWS = (
    _row("C-EXACT", "عدّ نقد مؤيد بسند جرد مستقل", "CASH-102", "150.00", "2026-11-21",
         account="SYN-CASH"),
    _row("C-DIFF", "فرق عدّ مثبت في محضر الجرد", "CASH-209", "32.00", "2026-11-22",
         account="SYN-CASH"),
    _row("C-UNMATCHED", "نقد بلا سند حركة مسجلة", "CASH-999", "9.00", "2026-11-22",
         account="SYN-CASH"),
)

# Ledger assertions come from independent pre-existing synthetic records.
# identity, external reference, account, window, date, direction, amount, instrument
MOVEMENTS = (
    ("REG-B113", "BNK-113", "SYN-BANK", WINDOW, "2026-11-19", "OUT", "8000.00", "OUT-CLEAR"),
    ("REG-B147", "BNK-147", "SYN-BANK", WINDOW, "2026-11-20", "IN", "2500.00", "IN-CLEAR"),
    ("REG-B185", "BNK-185", "SYN-BANK", WINDOW, "2026-11-21", "IN", "100.00", None),
    ("REG-B019", "BNK-OCT-19", "SYN-BANK", "2026-10", "2026-10-21", "IN", "52.00", None),
    ("REG-A011", "BNK-AMB", "SYN-BANK", WINDOW, "2026-11-21", "IN", "13.00", None),
    ("REG-A012", "BNK-AMB", "SYN-BANK", WINDOW, "2026-11-21", "IN", "13.00", None),
    ("REG-C102", "CASH-102", "SYN-CASH", WINDOW, "2026-11-21", "IN", "150.00", None),
    ("REG-P558", "CASH-558", "SYN-CASH", WINDOW, "2026-11-21", "IN", "11.00", None),
    ("REG-C209", "CASH-209", "SYN-CASH", WINDOW, "2026-11-22", "IN", "30.00", None),
)

# Instrument identity, direction, amount, issuance/receipt, maturity, outcome, outcome date.
INSTRUMENTS = (
    ("OUT-CLEAR", "OUT", "8000.00", "2026-11-05", "2026-11-18", "CLEARED", "2026-11-19"),
    ("OUT-RETURN", "OUT", "8000.00", "2026-11-06", "2026-11-18", "RETURNED", "2026-11-22"),
    ("IN-CLEAR", "IN", "2500.00", "2026-11-08", "2026-11-19", "CLEARED", "2026-11-20"),
    ("IN-RETURN", "IN", "2500.00", "2026-11-10", "2026-11-19", "RETURNED", "2026-11-23"),
)


def commissioned_files():
    corrected = tuple(row if row["row"] != "B-DIFF" else dict(
        row, amount="100.00", description="مبلغ الكشف المصحح من أصل البنك")
        for row in BANK_ROWS)
    return {
        "bank-v1.xlsx": ("bank", 1, "xlsx", BANK_ROWS),
        "bank-v1.csv": ("bank", 1, "csv", BANK_ROWS[::-1]),
        "bank-v2.xlsx": ("bank", 2, "xlsx", corrected),
        "cash-v1.csv": ("cash", 1, "csv", CASH_ROWS),
        "duplicate-v1.csv": ("duplicate", 1, "csv", (dict(BANK_ROWS[0], row="D-REPEAT"),)),
        "conflict-v1.csv": ("bank", 1, "csv", corrected),
        "probe-v1.csv": ("probe", 1, "csv", (
            _row("P-MATCHED", "شاهد التراجع المختبري", "CASH-558", "11.00", "2026-11-21",
                 account="SYN-CASH"),)),
    }


def artifacts():
    return {name: dump(fmt, HEADERS, rows)
            for name, (batch, version, fmt, rows) in commissioned_files().items()}

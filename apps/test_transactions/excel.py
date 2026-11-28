from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from io import BytesIO
import re

import xlsxwriter
from xlsxwriter.exceptions import XlsxWriterException


CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FOUR_PLACES = Decimal("0.0001")
TWO_PLACES = Decimal("0.01")
TABLE_HEADERS = ("البند أو النشاط", "الوصف", "الكمية", "سعر الوحدة", "المبلغ")
SAFE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
RESERVED_BASENAME = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)


class ExcelRepresentationError(Exception):
    pass


class ExcelGenerationError(Exception):
    pass


def attachment_name(reference):
    if SAFE_REFERENCE.fullmatch(reference) and not RESERVED_BASENAME.fullmatch(reference):
        return f"{reference}.xlsx"
    return "test-transaction.xlsx"


@dataclass(frozen=True)
class ExportLine:
    work_node: str
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


def _verify_number(value, quantum):
    if not value.is_finite():
        raise ExcelRepresentationError
    digits = value.as_tuple().digits
    significant = len(digits)
    while significant and digits[significant - 1] == 0:
        significant -= 1
    if significant > 15:
        raise ExcelRepresentationError

    # The pinned writer encodes numeric cells with .16G. Check the displayed
    # precision after parsing that representation as an Excel binary64 value.
    try:
        encoded = format(value, ".16G")
        with localcontext(prec=30):
            decoded = Decimal.from_float(float(encoded)).quantize(quantum, rounding=ROUND_HALF_UP)
    except (InvalidOperation, OverflowError) as exc:
        raise ExcelRepresentationError from exc
    if decoded != value:
        raise ExcelRepresentationError


def _write_text(sheet, row, column, value, cell_format=None):
    if len(value) > 32_767 or sheet.write_string(row, column, value, cell_format) != 0:
        raise ExcelRepresentationError


def build_workbook(*, reference, title, project, status, lines, total):
    for line in lines:
        _verify_number(line.quantity, FOUR_PLACES)
        _verify_number(line.unit_price, FOUR_PLACES)
        _verify_number(line.amount, TWO_PLACES)
    _verify_number(total, TWO_PLACES)

    try:
        return _write_workbook(reference=reference, title=title, project=project, status=status, lines=lines, total=total)
    except (OSError, XlsxWriterException) as exc:
        raise ExcelGenerationError from exc


def _write_workbook(*, reference, title, project, status, lines, total):
    with BytesIO() as buffer:
        with xlsxwriter.Workbook(buffer, {
            "in_memory": True,
            "strings_to_formulas": False,
            "strings_to_urls": False,
            "strings_to_numbers": False,
        }) as workbook:
            sheet = workbook.add_worksheet("معاملة اختبار")
            sheet.right_to_left()
            sheet.freeze_panes(6, 0)
            sheet.set_column("A:A", 30)
            sheet.set_column("B:B", 50)
            sheet.set_column("C:E", 19)
            arabic_text = {"align": "right", "reading_order": 2}
            label = workbook.add_format({"bold": True, **arabic_text})
            header = workbook.add_format({"bold": True, "bg_color": "#E0E9E7", "border": 1, **arabic_text})
            narrative = workbook.add_format({"text_wrap": True, "valign": "top", **arabic_text})
            reference_text = workbook.add_format({"align": "right", "reading_order": 1})
            quantity = workbook.add_format({"num_format": "0.0000"})
            money = workbook.add_format({"num_format": "0.00"})
            total_format = workbook.add_format({"num_format": "0.00", "bold": True, "top": 1})

            for row, (name, value, cell_format) in enumerate((
                ("العنوان", title, narrative), ("المرجع", reference, reference_text),
                ("المشروع", project, narrative), ("الحالة", status, narrative),
            )):
                _write_text(sheet, row, 0, name, label)
                _write_text(sheet, row, 1, value, cell_format)
            for column, name in enumerate(TABLE_HEADERS):
                _write_text(sheet, 5, column, name, header)

            for row, line in enumerate(lines, start=6):
                _write_text(sheet, row, 0, line.work_node, narrative)
                _write_text(sheet, row, 1, line.description, narrative)
                sheet.write_number(row, 2, line.quantity, quantity)
                sheet.write_number(row, 3, line.unit_price, quantity)
                sheet.write_number(row, 4, line.amount, money)

            total_row = 6 + len(lines)
            _write_text(sheet, total_row, 3, "الإجمالي", label)
            sheet.write_number(total_row, 4, total, total_format)
        return buffer.getvalue()

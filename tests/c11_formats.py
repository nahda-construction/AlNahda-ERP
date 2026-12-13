"""C11-02 commissioned text-only templates. Check source SHA-256 before parsing."""
import csv
from datetime import datetime
from io import BytesIO, StringIO
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from xlsxwriter import Workbook
from xlsxwriter.utility import xl_rowcol_to_cell


_LIMIT = 1024 * 1024
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _check(headers, grid):
    if not (1 <= len(headers) <= 128 and len(set(headers)) == len(headers)
            and all(headers) and 1 <= len(grid) <= 501 and tuple(grid[0]) == headers):
        raise ValueError("HEADER")
    for row in grid:
        if len(row) != len(headers):
            raise ValueError("WIDTH")
        for value in row:
            if (not isinstance(value, str) or len(value) > 1024
                    or re.search(r"[\x00-\x1f\ufeff]|_x[0-9a-fA-F]{4}_", value)):
                raise ValueError("TEXT")
            if value.lstrip().startswith(("=", "+", "-", "@")) and not re.fullmatch(
                    r"-[0-9]+(?:\.[0-9]+)?", value):
                raise ValueError("FORMULA")


def dump(fmt, headers, rows):
    headers = tuple(headers)
    grid = [headers]
    for row in rows:
        if row.keys() != set(headers):
            raise ValueError("COLUMNS")
        grid.append([row[key] for key in headers])
    _check(headers, grid)
    if fmt == "csv":
        text = StringIO(newline="")
        csv.writer(text).writerows(grid)
        data = text.getvalue().encode("utf-8-sig")
    elif fmt == "xlsx":
        output = BytesIO()
        with Workbook(output, {"in_memory": True}) as book:
            # Keep the file hash stable across requests. Not the observation time.
            book.set_properties({"created": datetime(2000, 1, 1)})
            sheet = book.add_worksheet("C11-02")
            sheet.freeze_panes(1, 0)
            sheet.set_column(0, len(headers) - 1, 22)
            for i, row in enumerate(grid):
                for j, value in enumerate(row):
                    sheet.write_string(i, j, value)
        data = output.getvalue()
    else:
        raise ValueError("FORMAT")
    if len(data) > _LIMIT:
        raise ValueError("SIZE")
    return data


def _xml(archive, name):
    raw = archive.read(name)
    if b"<!" in raw or b"\x00" in raw:
        raise ValueError("XML")
    return ET.fromstring(raw.decode("utf-8"))


def _excel(data):
    with ZipFile(BytesIO(data)) as archive:
        parts = archive.infolist()
        if len(parts) != 10 or sum(p.file_size for p in parts) > 8 * _LIMIT:
            raise ValueError("WORKBOOK")
        strings = _xml(archive, "xl/sharedStrings.xml")
        values = [item.findtext(_NS + "t") for item in strings]
        sheet = _xml(archive, "xl/worksheets/sheet1.xml")
    grid = []
    for i, row in enumerate(sheet.find(_NS + "sheetData")):
        cells = []
        for j, cell in enumerate(row):
            if cell.find(_NS + "f") is not None:
                raise ValueError("FORMULA")
            if cell.get("t") != "s" or cell.get("r") != xl_rowcol_to_cell(i, j):
                raise ValueError("CELL")
            cells.append(values[int(cell.findtext(_NS + "v"))])
        grid.append(cells)
    return grid


def load(fmt, headers, data):
    headers = tuple(headers)
    if not isinstance(data, bytes) or not 0 < len(data) <= _LIMIT:
        raise ValueError("SIZE")
    try:
        if fmt == "csv":
            grid = list(csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True))
        elif fmt == "xlsx":
            grid = _excel(data)
        else:
            raise ValueError("FORMAT")
    except (BadZipFile, KeyError, IndexError, TypeError, ET.ParseError, RuntimeError,
            csv.Error, OverflowError) as exc:
        raise ValueError("FORMAT") from exc
    _check(headers, grid)
    rows = [dict(zip(headers, row, strict=True)) for row in grid[1:]]
    # This lab only admits the exact commissioned workbook structure, including
    # relationships. No alternate sheets, macros, links or hidden extra fields.
    if fmt == "xlsx" and dump(fmt, headers, rows) != data:
        raise ValueError("WORKBOOK")
    return rows


def verify_formats():
    headers = ("ref", "amount", "name", "project")
    rows = [dict(ref="001", amount="-7.20", name='أصل، "أ", ب', project="")]
    for fmt in ("csv", "xlsx"):
        data = dump(fmt, headers, rows)
        assert data == dump(fmt, headers, rows)
        assert load(fmt, headers, data) == rows
        assert load(fmt, headers, dump(fmt, headers, [])) == []
        try:
            load(fmt, headers[::-1], data)
        except ValueError as exc:
            assert str(exc) == "HEADER"
        else:
            raise AssertionError("wrong column order")

    output = BytesIO()
    with Workbook(output, {"in_memory": True}) as book:
        sheet = book.add_worksheet()
        sheet.write_string(0, 0, "ref")
        sheet.write_formula(1, 0, "=1+1")
    for fmt, data in (("csv", b"ref\r\n =1+1\r\n"), ("xlsx", output.getvalue())):
        try:
            load(fmt, ("ref",), data)
        except ValueError as exc:
            assert str(exc) == "FORMULA"
        else:
            raise AssertionError("active cell")
    print("PASS deterministic Excel/CSV, exact headers, literal strings, rejected active cells")

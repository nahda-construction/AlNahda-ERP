from io import BytesIO
from html import escape
import os
import xlsxwriter
import subprocess
from apps.printing import worker


def table(body, key):
    yield ["لقطة الإدارة", body["q"]["cut"], body["q"]["template"], key]
    yield ["المشروع", "المؤشر", "القيمة", "بصمة الأصل"]
    for x in body["items"]:
        yield [x[k] for k in ("project", "label", "value", "key")]


def excel(body, key):
    buf = BytesIO()
    with xlsxwriter.Workbook(
        buf, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False}
    ) as book:
        sheet = book.add_worksheet("الإدارة")
        sheet.right_to_left()
        sheet.freeze_panes(2, 0)
        for i, size in enumerate([22, 48, 26, 76]):
            sheet.set_column(i, i, size)
        header = book.add_format({"bold": True, "bg_color": "#C3E4DE"})
        for i, row in enumerate(table(body, key)):
            sheet.write_row(i, 0, row, header if i < 2 else None)
    return buf.getvalue()


def pdf(body, key):
    rows = "".join(
        "<tr>" + "".join("<td>" + escape(x) + "</td>" for x in row) + "</tr>"
        for row in table(body, key)
    )
    markup = (
        """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
        <link rel="stylesheet" href="https://assets.erp.invalid/print.css">
        <style>@page{size:A4 landscape;margin:12mm}
        body{font:13px sans-serif}table{width:100%;border-collapse:collapse}td{padding:5px;border-bottom:1px solid #adc6bf}
        tr{break-inside:avoid}td:last-child{direction:ltr;font:10px monospace}td:nth-child(3){direction:ltr}
        tr:nth-child(even){background:#ebf3f3}</style><h1>لوحة الإدارة • مختبر داخلي</h1><table>"""
        + rows
        + "</table></html>"
    ).encode()
    # The sync web worker already owns the shared slot before reading the report.
    worker._adopt_orphaned_children()
    with subprocess.Popen(
        worker.RENDER_COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ},
    ) as child:
        try:
            data = worker._read_render(child, markup)
        finally:
            try:
                worker._finish_render(child)
            except Exception:
                os._exit(1)  # Never return a worker with uncollected print children.
        if child.returncode or not data.startswith(b"%PDF-") or len(data) > worker.MAX_PDF_BYTES:
            raise worker.RenderFailed
        return data

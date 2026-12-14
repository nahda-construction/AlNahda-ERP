from io import BytesIO
from html import escape
import os
import xlsxwriter
from playwright.sync_api import sync_playwright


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
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],
            args=["--no-proxy-server"],
            env={k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ},
        ) as browser,
    ):
        page = browser.new_page()
        page.set_content(
            """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
        <style>body{font:13px sans-serif}table{width:100%;border-collapse:collapse}td{padding:5px;border-bottom:1px solid #adc6bf}
        tr{break-inside:avoid}td:last-child{direction:ltr;font:10px monospace}td:nth-child(3){direction:ltr}
        tr:nth-child(even){background:#ebf3f3}</style><h1>لوحة الإدارة • مختبر داخلي</h1><table>"""
            + rows
            + "</table></html>"
        )
        return page.pdf(
            format="A4",
            landscape=True,
            print_background=True,
            margin=dict(top="12mm", bottom="12mm", left="12mm", right="12mm"),
        )

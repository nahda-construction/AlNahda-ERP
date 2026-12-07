"""Native XLSX downloads and OOXML literal string cells for the synthetic owner fixture."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

from django.http import Http404
from django.test import RequestFactory
from playwright.sync_api import expect

from apps.progress_reports.owner_excel import CONTENT_TYPE,OwnerWorkbookUnavailable,build_owner_workbook


NS={"s":"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r":"http://schemas.openxmlformats.org/package/2006/relationships"}


def inspect_workbook(payload,expected,forbidden):
    with ZipFile(BytesIO(payload)) as workbook:
        names=workbook.namelist()
        assert [n for n in names if n.startswith("xl/worksheets/")]==["xl/worksheets/sheet1.xml"]
        assert not any("/media/" in n or "/externalLinks/" in n or "vba" in n.lower() for n in names)
        shared=ElementTree.fromstring(workbook.read("xl/sharedStrings.xml"))
        strings=["".join(n.itertext()) for n in shared.findall("s:si",NS)]
        sheet=ElementTree.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        assert sheet.find("s:sheetViews/s:sheetView",NS).get("rightToLeft")=="1"
        assert not any(node.tag.rsplit("}",1)[-1] in {"f","hyperlinks","hyperlink","drawing","oleObjects"} for node in sheet.iter())
        cells={}
        for cell in sheet.findall("s:sheetData/s:row/s:c",NS):
            assert cell.get("t")=="s"
            cells[cell.get("r")]=strings[int(cell.find("s:v",NS).text)]
        assert cells=={"A1":"العنوان","B1":expected["safe_title"],"A2":"الملخص","B2":expected["safe_summary"]}
        for name in names:
            if name.endswith(".rels"):
                relations=ElementTree.fromstring(workbook.read(name))
                assert all(link.get("TargetMode")!="External" for link in relations)
        properties=workbook.read("docProps/core.xml").decode()
        assert "تقرير تقدم" in properties
        for marker in forbidden:
            assert marker not in properties and all(marker not in x for x in strings)
        return cells["B1"][0]+cells["B2"][0]


def check_non_delivery_after_generation():
    """Control the two sequential SQL-view reads without claiming browser timing."""
    from apps.progress_reports import owner_views

    request=RequestFactory().get("/reports/test/xlsx/")
    request.user=SimpleNamespace(is_authenticated=True)
    candidate={"id":"same projection","title":"عنوان اصطناعي","summary":"ملخص اصطناعي"}
    with (
        patch.object(owner_views,"_gate"),
        patch.object(owner_views,"_read",side_effect=[candidate,Http404]) as read,
        patch.object(owner_views,"build_owner_workbook",wraps=build_owner_workbook) as build,
    ):
        response=owner_views.report_xlsx(request,"exact key")
    assert [c.args for c in read.call_args_list]==[(request,"exact key")]*2
    build.assert_called_once_with(title=candidate["title"],summary=candidate["summary"])
    assert response.status_code==404 and not response.has_header("Content-Disposition")
    assert "no-store" in response["Cache-Control"] and not response.content.startswith(b"PK")
    with (
        patch.object(owner_views,"_gate"),
        patch.object(owner_views,"_read",return_value=candidate),
        patch.object(owner_views,"build_owner_workbook",side_effect=OwnerWorkbookUnavailable("worker details")),
    ):
        failed=owner_views.report_xlsx(request,"exact key")
    assert failed.status_code==503 and not failed.has_header("Content-Disposition")
    assert "no-store" in failed["Cache-Control"] and b"worker details" not in failed.content


def revoked_xlsx_denial(page,origin,path):
    denied=page.goto(origin+path+"xlsx/")
    assert denied.status==404 and "no-store" in denied.headers["cache-control"]
    assert "content-disposition" not in denied.headers and denied.text()=="هذا المحتوى غير متاح."


def browser_xlsx_controls(browser,owner_a,owner_b,origin,path_a,path_b,safe_a,safe_b,
                          unreleased,owner_signin,owner_person,forbidden):
    check_non_delivery_after_generation()
    revoked_xlsx_denial(owner_a,origin,path_b)
    revoked_xlsx_denial(owner_b,origin,path_a)
    revoked_xlsx_denial(owner_a,origin,unreleased)
    prefixes=""
    for owner,path,expected,other in ((owner_a,path_a,safe_a,safe_b),(owner_b,path_b,safe_b,safe_a)):
        assert owner.goto(origin+path).status==200
        link=owner.get_by_role("link",name="تنزيل تقرير Excel النصي")
        expect(link).to_have_attribute("href",path+"xlsx/")
        with owner.expect_response(lambda r:r.url==origin+path+"xlsx/") as response, owner.expect_download() as download:
            link.click()
        headers=response.value.headers
        assert headers["content-type"]==CONTENT_TYPE and headers["x-content-type-options"]=="nosniff"
        assert "no-store" in headers["cache-control"] and download.value.suggested_filename=="progress-report.xlsx"
        prefixes+=inspect_workbook(download.value.path().read_bytes(),expected,
            forbidden+(other["safe_title"],other["safe_summary"]))
    assert prefixes=="=+-@"

    for page in (browser.new_context(ignore_https_errors=True).new_page(),
                 owner_signin(browser,origin,owner_person)):
        if urlsplit(page.url).path=="/reports/":
            page.get_by_role("button",name="خروج").click()
            page.wait_for_url(origin+"/reports/login/")
        login=page.goto(origin+path_a+"xlsx/")
        redirect=login.request.redirected_from.response()
        assert urlsplit(login.url).path=="/reports/login/" and redirect.status==302
        assert "no-store" in redirect.headers["cache-control"] and "content-disposition" not in redirect.headers

"""Browser acceptance of private PDF delivery through the real local printer."""
from contextlib import contextmanager
import fcntl
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
import unicodedata
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect

from apps.printing import worker


def _wait_for_path(path,worker_process=None,wait=10):
    deadline=monotonic()+wait
    while not path.exists():
        if monotonic()>deadline or (worker_process is not None and worker_process.poll() is not None):
            raise AssertionError("Synthetic printer barrier not reached")
        sleep(.025)


def _fixture_worker(root):
    browser=os.environ.get("FLOW_CHROMIUM",worker.CHROMIUM_EXECUTABLE)
    launch=("from apps.printing import renderer; import sys; "
            "renderer.CHROMIUM_EXECUTABLE=sys.argv[1]; sys.exit(renderer.main())")

    class Probe(worker.PrinterHandler):
        def do_POST(self):
            with (root/"calls").open("ab") as log:
                log.write(b"request\n")
            if (root/"slow").exists():
                command=(sys.executable,"-c","import time; time.sleep(5)")
                with patch.multiple(worker,RENDER_TIMEOUT=.15,RENDER_COMMAND=command):
                    return super().do_POST()
            return super().do_POST()

        def _respond(self,status,body,media_type="text/plain; charset=utf-8",**headers):
            if media_type=="application/pdf" and (root/"pause").exists():
                (root/"complete").touch()
                try:
                    _wait_for_path(root/"permit",wait=7)
                except AssertionError:
                    status,body,media_type=503,b"fixture barrier elapsed","text/plain; charset=utf-8"
            return super()._respond(status,body,media_type,**headers)

    with ThreadingHTTPServer(("127.0.0.1",0),Probe) as listener:
        with patch.dict(os.environ,{"ERP_PRINT_LOCK":str(root/"lock")}), patch.multiple(worker,
            CHROMIUM_EXECUTABLE=browser,RENDER_COMMAND=(sys.executable,"-c",launch,browser),
        ):
            assert worker._assets_ready() and worker.read_logo() is None
            worker._adopt_orphaned_children()
            (root/"calls").touch()
            ready=root/"starting"
            ready.write_text(f"http://127.0.0.1:{listener.server_port}/render")
            ready.rename(root/"ready")
            worker._serve(listener)


@contextmanager
def probe_pdf_printer():
    # Separate process is essential: printer's orphan cleanup must never
    # treat the independently launched owner browser as a printer descendant.
    with TemporaryDirectory() as folder:
        root=Path(folder)
        with subprocess.Popen([sys.executable,"-m","tests.staging_progress_owner_pdf",folder]) as server:
            try:
                _wait_for_path(root/"ready",server)
                yield {"url":(root/"ready").read_text(),
                       **{k:root/k for k in ("lock","complete","permit","pause","slow","calls")}}
            finally:
                (root/"permit").touch()
                if server.poll() is None:
                    server.terminate()
                server.wait(timeout=12)


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC",text) if unicodedata.category(c)!="Cf")


def glyphs(text):
    # Poppler can insert spaces inside shaped Arabic words and separate
    # combining diacritics from their base glyphs. Match the actual letters.
    return "".join(c for c in normalized(text)
                   if not c.isspace() and not unicodedata.category(c).startswith("M"))


def check_pdf(payload,*,expected,forbidden):
    assert payload.startswith(b"%PDF-")
    def inspect(*command):
        return subprocess.run(command,input=payload,stdout=subprocess.PIPE,check=True,timeout=10).stdout.decode()
    text=normalized(inspect("pdftotext","-enc","UTF-8","-","-"))
    # Poppler's extracted direction for individual RTL words varies by build.
    # Required Arabic words must be present in either order, not omitted.
    plain=glyphs(text)
    for token in expected:
        word=glyphs(token)
        assert word in plain or word[::-1] in plain,(token,text)
    meta=normalized(inspect("pdfinfo","-"))
    assert "Title:" in meta and "تقرير تقدم" in meta
    fonts=inspect("pdffonts","-")
    assert "NotoNaskhArabic" in fonts
    assert len(inspect("pdfimages","-list","-").splitlines())==2
    for marker in forbidden:
        word=glyphs(marker)
        assert word not in plain and word[::-1] not in plain
        assert word not in glyphs(meta) and word[::-1] not in glyphs(meta)
    assert b"/URI" not in payload and b"/EmbeddedFile" not in payload


def browser_pdf_controls(printer,browser,owner_a,owner_b,owner_origin,exact_a,exact_b,unreleased_path,
                         revoke_owner_a,owner_signin,owner_person,forbidden):
    def status(page,path):
        return page.evaluate("""async path=>{
          const r=await fetch(path);return [r.status,r.headers.get('cache-control'),
              r.headers.get('retry-after'),r.headers.get('content-disposition'),await r.text()];
        }""",path)

    def generic_denial(page,path):
        code,cache,retry,name,body=status(page,path)
        assert (code,retry,name,body)==(404,None,None,"هذا المحتوى غير متاح.") and "no-store" in cache

    pdf_a=exact_a+"pdf/"
    pdf_b=exact_b+"pdf/"
    start=printer["calls"].read_bytes().count(b"\n")
    generic_denial(owner_a,pdf_b)
    generic_denial(owner_b,pdf_a)
    generic_denial(owner_a,unreleased_path+"pdf/")
    assert printer["calls"].read_bytes().count(b"\n")==start
    for page,path,expected,foreign_marker in (
        (owner_a,exact_a,("تحديث","المالك","ألف","ملخص","مختار"),"باء"),
        (owner_b,exact_b,("تحديث","المالك","باء","تقدم","مختار"),"ألف"),
    ):
        assert page.goto(owner_origin+path).status==200
        link=page.get_by_role("link",name="تنزيل تقرير PDF")
        expect(link).to_have_attribute("href",path+"pdf/")
        with page.expect_response(lambda r:r.url==owner_origin+path+"pdf/") as response, page.expect_download() as downloaded:
            link.click()
        headers=response.value.headers
        assert headers["content-type"]=="application/pdf" and "no-store" in headers["cache-control"]
        assert headers["x-content-type-options"]=="nosniff"
        assert downloaded.value.suggested_filename=="progress-report.pdf"
        check_pdf(downloaded.value.path().read_bytes(),expected=expected,forbidden=forbidden+(foreign_marker,))

    with printer["lock"].open("ab") as lock_fd:
        fcntl.flock(lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        code,cache,retry,name,body=status(owner_a,pdf_a)
        assert (code,retry,name)==(429,"5",None) and "no-store" in cache
        assert body=="الطباعة مشغولة. أعد المحاولة بعد 5 ثوانٍ."
    printer["slow"].touch()
    try:
        code,cache,retry,name,body=status(owner_a,pdf_a)
        assert (code,retry,name)==(503,None,None) and "no-store" in cache
        assert body=="تعذّرت الطباعة مؤقتًا. أعد المحاولة لاحقًا."
    finally:
        printer["slow"].unlink()

    signed_out=owner_signin(browser,owner_origin,owner_person)
    signed_out.get_by_role("button",name="خروج").click()
    signed_out.wait_for_url(owner_origin+"/reports/login/")
    before=printer["calls"].read_bytes().count(b"\n")
    result=signed_out.goto(owner_origin+pdf_a)
    via=result.request.redirected_from.response()
    assert urlsplit(result.url).path=="/reports/login/" and "no-store" in via.headers["cache-control"]
    assert "content-disposition" not in via.headers and printer["calls"].read_bytes().count(b"\n")==before

    session=next(c["value"] for c in owner_a.context.cookies() if c["name"]=="sessionid")
    assert owner_a.goto(owner_origin+exact_a).status==200
    printer["pause"].touch()
    owner_a.evaluate("""path=>{window.erpdf=fetch(path).then(async r=>[
      r.status,r.headers.get('cache-control'),r.headers.get('content-disposition'),await r.text()
    ]);}""",pdf_a)
    try:
        _wait_for_path(printer["complete"],wait=7)
        revoke_owner_a()
    finally:
        printer["permit"].touch()
        printer["pause"].unlink()
    code,cache,name,body=owner_a.evaluate("async()=>await window.erpdf")
    assert (code,name,body)==(404,None,"هذا المحتوى غير متاح.") and "no-store" in cache
    assert next(c["value"] for c in owner_a.context.cookies() if c["name"]=="sessionid")==session
    generic_denial(owner_a,pdf_a)


if __name__=="__main__":
    _fixture_worker(Path(sys.argv[1]))

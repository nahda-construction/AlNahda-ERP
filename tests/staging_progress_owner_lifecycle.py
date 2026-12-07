"""Native same-series V1/V2/suspension evidence against the actual owner app."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from time import monotonic, sleep

from playwright.sync_api import expect

from tests.staging_progress_owner_current import fetch
from tests.staging_progress_owner_pdf import _wait_for_path


@contextmanager
def queued_exports(page, own, printer):
    """Both bytes genuinely built; release their final SQL checks only after transition."""
    root=printer["pause"].parent
    entries=(("pdf",printer["pause"],printer["complete"],printer["permit"]),
             ("xlsx",root/"xlsx-pause",root/"xlsx-complete",root/"xlsx-permit"))
    for _,pause,complete,permit in entries:
        complete.unlink(missing_ok=True)
        permit.unlink(missing_ok=True)
        pause.touch()
    page.evaluate("""path=>{
      window.ownerPending = ['pdf/','xlsx/'].map(s => fetch(path+s).then(async r=>[
        r.status,r.headers.get('cache-control'),r.headers.get('content-disposition'),await r.text()]));
    }""",own)
    try:
        for _,_,complete,_ in entries:
            _wait_for_path(complete,wait=6)
        yield
    finally:
        for _,pause,_,permit in entries:
            permit.touch()
            pause.unlink(missing_ok=True)
    for status,cache,filename,body in page.evaluate("async()=>await Promise.all(window.ownerPending)"):
        assert status==404 and "no-store" in cache and filename is None and body=="هذا المحتوى غير متاح."


def verify_lifecycle_denied(page, owner_url, report_path, image, expected_label):
    assert page.goto(owner_url+"/reports/").status==200
    assert expected_label not in page.content() and report_path not in page.content()
    for route in (report_path,report_path+"images/"+str(image)+"/",report_path+"pdf/",report_path+"xlsx/"):
        status,cache,name,_=fetch(page,route)
        assert status==404 and "no-store" in cache and name is None


def verify_lifecycle_visible(page, owner_url, report_path, image, title, expected_sha):
    assert page.goto(owner_url+"/reports/").status==200
    expect(page.get_by_role("link",name=title)).to_be_visible()
    assert page.goto(owner_url+report_path).status==200
    link=page.locator("#report_attachments a")
    expect(link).to_have_attribute("href",report_path+"images/"+str(image)+"/")
    with page.expect_download() as event:
        link.click()
    assert sha256(event.value.path().read_bytes()).hexdigest()==expected_sha
    for key,mime in (("pdf/","application/pdf"),
                     ("xlsx/","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")):
        code,cache,name,mimetype=fetch(page,report_path+key)
        assert code==200 and "no-store" in cache and name is not None and mimetype==mime


def exact_concurrent_replay(connection_factory, db, role, password, statement, params, expected):
    """Two real restricted connections, second observes first writer's lock."""
    with connection_factory(db,role,password) as first, connection_factory(
            db,db["USER"],db["PASSWORD"]) as observer, ThreadPoolExecutor(max_workers=1) as runner:
        observer.autocommit=True
        first.autocommit=False
        blocker=first.execute("SELECT pg_backend_pid()").fetchone()[0]
        assert str(first.execute(statement,params).fetchone()[0])==str(expected)

        def contender():
            with connection_factory(db,role,password) as other:
                return other.execute(statement,params).fetchone()[0]

        future=runner.submit(contender)
        deadline=monotonic()+4
        try:
            while monotonic()<deadline:
                if observer.execute("""SELECT EXISTS (SELECT FROM pg_stat_activity
                    WHERE %s=ANY(pg_blocking_pids(pid)))""",(blocker,)).fetchone()[0]:
                    break
                assert not future.done()
                sleep(.02)
            else:
                raise AssertionError("Expected synthetic replay to wait on the first connection")
        finally:
            first.commit()
        assert str(future.result(timeout=5))==str(expected)

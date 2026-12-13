"""Fresh Arabic Chromium contexts with a separate database observer."""
import os

from playwright.sync_api import expect, sync_playwright

from tests.c03_03.domain import digest
from .setup import VALUATION_SETUP, connect


def login(browser,actor):
    page = browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/P/MAIN/")
    return page


def shown(page,selector,text):
    expect(page.locator(selector)).to_contain_text(text)

def click(page,selector):
    with page.expect_response(lambda response:response.request.method=="POST") as result:
        page.locator("#command button").click()
    assert result.value.status==302
    rid = result.value.headers["x-receipt"]
    shown(page,selector,rid)
    return rid


def protected(db):
    tables = ("valuation","delivery","packet","covered","approval","claim","financial_review",
              "entitlement_event","action_log","replay","evidence_set")
    return digest([db.execute(f"SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1").fetchall()
                   for table in tables])


def journey(browser,db):
    before = protected(db)
    author,finance,director = [login(browser,u) for u in ("valuer","finance","director")]
    for actor in ("alternate","foreign","delegate"):
        page = login(browser,actor)
        assert page.goto("/P/MAIN/").status==403
        assert "3545" not in page.inner_text("body")
        page.context.close()
    assert director.goto("/T/MAIN/").status==403
    assert director.goto("/Q/MAIN/").status==403
    print("PASS CC09 project, party, PO and unauthorized manager refused")

    def cycle(code,expected):
        path = f"/P/{code}/"
        for page in (author,finance,director):
            assert page.goto(path).status==200
        assert not director.locator("#command").count() and not finance.locator("#command").count()
        for text in expected:
            shown(author,"#pending",text)
        draft = click(author,"#draft")
        finance.reload()
        shown(finance,"#draft",draft)
        review = click(finance,"#review")
        director.reload()
        shown(director,"#review",review)
        receipt = click(director,".history:last-of-type")
        director.reload()
        for text in (*expected,receipt):
            shown(director,".history:last-of-type",text)
        print("PASS",code,receipt,*expected)
        return receipt

    for text in ("4200.00","3545.00","1200.00","2026-12-24","2026-12-25","NET-1"):
        shown(author,"#origin",text)
    rid = cycle("MAIN",["W1/SITE","C1/SITE","ADV-2","4000.00","3405.00","-140.00","2345.00","2205.00",
                        "3900.00","195.00","105.00","250.00","100","50"])
    reopened = login(browser,"director")
    shown(reopened,".history",rid)
    assert not reopened.locator("#command").count()
    reopened.context.close()
    first = cycle("CHAIN",["18000.00","-2000.00","8000.00","12000.00","10000.00"])
    cycle("CHAIN",["16000.00","-2000.00","8000.00","10000.00"])
    shown(director,".history:first-of-type",first)
    shown(director,"#origin","20000.00")
    assert director.locator(".history").count()==2
    cycle("OVER",["6000.00","-14000.00","8000.00","زيادة مدفوعة للمراجعة 2000.00"])
    for code,reason in (("CLOSED","فترة مقفلة"),("HOLD","أثر مترابط")):
        author.goto(f"/P/{code}/")
        draft = click(author,"#draft")
        for page in (finance,director):
            page.goto(f"/P/{code}/")
            shown(page,"#draft",draft)
            for text in (reason,"-2000.00","2026-12-26"):
                shown(page,"#pending",text)
            assert not page.locator("#command,.history").count()
        print("PASS draft only",code,draft)
    rows = db.execute("""
        SELECT scope,version,details->'result'->>'due',details->'result'->>'balance',
               details->'result'->>'excess' FROM revision JOIN step USING(receipt,scope)
        WHERE scope LIKE 'P/%' ORDER BY scope,version
    """).fetchall()
    assert rows==[("P/SUB/CHAIN",1,"18000.00","10000.00","0.00"),
                  ("P/SUB/CHAIN",2,"16000.00","8000.00","0.00"),
                  ("P/SUB/MAIN",1,"3405.00","2205.00","0.00"),
                  ("P/SUB/OVER",1,"6000.00","0.00","2000.00")]
    assert protected(db)==before
    print("PASS CC01–08,12 PG readback",rows,"immutable digest",before)
    for page in (author,finance,director):
        page.context.close()


if not VALUATION_SETUP or not __debug__:
    raise SystemExit("isolated tests only")
with connect() as admin, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
        journey(browser,admin)

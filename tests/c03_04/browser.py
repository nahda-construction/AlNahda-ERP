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


def sources(db):
    return digest([db.execute(f"""
        SELECT to_jsonb(v)::text FROM {table} v WHERE project='P' ORDER BY 1
    """).fetchall() for table in ("valuation","delivery","packet","covered")])


def journey(browser,db):
    before = sources(db)
    director = login(browser,"director")
    finance = login(browser,"finance")
    shown(director,"#error","لم تتم المراجعة")
    assert director.locator("#command").count()==0
    origin = db.execute("SELECT receipt FROM valuation WHERE project='P' AND code='MAIN'").fetchone()[0]
    for page in (director,finance):
        for text in (origin,"P/SUB/MAIN/K1/ORDER","NET-1","4200.00","3545.00","6200.00",
                     "W1/SITE","W2/SITE","W3/SITE","S1"):
            shown(page,"#evidence",text)
    reviewed = click(finance,"#review")
    director.reload()
    shown(director,"#review",reviewed)
    approval = click(director,"#approved")
    director.context.close()
    director = login(browser,"director")
    shown(director,"#approved",approval)
    shown(director,"#approved","3545.00")
    shown(director,"#approved","2026-12-23")
    assert director.locator("#command").count()==0
    print("PASS CA01/02/03 reopened MAIN",origin,"review",reviewed,"decision",approval)
    for actor in ("foreign","alternate","delegate","valuer"):
        denied = login(browser,actor)
        assert denied.goto("/P/MAIN/").status==403
        body = denied.inner_text("body")
        assert origin not in body and approval not in body and "3545" not in body
        denied.context.close()
    assert director.goto("/Q/MAIN/").status==403
    print("PASS CA04 deny other party/project, PO and valuer")
    for code,reason in (("MISSING","لا تقييم"),("BEFORE","سابقة"),("BASIS","الصافي مجهول"),
                        ("PARTIAL","حجب المستخلص")):
        for page in (director,finance):
            page.goto(f"/P/{code}/")
            shown(page,"#error",reason)
            assert page.locator("#command, #approved").count()==0
            if code=="PARTIAL":
                shown(page,"#overlap","/W1")
                for part in ("W2","W3","STAGE"):
                    shown(page,"#preserved","/"+part)
    finance.goto("/P/CENT/")
    click(finance,"#review")
    director.goto("/P/CENT/")
    standalone = click(director,"#approved")
    shown(director,"#approved","0.33")
    assert standalone!=approval
    print("PASS CA05/06 partial W1 blocks entire sheet; W2,W3,STAGE preserved; independent CENT only")
    rows = db.execute("""
        SELECT v.code,e.gross,e.net,count(c.work),a.approved_at>=f.reviewed_at,
               e.recorded_at>=a.approved_at
        FROM valuation v JOIN financial_review f ON f.origin=v.receipt
        JOIN approval a ON a.origin=v.receipt JOIN entitlement_event e ON e.decision=a.receipt
        JOIN claim c ON c.decision=e.decision WHERE v.project='P'
        GROUP BY v.code,e.decision,a.origin,f.origin ORDER BY v.code
    """).fetchall()
    assert [(x,str(y),str(z),n,t,u) for x,y,z,n,t,u in rows]==[
        ("CENT","0.33","0.33",1,True,True),("MAIN","4200.00","3545.00",4,True,True)]
    assert sources(db)==before
    tables = {t for t, in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
    lab = {"access_right","packet","valuation","covered","delivery","mandate","financial_review",
           "approval","entitlement_event","claim","action_log","replay"}
    assert {t for t in tables if not t.startswith(("django_","auth_"))}==lab
    print("PASS CA12 PG readback",rows,"unchanged source digest",before,"no business tables")
    director.context.close()
    finance.context.close()


if not VALUATION_SETUP or not __debug__:
    raise SystemExit("isolated tests only")
with connect() as admin, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
        journey(browser,admin)

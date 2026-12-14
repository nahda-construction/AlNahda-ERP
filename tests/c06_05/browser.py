"""Fresh HTTP sessions and an independent PG observer for results and revocation."""
import os
from playwright.sync_api import expect, sync_playwright
from .check import connect, VALUATION_SETUP, scalar, denial
def login(browser,actor,allowed=True):
    page=browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    with page.expect_response(lambda r:r.request.method=="GET" and r.url.endswith("/")) as result:
        page.locator("button").click()
    assert result.value.status==(200 if allowed else 403),(actor,result.value.status,result.value.text()[:150])
    return page


def form(page, selector="#decision"):
    return page.locator(selector).evaluate("e=>Object.fromEntries(new FormData(e))")


def post(page, data, expected):
    response=page.request.post(page.url,form=data,max_redirects=0)
    assert response.status==expected,(response.status,response.text()[:200])
    return response.headers.get("x-receipt")


def click(page, selector="#decision"):
    with page.expect_response(lambda r:r.request.method=="POST") as result:
        page.locator(selector+" button").click()
    response=result.value
    assert response.status==302,(response.status,response.text()[:200])
    page.wait_for_load_state()
    return response.headers["x-receipt"]


def journey(browser,db):
    accountant,manager,limited=[login(browser,u) for u in ("acc-preparer","acc-approver","restricted")]
    login(browser,"acc-outsider",False)
    assert limited.locator("article").count()==0
    limited.goto("/?period=12")
    expect(limited.locator("article")).to_contain_text("P-A")
    assert "DEMO-B" not in limited.inner_text("body") and not limited.locator("#trial").count()
    assert manager.request.get("/?period=13").status==409
    manager.fill("[name=reason]","فحص")
    post(manager,form(manager),409)
    print("CL13/15/18 no company data, outsider 403, incomplete year and unreviewed close 409")
    for i in range(1,14):
        path=f"/?period={i}"
        assert accountant.goto(path).status==200
        for key,value in zip(("input","output","withheld","recoverable"),("1200","0","NA","350"),strict=True):
            accountant.fill(f"[name={key}]",value)
            accountant.fill(f"[name={key}_ref]","LAB-"+key)
        accountant.fill("[name=reason]","تطابق الأصول")
        review=form(accountant)
        if i==1:
            for mismatch in (dict(output="NA"),dict(input_ref=""),dict(input_at="2027-01-01"),dict(input_version="V9"),dict(token="stale"),dict(op="close")):
                post(accountant,review|mismatch,409)
        reviewer_receipt=click(accountant)
        assert post(accountant,review,302)==reviewer_receipt
        assert manager.goto(path).status==200
        expect(manager.locator("#history")).to_contain_text(reviewer_receipt)
        manager.fill("[name=reason]","اعتماد المطابقة")
        close=form(manager)
        assert close["token"]==review["token"]
        if i==12:
            post(manager,close|dict(token="old"),409)
            expect(manager.locator("#position")).to_contain_text("970000")
            expect(manager.locator("#position")).to_contain_text("870000")
            expect(manager.locator("#position")).to_contain_text("100000")
            expect(manager.locator("#performance")).to_contain_text("-130000")
            expect(manager.locator("#performance")).to_contain_text("-30000")
            expect(manager.locator("#centers")).to_contain_text("DEMO-A/P-A")
            assert "2026-11-30" in manager.inner_text("body") and "2026-12-02" in manager.inner_text("body")
            # Two actual HTTP workers race to seal the same reviewed report.
            result=manager.evaluate("""async () => Promise.all([0,1].map(async () => {
              let r=await fetch(location.href,{method:'POST',body:new FormData(document.querySelector('#decision'))});
              return r.status
            }))""")
            assert result==[200,200],result
            manager.reload()
            receipt=post(manager,close,302)
        else:
            receipt=click(manager)
        expect(manager.locator("#history")).to_contain_text(receipt)
        assert post(manager,close,302)==receipt
        if i>=12:
            assert manager.locator("#totals td").all_text_contents()==[
                "1000000","1000000","330000","330000","1100000","1100000"]
            print("CL05/10–12/16/18",i,receipt,manager.inner_text("#position"),manager.inner_text("#performance"))
        if i==12:
            december=(manager.inner_text("#trial"),manager.inner_text("#seal"),receipt)
        assert scalar(db,"select count(*) from cl_event")==2*i
    assert scalar(db,"select count(*) from cl_calendar where closed")==12
    assert scalar(db,"select count(*) from accounting_analysiscutoff where sealed")==12
    denial(db,"update accounting_analysiswindow set closed=false where closed","23514")
    accountant.goto("/?period=12")
    accountant.fill("#reverse [name=reason]","وثيقة العكس R1")
    prepare=form(accountant,"#reverse form")
    print("CL19 submitted",click(accountant,"#reverse form"))
    manager.goto("/?period=12")
    old=form(manager,"#reverse form")
    reversal=click(manager,"#reverse form")
    expect(manager.locator("#reverse")).to_contain_text("رصيد المورد 0")
    post(manager,old,409)
    reverse_id=scalar(db,"select id::text from accounting_ledgerposting where reversal_of_id is not null")
    post(accountant,prepare|dict(token=reverse_id),409)
    limited.reload()
    expect(limited.locator("article")).to_have_count(1)
    assert "2027-01-02" not in limited.inner_text("body")
    assert scalar(db,"select count(*) from accounting_reversalintent")==1
    assert scalar(db,"select count(*) from accounting_ledgerposting")==2
    assert scalar(db,"select count(*) from accounting_cutoffposting")==1
    assert scalar(db,"select count(*) from accounting_cutoffpayable")==1
    assert scalar(db,"select sum(signed_amount) from accounting_suppliermovement")==0
    assert scalar(db,"select entry_date::text from accounting_ledgerposting where reversal_of_id is not null")=="2027-01-02"
    fresh=login(browser,"acc-preparer")
    fresh.goto("/?period=12")
    assert (fresh.inner_text("#trial"),fresh.inner_text("#seal"))==december[:2]
    expect(fresh.locator("#history")).to_contain_text(december[2])
    db.execute("update auth_user set is_active=false where username='acc-approver'")
    assert manager.request.get("/?period=12").status==403
    assert scalar(db,"select count(*) from cl_event")==26
    print("CL17/19–22 previous seal",december[1],"reversal",reversal,"26 events, 12 cuts, revoked 403")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
                env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ}) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

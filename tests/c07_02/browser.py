"""Two projects in one real Chromium journey. Database observations use another connection."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from playwright.sync_api import expect,sync_playwright

from .check import (A,B,Conflict,Denied,approval_waits,command,counts,race_refusal,
                    refused,submit,upstream,waiters)
from .service import authorize,history,ticket
from .setup import connect,VALUATION_SETUP


def login(browser,name,code=A):
    page = browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(12000)
    page.goto("/login/")
    page.fill("[name=username]",name)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/DEMO-A/")
    if code!=A:
        assert page.goto("/"+code+"/").status==200
    return page


def click(page,slot,phase,*,reject=False,**inputs):
    form = page.locator("#cmd-"+slot+"-"+phase)
    for key,value in inputs.items():
        form.locator("[name="+key+"]").fill(value)
    data = {k:form.locator("[name="+k+"]").input_value() for k in ("key","token","slot","phase")}
    with page.expect_response(lambda r:r.request.method=="POST") as event:
        form.locator("button").click()
    if reject:
        assert event.value.status==409
        expect(page.locator("body")).to_contain_text("يتجاوز متاح الأصل")
        return
    assert event.value.status==302,(event.value.status,page.inner_text("body")[:160])
    receipt = event.value.headers["x-receipt"]
    expect(page.locator("#event-"+slot+"-"+phase)).to_contain_text(receipt)
    return receipt,data|inputs


def compete(ready,rival):
    with connect() as admin,ThreadPoolExecutor(1) as pool:
        with admin.transaction():
            admin.execute("SELECT project FROM claim_gate FOR UPDATE")
            ready.set()
            waiters(admin,1)
            competing = pool.submit(submit,A,"manager",rival)
            waiters(admin,2)
        with refused(Conflict):
            competing.result()


def balance(page,ref,*values):
    cells = page.locator("#balance-"+ref+" td").all_inner_texts()
    assert cells==[ref]+[f"{n}.00" for n in values],cells


def journal(admin):
    return dict(admin.execute("SELECT origin,amount FROM allocation"))


def journey(browser,admin):
    start = upstream(admin)
    maker,checker,manager,viewer = [login(browser,name) for name in ("maker","checker","manager","inspector")]
    assert viewer.locator("[id^=cmd-]").count()==0
    assert viewer.goto("/DEMO-B/?archive=1").status==403
    balance(maker,"I1",11700,7000,4700)
    balance(maker,"I2",1700,0,1700)
    click(maker,"multi","draft",I1="5000",I2="600",reject=True)
    assert counts(admin)==(0,0,0)
    maker.goto("/DEMO-A/")
    click(maker,"multi","draft",I1="4700",I2="600")
    click(maker,"rival","draft",I1="3000",I2="")
    checker.reload()
    click(checker,"multi","review")
    click(checker,"rival","review")
    balance(checker,"I1",11700,7000,4700)
    assert counts(admin)==(4,0,4)
    with connect(True) as web:
        approval_waits(admin,command(web,A,"manager","multi"))
        rival = command(web,A,"manager","rival")
    manager.reload()
    ready = Event()
    with ThreadPoolExecutor(1) as pool:
        conflict = pool.submit(compete,ready,rival)
        assert ready.wait(5)
        approval,request = click(manager,"multi","approve")
        conflict.result()
    assert counts(admin)==(5,2,5)
    assert submit(A,"manager",request)==approval
    assert submit(A,"manager",dict(request,key=uuid4().hex))==approval
    click(manager,"rival","approve",reject=True)
    manager.goto("/DEMO-A/")
    balance(manager,"I1",11700,11700,0)
    balance(manager,"I2",1700,600,1100)
    first,issue = click(manager,"multi","issue")
    assert submit(A,"manager",dict(issue,key=uuid4().hex))==first
    assert journal(admin)=={"I1":4700,"I2":600}
    doc = manager.locator("#event-multi-issue")
    expect(doc.locator(".summary")).to_contain_text("السابق 7000.00 · الحالي 5300.00 · التراكمي 12300.00")
    for ref,tail in (("I1",["7000.00","4700.00","11700.00"]),("I2",["0.00","600.00","600.00"])):
        assert doc.locator(".line-"+ref+" td").all_inner_texts()[-3:]==tail
    doc.locator("summary").click()
    for link in ("USE1","USE2","VOID","OWNER-PAID"):
        expect(doc.locator("pre")).to_contain_text(link)
    print("CL02/03 PASS 5000 held, rival 3000 held after 4700+600, A approval/issue",approval,first)

    for page in (maker,checker,manager):
        page.goto("/DEMO-B/")
    balance(maker,"MEASURE",8000,10000,0)
    expect(maker.locator("#prior")).to_contain_text("delegate-B")
    with connect(True) as web:
        notice = command(web,B,"maker","objection")
    race_refusal(admin,B,"maker",notice,"UPDATE exposure SET valid=false",
                 "UPDATE exposure SET valid=true",Conflict)
    click(maker,"objection","assign")
    handler = login(browser,"handler",B)
    expect(handler.locator("#event-objection-assign")).to_contain_text("handler")
    click(handler,"objection","reply",reply="تمت مطابقة دليل التصحيح")
    before = counts(admin)
    admin.execute("UPDATE claim_access SET duty='review',generation=gen_random_uuid() WHERE actor='handler'")
    handler.reload()
    assert handler.locator("#cmd-objection-close").count()==0
    with connect(True) as web,web.transaction():
        pid,anchor,duty,grant = authorize(web,B,"handler")
        assert duty=="review"
        token = ticket(B,"handler",grant,anchor,"objection","close",history(web,pid))
    with refused(Denied):
        submit(B,"handler",dict(slot="objection",phase="close",key=uuid4().hex,token=token))
    assert counts(admin)==before
    print("CL04 respondent with new review grant denied closure, unchanged",before)
    checker.reload()
    click(checker,"objection","close")
    expect(checker.locator("#event-objection-close")).to_contain_text("مغلق")
    expect(checker.locator("#event-objection-reply")).to_contain_text("2026-03-02")
    assert journal(admin)=={"I1":4700,"I2":600}
    maker.reload()
    click(maker,"correction","draft",reason="تصحيح الحصر المؤيد")
    checker.reload()
    click(checker,"correction","review")
    manager.reload()
    with connect(True) as web:
        correction = command(web,B,"manager","correction")
    race_refusal(admin,B,"manager",correction,"UPDATE exposure SET valid=false",
                 "UPDATE exposure SET valid=true",Conflict)
    approved,request = click(manager,"correction","approve")
    assert submit(B,"manager",request)==approved
    assert journal(admin)=={"I1":4700,"I2":600,"MEASURE":-2000}
    balance(manager,"MEASURE",8000,8000,0)
    second,reissue = click(manager,"correction","issue")
    assert submit(B,"manager",reissue)==submit(B,"manager",dict(reissue,key=uuid4().hex))==second
    assert counts(admin)==(13,3,16),counts(admin)
    print("CL04/05 objection replied and closed. B one -2000 allocation only",approved,second)

    # Disable current eligibility independently of the persisted issue and its readers.
    admin.execute("UPDATE exposure SET valid=false")
    admin.execute("UPDATE envelope SET valid=false")
    assert manager.reload().status==409
    assert manager.goto("/DEMO-B/?archive=1").status==200
    historical = manager.locator("#event-correction-issue")
    expect(historical).to_contain_text("B-20/2")
    expect(historical).to_contain_text("الأصل B-20 / 1")
    expect(historical.locator(".summary")).to_contain_text("السابق 10000.00 · الحالي -2000.00 · التراكمي 8000.00")
    admin.execute("DELETE FROM claim_access WHERE actor='manager'")
    assert manager.reload().status==403
    with refused(Denied):
        submit(B,"manager",reissue)
    assert viewer.goto("/DEMO-A/?archive=1").status==200
    expect(viewer.locator("#event-multi-issue")).to_contain_text(first)
    admin.execute("UPDATE exposure SET valid=true")
    admin.execute("UPDATE envelope SET valid=true")
    assert start==upstream(admin)
    assert counts(admin)==(13,3,16)
    print("CL06/07 archive under current grant, identical upstream",start,"events/allocations/keys",counts(admin))


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
            env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
        ) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

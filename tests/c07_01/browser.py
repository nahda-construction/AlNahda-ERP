"""Complete isolated Chromium journey with independent PostgreSQL readback."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from playwright.sync_api import expect, sync_playwright
from .check import A,B,counts,form,submit,waiters,refused
from .service import Denied
from .setup import VALUATION_SETUP, connect



def login(browser,actor):
    page = browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(12000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/DEMO-A/")
    return page




def compete(ready):
    with connect() as admin,connect(True) as peer,ThreadPoolExecutor(1) as pool:
        data = form(peer,B,"peer")
        with admin.transaction():
            admin.execute("SELECT project FROM envelope FOR UPDATE")
            ready.set()
            waiters(admin,1)
            result = pool.submit(submit,B,"peer",data)
            waiters(admin,2)
        return result.result()


def click(page):
    with page.expect_response(lambda r:r.request.method=="POST") as event:
        page.locator("#freeze button").click()
    assert event.value.status==302
    receipt = event.value.headers["x-receipt"]
    expect(page.locator("#receipt")).to_contain_text(receipt)
    return receipt


def values(page,key,expected):
    cells = page.locator("#"+key+" td").all_inner_texts()
    assert cells[0]==key.split("-",1)[1]
    assert cells[-len(expected):]==[f"{n}.00" for n in expected],cells
    print(key,*cells[1:])


def journey(browser,admin):
    viewer = login(browser,"viewer")
    assert viewer.locator("#freeze").count()==0
    assert viewer.goto("/DEMO-B/").status==403
    p = login(browser,"recorder")
    values(p,"row-I1",[10000,10000,1700,11700,0,7000,0,4700,0])
    values(p,"row-I2",[0,10000,1700,1700,0,0,0,1700,0])
    values(p,"row-I3",[2000,2000,200,2200,0,0,0,2200,0])
    for amount,status in (("5000",409),("4700",200)):
        p.goto("/DEMO-A/")
        p.select_option("select","I1")
        p.fill("[name=amount]",amount)
        with p.expect_response(lambda r:"amount=" in r.url) as result:
            p.locator("#limit button").click()
        assert result.value.status==status
        expect(p.locator("body")).to_contain_text("يتجاوز المتاح" if status==409 else "ضمن المتاح بلا حجز")
    assert counts(admin)==(0,0,0)
    a = click(p)
    assert click(p)==a
    p.goto("/DEMO-B/")
    for key,expected in {
        "DUAL":[1240,0,0,1240,0],
        "OTHER":[11200,0,0,11200,0],"FIX":[2320,0,0,2320,0],"BAND":[2160,0,0,2160,0],
        "UNIT":[60000,35000,0,25000,0],"SECOND":[1000,0,0,1000,0],
        "LUMP":[250000,100000,0,150000,0],"DES":[40000,0,0,40000,0],
        "SUP":[15000,0,0,15000,0],"PM":[17000,0,0,17000,0],
        "MIX":[60000,0,0,60000,0],"CHANGE":[41000,30000,3000,14000,0],
        "SWITCH":[388000,300000,0,88000,0],"CORR":[10000,10000,-2000,0,2000],
        "PRE":[200000,0,0,200000,0],
    }.items():
        values(p,"total-"+key,expected)
    values(p,"row-FIRST",[300000,0,300000,0,0,0])
    values(p,"row-EXT",[88000,0,0,0,88000,0])
    values(p,"row-OLD",[30000,0,30000,3000,3000,0])
    values(p,"row-NEW",[11000,0,0,0,11000,0])
    values(p,"row-B-freight",[0]*9)
    values(p,"row-ADV",[0,0,0,200000,200000,0,0,200000,0])
    expect(p.locator("#mixed")).to_contain_text("77000.00")
    p.locator("#doc-RETRO summary").click()
    expect(p.locator("#doc-RETRO pre")).to_contain_text("AM-2")
    ready = Event()
    with ThreadPoolExecutor(1) as pool:
        race = pool.submit(compete,ready)
        assert ready.wait(5)
        b = click(p)
        assert race.result()==b!=a
    assert click(p)==b
    before = counts(admin)
    assert before==(2,28,5),before
    admin.execute("DELETE FROM mandate WHERE actor='recorder'")
    assert p.reload().status==403
    with refused(Denied):
        submit(B,"recorder",{})
    peer = login(browser,"peer")
    expect(peer.locator("#receipt")).to_contain_text(a)
    peer.goto("/DEMO-B/")
    expect(peer.locator("#receipt")).to_contain_text(b)
    assert counts(admin)==before
    print("PASS CTR01-17 one packet per project, rights, transport",before,"receipts",a,b)


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
            env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
        ) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

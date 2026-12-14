"""Authenticated browser journey against two sync workers."""
import os
from playwright.sync_api import expect, sync_playwright
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from .check import connect, VALUATION_SETUP, scalar, counts, refused_allocation
from .source import digest
from .check import controls, competing
from tests.c06_02.browser import login


def submit(page,code,phase,db=None):
    assert page.goto("/").status==200
    form=page.locator("#"+code+" form")
    form.locator("[name=reason]").fill("مستند التصحيح "+code)
    data=form.evaluate("e=>Object.fromEntries(new FormData(e))")
    assert data["phase"]==phase
    if code=="MOVE" and phase=="approve":
        controls(page,db,data)
        competing(page,code)
        key,receipt=db.execute("select request_key,receipt from cr_history where code='MOVE' and step='approve'").fetchone()
        data["key"]=key.hex
        receipt=str(receipt)
        page.reload()
    else:
        with page.expect_response(lambda r:r.request.method=="POST") as saved:
            form.locator("button").click()
        assert saved.value.status==302,(code,phase,saved.value.status,saved.value.text()[:200])
        receipt=saved.value.headers["x-receipt"]
    expect(page.locator("#"+code)).to_contain_text(receipt)
    replay=page.request.post("/",form=data,max_redirects=0)
    assert replay.status==302 and replay.headers["x-receipt"]==receipt
    assert page.request.post("/",form=data|dict(key=uuid4().hex),max_redirects=0).status==409
    print(code,phase,receipt)
    return receipt


def read(page,code,step):
    r=page.request.get(f"/history/{code}/{step}/")
    assert r.status==200 and digest(r.body())==r.headers["x-seal"]
    return r.body(),r.json()


def journey(browser,db):
    maker,manager,accountant,limited=[login(browser,u) for u in ("operator","manager","accountant","limited")]
    login(browser,"outside",False)
    expect(limited.locator("#COMPANY")).to_have_count(0)
    assert limited.request.get("/history/COMPANY/original/").status==403
    expect(maker.locator("#shared")).to_contain_text("30000")
    originals={c:read(maker,c,"original") for c in ("MOVE","CLOSED","VALUE","FEE","BILL","COMPANY")}
    for code,expected,delta in [
        ("MOVE",{"CR-A":2500000,"CR-B":3500000,"pool":0},0),
        ("VALUE",{"CR-A":2000000,"CR-B":2800000,"pool":0},-1200000),
        ("BILL",{"pool":10300},300),
        ("CLOSED",{"CR-A":2500000,"CR-B":3500000,"pool":0},0),
        ("COMPANY",{"P1":600000,"P2":600000},0),
        ("FEE",{"CR-A":300000,"CR-B":700000,"pool":0},0)]:
        submit(maker,code,"prepare")
        if code=="CLOSED":
            manager.reload()
            expect(manager.locator("#CLOSED form")).to_have_count(0)
            submit(accountant,code,"permit")
        receipt=submit(manager,code,"approve",db)
        body,report=read(manager,code,"approve")
        assert report["after"]==expected and report["value"]==delta and report["receipt"]==receipt
        assert report["origin"]==originals[code][1]["source"]
        assert sum(report["changes"].values())==delta
        expect(manager.locator("#"+code+" .net")).to_have_text(str(sum(expected.values())))
        if code=="MOVE":
            moved=body
        if code=="CLOSED":
            assert scalar(db,"""SELECT count(*) FROM costing_costeffect e
                JOIN costing_analysiswindow w ON w.id=e.window_id
                JOIN costing_periodauthorization a ON a.request_id=e.request_id AND a.window_id=w.id
                WHERE e.id=%s AND e.performance_date='2026-10-20' AND w.starts_on='2026-11-01'
                    AND e.classification='SETTLEMENT' AND e.amount=0""",[report["effect"]])==1
        if code=="FEE":
            assert report["origin"]["right"]["entitlement"]==1170000
        if code=="VALUE":
            with ThreadPoolExecutor(1) as pool:
                pool.submit(refused_allocation,code).result()
        print("CR",code,digest(body),report["before"],report["changes"],report["after"])
    assert read(manager,"MOVE","approve")[0]==moved
    for code,(raw,_) in originals.items():
        assert read(manager,code,"original")[0]==raw
    db.execute("update cr_source set active=false where code='CLOSED'")
    assert read(manager,"CLOSED","original")[0]==originals["CLOSED"][0]
    db.execute("update auth_user set is_active=false where username='manager'")
    assert manager.request.get("/history/CLOSED/approve/").status==403
    assert scalar(db,"select count(*) from cr_history")==13
    assert scalar(db,"select count(*) from accounting_ledgerposting")==0
    assert scalar(db,"select count(*) from ce_effect")==2
    assert scalar(db,"select count(*) from costing_serviceaccrualcandidate")==4
    print("CR11 constant archive",digest(originals["CLOSED"][0]),counts(db))
if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
                env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ}) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

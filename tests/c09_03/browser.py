"""Complete isolated Chromium journey with independent PostgreSQL readback."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from .check import PROJECT, command, refused, submit, supersession_first
from .service import Conflict, Denied
from .evidence import sha256
from .setup import VALUATION_SETUP, connect


def login(browser,actor):
    page = browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(12000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/DEMO-B/")
    return page


def shown(page,selector,text):
    expect(page.locator(selector)).to_contain_text(text)


def click(page,action,reason=None,error=None):
    form = page.locator("#cmd-"+action)
    if reason is not None:
        form.locator("[name=reason]").fill(reason)
    with page.expect_response(lambda r:r.request.method=="POST") as result:
        form.locator("button").click()
    response = result.value
    if error:
        assert response.status==409,(response.status,action)
        shown(page,"body",error)
        page.goto("/DEMO-B/")
        return
    assert response.status==302,(action,response.status,page.inner_text("body")[:120])
    rid = response.headers["x-receipt"]
    shown(page,"#event-"+action,rid)
    return rid


def compete(ready,rival):
    # Hold the row until both the real browser and a second authorized actor queue.
    with connect() as db, ThreadPoolExecutor(1) as pool:
        with db.transaction():
            db.execute("SELECT project FROM dossier FOR UPDATE")
            ready.set()
            for count in (1,2):
                for _ in range(800):
                    db.execute("SELECT pg_stat_clear_snapshot()")
                    if db.execute("""
                        SELECT count(*) FROM pg_stat_activity WHERE usename='valuation_web'
                            AND wait_event_type='Lock' AND query LIKE '%FROM dossier%FOR UPDATE%'
                    """).fetchone()[0]>=count:
                        break
                    sleep(.01)
                else:
                    raise AssertionError("expected competing PostgreSQL wait")
                if count==1:
                    future = pool.submit(submit,rival,"deputy")
        with refused():
            future.result()


def journey(browser,admin):
    manager = login(browser,"manager")
    engineer = login(browser,"engineer")
    crew = login(browser,"crew")
    auditor = login(browser,"auditor")
    finance = login(browser,"controller")
    outside = login(browser,"outside")
    assert outside.goto("/DEMO-B/").status==403
    assert outside.request.get("/DEMO-B/files/punch/").status==403
    assert crew.request.get("/DEMO-B/files/punch/").status==403
    assert manager.request.get("/DEMO-A/").status==403
    shown(manager,"#project","DEMO-C-B")
    shown(manager,"#scopeA","بلا ضمان")
    shown(manager,"#scopeB","بانتظار الشهادة")
    click(manager,"stop","","سبب")
    click(manager,"stop","انتظار الموافقة")
    click(manager,"acceptA",error="متوقف")
    click(manager,"resume","ورود الموافقة")
    a = click(manager,"acceptA")
    manager.reload()
    shown(manager,"#event-acceptA",a)
    shown(manager,"#scopeA","2027-06-16")
    shown(manager,"#scopeB","مفتوح")
    assert manager.request.get("/DEMO-B/files/B-test/").status==403
    engineer.reload()
    click(engineer,"note")
    click(engineer,"file",error="غير مكتمل")
    manager.reload()
    click(manager,"acceptB",error="ب غير صادر")
    admin.execute("UPDATE dossier SET b_ready=true")
    click(manager,"acceptB",error="تغير الدليل")
    b = click(manager,"acceptB")
    shown(manager,"#scopeB","2027-03-19")
    shown(manager,"#issue","مفتوحة")
    shown(manager,"#event-acceptA",a)
    print("PASS H01/02/08 linked scopes, partial A then independent B",a,b)
    engineer.reload()
    click(engineer,"file",error="غير مكتمل")
    crew.reload()
    click(crew,"repair")
    shown(crew,"#issue","بانتظار التحقق")
    admin.execute("UPDATE duty SET role='verify' WHERE actor='crew'")
    crew.reload()
    click(crew,"verify",error="مستقل")
    admin.execute("UPDATE duty SET role='repair' WHERE actor='crew'")
    auditor.reload()
    click(auditor,"verify")
    shown(auditor,"#issue","تم التحقق")
    manual = admin.execute("DELETE FROM asset WHERE code='B-manual' RETURNING payload").fetchone()[0]
    engineer.reload()
    click(engineer,"file",error="ملف مفقود")
    admin.execute("INSERT INTO asset VALUES('B-manual',%s)",(manual,))
    click(engineer,"file")
    annex = admin.execute("SELECT annex FROM dossier").fetchone()[0]
    for key,meta in annex["files"].items():
        result = engineer.request.get("/DEMO-B/files/"+key+"/")
        assert result.status==200 and sha256(result.body()).hexdigest()==meta["sha"]
    manager.reload()
    tech = click(manager,"technical")
    shown(manager,"#state","فني مغلق")
    print("PASS H03/04 issue, image, repair, independent verification, missing manual and",
          len(annex["files"]),"protected originals",tech)
    engineer.reload()
    click(engineer,"ticket")
    crew.reload()
    click(crew,"job")
    shown(crew,"#event-job","1200.00 EGP")
    shown(crew,"#event-job","احتمال")
    manager.reload()
    click(manager,"financial",error="4000.00")
    shown(manager,"#state","مالي مفتوح")
    shown(manager,"#event-technical",tech)
    finance.reload()
    click(finance,"clear",error="4000.00")
    admin.execute("UPDATE dossier SET latest=2")
    click(finance,"clear",error="تغير الدليل")
    shown(finance,"#cut","SET-01")
    click(finance,"clear")
    admin.execute("UPDATE dossier SET b_ready=false")
    manager.reload()
    click(manager,"financial",error="سُحب دليل")
    admin.execute("UPDATE dossier SET b_ready=true")
    manager.reload()
    fin = click(manager,"financial")
    shown(manager,"#state","مالي مغلق")
    print("PASS H05/06 warranty 1200 separate, 4000 blocked → allocated zero",fin)
    click(manager,"reopen","","سبب")
    with connect(True) as db,db.transaction():
        rival = command(db,"reopen","deputy","مراجعة بديلة")
    data = {key:manager.locator(f"#cmd-reopen [name={key}]").input_value()
            for key in ("request","action","token")}
    data["reason"]="فحص تسليم إضافي"
    ready = Event()
    with ThreadPoolExecutor(1) as pool:
        race = pool.submit(compete,ready,rival)
        assert ready.wait(5)
        receipt = click(manager,"reopen",data["reason"])
        race.result()
    shown(manager,"#state","أعيد الفتح")
    assert submit(data)==submit(dict(data,request=uuid4().hex))==receipt
    with refused(Conflict):
        submit(dict(data,reason="أمر مختلف"))
    admin.execute("DELETE FROM duty WHERE actor='manager'")
    assert manager.reload().status==403
    with refused(Denied):
        submit(data)
    deputy = login(browser,"deputy")
    for key,ref in (("technical",tech),("financial",fin),("reopen",receipt)):
        shown(deputy,"#event-"+key,ref)
    history = dict(admin.execute("SELECT action,details FROM milestone ORDER BY seq").fetchall())
    assert len(history)==14 and history["reopen"]["links"]=={"technical":tech,"financial":fin}
    assert history["file"]["links"]["acceptA"]==a and history["file"]["links"]["acceptB"]==b
    assert history["job"]["cost"]=="1200.00" and len(history["file"]["manifest"])==12
    assert history["financial"]["cut"]==admin.execute("SELECT seal FROM certified_cut WHERE seq=2").fetchone()[0]
    print("PASS H07/09 one reopening, two lock waits, two original receipts, PG history",receipt)
    for page in (manager,engineer,crew,auditor,finance,outside,deputy):
        page.context.close()


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
            env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
        ) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)
            supersession_first(admin)

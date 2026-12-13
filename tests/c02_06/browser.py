"""Fresh Arabic Chromium contexts with a separate database observer."""
import os

from playwright.sync_api import expect, sync_playwright

from psycopg.types.json import Jsonb

from .fixtures import late_credit
from .setup import RETURNS_SETUP, connect


def login(browser,actor):
    page = browser.new_context(base_url=os.environ["RETURNS_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["RETURNS_PASSWORD"])
    page.locator("button").click()
    expect(page.locator("#totals")).to_contain_text("المقيد")
    return page


def visit(page,lot):
    assert page.goto(f"/P/{lot}/").status==200


def shown(page,selector,text):
    expect(page.locator(selector)).to_contain_text(text)


def send(page,selector,refusal=None):
    with page.expect_response(lambda r:r.request.method=="POST") as response:
        page.locator(selector+" button").click()
    if refusal:
        assert response.value.status==409
        shown(page,"body",refusal)
        print("PASS refusal",refusal)
        return
    assert response.value.status==302, response.value.status
    receipt = response.value.headers["x-receipt"]
    shown(page,"body",receipt)
    print("PASS",page.url.split("/")[-2],selector,receipt[:12])
    return receipt


def prepare(page,lot,key,refusal=None):
    visit(page,lot)
    page.select_option("[name=document]",key)
    page.fill("[name=reason]","محضر المعاينة المؤيد")
    page.fill("[name=follower]","مشرف الموقع")
    return send(page,"#prepare",refusal)


def process(staff,manager,lot,key):
    rid = prepare(staff,lot,key)
    visit(manager,lot)
    entry = "#entry-"+key
    for text in (rid,"مشرف الموقع","معلقة دون تحميل","محضر المعاينة"):
        shown(manager,entry,text)
    if lot=="DAMAGE":
        shown(manager,"#totals","المقيد 20 · القيمة 2200.00 · المحجوز 2 · المتاح 18")
    return send(manager,"#approve-"+key)


def journey(browser,admin):
    staff,manager,other,foreign,remote = [login(browser,n) for n in
                                          ("keeper","manager","second","outsider","remote")]
    for page in (other,foreign,remote):
        assert page.goto("/P/WORK/").status==403
    shown(staff,"#totals","المقيد 20 · القيمة 2200.00")
    shown(staff,"#item","تكلفة البند 400.00")
    did = process(staff,manager,"WORK","BACK")
    shown(manager,"#totals","المقيد 22 · القيمة 2400.00")
    shown(manager,"#item","تكلفة البند 200.00 · المتوسط 109.0909")
    fresh = login(browser,"keeper")
    shown(fresh,"#entry-BACK",did)
    prepare(staff,"WORK","OVER","تجاوز المتبقي")
    process(staff,manager,"WORK","REST")
    shown(manager,"#totals","المقيد 24 · القيمة 2600.00")
    shown(manager,"#item","تكلفة البند 0.00")
    prepare(staff,"SERIAL","WRONG","القطعة المصروفة نفسها")
    process(staff,manager,"SERIAL","BACK")
    shown(manager,"#totals","المقيد 2 · القيمة 27000.00")
    shown(manager,"#item","U1، U2")
    for lot,difference in (("VENDOR","40.00"),("NEG","-20.00"),("EVEN","0.00"),
                           ("LATE",None),("FULL","200.00")):
        shipment = process(staff,manager,lot,"SHIP")
        expected = "10 · القيمة 1100.00" if lot=="FULL" else "18 · القيمة 1980.00"
        shown(manager,"#totals",expected)
        shown(manager,"#entry-SHIP","الفرق غير محدد")
        if difference:
            process(staff,manager,lot,"NOTE")
            shown(manager,"#entry-NOTE",shipment)
            shown(manager,"#entry-NOTE","فرق للمراجعة "+difference)
            shown(manager,"#totals",expected)
            if lot=="VENDOR":
                shown(manager,"#entry-NOTE","إشعار 260")
                prepare(staff,lot,"OVER","تجاوز المقبول المفوتر")
                rest = process(staff,manager,lot,"REST")
                process(staff,manager,lot,"NOTE2")
                shown(manager,"#entry-NOTE2",rest)
                shown(manager,"#entry-NOTE2","فرق للمراجعة 160.00")
                shown(manager,"#totals","10 · القيمة 1100.00")
    # The fixture owner delivers a separate note only after the posted exit was observed.
    assert admin.execute("""
        UPDATE book SET evidence=jsonb_set(evidence,'{docs,NOTE}',%s), revision=revision+1
        WHERE project='P' AND lot='LATE' AND NOT (evidence->'docs' ? 'NOTE')
    """,(Jsonb(late_credit("P")),)).rowcount==1
    process(staff,manager,"LATE","NOTE")
    shown(manager,"#entry-NOTE","فرق للمراجعة 40.00")
    shown(manager,"#totals","18 · القيمة 1980.00")
    print("PASS late credit after independent shipment, stock unchanged")
    for lot in ("LOSS","DAMAGE"):
        process(staff,manager,lot,"REPORT")
        shown(manager,"#totals","المقيد 18 · القيمة 1980.00 · المحجوز 0 · المتاح 18")
    for lot,reason in (("CLOSED","فترة مغلقة"),("AFTER","حركة لاحقة"),("INVALID","دليل غير مؤهل")):
        prepare(staff,lot,"BACK",reason)
    rows = admin.execute("""
        SELECT lot,sum(qty),sum(amount),sum(item_delta),sum(variance) FROM report r
        JOIN decision d ON d.report_id=r.receipt JOIN effect e ON e.decision_id=d.receipt
        WHERE project='P' GROUP BY lot
    """).fetchall()
    assert len(rows)==9
    assert ("WORK",4,400,-400,None) in rows and ("SERIAL",1,15000,-15000,None) in rows
    assert ("VENDOR",-10,-1100,0,200) in rows and ("LATE",-2,-220,0,40) in rows
    assert ("LOSS",-2,-220,0,None) in rows and ("DAMAGE",-2,-220,0,None) in rows
    print("PASS Arabic R1 22/2400 then 24/2600; U2; R2 18/1980 +40; R3 available 18 once")


if not RETURNS_SETUP or not __debug__:
    raise SystemExit("isolated tests only")
with connect() as admin, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
        journey(browser,admin)

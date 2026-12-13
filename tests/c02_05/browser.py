"""Real loopback Chromium, with a separate SQL observer."""
import os

from playwright.sync_api import expect, sync_playwright

from .setup import COUNT_SETUP, connect


def login(browser, actor):
    page = browser.new_context(base_url=os.environ["COUNT_URL"], locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["COUNT_PASSWORD"])
    page.locator("button").click()
    expect(page.locator("#before")).to_contain_text("المقيد")
    return page


def visit(page, lot):
    assert page.goto(f"/P/{lot}/").status == 200


def send(page, form):
    with page.expect_response(lambda r: r.request.method=="POST") as response:
        page.locator("#"+form+" button").click()
    assert response.value.status==302, response.value.status
    receipt = response.value.headers["x-receipt"]
    expect(page.locator("#report")).to_contain_text(receipt)
    print("PASS",page.url.split("/")[-2],form,receipt[:12])
    return receipt


def record(page, lot, observed, piece=""):
    visit(page,lot)
    page.fill("[name=observed]",str(observed))
    page.fill("[name=reason]","محضر اللجنة بعد إعادة العد")
    page.fill("[name=follower]","مشرف الموقع")
    if piece:
        page.select_option("[name=missing]",piece)
    rid = send(page,"count")
    for text in ("مشرف الموقع","المسؤولية المالية معلقة","محضر اللجنة","العد الفعلي "+str(observed)):
        expect(page.locator("#report")).to_contain_text(text)
    expect(page.locator("#approve")).to_have_count(0)
    return rid


def run(browser, observer):
    staff, manager, owner2, foreign = [login(browser,n) for n in
                                        ("counter","manager","second","outsider")]
    for page,path in ((staff,"/P/OTHER/"),(owner2,"/P/BULK/"),
                      (foreign,"/P/BULK/"),(manager,"/Q/BULK/")):
        assert page.goto(path).status==403
    rid = record(staff,"BULK",48)
    expect(staff.locator("#before")).to_contain_text("المتوسط 100.00")
    expect(staff.locator("#after")).to_contain_text("50 · القيمة 5000.00")
    expect(staff.locator("#report")).to_contain_text("-200.00")
    visit(manager,"BULK")
    expect(manager.locator("#report")).to_contain_text(rid)
    assert not observer.execute("SELECT 1 FROM decision WHERE report_id=%s",(rid,)).fetchone()
    did = send(manager,"approve")
    expect(manager.locator("#after")).to_contain_text("48 · القيمة 4800.00")
    expect(manager.locator("#before")).to_contain_text("50 · القيمة 5000.00")
    reopened = login(browser,"counter")
    expect(reopened.locator("#report")).to_contain_text(did)
    expect(reopened.locator("#report")).to_contain_text(rid)
    expect(reopened.locator("#done")).to_contain_text("manager")
    assert observer.execute("""
        SELECT r.observed,a.qty,a.amount,r.actor,d.actor
        FROM report r JOIN decision d ON d.report_id=r.receipt
        JOIN adjustment a ON a.decision_id=d.receipt AND a.report_id=r.receipt
        WHERE d.receipt=%s AND r.receipt=%s
    """,(did,rid)).fetchall()==[(48,-2,-200,"counter","manager")]
    visit(owner2,"OTHER")
    expect(owner2.locator("#after")).to_contain_text("50 · القيمة 5000.00")
    assert foreign.goto("/Q/BULK/").status==200
    expect(foreign.locator("#after")).to_contain_text("50 · القيمة 5000.00")
    print("PASS MWA 50/5000 -> 48/4800, linked immutable report, project and owner isolation")
    record(staff,"SERIAL",1,"SN-2")
    visit(manager,"SERIAL")
    expect(manager.locator("#report")).to_contain_text("-270.00")
    send(manager,"approve")
    expect(manager.locator("#after")).to_contain_text("1 · القيمة 130.00 · SN-1")
    expect(manager.locator("#after")).not_to_contain_text("SN-2")
    for lot,qty,reason in (("EXTRA",52,"زيادة بلا سند"),("UNKNOWN",48,"قيمة غير مؤكدة"),
                           ("CLOSED",48,"فترة مغلقة"),("EQUAL",50,"مطابق")):
        record(staff,lot,qty)
        visit(manager,lot)
        expect(manager.locator("#hold")).to_contain_text(reason)
        expect(manager.locator("#approve")).to_have_count(0)
        expect(manager.locator("#after")).to_contain_text("المتاح بعد الحركات 50")
        if lot=="UNKNOWN":
            expect(manager.locator("#after")).to_contain_text("غير مثبتة")
        if lot=="CLOSED":
            expect(manager.locator("body")).to_contain_text("2026-11-12T16:00:00+02:00")
    assert observer.execute("""
        SELECT r.lot,a.qty,a.amount FROM report r JOIN adjustment a ON a.report_id=r.receipt
        WHERE r.project='P' ORDER BY r.lot
    """).fetchall()==[("BULK",-2,-200),("SERIAL",-1,-270)]
    print("PASS SN-2 exact 270; surplus, unknown, closed, equal recorded without adjustment")


if not COUNT_SETUP or not __debug__:
    raise SystemExit("setup required")
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",observer.info.server_version,observer.info.dbname)
        run(browser,observer)

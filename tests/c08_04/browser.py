"""Arabic quality and handover journeys with a separate event observer."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re

from playwright.sync_api import expect, sync_playwright

from tests.c08_03.files import filename, samples

from .assets import assets
from .setup import C08_SETUP, connect

URL = os.environ["C08_URL"]
DUE = (datetime.now(timezone.utc).date() + timedelta(days=14)).isoformat()
ROLES = ("planner", "foreman", "inspector", "repairer", "consultant", "manager", "outsider")
PLAN = {"stage": "تركيب", "point": "فحص السطح", "stop": "قبل التغطية", "site": "القطاع الشرقي"}


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale="ar-EG").new_page()
    page.set_default_timeout(10000)
    assert page.goto("/login/").status == 200
    page.locator("[name=username]").fill(actor)
    page.locator("[name=password]").fill(os.environ["C08_PASSWORD"])
    page.locator("button").click()
    expect(page).to_have_url(URL + ("/Q/L1/" if actor == "outsider" else "/P/L1/"))
    return page


def history(db, lot):
    return db.execute("""
        SELECT version, action, actor, token, receipt, data, at, xmin::text
        FROM quality_event WHERE lot=%s ORDER BY version
    """, (lot,)).fetchall()


def files(db, lot):
    return db.execute("""
        SELECT kind, sha, content, xmin::text FROM quality_file WHERE lot=%s ORDER BY kind
    """, (lot,)).fetchall()


def visit(page, lot):
    assert page.goto(f"/P/{lot}/").status == 200


def prepare(page, lot, action, fields=None, uploads=None):
    visit(page, lot)
    form = page.locator("#" + action)
    expect(form).to_be_visible()
    for name, value in (fields or {}).items():
        form.locator(f'[name="{name}"]').fill(value)
    for kind, (name, content) in (uploads or {}).items():
        form.locator(f'[name="{kind}"]').set_input_files({
            "name": name, "buffer": content,
            "mimeType": "image/png" if name.endswith(".png") else "application/pdf",
        })
    return form


def submit(page, form, status):
    with page.expect_navigation() as navigation:
        form.locator("button").click()
    assert navigation.value.status == status, (page.url, navigation.value.status, status)


def reject(db, lot, page, form, status=409):
    previous = history(db, lot), files(db, lot)
    form.evaluate("el => { el.noValidate = true; }")
    submit(page, form, status)
    assert previous == (history(db, lot), files(db, lot))


def save(db, lot, pages, role, action, fields=None, uploads=None):
    page = pages[role]
    form = prepare(page, lot, action, fields, uploads)
    previous = history(db, lot)
    token = form.locator("[name=token]").input_value()
    submit(page, form, 200)
    rows = history(db, lot)
    assert len(rows) == len(previous) + 1 and previous == rows[:-1]
    version, name, actor, key, receipt, data, at, _ = rows[-1]
    assert (version, name, actor, str(key)) == (len(rows), action, role, token)
    assert receipt and data and at
    card = page.locator(f'#history article[data-receipt="{receipt}"]')
    expect(card).to_have_attribute("data-action", action)
    expect(card).to_contain_text(actor)
    print("PASS", lot, version, action, role, receipt)
    return data


def downloads(db, lot, pages, originals):
    page = pages["manager"]
    visit(page, lot)
    stored = files(db, lot)
    assert len(stored) == 4
    linked = db.execute("SELECT kind,encode(sha256(content),'hex'),content,xmin::text FROM quality_drawing").fetchall()
    assert len(linked) == 2
    stored += linked
    assert {row[0] for row in stored} == set(originals)
    for kind, sha, content, _ in stored:
        name, original = originals[kind]
        assert bytes(content) == original and sha256(original).hexdigest() == sha
        link = page.locator(f'#files a[data-kind="{kind}"]')
        with page.expect_download() as saved:
            link.click()
        item = saved.value
        assert item.suggested_filename == name
        assert item.path().read_bytes() == original
        url = link.get_attribute("href")
        status = pages["outsider"].evaluate("async url => (await fetch(url)).status", url)
        assert status == 403
        print("PASS download and outsider denial", lot, kind, len(original), sha)


def check_quantities(page, data, accepted, rejected):
    for name, label, value in (("executed", "منفذة", 100), ("accepted", "مقبولة", accepted),
                               ("rejected", "مرفوضة", rejected)):
        assert data[label] == value
        expect(page.locator("#" + name)).to_have_text(str(value))


def replay(db, lot, page, action, fields, status):
    events = history(db, lot)
    row, = [e for e in events if e[1] == action]
    csrf = page.locator("[name=csrfmiddlewaretoken]").first.input_value()
    response = page.request.post(f"/P/{lot}/", max_redirects=0, multipart={
        **fields, "action": action, "lot": lot, "token": str(row[3]),
        "version": str(row[0]-1), "csrfmiddlewaretoken": csrf,
    })
    assert response.status == status, (response.status, status)
    assert response.headers.get("x-receipt") == (str(row[4]) if status == 302 else None)
    assert history(db, lot) == events
    print("PASS", lot, action, "replay", status, "history unchanged")


def journey(db, lot, pages):
    planner, inspector, manager = pages["planner"], pages["inspector"], pages["manager"]
    foreman, consultant, outsider = pages["foreman"], pages["consultant"], pages["outsider"]
    assert outsider.goto(f"/P/{lot}/").status == 403
    assert history(db, lot) == [] and files(db, lot) == []
    originals = assets(lot)
    certificate = {"certificate": originals.pop("certificate")}
    receipts = {}

    def step(role, action, fields=None, uploads=None):
        data = save(db, lot, pages, role, action, fields, uploads)
        receipts[action] = str(history(db, lot)[-1][4])
        return data

    def blocked(hold=True, ncr=None):
        node = prepare(manager, lot, "close")
        expect(manager.locator("#closed")).to_have_text("لا")
        expect(manager.locator("#hold")).to_have_text("موقوف" if hold else "مفرج")
        if ncr:
            expect(manager.locator("#ncr")).to_have_text(ncr)
        reject(db, lot, manager, node)
        print("PASS", lot, "early closure refused after", list(receipts)[-1])

    visit(planner, lot)
    expect(planner.locator("html")).to_have_attribute("lang", "ar")
    expect(planner.locator("html")).to_have_attribute("dir", "rtl")
    for ref in ("SI-01", "CH-01", "W2", "D01/B", "BUD-01", "ACT-01", "5000.00", "3 أيام"):
        expect(planner.locator("body")).to_contain_text(ref)
    instruction = planner.locator("#site-instruction")
    for ref in ("SI-01", "المكتب الفني", "رئيس العمال", "محاذاة الفاصل", "W2", "تم التحقق من المحاذاة"):
        expect(instruction).to_contain_text(ref)
    expect(instruction.locator("form,button,input")).to_have_count(0)
    print("PASS", lot, "SI-01 source, recipient, work, required action and status read only")
    expect(planner.locator("#close")).to_have_count(0)
    stale_page = planner.context.new_page()
    stale = prepare(stale_page, lot, "plan", PLAN)
    step("planner", "plan", PLAN)
    reject(db, lot, stale_page, stale)
    stale_page.close()
    replay(db, lot, planner, "plan", PLAN, 302)
    blocked()
    reject(db, lot, inspector, prepare(inspector, lot, "release"))
    missing = {"sample": originals["sample"], "lab": originals["lab"]}
    reject(db, lot, foreman, prepare(foreman, lot, "evidence", uploads=missing), 400)
    mixed = dict(originals, lab=assets("L2" if lot == "L1" else "L1")["lab"])
    reject(db, lot, foreman, prepare(foreman, lot, "evidence", uploads=mixed), 400)
    step("foreman", "evidence", uploads=originals)
    original_files = files(db, lot)
    assert len(original_files) == 3
    blocked()
    step("foreman", "request", {"quantity": "100"})
    blocked()
    inspection = {"accepted": "80", "rejected": "20", "note": "عدم انتظام السطح"}
    reject(db, lot, inspector, prepare(inspector, lot, "inspect", dict(inspection, rejected="21")), 400)
    result = step("inspector", "inspect", inspection)
    check_quantities(inspector, result, 80, 20)
    blocked()
    reject(db, lot, inspector, prepare(inspector, lot, "release"))
    ncr = step("inspector", "nonconform", {
        "reason": "تفاوت المنسوب", "remedy": "إعادة تسوية الجزء المرفوض",
        "due": DUE, "estimate": "250.00",
    })
    assert ncr["المسؤول"] == "repairer" and ncr["الموعد"] == DUE and ncr["التقدير"] == "250.00"
    assert ncr["الفحص"] == receipts["inspect"] and ncr["المساحة"] == 20
    blocked(ncr="مفتوحة")
    step("repairer", "repair", {"note": "تمت إعادة التسوية"})
    blocked(ncr="مفتوحة")
    reject(db, lot, foreman, prepare(foreman, lot, "retry", {"quantity": "100"}), 400)
    step("foreman", "retry", {"quantity": "20"})
    blocked(ncr="مفتوحة")
    recheck = {"accepted": "20", "note": "مطابقة الجزء بعد الإصلاح"}
    reject(db, lot, inspector, prepare(inspector, lot, "reinspect", dict(recheck, accepted="100")), 400)
    corrected = step("inspector", "reinspect", recheck)
    assert corrected["أعيد فحصها"] == 20 and corrected["المخالفة"] == receipts["nonconform"]
    replay(db, lot, inspector, "reinspect", recheck, 302)
    check_quantities(inspector, corrected, 100, 0)
    print("PASS", lot, "100/80/20 retained; 20 reclassified once, NCR estimate 250.00")
    blocked(ncr="مفتوحة")
    reject(db, lot, inspector, prepare(inspector, lot, "release"))
    step("inspector", "verify", {"note": "تحقق المفتش من التسوية"})
    blocked(ncr="مغلقة")
    step("inspector", "release")
    blocked(hold=False, ncr="مغلقة")
    asbuilt = {"revision": "B", "note": "مطابقة المنفذ للرسم"}
    reject(db, lot, planner, prepare(planner, lot, "asbuilt", dict(asbuilt, revision="A")), 400)
    witness = step("planner", "asbuilt", asbuilt)
    assert witness["النسخة"] == f"AB-{lot}/01" and witness["مرجع الرسم"] == "P/D01/B"
    assert witness["الفحص"] == receipts["inspect"] and witness["إعادة الفحص"] == receipts["reinspect"]
    blocked(hold=False)
    dossier = step("planner", "dossier", uploads=certificate)
    for name, label in (("inspect", "الفحص"), ("reinspect", "إعادة الفحص"), ("asbuilt", "كما نُفذ")):
        assert dossier[label] == receipts[name]
    for fmt in ("dwg", "pdf"):
        assert dossier[fmt] == witness[fmt] == sha256(samples()["B", fmt]).hexdigest()
    for key, (_, payload) in (originals | certificate).items():
        assert dossier[key] == sha256(payload).hexdigest()
    if lot == "L1":
        expect(planner.locator("#external")).to_have_text("بانتظار الموافقة")
        blocked(hold=False)
        approval = step("consultant", "approve", {"proof": "خطاب الموافقة التجريبي الأول"})
        assert approval["ملف التسليم"] == receipts["dossier"]
        assert approval["الموعد"] == dossier["الموعد"] and approval["الجهة"] == dossier["الجهة"]
        external = "موافقة محاكية"
    else:
        assert consultant.goto("/P/L2/").status == 403
        external = "غير مطلوبة"
    closure = step("manager", "close")
    assert closure["ملف التسليم"] == receipts["dossier"]
    assert closure["الموافقة"] == receipts.get("approve", "غير مطلوبة")
    print("PASS", lot, "As-Built + both inspections, six hashes, dossier and approval scope")
    replay(db, lot, manager, "close", {}, 302)
    expect(manager.locator("#closed")).to_have_text("نعم")
    expect(manager.locator("#external")).to_have_text(external)
    expect(manager.locator("#close")).to_have_count(0)
    check_quantities(manager, corrected, 100, 0)
    events = history(db, lot)
    assert len(events) == len(set(receipts.values())) == (14 if lot == "L1" else 13)
    expect(manager.locator("#history article")).to_have_count(len(events))
    for _, action, actor, _, receipt, data, *_ in events:
        node = manager.locator(f'#history article[data-receipt="{receipt}"]')
        expect(node).to_have_attribute("data-action", action)
        expect(node).to_contain_text(actor)
        if action == "inspect":
            assert data == result
            for text in ("80", "20", inspection["note"]):
                expect(node).to_contain_text(text)
    for row in original_files:
        assert row in files(db, lot)
    originals.update(certificate)
    drawing = samples()
    for fmt in ("dwg", "pdf"):
        originals[fmt] = filename("B", fmt), drawing["B", fmt]
    downloads(db, lot, pages, originals)
    if lot == "L1":
        assert db.execute("UPDATE quality_access SET enabled=false WHERE actor='planner' AND lot='L1'").rowcount == 1
        replay(db, lot, planner, "plan", PLAN, 403)
        assert planner.goto("/P/L1/").status == 403
    print("PASS", lot, "80/20 to 100/0, hold released, closure", external, len(events), "receipts")


if __name__ == "__main__":
    if not __debug__ or not C08_SETUP or not re.fullmatch(r"http://127\.0\.0\.1:\d+", URL):
        raise SystemExit("Use the isolated runner with assertions enabled")
    with connect() as observer, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"],
            env={k: os.environ[k] for k in ("HOME", "PATH", "XDG_DATA_HOME", "LANG") if k in os.environ},
        ) as chromium:
            print("Arabic Chromium", chromium.version, "PostgreSQL", observer.info.server_version,
                  observer.info.dbname)
            sessions = {actor: login(chromium, actor) for actor in ROLES}
            journey(observer, "L1", sessions)
            first = history(observer, "L1"), files(observer, "L1")
            journey(observer, "L2", sessions)
            assert first == (history(observer, "L1"), files(observer, "L1"))
            print("PASS lot isolation")

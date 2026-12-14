"""End-to-end acceptance against two real upstream journals."""

import os
import json
from playwright.sync_api import sync_playwright, expect
from tests.c08_01.setup import connect, CPM_SETUP


def login(browser, name, code=200):
    page = browser.new_page(base_url=os.environ["CPM_URL"], locale="ar-EG")
    page.set_default_timeout(7000)
    page.goto("/login/")
    page.fill("[name=username]", name)
    page.fill("[name=password]", os.environ["CPM_PASSWORD"])
    with page.expect_response(lambda r: r.url.endswith("/P/")) as pending:
        page.click("button")
    response = pending.value
    assert response.status == code, (response.status, response.text()[:180])
    return page


from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from time import sleep
from uuid import uuid4
from .plan import commission
from .domain import basis, sha


def form(page):
    return page.locator("form").evaluate("f=>Object.fromEntries(new FormData(f))")


def click(page):
    with page.expect_response(lambda r: r.request.method == "POST") as pending:
        page.click("button")
    response = pending.value
    assert response.status == 302, (response.status, response.text()[:130])
    receipt = response.headers["x-receipt"]
    expect(page.locator("body")).to_contain_text(receipt)
    return receipt


def post(page, data, status):
    r = page.request.post("/P/", form=data, max_redirects=0)
    assert r.status == status, (r.status, status)
    return r.headers.get("x-receipt")


def delayed(page, data, change, restore, status):
    locked = Event()

    def change_under_lock():
        with connect() as db, db.transaction():
            db.execute(change)
            locked.set()
            for _ in range(500):
                db.execute("SELECT pg_stat_clear_snapshot()")
                if (
                    db.execute("""SELECT FROM pg_stat_activity WHERE usename='ep_web'
                    AND pg_backend_pid()=ANY(pg_blocking_pids(pid))""").fetchone()
                    is not None
                ):
                    return
                sleep(0.01)
            raise AssertionError("No blocked progress session")

    with ThreadPoolExecutor(1) as workers:
        pending = workers.submit(change_under_lock)
        assert locked.wait(6)
        post(page, data, status)
        pending.result()
    with connect() as db:
        db.execute(restore)
    print("EP19 waited for lock; rechecked", status)


def checked(page, path):
    r = page.request.get(path)
    assert r.status == 200 and r.headers["x-seal"] == sha(r.body())
    return r


def negative(bundle):
    for path, value in (
        (("evidence", "measurement", "ref"), ""),
        (("evidence", "measurement", "unit"), "m"),
        (("evidence", "acceptance", "stage"), "C2"),
        (("evidence", "acceptance", "node"), "other"),
        (("map", "project"), "Q"),
        (("map", "owner"), "other"),
        (("map", "currency"), "USD"),
        (("map", "nodes", "W1"), "other"),
        (("map", "activities", "B"), "W2"),
        (("map", "weights", "parent"), 10),
        (("map", "known"), "2026-11-01T00:00:00Z"),
        (("map", "profile", "C2"), ["2026-12-15 11:00", 25]),
        (
            ("map", "baseline"),
            bundle["cost"]["packet"]["budget"]["effective"]["fingerprint"],
        ),
        (("cost", "events", "approve", "report", "eac"), 10200000),
        (("time", "source", "project"), "Q"),
    ):
        bad = deepcopy(bundle)
        obj = bad
        for field in path[:-1]:
            obj = obj[field]
        obj[path[-1]] = value
        try:
            basis(bad)
        except ValueError:
            continue
        raise AssertionError(path)


def run(browser, db):
    manager = login(browser, "manager")
    engineer = login(browser, "planner")
    technical = login(browser, "reviewer")
    outside = login(browser, "outsider", 403)
    for path in ("/P/A-13/", "/P/basis/", "/P/feed/"):
        assert outside.request.get(path).status == 403
    assert manager.request.get("/Q/").status == 403
    b = checked(manager, "/P/basis/").json()
    assert {"other", "shared"}.isdisjoint(b["cost"]["packet"])
    negative(json.loads(bytes(db.execute("SELECT body FROM ep_source").fetchone()[0])))
    plan = b["time"]["history"][0]["payload"]
    assert plan["plan"]["critical"] == ["A → B", "B → D"]
    assert (
        plan["plan"]["rows"]["B"]["es"] == 5
        and "2026-12-14" in plan["calendar"]["holidays"]
    )
    assert {x["origin"] for x in plan["plan"]["links"]} == {
        "P-DEL7",
        "P-PO7",
        "P-SUB3",
        "P-EQ5",
    }
    assert checked(engineer, "/P/A-13/").body().startswith(b"\x89PNG")
    assert "تأخر النقل" in checked(engineer, "/P/B-13/").text()
    expect(manager.locator("#tasks")).to_contain_text("2026-12-15 11:00")
    manager.fill("[name=reason]", "اعتماد خريطة القياس والأوزان المختبرية")
    click(manager)
    engineer.reload()
    for k, v in dict(
        day="2026-12-13",
        quantity="50",
        work="تنفيذ أعمال الموقع",
        crew="فريق التركيب",
        plant="رافعة",
        delivery="تعذر التسليم",
        weather="رياح",
        obstacle="تأخر النقل",
    ).items():
        engineer.fill("[name=" + k + "]", v)
    data = form(engineer)
    for mismatch in (
        dict(quantity="51"),
        dict(phase="C2"),
        dict(day="2026-12-15"),
        dict(parent="100"),
        dict(version="old"),
    ):
        post(engineer, data | mismatch, 409)
    alias = str(uuid4())
    receipt = click(engineer)
    assert (
        post(engineer, data, 302)
        == post(engineer, data | dict(key=alias), 302)
        == receipt
    )
    technical.reload()
    expect(technical.locator("#diary")).to_contain_text("رياح")
    technical.fill("[name=reason]", "طابقت الكمية وشهادة المرحلة")
    post(
        engineer,
        form(technical) | dict(csrfmiddlewaretoken=data["csrfmiddlewaretoken"]),
        403,
    )
    click(technical)
    engineer.reload()
    expect(engineer.locator(".report")).to_have_count(3)
    for code in ("daily", "weekly", "monthly"):
        engineer.fill("[name=" + code + "]", "مراجعة " + code)
    post(engineer, form(engineer) | dict(key=alias), 409)
    click(engineer)
    technical.reload()
    expect(technical.locator("body")).to_contain_text("مراجعة monthly")
    technical.fill("[name=reason]", "تثبيت نسخة التقارير")
    click(technical)
    manager.reload()
    assert manager.request.get("/P/feed/").status == 403
    manager.fill("[name=reason]", "اعتماد داخلي فقط")
    final = form(manager)
    delayed(
        manager,
        final,
        "UPDATE ep_right SET active=false WHERE actor='manager'",
        "UPDATE ep_right SET active=true WHERE actor='manager'",
        403,
    )
    delayed(
        manager,
        final,
        "UPDATE ep_source SET enabled=false",
        "UPDATE ep_source SET enabled=true",
        409,
    )
    db.execute("""CREATE FUNCTION ep_fail() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE check_violation; END $$;
        CREATE TRIGGER late AFTER INSERT ON ep_entry FOR EACH ROW EXECUTE FUNCTION ep_fail()""")
    post(manager, final, 409)
    assert db.execute("SELECT count(*) FROM ep_entry").fetchone() == (5,)
    db.execute("DROP TRIGGER late ON ep_entry")
    manager.evaluate(
        """body=>{window.results=null;Promise.all([body,{...body,key:crypto.randomUUID()}].map(
        d=>fetch('/P/',{method:'POST',body:new URLSearchParams(d)}).then(r=>r.status))).then(x=>window.results=x)}""",
        final,
    )
    manager.wait_for_function("window.results!==null")
    assert manager.evaluate("window.results") == [200, 200]
    assert db.execute("SELECT count(*) FROM ep_entry").fetchone() == (6,)
    result = checked(manager, "/P/feed/")
    event = result.json()
    assert post(manager, final, 302) == event["receipt"]
    post(manager, final | dict(reason="تغيير"), 409)
    approved = event["body"]
    assert approved["source"] == b
    m = approved["metrics"]
    assert [
        m[k] for k in ("bac", "current", "pv", "ev", "ac", "etc", "eac", "sv", "cv")
    ] == [
        9000000,
        10000000,
        5000000,
        3500000,
        4800000,
        3600000,
        8400000,
        -1500000,
        -1300000,
    ]
    assert (
        m["budget_percent"] == "38.89"
        and m["custom_percent"] == "40"
        and m["activity"] == dict(A=50, B=0, C=25, D=0)
    )
    assert all(
        rep["comment"] == "مراجعة " + k and rep["previous"]["quantity"] == 0
        for k, rep in approved["reports"].items()
    )
    print("EP01–18 approved", m)
    commission(True)
    manager.reload()
    expect(manager.locator("#tasks")).to_contain_text("2026-12-15 14:00")
    expect(manager.locator("#tasks")).to_contain_text("2026-12-15 11:00")
    expect(manager.locator("#score")).to_contain_text("84000")
    assert checked(manager, "/P/feed/").body() == result.body()
    db.execute("UPDATE ep_right SET active=false WHERE actor='manager'")
    assert manager.request.get("/P/feed/").status == 403
    assert checked(technical, "/P/feed/").body() == result.body()
    db.execute("UPDATE ep_source SET enabled=false")
    missing = technical.request.get("/P/")
    assert (
        missing.status == 409
        and "غير متاح" in missing.text()
        and "84000" not in missing.text()
    )
    print(
        "EP19–20 PASS protected receipt, race, rollback, unchanged after revision",
        sha(result.body()),
    )


if __name__ == "__main__" and CPM_SETUP and __debug__:
    with connect() as db, sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
        )
        print("Chromium", browser.version, db.info.server_version, db.info.dbname)
        run(browser, db)
        browser.close()

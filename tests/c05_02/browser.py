"""End-to-end browser journey. Independent owner connection observes and injects rollback."""

import os
import json
from copy import deepcopy
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from psycopg import errors

from tests.c05_03.check import connect, delayed, scalar, VALUATION_SETUP
from tests.c06_02.browser import login
from .service import digest, report, serial, seal


def get(page, rev, origin):
    response = page.request.get(f"/{rev}/source/{origin}/")
    assert (
        response.status == 200 and digest(response.body()) == response.headers["x-seal"]
    )
    return response.body(), response.json()


def post(page, form, expected=302):
    result = page.request.post("/", form=form, max_redirects=0)
    assert result.status == expected, (result.status, result.text()[:100])
    return result.headers.get("x-receipt")


def counts(db):
    return db.execute(
        "SELECT (SELECT count(*) FROM cb_event),(SELECT count(*) FROM cb_request)"
    ).fetchone()


def controls(page, db, data):
    before = counts(db)
    for change in (
        dict(project=uuid4().hex),
        dict(owner=uuid4().hex),
        dict(stamp="old"),
        dict(prior="other"),
        dict(reason=" "),
        dict(eac="10200000"),
        dict(rev="2"),
    ):
        post(page, data | change, 409)
    post(page, data | dict(phase="prepare"), 403)
    delayed(
        page,
        data,
        "update auth_user set is_active=false where username='manager'",
        "update auth_user set is_active=true where username='manager'",
        403,
    )
    delayed(
        page,
        data,
        "update cb_basis set enabled=false where rev=1",
        "update cb_basis set enabled=true where rev=1",
        409,
    )
    db.execute("""CREATE FUNCTION cb_late() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic rollback' USING ERRCODE='23514'; END $$;
        CREATE TRIGGER fail_after_receipt AFTER INSERT ON cb_request FOR EACH ROW EXECUTE FUNCTION cb_late()""")
    try:
        post(page, data, 409)
    finally:
        db.execute(
            "DROP TRIGGER fail_after_receipt ON cb_request; DROP FUNCTION cb_late()"
        )
    assert counts(db) == before
    print(
        "CB16–19 blocked permission/source after lock, stale revision, 102000, late rollback",
        before,
    )


def submit(page, db, rev, phase):
    assert page.goto("/").status == 200
    form = page.locator("#decision")
    form.locator("[name=reason]").fill("مراجعة تغطية الاحتياج " + str(rev))
    data = form.evaluate("e=>Object.fromEntries(new FormData(e))")
    assert data["rev"] == str(rev) and data["phase"] == phase
    if (rev, phase) == (1, "approve"):
        controls(page, db, data)
    if (rev, phase) == (2, "approve"):
        results = page.evaluate(
            """data => Promise.all([data,{...data,key:crypto.randomUUID()}].map(
           async x => (await fetch('/',{method:'POST',body:new URLSearchParams(x)})).status))""",
            data,
        )
        assert results == [200, 200]
        page.goto("/2/")
        receipt = post(page, data)
    else:
        with page.expect_response(lambda r: r.request.method == "POST") as result:
            form.locator("button").click()
        assert result.value.status == 302, result.value.status
        receipt = result.value.headers["x-receipt"]
    assert post(page, data) == post(page, data | dict(key=uuid4().hex)) == receipt
    post(page, data | dict(reason="مختلف"), 409)
    assert (
        scalar(
            db, "select count(*) from cb_event where rev=%s and phase=%s", [rev, phase]
        )
        == 1
    )
    if phase == "approve":
        expect(page.locator("#status")).to_contain_text(receipt)


def verify(packet):
    p = packet["packet"]
    r = packet["events"]["approve"]["report"]
    assert report(p) == r
    assert [
        r[k]
        for k in (
            "actual",
            "stock",
            "before",
            "open",
            "extra",
            "etc",
            "eac",
            "due",
            "paid",
        )
    ] == [4800000, 1200000, 2400000, 1800000, 600000, 3600000, 8400000, 1200000, 0]
    assert p["actual"]["balance"] == {"CR-A": 2000000, "CR-B": 2800000, "pool": 0}
    assert p["move"]["before"] == {"CR-A": 4000000, "CR-B": 2000000, "pool": 0}
    assert p["corrected"]["value"] == -1200000
    assert p["shared"]["POOL"]["shares"] == {"P1_W2": 50000, "POOL": 30000}
    assert p["shared"]["SPLIT"]["shares"] == {"P1_W1": 60000, "P2_W1": 40000}
    assert r["original"] == 9000000 and r["effective"] == 10000000
    assert (r["original_delta"], r["effective_delta"]) == (-600000, -1600000)
    for path, value in [
        (("need", "price"), None),
        (("stock", "lots"), {}),
        (("plan", "covers"), []),
        (("cancellations", 0, "qty"), 201),
        (("cancellations", 0, "link", "line"), "unrelated"),
        (("order", "basis", "supplier"), "other"),
        (("order", "allocated"), []),
        (("order", "basis", "rows", 0, "price"), None),
        (("cut",), "2020-01-01T00:00:00Z"),
    ]:
        bad = deepcopy(p)
        obj = bad
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = value
        assert report(bad) is None, path
    for mismatch in [
        dict(company="other"),
        dict(owner="other"),
        dict(budget={}),
        dict(cancellations=p["cancellations"] * 2),
    ]:
        assert report(p | mismatch) is None
    print("CB01–13 PASS amounts in piastres", r)


def upstream(db):
    return [
        scalar(db, "select count(*) from " + name)
        for name in (
            "costing_costeffect",
            "costing_costmovement",
            "costing_costreceipt",
            "cr_history",
            "ce_effect",
            "accounting_ledgerposting",
            "budgets_budgetversion",
            "budgets_budgetrequest",
        )
    ]


def journey(browser, db):
    before = upstream(db)
    maker, manager = [login(browser, name) for name in ("operator", "manager")]
    for user in ("outside", "limited"):
        stranger = login(browser, user, False)
        assert stranger.request.get("/1/source/order/").status == 403
    assert maker.request.get("/?project=" + uuid4().hex).status == 403
    assert maker.request.get("/1/source/order/?owner=" + uuid4().hex).status == 403
    assert maker.request.get("/?owner=" + uuid4().hex).status == 403
    assert maker.request.get("/2/source/order/").status == 403
    assert maker.request.get("/1/source/sealed/").status == 403
    # A publisher-side negative fixture, before any forecast decision.
    raw, stamp = db.execute("SELECT body,stamp FROM cb_basis WHERE rev=1").fetchone()
    incomplete = json.loads(bytes(raw))
    del incomplete["plan"]["covers"]
    assert counts(db) == (0, 0)
    try:
        db.execute(
            "UPDATE cb_basis SET body=%s,stamp=%s WHERE rev=1",
            [serial(incomplete), seal(incomplete)],
        )
        maker.reload()
        expect(maker.locator("body")).to_contain_text("التوقع غير متاح")
        expect(maker.locator("#decision,#summary")).to_have_count(0)
    finally:
        db.execute("UPDATE cb_basis SET body=%s,stamp=%s WHERE rev=1", [raw, stamp])
    past, old = get(manager, 1, "past")
    assert old["actual"]["amount"] == 6000000
    assert old["actual"]["balance"] == {"CR-A": 4000000, "CR-B": 2000000, "pool": 0}
    assert old["budget"]["original"]["amount"] == 9000000
    assert old["budget"]["effective"] == old["budget"]["original"]
    expect(manager.locator("#summary")).to_contain_text("84000.00")
    expect(manager.locator("#shared")).to_contain_text("300.00")
    _, order = get(manager, 1, "order")
    supplier = order["order"]["basis"]["supplier"]
    for field, value in [
        ("node", "CR-A"),
        ("vendor", supplier),
        ("material", "FORMAL"),
    ]:
        manager.select_option("select[name=" + field + "]", value)
    manager.click("#filters button")
    expect(manager.locator("#rows tr")).to_have_count(6)
    expect(manager.locator("#rows")).not_to_contain_text("خدمة مباشرة")
    manager.get_by_text("مقبول غير مستهلك", exact=True).click()
    assert manager.url.endswith("/source/order/")
    manager.go_back()
    manager.select_option("select[name=node]", "CR-B")
    manager.click("#filters button")
    expect(manager.locator("#rows")).to_contain_text("لا تفاصيل")
    for rev in (1, 2, 3):
        submit(maker, db, rev, "prepare")
        submit(manager, db, rev, "approve")
        body, packet = get(manager, rev, "sealed")
        if rev == 1:
            verify(packet)
            first = body
        else:
            assert packet["events"]["approve"]["report"]["eac"] == 8520000
            assert get(manager, 1, "sealed")[0] == first
    manager.select_option("#period", "1")
    expect(manager.locator("#summary")).to_contain_text("84000.00")
    assert get(manager, 1, "past")[0] == past and upstream(db) == before
    assert counts(db)[0] == 6
    db.execute("update auth_user set is_active=false where username='manager'")
    assert manager.request.get("/1/source/sealed/").status == 403
    assert get(maker, 1, "sealed")[0] == first
    with connect(web=True) as web:
        for sql in (
            "UPDATE cb_event SET body=body",
            "DELETE FROM cb_basis",
            "DELETE FROM costing_costeffect",
        ):
            try:
                web.execute(sql + " WHERE false")
            except errors.InsufficientPrivilege:
                continue
            raise AssertionError("unexpected write grant")
    print(
        "CB14–20 PASS frozen history, filters, independent roles, replay, race, upstream unchanged",
        digest(first),
        before,
    )


if __name__ == "__main__" and VALUATION_SETUP and __debug__:
    with connect() as db, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],
            args=["--no-proxy-server"],
            env={k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ},
        ) as browser:
            print(
                "PG",
                db.info.server_version,
                db.info.dbname,
                "Chromium",
                browser.version,
            )
            journey(browser, db)

"""Arabic end-to-end acceptance. Expected balances are independent of the lab calculator."""

import os
import re
from decimal import Decimal
from uuid import UUID

import psycopg
from playwright.sync_api import expect, sync_playwright

from .settings import C08_SETUP, db as settings_db

# before (quantity, stock value, local consumption), proposed, rate, source delta,
# signed non-propagated difference, control total, frozen destination (stock, consumption).
CASES = {
    "06": ((70, 7000, 3000), (70, 7700, 3300), 110, 1000, 0, 11000, None),
    "07": ((60, 6000, 0), (60, 6600, 0), 110, 1000, 400, 11000, (1000, 3000)),
    "08": ((0, 0, 0), (0, 0, 0), None, 100, 100, 1100, (1000, 0)),
    "09": ((60, 6000, 0), (60, 5400, 0), 90, -1000, -400, 9000, (1000, 3000)),
    "10R": ((0, 0, 0), (100, 10000, 0), 100, 10000, 0, 10000, None),
    "10I": ((70, 7000, 3000), (60, 6000, 4000), 100, 0, 0, 10000, None),
    "11": ((70, 7000, 3000), (70, 7700, 3300), 110, 1000, 0, 11000, None),
}
BALANCE_FIELDS = ("qty", "value", "used")


def login(browser, username):
    page = browser.new_page(base_url=os.environ["C08_URL"], locale="ar-EG")
    page.set_default_timeout(10000)
    assert page.goto("/login/").status == 200
    page.locator('[name="username"]').fill(username)
    page.locator('[name="password"]').fill(os.environ["C08_PASSWORD"])
    page.get_by_role("button", name="دخول").click()
    expect(page).to_have_url(os.environ["C08_URL"] + "/")
    return page


def submit(page, status):
    with page.expect_navigation() as response:
        page.locator("#save").click()
    assert response.value.status == status, response.value.status


def snapshot(db, code):
    # Compare row versions as well as values to rule out hidden rewrites on replay.
    return tuple(db.execute(f"SELECT xmin::text, * FROM {table} WHERE code=%s",
                            (code,)).fetchall() for table in ("inv_result", "inv_audit"))


def stale_preview(page, db):
    for field, replacement in (("revision", "revision+1"), ("closed", "true")):
        assert page.goto("/case/06/").status == 200
        previous = db.execute(f"SELECT {field} FROM inv_case WHERE code='06'").fetchone()[0]
        db.execute(f"UPDATE inv_case SET {field}={replacement} WHERE code='06'")
        try:
            submit(page, 409)
            assert snapshot(db, "06") == ([], [])
        finally:
            db.execute(f"UPDATE inv_case SET {field}=%s WHERE code='06'", (previous,))
    assert page.goto("/case/06/").status == 200
    db.execute("""UPDATE inv_case SET source=jsonb_set(source,'{correction,price}','"120.0000"')
                  WHERE code='06'""")
    try:
        submit(page, 409)
        assert snapshot(db, "06") == ([], [])
    finally:
        db.execute("""UPDATE inv_case SET source=jsonb_set(source,'{correction,price}','"110.0000"')
                      WHERE code='06'""")
    print("PASS stale evidence without revision bump, stale revision and closed-after-preview, zero partial effect")


def effective(page, version, values):
    node = page.locator("#effective")
    expect(node).to_be_visible()
    expect(node).to_have_attribute("data-version", str(version))
    assert tuple(Decimal(node.get_attribute("data-" + name)) for name in BALANCE_FIELDS) == values


def check_table(page, code, key, history):
    rows = page.locator(f"#{key} tbody tr[data-date]")
    dates = [row.get_attribute("data-date") for row in rows.all()]
    assert dates == [item["date"] for item in history] == sorted(dates)
    if code in ("10R", "10I"):
        order = {"10R": {"before": [], "after": [5]},
                 "10I": {"before": [1, 6], "after": [1, 5, 6]}}
        assert [int(day[-2:]) for day in dates] == order[code][key]
        if key == "after":
            late = history[order[code][key].index(5)]
            assert late["recorded"][:10].endswith("-08")
            assert [Decimal(r["qty"]) for r in history] == ([100] if code == "10R" else [100, 90, 60])
            assert [Decimal(r["value"]) for r in history] == (
                [10000] if code == "10R" else [10000, 9000, 6000])


def check_case(page, db, code):
    before, proposed, average, delta, variance, total, destination = CASES[code]
    captured = db.execute("SELECT xmin::text,source,revision,closed FROM inv_case WHERE code=%s",
                          (code,)).fetchone()
    _, source, _, closed = captured
    assert closed == (code == "11")
    assert snapshot(db, code) == ([], [])
    assert page.goto("/").status == 200
    page.locator(f'a[href="/case/{code}/"]').click()
    expect(page.locator("#source")).to_contain_text(source["evidence"])
    effective(page, 1, before)
    figures = dict(zip(BALANCE_FIELDS, proposed))
    figures.update(average=average, delta=delta, stock_delta=proposed[1] - before[1],
                   used_delta=proposed[2] - before[2], variance=variance, total=total)
    assert figures["stock_delta"] + figures["used_delta"] + variance == delta
    for field, amount in figures.items():
        node = page.locator(f'#proposal [data-field="{field}"]')
        expect(node).to_be_visible()
        if amount is None:
            expect(node).to_have_text("—")
        else:
            assert Decimal(node.inner_text()) == amount, (code, field)
    if destination:
        dest = page.locator("#destination")
        expect(dest).to_be_visible()
        for field, amount in zip(("value", "used"), destination):
            assert Decimal(dest.get_attribute("data-" + field)) == amount
            assert Decimal(source["destination"][field]) == amount
        assert source["destination"]["owner"] == source["owner"]
        assert source["project"] is None

    assert snapshot(db, code) == ([], [])
    first_key = UUID(page.locator('[name="token"]').input_value())
    submit(page, 200)
    effective(page, 1 if closed else 2, before if closed else proposed)
    receipt = page.locator("#receipt")
    expect(receipt).to_be_visible()
    token = UUID(receipt.get_attribute("data-id"))
    state = "DRAFT" if closed else "EFFECTIVE"
    expect(receipt).to_have_attribute("data-state", state)
    stored = snapshot(db, code)
    assert list(map(len, stored)) == [1, 1]
    row = db.execute("SELECT receipt,state,actor,source,result FROM inv_result WHERE code=%s",
                     (code,)).fetchone()
    assert row[:4] == (token, state, "manager", source)
    result = row[4]
    for key, values in (("before", before), ("after", proposed)):
        assert tuple(Decimal(result[key][k]) for k in BALANCE_FIELDS) == values
        check_table(page, code, key, result[key]["history"])
    for key, amount in figures.items():
        value = result["after"][key] if key in (*BALANCE_FIELDS, "average") else result[key]
        assert (Decimal(value) if value is not None else None) == amount
    if destination:
        assert result["transfer"] == source["destination"]["transfer"]

    audit = db.execute("""
        SELECT a.actor,a.reason,a.state,a.receipt,a.fingerprint=r.fingerprint,
               r.base,r.applied,r.decided<=a.recorded
        FROM inv_audit a JOIN inv_result r USING(code) WHERE a.code=%s
    """, (code,)).fetchone()
    assert audit == ("manager", source["reason"], state, token, True, 1, None if closed else 2, True)
    second_key = UUID(page.locator('[name="token"]').input_value())
    if destination:
        movement = result["after"]["history"][-1]
        assert Decimal(movement["amount"]) == sum(destination)
        assert Decimal(movement["local_relief"]) == sum(destination) + variance
    assert first_key != second_key
    submit(page, 200)
    keys = db.execute("SELECT token FROM inv_key WHERE actor='manager' AND code=%s", (code,)).fetchall()
    assert {k for k, in keys} == {first_key, second_key}
    expect(receipt).to_have_attribute("data-id", str(token))
    effective(page, 1 if closed else 2, before if closed else proposed)
    if code == "07":
        db.execute("UPDATE inv_access SET enabled=false WHERE code='07' AND actor='manager'")
        submit(page, 403)
        assert page.goto("/case/07/").status == 403
        assert page.goto("/").status == 200
        expect(page.locator('a[href="/case/07/"]')).to_have_count(0)
        print("PASS withdrawn right denied replay, direct read and list entry")
    assert stored == snapshot(db, code)
    assert captured == db.execute(
        "SELECT xmin::text,source,revision,closed FROM inv_case WHERE code=%s", (code,)).fetchone()
    print("PASS", code, state, token, "before", before, "proposed", proposed,
          "source delta", delta, "variance", variance, "control", total, "single receipt and audit")


def main():
    if not __debug__ or not C08_SETUP or not re.fullmatch(r"http://127\.0\.0\.1:\d+", os.environ["C08_URL"]):
        raise SystemExit("Requires isolated C02-08 runner and assertions")
    with psycopg.connect(host=settings_db["HOST"], port=settings_db["PORT"], dbname=settings_db["NAME"],
                         user=settings_db["USER"], password=settings_db["PASSWORD"],
                         autocommit=True) as db, sync_playwright() as p:
        with p.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"],
                               env={k: os.environ[k] for k in ("HOME", "PATH", "XDG_DATA_HOME", "LANG")
                                    if k in os.environ}) as browser:
            print("Arabic Chromium", browser.version, "PostgreSQL", db.info.server_version, db.info.dbname)
            denied = login(browser, "outsider")
            expect(denied.locator('a[href^="/case/"]')).to_have_count(0)
            assert denied.goto("/case/06/").status == 403
            denied.close()
            page = login(browser, "manager")
            stale_preview(page, db)
            for code in CASES:
                check_case(page, db, code)
            page.close()


if __name__ == "__main__":
    main()

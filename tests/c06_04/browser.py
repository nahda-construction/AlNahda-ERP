"""End-to-end evidence acceptance for the disposable reconciliation lab."""

import asyncio
import hashlib
import os
import re
from decimal import Decimal

from playwright.async_api import expect, async_playwright

from .fixtures import artifacts
from .setup import revoke


BANK_ROWS = {
    "B-CLEAR-OUT": "MATCHED",
    "B-CLEAR-IN": "MATCHED",
    "B-DIFF": "DIFFERENCE",
    "B-UNMATCHED": "UNMATCHED",
    "B-WRONG": "UNMATCHED",
    "B-WINDOW": "UNMATCHED",
    "B-AMB": "UNMATCHED",
}
CASH_ROWS = {"C-EXACT": "MATCHED", "C-DIFF": "DIFFERENCE", "C-UNMATCHED": "UNMATCHED"}
CHECKS = {
    "OUT-CLEAR": ("ISSUED", "CLEARED", "8000.00", ("05", "18", "19"), "REG-B113"),
    "OUT-RETURN": ("ISSUED", "RETURNED", "8000.00", ("06", "18", "22"), None),
    "IN-CLEAR": ("RECEIVED", "CLEARED", "2500.00", ("08", "19", "20"), "REG-B147"),
    "IN-RETURN": ("RECEIVED", "RETURNED", "2500.00", ("10", "19", "23"), None),
}
MOVEMENTS = {"B-CLEAR-OUT": "REG-B113", "B-CLEAR-IN": "REG-B147", "B-DIFF": "REG-B185", "C-EXACT": "REG-C102"}
REFERENCES = {
    "B-CLEAR-OUT": "BNK-113", "B-CLEAR-IN": "BNK-147", "B-DIFF": "BNK-185",
    "B-UNMATCHED": "BNK-999", "B-WRONG": "CASH-102", "B-WINDOW": "BNK-OCT-19",
    "B-AMB": "BNK-AMB", "C-EXACT": "CASH-102", "C-DIFF": "CASH-209",
    "C-UNMATCHED": "CASH-999", "D-REPEAT": "BNK-113",
}


def field(locator, name):
    return locator.locator(f'[data-field="{name}"]')


async def signed_amount(locator, expected):
    displayed = (await locator.inner_text()).strip().replace("−", "-")
    assert Decimal(displayed.replace(",", "")) == Decimal(expected), displayed


async def login(browser, base_url, username):
    context = await browser.new_context(base_url=base_url, locale="ar-EG")
    page = await context.new_page()
    page.set_default_timeout(10000)
    response = await page.goto("/login/")
    assert response.status == 200
    await page.locator('[name="username"]').fill(username)
    await page.locator('[name="password"]').fill(os.environ["C604_PASSWORD"])
    await page.locator("#login").click()
    await expect(page).to_have_url(base_url + "/")
    return page


async def post(page, url, button, status):
    async with page.expect_response(lambda reply: reply.request.method == "POST"
                                    and reply.url.endswith(url)) as result:
        await button.click()
    response = await result.value
    assert response.status == status, (url, response.status, status)
    await page.wait_for_load_state("domcontentloaded")


async def stage_upload(page, name, content, reason=""):
    await page.locator("#upload").set_input_files({
        "name": name,
        "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if name.endswith(".xlsx") else "text/csv",
        "buffer": content,
    })
    await page.locator("#reason").fill(reason)


async def upload(page, name, content, *, status=302, reason=""):
    assert (await page.goto("/")).status == 200
    await stage_upload(page, name, content, reason)
    await post(page, "/import/", page.locator("#import"), status)


async def inspect_rows(page, batch, version, rows, account):
    revision = page.locator(f"#revision-{batch}-{version}")
    await expect(revision).to_be_visible()
    await expect(revision.locator("[data-row]")).to_have_count(len(rows))
    for key, expected in rows.items():
        row = revision.locator(f'[data-row="{key}"]')
        await expect(field(row, "status")).to_have_text(expected)
        await expect(field(row, "description")).to_have_text(re.compile(r"\S"))
        await expect(field(row, "account")).to_have_text(account)
        await expect(field(row, "owner")).to_have_text("SYN-OWNER")
        await expect(field(row, "project")).to_have_text("SYN-PROJECT")
        await expect(field(row, "window")).to_have_text("2026-11")
        await expect(field(row, "reference")).to_have_text(REFERENCES[key])
        if expected == "MATCHED":
            await expect(field(row, "movement")).to_have_text(MOVEMENTS[key])
        else:
            await expect(field(row, "reason")).to_have_text(re.compile(r"\S"))
    return revision


async def archive(page, revision, name, content, row_ids):
    digest = hashlib.sha256(content).hexdigest()
    link = revision.locator(f'a[data-archive="{digest}"]')
    route = "/archive/" + digest + "/"
    await expect(link).to_have_attribute("href", route)
    await expect(link).to_contain_text(name)
    container = link.locator("xpath=..")
    await expect(container.locator("[data-location]")).to_have_count(len(row_ids))
    prefix = "C11-02!" if name.endswith(".xlsx") else ""
    for position, row_id in enumerate(row_ids, start=2):
        await expect(container.locator(f'[data-location="{row_id}"]')).to_have_text(f"{prefix}{position}")
    async with page.expect_download() as result:
        await link.click()
    download = await result.value
    assert download.suggested_filename == name, download.suggested_filename
    received = (await download.path()).read_bytes()
    assert received == content and hashlib.sha256(received).hexdigest() == digest
    print(f"PASS byte origin {name} SHA-256 {digest}; {len(row_ids)} physical positions")
    return route


async def check_state(page, code, state):
    card = page.locator(f"#check-{code}")
    await expect(field(card, "state")).to_have_text(state)
    return card


async def check_step(page, code, new_state, *, status=302):
    card = page.locator(f"#check-{code}")
    await post(page, f"/check/{code}/", card.locator("[data-action=check-step]"), status)
    if status == 302:
        await check_state(page, code, new_state)


async def check_event(card, state, day, movement=None):
    event = card.locator(f'[data-event="{state}"]')
    await expect(event).to_be_visible()
    await expect(field(event, "day")).to_have_text("2026-11-" + day)
    await expect(field(event, "source")).to_have_text(re.compile(r"\S"))
    await expect(field(event, "actor")).to_have_text("reviewer")
    await expect(field(event, "movement")).to_have_text(movement or re.compile(r"^[\s—–-]*$"))


async def before_bank(page, alternate):
    assert (await alternate.goto("/")).status == 200
    for code, (opening, ending, amount, dates, _) in CHECKS.items():
        card = await check_state(page, code, "NEW")
        await signed_amount(field(card, "amount"), amount)
        await expect(field(card, "due")).to_have_text("2026-11-" + dates[1])
        await expect(field(card, "direction")).to_have_text(code.split("-", 1)[0])
        await check_step(page, code, opening)
        if code == "OUT-CLEAR":
            await check_step(alternate, code, opening, status=409)
        await check_step(page, code, "DUE")
        card = await check_state(page, code, "DUE")
        for state, day in zip((opening, "DUE"), dates):
            await check_event(card, state, day)
        if ending == "CLEARED":
            await check_step(page, code, ending, status=409)
            assert (await page.goto("/")).status == 200
            await check_state(page, code, "DUE")
        else:
            await check_step(page, code, ending)
            await check_event(await check_state(page, code, ending), ending, dates[-1])
    print("PASS four check instruments with due and independently returned paths; clearing blocked before bank match")


async def exercise(browser, base_url):
    files = artifacts()
    page = await login(browser, base_url, "reviewer")
    alternate = await login(browser, base_url, "reviewer2")
    await before_bank(page, alternate)

    await upload(page, "unknown.csv", b"uncommissioned source\n", status=409)
    assert (await page.goto("/")).status == 200
    await expect(page.locator('[id^="revision-"]')).to_have_count(0)

    await asyncio.gather(
        upload(page, "bank-v1.xlsx", files["bank-v1.xlsx"]),
        upload(alternate, "bank-v1.csv", files["bank-v1.csv"]),
    )
    assert (await page.goto("/")).status == 200
    bank = await inspect_rows(page, "bank", 1, BANK_ROWS, "SYN-BANK")
    await expect(page.locator('[id^="revision-bank-"]')).to_have_count(1)
    diff = bank.locator('[data-row="B-DIFF"]')
    await signed_amount(field(diff, "amount"), "99.00")
    await signed_amount(field(diff, "booked"), "100.00")
    await signed_amount(field(diff, "variance"), "-1.00")
    fingerprint = (await field(bank, "fingerprint").inner_text()).strip()
    assert re.fullmatch(r"[a-f0-9]{64}", fingerprint)
    originals = (("bank-v1.xlsx", tuple(BANK_ROWS)), ("bank-v1.csv", tuple(reversed(BANK_ROWS))))
    routes = [await archive(page, bank, name, files[name], row_ids) for name, row_ids in originals]
    assert all(fingerprint not in route for route in routes)
    await check_step(page, "OUT-CLEAR", "CLEARED")
    _, _, _, dates, movement = CHECKS["OUT-CLEAR"]
    await check_event(await check_state(page, "OUT-CLEAR", "CLEARED"), "CLEARED", dates[-1], movement)
    assert (await alternate.goto("/")).status == 200
    incoming = await check_state(alternate, "IN-CLEAR", "DUE")
    await expect(field(incoming, "pending-evidence")).to_have_attribute("href", "#revision-bank-1")
    print("PASS concurrent XLSX/CSV converge on one bank revision, both byte originals recovered, bank and check evidence linked")

    await upload(page, "cash-v1.csv", files["cash-v1.csv"])
    cash = await inspect_rows(page, "cash", 1, CASH_ROWS, "SYN-CASH")
    await signed_amount(field(cash.locator('[data-row="C-DIFF"]'), "variance"), "2.00")
    routes.append(await archive(page, cash, "cash-v1.csv", files["cash-v1.csv"], CASH_ROWS))

    await upload(page, "duplicate-v1.csv", files["duplicate-v1.csv"])
    duplicate = await inspect_rows(page, "duplicate", 1, {"D-REPEAT": "ALREADY_MATCHED"}, "SYN-BANK")
    routes.append(await archive(page, duplicate, "duplicate-v1.csv", files["duplicate-v1.csv"], ("D-REPEAT",)))
    await upload(page, "bank-v1.xlsx", files["bank-v1.xlsx"])
    await expect(page.locator('[id^="revision-bank-"]')).to_have_count(1)
    await upload(page, "conflict-v1.csv", files["conflict-v1.csv"], status=409)
    await upload(page, "bank-v2.xlsx", files["bank-v2.xlsx"], status=409)
    assert (await page.goto("/")).status == 200
    await expect(page.locator('[id^="revision-bank-"]')).to_have_count(1)
    reason = "تصحيح مرجع المصرف الصناعي"
    await upload(page, "bank-v2.xlsx", files["bank-v2.xlsx"], reason=reason)
    corrected = {**BANK_ROWS, "B-DIFF": "MATCHED"}
    bank2 = await inspect_rows(page, "bank", 2, corrected, "SYN-BANK")
    await expect(bank2).to_contain_text(reason)
    assert (await field(bank2, "fingerprint").inner_text()).strip() != fingerprint
    await signed_amount(field(bank2.locator('[data-row="B-DIFF"]'), "amount"), "100.00")
    name = "bank-v2.xlsx"
    routes.append(await archive(page, bank2, name, files[name], corrected))
    old_bank = await inspect_rows(page, "bank", 1, BANK_ROWS, "SYN-BANK")
    await expect(field(old_bank, "fingerprint")).to_have_text(fingerprint)
    await expect(old_bank).to_have_attribute("data-active", "false")
    await expect(bank2).to_have_attribute("data-active", "true")
    await check_step(alternate, "IN-CLEAR", "CLEARED", status=409)
    await expect(alternate.locator("body")).to_contain_text("تغير إصدار الدليل البنكي")
    incoming = await check_state(page, "IN-CLEAR", "DUE")
    await expect(field(incoming, "pending-evidence")).to_have_attribute("href", "#revision-bank-2")
    await check_step(page, "IN-CLEAR", "CLEARED")
    _, _, _, dates, movement = CHECKS["IN-CLEAR"]
    await check_event(await check_state(page, "IN-CLEAR", "CLEARED"), "CLEARED", dates[-1], movement)
    for code, version in (("OUT-CLEAR", 1), ("IN-CLEAR", 2)):
        event = page.locator(f'#check-{code} [data-event="CLEARED"]')
        await expect(field(event, "evidence")).to_have_attribute("href", f"#revision-bank-{version}")
    await expect(page.locator('[id^="revision-bank-"]')).to_have_count(2)
    print("PASS independent cash, bank/cash discrepancies, duplicate movement denied, conflict/missing reason denied, correction and history")

    await page.context.close()
    fresh = await login(browser, base_url, "reviewer")
    old = await inspect_rows(fresh, "bank", 1, BANK_ROWS, "SYN-BANK")
    assert await archive(fresh, old, "bank-v1.xlsx", files["bank-v1.xlsx"], BANK_ROWS) == routes[0]
    await inspect_rows(fresh, "bank", 2, corrected, "SYN-BANK")
    for code, (_, ending, _, _, _) in CHECKS.items():
        await check_state(fresh, code, ending)

    outsider = await login(browser, base_url, "outsider")
    for route in ("/", *routes):
        assert (await outsider.request.get(route)).status == 403
    await stage_upload(fresh, "bank-v1.xlsx", files["bank-v1.xlsx"])
    revoke("reviewer")
    await post(fresh, "/import/", fresh.locator("#import"), 403)
    for route in ("/", *routes):
        assert (await fresh.request.get(route)).status == 403
    assert (await alternate.goto("/")).status == 200
    await inspect_rows(alternate, "bank", 2, corrected, "SYN-BANK")
    print("PASS fresh login shows persistent originals and links; outsider and revoked open session denied")


async def main():
    base_url = os.environ["C604_URL"].rstrip("/")
    if not __debug__ or not re.fullmatch(r"https?://127\.0\.0\.1:\d+", base_url):
        raise SystemExit("Requires the disposable C06-04 loopback runner and assertions")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("FLOW_CHROMIUM", "/usr/bin/chromium"),
            args=["--no-proxy-server"],
            env={key: os.environ[key] for key in ("HOME", "PATH", "XDG_DATA_HOME", "LANG") if key in os.environ},
        )
        try:
            print("C06-04 Arabic Chromium", browser.version)
            await exercise(browser, base_url)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())

"""Native browser assertions against the isolated owner note receipt."""
from uuid import UUID

from playwright.sync_api import expect


NOTE = 'ملاحظة اختبار كنص عادي <b>ولا تنسيق</b>'


def send(page, path, form, *, csrf=True):
    data = form.copy()
    if csrf:
        data["csrfmiddlewaretoken"] = next(
            cookie["value"] for cookie in page.context.cookies() if cookie["name"] == "csrftoken"
        )
    return page.evaluate("""async ([path,data]) => {
        const result = await fetch(path, {method:'POST', body:new URLSearchParams(data)});
        const source = await result.text();
        const doc = new DOMParser().parseFromString(source, 'text/html');
        return [result.status,result.headers.get('cache-control'),
                doc.getElementById('receipt-id')?.textContent,source];
    }""", [path, data])


def verify_owner_note(owner, peer, anonymous, host, own, other, unreleased):
    assert owner.goto(host + own).status == 200
    route = own + "note/"
    key = owner.locator('input[name="request_key"]').input_value()
    assert owner.evaluate("async p => (await fetch(p)).status", route) == 405
    valid = {"request_key": key, "note": NOTE}
    assert send(owner, route, valid, csrf=False)[0] == 403
    assert send(owner, route, valid | {"note": "  "})[0] == 400
    assert send(owner, route, valid | {"note": "أ" * 801})[0] == 400
    assert send(owner, route, valid | {"projection": other})[0] == 400
    status, cache, receipt, body = send(peer, route, valid)
    assert status == 404 and "no-store" in cache and receipt is None and body == "هذا المحتوى غير متاح."
    assert send(owner, other + "note/", valid)[0] == 404
    assert send(owner, unreleased + "note/", valid)[0] == 404
    anonymous.goto(host + "/reports/login/")
    assert send(anonymous, route, valid)[0] == 404
    owner.get_by_label("ملاحظة على هذا التقرير").fill(NOTE)
    with owner.expect_response(lambda response: response.url == host + route) as submitted:
        owner.get_by_role("button", name="إرسال الملاحظة").click()
    response = submitted.value
    assert response.status == 200 and "no-store" in response.headers["cache-control"]
    expect(owner.get_by_role("heading", name="استُلمت الملاحظة")).to_be_visible()
    receipt = owner.locator("#receipt-id").inner_text()
    UUID(receipt)
    assert own.strip("/").split("/")[-1] in response.text()
    assert owner.locator("time").get_attribute("datetime")
    assert NOTE not in response.text() and "ولا تنسيق" not in response.text()
    replay = send(owner, route, valid)
    assert replay[0] == 200 and replay[2] == receipt
    assert send(owner, route, valid | {"note": "طلب مختلف"})[0] == 400
    owner.get_by_role("link", name="العودة إلى التقرير").click()
    assert owner.url == host + own and NOTE not in owner.content() and receipt not in owner.content()
    return receipt, valid


def verify_revoked_note(owner, own, payload):
    status, cache, receipt, body = send(owner, own + "note/", payload)
    assert status == 404 and "no-store" in cache and receipt is None and body == "هذا المحتوى غير متاح."

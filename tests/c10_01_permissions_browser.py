"""C10-01 synthetic pair and team. Run once per clean lab through the shell runner."""

import os
import sys
from decimal import Decimal
from threading import Thread
from uuid import uuid4
from wsgiref.simple_server import WSGIRequestHandler, make_server

from django.core.wsgi import get_wsgi_application
from playwright.sync_api import expect, sync_playwright


HOME = "/employees/projects/"
T1 = "/employees/tasks/T1/"
SITE_TASKS = ["T1", "T4", "T5", "T6", "T7"]


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        # Never include query parameters or form contents in acceptance output.
        pass


def login(browser, origin, username):
    page = browser.new_page(base_url=origin, locale="ar-EG")
    page.set_default_timeout(20000)
    assert page.goto("/employees/login/").status == 200
    page.locator("[name=username]").fill(username)
    page.locator("[name=password]").fill(os.environ["C10_PASSWORD"])
    page.get_by_role("button", name="تسجيل الدخول").click()
    expect(page).to_have_url(origin + HOME)
    expect(page.locator("html")).to_have_attribute("lang", "ar")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    return page


def form_data(form):
    return form.evaluate("f => Object.fromEntries(new FormData(f))")


def post(page, url, data, expected):
    response = page.request.post(url, form=data, headers={"Referer": page.url}, max_redirects=0)
    assert response.status == expected, (url, response.status, expected)
    return response


def home(page):
    response = page.goto(HOME)
    assert response.status == 200 and "no-store" in response.headers["cache-control"]


def change(manager, op, *, person="", scope="", team="", impact=()):
    form = manager.locator("#preview")
    for field, value in dict(op=op, person=person, scope=scope, team=team).items():
        if value:
            form.locator(f"[name={field}]").select_option(value)
    reason = " ".join(filter(None, ("اختبار الصلاحيات", op, person, scope, team)))
    form.locator("[name=reason]").fill(reason)
    form.locator("button").click()
    preview = manager.locator("#impact")
    expect(preview).to_be_visible()
    for item in impact:
        expect(preview).to_contain_text(item)
    save = manager.locator("#apply")
    old = form_data(save)
    save.locator("button").click()
    expect(manager.locator("#history")).to_contain_text(reason)
    print("PASS preview, apply and history", op, person, scope, team, *impact)
    return old


def direct(manager, op, scope="A-01", impact=("accountant",)):
    return change(manager, op, person="accountant", scope=scope, impact=impact)


def filters(manager):
    for field, value in (
        ("person", "accountant"), ("site", "A-01"), ("project", "DEMO-A"),
        ("action", "إعداد مسودة"), ("team", "G1"),
    ):
        home(manager)
        form = manager.locator("#filters")
        form.locator(f"[name={field}]").select_option(value)
        form.locator("button").click()
        expect(manager.locator(f"#filters [name={field}]")).to_have_value(value)
        rows = manager.locator("#rights")
        expect(rows).to_contain_text("accountant")
        if field == "person":
            expect(rows).not_to_contain_text("worker")
        if field in ("site", "team"):
            expect(rows).not_to_contain_text("A-02")
        assert "DEMO-B" not in manager.content()
    home(manager)
    print("PASS Arabic filters person, site, project, action, group")


def check_sources(manager, *active):
    home(manager)
    row = manager.locator("#rights tbody tr").filter(has_text="accountant").filter(has_text="A-01")
    expect(row).to_have_count(1)
    sources = row.locator("td").nth(5).inner_text()
    for label in ("مباشر", "مجموعة G1", "مجموعة G2", "تفويض"):
        assert (label in sources) == (label in active), (sources, active)
    expect(row).to_contain_text("acc_view")
    expect(row).to_contain_text("متاح" if active else "ممنوع")
    print("PASS accountant A-01 sources", *active or ("none",))


def limited_admin(page):
    for item in ("A-02", "B-01", "DEMO-B"):
        assert item not in page.content(), item
    expect(page.locator("#filters option[value=G3]")).to_have_count(0)
    expect(page.locator("#preview [name=scope] option[value=DEMO-A]")).to_have_count(0)
    form = page.locator("#preview")
    data = form_data(form) | dict(op="grant", person="accountant", scope="A-02", reason="طلب خارج الموقع")
    post(page, HOME, data, 403)
    post(page, HOME, data | dict(scope="A-01", person="assistant"), 403)
    print("PASS limited mandate, out-of-scope and self grants denied")


def tasks(page, codes, replay=False):
    home(page)
    forms = page.locator("#tasks form[data-task]")
    assert sorted(forms.evaluate_all("forms => forms.map(f => f.dataset.task)")) == sorted(codes)
    expect(page.locator("#tasks form[data-replay=T1]")).to_have_count(int(replay))
    expect(page.locator("#tasks")).not_to_contain_text("B-01")


def draft(accountant):
    tasks(accountant, SITE_TASKS)
    expect(accountant.locator("#tasks")).not_to_contain_text("A-02")
    form = accountant.locator("form[data-task=T1]")
    expect(form.locator("[name=unit_price],input[type=file]")).to_have_count(0)
    form.locator("[name=qty]").fill("2.5")
    data = form_data(form)
    for task in ("T2", "T3"):
        post(accountant, f"/employees/tasks/{task}/", data, 403)
    post(accountant, T1, data | dict(qty="0"), 400)
    for field in ("site", "title", "work_node", "unit_price"):
        post(accountant, T1, data | {field: "99"}, 404)
    form.locator("button").click()
    receipt = accountant.locator("#receipt")
    for value in ("مسودة جديدة", "T1", "A-01", "2.5"):
        expect(receipt).to_contain_text(value)
    reference = accountant.locator("#reference").inner_text().strip()
    assert reference
    post(accountant, T1, data | dict(key=str(uuid4())), 400)
    post(accountant, "/employees/tasks/T4/", data, 400)
    print("PASS T1 accountant A-01 qty 2.5", reference, "T2/T3 denied, zero qty and conflicts rejected")
    return data, reference


def replay(page, reference):
    tasks(page, SITE_TASKS[1:], replay=True)
    page.locator("form[data-replay=T1] button").click()
    expect(page.locator("#receipt")).to_contain_text("إيصال سابق")
    expect(page.locator("#reference")).to_have_text(reference)


def verify_saved(key, reference):
    from django.db import connection
    from apps.test_transactions.models import IdempotencyRecord, TestTransaction

    saved = TestTransaction.objects.get()
    assert saved.status == "DRAFT" and saved.created_by.username == "accountant"
    assert saved.project.code == "DEMO-A" and saved.document_no == reference
    line = saved.lines.get()
    assert line.project_id == saved.project_id and line.qty == Decimal("2.5")
    assert line.unit_price == line.amount == 0
    assert line.work_node.code == "A-ITEM"
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT r.task, t.site, t.node_id, r.draft, r.actor, r.request::text, r.qty
              FROM c10.result r JOIN c10.task t ON t.code = r.task
        """)
        assert cursor.fetchall() == [
            ("T1", "A-01", line.work_node_id, saved.pk, saved.created_by_id, key, line.qty)
        ]
        cursor.execute("SELECT DISTINCT login_role, db_role FROM c10.audit WHERE op='create'")
        roles = cursor.fetchall()
        assert roles == [("c10_web", "c10_web")]
        print("PASS creation audit login and effective DB role", *roles[0])
        cursor.execute("""
            SELECT op, prior #>> '{record,revoked}', subsequent #>> '{record,revoked}',
                   prior #>> '{record,id}' = subsequent #>> '{record,id}'
            FROM c10.audit WHERE op IN ('revoke','disable','cancel') ORDER BY id
        """)
        withdrawals = cursor.fetchall()
        assert withdrawals and all(row[1:] == ("false", "true", True) for row in withdrawals)
        print("PASS saved withdrawal audit transitions", withdrawals)
    event = saved.audit_events.get()
    assert event.event_type == "CREATED" and event.actor_id == saved.created_by_id
    record = IdempotencyRecord.objects.get()
    assert record.test_transaction_id == saved.pk and record.status == "COMPLETED"
    assert str(record.key) == key and record.actor_id == saved.created_by_id
    print("PASS c10_web persisted", reference, saved.title, line.work_node_id,
          line.qty, line.unit_price, "CREATED", event.pk, "COMPLETED", record.pk)


def journey(browser, origin, mode):
    manager = login(browser, origin, "manager")
    accountant = login(browser, origin, "accountant")
    tasks(accountant, [])
    expect(accountant.locator("#preview")).to_have_count(0)
    assert "DEMO-B" not in manager.content() and "B-01" not in manager.content()
    stale = direct(manager, "grant", "DEMO-A", ("accountant", "مستقبل"))
    tasks(accountant, SITE_TASKS + ["T2"])
    direct(manager, "revoke", "DEMO-A")
    post(manager, HOME, stale, 400)
    tasks(accountant, [])
    print("PASS project-wide A, future coverage disclosed, stale preview rejected")
    direct(manager, "grant")
    check_sources(manager, "مباشر")
    if mode == "team":
        limited_admin(login(browser, origin, "assistant"))
        worker = login(browser, origin, "worker")
        tasks(worker, [])
        for team in ("G1", "G2"):
            for person in ("accountant", "worker"):
                change(manager, "join", team=team, person=person)
            change(manager, "enable", team=team, impact=("accountant", "worker"))
        filters(manager)
        direct(manager, "delegate")
        check_sources(manager, "مباشر", "مجموعة G1", "مجموعة G2", "تفويض")
        tasks(worker, SITE_TASKS)

    data, reference = draft(accountant)
    replay(accountant, reference)
    if mode == "team":
        home(worker)
        assert reference not in worker.content()
        own = form_data(worker.locator("form[data-task=T4]"))
        other = data | {"csrfmiddlewaretoken": own["csrfmiddlewaretoken"]}
        assert reference not in post(worker, T1, other, 403).text()
        direct(manager, "revoke")
        check_sources(manager, "مجموعة G1", "مجموعة G2", "تفويض")
        replay(accountant, reference)
        direct(manager, "cancel")
        check_sources(manager, "مجموعة G1", "مجموعة G2")
        replay(accountant, reference)
        change(manager, "disable", team="G1", impact=("accountant", "worker"))
        check_sources(manager, "مجموعة G2")
        replay(accountant, reference)
        change(manager, "disable", team="G2", impact=("accountant", "worker"))
        tasks(worker, [])
        print("PASS independent groups after direct withdrawal and cancellation, private receipt")
    else:
        direct(manager, "revoke")

    check_sources(manager)
    expect(manager.locator("#rights")).to_contain_text("T1 · محفوظة")
    tasks(accountant, [])
    assert reference not in accountant.content()
    assert reference not in post(accountant, T1, data, 403).text()
    post(accountant, "/employees/tasks/T4/", data | dict(key=str(uuid4())), 403)
    print("PASS last source withdrawn, no receipt, replay or new task")
    return data["key"], reference


def main(mode):
    from tests.test_c10_01_permissions import require_lab

    if mode not in ("pair", "team"):
        raise SystemExit("Use the lab runner with assertions enabled")
    require_lab(setup=False)
    application = get_wsgi_application()
    with make_server("127.0.0.1", 0, application, handler_class=QuietHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as driver:
                with driver.chromium.launch(
                    executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
                ) as browser:
                    print("C10-01", mode, "Chromium", browser.version, "ar-EG")
                    key, reference = journey(browser, f"http://127.0.0.1:{server.server_port}", mode)
        finally:
            server.shutdown()
            thread.join()
    # Django's synchronous ORM must run after Playwright closes its event loop.
    verify_saved(key, reference)


if __name__ == "__main__":
    main(sys.argv[1])

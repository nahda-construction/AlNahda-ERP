"""Drive two project copies and three separate mapping cuts through Chromium."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from threading import Event
from time import sleep
from uuid import uuid4
import django
import psycopg
from playwright.sync_api import sync_playwright, expect
from .settings import TM_SETUP, db

if __name__ != "__main__" or not TM_SETUP or not __debug__:
    raise SystemExit
django.setup()
from django.contrib.auth.models import User
from django.db import connections
from apps.projects.models import Project, WorkNode
from apps.budgets.models import CostElement, BudgetUnit
from tests.test_s2_01_budget_acceptance import BudgetFixture


def connect():
    return psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        autocommit=True,
    )


def commission(revision):
    try:
        b = BudgetFixture()
        b.project = Project.objects.get(code="DEMO-A")
        b.elements = {c.code: str(c.pk) for c in CostElement.objects.all()}
        b.hour = str(BudgetUnit.objects.get(code="H").pk)
        for duty in ["maker", "reviewer", "manager"]:
            setattr(b, duty, User.objects.get(username="qa-budget-" + duty))
        a, j, k = [
            WorkNode.objects.get(project=b.project, code="TM-" + i) for i in "123"
        ]
        first = (
            b.resource_line(
                [b.computed_estimate("4.0000", "250.0000", reference="LAB-HOURS")],
                node=a,
            )
            if revision == 2
            else b.direct_line("900.00", node=a, reference="LAB-QUOTE")
        )
        lines = [
            first,
            b.direct_line("150.00", node=a, cost="EQP", reference="EQP-RENT"),
            b.direct_line("800.00", node=j, reference="SITE-2"),
            b.direct_line("400.00", node=k, reference="SITE-3"),
        ]
        approved = b.approve(b.submit_and_review(b.create_draft(lines)))
        print("Approved budget", revision, approved["id"])
        return str(approved["id"])
    finally:
        connections.close_all()


def login(browser, name, status=200):
    p = browser.new_page(base_url=os.environ["TM_URL"], locale="ar-EG")
    p.set_default_timeout(8000)
    p.goto("/login/")
    p.fill("[name=username]", "qa-budget-" + name)
    p.fill("[name=password]", os.environ["TM_PASSWORD"])
    with p.expect_response(lambda r: r.url.endswith("/A/")) as response:
        p.click("button")
    assert response.value.status == status, (
        response.value.status,
        response.value.text()[:80],
    )
    return p


def form(p, action):
    return p.locator("form").evaluate("f=>Object.fromEntries(new FormData(f))") | dict(
        action=action
    )


def click(p, action):
    with p.expect_response(lambda r: r.request.method == "POST") as pending:
        p.click(f"button[value={action}]")
    r = pending.value
    assert r.status == 302, (action, r.status, r.text()[:100])
    receipt = r.headers["x-receipt"]
    expect(p.locator("body")).to_contain_text(receipt)
    return receipt


def post(p, data, status=409):
    r = p.request.post(p.url, form=data, max_redirects=0)
    assert r.status == status, (r.status, status, r.text()[:80])
    return r.headers.get("x-receipt")


def get(p, ref):
    r = p.request.get(p.url + ref + "/")
    assert r.status == 200 and r.headers["x-seal"] == sha256(r.body()).hexdigest()
    return r


def race(p, data):
    results = p.evaluate(
        """d=>Promise.all([d,{...d,key:crypto.randomUUID()}].map(x=>
 fetch(location.href,{method:'POST',body:new URLSearchParams(x)}).then(r=>r.status)))""",
        data,
    )
    assert results == [200, 200], results
    p.reload()
    event = get(p, data["action"])
    assert post(p, data, 302) == post(p, data | dict(key=str(uuid4())), 302)
    return event


def revoke(p, data, membership=False):
    locked = Event()
    change = "UPDATE tm_right SET active=%s WHERE duty='library'"

    if membership:
        change = """UPDATE access_control_projectaccess SET active=%s, revoked_at=CASE WHEN %s THEN NULL ELSE now() END WHERE user_id=(SELECT actor FROM tm_right WHERE duty='library')"""

    def writer():
        with connect() as c, c.transaction():
            c.execute(change, [False] * (1 + membership))
            locked.set()
            for _ in range(500):
                c.execute("SELECT pg_stat_clear_snapshot()")
                if c.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE usename='tm_web' AND pg_backend_pid()=ANY(pg_blocking_pids(pid))"
                ).fetchone():
                    return
                sleep(0.01)
            raise AssertionError("No observed lock wait")

    with ThreadPoolExecutor(1) as pool:
        check = pool.submit(writer)
        assert locked.wait(5)
        post(p, data, 403)
        check.result()
    assert p.request.get("/A/copy/").status == 403
    with connect() as c:
        c.execute(change, [True] * (1 + membership))
    print("Revoked grant after verified wait: 403")


def fill(p, parts):
    for k, n in zip(("E11", "E12", "E13", "E21", "E22", "E23"), parts, strict=True):
        p.fill(f"[name={k}]", str(n))


def run(browser, c):
    a = login(browser, "maker")
    b = login(browser, "maker")
    b.goto("/B/")
    m = login(browser, "manager")
    login(browser, "excluded", 403)
    assert m.request.get("/B/").status == 403
    post(a, form(a, "copy") | dict(template="2"))
    post(a, form(a, "publish"), 403)
    data = form(a, "copy")
    post(b, form(b, "copy") | dict(version=data["version"]))
    first = race(a, data)
    assert len(first.json()["nodes"]) == 3
    click(b, "copy")
    other = get(b, "copy")
    assert len(set(x[1] for x in first.json()["nodes"] + other.json()["nodes"])) == 6
    before = b.locator(".leaf").all_inner_texts()
    post(a, form(a, "rename") | dict(label="س" * 161))
    a.fill("[name=label]", "تخصيص المشروع الأول")
    click(a, "rename")
    expect(a.locator(".leaf").first).to_contain_text("تخصيص")
    m.reload()
    click(m, "publish")
    b.reload()
    assert (
        before == b.locator(".leaf").all_inner_texts()
        and get(b, "copy").body() == other.body()
    )
    assert get(a, "copy").body() == first.body()
    assert c.execute("SELECT count(*) FROM tm_copy WHERE version=1").fetchone() == (6,)
    assert c.execute(
        "SELECT count(*) FROM tm_template WHERE approved_by IS NOT NULL"
    ).fetchone() == (2,)
    print("Case 1 PASS distinct copies, draft, replay, customization, V2")
    with ThreadPoolExecutor(1) as worker:
        original = worker.submit(commission, 1).result()
        m.reload()
        expect(m.locator(".cost")).to_have_count(4)
        fill(m, [100, 0, 0, 0, 100, 0])
        click(m, "map1")
        historical = get(m, "map1")
        assert len(historical.json()["allocation"]["parts"]) == 2
        fill(m, [55, 40, 0, 25, 0, 75])
        post(m, form(m, "map2"))
        click(m, "draft")
        assert get(m, "draft").json()["allocation"]["remaining"] == dict(E1=5, E2=0)
        assert get(m, "map1").body() == historical.body()
        fill(m, [60, 40, 0, 25, 0, 75])
        data = form(m, "map2")
        for bad in [
            dict(E11="61"),
            dict(E23="76"),
            dict(E1="ط"),
            dict(E12="-1"),
            dict(E1node1=data["E1node2"]),
            dict(E1node1=other.json()["nodes"][0][1]),
            dict(source="unknown"),
            dict(extra="MGMT"),
            dict(version="old"),
        ]:
            post(m, data | bad)
        revoke(m, data)
        revoke(m, data, True)
        c.execute(
            "UPDATE projects_worknode SET unit='م' WHERE id=%s", [data["E1node1"]]
        )
        post(m, data)
        c.execute(
            "UPDATE projects_worknode SET unit='م²' WHERE id=%s", [data["E1node1"]]
        )
        c.execute("""CREATE FUNCTION late() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE check_violation; END $$;
        CREATE TRIGGER late AFTER INSERT ON tm_retry FOR EACH ROW EXECUTE FUNCTION late()""")
        post(m, data)
        assert not c.execute("SELECT 1 FROM tm_event WHERE action='map2'").fetchone()
        c.execute("DROP TRIGGER late ON tm_retry")
        result = race(m, data)
        event = result.json()
        values = event["allocation"]
        assert values["total"] == "13000" and sorted(
            map(int, values["totals"].values())
        ) == [2250, 4000, 6750]
        assert len(values["parts"]) == 4 and values["service"] not in values["totals"]
        expect(m.locator("#active")).to_contain_text("6750")
        assert [values["totals"][data["E1node" + k]] for k in "123"] == [
            "6750",
            "4000",
            "2250",
        ]
        expect(m.locator(".distribution")).to_have_count(3)
        expect(m.locator(".distribution span")).to_have_count(4)
        for line in event["budget"]["items"]:
            expect(m.locator("#active")).to_contain_text(line["id"])
        post(m, data | dict(E11="50", E12="50"))
        print("Case 2 PASS", values["total"], result.headers["x-seal"])
        assert (
            event["budget"]["total"] == "2250.00"
            and event["budget"]["version"]["id"] == original
        )
        fill(m, [60, 40, 0, 25, 0, 75])
        stale = form(m, "map3")
        post(m, stale)
        revised = worker.submit(commission, 2).result()
        m.reload()
        expect(m.locator("#past")).to_be_visible()
        expect(m.locator("#active")).to_have_count(0)
        post(m, stale)
        fill(m, [40, 35, 25, 25, 0, 75])
        click(m, "map3")
        latest = get(m, "map3").json()
        assert (
            latest["budget"]["version"]["id"]
            == revised
            != original
            == latest["budget"]["original"]
        )
        assert (
            latest["budget"]["total"] == "2350.00"
            and len(latest["budget"]["items"]) == 4
        )
        assert (
            latest["allocation"]["total"] == "13000"
            and len(latest["allocation"]["parts"]) == 5
        )
        assert (
            get(m, "map2").body() == result.body()
            and get(m, "map1").body() == historical.body()
        )
        expect(m.locator("#economy")).to_contain_text("LAB-HOURS")
        assert c.execute(
            "SELECT count(*) FROM tm_event WHERE action LIKE 'map%'"
        ).fetchone() == (3,)
        print(
            "Case 3 PASS original 2250, revised 2350, BOQ 13000, stable history",
            get(m, "map3").headers["x-seal"],
        )


with connect() as c, sync_playwright() as driver:
    browser = driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
    )
    print("Chromium", browser.version, c.info.server_version, c.info.dbname)
    assert c.execute(
        "SELECT has_table_privilege('tm_web','budgets_budgetrequest','SELECT'),has_table_privilege('tm_web','projects_worknode','INSERT')"
    ).fetchone() == (False, False)
    run(browser, c)
    browser.close()

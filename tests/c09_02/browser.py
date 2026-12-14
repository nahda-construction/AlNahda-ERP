"""Conversion and launch through real loopback HTTP."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from threading import Event
from time import sleep
from uuid import uuid4
import django
import psycopg
from playwright.sync_api import sync_playwright, expect
from .settings import CO_SETUP, db

if __name__ != "__main__" or not CO_SETUP or not __debug__:
    raise SystemExit
django.setup()


def connect():
    return psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        autocommit=True,
    )


def login(browser, name, status=200):
    p = browser.new_page(base_url=os.environ["CO_URL"], locale="ar-EG")
    p.set_default_timeout(8000)
    p.goto("/login/")
    p.fill("[name=username]", name)
    p.fill("[name=password]", os.environ["CO_PASSWORD"])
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


def revoke(p, data):
    locked = Event()
    change = "UPDATE co_right SET active=%s WHERE code='A' AND duty='manager'"

    def writer():
        with connect() as c, c.transaction():
            c.execute(change, [False])
            locked.set()
            for _ in range(500):
                c.execute("SELECT pg_stat_clear_snapshot()")
                if c.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE usename='co_web' AND pg_backend_pid()=ANY(pg_blocking_pids(pid))"
                ).fetchone():
                    return
                sleep(0.01)
            raise AssertionError("No observed lock wait")

    with ThreadPoolExecutor(1) as pool:
        check = pool.submit(writer)
        assert locked.wait(5)
        post(p, data, 403)
        check.result()
    assert p.request.get("/A/convert/").status == 403
    with connect() as c:
        c.execute(change, [True])
    print("Revoked grant after verified wait: 403")


def counts(c):
    return c.execute("""SELECT (SELECT count(*) FROM projects_project),
    (SELECT count(*) FROM contracts_ownercontract),(SELECT count(*) FROM contracts_contractrevision),
    (SELECT count(*) FROM contracts_contractcomponent),(SELECT count(*) FROM projects_worknode),
    (SELECT count(*) FROM co_bill),(SELECT count(*) FROM co_event),(SELECT count(*) FROM co_retry)""").fetchone()


def run(browser, c):
    clerk = login(browser, "convert")
    director = login(browser, "manager")
    login(browser, "outside", 403)
    assert counts(c) == (0,) * 8
    src = get(clerk, "source")
    envelope = src.json()
    old, latest = envelope["history"]
    assert envelope["survey"]["amount"] == "750.00"
    assert [x["seal"] for x in envelope["proof"]] == [latest["seal"]] * 3
    for k in "CDEG":
        assert clerk.request.get(f"/{k}/").status == 409
        assert director.request.get(f"/{k}/source/").status == 409
    d = form(clerk, "convert")
    post(clerk, d | dict(version=old["seal"]))
    post(clerk, d | dict(price="1"))
    post(clerk, d | dict(action="activate"), 403)
    post(director, form(director, "activate"))
    assert counts(c) == (0,) * 8
    packet = race(clerk, d)
    assert packet.json()["result"]["offer"] == latest["quote"]
    assert counts(c)[:7] == (0, 0, 0, 0, 0, 0, 1)
    print(
        "CV02–06 invalid evidence denied, one pending dossier", packet.headers["x-seal"]
    )
    director.reload()
    expect(director.locator("body")).to_contain_text("ملف معلّق")
    post(director, form(director, "activate"))
    post(director, form(director, "except"))
    post(clerk, form(clerk, "except") | dict(reason="سند"), 403)
    assert counts(c)[:7] == (0, 0, 0, 0, 0, 0, 1)
    director.fill("[name=reason]", "استكمال التصريح قبل تسليم الموقع")
    click(director, "except")
    assert get(director, "except").json()["result"]["document"] == "permit"
    start = form(director, "activate")
    revoke(director, start)
    before = counts(c)
    c.execute("""CREATE FUNCTION co_stop() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE check_violation; END $$;
      CREATE TRIGGER fail_late BEFORE INSERT ON co_retry FOR EACH ROW EXECUTE FUNCTION co_stop()""")
    post(director, start)
    assert counts(c) == before and not before[0]
    c.execute("DROP TRIGGER fail_late ON co_retry")
    first = race(director, start)
    v1 = first.json()["result"]
    assert v1["owner"] == latest["quote"]["owner"] and v1["offer"] == latest["seal"]
    assert counts(c)[:7] == (1, 1, 1, 3, 3, 1, 3)
    assert (
        v1["lines"]["E1"]["unit_price"] == 100
        and v1["lines"]["E2"]["stage_amount"] == 3000
    )
    assert c.execute("""SELECT n.code,n.id::text FROM projects_worknode n JOIN projects_project p ON p.id=n.project_id
         WHERE p.status='ACTIVE' AND n.node_type='ITEM'""").fetchall()
    assert (
        dict(
            c.execute(
                "SELECT code,id::text FROM projects_worknode WHERE node_type='ITEM'"
            )
        )
        == v1["nodes"]
    )
    post(director, form(director, "amend") | dict(key=start["key"]))
    click(director, "amend")
    v2 = get(director, "amend").json()["result"]
    assert (
        v2["contract"] == v1["contract"]
        and v2["nodes"] == v1["nodes"]
        and v2["revision"] != v1["revision"]
    )
    assert (
        v2["lines"]["E1"]["unit_price"] == 110 and v2["annex"] == envelope["annex_seal"]
    )
    assert (
        get(director, "activate").body() == first.body()
        and get(clerk, "source").body() == src.body()
    )
    assert (
        post(director, start, 302)
        == director.locator('a[href="activate/"]').inner_text().split()[-1]
    )
    assert (
        c.execute("""SELECT r.status,m.unit_price FROM contracts_contractrevision r
        JOIN contracts_contractcomponent m ON r.id=m.revision_id WHERE m.component_code='E1' ORDER BY r.revision_no""").fetchall()
        == [("SUPERSEDED", 100), ("APPROVED", 110)]
    )
    print(
        "CV07–16 one contract, two revisions, protected history and atomic rollback",
        first.headers["x-seal"],
    )
    for k in "BF":
        clerk.goto(f"/{k}/")
        post(clerk, d)
        click(clerk, "convert")
        director.goto(f"/{k}/")
        post(director, form(director, "except") | dict(reason="لا نقص"))
        click(director, "activate")
        expect(director.locator("body")).to_contain_text("مشروع مفعّل")
        if k == "F":
            before = counts(c)
            post(director, form(director, "amend"))
            assert counts(c) == before
    assert counts(c)[:7] == (3, 3, 4, 12, 9, 4, 8)
    print("Complete checklist, distinct owners, future amendment denied. PASS")


with connect() as c, sync_playwright() as driver:
    browser = driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
    )
    print("Chromium", browser.version, c.info.server_version, c.info.dbname)
    run(browser, c)
    browser.close()

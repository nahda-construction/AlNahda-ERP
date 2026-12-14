import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep

import psycopg
from playwright.sync_api import expect, sync_playwright

from tests.c09_02.settings import CO_SETUP, db

from .domain import ORDER, STEPS, digest, raw, replay

if __name__ != "__main__" or not CO_SETUP or not __debug__:
    raise SystemExit
alt = os.environ["CRM_CASE"] == "alternate"


def connect():
    return psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        autocommit=True,
    )


def login(browser, actor, status=200):
    p = browser.new_page(base_url=os.environ["CO_URL"], locale="ar-EG")
    p.set_default_timeout(8000)
    p.goto("/login/")
    p.fill("[name=username]", actor)
    p.fill("[name=password]", os.environ["CO_PASSWORD"])
    with p.expect_response(
        lambda r: r.url.endswith("/") and r.request.method == "GET"
    ) as res:
        p.click("button")
    assert res.value.status == status, (actor, res.value.status)
    return p


def post(p, data, status):
    d = data | dict(
        csrfmiddlewaretoken=next(
            c["value"] for c in p.context.cookies() if c["name"] == "csrftoken"
        )
    )
    r = p.request.post("/", form=d, max_redirects=0)
    assert r.status == status, (r.status, status)
    return r.headers.get("x-receipt")


def revoke(p, d):
    ready = Event()
    change = "UPDATE crm_grant SET active=%s WHERE actor=(SELECT id FROM auth_user WHERE username='SALES-MANAGER')"

    def writer():
        with connect() as c, c.transaction():
            c.execute(change, [False])
            ready.set()
            for _ in range(600):
                c.execute("SELECT pg_stat_clear_snapshot()")
                if c.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE usename='crm_web' AND pg_backend_pid()=ANY(pg_blocking_pids(pid))"
                ).fetchone():
                    return
                sleep(0.01)
            raise AssertionError("no locked reader")

    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(writer)
        assert ready.wait(5)
        post(p, d, 403)
        work.result()
    assert p.request.get("/").status == 403
    with connect() as c:
        c.execute(change, [True])


def run(b, c):
    print(
        "CRM", os.environ["CRM_CASE"], b.version, c.info.server_version, c.info.dbname
    )
    login(b, "outside", 403)
    login(b, "CLIENT-REP-A", 403)
    pages = {a: login(b, a) for a in ("SALES", "CHECKER", "SALES-MANAGER")}
    rate = 95 if alt else 90
    fee = 1400 if alt else 1200
    inputs = dict(
        lead=dict(
            contact="قناة وهمية ب" if alt else "قناة وهمية أ", need="تشطيب داخلي"
        ),
        visit=dict(area=100, survey=750, drawing="مخطط المساحة الداخلية ١٠ × ١٠"),
        services=dict(
            design=fee, supervision=700, management=500, terms="رسوم مستقلة ثابتة"
        ),
        first=dict(price=rate, stage=3000, payment="دفعتان"),
        review1=dict(note="مراجعة الكمية والخامة"),
        follow=dict(note="طلب تعديل الدفعات", pricing=120, sketch=250),
        second=dict(price=100, payment="ثلاث دفعات متساوية" if alt else "على مراحل"),
        review2=dict(note="طوبقت المساحة وشروط التفاوض"),
        approved=dict(note="قرار تجريبي للنسخة الثانية"),
        sent=dict(note="إيصال عرض داخلي تجريبي"),
        accepted=dict(note="أقبل هذه النسخة بشروطها"),
    )
    for i, action in enumerate(ORDER):
        role = STEPS[action][0]
        if action == "accepted":
            pages[role] = login(b, role)
            assert (
                "VISIT-A" not in pages[role].content()
                and "ALT-A" not in pages[role].content()
            )
        p = pages[role]
        p.goto("/")
        for k, v in inputs[action].items():
            p.fill(f"[name={k}]", str(v))
        d = p.locator("form").evaluate("f=>Object.fromEntries(new FormData(f))")
        assert d["action"] == action
        if action == "review1":
            old = d["version"]
        if action == "visit":
            post(p, d | dict(area="-1"), 409)
        if action == "approved":
            post(pages["SALES"], d | dict(action="sent"), 409)
            post(pages["CHECKER"], d, 403)
            revoke(p, d)
        if action in ("approved", "sent", "accepted"):
            post(p, d | dict(version=old), 409)
            post(p, d | dict(note=" "), 409)
        if action == "accepted":
            shown = json.loads(p.locator("pre").inner_text())
            assert shown["quote"]["id"] == "CLIENT-A/2"
            assert shown["quote"]["payment"] == inputs["second"]["payment"]
            assert digest(shown["quote"]) == d["version"] == shown["seal"]
            post(pages["SALES"], d, 403)
            c.execute("""CREATE FUNCTION crm_fail() RETURNS trigger LANGUAGE plpgsql AS $$
             BEGIN RAISE check_violation; END $$;
             CREATE TRIGGER crm_test AFTER INSERT ON crm_event FOR EACH ROW EXECUTE FUNCTION crm_fail()""")
            post(p, d, 409)
            c.execute("DROP TRIGGER crm_test ON crm_event")
        assert c.execute("SELECT count(*) FROM crm_event").fetchone() == (i,)
        if action == ("approved" if alt else "sent"):
            statuses = p.evaluate(
                """d=>Promise.all([0,1].map(()=>fetch('/',{method:'POST',body:new URLSearchParams(d)}).then(r=>r.status)))""",
                d,
            )
            assert statuses == [200, 200]
            receipt = post(p, d, 302)
            p.reload()
        else:
            with p.expect_response(lambda r: r.request.method == "POST") as pending:
                p.click("button")
            r = pending.value
            assert r.status == 302, (action, r.status)
            receipt = r.headers["x-receipt"]
            p.wait_for_load_state()
        assert receipt and post(p, d, 302) == receipt
        assert c.execute("SELECT count(*) FROM crm_event").fetchone() == (i + 1,)
        if action == "accepted":
            post(p, d | dict(note="سند بديل"), 409)
            expect(p.locator("body")).to_contain_text("قُبل الإصدار الثاني")
    sales = pages["SALES"]
    sales.reload()
    expect(sales.locator("details")).to_have_count(len(ORDER))
    for n in (1, 2, 3, 6):
        row = sales.locator("details").nth(n)
        row.locator("summary").click()
        info = json.loads(row.locator("pre").inner_text())
        if n == 1:
            assert info["document"]["content"] == inputs["visit"]["drawing"]
        if n == 2:
            assert info["total"] == fee + 1200 and info["id"] == "ALT-A/1"
        if n in (3, 6):
            q = info["quote"]
            assert q["total"] == (rate * 100 + 3000 if n == 3 else 13000)
            assert q["attachment"]["content"] == inputs["visit"]["drawing"]
            assert info["seal"] == digest(q)
    events = replay(
        c.execute("SELECT payload FROM crm_profile").fetchone()[0],
        c.execute(
            "SELECT seq,action,actor,body,stamp FROM crm_event ORDER BY seq"
        ).fetchall(),
    )
    assert not c.execute("SELECT 1 FROM co_offer").fetchone()
    assert not c.execute("SELECT 1 FROM projects_project").fetchone()
    Path(os.environ["CO_DIR"], "trace").write_bytes(raw(events))
    print("O1–O4,O6 PASS", digest(events), events[-1]["version"])


with connect() as c, sync_playwright() as pw:
    with pw.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
    ) as browser:
        run(browser, c)
    c.execute("ALTER ROLE crm_web NOLOGIN")
    c.execute("REVOKE INSERT(seq,action,actor,body) ON crm_event FROM crm_web")

"""End-to-end disposable acceptance; issuer and observers never run in the HTTP worker."""

import os
from copy import deepcopy
from psycopg.types.json import Jsonb
from .service import digest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import psycopg
from playwright.sync_api import expect, sync_playwright
from tests.c07_01.check import refused, waiters

from .setup import connect, VALUATION_SETUP
from .publisher import publish
from .service import A, B, Denied, act, history, source, ct


def login(browser, actor, project=A):
    page = browser.new_context(
        base_url=os.environ["VALUATION_URL"], locale="ar-EG"
    ).new_page()
    page.set_default_timeout(12000)
    page.goto("/login/")
    page.fill("[name=username]", actor)
    page.fill("[name=password]", os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/" + project + "/")
    expect(page.locator("body")).to_contain_text("سجل الاعتراف")
    return page


def click(page, ident):
    form = page.locator("#" + ident)
    data = form.evaluate("(form)=> Object.fromEntries(new FormData(form))")
    with page.expect_response(lambda r: r.request.method == "POST") as result:
        form.locator("button").click()
    response = result.value
    assert response.status == 302, (
        ident,
        response.status,
        page.inner_text("body")[:250],
    )
    receipt = response.headers["x-receipt"]
    expect(page.locator("body")).to_contain_text(receipt)
    return data, receipt


def submit(form):
    with connect(True) as db, db.transaction():
        return act(db, B, "manager", form)


def controls(db, page):
    form = page.locator("#cmd-direct").evaluate(
        "(form)=> Object.fromEntries(new FormData(form))"
    )
    form.pop("csrfmiddlewaretoken")
    with connect(True) as web:
        for table in [
            "evidence",
            "ct_input",
            "decision",
            "register",
            "entitlement",
            "window9",
            "scope9",
            "allocation",
        ]:
            assert web.execute(
                "SELECT NOT has_table_privilege(current_user,%s,'INSERT,UPDATE,DELETE')",
                (table,),
            ).fetchone()[0]
    with ThreadPoolExecutor(2) as pool:
        with db.transaction():
            db.execute("DELETE FROM scope9 WHERE project='DEMO-B' AND actor='manager'")
            future = pool.submit(submit, form)
            waiters(db, 1)
        with refused(Denied):
            future.result()
        db.execute("INSERT INTO scope9 VALUES ('DEMO-B','manager',true,2)")
        with refused():
            submit(form)
        page.reload()
        form = page.locator("#cmd-direct").evaluate(
            "(form)=> Object.fromEntries(new FormData(form))"
        )
        form.pop("csrfmiddlewaretoken")
        for sql, restore in [
            ("UPDATE window9 SET opened=false", "UPDATE window9 SET opened=true"),
            (
                "UPDATE evidence SET active=false WHERE ref='direct'",
                "UPDATE evidence SET active=true WHERE ref='direct'",
            ),
            ("UPDATE exposure SET valid=false", "UPDATE exposure SET valid=true"),
        ]:
            db.execute(sql)
            with refused():
                submit(form)
            db.execute(restore)
        db.execute("ALTER TABLE request9 ADD CONSTRAINT inject CHECK(false) NOT VALID")
        with refused(psycopg.errors.CheckViolation):
            submit(form)
        db.execute("ALTER TABLE request9 DROP CONSTRAINT inject")
        assert not history(db, B)
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(603,1)")
            a = pool.submit(submit, form)
            b = pool.submit(submit, dict(form, key=uuid4().hex, channel="document"))
            waiters(db, 2)
        assert a.result() == b.result() == submit(form)
        assert len(history(db, B)) == 1
    page.reload()
    print(
        "Revocation after wait, version, period, source, late rollback, two channels and replay",
        a.result(),
    )


def reject_overlap(page, db):
    # Competing issuer packet has a valid digest but overlaps the approved AR slice.
    original = db.execute("SELECT doc FROM evidence WHERE ref='deposit'").fetchone()[0]
    wrong = deepcopy(original)
    f = wrong["facts"]
    f["schedule"]["shares"]["cash-2"] = ["deposit", 19000, 22000]
    f["stamp"] = digest(f["schedule"])
    db.execute(
        "UPDATE evidence SET doc=%s,stamp=%s WHERE ref='deposit'",
        (Jsonb(wrong), digest(wrong)),
    )
    page.reload()
    expect(page.locator("#row-deposit")).to_contain_text("تداخل أو تجاوز حصة المقدم")
    with refused():
        submit(dict(ref="deposit", key=uuid4().hex, token="stale", channel="document"))
    assert "deposit" not in history(db, B)
    db.execute(
        "UPDATE evidence SET doc=%s,stamp=%s WHERE ref='deposit'",
        (Jsonb(original), digest(original)),
    )
    page.reload()
    print("Rejected overlapping advance allocation 19000..22000")


def journey(browser, db):
    with db.transaction():
        initial = [source(db, p)[0] for p in (A, B)]
    page = login(browser, "manager")
    assert not history(db, A) and not history(db, B)
    for ref in ["S3", "agency", "no-service"]:
        expect(page.locator("#row-" + ref)).to_contain_text("موقوف")
    for ref in ["S1", "S2"]:
        click(page, "cmd-" + ref)
    assert [history(db, A)[r]["delta"] for r in ("S1", "S2")] == [
        {"revenue": "1700.00", "ar": "1700.00"}
    ] * 2
    assert not db.execute("SELECT 1 FROM ct_movement").fetchone()
    viewer = login(browser, "recorder")
    assert viewer.goto("/DEMO-B/").status == 403
    assert page.goto("/DEMO-B/").status == 200
    for ref in [
        "no-accept",
        "unknown",
        "schedule",
        "amend",
        "correct",
        "S4",
        "extra",
        "release",
        "invoice",
        "earn",
    ]:
        expect(page.locator("#row-" + ref)).to_contain_text("موقوف")
    with refused():
        publish()
    controls(db, page)
    form, receipt = click(page, "cmd-unit")
    expect(page.locator("#N11")).to_contain_text("أصل عقد 60000")
    again = page.request.post(
        "/DEMO-B/",
        form=dict(form, key=uuid4().hex, channel="document"),
        max_redirects=0,
    )
    assert again.status == 302 and again.headers["x-receipt"] == receipt
    for ref in [
        "release",
        "invoice",
        "advance",
        "advance_bill",
        "management",
        "lump",
        "design",
        "supervision",
        "conditional",
        "other",
        "deposit",
    ]:
        if ref == "deposit":
            reject_overlap(page, db)
        click(page, "cmd-" + ref)
    h = history(db, B)
    for ref, total in [
        ("unit", 60000),
        ("management", 17000),
        ("lump", 250000),
        ("design", 40000),
        ("supervision", 15000),
        ("other", 1200),
    ]:
        assert h[ref]["delta"]["revenue"] == f"{total}.00"
    assert h["conditional"]["delta"]["asset"] == h["direct"]["delta"]["ar"] == "5000.00"
    assert h["deposit"]["delta"] == {"liability": "3000.00", "received": "3000.00"}
    assert (
        h["release"]["parent"] == receipt
        and h["invoice"]["parent"] == h["release"]["receipt"]
    )
    expect(page.locator("#N11")).to_contain_text("ذمة 50000")
    assert not db.execute("SELECT 1 FROM ct_input").fetchone()
    publish()
    publish()
    db.execute("UPDATE ct_input SET active=false WHERE kind='prior' AND id='release'")
    assert page.reload().status == 409
    db.execute("UPDATE ct_input SET active=true WHERE kind='prior' AND id='release'")
    assert page.reload().status == 200
    for actor, stage in [
        ("maker", "prepare"),
        ("checker", "review"),
        ("handler", "execute"),
        ("inspector", "match"),
    ]:
        other = login(browser, actor, B)
        for code in ["N11", "N12"]:
            if stage == "execute" and code == "N11":
                old = other.locator("#N11-execute").evaluate(
                    "(f)=>Object.fromEntries(new FormData(f))"
                )
                db.execute("UPDATE scope9 SET version=version+1 WHERE actor='handler'")
                assert (
                    other.request.post("/DEMO-B/", form=old, max_redirects=0).status
                    == 409
                )
                assert not db.execute("SELECT 1 FROM ct_movement").fetchone()
                other.reload()
            data, rc = click(other, code + "-" + stage)
            replay = other.request.post("/DEMO-B/", form=data, max_redirects=0)
            assert replay.status == 302 and replay.headers["x-receipt"] == rc
        other.context.close()
    page.reload()
    expect(page.locator("#N11")).to_contain_text("المتوقع 10000,00 بتاريخ 2026-12-23")
    click(page, "cmd-revision")
    click(page, "cmd-earn")
    final = history(db, B)
    assert final["revision"]["proof"] == ct.history(db, "N11")["execute"]["receipt"]
    assert final["earn"]["proof"] == ct.history(db, "N12")["execute"]["receipt"]
    assert final["revision"]["parent"] == h["invoice"]["receipt"]
    assert final["earn"]["delta"] == {"revenue": "8000.00", "liability": "-8000.00"}
    assert h["advance"]["delta"] == {"ar": "20000.00", "liability": "20000.00"}
    assert h["release"]["delta"] == {"asset": "-50000.00", "ar": "50000.00"}
    assert h["invoice"]["delta"] == {"invoice": "50000.00"}
    expect(page.locator("#N12")).not_to_contain_text("عمر المتأخر")
    for code, values in [
        (
            "N11",
            [
                "إيراد 60000",
                "أصل عقد 10000",
                "ذمة 10000",
                "تحصيل 40000",
                "فاتورة 50000",
                "2026-05-15",
                "2026-12-29",
            ],
        ),
        (
            "N12",
            ["إيراد 8000", "ذمة 0", "التزام عقد 12000", "تحصيل 20000", "فاتورة 20000"],
        ),
    ]:
        for v in values:
            expect(page.locator("#" + code)).to_contain_text(v)
        print(
            page.locator("#" + code).inner_text(),
            ct.history(db, code)["match"]["receipt"],
        )
    assert db.execute(
        "SELECT count(*),sum(amount) FROM ct_movement JOIN c604_match ON movement=id"
    ).fetchone() == (2, 60000)
    assert dict(db.execute("SELECT origin,amount FROM ct_allocation").fetchall()) == {
        "release": 40000,
        "advance": 20000,
    }
    db.execute("DELETE FROM scope9 WHERE actor='manager'")
    assert page.reload().status == 403
    with db.transaction():
        assert initial == [source(db, p)[0] for p in (A, B)]
    assert all(history(db, B)[k] == v for k, v in h.items())
    print(
        "PASS immutable claims, separate promises, held referrals, zero duplicate effect"
    )


if __name__ == "__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],
            args=["--no-proxy-server"],
            env={
                k: os.environ[k]
                for k in ("HOME", "PATH", "XDG_DATA_HOME", "LANG")
                if k in os.environ
            },
        ) as browser:
            print(
                "Chromium",
                browser.version,
                "PG",
                admin.info.server_version,
                admin.info.dbname,
            )
            journey(browser, admin)

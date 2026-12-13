"""Independent repeatable HTTPS trial against a fresh synthetic #190 fixture."""
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path

import django
from playwright.sync_api import sync_playwright
from psycopg.types.json import Jsonb

from tests.c06_opening_contract_lab_browser import (
    prepare, counts, snapshot, login, runtime_connection, staging, STAFF, OWNER,
)
from tests.c11_domain import HEADERS, rows, reconcile
from tests.c11_formats import dump, load, verify_formats

URL = "/employees/trial/"


def provision(db):
    from tests.c11_web import logical

    verify_formats()
    db.execute(Path("tests/c11_archive.sql").read_text())
    payload = json.loads(db.execute("SELECT payload::text FROM oc.preview").fetchone()[0], parse_float=Decimal)
    files = {}
    for case in ("mixed", "corrected", "conflict"):
        for fmt in ("csv", "xlsx"):
            records = rows(payload, case)
            if case == "corrected" and fmt == "xlsx":
                records.reverse()
            name = f"{case}.{fmt}"
            data = files[name] = dump(fmt, HEADERS, records)
            assert load(fmt, HEADERS, data) == records
            report = reconcile(payload, records)
            assert bool(report["errors"]) == (case != "corrected"), report
            db.execute("""INSERT INTO trial.source(name,raw,revision,logical,report,alternate)
                VALUES(%s,%s,%s,%s,%s,%s)""", [name, data, int(records[0]["revision"]), logical(records),
                                             Jsonb(report), case == "conflict"])
            print(name, sha256(data).hexdigest(), logical(records), len(report["errors"]))
    return files


def open_trial(browser, origin, f, user):
    page = login(browser, origin, user, f.password)
    page.locator("main a").click()
    return page


def select(page, name, data):
    page.locator("input[type=file]").set_input_files(dict(
        name=name, mimeType="application/octet-stream", buffer=data))


def begin(page, name, data):
    select(page, name, data)
    page.evaluate("""() => {
      window.pending = fetch(location.pathname, {
        method: 'POST', body: new FormData(document.querySelector('form'))
      }).then(async r => [r.status, await r.text()])
    }""")


def finish(page, status):
    code, body = page.evaluate("window.pending")
    assert code == status, (code, body[:150])
    return body


def saved(db):
    return db.execute("SELECT xmin,id,prior,logical,report FROM trial.minutes ORDER BY revision").fetchall()


def race(db, a, b, files, first, second, other_status):
    from tests.c01b_formal_order_inspection_browser import blocked

    with db.transaction():
        pid = db.execute("SELECT pg_backend_pid() FROM oc.gate FOR UPDATE").fetchone()[0]
        begin(a, first, files[first])
        one = blocked(db, "oc_web", pid)
        begin(b, second, files[second])
        two = blocked(db, "oc_web", one)
        assert one != two
    finish(a, 200)
    finish(b, other_status)
    print("PASS overlapping requests", first, second, one, two, other_status)


def rollback(db, a, files):
    # Prove both rows were present at COMMIT, then absent to the observer.
    db.execute("""CREATE SEQUENCE trial.marker;
        CREATE FUNCTION trial.fail() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            IF EXISTS (SELECT FROM trial.minutes m JOIN trial.archive a ON a.receipt=m.id) THEN
                PERFORM nextval('trial.marker');
                RAISE EXCEPTION USING ERRCODE='P1102';
            END IF;
            RETURN NEW;
        END $$;
        CREATE CONSTRAINT TRIGGER fail AFTER INSERT ON trial.archive
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trial.fail()""")
    begin(a, "mixed.csv", files["mixed.csv"])
    finish(a, 409)
    assert db.execute("SELECT is_called,last_value FROM trial.marker").fetchone() == (True, 1)
    assert not saved(db) and not db.execute("SELECT FROM trial.archive").fetchall()
    db.execute("DROP TRIGGER fail ON trial.archive; DROP FUNCTION trial.fail(); DROP SEQUENCE trial.marker")
    print("PASS deferred failure after both inserts, marker=1, rolled back minutes + archive")


def download(link, name):
    # Read the protected download with this screen's session, without touching disk.
    status, disposition, data = link.evaluate("""async el => {
        const r = await fetch(el.href);
        return [r.status, r.headers.get('Content-Disposition'),
                Array.from(new Uint8Array(await r.arrayBuffer()))]
    }""")
    assert status == 200 and disposition == f'attachment; filename="{name}"'
    return bytes(data)


def journey(f, db, browser, origin, owner, files):
    from tests.c01b_formal_order_inspection_browser import blocked

    a, b = [open_trial(browser, origin, f, user) for user in (f.first, f.second)]
    assert "جرد المصادر" in a.locator("body").inner_text()
    assert a.request.get(owner+URL).status == 404
    assert a.request.get(origin+"/employees/openings/").status == 404
    assert a.request.post(origin+URL).status == 403
    for name, data in files.items():
        assert download(a.locator(f'a[href="file/{name}"]'), name) == data
    begin(a, "mixed.csv", files["mixed.csv"] + b"foreign")
    finish(a, 400)
    begin(a, "corrected.csv", files["corrected.csv"])
    finish(a, 409)
    assert not saved(db)
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.gl SET amount=170 WHERE ref='G03'")
    begin(a, "mixed.csv", files["mixed.csv"])
    finish(a, 404)
    assert not saved(db)
    with db.transaction():
        db.execute("SELECT FROM oc.gate FOR UPDATE")
        db.execute("UPDATE oc.gl SET amount=160 WHERE ref='G03'")
    print("PASS six source downloads, foreign bytes, premature correction, changed control, CSRF, owner")
    rollback(db, a, files)
    race(db, a, b, files, "mixed.csv", "mixed.xlsx", 200)
    original = saved(db)
    assert len(original) == 1 and original[0][2] is None
    a.reload()
    errors = a.locator("article .bad").all_inner_texts()
    codes = {line.split()[0] for line in errors}
    assert set("""DUPLICATE MISSING_ROW MEMBER_AMOUNT GL_AMOUNT DETAIL PROJECT ACCOUNT DOCUMENT
        SOURCE QUANTITY UNIT OWNER POOL PIECE LOCATION CODE BOOK ITEM WINDOW VALUE""".split()) <= codes, codes
    assert any("146.01" in line for line in errors)
    assert any("Vendor-X" in line and "60.00" in line for line in errors)
    assert "GL أستاذ G03 AP" in a.locator("article").inner_text()
    print("Screen v1 SHA256", sha256(a.screenshot(full_page=True)).hexdigest())
    print("PASS mixed", len(errors), "errors", sorted(codes), original[0][1])
    select(a, "corrected.xlsx", files["corrected.xlsx"])
    a.locator("button").click()
    a.wait_for_selector("article:nth-of-type(2)")
    both = saved(db)
    assert len(both) == 2 and both[:1] == original and both[1][2] == original[0][1]
    race(db, a, b, files, "corrected.csv", "conflict.xlsx", 409)
    race(db, a, b, files, "corrected.xlsx", "corrected.csv", 200)
    assert saved(db) == both
    a.context.close()
    fresh = open_trial(browser, origin, f, f.first)
    assert fresh.locator("article").count() == 2
    assert fresh.locator("article").last.locator(".bad").all_inner_texts() == errors
    current = fresh.locator("article").first
    assert current.locator(".bad").count() == 0
    text = current.inner_text()
    for token in ("FIFO تاريخي", "corrected.xlsx", sha256(files["corrected.xlsx"]).hexdigest(),
                  "MIG-01 PROJECT_STOCK 100 10500.00 105.00", "REC-05 PROJECT_STOCK 60 6600.00 110.00",
                  "MIG-02 GENERAL_COMPANY 200 20000.00", "MIG-02 PROJECT_STOCK 100 10000.00",
                  "SPECIFIC Piece-1", "SPECIFIC Piece-2", "HISTORY_GAP", "MIG-03 12000.00",
                  "CASH", "BANK", "SUPPLIER", "CONTRACTOR", "CUSTOMER", "ADVANCE", "STOCK",
                  "EMPLOYEE", "CUSTODY", "GL أستاذ", "CLAIM", "RETENTION", "COST", "COMMITMENT",
                  "الموظف", str(original[0][1]), str(both[1][1])):
        assert token in text, token
    assert text.count("12000.00") == 1
    for i, position in enumerate(["BEFORE", "INSIDE", "INSIDE", "INSIDE", "AFTER", "AFTER"], 1):
        assert f"[P{i}] {position}" in text
    print("PASS MIG-01/02/03/04 REC-05/07, eight templates, six auxiliaries, cut boundaries, version", both[1][1])
    assert "تعارض محجوب" in fresh.locator("body").inner_text()
    print("Screen v2 SHA256", sha256(fresh.screenshot(full_page=True)).hexdigest())
    links = fresh.locator('a[href^="archive/"]')
    assert links.count() == 5
    for link in links.all():
        name = link.inner_text()
        raw = download(link, name)
        assert raw == files[name] and link.get_attribute("href") == "archive/"+sha256(raw).hexdigest()
    address = origin+URL+links.first.get_attribute("href")
    denied = login(browser, origin, f.reader, f.password)
    assert denied.request.get(address).status == 404
    assert denied.request.get(origin+URL).status == 404
    assert denied.request.get(origin+URL+"file/mixed.csv").status == 404
    with db.transaction():
        pid = db.execute("SELECT pg_backend_pid() FROM oc.gate FOR UPDATE").fetchone()[0]
        begin(fresh, "conflict.csv", files["conflict.csv"])
        blocked(db, "oc_web", pid)
        db.execute("UPDATE oc.access SET prepare=false WHERE actor=%s", [f.first.pk])
    finish(fresh, 404)
    assert fresh.request.get(address).status == fresh.request.get(origin+URL).status == 404
    assert db.execute("SELECT count(*),count(*) FILTER(WHERE conflict) FROM trial.archive").fetchone() == (5, 1)
    assert saved(db) == both
    print("PASS authenticated recovery, 5 exact archived files, no overwrite, revoke while blocked")


def run():
    django.setup()
    f = prepare()
    f.env["DJANGO_SETTINGS_MODULE"] = "tests.c11_settings"
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        files = provision(db)
        assert not db.execute("""SELECT FROM pg_class WHERE relnamespace='trial'::regnamespace
            AND relkind IN ('v','r') AND (has_table_privilege('oc_web',oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
            OR has_table_privilege('oc_bridge',oid,'UPDATE,DELETE,TRUNCATE'))""").fetchall()
        assert db.execute("""SELECT NOT has_table_privilege('oc_bridge','oc.batch','INSERT'),
            NOT has_table_privilege('oc_bridge','oc.link','INSERT'),
            NOT EXISTS(SELECT FROM oc.access WHERE public.acc_has_permission(actor,'acc_post'))""").fetchone() == (
                True, True, True)
        print("PASS web denied table access, no C06 writer or ACC_POST")
        before = snapshot(db)
        with staging(f.env) as (origin, owner):
            browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1", "--no-proxy-server"])
            print("Chromium", browser.version)
            ordinary = dict(f.env, DJANGO_SETTINGS_MODULE="config.staging_settings")
            ordinary.pop("OC_SCOPE")
            with staging(ordinary) as (normal, _):
                assert browser.new_context(ignore_https_errors=True).request.get(normal+URL).status == 404
            print("PASS ordinary route absent")
            journey(f, db, browser, origin, owner, files)
            browser.close()
        assert counts(db) == (0, 0)
        assert before == snapshot(db)
        print("PASS unchanged", len(before), "tables and ACL sets", sum(n for n, _ in before.values()),
              "rows", sha256(repr(before).encode()).hexdigest())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

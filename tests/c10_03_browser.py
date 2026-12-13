"""C10-03. Run with the fresh PostgreSQL observer and private CA of run_c10_03_lab.sh."""

import hmac
import os
import sys
import time
from pathlib import Path

import django
import psycopg
from playwright.sync_api import expect, sync_playwright

from tests.staging_progress_attachment_fixtures import PNG_FIXTURES

USERS = ("manager", "sensitive", "ordinary", "owner", "choice", "viewer", "other")
PNG, SHA = PNG_FIXTURES["A-01"]
FILE = "/file/1/"
B_FILE = "/file/2/"
PRIVATE = "/file/3/"


def seed():
    from django.conf import settings
    from django.contrib.auth.models import User

    from apps.access_control.synthetic_c10.identity import seed as seed_scope
    from apps.access_control.synthetic_c10.private_png import inspect_png

    for name in USERS:
        User.objects.create_user(name, password=os.environ["C03_PASSWORD"])

    assert inspect_png(PNG, "image/png") == "safe"
    assert inspect_png(PNG, "text/plain") == "format"
    assert inspect_png(PNG + bytes(settings.C03_MAX_BYTES), "image/png") == "format"
    assert inspect_png(PNG[:-1], "image/png") == "structure"
    assert inspect_png(PNG_FIXTURES["A-02"][0], "image/png") == "unlisted"
    print("PASS PNG size, declared type, structure and independent positive list")
    seed_scope()


def otp(name):
    # Independent authenticator, only for the synthetic accounts. Avoid boundary races.
    remaining = 30 - time.time() % 30
    if remaining < 12:
        time.sleep(remaining + 0.1)
    counter = int(time.time() // 30)
    key = hmac.digest(bytes.fromhex(os.environ["C03_KEY"]), name.encode(), "sha256")
    mac = hmac.digest(key, counter.to_bytes(8, "big"), "sha1")
    start = mac[-1] & 15
    number = int.from_bytes(mac[start:start + 4], "big") & 0x7fffffff
    return f"{number % 1000000:06d}", counter


def check_resource(page, path, *, allowed=False):
    # Browser fetch uses the very same verified TLS connection policy as navigation.
    status, cache, digest = page.evaluate("""async path => {
        const r = await fetch(path, {redirect: "error"});
        const data = await r.arrayBuffer();
        const sha = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
        return [r.status, r.headers.get("cache-control"),
                Array.from(sha, x => x.toString(16).padStart(2, "0")).join("")];
    }""", path)
    assert status == (200 if allowed else 403), (path, status)
    assert "no-store" in cache
    assert (digest == SHA) == allowed


def login(browser, name, factor="", *, failure=False, wrong_password=False):
    page = browser.new_page(base_url=os.environ["C03_URL"], locale="ar-EG")
    page.set_default_timeout(12000)
    response = page.goto("/login/")
    assert response.status == 200 and response.security_details()["protocol"].startswith("TLS")
    expect(page.locator("html")).to_have_attribute("lang", "ar")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    page.locator("[name=username]").fill(name)
    password = "incorrect" if wrong_password else os.environ["C03_PASSWORD"]
    page.locator("[name=password]").fill(password)
    if factor:
        page.locator("[name=otp]").fill(factor)
    with page.expect_navigation() as result:
        page.get_by_role("button", name="دخول").click()
    if failure:
        assert result.value.status == 403
        check_resource(page, FILE)
        page.close()
        return
    assert result.value.status == 200 and "no-store" in result.value.headers["cache-control"]
    expect(page).to_have_url(os.environ["C03_URL"] + "/")
    cookies = {item["name"]: item for item in page.context.cookies()}
    assert cookies["csrftoken"]["secure"]
    cookie = cookies["sessionid"]
    assert cookie["secure"] and cookie["httpOnly"] and cookie["expires"] > time.time() + 86400
    return page


def check_factors(browser):
    confidential = []
    for name in ("manager", "sensitive", "choice"):
        login(browser, name, failure=True)
        value, _ = otp(name)
        incorrect = f"{(int(value) + 1) % 1000000:06d}"
        login(browser, name, incorrect, failure=True)
        value, counter = otp(name)
        page = login(browser, name, value)
        check_resource(page, FILE, allowed=True)
        login(browser, name, value, failure=True)
        assert int(time.time() // 30) == counter, "Replay must be tested inside the accepted time step"
        confidential.extend((value, incorrect))
        page.close()
        print("PASS", name, "missing, incorrect, valid, same-window reuse refused")
    return confidential


def check_history(db):
    return db.execute("""
        SELECT actor, action, resource, revision, allowed, reason, at
        FROM c03_audit ORDER BY at
    """).fetchall()


def check_files(browser, db):
    owner = login(browser, "owner")
    expect(owner.locator(f'a[href="{FILE}"]')).to_be_visible()
    for path in (B_FILE, PRIVATE):
        expect(owner.locator(f'a[href="{path}"]')).to_have_count(0)
        check_resource(owner, path)
    with owner.expect_download() as event:
        owner.locator(f'a[href="{FILE}"]').click()
    item = event.value
    assert item.suggested_filename == "sample.png" and item.path().read_bytes() == PNG
    check_resource(owner, FILE, allowed=True)
    earlier = check_history(db)
    assert any(who == "owner" and action == "download" and ref == 1 and rev and ok
               for who, action, ref, rev, ok, _, _ in earlier)
    other = login(browser, "other")
    check_resource(other, FILE)
    check_resource(other, B_FILE, allowed=True)
    viewer = login(browser, "viewer")
    expect(viewer.locator("body")).to_contain_text("عرض فقط")
    expect(viewer.locator(f'a[href="{FILE}"]')).to_have_count(0)
    check_resource(viewer, FILE)

    for verdict in (None, "pending", "error"):
        db.execute("UPDATE c03_file SET verdict=%s WHERE id=1", (verdict,))
        check_resource(owner, FILE)
    db.execute("UPDATE c03_file SET verdict='safe' WHERE id=1")
    check_resource(owner, FILE, allowed=True)
    path = Path(os.environ["C03_DIR"]) / "private" / "1"
    assert path.read_bytes() == PNG
    path.unlink()
    check_resource(owner, FILE)
    path.write_bytes(PNG_FIXTURES["A-02"][0])
    check_resource(owner, FILE)
    path.write_bytes(PNG)
    check_resource(owner, FILE, allowed=True)
    db.execute("UPDATE c03_file SET digest=%s WHERE id=1", (PNG_FIXTURES["A-02"][1],))
    check_resource(owner, FILE)
    db.execute("UPDATE c03_file SET digest=%s, checked_project='B' WHERE id=1", (SHA,))
    check_resource(owner, FILE)
    db.execute("UPDATE c03_file SET checked_project='A', revision=revision+1 WHERE id=1")
    check_resource(owner, FILE)
    db.execute("UPDATE c03_file SET revision=revision-1, published=false WHERE id=1")
    check_resource(owner, FILE)
    assert earlier == check_history(db)[:len(earlier)]
    print("PASS private download SHA-256", SHA, "view-only, project, publication, revision, verdict, integrity and withdrawal")
    db.execute("UPDATE c03_file SET published=true WHERE id=1")
    return owner


def check_sessions(browser, db, owner):
    before = owner.context.cookies()
    owner.get_by_role("button", name="خروج").click()
    expect(owner).to_have_url(os.environ["C03_URL"] + "/login/")
    check_resource(owner, FILE)
    # The server-side session must have been removed, not just the browser cookie.
    key = next(c["value"] for c in before if c["name"] == "sessionid")
    assert not db.execute("SELECT 1 FROM django_session WHERE session_key=%s", (key,)).fetchone()
    person = login(browser, "ordinary")
    check_resource(person, FILE, allowed=True)
    check_resource(person, B_FILE, allowed=True)
    db.execute("UPDATE c03_grant SET active=false WHERE username='ordinary' AND project='A'")
    check_resource(person, FILE)
    check_resource(person, B_FILE, allowed=True)
    person.reload()
    expect(person.locator(f'a[href="{FILE}"]')).to_have_count(0)
    db.execute("UPDATE c03_identity SET mfa=true WHERE username='ordinary'")
    check_resource(person, B_FILE)
    login(browser, "ordinary", failure=True)
    disabled = login(browser, "other")
    stale = login(browser, "other")
    db.execute("UPDATE auth_user SET is_active=false WHERE username='other'")
    check_resource(disabled, B_FILE)
    db.execute("UPDATE auth_user SET is_active=true WHERE username='other'")
    check_resource(stale, B_FILE)
    check_resource(login(browser, "other"), B_FILE, allowed=True)
    print("PASS logout, live scope withdrawal, surviving independent access, MFA policy change and stale session after reactivation")
    return key


def journey(browser, db):
    assert db.execute("""
        SELECT NOT has_table_privilege('c03_web', 'c03_audit', 'UPDATE,DELETE,TRUNCATE')
            AND NOT has_table_privilege('c03_web', 'c03_grant', 'UPDATE,INSERT,DELETE')
            AND NOT has_table_privilege('c03_web', 'c03_file', 'UPDATE,INSERT,DELETE')
            AND NOT has_table_privilege('c03_web', 'auth_user', 'UPDATE,INSERT,DELETE')
    """).fetchone()[0]
    print("PASS restricted c03_web, audit append-only, no user/grant/release changes")
    anonymous = browser.new_page(base_url=os.environ["C03_URL"])
    assert anonymous.goto("/login/").status == 200
    check_resource(anonymous, FILE)
    login(browser, "owner", failure=True, wrong_password=True)
    confidential = check_factors(browser)
    owner = check_files(browser, db)
    confidential.append(check_sessions(browser, db, owner))
    history = check_history(db)
    assert all(reason and at and isinstance(ok, bool) for _, _, _, _, ok, reason, at in history)
    assert {(action, ok) for _, action, _, _, ok, _, _ in history} >= {
        ("login", True), ("login", False), ("logout", True), ("list", True),
        ("download", False), ("download", True),
    }
    confidential.extend(os.environ[k] for k in (
        "C03_PASSWORD", "C03_KEY", "DJANGO_SECRET_KEY", "POSTGRES_PASSWORD", "C03_DIR",
    ))
    payload = db.execute("SELECT json_agg(a)::text FROM c03_audit a").fetchone()[0]
    # Compare the exact OTP field, not arbitrary digits of timestamps.
    assert all('"' + value + '"' not in payload if len(value) == 6 else value not in payload
               for value in confidential)
    print("PASS observer retained", len(history), "decisions without test credentials")


if __name__ == "__main__":
    if not __debug__ or os.environ.get("C03_SETUP") != "1":
        raise SystemExit("Run via the disposable C10-03 runner with assertions enabled")
    django.setup()
    if sys.argv[1:] == ["seed"]:
        seed()
    elif sys.argv[1:] == ["run"]:
        with psycopg.connect(
            host="127.0.0.1", port=os.environ["POSTGRES_PORT"], dbname=os.environ["POSTGRES_DB"],
            user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"], autocommit=True,
        ) as observer, sync_playwright() as driver:
            with driver.chromium.launch(
                executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"],
                env={k: os.environ[k] for k in ("HOME", "PATH", "XDG_DATA_HOME", "LANG") if k in os.environ},
            ) as chromium:
                print("Chromium", chromium.version, "ar-EG", observer.info.dbname, observer.info.server_version)
                journey(chromium, observer)
    else:
        raise SystemExit("Use seed or run")

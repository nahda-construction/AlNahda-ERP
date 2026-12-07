"""Chromium acceptance for a test-only, read-only S5 synthetic fixture."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
from secrets import token_hex
import socket
import sqlite3
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from django.contrib.auth.hashers import make_password
from playwright.sync_api import expect, sync_playwright

LIST="/synthetic-owner/reports/"
LOGIN="/synthetic-owner/login/"
FIXTURE_SCHEMA="""
CREATE TABLE account(id INTEGER PRIMARY KEY,username TEXT UNIQUE NOT NULL,password TEXT NOT NULL,
                     kind TEXT NOT NULL CHECK(kind IN ('OWNER','EMPLOYEE')),enabled INTEGER NOT NULL);
CREATE TABLE project(id TEXT PRIMARY KEY,title TEXT NOT NULL);
CREATE TABLE report(id TEXT PRIMARY KEY,project TEXT NOT NULL REFERENCES project,title TEXT NOT NULL,
                    UNIQUE(id,project));
CREATE TABLE published_snapshot(id TEXT PRIMARY KEY,report TEXT NOT NULL,project TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version IN (1,2)),previous TEXT UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('PUBLISHED','INTERNAL_APPROVED','DRAFT')),
    description TEXT NOT NULL,published_at TEXT NOT NULL,
    UNIQUE(id,report,project),UNIQUE(report,version),
    FOREIGN KEY(report,project) REFERENCES report(id,project),
    FOREIGN KEY(previous,report,project) REFERENCES published_snapshot(id,report,project),
    CHECK((version=1 AND previous IS NULL) OR (version=2 AND previous IS NOT NULL)));
CREATE TABLE project_grant(account INTEGER REFERENCES account,project TEXT REFERENCES project,active INTEGER NOT NULL,
                           PRIMARY KEY(account,project));
CREATE TABLE version_grant(account INTEGER REFERENCES account,snapshot TEXT REFERENCES published_snapshot,
                           PRIMARY KEY(account,snapshot));
CREATE TRIGGER fixture_immutable_update BEFORE UPDATE ON published_snapshot
BEGIN SELECT RAISE(ABORT,'synthetic snapshot is immutable'); END;
CREATE TRIGGER fixture_immutable_delete BEFORE DELETE ON published_snapshot
BEGIN SELECT RAISE(ABORT,'synthetic snapshot is immutable'); END;
"""
SAME_TIMESTAMP="2026-01-15 12:00 UTC"
ORIGINAL="الوصف الأصلي للعينة: أعمال رقم ١."
CORRECTED="صُحح وصف التقدم: أعمال رقم ٢."
FOREIGN="SYN-FOREIGN-PROJECT-MARKER"
INTERNAL="SYN-INTERNAL-APPROVAL-NOT-PUBLISHED"
DRAFT="SYN-INTERNAL-DRAFT"
HIDDEN="SYN-UNAVAILABLE-HISTORY"
PRIVATE="SYN-PRIVATE-SOURCE-FIELD"


@contextmanager
def edit(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db


def snapshot(db, ident, report, project, version, previous, body, state="PUBLISHED"):
    db.execute("INSERT INTO published_snapshot VALUES(?,?,?,?,?,?,?,?)",
               (ident,report,project,version,previous,state,body,SAME_TIMESTAMP))


def setup(root,password):
    reader=root/"reader.sqlite3"
    source=root/"separate-source.sqlite3"
    with edit(source) as db:
        db.execute("CREATE TABLE source_material(progress TEXT, internal_note TEXT)")
        db.execute("INSERT INTO source_material VALUES (?,?)",(ORIGINAL,PRIVATE))
    with edit(reader) as db:
        db.executescript(FIXTURE_SCHEMA)
        hashed=make_password(password,hasher="pbkdf2_sha256")
        db.executemany("INSERT INTO account VALUES (?,?,?,?,?)",[
            (1,"synthetic-owner-alpha",hashed,"OWNER",1),(2,"synthetic-owner-beta",hashed,"OWNER",1),
            (3,"synthetic-disabled",hashed,"OWNER",0),(4,"synthetic-employee",hashed,"EMPLOYEE",1),
        ])
        db.executemany("INSERT INTO project VALUES(?,?)",[("a","المشروع الاصطناعي أ"),("b",FOREIGN)])
        db.executemany("INSERT INTO report VALUES(?,?,?)",[
            ("follow","a","تقرير التقدم"),("independent","a","تقرير مستقل"),
            ("outside","b","تقرير خارجي"),("approved","a","تقرير اعتماد داخلي"),("draft","a","تقرير مسودة"),
        ])
        snapshot(db,"v1","follow","a",1,None,ORIGINAL)
        snapshot(db,"hidden","independent","a",1,None,HIDDEN)
        snapshot(db,"independent-current","independent","a",2,"hidden","وصف مستقل ثابت.")
        snapshot(db,"outside-v1","outside","b",1,None,FOREIGN)
        snapshot(db,"approved-v1","approved","a",1,None,INTERNAL,"INTERNAL_APPROVED")
        snapshot(db,"draft-v1","draft","a",1,None,DRAFT,"DRAFT")
        db.executemany("INSERT INTO project_grant VALUES(?,?,1)",[(1,"a"),(2,"b"),(3,"a"),(4,"a")])
        # Disabled and employee records deliberately hold fixture grant rows to prove kind and state still deny.
        db.executemany("INSERT INTO version_grant VALUES(?,?)",[
            (1,"v1"),(1,"independent-current"),(1,"approved-v1"),(1,"draft-v1"),
            (2,"outside-v1"),(3,"v1"),(4,"v1"),
        ])
    return reader,source


@contextmanager
def serve(module,probe_path=None):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port=listener.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    env=os.environ|{"DJANGO_SETTINGS_MODULE":module,"DJANGO_SECRET_KEY":token_hex(32),
        "POSTGRES_HOST":"127.0.0.1","POSTGRES_DB":"unused_owner_probe",
        "POSTGRES_USER":"unused_owner_probe","POSTGRES_PASSWORD":"unused",
        "ERP_INTERNAL_HOSTS":"localhost,127.0.0.1","ERP_OWNER_HOSTS":"owner.localhost"}
    if probe_path:
        env|={"ERP_OWNER_PROBE_KEY":token_hex(32),"ERP_OWNER_PROBE_FIXTURE":str(probe_path)}
    health=LOGIN if probe_path else "/employees/login/"
    with subprocess.Popen([sys.executable,"-m","gunicorn","--no-control-socket","--bind",f"127.0.0.1:{port}","config.wsgi"],
                          env=env) as server:
        try:
            end=monotonic()+15
            while True:
                try:
                    with urlopen(origin+health,timeout=1) as response:
                        assert response.status==200
                    break
                except (URLError,TimeoutError):
                    if monotonic()>end or server.poll() is not None:
                        raise
                    sleep(.1)
            yield origin
        finally:
            server.terminate()
            server.wait(timeout=10)


def signin(browser,origin,user,password,ok=True):
    page=browser.new_page()
    page.goto(origin+LOGIN)
    page.locator('[name="username"]').fill(user)
    page.locator('[name="password"]').fill(password)
    with page.expect_response(lambda r:r.request.method=="POST" and r.url==origin+LOGIN) as response:
        page.get_by_role("button",name="دخول").click()
    assert response.value.status==(302 if ok else 404)
    if ok:
        page.wait_for_url(origin+LIST)
        assert page.request.get(origin+LIST).status==200
        assert any(c["name"]=="synthetic_owner_probe" for c in page.context.cookies())
    return page


def denied(response):
    assert response.status==404, response.status
    assert response.text()=="غير متاح"
    assert "private" in response.headers["cache-control"] and "no-store" in response.headers["cache-control"]
    assert not {"x-report-count","x-version-count","x-project-id"} & response.headers.keys()


def digest_bytes(*paths):
    from hashlib import sha256
    return tuple(sha256(path.read_bytes()).hexdigest() for path in paths)


def must_reject(fixture,action):
    try:
        with edit(fixture) as db:
            action(db)
    except sqlite3.IntegrityError:
        return
    raise AssertionError("Invalid synthetic snapshot relation or rewrite unexpectedly committed.")


def run():
    if not __debug__:
        raise SystemExit("Run this fixture only with assertions enabled.")
    os.environ["DJANGO_SETTINGS_MODULE"]="tests.owner_probe_settings"
    # Hashing is performed with an explicit configured fixture-only test provider.
    from django.conf import settings
    settings.configure(PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
    with tempfile.TemporaryDirectory(prefix="s5-probe-temp-") as disposable:
        root=Path(disposable).with_name("erp-owner-probe-synthetic-"+token_hex(6))
        Path(disposable).rename(root)
        try:
            password=token_hex(16)
            fixture,source=setup(root,password)
            chromium_path=os.environ.get("FLOW_CHROMIUM")
            launch={"args":["--host-resolver-rules=MAP owner.localhost 127.0.0.1"]}
            if chromium_path:
                launch["executable_path"]=chromium_path
            with sync_playwright() as playwright:
                browser=playwright.chromium.launch(**launch)
                with serve("config.settings") as baseline:
                    default=browser.new_page()
                    assert default.goto(baseline+"/employees/login/").status==200
                    assert default.goto(baseline+LIST).status==404
                    owner=f"http://owner.localhost:{urlsplit(baseline).port}"
                    assert default.goto(owner+"/employees/login/").status==404
                    assert default.goto(owner+LIST).status==404
                with serve("tests.owner_probe_settings",fixture) as origin:
                    start_files=digest_bytes(fixture,source)
                    assert browser.new_page().goto(origin+"/employees/login/").status==404
                    anonymous=browser.new_page()
                    denied(anonymous.request.get(origin+LIST))
                    for name in ("synthetic-disabled","synthetic-employee"):
                        actor=signin(browser,origin,name,password,ok=False)
                        denied(actor.request.get(origin+LIST))
                    alpha=signin(browser,origin,"synthetic-owner-alpha",password)
                    beta=signin(browser,origin,"synthetic-owner-beta",password)
                    assert digest_bytes(fixture,source)==start_files
                    expect(alpha.locator("main li")).to_have_count(2)
                    expect(beta.locator("main li")).to_have_count(1)
                    for marker in (FOREIGN,INTERNAL,DRAFT,HIDDEN,PRIVATE,"تقرير اعتماد داخلي","تقرير مسودة","تقرير خارجي"):
                        assert marker not in alpha.content()
                    for rejected in ("approved/","approved/versions/approved-v1/","draft/","outside/",
                                     "outside/versions/outside-v1/","independent/versions/hidden/"):
                        denied(alpha.request.get(origin+LIST+rejected))
                    denied(beta.request.get(origin+LIST+"follow/"))
                    denied(beta.request.get(origin+LIST+"follow/versions/v1/"))
                    assert beta.goto(origin+LIST+"outside/").status==200
                    expect(beta.get_by_text(FOREIGN,exact=True)).to_have_count(1)
                    alpha.get_by_role("link",name="تقرير التقدم").click()
                    expect(alpha.locator("#version")).to_have_text("V1")
                    expect(alpha.locator("#progress")).to_have_text(ORIGINAL)
                    approval_guard=next(c["value"] for c in alpha.context.cookies() if c["name"]=="csrftoken")
                    for suffix in ("","follow/","follow/versions/v1/","follow/publish/"):
                        result=alpha.request.post(origin+LIST+suffix,form={"action":"publish","csrfmiddlewaretoken":approval_guard})
                        assert result.status==404
                    assert digest_bytes(fixture,source)==start_files

                    # The offline harness prepares V2 from corrected synthetic text. No reader request writes it.
                    with edit(source) as db:
                        db.execute("UPDATE source_material SET progress=?",(CORRECTED,))
                        approved_text=db.execute("SELECT progress FROM source_material").fetchone()[0]
                    must_reject(fixture,lambda db:snapshot(db,"cross","follow","a",2,"outside-v1","bad correlation"))
                    with edit(fixture) as db:
                        snapshot(db,"v2","follow","a",2,"v1",approved_text)
                        db.execute("INSERT INTO version_grant VALUES(1,'v2')")
                    must_reject(fixture,lambda db:snapshot(db,"duplicate","follow","a",2,"v1","bad branch"))
                    must_reject(fixture,lambda db:db.execute("UPDATE published_snapshot SET description='bad' WHERE id='v1'"))
                    with edit(source) as db:
                        db.execute("UPDATE source_material SET progress='SYN-LATER-UNPUBLISHED-SOURCE'")
                    corrected_files=digest_bytes(fixture,source)

                    alpha.reload()
                    expect(alpha.locator("#version")).to_have_text("V2")
                    expect(alpha.locator("#progress")).to_have_text(CORRECTED)
                    assert SAME_TIMESTAMP in alpha.content() and "SYN-LATER-UNPUBLISHED-SOURCE" not in alpha.content()
                    expect(alpha.locator("#versions li")).to_have_count(2)
                    alpha.locator("#versions").get_by_role("link",name="V1").click()
                    expect(alpha.locator("#progress")).to_have_text(ORIGINAL)
                    assert SAME_TIMESTAMP in alpha.content()
                    alpha.goto(origin+LIST+"independent/")
                    expect(alpha.locator("#version")).to_have_text("V2")
                    expect(alpha.locator("#progress")).to_have_text("وصف مستقل ثابت.")
                    expect(alpha.locator("#versions li")).to_have_count(1)
                    denied(alpha.request.get(origin+LIST+"independent/versions/hidden/"))
                    denied(alpha.request.get(origin+LIST+"follow/versions/independent-current/"))
                    assert digest_bytes(fixture,source)==corrected_files

                    cookie_before=next(c["value"] for c in alpha.context.cookies() if c["name"]=="synthetic_owner_probe")
                    with edit(fixture) as db:
                        db.execute("UPDATE project_grant SET active=0 WHERE account=1 AND project='a'")
                    revoked_files=digest_bytes(fixture,source)
                    for suffix in ("","follow/","follow/versions/v1/","follow/versions/v2/","independent/"):
                        denied(alpha.request.get(origin+LIST+suffix))
                    assert next(c["value"] for c in alpha.context.cookies() if c["name"]=="synthetic_owner_probe")==cookie_before
                    assert beta.reload().status==200
                    assert digest_bytes(fixture,source)==revoked_files
                    print(f"Chromium {browser.version}: OPR-01–05 pass, only offline fixture writers changed their files")
                browser.close()
        finally:
            import shutil
            shutil.rmtree(root)


if __name__=="__main__":
    run()

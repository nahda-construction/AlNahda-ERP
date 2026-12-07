"""Real synthetic PostgreSQL/Chromium acceptance for S5 staff progress drafts."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import subprocess
import sys
from time import monotonic,sleep
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core import signing
from playwright.sync_api import expect,sync_playwright
import psycopg
from psycopg import sql

LOGIN="/synthetic-staff/login/"
BASE_NOTE="ملاحظة اصطناعية مع نص عادي <b>لا تنسيق</b>"
INPUTS=("start_date","end_date","title","note","csrfmiddlewaretoken")


def scope_url(project,item):
    return f"/synthetic-staff/projects/{project}/items/{item}/progress/"


@contextmanager
def serve(module,env=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    settings_env=os.environ|{"DJANGO_SETTINGS_MODULE":module,"DJANGO_SECRET_KEY":token_hex(32),
        "POSTGRES_HOST":"127.0.0.1","POSTGRES_DB":"unused_synthetic_default","POSTGRES_USER":"unused_synthetic_default",
        "POSTGRES_PASSWORD":"unused","ERP_INTERNAL_HOSTS":"localhost,127.0.0.1","ERP_OWNER_HOSTS":"owner.localhost"}|(env or {})
    ready=LOGIN if env else "/employees/login/"
    with subprocess.Popen([sys.executable,"-m","gunicorn","--no-control-socket","--bind",f"127.0.0.1:{port}","config.wsgi"],
                          env=settings_env) as server:
        try:
            until=monotonic()+15
            while True:
                try:
                    with urlopen(origin+ready,timeout=1) as response:
                        assert response.status==200
                    break
                except (URLError,TimeoutError):
                    if monotonic()>until or server.poll() is not None:
                        raise
                    sleep(.1)
            yield origin
        finally:
            server.terminate()
            server.wait(timeout=10)


def sign_actor(browser,origin,name,password,ok=True):
    page=browser.new_page()
    page.goto(origin+LOGIN)
    page.locator('[name="username"]').fill(name)
    page.locator('[name="password"]').fill(password)
    with page.expect_response(lambda r:r.request.method=="POST" and r.url==origin+LOGIN) as result:
        page.get_by_role("button",name="دخول").click()
    assert result.value.status==(200 if ok else 404)
    if ok:
        assert "synthetic_staff_progress" in {c["name"] for c in page.context.cookies()}
    return page


def forbidden(response):
    assert response.status==404
    assert response.text()=="غير متاح"
    assert "private" in response.headers["cache-control"] and "no-store" in response.headers["cache-control"]


def provision(owner,conn,role,pw):
    schema=Path(__file__).with_name("staff_progress_fixture.sql").read_text()
    owner.execute(schema)
    name=sql.Identifier(role)
    owner.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(name,sql.Literal(pw)))
    owner.execute(sql.SQL("REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(conn["dbname"])))
    owner.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(conn["dbname"]),name))
    owner.execute(sql.SQL("GRANT USAGE ON SCHEMA stage_synthetic TO {}").format(name))
    for function in ("fixture_login(text)","fixture_read(integer,uuid,uuid,uuid)",
                     "fixture_create(integer,uuid,uuid,date,date,text,text)"):
        owner.execute(sql.SQL(f"GRANT EXECUTE ON FUNCTION stage_synthetic.{function} TO {{}}").format(name))
    with psycopg.connect(**(conn|{"user":role,"password":pw})) as restricted:
        assert restricted.execute("""
            SELECT has_table_privilege(current_user,'stage_synthetic.actor','SELECT,INSERT,UPDATE,DELETE'),
              has_table_privilege(current_user,'stage_synthetic.project','SELECT,INSERT,UPDATE,DELETE'),
              has_table_privilege(current_user,'stage_synthetic.item','SELECT,INSERT,UPDATE,DELETE'),
              has_table_privilege(current_user,'stage_synthetic.assignment','SELECT,INSERT,UPDATE,DELETE'),
              has_table_privilege(current_user,'stage_synthetic.source_evidence','SELECT,INSERT,UPDATE,DELETE'),
              has_table_privilege(current_user,'stage_synthetic.draft','SELECT,INSERT,UPDATE,DELETE'),
              has_function_privilege(current_user,'stage_synthetic.scope_for(integer,uuid,uuid,boolean)','EXECUTE'),
              has_database_privilege(current_user,current_database(),'TEMP')
        """).fetchone()==(False,)*8


def run():
    name=os.environ.get("STAFF_DRAFT_QA_DB","")
    if not __debug__ or not re.fullmatch(r"erp_staff_draft_[a-f0-9]{12}",name):
        raise SystemExit("Use a uniquely named freshly created PostgreSQL 18 database on a dedicated loopback cluster.")
    settings.configure(PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
    conn={"dbname":name,"host":"127.0.0.1","port":5432,
          "user":os.environ["STAFF_DRAFT_SETUP_USER"],"password":os.environ["STAFF_DRAFT_SETUP_PASSWORD"]}
    with psycopg.connect(**conn,autocommit=True) as owner:
        oid,version=owner.execute("""
            SELECT d.oid,current_setting('server_version_num')::int FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba
            WHERE d.datname=current_database() AND r.rolname=current_user AND host(inet_server_addr())='127.0.0.1'
        """).fetchone()
        assert version//10000==18
        assert owner.execute("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')").fetchone()==(0,)
        role,pw,key,password="erp_stdraft_"+token_hex(5),token_hex(16),token_hex(48),token_hex(16)
        provision(owner,conn,role,pw)
        active,other_same,foreign,closed=(uuid4() for _ in range(4))
        project,other_project=uuid4(),uuid4()
        source=uuid4()
        with owner.cursor() as c:
            hashed=make_password(password,hasher="pbkdf2_sha256")
            c.executemany("INSERT INTO stage_synthetic.actor VALUES (%s,%s,%s,%s,%s)",[
                (1,"synthetic-engineer", "NAMED_ENGINEER",hashed,True),
                (2,"synthetic-other-item", "NAMED_ENGINEER",hashed,True),
                (3,"synthetic-other-project", "NAMED_ENGINEER",hashed,True),
                (4,"synthetic-disabled", "NAMED_ENGINEER",hashed,False),
                (5,"synthetic-owner", "OWNER",hashed,True),
                (6,"synthetic-general-employee", "EMPLOYEE",hashed,True),
            ])
            c.executemany("INSERT INTO stage_synthetic.project VALUES (%s,%s)",[(project,"المشروع الاصطناعي أ"),(other_project,"مشروع خارجي")])
            c.executemany("INSERT INTO stage_synthetic.item VALUES (%s,%s,%s,%s)",[
                (active,project,"البند الأصلي الاصطناعي",True),(other_same,project,"بند مختلف",True),
                (foreign,other_project,"بند خارجي",True),(closed,project,"بند مغلق",False),
            ])
            c.executemany("INSERT INTO stage_synthetic.assignment VALUES (%s,%s,%s,true)",[
                (1,project,active),(2,project,other_same),(3,other_project,foreign),(1,project,closed),
                (4,project,active),(5,project,active),(6,project,active),
            ])
            c.execute("INSERT INTO stage_synthetic.source_evidence VALUES (%s,%s,%s,%s,%s)",
                      (source,project,active,"SYN-SOURCE-EVIDENCE","m²"))
        measures=owner.execute("SELECT * FROM stage_synthetic.source_evidence").fetchall()
        original_scope=owner.execute("SELECT * FROM stage_synthetic.project ORDER BY id").fetchall()

        def drafts():
            return owner.execute("SELECT * FROM stage_synthetic.draft ORDER BY id").fetchall()

        def source_untouched():
            assert owner.execute("SELECT * FROM stage_synthetic.source_evidence").fetchall()==measures
            assert owner.execute("SELECT * FROM stage_synthetic.project ORDER BY id").fetchall()==original_scope

        scope=signing.dumps({"oid":oid,"name":name,"role":role},key=key,salt="erp.staff-draft.synthetic")
        env={"ERP_STAFF_DRAFT_TEST_KEY":key,"ERP_STAFF_DRAFT_SCOPE":scope,"ERP_STAFF_DRAFT_PASSWORD":pw}
        path=scope_url(project,active)
        paths=(scope_url(project,other_same),scope_url(other_project,foreign),scope_url(project,closed))
        launch={"args":["--host-resolver-rules=MAP owner.localhost 127.0.0.1"]}
        if os.environ.get("FLOW_CHROMIUM"):
            launch["executable_path"]=os.environ["FLOW_CHROMIUM"]
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(**launch)
            with serve("config.settings") as existing:
                unchanged=browser.new_page()
                assert unchanged.goto(existing+"/employees/login/").status==200
                assert unchanged.goto(existing+path).status==404
                owner_host=f"http://owner.localhost:{urlsplit(existing).port}"
                assert unchanged.goto(owner_host+"/employees/login/").status==404
                assert unchanged.goto(owner_host+path).status==404
            with serve("tests.staff_progress_settings",env) as origin:
                author=sign_actor(browser,origin,"synthetic-engineer",password)
                assert author.goto(origin+path).status==200
                expect(author.locator("html")).to_have_attribute("dir","rtl")
                for name_field,value in zip(INPUTS,("2026-01-10","2026-01-15","عنوان تقرير تجريبي",BASE_NOTE)):
                    author.locator(f'[name="{name_field}"]').fill(value)
                data={key:author.locator(f'[name="{key}"]').input_value() for key in INPUTS}
                for bad in ({"start_date":"2026-02-05"},{"end_date":"bad"},{"note":"A"*2001},{"title":"A"*121},{"note":"  "}):
                    assert author.request.post(origin+path,form=data|bad).status==400
                forbidden(author.request.post(origin+path,form=data|{"item":str(other_same)}))
                for blocked in paths:
                    forbidden(author.request.get(origin+blocked))
                    forbidden(author.request.post(origin+blocked,form=data))
                for name_actor in ("synthetic-disabled","synthetic-owner","synthetic-general-employee"):
                    outsider=sign_actor(browser,origin,name_actor,password,ok=False)
                    csrf=next(c["value"] for c in outsider.context.cookies() if c["name"]=="csrftoken")
                    forbidden(outsider.request.get(origin+path))
                    forbidden(outsider.request.post(origin+path,form=data|{"csrfmiddlewaretoken":csrf}))
                forbidden(browser.new_page().request.get(origin+path))
                assert drafts()==[]
                source_untouched()

                author.get_by_role("button",name="حفظ المسودة الداخلية").click()
                saved=author.url
                expect(author.locator("p[role=status]")).to_contain_text("DRAFT")
                expect(author.locator("#note")).to_have_text(BASE_NOTE)
                expect(author.locator("#note b")).to_have_count(0)
                assert len(drafts())==1
                first=drafts()[0]
                assert (str(first[0]),first[1:6])==(saved.rstrip("/").split("/")[-1],
                    (1,project,active,"المشروع الاصطناعي أ","البند الأصلي الاصطناعي"))
                assert first[-1]=="DRAFT"
                new_session=sign_actor(browser,origin,"synthetic-engineer",password)
                assert new_session.goto(saved).status==200
                expect(new_session.locator("#note")).to_have_text(BASE_NOTE)
                assert len(drafts())==1
                for peer,own in (("synthetic-other-item",paths[0]),("synthetic-other-project",paths[1])):
                    limited=sign_actor(browser,origin,peer,password)
                    assert limited.goto(origin+own).status==200  # Their own valid ordinary fixture control.
                    csrf=limited.locator('[name="csrfmiddlewaretoken"]').input_value()
                    forbidden(limited.request.get(saved))
                    forbidden(limited.request.post(origin+path,form=data|{"csrfmiddlewaretoken":csrf}))
                assert drafts()==[first]
                source_untouched()

                # Revision is controlled only by the isolated setup owner. Already saved reference labels must not drift.
                owner.execute("UPDATE stage_synthetic.item SET label='SYN-CHANGED-ITEM-LABEL' WHERE id=%s",(active,))
                assert new_session.reload().status==200
                expect(new_session.locator("#item")).to_have_text("البند الأصلي الاصطناعي")
                repeat_form=new_session.request.get(origin+path)
                assert repeat_form.status==200 and "SYN-CHANGED-ITEM-LABEL" in repeat_form.text()
                assert new_session.request.post(origin+path,form=data|{"title":"مسودة أخرى لنفس الفترة","csrfmiddlewaretoken":next(c["value"] for c in new_session.context.cookies() if c["name"]=="csrftoken")}).status==200
                rows=drafts()
                assert len(rows)==2 and first in rows  # same-date independent drafts are allowed.
                repeated=next(row for row in rows if row[0]!=first[0])
                assert repeated[1:4]==first[1:4] and repeated[6:8]==first[6:8]
                assert repeated[5]=="SYN-CHANGED-ITEM-LABEL"
                source_untouched()

                cookies=new_session.context.cookies()
                saved_cookie=next(c["value"] for c in cookies if c["name"]=="synthetic_staff_progress")
                revoke_csrf=next(c["value"] for c in cookies if c["name"]=="csrftoken")
                owner.execute("UPDATE stage_synthetic.assignment SET active=false WHERE (actor,project,item)=(%s,%s,%s)",
                              (1,project,active))
                forbidden(new_session.request.get(origin+path))
                forbidden(new_session.request.get(saved))
                forbidden(new_session.request.post(origin+path,form=data|{"csrfmiddlewaretoken":revoke_csrf}))
                assert saved_cookie==next(c["value"] for c in new_session.context.cookies() if c["name"]=="synthetic_staff_progress")
                assert drafts()==rows
                source_untouched()
            print(f"Chromium {browser.version}; PostgreSQL {version}; disposable OID {oid}; D01–D04 passed")
            browser.close()


if __name__=="__main__":
    run()

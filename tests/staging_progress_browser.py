"""Genuine HTTPS staging app / native session browser acceptance on a disposable database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime
from hashlib import sha256
import http.client
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic,sleep
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import django
from playwright.sync_api import expect,sync_playwright
from psycopg import Error,sql

from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_owner_current import verify_current, verify_pointer_permissions
from tests.staging_progress_owner_lifecycle import (
    exact_concurrent_replay, queued_exports, verify_lifecycle_denied, verify_lifecycle_visible,
)
from tests.staging_progress_owner_note import NOTE as OWNER_NOTE, send as owner_note_post, verify_owner_note, verify_revoked_note
from tests.staging_progress_owner_pdf import browser_pdf_controls,probe_pdf_printer
from tests.staging_progress_owner_xlsx import browser_xlsx_controls,revoked_xlsx_denial
from tests.staging_progress_attachment_fixtures import PNG_FIXTURES,PRIVATE_V2_PNG,PRIVATE_V2_SHA

STAFF="staff-progress.localhost"
OWNER="owner-progress.localhost"
DRAFTS="/employees/progress/"
CREATE=DRAFTS+"new/"
LOGIN="/employees/login/"
LOGOUT="/employees/logout/"
NOTE="نص اصطناعي ثابت، ولا تنسيق <b>هنا</b>"


@contextmanager
def staging(env):
    with socket.socket() as socket_listener:
        socket_listener.bind(("127.0.0.1",0))
        back=socket_listener.getsockname()[1]
    with subprocess.Popen([sys.executable,"-m","gunicorn","--no-control-socket","--bind",
          f"127.0.0.1:{back}",("tests.staging_progress_owner_lifecycle_wsgi:application"
                              if "FLOW_OWNER_LIFECYCLE_BARRIER" in env else "config.wsgi")],env=os.environ|env) as worker, TemporaryDirectory() as folder:
        try:
            until=monotonic()+20
            while True:
                try:
                    conn=http.client.HTTPConnection("127.0.0.1",back,timeout=1)
                    conn.request("GET","/healthz/",headers={"Host":STAFF,"X-Forwarded-Proto":"https"})
                    answered=conn.getresponse()
                    assert answered.status==200,answered.status
                    conn.close()
                    break
                except (OSError,http.client.HTTPException):
                    if worker.poll() is not None or monotonic()>until:
                        raise
                    sleep(.1)
            root=Path(folder)
            crt,key=root/"crt.pem",root/"key.pem"
            subprocess.run(["openssl","req","-x509","-nodes","-newkey","rsa:2048","-days","1","-subj",
                            f"/CN={STAFF}","-keyout",str(key),"-out",str(crt)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)

            class Proxy(BaseHTTPRequestHandler):
                def handle_erp(self):
                    # This fixture TLS front end never trusts client-forwarded headers.
                    data=self.rfile.read(int(self.headers.get("Content-Length","0")))
                    headers={k:self.headers[k] for k in ("Host","Cookie","Content-Type","Referer","Origin","X-CSRFToken")
                             if k in self.headers}
                    headers["X-Forwarded-Proto"]="https"
                    conn=http.client.HTTPConnection("127.0.0.1",back,timeout=10)
                    try:
                        conn.request(self.command,self.path,body=data,headers=headers)
                        received=conn.getresponse()
                        body=received.read()
                        self.send_response(received.status)
                        for name,value in received.getheaders():
                            if name.lower() not in {"connection","content-length","transfer-encoding","server","date"}:
                                self.send_header(name,value)
                        self.send_header("Content-Length",str(len(body)))
                        self.end_headers()
                        if self.command!="HEAD":
                            self.wfile.write(body)
                    finally:
                        conn.close()

                do_GET=do_POST=do_HEAD=handle_erp

                def log_message(self,*args):
                    pass

            with ThreadingHTTPServer(("127.0.0.1",0),Proxy) as front:
                context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(str(crt),str(key))
                front.socket=context.wrap_socket(front.socket,server_side=True)
                running=Thread(target=front.serve_forever,daemon=True)
                running.start()
                try:
                    port=front.server_address[1]
                    tls=http.client.HTTPSConnection("127.0.0.1",port,context=ssl._create_unverified_context(),timeout=3)
                    tls.request("GET","/healthz/",headers={"Host":STAFF})
                    assert tls.getresponse().status==200
                    tls.close()
                    yield f"https://{STAFF}:{port}",f"https://{OWNER}:{port}"
                finally:
                    front.shutdown()
                    running.join(timeout=5)
        finally:
            worker.terminate()
            worker.wait(timeout=10)


def signin(browser,origin,user,password,*,ok=True):
    context=browser.new_context(ignore_https_errors=True)
    page=context.new_page()
    page.goto(origin+LOGIN+"?next="+DRAFTS)
    page.locator('[name="username"]').fill(user)
    page.locator('[name="password"]').fill(password)
    with page.expect_response(lambda r:r.request.method=="POST" and r.url.startswith(origin+LOGIN)) as response:
        page.locator('button[type="submit"]').click()
    assert response.value.status==(302 if ok else 200)
    if ok:
        page.wait_for_url(origin+DRAFTS)
        session=next(c for c in context.cookies() if c["name"]=="sessionid")
        assert session["secure"]
    return page


def post(page,origin,path,form):
    csrf=next(c["value"] for c in page.context.cookies() if c["name"]=="csrftoken")
    return page.evaluate("""async ([path,form])=>{
        const response=await fetch(path,{method:'POST',body:new URLSearchParams(form)});
        return response.status;
    }""",[path,form|{"csrfmiddlewaretoken":csrf}])


def get(page,path):
    return page.evaluate("async path => (await fetch(path)).status",path)


def grant_lifecycle(role):
    from django.db import connection
    with connection.cursor() as cursor:
        for contract in ("progress_owner_v2_choices(integer,uuid)",
                         "progress_release_owner_v2(integer,uuid,text,text,uuid)",
                         "progress_owner_withdraw_view(integer,uuid)",
                         "progress_owner_withdraw_list(integer)",
                         "progress_owner_withdraw(integer,uuid,text)"):
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public."+contract+" TO {}").format(sql.Identifier(role)))


def provision(db,role,password):
    from django.db import connection
    with connection.cursor() as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(sql.Identifier(role),sql.Literal(password)))
        name=sql.Identifier(role)
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]),name))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        c.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(name,name,name))
        for signature in ("progress_choices(integer)","progress_my_drafts(integer,uuid)",
                          "progress_save_draft(integer,bigint,date,date,text,text)",
                          "progress_review_read(integer,uuid,boolean)","progress_review_write(integer,uuid,text,text)",
                          "progress_replacement_for(integer,uuid)","progress_save_replacement(integer,uuid,text,text)",
                          "progress_technical_review_read(integer,uuid,boolean)",
                          "progress_complete_technical_review(integer,uuid)",
                          "progress_internal_approval_read(integer,uuid,boolean)",
                          "progress_record_internal_approval(integer,uuid)",
                          "progress_publication_read(integer,uuid)","progress_register_publication(integer,uuid)",
                          "progress_owner_read(integer,uuid)","progress_release_owner_projection_images(integer,uuid,text,text,uuid[])",
                          "progress_owner_attachment_choices(integer,uuid)","progress_owner_attachment_list(integer,uuid)",
                          "progress_owner_attachment_bytes(integer,uuid,uuid)","progress_record_owner_note(integer,uuid,uuid,text)"):
            c.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public."+signature+" TO {}").format(name))
    if os.environ.get("FLOW_OWNER_CURRENT_BACKFILL")!="1":
        grant_lifecycle(role)
    with runtime_connection(db,role,password) as connection:
        assert connection.execute("""
            SELECT has_table_privilege(current_user,'progress_reports_syntheticassignment','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticdraft','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'contracts_synthetictechnicalhistorymeasurement','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'access_control_projectaccess','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.progress_scope_rows(integer)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticreviewevent','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticreviewer','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_can_review(integer,bigint)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticdraftreplacement','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_synthetictechnicalreview','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticapprovalentitlement','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticinternalapproval','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_can_approve(integer,bigint,integer)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticpublicationentitlement','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticpublicationrecord','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_can_register_publication(integer,bigint)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticownerprojectgrant','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticownertextprojection','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_owner_allowed(integer,uuid)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticfixtureimage','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'progress_reports_syntheticownerattachment','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_release_owner_projection(integer,uuid,text,text)','EXECUTE'),
                   has_table_privilege(current_user,'progress_reports_syntheticprivatev2image','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_read_private_v2_image(integer,uuid,uuid)','EXECUTE')
        """).fetchone()==(False,)*25


def race_progress_review(db,role,password,active_grant,actor,draft_ids):
    """Verify real PostgreSQL lock waits using only fixture administration and approved functions."""
    write_sql="SELECT public.progress_review_write(%s,%s,'CHANGES_REQUESTED',%s)"
    grant_sql="UPDATE public.progress_reports_syntheticreviewer SET active=%s WHERE id=%s"
    word="سبب متطابق للاختبار"
    revoke_first,write_first,replay_key=draft_ids

    with (
        runtime_connection(db,db["USER"],db["PASSWORD"]) as admin,
        runtime_connection(db,db["USER"],db["PASSWORD"]) as observer,
        runtime_connection(db,role,password) as first,
        runtime_connection(db,role,password) as second,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        observer.autocommit=True
        for conn in (admin,first,second):
            conn.execute("SET statement_timeout='10s'")
            conn.commit()

        def pid(conn):
            return conn.info.backend_pid

        def blocked(waiter,holder):
            ends=monotonic()+5
            while monotonic()<ends:
                blockers=observer.execute("SELECT pg_blocking_pids(%s)",(pid(waiter),)).fetchone()[0]
                if pid(holder) in blockers:
                    return
                sleep(.02)
            raise AssertionError("Expected overlapping database transactions did not block")

        def apply(conn,key,reason=word):
            try:
                event_id=conn.execute(write_sql,(actor,key,reason)).fetchone()[0]
                conn.commit()
                return event_id
            except Error as exc:
                conn.rollback()
                return exc.sqlstate

        def hold(key):
            return first.execute(write_sql,(actor,key,word)).fetchone()[0]

        def snapshot(key):
            return observer.execute("""SELECT id,reason FROM public.progress_reports_syntheticreviewevent
                 WHERE draft_id=%s AND kind='CHANGES_REQUESTED'""",(key,)).fetchall()

        def set_review(active):
            admin.execute(grant_sql,(active,active_grant))
            admin.commit()

        # Revocation owns the row, ordinary authorized request demonstrably waits then fails.
        admin.execute(grant_sql,(False,active_grant))
        denied=executor.submit(apply,second,revoke_first)
        try:
            blocked(second,admin)
        finally:
            admin.commit()
        assert denied.result(timeout=10)=="42501" and snapshot(revoke_first)==[]
        set_review(True)

        # Transition owns the row first; revocation waits until the valid event commits.
        event_id=hold(write_first)
        revoker=executor.submit(set_review,False)
        try:
            blocked(admin,first)
        finally:
            first.commit()
        revoker.result(timeout=10)
        assert snapshot(write_first)==[(event_id,word)]
        assert apply(second,write_first)=="42501"
        try:
            second.execute("SELECT public.progress_review_read(%s,%s,TRUE)",(actor,write_first))
        except Error as exc:
            assert exc.sqlstate=="42501"
            second.rollback()
        else:
            raise AssertionError("Revoked reviewer retained detail access")
        set_review(True)

        # Replay is in flight (not just two sequential calls) before committing the first event.
        event_id=hold(replay_key)
        replay=executor.submit(apply,second,replay_key)
        try:
            blocked(second,first)
        finally:
            first.commit()
        assert replay.result(timeout=10)==event_id
        assert apply(second,replay_key,"سبب مختلف")=="22023"
        assert snapshot(replay_key)==[(event_id,word)]


def race_replacements(db,role,password,actor,originals):
    command="SELECT public.progress_save_replacement(%s,%s,%s,%s)"
    with (
        runtime_connection(db,role,password) as first,
        runtime_connection(db,role,password) as second,
        runtime_connection(db,db["USER"],db["PASSWORD"]) as observer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        observer.autocommit=True
        for conn in (first,second):
            conn.execute("SET statement_timeout='10s'")
            conn.commit()

        def apply(params):
            try:
                saved=second.execute(command,params).fetchone()[0]
                second.commit()
                return saved
            except Error as exc:
                second.rollback()
                return exc.sqlstate

        for key,other_note in zip(originals,("نص مطابق","نص مختلف"),strict=True):
            before={r[0] for r in observer.execute("SELECT id FROM public.progress_reports_syntheticdraft")}
            args=(actor,key,"نسخة سباق اصطناعية","نص مطابق")
            child=first.execute(command,args).fetchone()[0]
            pending=executor.submit(apply,args[:3]+(other_note,))
            try:
                ends=monotonic()+5
                while monotonic()<ends:
                    blockers=observer.execute("SELECT pg_blocking_pids(%s)",(second.info.backend_pid,)).fetchone()[0]
                    if first.info.backend_pid in blockers:
                        break
                    sleep(.02)
                else:
                    raise AssertionError("Expected an overlapping replacement request")
            finally:
                first.commit()
            assert pending.result(timeout=10)==(child if other_note==args[3] else "22023")
            rows=observer.execute("""SELECT r.replacement_id FROM public.progress_reports_syntheticdraftreplacement r
                JOIN public.progress_reports_syntheticreviewevent e ON e.id=r.requested_change_id
                WHERE e.draft_id=%s AND e.kind='CHANGES_REQUESTED'""",(key,)).fetchall()
            assert rows==[(child,)]
            after={r[0] for r in observer.execute("SELECT id FROM public.progress_reports_syntheticdraft")}
            assert after==before|{child}


def race_technical_review(db,role,password,reviewer,originals):
    finish="SELECT public.progress_complete_technical_review(%s,%s)"
    change="SELECT public.progress_review_write(%s,%s,'CHANGES_REQUESTED','سبب طلب التعديل المتزامن')"
    with (
        runtime_connection(db,role,password) as first,
        runtime_connection(db,role,password) as second,
        runtime_connection(db,db["USER"],db["PASSWORD"]) as observer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        observer.autocommit=True
        for conn in (first,second):
            conn.execute("SET statement_timeout='10s'")
            conn.commit()

        def apply(query, key):
            try:
                result=second.execute(query,(reviewer,key)).fetchone()[0]
                second.commit()
                return result
            except Error as exc:
                second.rollback()
                return exc.sqlstate

        for key,head,tail in zip(originals,(change,finish,finish),(finish,change,finish),strict=True):
            original_id=first.execute(head,(reviewer,key)).fetchone()[0]
            pending=executor.submit(apply,tail,key)
            try:
                ends=monotonic()+5
                while monotonic()<ends:
                    blockers=observer.execute("SELECT pg_blocking_pids(%s)",(second.info.backend_pid,)).fetchone()[0]
                    if first.info.backend_pid in blockers:
                        break
                    sleep(.02)
                else:
                    raise AssertionError("Expected concurrent review action to wait")
            finally:
                first.commit()
            result=pending.result(timeout=10)
            proof=observer.execute("""SELECT id FROM public.progress_reports_synthetictechnicalreview
                WHERE draft_id=%s""",(key,)).fetchall()
            returned=observer.execute("""SELECT id FROM public.progress_reports_syntheticreviewevent
                WHERE draft_id=%s AND kind='CHANGES_REQUESTED'""",(key,)).fetchall()
            if head==change:
                assert result=="22023" and proof==[] and returned==[(original_id,)]
            elif tail==change:
                assert proof==[(original_id,)] and isinstance(result,int) and returned==[(result,)]
            else:
                assert proof==[(original_id,)] and result==original_id and returned==[]


def race_internal_approval(db,role,password,manager,reviewer,originals):
    approve="SELECT public.progress_record_internal_approval(%s,%s)"
    change="SELECT public.progress_review_write(%s,%s,'CHANGES_REQUESTED','طلب تعديل بالتزامن')"
    with (
        runtime_connection(db,role,password) as first,
        runtime_connection(db,role,password) as second,
        runtime_connection(db,db["USER"],db["PASSWORD"]) as observer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        observer.autocommit=True
        for conn in (first,second):
            conn.execute("SET statement_timeout='10s'")
            conn.commit()

        def apply(query,key):
            try:
                result=second.execute(query,(manager if query==approve else reviewer,key)).fetchone()[0]
                second.commit()
                return result
            except Error as exc:
                second.rollback()
                return exc.sqlstate

        for key,head,tail in zip(originals,(change,approve,approve),(approve,change,approve),strict=True):
            first.execute("SELECT public.progress_complete_technical_review(%s,%s)",(reviewer,key))
            first.commit()
            original_id=first.execute(head,(manager if head==approve else reviewer,key)).fetchone()[0]
            pending=executor.submit(apply,tail,key)
            try:
                ends=monotonic()+5
                while monotonic()<ends:
                    blockers=observer.execute("SELECT pg_blocking_pids(%s)",(second.info.backend_pid,)).fetchone()[0]
                    if first.info.backend_pid in blockers:
                        break
                    sleep(.02)
                else:
                    raise AssertionError("Expected concurrent approval action to wait")
            finally:
                first.commit()
            result=pending.result(timeout=10)
            proof=observer.execute("""SELECT a.id FROM public.progress_reports_syntheticinternalapproval a
              JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id WHERE t.draft_id=%s""",(key,)).fetchall()
            returned=observer.execute("""SELECT id FROM public.progress_reports_syntheticreviewevent
                WHERE draft_id=%s AND kind='CHANGES_REQUESTED'""",(key,)).fetchall()
            if head==change:
                assert result=="22023" and proof==[] and returned==[(original_id,)]
            elif tail==change:
                assert proof==[(original_id,)] and isinstance(result,int) and returned==[(result,)]
            else:
                assert proof==[(original_id,)] and result==original_id and returned==[]


def race_publication(db,role,password,publisher,manager,reviewer,originals):
    register="SELECT public.progress_register_publication(%s,%s)"
    change="SELECT public.progress_review_write(%s,%s,'CHANGES_REQUESTED','طلب تعديل متزامن مع التسجيل')"
    with (
        runtime_connection(db,role,password) as first,
        runtime_connection(db,role,password) as second,
        runtime_connection(db,db["USER"],db["PASSWORD"]) as observer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        observer.autocommit=True
        for conn in (first,second):
            conn.execute("SET statement_timeout='10s'")
            conn.commit()

        def apply(query,key):
            try:
                result=second.execute(query,(publisher if query==register else reviewer,key)).fetchone()[0]
                second.commit()
                return result
            except Error as exc:
                second.rollback()
                return exc.sqlstate

        for key,head,tail in zip(originals,(change,register,register),(register,change,register),strict=True):
            first.execute("SELECT public.progress_complete_technical_review(%s,%s)",(reviewer,key))
            first.execute("SELECT public.progress_record_internal_approval(%s,%s)",(manager,key))
            first.commit()
            original_id=first.execute(head,(publisher if head==register else reviewer,key)).fetchone()[0]
            pending=executor.submit(apply,tail,key)
            try:
                ends=monotonic()+5
                while monotonic()<ends:
                    blockers=observer.execute("SELECT pg_blocking_pids(%s)",(second.info.backend_pid,)).fetchone()[0]
                    if first.info.backend_pid in blockers:
                        break
                    sleep(.02)
                else:
                    raise AssertionError("Expected concurrent registration to wait")
            finally:
                first.commit()
            result=pending.result(timeout=10)
            snapshots=observer.execute("""SELECT r.id,r.attachment_manifest FROM public.progress_reports_syntheticpublicationrecord r
              JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
              JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id WHERE t.draft_id=%s""",(key,)).fetchall()
            returned=observer.execute("""SELECT id FROM public.progress_reports_syntheticreviewevent
                WHERE draft_id=%s AND kind='CHANGES_REQUESTED'""",(key,)).fetchall()
            if head==change:
                assert result=="22023" and snapshots==[] and returned==[(original_id,)]
            elif tail==change:
                assert snapshots==[(original_id,[])] and isinstance(result,int) and returned==[(result,)]
            else:
                assert snapshots==[(original_id,[])] and result==original_id and returned==[]


def provision_private_v2(db,private_role,password):
    """A separate fixture runtime, never assigned to Django or the owner host."""
    with runtime_connection(db,db["USER"],db["PASSWORD"]) as admin:
        name=sql.Identifier(private_role)
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(name,sql.Literal(password)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]),name))
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        admin.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public.progress_record_private_v2_image(integer,uuid),"
                              "public.progress_read_private_v2_image(integer,uuid,uuid) TO {}").format(name))
    with runtime_connection(db,private_role,password) as private:
        assert private.execute("""SELECT
            has_table_privilege(current_user,'progress_reports_syntheticprivatev2image','SELECT,INSERT,UPDATE,DELETE'),
            has_function_privilege(current_user,'public.progress_owner_read(integer,uuid)','EXECUTE'),
            has_function_privilege(current_user,'public.progress_owner_attachment_bytes(integer,uuid,uuid)','EXECUTE'),
            has_function_privilege(current_user,'public.progress_release_owner_projection_images(integer,uuid,text,text,uuid[])','EXECUTE'),
            has_function_privilege(current_user,'public.progress_unreleased_v2_record(integer,uuid)','EXECUTE')
        """).fetchone()==(False,)*5


def prove_private_v2(db,private_role,password,publisher,owner_actor,wrong_publisher,draft_key,control_key):
    link="SELECT public.progress_record_private_v2_image(%s,%s)"
    read="SELECT public.progress_read_private_v2_image(%s,%s,%s)"

    def expect_denied(statement,params):
        try:
            with runtime_connection(db,private_role,password) as connection:
                connection.execute(statement,params)
        except Error as exc:
            assert exc.sqlstate=="42501"
        else:
            raise AssertionError("Unexpected internal V2 fixture access")

    expect_denied(link,(publisher,control_key))
    expect_denied(link,(owner_actor,draft_key))
    expect_denied(link,(wrong_publisher,draft_key))
    with runtime_connection(db,private_role,password) as connection:
        ident=connection.execute(link,(publisher,draft_key)).fetchone()[0]
        assert connection.execute(link,(publisher,draft_key)).fetchone()[0]==ident
        binary=connection.execute(read,(publisher,draft_key,ident)).fetchone()[0]
        assert binary==PRIVATE_V2_PNG and sha256(binary).hexdigest()==PRIVATE_V2_SHA
    expect_denied(read,(owner_actor,draft_key,ident))
    expect_denied(read,(publisher,control_key,ident))
    expect_denied(read,(wrong_publisher,draft_key,ident))
    return str(ident)


def run():
    name=os.environ.get("POSTGRES_DB","")
    if not __debug__ or not re.fullmatch(r"erp_progress_stage_[a-f0-9]{12}",name) or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Use only an empty migrated disposable PostgreSQL 18 staging database on loopback.")
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.utils import timezone
    from apps.access_control.models import ProjectAccess
    from apps.contracts.models import SyntheticTechnicalHistoryMeasurement,SyntheticTechnicalMeasureAssignment
    from apps.progress_reports.models import SyntheticAssignment,SyntheticDraft,SyntheticDraftReplacement,SyntheticReviewEvent,SyntheticReviewer,SyntheticTechnicalReview,SyntheticApprovalEntitlement,SyntheticInternalApproval,SyntheticPublicationEntitlement,SyntheticPublicationRecord,SyntheticOwnerProjectGrant,SyntheticOwnerTextProjection,SyntheticFixtureImage,SyntheticOwnerAttachment,SyntheticPrivateV2Image
    from apps.projects.models import Project,WorkNode
    from apps.accounting.models import LedgerPosting
    from apps.inventory.models import StockMovement
    from tests.invoice_pilot_browser_acceptance import owner_db

    db=settings.DATABASES["default"]
    with connection.cursor() as c:
        c.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
          FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE datname=current_database()""")
        oid,host,port,owner=c.fetchone()
    assert (host,port,owner)==("127.0.0.1",5432,db["USER"]) and connection.pg_version//10000==18
    assert not Project.objects.exists()
    call_command("loaddata","s1_03_demo",verbosity=0)
    p1,p2=Project.objects.get(code="DEMO-A"),Project.objects.get(code="DEMO-B")

    def item(project,code,label,is_closed=False):
        parent=WorkNode.objects.create(project=project,node_type="SCOPE",code=code+"-P",name="Synthetic scope")
        return WorkNode.objects.create(project=project,node_type="ITEM",parent_type="SCOPE",parent=parent,
            code=code,name=label,status="ARCHIVED" if is_closed else "ACTIVE")

    active=item(p1,"SYN-DRAFT-A","البند الأصلي للاختبار")
    peer_item=item(p1,"SYN-DRAFT-PEER","بند منفصل")
    outside=item(p2,"SYN-DRAFT-OUT","بند بمشروع آخر")
    closed=item(p1,"SYN-DRAFT-CLOSED","بند مغلق",True)
    pw=token_hex(16)
    employees=Group.objects.get_or_create(name="ERP_EMPLOYEE")[0]

    def employee(name,*,active=True,staff=True):
        user=get_user_model().objects.create_user(username=name,password=pw,is_active=active)
        if staff:
            user.groups.add(employees)
        return user

    engineer=employee("synthetic-progress-engineer")
    peer=employee("synthetic-progress-peer")
    foreign=employee("synthetic-progress-foreign")
    reviewer=employee("synthetic-progress-reviewer")
    manager=employee("synthetic-progress-manager")
    publisher=employee("synthetic-progress-publisher")
    general=employee("synthetic-progress-unassigned")
    inactive=employee("synthetic-progress-inactive",active=False)
    owner_only=employee("synthetic-progress-owner",staff=False)
    owner_b=employee("synthetic-progress-owner-b",staff=False)
    publisher_b=employee("synthetic-progress-publisher-b")
    grants_a=SyntheticOwnerProjectGrant.objects.create(owner=owner_only,project=p1)
    SyntheticOwnerProjectGrant.objects.create(owner=owner_b,project=p2)
    assignment=SyntheticAssignment.objects.create(employee=engineer,project=p1,item=active)
    same=SyntheticAssignment.objects.create(employee=peer,project=p1,item=peer_item)
    other=SyntheticAssignment.objects.create(employee=foreign,project=p2,item=outside)
    reviewer_scope=SyntheticAssignment.objects.create(employee=reviewer,project=p1,item=active)
    reviewer_grant=SyntheticReviewer.objects.create(assignment=reviewer_scope)
    manager_scope=SyntheticAssignment.objects.create(employee=manager,project=p1,item=active)
    manager_grant=SyntheticApprovalEntitlement.objects.create(assignment=manager_scope)
    publisher_scope=SyntheticAssignment.objects.create(employee=publisher,project=p1,item=active)
    publisher_grant=SyntheticPublicationEntitlement.objects.create(assignment=publisher_scope)
    for publication_scope in (same,other):
        SyntheticPublicationEntitlement.objects.create(assignment=publication_scope)
    for approval_scope in (assignment,reviewer_scope,same,other):
        SyntheticApprovalEntitlement.objects.create(assignment=approval_scope)
    for assigned in (assignment,same,other):
        SyntheticReviewer.objects.create(assignment=assigned)
    closed_scope=SyntheticAssignment.objects.create(employee=engineer,project=p1,item=closed)
    SyntheticAssignment.objects.create(employee=inactive,project=p1,item=active)
    SyntheticAssignment.objects.create(employee=owner_only,project=p1,item=active)
    ProjectAccess.objects.create(user=general,project=p1,role="OPERATOR",granted_by=engineer,granted_at=timezone.now())
    old_scope=SyntheticTechnicalMeasureAssignment.objects.create(project=p1,execution_item=active,
        recorder=engineer,engineer=peer,assignment_reference="SYN-DRAFT-OLD-SCOPE")
    SyntheticTechnicalHistoryMeasurement.objects.create(assignment=old_scope,ordinal=1,source="SYN-OLD-EVIDENCE",
        current=20,recorded_by=engineer,recorded_at=timezone.now(),replay_key=uuid4())

    @owner_db
    def state():
        assert not LedgerPosting.objects.exists() and not StockMovement.objects.exists()
        return (list(SyntheticDraft.objects.order_by("pk").values()),
                list(SyntheticTechnicalHistoryMeasurement.objects.order_by("pk").values()))

    @owner_db
    def source_rename():
        WorkNode.objects.filter(pk=active.pk).update(name="SYN-RENAMED-STAGING-ITEM")

    @owner_db
    def revoke():
        SyntheticAssignment.objects.filter(pk=assignment.pk).update(active=False)

    @owner_db
    def revoke_reviewer():
        SyntheticReviewer.objects.filter(pk=reviewer_grant.pk).update(active=False)

    @owner_db
    def review_events():
        return list(SyntheticReviewEvent.objects.order_by("id").values())

    initial=state()
    assert review_events()==[]
    assert initial[0]==[] and len(initial[1])==1
    role,role_pw,secret="erp_progress_"+token_hex(5),token_hex(16),token_hex(48)
    provision(db,role,role_pw)
    manifest=signing.dumps({"name":name,"role":role,"oid":oid},key=secret,salt="erp.progress-drafts.synthetic")
    env={"DJANGO_SETTINGS_MODULE":"config.staging_settings","DJANGO_SECRET_KEY":secret,
         "ERP_STAGING_INTERNAL_HOST":STAFF,"ERP_STAGING_OWNER_HOST":OWNER,"ERP_STAGING_PROGRESS_REPORTS":"1",
         "ERP_STAGING_PROGRESS_SCOPE":manifest,"POSTGRES_USER":role,"POSTGRES_PASSWORD":role_pw}
    executable=os.environ.get("FLOW_CHROMIUM")
    with sync_playwright() as pw_controller:
        options={"args":[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"]}
        if executable:
            options["executable_path"]=executable
        browser=pw_controller.chromium.launch(**options)
        with staging(env) as (origin,owner_origin):
            anonymous=browser.new_context(ignore_https_errors=True).new_page()
            anonymous.goto(origin+DRAFTS)
            assert urlsplit(anonymous.url).path==LOGIN
            assert anonymous.goto(owner_origin+DRAFTS).status==404
            assert anonymous.goto(owner_origin+CREATE).status==404
            for user in (inactive,owner_only):
                refused=signin(browser,origin,user.username,pw,ok=False)
                refused.goto(origin+DRAFTS)
                assert urlsplit(refused.url).path==LOGIN
            general_page=signin(browser,origin,general.username,pw)
            assert get(general_page,DRAFTS)==404
            author=signin(browser,origin,engineer.username,pw)
            expect(author.get_by_role("heading",name="مسوداتي")).to_be_visible()
            author.get_by_role("link",name="مسودة تقدم جديدة").click()
            expect(author.locator("html")).to_have_attribute("dir","rtl")
            expect(author.locator('[name="assignment"] option')).to_have_count(1)
            for key,value in {"first_date":"2026-01-10","last_date":"2026-01-15","title":"تقدم اصطناعي","note":NOTE}.items():
                author.locator(f'[name="{key}"]').fill(value)
            fields={name:author.locator(f'[name="{name}"]').input_value()
                    for name in ("assignment","first_date","last_date","title","note")}
            assert fields["assignment"]==str(assignment.id)
            for bad in ({"first_date":"2026-02-01"},{"title":"T"*121},{"note":"N"*2001}):
                assert post(author,origin,CREATE,fields|bad)==400
            for rejected in (same,other,closed_scope):
                assert post(author,origin,CREATE,fields|{"assignment":str(rejected.id)})==404
            assert post(author,origin,CREATE,fields|{"work_node":str(peer_item.id)})==404
            assert state()==initial
            author.get_by_role("button",name="حفظ المسودة الداخلية").click()
            saved_path=urlsplit(author.url).path
            expect(author.locator("p[role=status]")).to_have_text("مسودة داخلية · غير منشورة")
            expect(author.locator("#note")).to_have_text(NOTE)
            expect(author.locator("#note b")).to_have_count(0)
            persisted=state()
            assert len(persisted[0])==1 and persisted[1]==initial[1]
            row=persisted[0][0]
            assert str(row["id"])==saved_path.rstrip("/").split("/")[-1] and row["assignment_id"]==assignment.id
            # The owner host must deny a known valid detail URL, not just the index.
            owner_view=browser.new_context(ignore_https_errors=True).new_page()
            assert owner_view.goto(owner_origin+saved_path).status==404
            assert NOTE not in owner_view.content()
            owner_account=signin(browser,origin,owner_only.username,pw,ok=False)
            owner_account.goto(origin+saved_path)
            assert urlsplit(owner_account.url).path==LOGIN and NOTE not in owner_account.content()
            assert (row["first_date"],row["last_date"],row["status"])==(date(2026,1,10),date(2026,1,15),"DRAFT")
            assert post(author,origin,LOGOUT,{})==200
            author.goto(origin+saved_path)
            assert urlsplit(author.url).path==LOGIN
            back=signin(browser,origin,engineer.username,pw)
            back.get_by_role("link",name="تقدم اصطناعي").click()
            assert urlsplit(back.url).path==saved_path
            expect(back.locator("#note")).to_have_text(NOTE)
            for user,allowed in ((peer,same),(foreign,other)):
                peer_browser=signin(browser,origin,user.username,pw)
                expect(peer_browser.get_by_role("heading",name="مسوداتي")).to_be_visible()
                expect(peer_browser.get_by_role("link",name="تقدم اصطناعي")).to_have_count(0)
                assert saved_path not in peer_browser.content() and str(row["id"]) not in peer_browser.content()
                assert peer_browser.goto(origin+CREATE).status==200
                expect(peer_browser.locator('[name="assignment"]')).to_have_value(str(allowed.id))
                assert get(peer_browser,saved_path)==404
                assert post(peer_browser,origin,CREATE,fields)==404
            review_index=DRAFTS+"review/"
            review_detail=review_index+str(row["id"])+"/"
            changes_path=review_detail+"request-changes/"
            submit_path=saved_path+"submit/"
            reason="يرجى إضافة شرح للتقدم <b>نص فقط</b>"
            review_page=signin(browser,origin,reviewer.username,pw)
            assert review_page.goto(origin+review_index).status==200
            expect(review_page.get_by_role("link",name="تقدم اصطناعي")).to_have_count(0)
            assert get(review_page,review_detail)==404
            assert post(review_page,origin,changes_path,{"reason":reason})==404
            assert post(review_page,origin,submit_path,{})==404
            assert review_events()==[]

            back.get_by_role("button",name="إرسال للمراجعة").click()
            expect(back.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
            assert post(back,origin,submit_path,{})==200
            assert get(back,review_detail)==404
            assert post(back,origin,changes_path,{"reason":reason})==404
            for wrong_user in (peer,foreign):
                wrong=signin(browser,origin,wrong_user.username,pw)
                assert wrong.goto(origin+review_index).status==200
                expect(wrong.get_by_role("link",name="تقدم اصطناعي")).to_have_count(0)
                assert get(wrong,review_detail)==404 and post(wrong,origin,changes_path,{"reason":reason})==404
            assert len(review_events())==1
            assert review_page.reload().status==200
            review_page.get_by_role("link",name="تقدم اصطناعي").click()
            assert urlsplit(review_page.url).path==review_detail
            expect(review_page.locator("#note")).to_have_text(NOTE)
            assert post(review_page,origin,changes_path,{"reason":" "})==400
            assert post(review_page,origin,changes_path,{"reason":"R"*241})==400
            review_page.get_by_label("سبب طلب التعديل").fill(reason)
            review_page.get_by_role("button",name="طلب تعديل").click()
            expect(review_page.locator("p[role=status]")).to_contain_text("مطلوب تعديل")
            assert post(review_page,origin,changes_path,{"reason":reason})==200
            assert post(review_page,origin,changes_path,{"reason":"سبب مختلف"})==400
            assert back.reload().status==200
            expect(back.locator("#reason")).to_have_text(reason)
            expect(back.locator("#reason b")).to_have_count(0)
            assert post(back,origin,submit_path,{})==400
            assert owner_view.goto(owner_origin+review_detail).status==404
            reviewed=review_events()
            assert [(e["draft_id"],e["actor_id"],e["kind"],e["reason"]) for e in reviewed]==[
                (row["id"],engineer.id,"SUBMITTED",""),(row["id"],reviewer.id,"CHANGES_REQUESTED",reason)]
            assert reviewed[1]["created_at"]>=reviewed[0]["created_at"]
            reviewer_cookie=next(c["value"] for c in review_page.context.cookies() if c["name"]=="sessionid")
            revoke_reviewer()
            assert get(review_page,review_index)==404 and get(review_page,review_detail)==404
            assert post(review_page,origin,changes_path,{"reason":reason})==404
            assert next(c["value"] for c in review_page.context.cookies() if c["name"]=="sessionid")==reviewer_cookie
            assert review_events()==reviewed
            source_rename()
            assert back.reload().status==200
            expect(back.locator("#item")).to_contain_text("البند الأصلي للاختبار")
            assert "SYN-OLD-EVIDENCE" not in back.content()
            assert state()==persisted
            back.goto(origin+CREATE)
            cookies=back.context.cookies()
            still=next(c["value"] for c in cookies if c["name"]=="sessionid")
            revoke()
            assert get(back,DRAFTS)==404
            assert get(back,saved_path)==404
            assert post(back,origin,CREATE,fields)==404
            assert next(c["value"] for c in back.context.cookies() if c["name"]=="sessionid")==still
            assert state()==persisted

        with staging(env|{"ERP_STAGING_PROGRESS_REPORTS":"0"}) as (origin,owner_origin):
            off=signin(browser,origin,peer.username,pw)
            assert get(off,DRAFTS)==404
            assert get(off,saved_path)==404
            assert get(off,review_index)==404 and get(off,review_detail)==404
            assert post(off,origin,changes_path,{"reason":reason})==404
            assert review_events()==reviewed
            assert post(off,origin,CREATE,fields)==404
            assert off.goto(owner_origin+DRAFTS).status==404
            assert state()==persisted
        @owner_db
        def restore_test_assignments():
            SyntheticAssignment.objects.filter(pk=assignment.pk).update(active=True)
            SyntheticReviewer.objects.filter(pk=reviewer_grant.pk).update(active=True)

        restore_test_assignments()
        with staging(env) as (origin,_):
            race_author=signin(browser,origin,engineer.username,pw)
            race_keys=[]
            for case in range(3):
                race_author.goto(origin+CREATE)
                for name,value in fields.items():
                    if name!="assignment":
                        race_author.locator(f'[name="{name}"]').fill(
                            f"مسودة التزامن {case}" if name=="title" else value)
                race_author.get_by_role("button",name="حفظ المسودة الداخلية").click()
                race_path=urlsplit(race_author.url).path
                race_author.get_by_role("button",name="إرسال للمراجعة").click()
                expect(race_author.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
                race_keys.append(race_path.rstrip("/").split("/")[-1])
        before_race_drafts=state()
        race_progress_review(db,role,role_pw,reviewer_grant.pk,reviewer.pk,race_keys)
        assert state()==before_race_drafts and state()[1]==persisted[1]
        assert len(review_events())==7  # 2 original, 3 submitted, 2 committed change requests
        print("Three PostgreSQL lock waits observed: revoke first rejects, transition first persists, same-actor replay reuses ID")
        @owner_db
        def lineage():
            return list(SyntheticDraftReplacement.objects.order_by("id").values())

        replacement_url=saved_path+"replacement/"
        assert lineage()==[]
        before_replacement_events=review_events()
        with staging(env) as (origin,owner_origin):
            author=signin(browser,origin,engineer.username,pw)
            spec={"title":"نسخة بديلة اصطناعية","note":"مراجعة لاحقة <b>نص بدون تنسيق</b>"}
            for no_change in (race_keys[0],):
                url=DRAFTS+no_change+"/replacement/"
                assert get(author,url)==404 and post(author,origin,url,spec)==404
            for wrong_user in (peer,foreign,reviewer):
                wrong=signin(browser,origin,wrong_user.username,pw)
                assert get(wrong,replacement_url)==404 and post(wrong,origin,replacement_url,spec)==404
            blocked=browser.new_context(ignore_https_errors=True).new_page()
            assert blocked.goto(owner_origin+replacement_url).status==404
            assert author.goto(origin+saved_path).status==200
            expect(author.locator("#reason")).to_have_text(reason)
            author.get_by_role("link",name="إنشاء نسخة بديلة").click()
            assert urlsplit(author.url).path==replacement_url
            assert post(author,origin,replacement_url,spec|{"assignment":str(assignment.id)})==404
            assert post(author,origin,replacement_url,spec|{"note":""})==400 and lineage()==[]
            author.get_by_label("عنوان النسخة البديلة").fill(spec["title"])
            author.get_by_label("نص النسخة البديلة").fill(spec["note"])
            author.get_by_role("button",name="حفظ النسخة البديلة").click()
            child=urlsplit(author.url).path
            assert child!=saved_path and child!=replacement_url
            expect(author.locator("p[role=status]")).to_have_text("مسودة داخلية · غير منشورة")
            expect(author.locator("#note")).to_have_text(spec["note"])
            expect(author.locator("#note b")).to_have_count(0)
            expect(author.locator("#item")).to_contain_text("البند الأصلي للاختبار")
            assert post(author,origin,replacement_url,spec)==200
            assert post(author,origin,replacement_url,spec|{"note":"نص مختلف"})==400
            assert post(author,origin,LOGOUT,{})==200
            fresh=signin(browser,origin,engineer.username,pw)
            fresh.get_by_role("link",name=spec["title"]).click()
            assert urlsplit(fresh.url).path==child
            expect(fresh.locator("#note")).to_have_text(spec["note"])
            assert fresh.goto(origin+saved_path).status==200
            expect(fresh.locator("#reason")).to_have_text(reason)
            fresh.get_by_role("link",name="فتح النسخة البديلة").click()
            assert urlsplit(fresh.url).path==child
            exact_child=child.rstrip("/").split("/")[-1]
            newrows=state()[0]
            new=next(d for d in newrows if str(d["id"])==exact_child)
            assert all(new[k]==row[k] for k in ("assignment_id","first_date","last_date","project_reference","item_reference"))
            assert row in newrows and review_events()==before_replacement_events
            links=lineage()
            assert len(links)==1 and str(links[0]["replacement_id"])==exact_child
            assert links[0]["requested_change_id"]==reviewed[1]["id"]
            named_reviewer=signin(browser,origin,reviewer.username,pw)
            assert named_reviewer.goto(origin+review_index).status==200
            expect(named_reviewer.get_by_role("link",name=spec["title"])).to_have_count(0)
            assert get(named_reviewer,review_index+exact_child+"/")==404
            assert blocked.goto(owner_origin+child).status==404
            # The existing explicit submission action retains its original semantics.
            fresh.get_by_role("button",name="إرسال للمراجعة").click()
            assert named_reviewer.reload().status==200
            named_reviewer.get_by_role("link",name=spec["title"]).click()
            assert urlsplit(named_reviewer.url).path==review_index+exact_child+"/"
            assert len(review_events())==len(before_replacement_events)+1
            cookie=next(c["value"] for c in fresh.context.cookies() if c["name"]=="sessionid")
            revoke()
            assert get(fresh,child)==404 and post(fresh,origin,replacement_url,spec)==404
            assert next(c["value"] for c in fresh.context.cookies() if c["name"]=="sessionid")==cookie
            assert lineage()==links
        with staging(env|{"ERP_STAGING_PROGRESS_REPORTS":"0"}) as (origin,_):
            off=signin(browser,origin,engineer.username,pw)
            assert get(off,replacement_url)==404 and post(off,origin,replacement_url,spec)==404
            assert lineage()==links
        restore_test_assignments()
        race_replacements(db,role,role_pw,engineer.pk,race_keys[1:])
        assert len(lineage())==3 and state()[1]==persisted[1]
        print("Replacement: same original scope/period and reason, new UUID; explicit review visibility; exact concurrent replay and conflicting concurrent request")
        @owner_db
        def technical_proof():
            return list(SyntheticTechnicalReview.objects.order_by("pk").values())

        assert technical_proof()==[]
        before_history=review_events()
        before_drafts=state()
        technical_slug="complete-technical/"
        tech_detail=review_index+exact_child+"/"
        tech_action=tech_detail+technical_slug
        returned_action=review_detail+technical_slug
        with staging(env) as (origin,owner_origin):
            new_author=signin(browser,origin,engineer.username,pw)
            new_reviewer=signin(browser,origin,reviewer.username,pw)
            assert new_reviewer.goto(origin+tech_detail).status==200
            expect(new_reviewer.locator("#technical_review_recorded")).to_have_count(0)
            for wrong_user in (peer,foreign,engineer):
                wrong=signin(browser,origin,wrong_user.username,pw)
                assert post(wrong,origin,tech_action,{})==404
            assert post(new_reviewer,origin,returned_action,{})==400
            anonymous=browser.new_context(ignore_https_errors=True).new_page()
            assert anonymous.goto(owner_origin+tech_detail).status==404
            assert technical_proof()==[]
            new_reviewer.get_by_role("button",name="تسجيل اكتمال المراجعة الفنية").click()
            expect(new_reviewer.locator("#technical_review_recorded")).to_be_visible()
            expect(new_reviewer.locator("#technical_review_history")).to_have_count(0)
            expect(new_reviewer.get_by_text("ليس اعتمادًا إداريًا أو ماليًا، ولا إذنًا بالنشر.")).to_be_visible()
            assert post(new_reviewer,origin,tech_action,{})==200
            proof=technical_proof()
            assert len(proof)==1 and str(proof[0]["draft_id"])==exact_child and proof[0]["reviewer_id"]==reviewer.pk
            assert state()==before_drafts and review_events()==before_history
            assert new_author.goto(origin+child).status==200
            expect(new_author.locator("#technical_review_recorded")).to_be_visible()
            new_reviewer.get_by_label("سبب طلب التعديل").fill("طلب تعديل لاحق للدليل الفني")
            new_reviewer.get_by_role("button",name="طلب تعديل").click()
            expect(new_reviewer.locator("p[role=status]")).to_contain_text("مطلوب تعديل")
            expect(new_reviewer.locator("#technical_review_history")).to_be_visible()
            expect(new_reviewer.locator("#technical_review_recorded")).to_have_count(0)
            assert post(new_reviewer,origin,tech_action,{})==400 and technical_proof()==proof
            assert new_author.reload().status==200
            expect(new_author.locator("#technical_review_history")).to_be_visible()
            new_author.get_by_role("link",name="إنشاء نسخة بديلة").click()
            new_author.get_by_label("عنوان النسخة البديلة").fill("بديل بلا دليل مراجعة موروث")
            new_author.get_by_label("نص النسخة البديلة").fill("نص النسخة المستقلة")
            new_author.get_by_role("button",name="حفظ النسخة البديلة").click()
            new_child=urlsplit(new_author.url).path
            new_child_id=new_child.strip("/").split("/")[-1]
            expect(new_author.locator("#technical_review_recorded, #technical_review_history")).to_have_count(0)
            successor_review=review_index+new_child_id+"/"
            assert post(new_reviewer,origin,successor_review+technical_slug,{})==404
            new_author.get_by_role("button",name="إرسال للمراجعة").click()
            assert new_reviewer.goto(origin+successor_review).status==200
            expect(new_reviewer.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
            expect(new_reviewer.locator("#technical_review_recorded, #technical_review_history")).to_have_count(0)
            expect(new_reviewer.get_by_role("button",name="تسجيل اكتمال المراجعة الفنية")).to_be_visible()
            assert technical_proof()==proof
            cookie=next(c["value"] for c in new_reviewer.context.cookies() if c["name"]=="sessionid")
            revoke_reviewer()
            assert get(new_reviewer,tech_detail)==404 and post(new_reviewer,origin,tech_action,{})==404
            assert next(c["value"] for c in new_reviewer.context.cookies() if c["name"]=="sessionid")==cookie
            restore_test_assignments()
            technical_races=[]
            for number in range(3):
                new_author.goto(origin+CREATE)
                for name,value in fields.items():
                    if name!="assignment":
                        new_author.locator(f'[name="{name}"]').fill(
                            f"مراجعة فنية متزامنة {number}" if name=="title" else value)
                new_author.get_by_role("button",name="حفظ المسودة الداخلية").click()
                key=urlsplit(new_author.url).path.rstrip("/").split("/")[-1]
                new_author.get_by_role("button",name="إرسال للمراجعة").click()
                expect(new_author.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
                technical_races.append(key)
            frozen=state()
            race_technical_review(db,role,role_pw,reviewer.pk,technical_races)
            assert state()==frozen and frozen[1]==persisted[1]
            assert len(technical_proof())==3 and technical_proof()[0]==proof[0]
            first_result=review_index+technical_races[0]+"/"
            second_result=review_index+technical_races[1]+"/"
            assert new_reviewer.goto(origin+first_result).status==200
            expect(new_reviewer.locator("#technical_review_history, #technical_review_recorded")).to_have_count(0)
            assert new_reviewer.goto(origin+second_result).status==200
            expect(new_reviewer.locator("#technical_review_history")).to_be_visible()
            expect(new_reviewer.locator("#technical_review_recorded")).to_have_count(0)
        with staging(env|{"ERP_STAGING_PROGRESS_REPORTS":"0"}) as (origin,_):
            off=signin(browser,origin,reviewer.username,pw)
            assert get(off,tech_detail)==404 and post(off,origin,tech_action,{})==404
        assert len(technical_proof())==3 and state()==frozen
        print("Technical review: immutable once; return-before blocks, return-after keeps historical evidence only; concurrent retry reuses ID; no successor inherits proof")
        @owner_db
        def approval_records():
            return list(SyntheticInternalApproval.objects.order_by("id").values("id","review_id","review__draft_id",
                                                                               "manager_id","approved_at"))

        def set_manager(active):
            @owner_db
            def update_grant():
                SyntheticApprovalEntitlement.objects.filter(pk=manager_grant.pk).update(active=active)
            update_grant()

        approval_index=DRAFTS+"approval/"
        chosen=technical_races[2]
        approval_detail=approval_index+chosen+"/"
        approval_action=approval_detail+"approve/"
        unproven=approval_index+new_child_id+"/"
        assert approval_records()==[]
        before_state=state()
        before_tech=technical_proof()
        before_review=review_events()
        with staging(env) as (origin,owner_origin):
            mdl=signin(browser,origin,manager.username,pw)
            assert mdl.goto(origin+approval_index).status==200
            expect(mdl.get_by_role("link",name="مراجعة فنية متزامنة 2")).to_be_visible()
            assert get(mdl,unproven)==404 and post(mdl,origin,unproven+"approve/",{})==404
            for wrong_user in (engineer,reviewer,peer,foreign,general):
                denied=signin(browser,origin,wrong_user.username,pw)
                assert get(denied,approval_detail)==404 and post(denied,origin,approval_action,{})==404
            no_owner=browser.new_context(ignore_https_errors=True).new_page()
            assert no_owner.goto(owner_origin+approval_detail).status==404
            assert mdl.goto(origin+approval_detail).status==200
            standard_review=review_index+chosen+"/"
            assert post(mdl,origin,standard_review+"request-changes/",{"reason":"مدير بلا إذن مراجعة"})==404
            assert post(mdl,origin,standard_review+technical_slug,{})==404
            assert technical_proof()==before_tech and review_events()==before_review
            assert post(mdl,origin,approval_action,{"publish":"1"})==404
            assert approval_records()==[]
            mdl.get_by_role("button",name="اعتماد داخلي لهذه النسخة").click()
            expect(mdl.locator("#internal_approval_recorded")).to_be_visible()
            expect(mdl.locator("#internal_approval_history")).to_have_count(0)
            assert post(mdl,origin,approval_action,{})==200
            applied=approval_records()
            assert len(applied)==1 and str(applied[0]["review__draft_id"])==chosen and applied[0]["manager_id"]==manager.pk
            assert state()==before_state and technical_proof()==before_tech and review_events()==before_review
            approvals_cookie=next(c["value"] for c in mdl.context.cookies() if c["name"]=="sessionid")
            set_manager(False)
            assert get(mdl,approval_index)==404 and get(mdl,approval_detail)==404
            assert post(mdl,origin,approval_action,{})==404
            assert next(c["value"] for c in mdl.context.cookies() if c["name"]=="sessionid")==approvals_cookie
            assert approval_records()==applied
            set_manager(True)
            named_reviewer=signin(browser,origin,reviewer.username,pw)
            assert named_reviewer.goto(origin+review_index+chosen+"/").status==200
            named_reviewer.get_by_label("سبب طلب التعديل").fill("تعديل بعد الاعتماد الداخلي — تاريخ محفوظ")
            named_reviewer.get_by_role("button",name="طلب تعديل").click()
            assert mdl.goto(origin+approval_detail).status==200
            expect(mdl.locator("p[role=status]")).to_contain_text("مطلوب تعديل")
            expect(mdl.locator("#internal_approval_history")).to_be_visible()
            expect(mdl.locator("#internal_approval_recorded")).to_have_count(0)
            assert post(mdl,origin,approval_action,{})==400 and approval_records()==applied

            author=signin(browser,origin,engineer.username,pw)
            assert author.goto(origin+DRAFTS+chosen+"/").status==200
            expect(author.locator("#internal_approval_history")).to_be_visible()
            author.get_by_role("link",name="إنشاء نسخة بديلة").click()
            author.get_by_label("عنوان النسخة البديلة").fill("بديل بلا اعتماد موروث")
            author.get_by_label("نص النسخة البديلة").fill("تفاصيل مستقلة")
            author.get_by_role("button",name="حفظ النسخة البديلة").click()
            no_inherited_key=urlsplit(author.url).path.rstrip("/").split("/")[-1]
            author.get_by_role("button",name="إرسال للمراجعة").click()
            expect(author.locator("#internal_approval_history, #internal_approval_recorded")).to_have_count(0)
            assert get(mdl,approval_index+no_inherited_key+"/")==404
            assert named_reviewer.goto(origin+review_index+no_inherited_key+"/").status==200
            expect(named_reviewer.locator("#technical_review_history, #technical_review_recorded")).to_have_count(0)
            named_reviewer.get_by_role("button",name="تسجيل اكتمال المراجعة الفنية").click()
            assert mdl.goto(origin+approval_index+no_inherited_key+"/").status==200
            expect(mdl.locator("#internal_approval_history, #internal_approval_recorded")).to_have_count(0)
            expect(mdl.get_by_role("button",name="اعتماد داخلي لهذه النسخة")).to_be_visible()
            assert approval_records()==applied

            cases=[]
            for number in range(3):
                author.goto(origin+CREATE)
                for name,value in fields.items():
                    if name!="assignment":
                        author.locator(f'[name="{name}"]').fill(
                            f"اعتماد داخلي متزامن {number}" if name=="title" else value)
                author.get_by_role("button",name="حفظ المسودة الداخلية").click()
                cases.append(urlsplit(author.url).path.rstrip("/").split("/")[-1])
                author.get_by_role("button",name="إرسال للمراجعة").click()
                expect(author.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
            frozen=state()
            race_internal_approval(db,role,role_pw,manager.pk,reviewer.pk,cases)
            assert frozen==state() and frozen[1]==persisted[1]
            assert len(approval_records())==3 and approval_records()[0]==applied[0]
            assert get(mdl,approval_index+cases[0]+"/")==404
            assert mdl.goto(origin+approval_index+cases[1]+"/").status==200
            expect(mdl.locator("#internal_approval_history")).to_be_visible()
        with staging(env|{"ERP_STAGING_PROGRESS_REPORTS":"0"}) as (origin,_):
            off=signin(browser,origin,manager.username,pw)
            assert get(off,approval_index)==404 and get(off,approval_detail)==404
            assert post(off,origin,approval_action,{})==404 and len(approval_records())==3
        print("Internal approval: distinct named manager; evidence-bound and never inherited; both return orders and exact retry observed; no publishing or finance")
        @owner_db
        def publication_records():
            return list(SyntheticPublicationRecord.objects.order_by("id").values(
                "id","approval_id","approval__review__draft_id","publisher_id","snapshot_title",
                "snapshot_note","attachment_manifest","recorded_at"))

        def set_publisher(active):
            @owner_db
            def update_grant():
                SyntheticPublicationEntitlement.objects.filter(pk=publisher_grant.pk).update(active=active)
            update_grant()

        pub_index=DRAFTS+"publication-record/"
        selected=cases[2]
        pub_detail=pub_index+selected+"/"
        pub_action=pub_detail+"register/"
        pub_unapproved=pub_index+no_inherited_key+"/"
        assert publication_records()==[]
        start_state=state()
        start_approvals=approval_records()
        start_reviews=review_events()
        start_tech=technical_proof()
        with staging(env) as (origin,owner_origin):
            named_publisher=signin(browser,origin,publisher.username,pw)
            assert named_publisher.goto(origin+pub_index).status==200
            expect(named_publisher.get_by_role("link",name="اعتماد داخلي متزامن 2")).to_be_visible()
            for denied_key,post_code in ((no_inherited_key,404),(cases[1],400)):
                denial=pub_index+denied_key+"/"
                assert get(named_publisher,denial)==404
                assert post(named_publisher,origin,denial+"register/",{})==post_code
            for wrong_user in (manager,engineer,reviewer,peer,foreign,general):
                wrong=signin(browser,origin,wrong_user.username,pw)
                assert get(wrong,pub_detail)==404 and post(wrong,origin,pub_action,{})==404
            owner_page=browser.new_context(ignore_https_errors=True).new_page()
            assert owner_page.goto(owner_origin+pub_index).status==404
            assert owner_page.goto(owner_origin+pub_detail).status==404
            assert named_publisher.goto(origin+pub_detail).status==200
            assert post(named_publisher,origin,pub_action,{"note":"بديل من العميل"})==404
            assert post(named_publisher,origin,pub_action,{"attachment_manifest":"[1]"})==404
            assert publication_records()==[]
            named_publisher.get_by_role("button",name="تسجيل لقطة نشر داخلية فقط").click()
            expect(named_publisher.locator("p[role=status]")).to_contain_text("داخليًا فقط")
            expect(named_publisher.locator("#publication_note")).to_have_text(NOTE)
            expect(named_publisher.locator("#publication_note b")).to_have_count(0)
            expect(named_publisher.locator("#publication_attachments")).to_contain_text("فارغة")
            done=publication_records()
            assert len(done)==1 and str(done[0]["approval__review__draft_id"])==selected
            assert (done[0]["publisher_id"],done[0]["snapshot_title"],done[0]["snapshot_note"],done[0]["attachment_manifest"])==(
                publisher.pk,"اعتماد داخلي متزامن 2",NOTE,[])
            expect(named_publisher.locator("#publication_record")).to_have_text(str(done[0]["id"]))
            assert post(named_publisher,origin,pub_action,{})==200 and publication_records()==done
            assert state()==start_state and approval_records()==start_approvals
            assert review_events()==start_reviews and technical_proof()==start_tech
            assert owner_page.goto(owner_origin+pub_detail).status==404 and NOTE not in owner_page.content()
            cookie=next(c["value"] for c in named_publisher.context.cookies() if c["name"]=="sessionid")
            set_publisher(False)
            assert get(named_publisher,pub_index)==404 and get(named_publisher,pub_detail)==404
            assert post(named_publisher,origin,pub_action,{})==404
            assert next(c["value"] for c in named_publisher.context.cookies() if c["name"]=="sessionid")==cookie
            set_publisher(True)
            fixed_reviewer=signin(browser,origin,reviewer.username,pw)
            assert fixed_reviewer.goto(origin+review_index+selected+"/").status==200
            fixed_reviewer.get_by_label("سبب طلب التعديل").fill("بعد التسجيل الداخلي فقط")
            fixed_reviewer.get_by_role("button",name="طلب تعديل").click()
            assert named_publisher.reload().status==200
            expect(named_publisher.locator("p[role=status]")).to_contain_text("تاريخي فقط")
            expect(named_publisher.get_by_role("button",name="تسجيل لقطة نشر داخلية فقط")).to_have_count(0)
            assert post(named_publisher,origin,pub_action,{})==400 and publication_records()==done
            named_author=signin(browser,origin,engineer.username,pw)
            concurrent_keys=[]
            for number in range(3):
                named_author.goto(origin+CREATE)
                for name,value in fields.items():
                    if name!="assignment":
                        named_author.locator(f'[name="{name}"]').fill(
                            f"تسجيل داخلي متزامن {number}" if name=="title" else value)
                named_author.get_by_role("button",name="حفظ المسودة الداخلية").click()
                concurrent_keys.append(urlsplit(named_author.url).path.rstrip("/").split("/")[-1])
                named_author.get_by_role("button",name="إرسال للمراجعة").click()
                expect(named_author.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
            frozen=state()
            race_publication(db,role,role_pw,publisher.pk,manager.pk,reviewer.pk,concurrent_keys)
            assert frozen==state() and frozen[1]==persisted[1]
            assert len(publication_records())==3 and publication_records()[0]==done[0]
            assert get(named_publisher,pub_index+concurrent_keys[0]+"/")==404
            assert named_publisher.goto(origin+pub_index+concurrent_keys[1]+"/").status==200
            expect(named_publisher.locator("p[role=status]")).to_contain_text("تاريخي فقط")
        with staging(env|{"ERP_STAGING_PROGRESS_REPORTS":"0"}) as (origin,_):
            off=signin(browser,origin,publisher.username,pw)
            assert get(off,pub_index)==404 and get(off,pub_detail)==404
            assert post(off,origin,pub_action,{})==404 and len(publication_records())==3
        print("Internal publication registration: exact approved non-returned version, independent entitlement, title/note-only immutable snapshot and empty manifest; no owner or real publication")
        @owner_db
        def commission_fixture_pngs():
            pics={}
            for code,(payload,expected) in PNG_FIXTURES.items():
                assert sha256(payload).hexdigest()==expected
                pics[code]=SyntheticFixtureImage.objects.create(
                    project=p1 if code.startswith("A") else p2,fixture_code=code,payload=payload
                ).pk
            return pics

        @owner_db
        def selected_pngs():
            return set(SyntheticOwnerAttachment.objects.values_list("projection_id","image_id"))

        @owner_db
        def owner_projections():
            return list(SyntheticOwnerTextProjection.objects.order_by("fixture_project_id").values())

        @owner_db
        def revoke_owner_a():
            SyntheticOwnerProjectGrant.objects.filter(pk=grants_a.pk).update(active=False)

        def owner_signin(browser,origin,person,*,ok=True):
            page=browser.new_context(ignore_https_errors=True).new_page()
            page.goto(origin+"/reports/login/")
            page.locator('[name="username"]').fill(person.username)
            page.locator('[name="password"]').fill(pw)
            with page.expect_response(lambda r:r.request.method=="POST") as result:
                page.get_by_role("button",name="دخول").click()
            assert result.value.status==(302 if ok else 200)
            if ok:
                page.wait_for_url(origin+"/reports/")
                cookie=next(c for c in page.context.cookies() if c["name"]=="sessionid")
                assert cookie["secure"] and cookie["domain"]==OWNER
            else:
                assert not any(c["name"]=="sessionid" for c in page.context.cookies())
            return page

        @owner_db
        def commission_owner_b_pipeline():
            scope_b_review=SyntheticAssignment.objects.create(employee=reviewer,project=p2,item=outside)
            scope_b_manager=SyntheticAssignment.objects.create(employee=manager,project=p2,item=outside)
            scope_b_publisher=SyntheticAssignment.objects.create(employee=publisher_b,project=p2,item=outside)
            SyntheticReviewer.objects.create(assignment=scope_b_review)
            SyntheticApprovalEntitlement.objects.create(assignment=scope_b_manager)
            SyntheticPublicationEntitlement.objects.create(assignment=scope_b_publisher)

        commission_owner_b_pipeline()
        images=commission_fixture_pngs()
        path_a=pub_index+concurrent_keys[2]+"/owner-projection/"
        alt_path=pub_index+no_inherited_key+"/owner-projection/"
        safe_a={"safe_title":"=تحديث المالك للمشروع ألف","safe_summary":"+ملخص إيجابي مختار <b>كنص عادي</b>"}
        safe_b={"safe_title":"-تحديث المالك للمشروع باء","safe_summary":"@تقدم المشروع الثاني · تحديث مُختار"}
        assert owner_projections()==[] and selected_pngs()==set()
        with staging(env) as (staff_host,owner_host):
            no_owner=browser.new_context(ignore_https_errors=True).new_page()
            assert no_owner.goto(owner_host+"/reports/").status==404
            staff_off=signin(browser,staff_host,publisher.username,pw)
            assert get(staff_off,path_a)==404 and post(staff_off,staff_host,path_a,safe_a)==404
        with probe_pdf_printer() as printer, staging(env|{
            "ERP_STAGING_PROGRESS_OWNER_PROJECTION":"1","ERP_PRINT_URL":printer["url"],
            "GUNICORN_CMD_ARGS":"--workers 4","FLOW_OWNER_LIFECYCLE_BARRIER":str(printer["pause"].parent),
        }) as (staff_host,owner_host):
            actor_a=signin(browser,staff_host,publisher.username,pw)
            owner_signin(browser,owner_host,publisher,ok=False)
            owner_a=owner_signin(browser,owner_host,owner_only)
            owner2=owner_signin(browser,owner_host,owner_b)
            expect(owner_a.get_by_text("لا توجد تقارير للعرض.")).to_be_visible()
            expect(owner2.get_by_text("لا توجد تقارير للعرض.")).to_be_visible()
            assert get(owner_a,"/reports/"+concurrent_keys[2]+"/")==404
            assert actor_a.goto(staff_host+path_a).status==200
            expect(actor_a.get_by_label("عنوان آمن موجّه للمالك")).to_have_value("")
            expect(actor_a.get_by_label("ملخص آمن موجّه للمالك")).to_have_value("")
            assert NOTE not in actor_a.content()
            assert post(actor_a,staff_host,path_a,safe_a|{"safe_summary":NOTE})==400
            assert post(actor_a,staff_host,path_a,safe_a|{"safe_title":"تسجيل داخلي متزامن 2"})==400
            assert post(actor_a,staff_host,path_a,safe_a|{"attachment_manifest":"[]","amount":"1"})==404
            assert owner_projections()==[]

            b_author=signin(browser,staff_host,foreign.username,pw)
            b_author.goto(staff_host+CREATE)
            for name,value in fields.items():
                if name!="assignment":
                    b_author.locator(f'[name="{name}"]').fill(
                        "عنوان داخلي للمشروع الثاني" if name=="title" else value)
            b_author.get_by_role("button",name="حفظ المسودة الداخلية").click()
            b_key=urlsplit(b_author.url).path.rstrip("/").split("/")[-1]
            b_author.get_by_role("button",name="إرسال للمراجعة").click()
            expect(b_author.locator("p[role=status]")).to_contain_text("أُرسلت للمراجعة")
            with runtime_connection(db,role,role_pw) as fixture_runtime:
                fixture_runtime.execute("SELECT public.progress_complete_technical_review(%s,%s)",(reviewer.pk,b_key))
                fixture_runtime.execute("SELECT public.progress_record_internal_approval(%s,%s)",(manager.pk,b_key))
                fixture_runtime.execute("SELECT public.progress_register_publication(%s,%s)",(publisher_b.pk,b_key))
                fixture_runtime.execute("SELECT public.progress_record_internal_approval(%s,%s)",(manager.pk,no_inherited_key))
                fixture_runtime.execute("SELECT public.progress_register_publication(%s,%s)",(publisher.pk,no_inherited_key))
            path_b=pub_index+b_key+"/owner-projection/"
            assert post(actor_a,staff_host,path_b,safe_b)==404
            assert post(actor_a,staff_host,path_a,safe_a|{"images":str(images["B-01"])})==400
            # Direct approved contract invocation tests atomic candidate rollback beyond form filtering.
            try:
                with runtime_connection(db,role,role_pw) as fixture_runtime:
                    fixture_runtime.execute("SELECT public.progress_release_owner_projection_images(%s,%s,%s,%s,%s::uuid[])",
                        (publisher.pk,concurrent_keys[2],safe_a["safe_title"],safe_a["safe_summary"],[images["B-01"]]))
            except Error as exc:
                assert exc.sqlstate=="42501"
            else:
                raise AssertionError("Cross-project selection unexpectedly committed")
            assert owner_projections()==[] and selected_pngs()==set()
            assert get(actor_a,alt_path)==200 and post(actor_a,staff_host,alt_path,safe_a)==404
            assert owner_projections()==[]
            # Exact approval and the prior internal record alone do not cross the display boundary.
            owner_a.reload()
            owner2.reload()
            expect(owner_a.get_by_text("لا توجد تقارير للعرض.")).to_be_visible()
            expect(owner2.get_by_text("لا توجد تقارير للعرض.")).to_be_visible()
            assert get(owner_a,"/reports/"+no_inherited_key+"/")==404

            frozen_before=(state(),review_events(),approval_records(),technical_proof(),publication_records())
            actor_b=signin(browser,staff_host,publisher_b.username,pw)
            assert post(actor_b,staff_host,path_a,safe_a)==404
            keys=[]
            for author,path,selected,fixture in ((actor_a,path_a,safe_a,"A-01"),(actor_b,path_b,safe_b,"B-01")):
                assert author.goto(staff_host+path).status==200
                author.get_by_label("عنوان آمن موجّه للمالك").fill(selected["safe_title"])
                author.get_by_label("ملخص آمن موجّه للمالك").fill(selected["safe_summary"])
                author.locator(f'input[name="images"][value="{images[fixture]}"]').check()
                author.get_by_role("button",name="حفظ النص المختار للعرض الاصطناعي").click()
                keys.append(author.locator("#projection_id").inner_text())
                request=selected|{"images":str(images[fixture])}
                assert post(author,staff_host,path,request)==200
                assert post(author,staff_host,path,request|{"safe_summary":"محتوى بديل"})==400
                assert post(author,staff_host,path,selected)==400
            assert post(actor_a,staff_host,path_a,safe_a|{"images":str(images["A-02"])})==400
            csrf=next(c["value"] for c in actor_a.context.cookies() if c["name"]=="csrftoken")
            append_status=actor_a.evaluate("""async ([path,fields,pictureIds])=>{
                const body=new URLSearchParams(fields);for(const id of pictureIds) body.append('images',id);
                return (await fetch(path,{method:'POST',body})).status;
            }""",[path_a,safe_a|{"csrfmiddlewaretoken":csrf},[str(images["A-01"]),str(images["A-02"])]])
            assert append_status==400
            assert keys[0]!=concurrent_keys[2] and keys[1]!=b_key
            rows=owner_projections()
            assert {str(r["id"]) for r in rows}==set(keys)
            selected_links={(keys[0],str(images["A-01"])),(keys[1],str(images["B-01"]))}
            assert {(str(k),str(v)) for k,v in selected_pngs()}==selected_links
            assert (state(),review_events(),approval_records(),technical_proof(),publication_records())==frozen_before
            @owner_db
            def install_current_guard():
                call_command("migrate","progress_reports","0011",verbosity=0)
                call_command("migrate","progress_reports","0013",verbosity=0)
                grant_lifecycle(role)

            if os.environ.get("FLOW_OWNER_CURRENT_BACKFILL")=="1":
                # The two original immutable projections and their selected images already
                # exist from native browser releases using the prior schema.
                install_current_guard()
                assert owner_projections()==rows
                assert {(str(k),str(v)) for k,v in selected_pngs()}==selected_links

            @owner_db
            def pointers():
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT s.id,s.project_id,s.current_projection_id,v.parent_projection_id
                        FROM public.progress_owner_series s LEFT JOIN public.progress_owner_series_version v
                          ON (v.projection_id,v.series_id,v.project_id)=(s.current_projection_id,s.id,s.project_id)""")
                    return set(cursor.fetchall())

            expected_pointers={(UUID(keys[0]),p1.pk,UUID(keys[0]),None),(UUID(keys[1]),p2.pk,UUID(keys[1]),None)}
            assert pointers()==expected_pointers
            verify_pointer_permissions(runtime_connection,db,role,role_pw,keys[0],keys[1])
            exact_a="/reports/"+keys[0]+"/"
            exact_b="/reports/"+keys[1]+"/"
            anon=browser.new_context(ignore_https_errors=True).new_page()
            anon_response=anon.goto(owner_host+exact_a)
            assert urlsplit(anon.url).path=="/reports/login/" and safe_a["safe_title"] not in anon.content()
            assert "no-store" in anon_response.headers["cache-control"]
            assert "no-store" in anon_response.request.redirected_from.response().headers["cache-control"]
            for viewer,own,other_key,shown,hidden in (
                (owner_a,exact_a,exact_b,safe_a,safe_b),(owner2,exact_b,exact_a,safe_b,safe_a),
            ):
                assert viewer.goto(owner_host+"/reports/").status==200
                expect(viewer.get_by_role("link",name=shown["safe_title"])).to_be_visible()
                assert hidden["safe_title"] not in viewer.content() and other_key not in viewer.content()
                viewer.get_by_role("link",name=shown["safe_title"]).click()
                assert urlsplit(viewer.url).path==own
                expect(viewer.locator("#summary")).to_have_text(shown["safe_summary"])
                expect(viewer.locator("#summary b")).to_have_count(0)
                raw=viewer.content()
                for forbidden in ("SYN-OLD-EVIDENCE","عنوان داخلي للمشروع الثاني",concurrent_keys[2],b_key,
                                  "publication_record","اعتماد داخلي","المرفقات","/employees/",hidden["safe_title"]):
                    assert forbidden not in raw
                assert str(images["A-02"]) not in raw and "A-02" not in raw
                assert NOTE not in raw and "نص اصطناعي ثابت" not in raw
                assert post(viewer,owner_host,own,{})==405
                denied_detail=viewer.goto(owner_host+other_key)
                assert denied_detail.status==404 and "no-store" in denied_detail.headers["cache-control"]
                assert denied_detail.text()=="هذا المحتوى غير متاح."
                assert viewer.goto(owner_host+"/employees/progress/").status==404
            def download_path(report_path,fixture):
                return report_path+"images/"+str(images[fixture])+"/"

            def matched_denial(page,path):
                denied=page.goto(owner_host+path)
                assert denied.status==404 and "no-store" in denied.headers["cache-control"]
                assert "content-disposition" not in denied.headers
                assert denied.text()=="هذا المحتوى غير متاح."

            private_role,private_pw="erp_progress_"+token_hex(5),token_hex(16)
            provision_private_v2(db,private_role,private_pw)
            private_image=prove_private_v2(db,private_role,private_pw,publisher.pk,owner_only.pk,
                                          publisher_b.pk,no_inherited_key,concurrent_keys[2])

            @owner_db
            def prove_private_lineage():
                evidence=SyntheticPrivateV2Image.objects.get(pk=private_image)
                seal=evidence.publication_record
                actual_v2=seal.approval.review.draft
                assert str(actual_v2.pk)==no_inherited_key and actual_v2.assignment.project_id==p1.pk
                relation=SyntheticDraftReplacement.objects.get(replacement_id=actual_v2.pk)
                parent=relation.requested_change.draft
                assert relation.requested_change.kind=="CHANGES_REQUESTED" and parent.assignment.project_id==p1.pk
                assert str(parent.pk)!=concurrent_keys[2]  # Separate from the still-visible control.
                assert SyntheticReviewEvent.objects.filter(draft=actual_v2,kind="SUBMITTED").exists()
                assert not SyntheticOwnerTextProjection.objects.filter(publication_record=seal).exists()
                assert not SyntheticFixtureImage.objects.filter(pk=private_image).exists()
                assert evidence.recorded_by_id==publisher.pk and sha256(evidence.payload).hexdigest()==PRIVATE_V2_SHA
                return actual_v2.title

            v2_title=prove_private_lineage()
            assert owner_a.goto(owner_host+"/reports/").status==200
            assert v2_title not in owner_a.content() and no_inherited_key not in owner_a.content()
            matched_denial(owner_a,"/reports/"+no_inherited_key+"/")
            # A genuine V2 draft UUID exists but is not an owner projection UUID.
            matched_denial(owner_a,"/reports/"+no_inherited_key+"/images/"+private_image+"/")
            # The real allowed V1 projection UUID also cannot serve the extant private image.
            matched_denial(owner_a,exact_a+"images/"+private_image+"/")

            for audience,report_path,fixture in ((owner_a,exact_a,"A-01"),(owner2,exact_b,"B-01")):
                assert audience.goto(owner_host+report_path).status==200
                expected_path=download_path(report_path,fixture)
                link=audience.locator("#report_attachments a")
                expect(link).to_have_count(1)
                expect(link).to_have_attribute("href",expected_path)
                result=audience.evaluate("""async p=>{const r=await fetch(p);return [r.status,
                    r.headers.get('content-type'),r.headers.get('cache-control'),r.headers.get('content-disposition'),
                    r.headers.get('x-content-type-options')]}""",expected_path)
                assert result[0]==200 and result[1]=="image/png" and "no-store" in result[2]
                assert result[3]=='attachment; filename="synthetic-progress.png"' and result[4]=="nosniff"
                with audience.expect_download() as event:
                    link.click()
                received=event.value.path().read_bytes()
                assert received==PNG_FIXTURES[fixture][0] and sha256(received).hexdigest()==PNG_FIXTURES[fixture][1]

            matched_denial(owner_a,download_path(exact_a,"A-02"))
            matched_denial(owner_a,download_path(exact_b,"B-01"))
            matched_denial(owner_a,download_path(exact_a,"B-01"))
            matched_denial(owner2,download_path(exact_a,"A-01"))
            matched_denial(owner2,download_path(exact_b,"A-01"))
            signed_out=owner_signin(browser,owner_host,owner_only)
            signed_out.get_by_role("button",name="خروج").click()
            signed_out.wait_for_url(owner_host+"/reports/login/")
            assert not any(c["name"]=="sessionid" for c in signed_out.context.cookies())
            login_result=signed_out.goto(owner_host+download_path(exact_a,"A-01"))
            assert urlsplit(signed_out.url).path=="/reports/login/"
            redirect_result=login_result.request.redirected_from.response()
            assert redirect_result.status==302 and "no-store" in redirect_result.headers["cache-control"]
            assert "content-disposition" not in redirect_result.headers
            from apps.progress_reports.models import SyntheticOwnerNoteReceipt

            @owner_db
            def note_records():
                return list(SyntheticOwnerNoteReceipt.objects.values_list("id","owner_id","projection_id",
                                                                         "request_key","note","received_at"))

            assert note_records()==[]
            receipt, payload=verify_owner_note(owner_a,owner2,anon,owner_host,exact_a,exact_b,
                                               "/reports/"+no_inherited_key+"/")
            saved=note_records()
            assert len(saved)==1 and tuple(str(v) for v in saved[0][:5])==(
                receipt,str(owner_only.pk),exact_a.strip("/").split("/")[-1],payload["request_key"],OWNER_NOTE)
            assert saved[0][-1] is not None
            with runtime_connection(db,role,role_pw) as target:
                assert target.execute("""
                     SELECT has_table_privilege(current_user,'progress_reports_syntheticownernotereceipt',
                                                'SELECT,INSERT,UPDATE,DELETE')
                """).fetchone()==(False,)
            note_staff_v1=pub_index+concurrent_keys[2]+"/"
            note_staff_b=pub_index+b_key+"/"

            def receipt_is_internal_exact():
                response=actor_a.goto(staff_host+note_staff_v1)
                assert response.status==200 and "no-store" in response.headers["cache-control"]
                note=actor_a.locator(f'[data-owner-receipt="{receipt}"]')
                expect(note).to_have_count(1)
                expect(note.locator("pre")).to_have_text(OWNER_NOTE)
                assert datetime.fromisoformat(note.locator("time").get_attribute("datetime"))==saved[0][-1]
                assert note.locator("pre b").count()==0 and payload["request_key"] not in response.text()

            receipt_is_internal_exact()
            head=actor_a.evaluate("""async path => {
                const result=await fetch(path,{method:"HEAD"});
                return [result.status,await result.text()];
            }""",note_staff_v1)
            assert head==[200,""]
            assert post(actor_a,staff_host,note_staff_v1,{"action":"reply"})==405
            assert actor_a.goto(staff_host+pub_index).status==200
            assert receipt not in actor_a.content() and OWNER_NOTE not in actor_a.content()
            publisher_in_b=signin(browser,staff_host,publisher_b.username,pw)
            assert publisher_in_b.goto(staff_host+note_staff_b).status==200
            assert receipt not in publisher_in_b.content()
            denied=publisher_in_b.goto(staff_host+note_staff_v1)
            assert denied.status==404 and receipt not in denied.text()
            assert get(owner_a,note_staff_v1)==404
            set_publisher(False)
            denied=actor_a.goto(staff_host+note_staff_v1)
            assert denied.status==404 and receipt not in denied.text()
            set_publisher(True)
            receipt_is_internal_exact()
            with runtime_connection(db,role,role_pw) as restricted:
                scoped=restricted.execute("SELECT public.progress_publication_read(%s,%s)",
                    (publisher.pk,concurrent_keys[2])).fetchone()[0]
                assert len(scoped["owner_notes"])==1
                assert set(scoped["owner_notes"][0])=={"id","received_at","text"}
                assert scoped["owner_notes"][0]["id"]==receipt
            assert note_records()==saved
            browser_xlsx_controls(browser,owner_a,owner2,owner_host,exact_a,exact_b,safe_a,safe_b,
                                  "/reports/"+no_inherited_key+"/",owner_signin,owner_only,
                                  ("SYN-OLD-EVIDENCE","عنوان داخلي للمشروع الثاني","نص اصطناعي ثابت",
                                   concurrent_keys[2],b_key,keys[0],keys[1],"المرفقات","الحساب",receipt,"ولا تنسيق"))
            browser_pdf_controls(printer,browser,owner_a,owner2,owner_host,exact_a,exact_b,
                                 "/reports/"+no_inherited_key+"/",revoke_owner_a,owner_signin,owner_only,
                                 ("SYN-OLD-EVIDENCE","عنوان داخلي للمشروع الثاني","نص اصطناعي ثابت",
                                  concurrent_keys[2],b_key,"assets.erp.invalid","/employees/","المرفقات",receipt,"ولا تنسيق"))
            cookie=next(c["value"] for c in owner_a.context.cookies() if c["name"]=="sessionid")
            revoke_owner_a()
            for denied in ("/reports/",exact_a):
                res=owner_a.goto(owner_host+denied)
                assert res.status==404 and "no-store" in res.headers["cache-control"]
                assert res.text()=="هذا المحتوى غير متاح."
            assert next(c["value"] for c in owner_a.context.cookies() if c["name"]=="sessionid")==cookie
            matched_denial(owner_a,download_path(exact_a,"A-01"))
            revoked_xlsx_denial(owner_a,owner_host,exact_a)
            verify_revoked_note(owner_a,exact_a,payload)
            assert note_records()==saved
            assert owner2.goto(owner_host+exact_b).status==200
            assert {(str(k),str(v)) for k,v in selected_pngs()}==selected_links
            assert owner_projections()==rows
            assert (state(),review_events(),approval_records(),technical_proof(),publication_records())==frozen_before
            assert prove_private_lineage()==v2_title

            @owner_db
            def restore_owner():
                SyntheticOwnerProjectGrant.objects.filter(pk=grants_a.pk).update(active=True)

            def set_current(active):
                @owner_db
                def set_pointer():
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE public.progress_owner_series SET current_projection_id=%s WHERE id=%s",
                                       (keys[0] if active else None,keys[0]))
                        assert cursor.rowcount==1
                set_pointer()

            restore_owner()
            returning_reviewer=signin(browser,staff_host,reviewer.username,pw)
            assert returning_reviewer.goto(staff_host+review_index+concurrent_keys[2]+"/").status==200
            returning_reviewer.get_by_label("سبب طلب التعديل").fill("تم طلب تعديل النسخة المعروضة داخليًا فقط")
            returning_reviewer.get_by_role("button",name="طلب تعديل").click()
            expect(returning_reviewer.locator("p[role=status]")).to_contain_text("مطلوب تعديل")
            assert any(str(event["draft_id"])==concurrent_keys[2] and event["kind"]=="CHANGES_REQUESTED"
                       for event in review_events())
            assert owner_projections()==rows and pointers()==expected_pointers
            verify_current(owner_a,owner2,owner_host,exact_a,exact_b,download_path(exact_a,"A-01"),owner_note_post,
                           payload, set_current,receipt,safe_a["safe_title"])
            assert note_records()==saved and owner_projections()==rows and pointers()==expected_pointers
            assert {(str(k),str(v)) for k,v in selected_pngs()}==selected_links
            assert prove_private_lineage()==v2_title
            assert (state(),approval_records(),technical_proof(),publication_records())==(
                    frozen_before[0],frozen_before[2],frozen_before[3],frozen_before[4])
            from apps.progress_reports.models import (
                SyntheticOwnerReplacementImage,SyntheticOwnerWithdrawal,SyntheticOwnerWithdrawalEntitlement,
            )

            @owner_db
            def commission_withdrawal():
                return SyntheticOwnerWithdrawalEntitlement.objects.create(assignment=manager_scope).pk

            withdraw_grant=commission_withdrawal()

            def grant_withdrawal(active):
                @owner_db
                def change_grant():
                    SyntheticOwnerWithdrawalEntitlement.objects.filter(pk=withdraw_grant).update(active=active)
                change_grant()

            @owner_db
            def lifecycle_history():
                records=list(SyntheticOwnerWithdrawal.objects.values())
                bindings=list(SyntheticOwnerReplacementImage.objects.values_list("projection_id","image_id"))
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT projection_id,series_id,project_id,parent_projection_id
                       FROM public.progress_owner_series_version ORDER BY projection_id""")
                    members=cursor.fetchall()
                    cursor.execute("SELECT current_projection_id FROM public.progress_owner_series WHERE id=%s",(keys[0],))
                    current=cursor.fetchone()[0]
                return records,bindings,members,current

            # Build the replacement of the same V1 a native reviewer just returned.
            author_v2=signin(browser,staff_host,engineer.username,pw)
            assert author_v2.goto(staff_host+DRAFTS+concurrent_keys[2]+"/").status==200
            author_v2.get_by_role("link",name="إنشاء نسخة بديلة").click()
            author_v2.get_by_label("عنوان النسخة البديلة").fill("بديل داخلي من نفس سلسلة ألف")
            author_v2.get_by_label("نص النسخة البديلة").fill("تفاصيل مراجعة لا تُعرض للمالك")
            author_v2.get_by_role("button",name="حفظ النسخة البديلة").click()
            v2_key=urlsplit(author_v2.url).path.rstrip("/").split("/")[-1]
            v2_form=pub_index+v2_key+"/owner-replacement/"
            wrong_line=pub_index+no_inherited_key+"/owner-replacement/"
            assert get(actor_a,v2_form)==404 and get(actor_a,wrong_line)==404
            verify_lifecycle_visible(owner_a,owner_host,exact_a,images["A-01"],safe_a["safe_title"],PNG_FIXTURES["A-01"][1])
            author_v2.get_by_role("button",name="إرسال للمراجعة").click()
            assert returning_reviewer.goto(staff_host+review_index+v2_key+"/").status==200
            returning_reviewer.get_by_role("button",name="تسجيل اكتمال المراجعة الفنية").click()
            mdl=signin(browser,staff_host,manager.username,pw)
            assert mdl.goto(staff_host+approval_index+v2_key+"/").status==200
            mdl.get_by_role("button",name="اعتماد داخلي لهذه النسخة").click()
            assert actor_a.goto(staff_host+pub_index+v2_key+"/").status==200
            actor_a.get_by_role("button",name="تسجيل لقطة نشر داخلية فقط").click()
            frozen_v2=(state(),review_events(),approval_records(),technical_proof(),publication_records())
            with runtime_connection(db,private_role,private_pw) as secret_db:
                actual_v2_image=secret_db.execute("SELECT public.progress_record_private_v2_image(%s,%s)",
                                                  (publisher.pk,v2_key)).fetchone()[0]
            assert str(actual_v2_image)!=private_image
            verify_lifecycle_denied(owner_a,owner_host,"/reports/"+v2_key+"/",actual_v2_image,"بديل داخلي من نفس سلسلة ألف")
            matched_denial(owner_a,exact_a+"images/"+str(actual_v2_image)+"/")
            verify_lifecycle_visible(owner_a,owner_host,exact_a,images["A-01"],safe_a["safe_title"],PNG_FIXTURES["A-01"][1])
            outside_publisher=signin(browser,staff_host,publisher_b.username,pw)
            v2_copy={"safe_title":"عرض بديل مختار لمشروع ألف","safe_summary":"تقدم بديل آمن للمالك"}
            assert post(outside_publisher,staff_host,v2_form,v2_copy)==404
            assert post(actor_a,staff_host,wrong_line,v2_copy)==404
            assert post(actor_a,staff_host,v2_form,v2_copy|{"images":str(images["B-01"])})==400
            assert note_records()==saved and owner_projections()==rows and lifecycle_history()[3]==UUID(keys[0])
            baseline=lifecycle_history()
            with runtime_connection(db,role,role_pw) as pending_release:
                provisional=pending_release.execute("SELECT public.progress_release_owner_v2(%s,%s,%s,%s,%s)",
                    (publisher.pk,v2_key,v2_copy["safe_title"],v2_copy["safe_summary"],actual_v2_image)).fetchone()[0]
                assert provisional is not None
                pending_release.rollback()
            assert lifecycle_history()==baseline and owner_projections()==rows
            assert owner_a.goto(owner_host+exact_a).status==200

            assert actor_a.goto(staff_host+v2_form).status==200
            for field,label in (("safe_title","عنوان آمن موجّه للمالك"),("safe_summary","ملخص آمن موجّه للمالك")):
                actor_a.get_by_label(label).fill(v2_copy[field])
            actor_a.locator(f'input[name="images"][value="{actual_v2_image}"]').check()
            assert owner_a.goto(owner_host+exact_a).status==200
            with queued_exports(owner_a,exact_a,printer):
                actor_a.get_by_role("button",name="نشر البديل الاصطناعي").click()
                released_v2=actor_a.locator("#projection_id").inner_text()
            exact_v2="/reports/"+released_v2+"/"
            receipt_is_internal_exact()
            v2_staff=actor_a.goto(staff_host+pub_index+v2_key+"/")
            assert v2_staff.status==200 and receipt not in v2_staff.text()
            expect(actor_a.locator("[data-owner-receipt]")).to_have_count(0)
            assert note_records()==saved
            assert lifecycle_history()[3]==UUID(released_v2)
            exact_concurrent_replay(runtime_connection,db,role,role_pw,
                "SELECT public.progress_release_owner_v2(%s,%s,%s,%s,%s)",
                (publisher.pk,v2_key,v2_copy["safe_title"],v2_copy["safe_summary"],actual_v2_image),released_v2)
            assert post(actor_a,staff_host,v2_form,v2_copy|{"images":str(actual_v2_image),"safe_summary":"تغيير مرفوض"})==400
            verify_lifecycle_denied(owner_a,owner_host,exact_a,images["A-01"],safe_a["safe_title"])
            matched_denial(owner_a,exact_v2+"images/"+str(images["A-01"])+"/")
            verify_revoked_note(owner_a,exact_a,payload)
            verify_lifecycle_visible(owner_a,owner_host,exact_v2,actual_v2_image,v2_copy["safe_title"],PRIVATE_V2_SHA)
            verify_lifecycle_denied(owner2,owner_host,exact_v2,actual_v2_image,v2_copy["safe_title"])
            assert owner2.goto(owner_host+exact_b).status==200
            withdraw_path=DRAFTS+"owner-release/"+released_v2+"/withdraw/"
            assert post(actor_a,staff_host,withdraw_path,{"reason":"هذا ليس تفويضًا بالسحب"})==404
            assert post(mdl,staff_host,DRAFTS+"owner-release/"+keys[0]+"/withdraw/",{"reason":"نسخة تاريخية"})==404
            assert mdl.goto(staff_host+DRAFTS+"owner-release/").status==200
            expect(mdl.get_by_role("link",name=v2_copy["safe_title"])).to_be_visible()
            assert safe_a["safe_title"] not in mdl.content() and safe_b["safe_title"] not in mdl.content()
            mdl.get_by_role("link",name=v2_copy["safe_title"]).click()
            expect(mdl).to_have_url(staff_host+withdraw_path)
            grant_withdrawal(False)
            assert post(mdl,staff_host,withdraw_path,{"reason":"بعد السحب من حساب المدير"})==404
            assert lifecycle_history()[3]==UUID(released_v2)
            grant_withdrawal(True)
            assert mdl.goto(staff_host+withdraw_path).status==200
            assert post(mdl,staff_host,withdraw_path,{"reason":" "})==400
            assert owner_a.goto(owner_host+exact_v2).status==200
            v2_note={"request_key":owner_a.locator('input[name="request_key"]').input_value(),"note":"ملاحظة بعد سحب V2"}
            reason="سبب اصطناعي صريح مستقل، لا عودة لنسخة أقدم"
            mdl.get_by_label("سبب السحب").fill(reason)
            with queued_exports(owner_a,exact_v2,printer):
                mdl.get_by_role("button",name="سحب العرض صراحةً").click()
                withdrawn=mdl.locator("#withdrawal_receipt").inner_text()
            exact_concurrent_replay(runtime_connection,db,role,role_pw,
                "SELECT public.progress_owner_withdraw(%s,%s,%s)",(manager.pk,released_v2,reason),withdrawn)
            assert post(mdl,staff_host,withdraw_path,{"reason":"تغيير سبب محفوظ"})==400
            assert post(actor_a,staff_host,v2_form,v2_copy|{"images":str(actual_v2_image)})==404
            verify_lifecycle_denied(owner_a,owner_host,exact_v2,actual_v2_image,v2_copy["safe_title"])
            verify_revoked_note(owner_a,exact_v2,v2_note)
            verify_lifecycle_denied(owner_a,owner_host,exact_a,images["A-01"],safe_a["safe_title"])
            assert owner2.goto(owner_host+exact_b).status==200
            decisions,bindings,members,current=lifecycle_history()
            assert current is None and len(decisions)==1 and decisions[0]["reason"]==reason
            assert (str(decisions[0]["id"]),str(decisions[0]["projection_id"]),str(decisions[0]["series_id"]),decisions[0]["actor_id"])==(
                withdrawn,released_v2,keys[0],manager.pk)
            assert bindings==[(UUID(released_v2),actual_v2_image)]
            assert (UUID(released_v2),UUID(keys[0]),p1.pk,UUID(keys[0])) in members
            assert len(owner_projections())==3 and all(row in owner_projections() for row in rows)
            assert {(str(k),str(v)) for k,v in selected_pngs()}==selected_links and note_records()==saved
            assert (state(),review_events(),approval_records(),technical_proof(),publication_records())==frozen_v2
        with staging(env) as (_,owner_host):
            off=browser.new_context(ignore_https_errors=True).new_page()
            assert off.goto(owner_host+exact_a+"note/").status==404
        assert note_records()==saved
        print("Same-series owner lifecycle: authentic V1 retained before V2, selected private V2 PNG switches atomically, distinct explicit withdrawal no fallback; in-flight real PDF/XLSX denied at both transitions and PG replays wait")
        print("Current-only guard: returned V1 retains owner access across text/image/PDF/XLSX/note; no-current refused across every route; exact series constraints")
        print("Staff publication detail: exact note receipt id/time/escaped text only, no owner/request key; hidden from index/foreign/revoked; old V1 note not inherited by V2; no writes")
        print("Owner note: native scoped intake/receipt and same-key replay; CSRF, invalid input, foreign/unpublished/revoked denied")
        print("Owner XLSX: two native downloads, RTL and explicit literal = + - @ cells, no formulas/links, exact scope and timely recheck verified")
        print("Owner PDF: real private Arabic report, positive text only, no images or source metadata; overload/timeout and in-flight revocation verified")
        print("Private OP-06 witness: genuine approved unreleased replacement and existing fourth private PNG; real existing V1 projection and download remain positive in an independent lineage")
        print("Owner attachment: two actual Chromium downloads match the fixed bytes; unselected/cross-project/logged-out/revoked blocked; transactional rollback and no late attachment")
        print("Owner projection: two native synthetic identities and projects, positive text allowlist only, no source/internal response fields, unpublished denial, direct isolation and same-session revocation")
        print(f"Chromium {browser.version}; PostgreSQL 18.7 OID {oid}; actual Django TLS staging, unchanged draft, append-only submit and request changes, default OFF")
        browser.close()


if __name__=="__main__":
    run()

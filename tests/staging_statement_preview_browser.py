"""Native Chromium/Django loopback preview on isolated signed PostgreSQL 18."""
from contextlib import contextmanager
import os
import re
import subprocess
import sys
from secrets import token_hex
from unittest.mock import patch
from urllib.parse import urlsplit

import django
from playwright.sync_api import expect,sync_playwright
from psycopg import sql

from apps.statement_preview.fixtures import PROJECT
from tests.invoice_pilot_browser_acceptance import owner_db,runtime_connection
from tests.staging_progress_browser import LOGIN,OWNER,STAFF,post,staging

HOME="/employees/statement-preview/"
GOOD=HOME+"SYN-STMT-OK/"
WRONG=HOME+"SYN-STMT-MISMATCH/"
NO_BANK_SOURCE = "المطابقة غير متاحة لأن العينة لا تتضمن مصدرًا معتمدًا لدفتر البنك."


def login(browser,origin,user,pw):
    page=browser.new_context(ignore_https_errors=True).new_page()
    page.goto(origin+LOGIN+"?next="+HOME)
    page.locator('[name="username"]').fill(user)
    page.locator('[name="password"]').fill(pw)
    page.locator('button[type="submit"]').click()
    expect(page).to_have_url(origin+HOME)
    assert next(c for c in page.context.cookies() if c["name"]=="sessionid")["secure"]
    return page



@contextmanager
def staging_with_held_fixture(env):
    """Change only the temporary Gunicorn child's WSGI entry point."""
    spawn = subprocess.Popen

    def start(command, *args, **kwargs):
        if (isinstance(command,list) and command[:3]==[sys.executable,"-m","gunicorn"]
                and command[-1]=="config.wsgi"):
            command=[*command[:-1],"tests.staging_statement_held_wsgi:application"]
        return spawn(command,*args,**kwargs)

    with patch.object(subprocess,"Popen",side_effect=start), staging(env) as hosts:
        yield hosts


def run():
    name=os.environ.get("POSTGRES_DB","")
    if not re.fullmatch(r"erp_stmt_stage_[a-f0-9]{12}",name) or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Use a disposable signed synthetic statement preview database only.")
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
    from apps.accounting.models import LedgerPosting,SupplierMovement
    from apps.costing.models import CostEffect,CostMovement
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project
    from apps.purchasing.models import InvoicePayableWitness,SyntheticWorkflowFirstPayable

    db=settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),owner.rolname
           FROM pg_database d JOIN pg_roles owner ON owner.oid=d.datdba WHERE d.datname=current_database()""")
        oid,host,port,owner=cursor.fetchone()
    assert (host,port,owner)==("127.0.0.1",5432,db["USER"]) and connection.pg_version//10000==18
    assert not Project.objects.exists()
    call_command("loaddata","s1_03_demo",verbosity=0)
    project=Project.objects.get(pk=PROJECT,code="DEMO-A")
    employees,_=Group.objects.get_or_create(name="ERP_EMPLOYEE")
    pw=token_hex(16)
    U=get_user_model()
    accountant=U.objects.create_user(username="stmt-named-accountant",password=pw)
    peer=U.objects.create_user(username="stmt-peer",password=pw)
    for person in (accountant,peer):
        person.groups.add(employees)
        ProjectAccess.objects.create(user=person,project=project,role="MANAGER",granted_by=accountant,granted_at=timezone.now())

    role,pw_role,secret="erp_stmt_"+token_hex(5),token_hex(16),token_hex(48)
    with connection.cursor() as cursor:
        ident=sql.Identifier(role)
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(ident,sql.Literal(pw_role)))
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name),ident))
        cursor.execute(sql.SQL("""
          GRANT USAGE ON SCHEMA public TO {};
          GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
          GRANT UPDATE(last_login,password) ON public.auth_user TO {};
          GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(ident,ident,ident,ident))
    with runtime_connection(db,role,pw_role) as restricted:
        for table in ("projects_project","access_control_projectaccess","accounting_ledgerposting","accounting_suppliermovement",
                      "costing_costeffect","costing_costmovement","inventory_stockmovement"):
            assert restricted.execute("""SELECT has_table_privilege(current_user,%s,'SELECT,INSERT,UPDATE,DELETE')""",
                                      (table,)).fetchone()==(False,)

    @owner_db
    def balances():
        return tuple(list(m.objects.order_by("pk").values()) for m in (
            LedgerPosting,SupplierMovement,InvoicePayableWitness,SyntheticWorkflowFirstPayable,CostEffect,CostMovement,StockMovement,
        ))

    @owner_db
    def revoke_named_staff():
        U.objects.get(pk=accountant.pk).groups.remove(employees)

    baseline=balances()
    manifest=signing.dumps({"name":name,"role":role,"oid":oid,"accountant_id":accountant.pk,
                            "project_id":str(project.pk)},key=secret,salt="erp.statement-preview.synthetic")
    env={"DJANGO_SETTINGS_MODULE":"config.staging_settings","DJANGO_SECRET_KEY":secret,
         "ERP_STAGING_INTERNAL_HOST":STAFF,"ERP_STAGING_OWNER_HOST":OWNER,"ERP_STAGING_STATEMENT_PREVIEW":"1",
         "ERP_STAGING_STATEMENT_PREVIEW_SCOPE":manifest,"POSTGRES_USER":role,"POSTGRES_PASSWORD":pw_role}
    with sync_playwright() as driver:
        options={"args":[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"]}
        if os.environ.get("FLOW_CHROMIUM"):
            options["executable_path"]=os.environ["FLOW_CHROMIUM"]
        browser=driver.chromium.launch(**options)
        # OFF is a flag test: the exact signed accountant is still active and
        # has not yet had their employee membership removed.
        with staging(env|{"ERP_STAGING_STATEMENT_PREVIEW":"0"}) as (origin,owner_origin):
            named=login(browser,origin,accountant.username,pw)
            assert named.reload().status==404
            assert named.goto(origin+GOOD).status==404 and named.goto(owner_origin+GOOD).status==404
        with staging_with_held_fixture(env) as (origin,_):
            named=login(browser,origin,accountant.username,pw)
            held=named.goto(origin+GOOD)
            assert held.status==422 and "no-store" in held.headers["cache-control"]
            expect(named.get_by_role("status")).to_have_text("موقوف: بيانات العينة غير صالحة للمعاينة.")
            assert named.locator("table,#csv-opening,#csv-declared,#csv-computed").count()==0
            assert all(value not in held.text() for value in ("SYN-ROW-02","1000.20","1029.95","40.00","10.25"))
            # The same real admission can still serve the unaffected fixed fixture.
            assert named.goto(origin+WRONG).status==200
            expect(named.get_by_role("status")).to_have_text("فرق حسابي داخل العينة")
        with staging(env) as (origin,owner_origin):
            anon=browser.new_context(ignore_https_errors=True).new_page()
            assert anon.goto(origin+GOOD).status==404 and "SYN-STMT" not in anon.content()
            assert anon.goto(owner_origin+GOOD).status==404
            generic=login(browser,origin,peer.username,pw)
            assert generic.goto(origin+GOOD).status==404 and "1029.95" not in generic.content()
            staff=login(browser,origin,accountant.username,pw)
            assert urlsplit(staff.url).path==HOME
            expect(staff.locator("html")).to_have_attribute("dir","rtl")
            expect(staff.locator("li a")).to_have_count(2)
            staff.get_by_role("link",name="SYN-STMT-OK").click()
            expect(staff.get_by_role("status")).to_have_text("قيم العينة متسقة حسابيًا")
            expect(staff.get_by_text(NO_BANK_SOURCE, exact=True)).to_be_visible()
            expect(staff.locator("#csv-opening")).to_have_text("1000.20")
            expect(staff.locator("#csv-declared")).to_have_text("1029.95")
            expect(staff.locator("#csv-computed")).to_have_text("1029.95")
            assert [list(c.inner_text() for c in row.locator("td").all()) for row in staff.locator("tbody tr").all()]==[
                ["2026-01-03","SYN-ROW-02","CREDIT","40.00"],
                ["2026-01-02","SYN-ROW-01","DEBIT","-10.25"],
            ]
            assert staff.locator("form,input[type=file]").count()==0
            assert staff.goto(origin+WRONG).status==200
            expect(staff.get_by_role("status")).to_have_text("فرق حسابي داخل العينة")
            expect(staff.get_by_text(NO_BANK_SOURCE, exact=True)).to_have_count(0)
            expect(staff.locator("#csv-declared")).to_have_text("1029.96")
            expect(staff.locator("#csv-computed")).to_have_text("1029.95")
            assert staff.goto(origin+HOME+"SYN-STMT-UNKNOWN/").status==404
            denial=staff.goto(origin+GOOD+"?project=DEMO-B")
            assert denial.status==404 and "no-store" in denial.headers["cache-control"]
            assert post(staff,origin,GOOD,{})==405
            assert staff.goto(origin+GOOD).status==200
            cookie=next(c["value"] for c in staff.context.cookies() if c["name"]=="sessionid")
            revoke_named_staff()
            revoked=staff.reload()
            assert revoked.status==404 and "no-store" in revoked.headers["cache-control"]
            assert "1029.95" not in staff.content()
            assert next(c["value"] for c in staff.context.cookies() if c["name"]=="sessionid")==cookie
        assert balances()==baseline
        print("04.5: consistent CSV shows no approved bank ledger source; mismatched CSV retains its own status.")
        print(f"Chromium {browser.version}; PostgreSQL 18.7 OID {oid}; native HTTPS Django staging.")
        print("Fixed statement: exact values and original order, distinct mismatch, no uploads/writes, named admission only, same-session employee revocation, independent named OFF, and held 422 without partial output. GL/AP/cost/stock unchanged.")
        browser.close()


if __name__=="__main__":
    run()

"""C04-01. Actual employee and owner HTTPS forms on a disposable PG18 cluster."""
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import django
from django.core import signing
from django.core.management import call_command
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
import psycopg
from psycopg import sql

from tests.c01b_formal_order_inspection_browser import blocked, post
from tests.c03a_technical_draft_handoff_browser import snapshot
from tests.c03b_technical_draft_writer_browser import start
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import DRAFTS, OWNER, STAFF, provision, signin, staging


def setup():
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from apps.progress_reports import models as progress
    from apps.projects.models import Project, WorkNode

    db = settings.DATABASES["default"]
    name = db["NAME"]
    assert db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_progress_stage_[a-f0-9]{12}", name)
    with connection.cursor() as cur:
        cur.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,current_setting('cluster_name'),
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, database, owner, host, port, pg, cluster, count = cur.fetchone()
    assert (database,owner,host,port,pg//10000,cluster,count) == (
        name,db["USER"],"127.0.0.1",5432,18,"c04a-"+name[-12:],0)
    print("Fresh PG", pg, "OID", oid, "loopback, empty")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata", "s1_03_demo", verbosity=0)
    project = Project.objects.get(code="DEMO-A")
    other = Project.objects.get(code="DEMO-B")
    staff = Group.objects.get_or_create(name="ERP_EMPLOYEE")[0]
    f = SimpleNamespace(db=db, pw=token_hex(20), users={}, assignments={}, project=project.pk,
                        role="erp_progress_"+token_hex(5), secret=token_hex(22))
    for duty in ("author","reviewer","manager","publisher","withdraw","owner","outside"):
        user = f.users[duty] = get_user_model().objects.create_user(username="syn-"+duty,password=f.pw)
        if duty in ("owner","outside"):
            progress.SyntheticOwnerProjectGrant.objects.create(owner=user, project=project if duty=="owner" else other)
        else:
            user.groups.add(staff)
    for letter in ("A","B"):
        node = WorkNode.objects.create(project=project,parent=WorkNode.objects.get(project=project,code="A-SCOPE"),
            parent_type="SCOPE",node_type="ITEM",code="SYN-REPORT-"+letter,name="نطاق "+letter)
        for duty, entitlement in (("author",None), ("reviewer",progress.SyntheticReviewer),
                                  ("manager",progress.SyntheticApprovalEntitlement),
                                  ("publisher",progress.SyntheticPublicationEntitlement),
                                  ("withdraw",progress.SyntheticOwnerWithdrawalEntitlement)):
            if duty=="withdraw" and letter!="A":
                continue
            assigned = progress.SyntheticAssignment.objects.create(project=project,item=node,employee=f.users[duty])
            if entitlement:
                entitlement.objects.create(assignment=assigned)
            else:
                f.assignments[letter] = assigned.pk
    provision(db, f.role, f.secret)
    scope = dict(name=name, role=f.role, oid=oid, project=str(project.pk))
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(Path("tests/fixtures/c04a_owner_two_origins_lab.sql").read_text())
        cur.execute("""INSERT INTO c04_scope(binding,project,expires)
            VALUES(%s,%s,clock_timestamp()+interval '45 minutes')""",[json.dumps(scope),project.pk])
        cur.execute(sql.SQL("""REVOKE EXECUTE ON FUNCTION progress_record_owner_note(integer,uuid,uuid,text),
            progress_release_owner_projection_images(integer,uuid,text,text,uuid[]),
            progress_owner_attachment_choices(integer,uuid),progress_owner_attachment_list(integer,uuid),
            progress_owner_attachment_bytes(integer,uuid,uuid) FROM {};
            GRANT EXECUTE ON FUNCTION c04_bound(jsonb),c04_release(integer,uuid,text,text),
                c04_receipt(integer,uuid,boolean) TO {}""").format(sql.Identifier(f.role),sql.Identifier(f.role)))
    key = token_hex(48)
    f.env = dict(DJANGO_SETTINGS_MODULE="config.c04a_owner_two_origins_lab_settings", DJANGO_SECRET_KEY=key,
        ERP_STAGING_INTERNAL_HOST=STAFF, ERP_STAGING_OWNER_HOST=OWNER, ERP_STAGING_PROGRESS_REPORTS="1",
        ERP_STAGING_PROGRESS_OWNER_PROJECTION="1", POSTGRES_USER=f.role, POSTGRES_PASSWORD=f.secret,
        ERP_STAGING_PROGRESS_SCOPE=signing.dumps(scope,key=key,salt="erp.progress-drafts.synthetic"),
        C04_SCOPE=signing.dumps(scope,key=key,salt="c04-lab"), GUNICORN_CMD_ARGS="--workers 4")
    for bad in ("", signing.dumps(scope | {"oid":0},key=key,salt="c04-lab"),
                signing.dumps(scope | {"project":str(other.pk)},key=key,salt="c04-lab")):
        probe = subprocess.run([sys.executable,"-c","import django; django.setup()"],
            env=os.environ | f.env | {"C04_SCOPE":bad},capture_output=True)
        assert probe.returncode and b"Dedicated C04" in probe.stderr
    connection.close()
    print("PASS signed fixture rejects missing, different OID and other project")
    return f


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    f = setup()
    with runtime_connection(f.db,f.db["USER"],f.db["PASSWORD"]) as db, sync_playwright() as pw:
        db.autocommit = True
        f.browser = pw.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"])
        print("Chromium", f.browser.version)
        with staging(f.env) as (f.staff,f.owner):
            journey(f,db)
        f.browser.close()


def owner_login(f,duty):
    page = f.browser.new_context(ignore_https_errors=True).new_page()
    page.set_default_timeout(7000)
    page.goto(f.owner+"/reports/login/")
    page.fill("[name=username]", f.users[duty].username)
    page.fill("[name=password]", f.pw)
    page.get_by_role("button",name="دخول").click()
    expect(page).to_have_url(f.owner+"/reports/")
    return page


def button(page,label):
    page.get_by_role("button",name=label,exact=True).click()


def fields(page, **values):
    for name, value in values.items():
        page.fill(f"[name={name}]",value)


def payload(page, selector="form"):
    return page.locator(selector).evaluate("f=>Object.fromEntries(new FormData(f))")


def create(f,label,parent=None):
    author,reviewer,manager,publisher = f.author,f.reviewer,f.manager,f.publisher
    if parent:
        author.goto(f.staff+DRAFTS+parent+"/")
        author.get_by_role("link",name="إنشاء نسخة بديلة").click()
    else:
        author.goto(f.staff+DRAFTS)
        expect(author.locator("main")).to_contain_text("إلا بعد نشر العرض صراحةً")
        author.get_by_role("link",name="مسودة تقدم جديدة").click()
        author.select_option("[name=assignment]",str(f.assignments[label[0]]))
        fields(author,first_date="2026-01-10",last_date="2026-01-15")
    fields(author,title="داخل "+label,note="ملاحظة داخلية "+label)
    button(author,"حفظ النسخة البديلة" if parent else "حفظ المسودة الداخلية")
    key = urlsplit(author.url).path.rstrip("/").split("/")[-1]
    button(author,"إرسال للمراجعة")
    reviewer.goto(f.staff+DRAFTS+"review/"+key+"/")
    button(reviewer,"تسجيل اكتمال المراجعة الفنية")
    manager.goto(f.staff+DRAFTS+"approval/"+key+"/")
    button(manager,"اعتماد داخلي لهذه النسخة")
    url = f.staff+DRAFTS+"publication-record/"+key+"/"
    publisher.goto(url)
    expect(publisher.locator("main")).to_contain_text("لا ينشر شيئًا بذاته")
    button(publisher,"تسجيل لقطة نشر داخلية فقط")
    expect(publisher.locator("#publication_record")).to_be_visible()
    return key


def release(f,key,label):
    page = f.publisher
    page.goto(f.staff+DRAFTS+"publication-record/"+key+"/")
    page.get_by_role("link",name="نشر بديل اصطناعي من السلسلة نفسها" if label=="A2"
                     else "اختيار نص عرض المالك الاصطناعي").click()
    fields(page,safe_title="تقرير "+label,safe_summary="نص آمن "+label)
    url, data = page.url,payload(page)
    page.click("form button")
    pid = page.locator("#projection_id").inner_text()
    return pid,url,data


def journey(f,db):
    for duty in ("author","reviewer","manager","publisher","withdraw"):
        page = signin(f.browser,f.staff,f.users[duty].username,f.pw)
        page.set_default_timeout(7000)
        setattr(f,duty,page)
    base = snapshot(db)
    own = owner_login(f,"owner")
    outside = owner_login(f,"outside")
    a = create(f,"A1")
    b = create(f,"B1")
    own.reload()
    expect(own.locator("a[href^='/reports/'][href$='/']")).to_have_count(0)
    assert db.execute("SELECT count(*) FROM progress_owner_series").fetchone()==(0,)
    assert post(own,f.owner+"/reports/"+a+"/",payload(own)) == 404
    print("PASS A/B independent approvals and seals before release")
    reject_invalid(f,db,a)
    pa, url, data = release(f,a,"A1")
    frozen = state(db)
    assert post(f.publisher,url,data) == 200
    assert post(f.publisher,url,data | {"safe_summary":"نص مختلف"}) == 400
    assert state(db)==frozen
    pb, _, _ = release(f,b,"B1")
    own.reload()
    assert pa!=pb
    visible(own,["A1","B1"])
    visible(outside,[])
    anchor = state(db)
    b_series = series(db,pb)
    ua, ub = (f.owner+"/reports/"+pid+"/" for pid in (pa,pb))
    assert outside.request.get(ua).status == 404
    assert post(outside,ua,payload(outside)) == 404
    own.get_by_role("link",name="تقرير A1").click()
    expect(own.locator("#summary")).to_have_text("نص آمن A1")
    assert "داخل" not in own.content()
    ticket = payload(own,"#receipt")
    assert post(own,f.owner+"/reports/"+a+"/",ticket)==404
    assert anchor==state(db)
    # The owner still has a session, but the grant row is being revoked.
    with db.transaction():
        db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=false WHERE owner_id=%s",
                   [f.users["owner"].pk])
        start(own,ticket)
        blocked(db,f.role,db.info.backend_pid)
    assert own.evaluate("window.outcome")==[404,False]
    assert not state(db)["c04_received"]
    db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=true WHERE owner_id=%s",
               [f.users["owner"].pk])
    print("PASS owner grant rechecked after actual wait")
    own.click("#receipt button")
    expect(own.locator("#received")).to_be_visible()
    marked = state(db)
    assert len(marked["c04_received"])==1
    assert post(own,ua,ticket)==302 and marked==state(db)
    print("PASS independent current series, explicit A1 receipt, GET/replay unchanged, other project denied")
    f.reviewer.goto(f.staff+DRAFTS+"review/"+a+"/")
    fields(f.reviewer,reason="مراجعة صياغة التقرير الأول")
    button(f.reviewer,"طلب تعديل")
    a2 = create(f,"A2",a)
    assert a2 not in (a,b)
    visible(own,["A1","B1"])
    assert post(own,f.owner+"/reports/"+a2+"/",ticket)==404
    assert f.publisher.request.get(f.staff+DRAFTS+"publication-record/"+b+"/owner-replacement/").status == 404
    pc, _, _ = release(f,a2,"A2")
    assert pc not in (pa,pb)
    assert own.request.get(ua).status == post(own,ua,ticket) == 404
    visible(own,["A2","B1"])
    own.get_by_role("link",name="تقرير A2").click()
    expect(own.locator("#receipt")).to_be_visible()
    assert state(db)["c04_received"]==marked["c04_received"]
    assert db.execute("""SELECT old.assignment_id=child.assignment_id AND old.first_date=child.first_date
        AND old.last_date=child.last_date AND ev.actor_id=%s AND ev.kind='CHANGES_REQUESTED'
        FROM progress_reports_syntheticdraftreplacement rel
        JOIN progress_reports_syntheticreviewevent ev ON ev.id=rel.requested_change_id
        JOIN progress_reports_syntheticdraft old ON old.id=ev.draft_id
        JOIN progress_reports_syntheticdraft child ON child.id=rel.replacement_id
        WHERE old.id=%s AND child.id=%s""",[f.users["reviewer"].pk,a,a2]).fetchone()==(True,)
    assert db.execute("""SELECT series_id::text,parent_projection_id::text FROM progress_owner_series_version
        WHERE projection_id=%s""",[pc]).fetchone()==(pa,pa)
    print("PASS A2 linked to actual A1 change, same scope/period and parent, no receipt inheritance")
    lineage(f,db,{a:pa,b:pb,a2:pc})
    preserved = state(db)
    race(f,db,own,pc,pb)
    visible(own,["B1"])
    assert own.request.get(ua).status == 404
    assert own.request.get(ub).status == 200
    assert post(f.publisher,url,data) == 200
    visible(owner_login(f,"owner"),["B1"])
    final = state(db)
    for table,rows in preserved.items():
        if table!="progress_owner_series":
            assert all(row in final[table] for row in rows),table
    assert series(db,pb)==b_series
    assert db.execute("SELECT current_projection_id FROM progress_owner_series WHERE id=%s",[pa]).fetchone()==(None,)
    assert len(final["c04_received"])==1
    assert db.execute("SELECT owner_id,projection_id::text FROM c04_received").fetchall()==[(f.users["owner"].pk,pa)]
    for key in ("ownernotereceipt","ownerattachment","ownerreplacementimage"):
        assert not final["progress_reports_synthetic"+key]
    assert snapshot(db)==base
    print("PASS B1 unchanged, no A fallback, original rows and A1 receipt retained, no business effects")


def visible(page,labels):
    page.goto(page.url.split("/reports/")[0]+"/reports/")
    assert sorted(page.locator("li a").all_inner_texts()) == sorted("تقرير "+x for x in labels)
    assert "داخل" not in page.content()


def series(db,pid):
    return db.execute("SELECT xmin::text,* FROM progress_owner_series WHERE id=%s",[pid]).fetchone()


def state(db):
    names = [row[0] for row in db.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
        AND (tablename LIKE 'progress_%' OR tablename='c04_received')""")]
    return {name:db.execute(sql.SQL("SELECT xmin::text,to_jsonb(t) FROM {} t ORDER BY to_jsonb(t)")
                            .format(sql.Identifier(name))).fetchall() for name in names}


def reject_invalid(f,db,key):
    before = state(db)
    url = f.staff+DRAFTS+"publication-record/"+key+"/owner-projection/"
    assert f.manager.request.get(url).status == f.reviewer.request.get(url).status == 404
    f.publisher.goto(url)
    data = payload(f.publisher)
    with runtime_connection(f.db,f.role,f.secret) as client:
        client.autocommit = True
        for i,field in enumerate(("safe_title","safe_summary")):
            for bad in (None,"","  ","س"*(121 if not i else 801),"داخل A1","ملاحظة داخلية A1"):
                args = ["عام","نص للنشر"]
                args[i] = bad
                try:
                    client.execute("SELECT c04_release(%s,%s,%s,%s)",[f.users["publisher"].pk,key,*args])
                except psycopg.errors.InvalidParameterValue:
                    pass
                else:
                    raise AssertionError(field)
                submitted = data | dict(zip(("safe_title","safe_summary"),args))
                if bad is None:
                    del submitted[field]
                assert post(f.publisher,url,submitted) == (404 if bad is None else 400)
                assert state(db)==before
    print("PASS 12 SQL + HTTP text rejections with no release or pointer effect")


def race(f,db,page,pid,bid):
    withdraw = f.staff+DRAFTS+"owner-release/"
    url = withdraw+pid+"/withdraw/"
    assert f.publisher.request.get(url).status == 404
    assert f.withdraw.request.get(withdraw+bid+"/withdraw/").status == 404
    f.withdraw.goto(url)
    fields(f.withdraw,reason="انتهاء عرض العينة")
    data = payload(page,"#receipt")
    with db.transaction():
        db.execute("SELECT id FROM progress_owner_series WHERE current_projection_id=%s FOR UPDATE",[pid])
        start(f.withdraw,payload(f.withdraw))
        first = blocked(db,f.role,db.info.backend_pid)
        start(page,data)
        assert blocked(db,f.role,first)!=first
    assert f.withdraw.evaluate("window.outcome")==[200,False]
    assert page.evaluate("window.outcome")==[404,False]
    assert page.request.get(page.url).status == post(page,page.url,data) == 404
    assert db.execute("SELECT projection_id::text FROM progress_reports_syntheticownerwithdrawal").fetchall()==[(pid,)]
    print("PASS explicit A-only withdrawal wins real lock wait, stale A2 receipt refused")


def lineage(f,db,expected):
    rows = db.execute("""SELECT d.id::text,p.id::text,g.project_id,g.item_id,g.id,d.first_date::text,d.last_date::text,
        t.id,a.id,s.id,g.employee_id,t.reviewer_id,a.manager_id,s.publisher_id,p.released_by_id,
        d.item_reference,s.snapshot_title=d.title AND s.snapshot_note=d.note
        FROM progress_reports_syntheticdraft d JOIN progress_reports_syntheticassignment g ON g.id=d.assignment_id
        JOIN progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
        JOIN progress_reports_syntheticinternalapproval a ON a.review_id=t.id
        JOIN progress_reports_syntheticpublicationrecord s ON s.approval_id=a.id
        JOIN progress_reports_syntheticownertextprojection p ON p.publication_record_id=s.id""").fetchall()
    assert len(rows)==3 and {row[0]:row[1] for row in rows}==expected
    assert {row[2] for row in rows}=={f.project} and len({row[3] for row in rows})==2
    assert {row[4] for row in rows}==set(f.assignments.values())
    assert all(len({row[i] for row in rows})==3 for i in (7,8,9))
    for row in rows:
        assert row[5:7]==("2026-01-10","2026-01-15") and row[15] and row[16]
        assert row[10:15]==tuple(f.users[d].pk for d in ("author","reviewer","manager","publisher","publisher"))
    print("PASS 3 distinct review/approval/seal chains mapped to their projections, 2 WorkNodes, 1 project")


if __name__ == "__main__":
    run()

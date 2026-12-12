"""C04-02. Follow one real #80 receipt through correction on disposable Staging."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import django
from django.core import signing
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c01b_formal_order_inspection_browser import blocked, post
from tests.c03a_technical_draft_handoff_browser import snapshot
from tests.c03b_technical_draft_writer_browser import start
from tests.c04a_owner_two_origins_browser import create, fields, owner_login, payload, release, setup, state
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import DRAFTS, OWNER, STAFF, signin, staging


NOTE = "وصف التقرير لا يطابق البند"
REPLY = "مراجعة داخلية رقم ٤٢. الوصف يحتاج إلى تصحيح في إصدار مستقل."
EXCERPT = "تمت مراجعة الملاحظة وسيصحح وصف البند."
CHANGE = "طلب تصحيح وصف بند المحضر"
ROLES = {"assign":"publisher", "reply":"author", "close":"publisher", "publish":"manager", "change":"reviewer"}


def commission():
    from django.contrib.auth import get_user_model
    from apps.progress_reports.models import SyntheticAssignment, SyntheticOwnerProjectGrant

    # The previous witness owns the empty-cluster checks, migrations, signed
    # isolation and synthetic assignments. No reports are prepared by setup.
    f = setup()
    f.users["peer"] = get_user_model().objects.create_user(username="syn-other-owner",password=f.pw)
    SyntheticOwnerProjectGrant.objects.create(project_id=f.project,owner=f.users["peer"])
    item = SyntheticAssignment.objects.get(pk=f.assignments["A"]).item_id
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(Path("tests/fixtures/c04b_owner_followup_lab.sql").read_text())
        for task,user in ROLES.items():
            if task=="close":
                continue
            assigned = SyntheticAssignment.objects.get(project_id=f.project,item_id=item,employee=f.users[user])
            cur.execute("INSERT INTO cf.duty(task,assignment) VALUES(%s,%s)",[task,assigned.pk])
        cur.execute(sql.SQL("""GRANT EXECUTE ON FUNCTION progress_record_owner_note(integer,uuid,uuid,text),
            c04b_bound(jsonb),c04b_inbox(integer),c04b_staff(integer,uuid,uuid),c04b_visible(integer,uuid),
            c04b_act(integer,uuid,uuid,text,text) TO {}""").format(sql.Identifier(f.role)))
    connection.close()
    key = f.env["DJANGO_SECRET_KEY"]
    scope = signing.loads(f.env["C04_SCOPE"],key=key,salt="c04-lab") | {"item":str(item)}
    f.env.update(DJANGO_SETTINGS_MODULE="config.c04b_owner_followup_lab_settings",
                 C04B_SCOPE=signing.dumps(scope,key=key,salt="c04b-lab"))
    for bad in ("", signing.dumps(scope | {"item":str(uuid4())},key=key,salt="c04b-lab")):
        probe = subprocess.run([sys.executable,"-c","import django; django.setup()"],
            env=os.environ | f.env | {"C04B_SCOPE":bad},capture_output=True)
        assert probe.returncode and b"Dedicated C04-B" in probe.stderr
    print("PASS separate item-bound commissioning required")
    return f


def frozen(db):
    return (state(db), db.execute("SELECT xmin::text,* FROM cf.followup ORDER BY note").fetchall(),
            db.execute("SELECT xmin::text,* FROM cf.event ORDER BY at_time").fetchall())


def fail_before_audit(db,page,action):
    before = frozen(db)
    db.execute("""
        CREATE SEQUENCE cf.observed;
        CREATE FUNCTION cf.simulate() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        BEGIN
            IF EXISTS (SELECT FROM cf.followup WHERE note=NEW.note)
               AND (NEW.action='assign' OR EXISTS(SELECT FROM public.progress_reports_syntheticreviewevent
                    WHERE id=NEW.change_id AND kind='CHANGES_REQUESTED'))
            THEN PERFORM nextval('cf.observed'); END IF;
            RAISE serialization_failure;
        END $$;
        CREATE TRIGGER interrupt BEFORE INSERT ON cf.event FOR EACH ROW EXECUTE FUNCTION cf.simulate()
    """)
    assert post(page,page.url,payload(page,"#"+action))==409
    assert db.execute("SELECT is_called FROM cf.observed").fetchone()==(True,)
    assert frozen(db)==before
    db.execute("DROP TRIGGER interrupt ON cf.event; DROP FUNCTION cf.simulate(); DROP SEQUENCE cf.observed")
    print("PASS rollback before audit",action)


def perform(f,db,action):
    page = getattr(f,ROLES[action])
    if action!="assign":
        page.goto(f.staff+DRAFTS)
        page.click(f'a.followup[data-note="{f.note}"]')
    expect(page.locator("#note-text")).to_have_text(NOTE)
    expect(page.locator("#responsible")).to_have_text(f.users["author"].username)
    if action in ("reply","change"):
        page.fill(f"#{action} [name=body]",REPLY if action=="reply" else CHANGE)
    if action=="publish":
        page.select_option("#publish select",label=EXCERPT)
    if action in ("assign","change"):
        fail_before_audit(db,page,action)
    data = payload(page,"#"+action)
    before = frozen(db)
    if action=="publish":
        assert post(page,page.url,data | {"body":REPLY})==400 and frozen(db)==before
    page.click("#"+action+" button")
    expect(page.locator(f'article[data-action="{action}"]')).to_have_count(1)
    after = frozen(db)
    assert len(after[2])==len(before[2])+1
    assert post(page,page.url,data)==302 and frozen(db)==after
    if action=="reply":
        assert post(page,page.url,data | {"body":"رد مختلف"})==409 and frozen(db)==after
    return data


def detail(page,url,shown=False):
    response = page.goto(url)
    assert response.status==200 and "no-store" in response.headers["cache-control"]
    expect(page.locator("#excerpt")).to_have_count(int(shown))
    if shown:
        expect(page.locator("#excerpt")).to_have_text(EXCERPT)
    assert all(secret not in page.content() for secret in (NOTE,REPLY,CHANGE,"syn-author","syn-manager"))


def journey(f,db):
    baseline = snapshot(db)
    for duty in ("author","reviewer","manager","publisher","withdraw"):
        page = signin(f.browser,f.staff,f.users[duty].username,f.pw)
        page.set_default_timeout(6500)
        setattr(f,duty,page)
    owner,peer,outside = [owner_login(f,k) for k in ("owner","peer","outside")]
    a = create(f,"A1")
    p,_,_ = release(f,a,"A1")
    url = f.owner+"/reports/"+p+"/"
    detail(owner,url)
    fields(owner,note=NOTE)
    data = payload(owner,"#note-form")
    owner.click("#note-form button")
    f.note = owner.locator("#receipt-id").inner_text()
    initial = frozen(db)
    assert post(owner,url+"note/",data)==200 and initial==frozen(db)
    assert not initial[0]["c04_received"] and not initial[1] and not initial[2]
    assert len(initial[0]["progress_reports_syntheticownernotereceipt"])==1
    owner.get_by_role("link",name="العودة إلى التقرير").click()
    owner.click("#receipt button")
    expect(owner.locator("#received")).to_be_visible()
    pub = f.staff+DRAFTS+"publication-record/"+a+"/"
    f.publisher.goto(pub)
    expect(f.publisher.locator(f'[data-owner-receipt="{f.note}"]')).to_contain_text(NOTE)
    f.publisher.click(f'a.followup[data-note="{f.note}"]')
    follow = f.publisher.url
    expect(f.publisher.locator("#note-id")).to_have_text(f.note)
    assert f.author.request.get(follow).status==404
    assert f.withdraw.request.get(follow).status==404
    print("PASS actual #80 note, exact #93 receipt, separate report mark, no task by membership")
    assigned = perform(f,db,"assign")
    old = frozen(db)
    assert post(f.publisher,follow,assigned | {"action":"close"})==409 and frozen(db)==old
    detail(owner,url)
    perform(f,db,"reply")
    detail(owner,url)
    perform(f,db,"close")
    detail(owner,url)
    assert not db.execute("SELECT FROM progress_reports_syntheticdraftreplacement").fetchall()
    assert not db.execute("SELECT FROM progress_reports_syntheticreviewevent WHERE kind='CHANGES_REQUESTED'").fetchall()
    print("PASS named responsibility, reply then close, no implicit publication or correction, immutable retries")
    published = perform(f,db,"publish")
    detail(owner,url,True)
    detail(peer,url)
    assert outside.request.get(url).status==404
    before = frozen(db)
    with db.transaction():
        db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=false WHERE owner_id=%s",
                   [f.users["owner"].pk])
        start(f.manager,published)
        blocked(db,f.role,db.info.backend_pid)
    assert f.manager.evaluate("window.outcome")==[404,False]
    assert owner.request.get(url).status==404 and frozen(db)[1:]==before[1:]
    assert f.publisher.request.get(follow).status==200
    db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=true WHERE owner_id=%s",
               [f.users["owner"].pk])
    detail(owner,url,True)
    print("PASS manager excerpt only for author, same-project peer excluded, revocation after lock, history retained")
    perform(f,db,"change")
    child = create(f,"A2",a)
    detail(owner,url,True)
    preserved = frozen(db)
    new = replace(f,db,follow,p,published)
    assert owner.request.get(url).status==404
    owner.goto(f.owner+"/reports/")
    expect(owner.locator("li a")).to_have_text("تقرير A2")
    assert p not in owner.content()
    detail(owner,f.owner+"/reports/"+new+"/")
    expect(owner.locator("#received")).to_have_count(0)
    f.publisher.goto(follow)
    expect(f.publisher.locator("[data-action=reply]")).to_contain_text(REPLY)
    expect(f.publisher.locator("[data-action=close]")).to_have_count(1)
    verify(f,db,a,p,child,new,preserved)
    assert snapshot(db)==baseline
    print("PASS genuine linked A2, new approval/seal/release, A1 inaccessible, no inherited note/mark/reply or financial effect")


def replace(f,db,follow,p,published):
    assert f.manager.goto(follow).status==200
    page = f.publisher
    page.get_by_role("link",name="نشر بديل اصطناعي من السلسلة نفسها").click()
    fields(page,safe_title="تقرير A2",safe_summary="وصف البند المصحح")
    with db.transaction():
        db.execute("SELECT id FROM progress_owner_series WHERE current_projection_id=%s FOR UPDATE",[p])
        start(page,payload(page))
        first = blocked(db,f.role,db.info.backend_pid)
        start(f.manager,published)
        assert blocked(db,f.role,first)!=first
    assert page.evaluate("window.outcome")==[200,False]
    assert f.manager.evaluate("window.outcome")==[404,False]
    print("PASS #83 wins actual lock wait, old excerpt replay refused")
    return db.execute("""SELECT current_projection_id::text FROM progress_owner_series
        WHERE id=%s""",[p]).fetchone()[0]


def verify(f,db,a,p,child,new,preserved):
    after = frozen(db)
    assert after[1:]==preserved[1:] and len(after[1])==1
    for table in ("progress_reports_syntheticownernotereceipt","c04_received","progress_reports_syntheticdraft",
                  "progress_reports_syntheticpublicationrecord","progress_reports_syntheticreviewevent"):
        assert after[0][table]==preserved[0][table]
    assert len(after[0]["c04_received"])==len(after[0]["progress_reports_syntheticownernotereceipt"])==1
    assert not after[0]["progress_reports_syntheticownerattachment"]
    assert not after[0]["progress_reports_syntheticownerreplacementimage"]
    assert db.execute("""SELECT action,actor FROM cf.event ORDER BY at_time""").fetchall()==[
        (action,f.users[duty].pk) for action,duty in ROLES.items()]
    assert db.execute("""SELECT c.note::text,c.draft::text,c.projection::text,c.owner_id,c.project,c.responsible,
        d.assignment_id,rel.replacement_id::text,rv.reason FROM cf.followup c
        JOIN cf.event e ON e.note=c.note AND e.action='change'
        JOIN progress_reports_syntheticreviewevent rv ON rv.id=e.change_id AND rv.draft_id=c.draft
            AND rv.kind='CHANGES_REQUESTED' AND rv.actor_id=e.actor
        JOIN progress_reports_syntheticdraftreplacement rel ON rel.requested_change_id=rv.id
        JOIN progress_reports_syntheticdraft d ON d.id=rel.replacement_id""").fetchall()==[
            (f.note,a,p,f.users["owner"].pk,f.project,f.assignments["A"],f.assignments["A"],child,CHANGE)]
    rows = db.execute("""SELECT d.id::text,pr.id::text,m.parent_projection_id::text,t.id,ap.id,r.id
        FROM progress_reports_syntheticdraft d JOIN progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
        JOIN progress_reports_syntheticinternalapproval ap ON ap.review_id=t.id
        JOIN progress_reports_syntheticpublicationrecord r ON r.approval_id=ap.id
        JOIN progress_reports_syntheticownertextprojection pr ON pr.publication_record_id=r.id
        JOIN progress_owner_series_version m ON m.projection_id=pr.id WHERE m.series_id=%s""",[p]).fetchall()
    assert len(rows)==2 and {row[:3] for row in rows}=={(a,p,None),(child,new,p)}
    assert all(len({row[i] for row in rows})==2 for i in (3,4,5))


def run():
    if not __debug__:
        raise SystemExit("Assertions required")
    django.setup()
    f = commission()
    with runtime_connection(f.db,f.db["USER"],f.db["PASSWORD"]) as db, sync_playwright() as pw:
        db.autocommit = True
        f.browser = pw.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"])
        print("Chromium",f.browser.version)
        with staging(f.env) as (f.staff,f.owner):
            journey(f,db)
        f.browser.close()


if __name__ == "__main__":
    run()

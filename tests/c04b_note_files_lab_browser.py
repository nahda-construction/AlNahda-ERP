"""C04-02. Three #80 notes on a real A1, two disclosures and one private #82 PNG."""
from hashlib import sha256
import os
from pathlib import Path
import sys
from uuid import uuid4

import django
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.c01b_formal_order_inspection_browser import blocked, post
from tests.c03a_technical_draft_handoff_browser import snapshot
from tests.c03b_technical_draft_writer_browser import start
from tests.c04a_owner_two_origins_browser import create, fields, owner_login, payload, release
from tests.c04b_owner_followup_browser import CHANGE, ROLES, commission, frozen, replace
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_attachment_fixtures import PNG_FIXTURES
from tests.staging_progress_browser import DRAFTS, OWNER, STAFF, signin, staging


NOTES = ("يرجى تصحيح وصف البند", "يرجى مراجعة ترتيب مراحل التنفيذ", "ملاحظة منفصلة للفريق")
REPLIES = ("داخلي: تعديل وصف البند", "داخلي: مراجعة ترتيب المراحل", "داخلي: لم ينشر")
SAFE = ("سيُصحّح وصف البند في إصدار مستقل.", "تمت مراجعة ترتيب مراحل التنفيذ.")


def setup():
    from apps.progress_reports.models import SyntheticFixtureImage
    f = commission()
    png, f.digest = PNG_FIXTURES["A-01"]
    assert sha256(png).hexdigest() == f.digest
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(Path("tests/fixtures/c04b_note_files_lab.sql").read_text())
        f.image = str(SyntheticFixtureImage.objects.create(
            project_id=f.project, fixture_code="A-01", payload=png).pk)
        cur.execute("INSERT INTO cf.file_scope(owner_id,image,digest) VALUES(%s,%s,%s)",
                    [f.users["owner"].pk, f.image, f.digest])
        cur.execute(sql.SQL("""REVOKE EXECUTE ON FUNCTION public.c04b_visible,public.c04b_act FROM {role};
            GRANT EXECUTE ON FUNCTION public.nf_case,public.nf_internal,public.nf_publish,
                public.nf_replies,public.nf_download TO {role}""").format(role=sql.Identifier(f.role)))
    connection.close()
    f.env.update(DJANGO_SETTINGS_MODULE="config.c04b_note_files_lab_settings")
    return f


def history(db):
    state, tasks, events = frozen(db)
    names = ("progress_reports_syntheticownernotereceipt", "c04_received",
             "progress_reports_syntheticfixtureimage", "progress_reports_syntheticownerattachment",
             "progress_reports_syntheticownerreplacementimage")
    return (tasks, events, db.execute("SELECT xmin::text,* FROM cf.disclosure ORDER BY published_at").fetchall(),
            {n: state[n] for n in names})


def action(f, db, i, op, attach=True):
    page = getattr(f, ROLES[op])
    note = f.notes[i]
    page.goto(f.pub if op == "assign" else f.staff+DRAFTS)
    if op == "assign":
        expect(page.locator(f'[data-owner-receipt="{note}"]')).to_contain_text(NOTES[i])
    page.click(f'a.followup[data-note="{note}"]')
    expect(page.locator("#note-id")).to_have_text(note)
    expect(page.locator("#note-text")).to_have_text(NOTES[i])
    expect(page.locator("#responsible")).to_have_text(f.users["author"].username)
    if op in ("reply", "change"):
        fields(page, body=REPLIES[i] if op == "reply" else CHANGE)
    if op == "publish":
        expect(page.locator("[data-action=reply]")).to_contain_text(REPLIES[i])
        page.select_option("[name=body]", label=SAFE[i])
        expect(page.locator("[name=image] option")).to_have_count(1 if i else 2)
        if i == 0:
            if attach:
                page.select_option("[name=image]", value=f.image)
        else:
            assert post(page, page.url, payload(page, "#publish") | {"image": f.image}) == 404
    data = payload(page, "#"+op)
    page.click("#"+op+" button")
    expect(page.locator(f'article[data-action="{op}"]')).to_have_count(1)
    saved = history(db)
    assert post(page, page.url, data) == 302 and history(db) == saved
    if op == "publish":
        assert post(page, page.url, data | {"body": SAFE[1-i]}) == 409
        assert post(page, page.url, data | {"reply": str(uuid4())}) == 404
        assert history(db) == saved
    return page.url, data


def detail(page, url, notes, visible=()):
    response = page.goto(url)
    assert response.status == 200 and "no-store" in response.headers["cache-control"]
    expect(page.locator("[data-receipt]")).to_have_count(len(visible))
    for i in visible:
        section = page.locator(f'[data-receipt="{notes[i]}"]')
        expect(section.locator(".excerpt")).to_have_text(SAFE[i])
        expect(section.locator("a.private-file")).to_have_count(int(i == 0))
    assert all(x not in page.content() for x in (*REPLIES, *NOTES, CHANGE, "syn-manager", "syn-author"))


def denied(page, url):
    r = page.request.get(url)
    assert r.status == 404 and r.headers["content-type"].startswith("text/plain"), (url, r.status)
    assert "no-store" in r.headers["cache-control"] and not r.body().startswith(b"\x89PNG")


def withdraw(f, db, projection):
    page = f.withdraw
    page.goto(f.staff+DRAFTS+"owner-release/"+projection+"/withdraw/")
    fields(page, reason="انتهاء عرض العينة")
    start(page, payload(page))
    assert page.evaluate("window.outcome") == [200, False]
    assert db.execute("SELECT projection_id::text FROM progress_reports_syntheticownerwithdrawal").fetchall() == [
        (projection,)]


def journey(f, db, label):
    baseline = snapshot(db)
    for duty in ("author", "reviewer", "manager", "publisher", "withdraw"):
        page = signin(f.browser, f.staff, f.users[duty].username, f.pw)
        page.set_default_timeout(6500)
        setattr(f, duty, page)
    owner, peer, outside = [owner_login(f, k) for k in ("owner", "peer", "outside")]
    a = create(f, "A1")
    p, _, _ = release(f, a, "A1")
    f.pub = f.staff+DRAFTS+"publication-record/"+a+"/"
    url = f.owner+"/reports/"+p+"/"
    f.notes = []
    for text in NOTES:
        detail(owner, url, f.notes)
        fields(owner, note=text)
        data = payload(owner, "#note-form")
        owner.click("#note-form button")
        f.notes.append(owner.locator("#receipt-id").inner_text())
        saved = history(db)
        assert post(owner, url+"note/", data) == 200 and history(db) == saved
    assert len(set(f.notes)) == 3
    detail(owner, url, f.notes)
    assert not db.execute("SELECT FROM c04_received").fetchall()
    owner.click("#receipt button")
    expect(owner.locator("#received")).to_be_visible()
    download = url+"notes/"+f.notes[0]+"/files/"+f.image+"/"
    for i in (1, 0, 2):
        for op in ("assign", "reply", "close"):
            action(f, db, i, op)
    detail(owner, url, f.notes)
    denied(owner, download)
    _, second = action(f, db, 1, "publish")
    detail(owner, url, f.notes, (1,))
    denied(owner, download)
    follow, published = action(f, db, 0, "publish", attach=label != "no-image")
    assert post(f.manager, follow, published | {"reply": second["reply"]}) == 404
    if label == "no-image":
        owner.goto(url)
        expect(owner.locator(".excerpt")).to_have_count(2)
        expect(owner.locator(".private-file")).to_have_count(0)
        denied(owner, download)
        assert post(f.manager, follow, published | {"image": f.image}) == 409
        assert db.execute("SELECT count(*), count(image) FROM cf.disclosure").fetchone() == (2, 0)
        assert snapshot(db) == baseline
        print("PASS explicitly omitted eligible PNG unavailable, replay cannot attach")
        return
    before = history(db)
    detail(owner, url, f.notes, (1, 0))
    assert owner.locator(".private-file").evaluate("a=>a.href") == download
    data = owner.request.get(download)
    assert data.status == 200 and data.headers["content-type"] == "image/png"
    assert "no-store" in data.headers["cache-control"]
    digest = sha256(data.body()).hexdigest()
    assert digest == f.digest
    detail(peer, url, f.notes)
    denied(peer, download)
    denied(outside, download)
    for note in f.notes[1:]:
        denied(owner, download.replace(f.notes[0], note))
    denied(owner, download.replace(f.image, str(uuid4())))
    assert owner.request.get(url+"images/"+f.image+"/").status == 404
    assert history(db) == before
    verify(db, f, p, digest)
    print("PASS three original receipts, reverse-order replies, third internal only, private PNG HTTP + DB", digest)
    with db.transaction():
        db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=false WHERE owner_id=%s",
                   [f.users["owner"].pk])
        owner.evaluate("u=>{window.waiting=fetch(u).then(r=>r.status)}", download)
        blocked(db, f.role, db.info.backend_pid)
    assert owner.evaluate("window.waiting") == 404
    denied(owner, download)
    denied(owner, url)
    db.execute("UPDATE progress_reports_syntheticownerprojectgrant SET active=true WHERE owner_id=%s",
               [f.users["owner"].pk])
    assert history(db) == before
    detail(owner, url, f.notes, (0, 1))
    print("PASS blocked byte request rechecked actual grant after wait, immutable history")
    if label == "withdraw":
        withdraw(f, db, p)
        denied(owner, download)
        denied(owner, url)
        assert history(db) == before
        print("PASS direct withdrawal of A1 blocks previously valid private URL")
    else:
        action(f, db, 0, "change")
        child = create(f, "A2", a)
        saved = history(db)
        new = replace(f, db, follow, p, published)
        new_url = f.owner+"/reports/"+new+"/"
        denied(owner, url)
        denied(owner, download)
        denied(owner, download.replace(p, new))
        detail(owner, new_url, f.notes)
        expect(owner.locator("#received")).to_have_count(0)
        assert f.image not in owner.content() and all(n not in owner.content() for n in f.notes)
        verify_change(db, f, a, p, child, new)
        assert history(db) == saved
        withdraw(f, db, new)
        denied(owner, new_url)
        denied(owner, url)
        denied(owner, download)
        assert history(db) == saved
        f.publisher.goto(follow)
        expect(f.publisher.locator("[data-action=reply]")).to_contain_text(REPLIES[0])
        expect(f.publisher.locator("[data-action=publish]")).to_contain_text(SAFE[0])
        print("PASS linked change A1 -> A2 separate review, approval, seal and release, no inheritance or revival")
    assert snapshot(db) == baseline
    verify(db, f, p, digest)
    print("PASS", label, "historical links retained, unrelated domains unchanged")


def verify(db, f, p, digest):
    rows = db.execute("""SELECT d.note::text,d.excerpt,e.body,d.image::text,d.digest,i.payload,d.reply
        FROM cf.disclosure d JOIN cf.followup t ON t.note=d.note AND t.owner_id=d.owner_id
        JOIN progress_reports_syntheticownernotereceipt n ON n.id=d.note AND n.owner_id=d.owner_id
        JOIN cf.event e ON e.id=d.reply AND e.note=n.id AND e.action='reply'
        JOIN cf.event c ON c.note=n.id AND c.action='close' AND c.at_time>=e.at_time
        JOIN cf.event a ON a.note=n.id AND a.action='assign' AND a.at_time<=e.at_time
        LEFT JOIN progress_reports_syntheticfixtureimage i ON i.id=d.image AND i.project_id=d.project
        WHERE d.projection=n.projection_id AND d.series=%s AND d.projection=%s AND d.project=%s
          AND d.owner_id=%s AND d.manager=%s AND d.published_at>=c.at_time AND e.actor=%s
          AND t.responsible=%s ORDER BY d.published_at""",
        [p, p, f.project, f.users["owner"].pk, f.users["manager"].pk,
         f.users["author"].pk, f.assignments["A"]]).fetchall()
    assert len(rows) == 2 and rows[0][-1] != rows[1][-1]
    assert rows[0][:-1] == (f.notes[1], SAFE[1], REPLIES[1], None, None, None)
    assert rows[1][:5] == (f.notes[0], SAFE[0], REPLIES[0], f.image, digest)
    assert sha256(rows[1][5]).hexdigest() == digest
    assert db.execute("SELECT note::text,body FROM cf.event WHERE action='reply' ORDER BY at_time").fetchall() == [
        (f.notes[i], REPLIES[i]) for i in (1, 0, 2)]
    assert db.execute("SELECT count(*) FROM cf.disclosure").fetchone() == (2,)
    assert db.execute("SELECT count(*) FROM progress_reports_syntheticownernotereceipt").fetchone() == (3,)
    assert db.execute("SELECT projection_id::text FROM c04_received").fetchall() == [(p,)]
    assert not db.execute("SELECT FROM progress_reports_syntheticownerattachment").fetchall()
    assert not db.execute("SELECT FROM progress_reports_syntheticownerreplacementimage").fetchall()


def verify_change(db, f, a, p, child, new):
    assert db.execute("""SELECT c.note::text,c.draft::text,c.projection::text,c.owner_id,c.project,c.responsible,
        d.assignment_id,rel.replacement_id::text,rv.reason FROM cf.followup c
        JOIN cf.event e ON e.note=c.note AND e.action='change'
        JOIN progress_reports_syntheticreviewevent rv ON rv.id=e.change_id AND rv.draft_id=c.draft
            AND rv.kind='CHANGES_REQUESTED' AND rv.actor_id=e.actor
        JOIN progress_reports_syntheticdraftreplacement rel ON rel.requested_change_id=rv.id
        JOIN progress_reports_syntheticdraft d ON d.id=rel.replacement_id""").fetchall()==[
            (f.notes[0],a,p,f.users["owner"].pk,f.project,f.assignments["A"],f.assignments["A"],child,CHANGE)]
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
    f = setup()
    with runtime_connection(f.db,f.db["USER"],f.db["PASSWORD"]) as db, sync_playwright() as pw:
        db.autocommit = True
        f.browser = pw.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
            args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"])
        print("Chromium",f.browser.version)
        with staging(f.env) as (f.staff,f.owner):
            journey(f, db, sys.argv[1])
        f.browser.close()


if __name__ == "__main__":
    run()

"""One-way, point-in-time handoff between two disposable PG18 clusters."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import time
from uuid import uuid4

import django
from django.db import connection, transaction
from playwright.sync_api import expect, sync_playwright
from psycopg import sql, errors

from tests import c03c_technical_two_item_browser as technical
from tests import c04a_owner_two_origins_browser as reports
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import DRAFTS, STAFF, OWNER, staging

PERIOD = ["2026-01-10", "2026-01-15"]  # #175 report window, never an inferred execution date.
ROOT = Path(sys.argv[2]) if __name__ == "__main__" else None


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return sha256(value).hexdigest()


def observe(db, c):
    assert db.execute("""SELECT o.project::text,o.id::text,o.contract::text,o.digest,v.draft::text,v.id::text,
        v.number,v.source,e.id::text,extract(epoch FROM e.at_time)::float8 FROM tw.work_order o
        JOIN tw.revision v ON v.origin=o.id JOIN tw.step e ON e.revision=v.id AND e.action='decide'
        WHERE NOT EXISTS(SELECT FROM tw.rights WHERE duty='reviewer' AND active)""").fetchall() == [
            tuple(c[k] for k in ("project","origin","contract","order_digest","draft","revision",
                                 "number","source","decision","decided"))]
    assert db.execute("""SELECT l.id::text,l.item::text,l.unit,m.id::text,h.id::text,trim_scale(m.quantity)::text,
        extract(epoch FROM m.recorded)::float8,extract(epoch FROM h.verified)::float8,m.reference,tw.hash(x.row_data)
        FROM tw.part a JOIN tw.line l ON a.line=l.id JOIN tw.measure m ON m.id=a.measurement
        JOIN tw.verification h ON h.id=a.verification AND h.measurement=m.id
        JOIN tw.evidence x ON x.revision=a.revision AND x.position=l.position
        WHERE a.revision=%s ORDER BY l.position""", [c["revision"]]).fetchall() == [
            tuple(row[k] for k in ("id","item","unit","measurement","verification","quantity",
                                   "recorded","verified","reference","digest")) for row in c["lines"]]


def verified(raw, signature, pin, run, now):
    public = ROOT/"verify.pem"
    if not raw or not signature or digest(public.read_bytes()) != pin:
        raise ValueError("missing or wrong trust anchor")
    # Only the public verifier is available here. Ed25519 uses a seekable input.
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as scratch:
        message, proof = Path(scratch)/"input", Path(scratch)/"signature"
        message.write_bytes(raw)
        proof.write_bytes(signature)
        if subprocess.run(["openssl","pkeyutl","-verify","-rawin","-pubin","-inkey",public,
                           "-in",message,"-sigfile",proof], capture_output=True).returncode:
            raise ValueError("bad signature")
    c = json.loads(raw)
    if (c["round"] != run or c["period"] != PERIOD or c["number"] != 2 or c["status"] != "decide"
            or not c["decided"] <= c["issued"] <= now < c["expires"] <= c["issued"]+1800
            or c["project_key"] != "DEMO-A" or len(c["lines"]) != 2):
        raise ValueError("wrong scope or time")
    for row, key, unit in zip(c["lines"], "AB", ("m²", "م ط"), strict=True):
        if (row["key"] != key or row["unit"] != unit or not row["verification"]
                or not row["recorded"] <= row["verified"] <= c["decided"]):
            raise ValueError("unverified measurement")
    return c


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("invalid evidence accepted")


def export(f, db, run):
    password = os.urandom(24).hex()
    before = technical.state(db)
    with db.transaction():
        db.execute(sql.SQL("CREATE ROLE r2_reader LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(password)))
        db.execute(Path("tests/fixtures/c04a_source_evidence_source_lab.sql").read_text())
    with runtime_connection(f.db, "r2_reader", password) as reader:
        reader.read_only = True
        assert reader.execute("""SELECT current_user, current_setting('transaction_read_only'),
            has_schema_privilege('tw','USAGE'),pg_get_userbyid(datdba)=current_user
            FROM pg_database WHERE datname=current_database()""").fetchone() == ("r2_reader","on",False,False)
        c = reader.execute("SELECT public.export_r2()").fetchone()[0]
    observe(db, c)
    assert all(c[k] == f.scope[k] for k in ("project","database","oid","nonce"))
    assert [(x["item"], x["unit"]) for x in c["lines"]] == [(i["item"], i["unit"]) for i in f.scope["items"]]
    for row, key in zip(c["lines"], "AB", strict=True):
        row["key"] = key
    c["cluster"] = db.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    issued = time()
    c.update(round=run, period=PERIOD, project_key="DEMO-A", issued=issued, expires=issued+1800, status="decide")
    keyfile = ROOT/"private.pem"
    public = ROOT/"verify.pem"
    pin = sys.argv[4]
    assert digest(public.read_bytes()) == pin

    def sign(value):
        message = ROOT/"certificate"
        message.write_bytes(encoded(value))
        return subprocess.check_output(["openssl","pkeyutl","-sign","-rawin","-inkey",keyfile,"-in",message])

    for bad in (c | {"number":1}, c | {"period":PERIOD[::-1]}, c | {"project_key":"DEMO-B"}):
        rejected(verified, encoded(bad), sign(bad), pin, run, time())
    sig = sign(c)
    keyfile.unlink()
    (ROOT/"signature").write_bytes(sig)
    assert verified(encoded(c), sig, pin, run, time()) == c
    print("PASS signed R1 and wrong project/period refused, R2 verified")
    assert technical.state(db) == before
    observe(db, c)
    print("PASS source read-only after decide, revoked reviewer, unchanged independent observer",
          c["origin"], c["revision"], c["decision"], digest(encoded(c)), flush=True)


def source(run):
    f = technical.setup()
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        f.browser = browser(driver)
        with staging(f.lab) as (f.origin, f.owner):
            f.project = f.origin+"/employees/projects/"+f.scope["project"]+"/technical-drafts/"
            technical.journey(f, db)
            export(f, db, run)
        f.browser.close()


def browser(driver):
    return driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
        args=[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"])


def match_target(cur, scope, row, assignment, author):
    cur.execute("""SELECT 1 FROM pg_database d JOIN c04_scope a ON a.binding=%s::jsonb
        JOIN progress_reports_syntheticassignment g ON g.project_id=a.project
        JOIN projects_project p ON p.id=g.project_id JOIN projects_worknode w ON w.id=g.item_id AND w.project_id=p.id
        WHERE d.datname=current_database() AND d.oid=%s AND p.code='DEMO-A' AND p.status='ACTIVE'
        AND g.id=%s AND g.active AND g.employee_id=%s AND w.code=%s AND w.status='ACTIVE' AND w.node_type='ITEM'
        AND (w.unit='' OR w.unit=%s)""",
        [json.dumps(scope), scope["oid"], assignment, author, "SYN-REPORT-"+row["key"], row["unit"]])
    if cur.fetchone() != (1,):
        raise ValueError("assignment, work item or database mismatch")


def prepare_target(f, c, raw, sig, pin, run):
    # Trusted fixture provisioner matches real target keys only after #175 setup.
    from django.core import signing
    scope = signing.loads(f.env["C04_SCOPE"], key=f.env["DJANGO_SECRET_KEY"], salt="c04-lab")
    assert scope["project"] == str(f.project) and scope["name"] != c["database"]
    # Both clusters load the same DEMO-A primary key. Identify the cluster independently.
    with connection.cursor() as cur:
        cur.execute("SELECT system_identifier::text FROM pg_control_system()")
        assert cur.fetchone()[0] != c["cluster"]
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(Path("tests/fixtures/c04a_source_evidence_target_lab.sql").read_text())
        cur.execute(sql.SQL("""REVOKE EXECUTE ON FUNCTION public.progress_save_draft,
            public.progress_save_replacement FROM {role};
            GRANT EXECUTE ON FUNCTION public.ev_save,public.ev_bound,public.ev_info TO {role}""").format(
                role=sql.Identifier(f.role)))
    with runtime_connection(f.db, f.role, f.secret) as web:
        web.autocommit = True
        assert not web.execute("SELECT public.ev_bound(%s)", [digest(raw)]).fetchone()[0]
        expect_denied(web, "SELECT public.ev_save(%s,%s,%s,%s,'x','y',NULL,%s)",
                      [f.users["author"].pk, f.assignments["A"], *PERIOD, digest(raw)])
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("""SELECT d.oid, s.binding=%s::jsonb FROM pg_database d JOIN c04_scope s
            ON s.project=%s WHERE d.datname=current_database() AND d.datname=%s""",
            [json.dumps(scope), f.project, scope["name"]])
        assert cur.fetchone() == (scope["oid"], True)
        assert verified(raw, sig, pin, run, time()) == c
        cur.execute("""INSERT INTO ev.anchor(target,raw,signature,key_hash,fingerprint,round_key)
            VALUES(%s,%s,%s,%s,%s,%s)""", [json.dumps(scope),raw,sig,pin,digest(raw),run])
        author = f.users["author"].pk
        for wrong in (scope | {"oid": 0}, scope | {"project": str(uuid4())}):
            rejected(match_target, cur, wrong, c["lines"][0], f.assignments["A"], author)
        rejected(match_target, cur, scope, c["lines"][0], f.assignments["B"], author)
        print("PASS wrong target OID, project and swapped real assignment refused")
        for row in c["lines"]:
            key = row["key"]
            match_target(cur, scope, row, f.assignments[key], author)
            cur.execute("""INSERT INTO ev.mapping(assignment,project,item,logical,line_id,author)
                SELECT g.id,p.id,w.id,%s,%s,g.employee_id FROM progress_reports_syntheticassignment g
                JOIN projects_project p ON p.id=g.project_id JOIN projects_worknode w ON w.id=g.item_id
                    AND w.project_id=p.id WHERE p.id=%s AND p.code=%s AND w.code=%s AND g.id=%s
                    AND g.employee_id=%s AND g.active AND w.status='ACTIVE' AND w.node_type='ITEM'""",
                [key,row["id"],f.project,c["project_key"],"SYN-REPORT-"+key,f.assignments[key],f.users["author"].pk])
            assert cur.rowcount == 1
    connection.close()
    f.env.update(DJANGO_SETTINGS_MODULE="config.c04a_source_evidence_lab_settings", R2_HASH=digest(raw))
    print("PASS distinct target", scope["name"], scope["oid"], "anchored after setup", f.project)


def expect_denied(web, query, values):
    try:
        web.execute(query, values)
    except errors.InsufficientPrivilege:
        return
    raise AssertionError("unbound action succeeded")


def guard_probes(f, db):
    # Real lifecycle functions, rollback-only. Deny the binding, never modify the
    # certificate, the link, the assignments, the report or an existing guard.
    author, reviewer, manager, publisher = (f.users[k].pk for k in ("author","reviewer","manager","publisher"))
    scope = f.assignments["A"]
    with runtime_connection(f.db,f.role,f.secret) as web, web.transaction(force_rollback=True):
        draft = web.execute("SELECT ev_save(%s,%s,%s,%s,'عينة','مراجعة',NULL,%s)",
                            [author,scope,*PERIOD,f.env["R2_HASH"]]).fetchone()[0]
        web.execute("SELECT progress_review_write(%s,%s,'SUBMITTED','')",[author,draft])
        for query, args in [
                ("SELECT progress_complete_technical_review(%s,%s)", [reviewer,draft]),
                ("SELECT progress_record_internal_approval(%s,%s)", [manager,draft]),
                ("SELECT progress_register_publication(%s,%s)", [publisher,draft]),
                ("SELECT c04_release(%s,%s,'تقرير A1','نص آمن A1')", [publisher,draft])]:
            db.execute("INSERT INTO ev.hold VALUES(%s)",[scope])
            try:
                with web.transaction(force_rollback=True):
                    expect_denied(web,query,args)
            finally:
                db.execute("DELETE FROM ev.hold WHERE assignment=%s",[scope])
            assert web.execute(query,args).fetchone()[0]
    assert not db.execute("SELECT FROM ev.link").fetchall()
    assert not db.execute("SELECT FROM progress_reports_syntheticdraft").fetchall()
    print("PASS binding unavailable blocks technical review, approval, seal, release. Controls rolled back")


def negatives(f, browser_instance):
    author = f.users["author"].pk
    scope = f.assignments["A"]
    with runtime_connection(f.db, f.role, f.secret) as web:
        web.autocommit = True
        expect_denied(web, "SELECT progress_save_draft(%s,%s,%s,%s,'x','y')", [author,scope,*PERIOD])
        expect_denied(web, "SELECT progress_save_replacement(%s,%s,'x','y')", [author,uuid4()])
        for bad in (None, "", "0"*64):
            expect_denied(web, "SELECT ev_save(%s,%s,%s,%s,'x','y',NULL,%s)", [author,scope,*PERIOD,bad])
        expect_denied(web, "SELECT ev_save(%s,%s,%s,%s,'x','y',NULL,%s)",
                      [author,scope,*PERIOD[::-1],f.env["R2_HASH"]])
        expect_denied(web, "SELECT ev_save(%s,%s,%s,%s,'x','y',NULL,%s)",
                      [author,-1,*PERIOD,f.env["R2_HASH"]])
    page = reports.signin(browser_instance, f.staff, f.users["author"].username, f.pw)
    url = f.staff+DRAFTS+"new/"
    page.goto(url)
    form = reports.payload(page) | dict(assignment=str(scope),first_date=PERIOD[0],last_date=PERIOD[1],
                                       title="تقرير داخلي", note="عينة")
    assert reports.post(page,url,{k:v for k,v in form.items() if k!="evidence"}) == 404
    assert reports.post(page,url,form | {"first_date":"2026-01-09"}) == 404
    assert reports.post(page,url,form | {"evidence":"0"*64}) == 404
    print("PASS missing binding, stale digest, wrong item/window and both legacy saves denied")


def observe_target(f, db, c, raw):
    links = db.execute("""SELECT d.id::text,l.parent::text,m.logical,l.line_id::text,l.fingerprint,
        d.xmin=l.xmin,d.created_at<=l.bound_at AND l.bound_at<=t.completed_at AND t.completed_at<=a.approved_at
          AND a.approved_at<=s.recorded_at AND s.recorded_at<=p.released_at,
        p.id::text,p.safe_title,p.safe_summary,d.assignment_id,m.item,d.title,d.note
        FROM ev.link l JOIN ev.mapping m ON m.assignment=l.assignment AND m.line_id=l.line_id
        JOIN progress_reports_syntheticdraft d ON d.id=l.draft AND d.assignment_id=m.assignment
        JOIN progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
        JOIN progress_reports_syntheticinternalapproval a ON a.review_id=t.id
        JOIN progress_reports_syntheticpublicationrecord s ON s.approval_id=a.id
        JOIN progress_reports_syntheticownertextprojection p ON p.publication_record_id=s.id
        JOIN progress_reports_syntheticassignment g ON g.id=m.assignment AND g.item_id=m.item AND g.project_id=m.project
        WHERE p.fixture_project_id=m.project AND m.project=%s ORDER BY d.created_at""", [f.project]).fetchall()
    assert len(links) == 3 and [x[2] for x in links] == ["A","B","A"]
    assert [x[1] for x in links] == [None,None,links[0][0]]
    assert db.execute("SELECT raw FROM ev.anchor").fetchone()[0] == raw
    frozen = db.execute("SELECT xmin::text,* FROM ev.link ORDER BY draft").fetchall()
    for record, label in zip(links, ("A1","B1","A2"), strict=True):
        draft,parent,key,line,fp,same,ordered,projection,title,summary,assignment,item,internal,note = record
        src = c["lines"][0 if key=="A" else 1]
        assert line == src["id"] and fp == digest(raw) and same and ordered
        assert assignment == f.assignments[key] and str(item) != src["item"]
        assert (title,summary) == ("تقرير "+label,"نص آمن "+label)
        f.author.goto(f.staff+DRAFTS+draft+"/")
        expect(f.author.locator("#quantity")).to_have_text(src["quantity"])
        expect(f.author.locator("#unit")).to_have_text(src["unit"])
        expect(f.author.locator("#evidence")).to_contain_text(src["digest"])
        print("PASS atomic R2 link",label,draft,line,src["quantity"],src["unit"],projection)
        with runtime_connection(f.db,f.role,f.secret) as web:
            values = [f.users["author"].pk,assignment,*PERIOD,internal,note,parent,fp]
            assert web.execute("SELECT ev_save(%s,%s,%s,%s,%s,%s,%s,%s)::text",values).fetchone() == (draft,)
    assert frozen == db.execute("SELECT xmin::text,* FROM ev.link ORDER BY draft").fetchall()
    owner = reports.owner_login(f,"owner")
    owner.get_by_role("link",name="تقرير B1").click()
    assert all(x not in owner.content() for x in [c["revision"],c["decision"],digest(raw),*[
        value for row in c["lines"] for value in (row["id"],row["digest"],row["reference"],row["measurement"])]])
    print("PASS stable linked A1/B1/A2 replay and current B1 owner text only")


def target(run, pin):
    assert not (ROOT/"private.pem").exists()
    raw, sig = (ROOT/"certificate").read_bytes(), (ROOT/"signature").read_bytes()
    c = verified(raw, sig, pin, run, time())
    for bad in ((b"",sig,pin,run,time()),(raw+b" ",sig,pin,run,time()),(raw,sig,"",run,time()),
                (raw,sig,pin,"stale",time()),(raw,sig,pin,run,c["expires"])):
        rejected(verified,*bad)
    print("PASS signature, pinned key, nonce, expiry, missing and altered evidence fail closed")
    f = reports.setup()
    prepare_target(f, c, raw, sig, pin, run)
    with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db, sync_playwright() as driver:
        db.autocommit = True
        guard_probes(f, db)
        f.browser = browser(driver)
        print("Chromium", f.browser.version)
        with staging(f.env) as (f.staff,f.owner):
            negatives(f, f.browser)
            assert not db.execute("SELECT FROM progress_reports_syntheticdraft").fetchall()
            reports.journey(f, db)
            observe_target(f, db, c, raw)
        f.browser.close()


if __name__ == "__main__":
    if not __debug__ or sys.argv[1] not in ("source","target"):
        raise SystemExit("Assertions and isolated launcher required")
    django.setup()
    if sys.argv[1] == "source":
        source(sys.argv[3])
    else:
        target(sys.argv[3], sys.argv[4])

"""Ordinary staff navigation to the #151 reader. Disposable PG18 only."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import django
from django.core import signing
from playwright.sync_api import expect, sync_playwright
from psycopg import errors, sql

from tests import c01_durable_source_invoice_browser as reader
from tests import c01b_formal_order_inspection_browser as fo
from tests.invoice_pilot_browser_acceptance import runtime_connection
from tests.staging_progress_browser import staging


def setup(f):
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from apps.projects.models import Party, Project, WorkNode
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    f.db = settings.DATABASES["default"]
    assert re.fullmatch("erp_durable_[a-f0-9]{12}", f.db["NAME"]) and f.db["HOST"] == "127.0.0.1"
    with connection.cursor() as cur:
        cur.execute("""SELECT oid,current_database(),pg_get_userbyid(datdba),host(inet_server_addr()),
            inet_server_port(),current_setting('server_version_num')::int,
            (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database WHERE datname=current_database()""")
        oid, name, owner, host, port, version, tables = cur.fetchone()
        assert (name,owner,host,port,version//10000,tables) == (f.db["NAME"],f.db["USER"],"127.0.0.1",5432,18,0)
        print("Fresh PostgreSQL",version,name,oid)
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    call_command("loaddata","s1_03_demo",verbosity=0)
    # The unchanged #151 installer requires a pre-existing receipt row. Use an
    # unrelated, entirely rejected row, no task, no authority, in DEMO-B only.
    base = PurchasingMatchTests()
    base.project = Project.objects.get(code="DEMO-B")
    base.vendor = Party.objects.create(code="BASE-11",name="Unrelated",identity_kind="EXTERNAL")
    base.receipt(base.purchase(quantity=1), 0, rejected=1)
    project = Project.objects.get(code="DEMO-A")
    f.project = str(project.pk)
    f.base = f"/employees/projects/{f.project}/"
    f.node = WorkNode.objects.get(project=project, code="A-ITEM").pk
    f.vendors = [str(Party.objects.create(code="P11-"+i, name="Supplier "+i,
                                          identity_kind="EXTERNAL").pk) for i in ("A","B")]
    f.password = token_hex(24)
    f.people = {}
    for name in ("submit","approve","issue","buy","receive","inspect","accountant","outsider"):
        actor = base.employee("lab11-"+name,project,"MANAGER" if name in ("approve","issue") else "VIEWER")
        actor.set_password(f.password)
        actor.save(update_fields=["password"])
        f.people[name] = actor
    connection.close()
    f.scope = dict(database=f.db["NAME"],oid=oid,role="d_web",nonce=str(uuid4()))
    f.samples = {}  # reuse #151's guarded install only, never its transactions


def install(f, db):
    assert not db.execute("SELECT 1 FROM purchasing_purchaseevidence WHERE project_id=%s",[f.project]).fetchall()
    reader.commission(f,db)
    f.binding = f.scope | dict(role="p11_web", project=f.project)
    password = token_hex(24)
    f.cases = {}
    with db.transaction():
        db.execute(sql.SQL("CREATE ROLE p11_web LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(password)))
        db.execute(Path("tests/fixtures/c01_ordinary_procurement_lab.sql").read_text())
        for code in ("FORMAL","DIRECT","EXPIRED","HELD"):
            key = f.cases[code] = str(uuid4())
            formal = code == "FORMAL"
            db.execute("INSERT INTO p11.scope VALUES (%s,%s,%s,%s,%s,%s,%s,'EA','EGP',%s,%s)",
                       [key,f.project,f.node,"FORMAL" if formal else "DIRECT",f.vendors[0],
                        f.vendors[1] if formal else None,code,formal,json.dumps(f.binding)])
            for right in ("submit","receive","inspect","source_read","original",
                          *(("approve",) if formal else ("issue","buy"))):
                actor = f.people["accountant" if right in ("source_read","original") else right]
                db.execute("INSERT INTO p11.assignment(scope,actor,action) VALUES(%s,%s,%s)",[key,actor.pk,right])
    f.env.update(ERP_PROCUREMENT_LAB="1", ERP_PROCUREMENT_PASSWORD=password,
                 ERP_PROCUREMENT_SCOPE=signing.dumps(f.binding,salt="procurement.v1"))
    for role, secret in [("d_web", f.env["POSTGRES_PASSWORD"]),("p11_web",password)]:
        with runtime_connection(f.db,role,secret) as conn:
            assert conn.execute("""SELECT current_user,has_schema_privilege('p11','usage'),
                has_schema_privilege('d','usage'),has_function_privilege('purch_match_invoice(uuid,integer)','EXECUTE'),
                has_database_privilege(current_database(),'CREATE,TEMP')""").fetchone()==(
                    role,role=="p11_web",role=="d_web",False,False)
            assert not conn.execute("""SELECT relname FROM pg_class WHERE relkind='r'
                AND (relnamespace IN ('d'::regnamespace,'p11'::regnamespace)
                     OR relname ~ '^(purchasing_|projects_|access_control_|accounting_|inventory_|treasury_|costing_)')
                AND (has_any_column_privilege(oid,'INSERT,UPDATE') OR has_table_privilege(oid,'DELETE,TRUNCATE'))""").fetchall()
            if role=="p11_web":
                for diff in ({"nonce":str(uuid4())},{"oid":0},{"project":str(uuid4())}):
                    assert conn.execute("SELECT p11.read(%s,%s)",[json.dumps(f.binding|diff),f.people["submit"].pk]).fetchone()==([],)
    assert db.execute("SELECT count(*) FROM p11.event").fetchone()==(0,)
    assert db.execute("SELECT count(*) FROM d.task").fetchone()==(0,)
    print("PASS empty project; disjoint d_web and p11_web, no direct business writes or match; wrong scope denied")


def home(f, who):
    page = fo.login(f,f.origin,f.people[who])
    page.locator(f'a[href="{f.base}"]').click()
    expect(page).to_have_url(f.origin+f.base)
    return page


def open_case(f, who, code):
    page = home(f,who)
    link = f'{f.base}procurement/{f.cases[code]}/'
    page.locator(f'a[href="{link}"]').click()
    expect(page).to_have_url(f.origin+link)
    return page


def fill(page, action, body=None, **fields):
    form = page.locator("#"+action)
    for field,value in fields.items():
        control = form.locator(f'[name="{field}"]')
        if field=="supplier":
            control.select_option(value)
        else:
            control.fill(value)
    if body:
        reader.attach(form,body)
    return form


def execute(page, action, body=None, **fields):
    form = fill(page,action,body,**fields)
    data = reader.form_data(form)
    count = page.locator("#history li").count()
    form.locator("button").click()
    expect(page.locator("#history li")).to_have_count(count+1)
    event = page.locator("#history li").last
    expect(event).to_have_attribute("data-action",action)
    if body:
        reader.read_file(page,event.locator("a"),body)
    return event.get_attribute("data-id"), data


def current(db, key):
    return db.execute("SELECT d.facts(%s)",[key]).fetchone()[0]


def verify_empty(db, key):
    assert db.execute("SELECT count(*) FROM d.task WHERE id=%s",[key]).fetchone()==(0,)


def denied(f, db, key, op, data, body=None):
    # Invoke the same writer with the named actor and current version even
    # when there is no form yet. No business table privileges on this login.
    version = db.execute("SELECT id FROM p11.event WHERE scope=%s ORDER BY seq DESC LIMIT 1",[key]).fetchone()[0]
    with runtime_connection(f.db,"p11_web",f.env["ERP_PROCUREMENT_PASSWORD"]) as writer:
        try:
            with writer.transaction():
                writer.execute("SELECT p11.act(%s,%s,%s,%s,%s,%s,%s,%s)",[
                    json.dumps(f.binding),f.people[op].pk,key,uuid4(),version,op,json.dumps(data),body])
        except errors.CheckViolation:
            return
        raise AssertionError("Premature action accepted: "+op)


def formal(f,db):
    key = f.cases["FORMAL"]
    staff = open_case(f,"submit","FORMAL")
    execute(staff,"submit",reference="REQ-1",quantity="100")
    manager = open_case(f,"approve","FORMAL")
    expect(manager.locator("#approve")).to_have_count(0)
    verify_empty(db,key)
    quotes = [reader.pdf(f,"Offer A 100 x 15 EGP"),reader.pdf(f,"Offer B 100 x 12 EGP")]
    for n,body in enumerate(quotes):
        execute(staff,"quote",body,reference="Q"+str(n),supplier=f.vendors[n],price=("15","12")[n])
        manager.reload()
        if n==0:
            expect(manager.locator("#approve")).to_have_count(0)
            denied(f,db,key,"approve",dict(reference="NO-COMPARISON",supplier=f.vendors[0]))
            verify_empty(db,key)
            print("PASS comparison enforced by writer, one offer cannot create order")
    old = reader.form_data(fill(manager,"approve",supplier=f.vendors[0],reference="OLD"))
    execute(manager,"return",reason="إعادة عرض المقارنة")
    assert fo.post(manager,manager.url,old)==409
    staff.reload()
    req,_ = execute(staff,"submit",reference="REQ-2",quantity="100")
    manager.reload()
    expect(manager.locator("#offers tbody tr")).to_have_count(0)
    assert fo.post(manager,manager.url,old)==409
    verify_empty(db,key)
    for n,price in enumerate(("15","12")):
        quotes[n] = reader.pdf(f,"REQ-2 Offer "+str(n)+" quantity 100 EA x "+price+" EGP")
        execute(staff,"quote",quotes[n],reference="NEW-Q"+str(n),supplier=f.vendors[n],price=price)
    manager.reload()
    for n,total in enumerate(("1500","1200")):
        row = manager.locator("#offers tbody tr").nth(n)
        expect(row).to_contain_text(total)
        reader.read_file(manager,row.locator("a"),quotes[n])
    decision,replay = execute(manager,"approve",supplier=f.vendors[1],reference="PO-11")
    order = current(db,key)
    assert order["record"]==req and order["authority"]==decision and order["supplier"]==f.vendors[1]
    assert order["rows"][0]["price"]=="12" and order["order_digest"]==sha256(quotes[1]).hexdigest()
    assert fo.post(manager,manager.url,replay)==302 and current(db,key)==order
    assert db.execute("""SELECT count(*) FROM d.authority a JOIN p11.event e ON e.id=a.id
                         WHERE e.actor=a.actor AND e.created_at=a.decided_at AND a.id=%s""",[decision]).fetchone()==(1,)
    print("PASS formal two fresh quotes 1500/1200; returned version denied; one approval on replay",decision,order["purchase"])
    return quotes[1]



def direct(f,db,code):
    key = f.cases[code]
    requester = open_case(f,"submit",code)
    execute(requester,"submit",reference="REQ-"+code,quantity="10",price="7")
    buyer = open_case(f,"buy",code)
    expect(buyer.locator("#buy")).to_have_count(0)
    verify_empty(db,key)
    issuer = open_case(f,"issue",code)
    permit = reader.pdf(f,"Written prior permit "+code+" Supplier A 10 EA x 7 EGP")
    body = reader.pdf(f,"Direct purchase "+code+" Supplier A 10 EA x 7 EGP")
    denied(f,db,key,"buy",dict(reference="EARLY",reason="urgent"),body)
    verify_empty(db,key)
    expires = datetime.now(timezone.utc)+timedelta(seconds=5 if code=="EXPIRED" else 1200)
    decision,_ = execute(issuer,"issue",permit,reference="PERMIT-"+code,expires=expires.isoformat())
    verify_empty(db,key)
    buyer.reload()
    reader.read_file(buyer,buyer.locator('[data-action="issue"] a'),permit)
    fields = dict(reference="BUY-"+code,reason="شراء تجريبي وفق الإذن")
    form = fill(buyer,"buy",body,**fields)
    if code=="EXPIRED":
        with db.transaction():
            db.execute("SELECT singleton FROM access_control_authorization_anchor FOR UPDATE")
            reader.pending(buyer,"#buy")
            fo.blocked(db,"p11_web",db.info.backend_pid)
            db.execute("SELECT pg_sleep(greatest(0,extract(epoch FROM %s-clock_timestamp()))+0.1)",[expires])
        assert buyer.evaluate("window.outcome")[0]==409
        verify_empty(db,key)
        print("PASS expired prior while waiting for lock; no purchase")
        return
    denied(f,db,key,"buy",fields | {"supplier":f.vendors[1]},body)
    assert fo.post(buyer,buyer.url,reader.form_data(form),permit)==409
    verify_empty(db,key)
    document,replay = execute(buyer,"buy",body,**fields)
    assert fo.post(buyer,buyer.url,replay,body)==302
    order = current(db,key)
    assert order["permit_id"]==decision==order["authority"] and order["record"]==document
    assert order["supplier"]==f.vendors[0] and order["route"]=="DIRECT"
    assert db.execute("""SELECT count(*) FROM d.permit p JOIN d.order_record o ON o.permit=p.id
        JOIN d.authority a ON a.submission=o.id JOIN p11.event i ON i.id=p.id
        JOIN p11.event b ON b.id=o.id AND b.previous=i.id WHERE p.task=%s AND p.body=i.body AND o.body=b.body
        AND p.issuer=a.actor AND i.actor=a.actor AND p.issuer<>o.actor AND i.created_at=p.issued_at
        AND a.decided_at=p.issued_at AND p.issued_at<o.recorded_at AND p.basis=o.basis""",[key]).fetchone()==(1,)
    assert db.execute("SELECT action FROM p11.event WHERE scope=%s ORDER BY seq",[key]).fetchall()==[
        ("submit",),("issue",),("buy",)]
    print("PASS direct prior, distinct actor and purchase file, no quote or PO",code,decision,document)
    return permit,body


def rollback(f,db,page,form,receipt):
    # Fail after the native rows have been inserted and just before attaching the original.
    db.execute("""CREATE SEQUENCE p11.fail_seen;
        CREATE FUNCTION p11.fail_test() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        BEGIN
          IF EXISTS(SELECT FROM public.purchasing_receiptline WHERE receipt_id=NEW.receipt)
          THEN PERFORM nextval('p11.fail_seen'); END IF;
          RAISE serialization_failure;
        END $$;
        REVOKE ALL ON FUNCTION p11.fail_test() FROM PUBLIC;
        CREATE TRIGGER fail_test BEFORE INSERT ON d.receipt_record
        FOR EACH ROW EXECUTE FUNCTION p11.fail_test()""")
    before = reader.snapshot(db)
    assert fo.post(page,page.url,reader.form_data(form))==409
    assert db.execute("SELECT is_called FROM p11.fail_seen").fetchone()==(True,)
    assert reader.snapshot(db)==before
    assert db.execute("SELECT count(*) FROM d.receipt_record WHERE receipt=%s",[receipt]).fetchone()==(0,)
    assert db.execute("SELECT count(*) FROM p11.event WHERE previous=%s",[receipt]).fetchone()==(0,)
    db.execute("DROP TRIGGER fail_test ON d.receipt_record; DROP FUNCTION p11.fail_test(); DROP SEQUENCE p11.fail_seen")
    print("PASS late rollback native receipt + row + inspection + file link; R0 still pending")


def inspect(f,db,code,n,received,accepted,rejected):
    key = f.cases[code]
    baseline = current(db,key)
    ref = f"REC-{code}-{n}"
    body = reader.pdf(f,ref+" received "+received+" EA")
    receiver = open_case(f,"receive",code)
    arrival,arrival_post = execute(receiver,"receive",body,reference=ref,received=received)
    assert current(db,key)==baseline
    assert not db.execute("SELECT 1 FROM purchasing_receiptevidence WHERE id=%s",[arrival]).fetchall()
    if code=="FORMAL":
        accountant_page = home(f,"accountant")
        panel = accountant_page.locator(f'[data-source="{key}"]')
        expect(panel).to_contain_text("غير متاح" if n==1 else "متاح 40")
        panel.locator("a").click()
        expect(accountant_page.locator(".receipt-pdf")).to_have_count(n-1)
        print("PASS arrival",n,"pending only, reader still sees",n-1,"approved receipts")
    page = open_case(f,"inspect",code)
    reader.read_file(page,page.locator("#inspect a"),body)
    fields = dict(accepted=accepted,rejected=rejected,reason="نتيجة فحص العينة")
    form = fill(page,"inspect",**fields)
    if code=="FORMAL" and n==1:
        with db.transaction():
            db.execute("UPDATE p11.assignment SET active=false WHERE scope=%s AND action='inspect'",[key])
            reader.pending(page,"#inspect")
            fo.blocked(db,"p11_web",db.info.backend_pid)
        assert page.evaluate("window.outcome")[0]==404
        assert current(db,key)==baseline
        db.execute("UPDATE p11.assignment SET active=true WHERE scope=%s AND action='inspect'",[key])
        print("PASS inspection right removed while waiting, no effect")
        rollback(f,db,page,form,arrival)
    inspection,replay = execute(page,"inspect",**fields)
    assert fo.post(page,page.url,replay)==302
    result = current(db,key)
    if code=="DIRECT":
        receiver.reload()
        expect(receiver.locator("#remaining")).to_have_text("3")
        expect(receiver.locator("#receive")).to_have_count(0)
        history = "SELECT id, xmin::text FROM p11.event WHERE scope=%s ORDER BY seq"
        saved = db.execute(history,[key]).fetchall()
        denied(f,db,key,"receive",dict(reference="REC-DIRECT-2",received="3"),
               reader.pdf(f,"REC-DIRECT-2 received 3 EA"))
        assert fo.post(receiver,receiver.url,arrival_post,body)==302
        # HTTP redirects. Check the actual UUID returned by the same writer too.
        request_key,previous = db.execute(
            "SELECT request_key, previous FROM p11.event WHERE id=%s",[arrival]).fetchone()
        with runtime_connection(f.db,"p11_web",f.env["ERP_PROCUREMENT_PASSWORD"]) as writer:
            restored = writer.execute("SELECT p11.act(%s,%s,%s,%s,%s,'receive',%s,%s)",[
                json.dumps(f.binding),f.people["receive"].pk,key,
                request_key,previous,json.dumps(dict(reference=ref,received=received)),body]).fetchone()[0]
        assert str(restored)==arrival
        assert db.execute(history,[key]).fetchall()==saved and current(db,key)==result
        print("PASS DIRECT 7/10; no form; second 3 denied; HTTP and writer replay unchanged R0",arrival)
    if accepted=="0":
        assert result==baseline and not result["eligible"]
        assert db.execute("SELECT data->>'reason' FROM p11.event WHERE id=%s",[inspection]).fetchone()==(fields["reason"],)
        print("PASS fully rejected inspection remains in writer only")
        return
    assert result["eligible"] and result["purchase"]==baseline["purchase"]
    row = result["rows"][0]
    doc = result["receipts"][-1]
    assert doc["receipt"]==arrival and doc["version"]==inspection and doc["number"]==1
    assert row["line"]==baseline["rows"][0]["line"]
    assert db.execute("""SELECT v.number,v.id::text FROM d.receipt_record r
        JOIN d.receipt_version v ON v.receipt=r.receipt
        JOIN p11.event e ON v.id=e.id AND v.actor=e.actor AND v.recorded_at=e.created_at
        JOIN purchasing_receiptline l ON l.receipt_id=r.receipt
        JOIN p11.event original ON original.id=r.receipt AND original.body=r.body AND original.digest=r.digest
        WHERE r.receipt=%s AND l.purchase_line_id=%s AND r.authority=%s ORDER BY v.number""",
        [arrival,row["line"],result["authority"]]).fetchall()==[(0,arrival),(1,inspection)]
    print("PASS same native line",row["line"],"R0",arrival,"R1",inspection,doc["digest"])
    return body


def accountant(f,db,code,files,expected):
    key = f.cases[code]
    page = home(f,"accountant")
    expect(page.locator("[data-route], .dur-invoice, .dur-draft")).to_have_count(0)
    panel = page.locator(f'[data-source="{key}"]')
    expect(panel).to_contain_text(expected)
    panel.locator("a").click()
    expect(page).to_have_url(f.origin+f.base+"evidence/"+key+"/source/")
    expect(page.locator("form")).to_have_count(0)
    expect(page.locator(".available")).to_have_text("90" if code=="FORMAL" else "7")
    links = page.locator("#permit-pdf,#order-pdf,.receipt-pdf")
    expect(links).to_have_count(len(files))
    paths = [reader.read_file(page,link,body) for link,body in zip(links.all(),files,strict=True)]
    for path in paths:
        assert page.request.get(f.owner+path).status==404
    before = current(db,key)
    expect(page.locator("#authority")).to_contain_text(before["authority"])
    for r in before["receipts"]:
        section = page.locator(f'section[data-receipt="{r["receipt"]}"]')
        expect(section).to_have_attribute("data-state","ACCEPTED")
        expect(section.locator(".receipt-pdf")).to_have_attribute("href", re.compile(r["version"]))
    db.execute("UPDATE d.assignment SET active=false WHERE task=%s AND action='original'",[key])
    for path in paths:
        assert page.request.get(f.origin+path).status==404
    assert page.request.get(page.url).status==404
    assert current(db,key)==before
    assert not home(f,"accountant").locator(f'[data-source="{key}"]').count()
    print("PASS fresh #151 accountant",code,expected,"same files; after withdrawal 404, history retained")


def gates(f):
    with staging(f.env|{"ERP_PROCUREMENT_LAB":"0"}) as (f.origin,f.owner):
        page = home(f,"submit")
        expect(page.locator("[data-route]")).to_have_count(0)
        assert page.request.get(f.origin+f.base+"procurement/"+f.cases["FORMAL"]+"/").status==404
    for diff in ({"ERP_PROCUREMENT_SCOPE":""},{"ERP_DURABLE_INVOICE":"0"},{"POSTGRES_USER":"p11_web"}):
        result = subprocess.run([sys.executable,"-c","import django; django.setup()"],
                                env=os.environ|f.env|diff,capture_output=True)
        assert result.returncode and b"ImproperlyConfigured" in result.stderr
    print("PASS disabled menu and routes, unsigned or mismatched profile closed")


def unaffected(db):
    allowed = {"public.purchasing_"+n for n in ("purchaseevidence","purchaseline","receiptevidence","receiptline")}
    return {k:v for k,v in reader.snapshot(db).items() if k not in allowed}


def journey(f,db):
    hidden = home(f,"outsider")
    expect(hidden.locator("[data-route],.dur-source")).to_have_count(0)
    order = formal(f,db)
    one = inspect(f,db,"FORMAL",1,"50","40","5")
    assert current(db,f.cases["FORMAL"])["rows"][0]["available"]=="40"
    two = inspect(f,db,"FORMAL",2,"50","50","0")
    accountant(f,db,"FORMAL",[order,one,two],"وارد 100 • لم يصل 0 • مقبول 90 • مرفوض 5 • تحت الفحص 5 • متاح 90")
    permit,purchase = direct(f,db,"DIRECT")
    doc = inspect(f,db,"DIRECT",1,"7","7","0")
    accountant(f,db,"DIRECT",[permit,purchase,doc],"وارد 7 • لم يصل 3 • مقبول 7 • مرفوض 0 • تحت الفحص 0 • متاح 7")
    direct(f,db,"EXPIRED")
    direct(f,db,"HELD")
    inspect(f,db,"HELD",1,"10","0","10")


def run():
    django.setup()
    with TemporaryDirectory() as folder:
        f = SimpleNamespace(private=Path(folder))
        setup(f)
        with runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as db:
            db.autocommit = True
            install(f,db)
            with sync_playwright() as driver:
                f.browser = driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],
                    args=[f"--host-resolver-rules=MAP {reader.STAFF} 127.0.0.1, MAP {reader.OWNER} 127.0.0.1", "--no-proxy-server"])
                print("Chromium",f.browser.version)
                before = unaffected(db)
                gates(f)
                with staging(f.env) as (f.origin, f.owner):
                    journey(f,db)
                assert before==unaffected(db)
                assert not db.execute("SELECT 1 FROM d.draft").fetchall()
                assert not list(f.private.rglob("*.tmp"))
                print("PASS unchanged",len(before),"tables; no invoice, allocation, FIN, stock or temporary files")
                f.browser.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    run()

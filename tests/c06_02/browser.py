"""Actual forms in mutually isolated staff contexts, with independent PG checks."""
import hashlib
import os
from decimal import Decimal
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from .check import command, counts, form, refused
from psycopg.types.json import Jsonb
from .service import Denied, Conflict, authorize, verify, one, seal, act
from .setup import VALUATION_SETUP, connect


def login(browser,actor,allowed=True):
    page=browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    with page.expect_response(lambda r:r.request.method=="GET" and r.url.endswith("/")) as result:
        page.locator("button").click()
    assert result.value.status==(200 if allowed else 403),(actor,result.value.status,result.value.text()[:150])
    return page


def submit(page,code,reason):
    page.goto("/")
    form=page.locator("#doc-"+code+" form")
    form.locator("[name=reason]").fill(reason)
    data=form.evaluate("e=>Object.fromEntries(new FormData(e))")
    with page.expect_response(lambda r:r.request.method=="POST") as saved:
        form.locator("button").click()
    assert saved.value.status==302,(code,saved.value.status)
    receipt=saved.value.headers["x-receipt"]
    expect(page.locator("#doc-"+code)).to_contain_text(receipt)
    return data,receipt


def journey(browser,db):
    maker,checker,manager,limited=[login(browser,a) for a in ("maker","checker","manager","limited")]
    login(browser,"outsider",False)
    expect(limited.locator("#doc-SPLIT")).to_have_count(0)
    expect(limited.locator("#doc-SPEND")).to_have_count(0)
    for code in ("SPLIT","SPEND","ADMIN"):
        assert limited.request.get("/file/"+code+"/1/").status==403
    assert limited.request.get("/file/DIRECT/1/").status==200
    for code in ("SERVICE","TAX","TYPE","OTHER","WRONG","REUSE","BACK"):
        expect(maker.locator("#doc-"+code)).to_contain_text("معلّق")
    print("CE-03/11/14 denied outsider, cross-project, party, classification and pending return")
    amounts={"F1":"5000.00","F2":"150.00","F3":"3000.00","F4":"5000.00"}
    def balances(page):
        for fund,value in amounts.items():
            expect(page.locator("#fund-"+fund+" .left")).to_have_text(value)
    balances(manager)
    def open_originals(page,code):
        hashes=[]
        card=page.locator("#doc-"+code)
        files=card.locator("a")
        assert files.count()==(2 if code in ("ADMIN","DIRECT","SPEND") else 1)
        for i in range(files.count()):
            with page.expect_popup() as opened:
                files.nth(i).click()
            proof=opened.value
            expect(proof.locator("body")).to_contain_text("محضر مختبري")
            raw=proof.request.get(proof.url).body()
            assert hashlib.sha256(raw).hexdigest() in card.text_content()
            hashes.append(hashlib.sha256(raw).hexdigest())
            proof.close()
        return hashes

    originals={}
    receipts={}
    for code,expected,fund,left in [
        ("ADMIN","1000.00",None,None),("DIRECT","1200.00",None,None),
        ("SPLIT","1000.00",None,None),("POOL","800.00",None,None),
        ("SPEND","3450.75","F1","1549.25"),("BACK","1549.25","F1","0.00"),
        ("STAFF","100.00","F2","50.00"),("REST","50.00","F2","0.00"),
        ("VENDOR","1200.00","F3","1800.00"),("BUILDER","2000.00","F4","3000.00")
    ]:
        before=counts(db)
        if code=="DIRECT":
            alternate=form("maker","ALIAS")
        submit(maker,code,"مؤيدات أصلية تخص العينة "+code)
        checker.goto("/")
        card=checker.locator("#doc-"+code)
        expect(card).to_contain_text(expected)
        originals[code]=open_originals(checker,code)
        submit(checker,code,"تحققت من المستندات والنطاق")
        assert counts(db)[1:3]==before[1:3]
        balances(checker)
        if code=="SPEND":
            checkpoint=counts(db)
            refused(lambda:command("manager",form("manager",code),fail=True),RuntimeError)
            assert counts(db)==checkpoint and not one(db,"SELECT 1 FROM ce_effect WHERE fund='F1'")
            print("CE-17 funded rollback after final receipt restored all rows and balance")
        data,receipt=submit(manager,code,"اعتماد الأثر الرقابي")
        receipts[code]=receipt
        if fund:
            amounts[fund]=left
        balances(manager)
        after=counts(db)
        for key in (data["key"],uuid4().hex):
            response=manager.request.post("/",form=dict(data,key=key),max_redirects=0)
            assert response.status==302 and response.headers["x-receipt"]==receipt
        assert counts(db)[:3]==after[:3]
        assert one(db,"SELECT sum(amount) FROM ce_effect WHERE source=%s",code)[0]==Decimal(expected)
        if code=="SPLIT":
            # Re-sealing under a narrower scope cannot expose old shares or receipt.
            with db.transaction(force_rollback=True):
                packet=one(db,"SELECT packet FROM ce_source WHERE id='SPLIT'")[0]
                packet["lines"][0]["shares"]={"P1_W1":"1000.00"}
                db.execute("UPDATE ce_source SET packet=%s,seal=%s WHERE id='SPLIT'",(Jsonb(packet),seal(packet)))
                refused(lambda:verify(db,code,authorize(db,"limited")),Denied)
                replay={k:v for k,v in data.items() if k!="csrfmiddlewaretoken"}
                refused(lambda:act(db,"manager",replay),Conflict)
        if code=="DIRECT":
            expect(manager.locator("#doc-ALIAS")).to_contain_text("سبق استخدام الأصل")
            refused(lambda:command("maker",alternate))
        print(code,expected,"receipt",receipt,"balance",fund,left)
    assert dict(db.execute("SELECT destination,amount FROM ce_share WHERE source='SPLIT'").fetchall())=={
        "P1_W1":600,"P2_W1":400}
    assert one(db,"SELECT amount FROM ce_share WHERE destination='POOL'")[0]==300
    assert one(db,"SELECT sum(amount) FROM ce_share WHERE destination='ADMIN'")[0]==1000
    assert one(db,"SELECT sum(amount) FROM ce_effect WHERE fund='F1' AND family='expense'")[0]==Decimal("3450.75")
    assert not one(db,"""SELECT 1 FROM ce_effect e LEFT JOIN ce_share s USING(source,line)
                      GROUP BY e.source,e.line,e.family,e.amount
                      HAVING coalesce(sum(s.amount),0) <> CASE WHEN e.family='expense' THEN e.amount ELSE 0 END""")
    manager.context.close()
    restored=login(browser,"manager")
    balances(restored)
    for code,receipt in receipts.items():
        expect(restored.locator("#doc-"+code)).to_contain_text(receipt)
        assert open_originals(restored,code)==originals[code]
    print("CE-18 reopened and matched",sum(map(len,originals.values())),"originals after new login")
    db.execute("UPDATE ce_access SET scopes='{}' WHERE actor='manager'")
    assert restored.request.get("/").status==403 and restored.request.get("/file/SPEND/1/").status==403
    assert counts(db)[:3]==after[:3]
    assert not one(db,"SELECT 1 FROM pg_tables WHERE schemaname='public' AND tablename !~ '^(ce_|auth_|django_)'")
    print("CE-01–10/12–18 PASS fresh session, stable receipts, no duplicate, revocation, no business tables",counts(db))


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
                env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ}) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

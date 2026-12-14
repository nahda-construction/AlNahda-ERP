"""Real browser acceptance using staff sessions, plus independent DB assertions."""
import os
from decimal import Decimal
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from tests.c06_02.browser import login
from tests.c06_02.setup import connect
from .settings import VALUATION_SETUP
from .service import account, source, one, previous_funds
from .check import counts


def journey(browser,db):
    pages={actor:login(browser,actor) for actor in
           ("clerk","audit","chief","delegate","cashier","reconcile","partial")}
    login(browser,"foreign",False)
    partial=pages["partial"]
    expect(partial.locator("#doc-FIRST")).to_have_count(1)
    expect(partial.locator("#doc-SUB")).to_have_count(0)
    expect(partial.locator("#prior")).to_have_count(0)
    expect(pages["clerk"].locator("#doc-LOW")).to_contain_text("المتاح لا يكفي")
    expect(pages["clerk"].locator("#doc-SOON")).to_contain_text("الأجل")
    initial=previous_funds(db)
    pages["chief"].locator("#prior summary").click()
    expect(pages["chief"].locator("#prior")).to_contain_text("1549.25")
    receipts={}

    def view(actor,code):
        page=pages[actor]
        page.goto("/?document="+code)
        return page.locator("#doc-"+code)

    def submit(actor,code,stage,choice="oldest"):
        page=pages[actor]
        card=view(actor,code)
        form=card.locator(f'form[data-stage="{stage}"][data-choice="{choice}"]')
        form.locator("[name=reason]").fill("تحققت من المستند "+code+" "+stage,timeout=4000)
        data=form.evaluate("e=>Object.fromEntries(new FormData(e))")
        with page.expect_response(lambda r:r.request.method=="POST") as saved:
            form.locator("button").click()
        assert saved.value.status==302,(code,stage,saved.value.status)
        receipt=saved.value.headers["x-receipt"]
        expect(card).to_contain_text(receipt)
        if stage in ("execute","resolve","approve","match"):
            before=counts(db)
            for key in (data["key"],uuid4().hex):
                result=page.request.post("/",form=dict(data,key=key),max_redirects=0)
                assert result.status==302 and result.headers["x-receipt"]==receipt
            assert counts(db)[:1]+counts(db)[2:]==before[:1]+before[2:]
        return receipt

    def settled(code,flow="OUT",*,cheque=False,choice="oldest",approver="chief",apply=False):
        before=counts(db)[2:]
        submit("clerk",code,"prepare",choice)
        submit("audit",code,"review",choice)
        if flow=="OUT" and not apply:
            if code in ("FIRST","LAST"):
                expect(view("delegate",code)).to_contain_text("تجزئة")
            expect(view("cashier",code).locator("form")).to_have_count(0)
            submit(approver,code,"approve",choice)
        if cheque:
            submit("cashier",code,"issue")
            expect(pages["cashier"].locator("#doc-"+code)).to_contain_text("قيد التسوية")
            submit("cashier",code,"mature")
            if code.endswith("CLEARED"):
                expect(view("clerk","OVERLAP"+flow).locator("form")).to_have_count(0)
                assert Decimal(source(db,code)["held"])==8000
        assert counts(db)[2:]==before
        receipt=submit("cashier",code,"resolve" if cheque else "execute",choice)
        receipts[code]=receipt
        if cheque and not code.endswith("CLEARED"):
            assert counts(db)[2:]==before
            assert Decimal(source(db,code)["held"])==0
            assert Decimal(source(db,code)["left"])==8000
        elif not apply:
            before_match=counts(db)
            submit("reconcile",code,"match",choice)
            assert counts(db)[2:5]==before_match[2:5]
            expect(pages["reconcile"].locator("#doc-"+code)).to_contain_text("دون حركة ثانية")
        print("CT",code,receipt)

    def left(ref,value):
        assert Decimal(source(db,ref)["left"])==value

    def cash(ref):
        return Decimal(account(db,ref)["realized"])

    card=view("audit","FIRST")
    card.locator(".origin summary").click()
    expect(card.locator(".origin")).to_contain_text("TERM-FIRST")
    settled("FIRST")
    left("FIRST",0)
    left("LAST",600)
    settled("LAST")
    left("LAST",0)
    assert one(db,"SELECT sum(amount) FROM supplier_item")[0]==1080
    settled("SUP")
    left("SUP",5000)
    settled("SUB")
    left("SUB",6000)
    settled("CASH")
    left("REC08",0)
    settled("LIMIT",approver="delegate")
    settled("CREDIT")
    assert cash("facility")==-100
    settled("EARLY")
    bank=cash("bank")
    settled("RECEIVE","IN")
    left("REC",6000)
    assert cash("bank")==bank+4000
    expect(view("clerk","DUP").locator("form")).to_have_count(0)
    settled("OVER","IN")
    left("EXCESS",0)
    assert one(db,"SELECT residue FROM ct_execution WHERE code='OVER'")[0]==2000
    oldest=view("clerk","MULTI").locator('form[data-choice="oldest"]')
    expect(oldest).to_contain_text("600")
    settled("MULTI","IN",choice="NEWER")
    left("OLDER",400)
    left("NEWER",0)
    print("CT01–11 partial, excess, manual priority and original AP proven")
    for flow in ("IN","OUT"):
        for outcome in ("CLEARED","RETURNED","CANCELLED"):
            bank=cash("bank")
            settled(flow+outcome,flow,cheque=True)
            expected=(8000 if flow=="IN" else -8000) if outcome=="CLEARED" else 0
            assert cash("bank")==bank+expected
        settled("ADV"+flow,flow)
        bank=cash("bank")
        settled("APPLY"+flow,flow,apply=True)
        left("LATER"+flow,300)
        assert cash("bank")==bank
    settled("CUSTODY")
    assert previous_funds(db)==initial
    total=cash("bank")+cash("till1")
    settled("TRANSFER")
    assert cash("bank")+cash("till1")==total
    assert not one(db,"""SELECT 1 FROM ct_execution e JOIN ct_event v USING(receipt)
        WHERE e.code NOT IN ('TRANSFER','CUSTODY','ADVIN','ADVOUT') AND
        (v.snapshot->'order'->>'amount')::numeric <> e.residue+
        (SELECT coalesce(sum(amount),0) FROM ct_allocation WHERE proof=e.proof)""")
    assert not one(db,"""SELECT 1 FROM ct_movement m LEFT JOIN c604_match x ON x.movement=m.id
        WHERE x.movement IS NULL""")
    restored=login(browser,"cashier")
    expect(restored.locator("#prior")).to_have_count(0)
    for ref in ("ADVOUT","ADVIN"):
        expect(restored.locator("#fund-"+ref)).to_contain_text("100.00")
    expect(restored.locator("#fund-CUSTODY")).to_contain_text("5000.00")
    for code,receipt in receipts.items():
        expect(restored.locator("#doc-"+code)).to_contain_text(receipt)
    db.execute("UPDATE ct_gate SET project='Q' WHERE actor='cashier'")
    assert restored.request.get("/?document=FIRST").status==403
    print("CT12–18/22 verified both directions, new login",len(receipts),"receipts, revoked 403",counts(db))


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, sync_playwright() as driver:
        with driver.chromium.launch(executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
                env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ}) as browser:
            print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
            journey(browser,admin)

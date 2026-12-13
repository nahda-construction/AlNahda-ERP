"""Fresh Arabic Chromium contexts with a separate database observer."""
import os

from playwright.sync_api import expect, sync_playwright


from psycopg.types.json import Jsonb

from .domain import digest
from .fixtures import packet
from .setup import VALUATION_SETUP, connect


def login(browser,actor):
    page = browser.new_context(base_url=os.environ["VALUATION_URL"],locale="ar-EG").new_page()
    page.set_default_timeout(8000)
    page.goto("/login/")
    page.fill("[name=username]",actor)
    page.fill("[name=password]",os.environ["VALUATION_PASSWORD"])
    page.locator("button").click()
    page.wait_for_url("**/P/MAIN/")
    return page


def shown(page,selector,text):
    expect(page.locator(selector)).to_contain_text(text)


def save(page,n):
    with page.expect_response(lambda r:r.request.method=="POST") as response:
        page.locator("#preview button").click()
    assert response.value.status==302
    receipt = response.value.headers["x-receipt"]
    shown(page,f"#saved-{n}",receipt)
    return receipt


def journey(browser,db):
    page = login(browser,"valuer")
    shown(page,"#preview","3545.00")
    receipt = save(page,1)
    page.context.close()
    page = login(browser,"valuer")
    shown(page,"#saved-1",receipt)
    for line,expected in (("A",["20","15","35","2000.00","1700.00","3700.00"]),
                          ("B",["0","15","15","0.00","1800.00","1800.00"])):
        assert page.locator(f".row-{line} td").all_text_contents()[1:]==expected
    for text in ("W1/SITE","W2/SITE","W3/SITE","تنفيذ 12 · تسجيل 18 · تحقق 19 · v1",
                 "تنفيذ 15 · تسجيل 18 · تحقق 19 · v2","مرحلة S1","manager · 700",
                 "4200.00","6200.00","4100.00","205.00","95.00","200.00","3545.00"):
        shown(page,"#saved-1",text)
    assert page.locator("#preview").count()==0
    print("PASS reopened",receipt,"A 20+15=35 3700-2000=1700; B 15=1800; S1 700; 4200 -> 3545")
    for actor in ("other","outsider","viewer"):
        restricted = login(browser,actor)
        if actor=="viewer":
            shown(restricted,"#saved-1",receipt)
            restricted.goto("/P/CENT/")
            shown(restricted,"#preview","0.33")
            assert restricted.locator("#preview button").count()==0
        else:
            shown(restricted,"body","لا حق")
            assert receipt not in restricted.inner_text("body")
        restricted.context.close()
    assert page.goto("/Q/MAIN/").status==403
    for code,reason in (("STAGE","اعتماد المدير"),("DATE","شهادة التنفيذ"),("BASIS","الصافي محجوب")):
        page.goto("/P/"+code+"/")
        shown(page,"body",reason)
        assert page.locator("#preview button").count()==0
        if code=="BASIS":
            shown(page,".row-A","1700.00")
            shown(page,".row-B","1800.00")
    print("PASS scope, viewer, absent date, stage approval and missing basis keeps technical rows")
    page.goto("/P/CENT/")
    for index in range(1,4):
        save(page,index)
        cells = page.locator(f"#saved-{index} .row-U td").all_text_contents()
        assert cells[4] == ["0.00","0.33","0.67"][index-1]
        assert cells[6] == ["0.33","0.67","1.00"][index-1]
        assert cells[5] == ["0.33","0.34","0.33"][index-1]
        print("PASS browser cut",index,"previous/period/cumulative",cells[4:])
    page.reload()
    assert page.locator("section").count()==3
    rows = db.execute("""
        SELECT code,cut,result->>'gross',result->'net'->>'due',result->>'cumulative'
        FROM valuation WHERE project='P' ORDER BY code,cut
    """).fetchall()
    assert rows==[("CENT",1,"0.33","0.33","0.33"),("CENT",2,"0.34","0.34","0.67"),
                  ("CENT",3,"0.33","0.33","1.00"),("MAIN",1,"4200.00","3545.00","6200.00")]
    assert db.execute("SELECT count(*) FROM covered WHERE project='P'").fetchone()==(7,)
    print("PASS PG readback",rows)
    page.context.close()

    # Fixture owner changes the source, never the web role. The replacement party
    # has an active grant but must see none of the original saved statement.
    old = db.execute("SELECT seal,evidence FROM packet WHERE project='P' AND code='MAIN'").fetchone()
    replacement = packet("P","MAIN","ELSE")
    db.execute("UPDATE packet SET party='ELSE',seal=%s,evidence=%s WHERE project='P' AND code='MAIN'",
               (digest(replacement),Jsonb(replacement)))
    try:
        for actor in ("other","valuer"):
            denied = login(browser,actor)
            assert denied.goto("/P/MAIN/").status==403
            body = denied.inner_text("body")
            assert receipt not in body and "3545" not in body and "P/SUB" not in body
            denied.context.close()
    finally:
        db.execute("UPDATE packet SET party='SUB',seal=%s,evidence=%s WHERE project='P' AND code='MAIN'",
                   (old[0],Jsonb(old[1])))
    restored = login(browser,"valuer")
    shown(restored,"#saved-1",receipt)
    restored.context.close()
    print("PASS contractor replacement denied prior history to both parties; original receipt restored")


if not VALUATION_SETUP or not __debug__:
    raise SystemExit("isolated tests only")
with connect() as admin, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",admin.info.server_version,admin.info.dbname)
        journey(browser,admin)

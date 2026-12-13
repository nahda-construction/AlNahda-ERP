"""Arabic staff journeys against the temporary loopback server, with a separate observer."""
import os

from playwright.sync_api import expect, sync_playwright

from .setup import CPM_SETUP, connect

URL = os.environ['CPM_URL']


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale='ar-EG').new_page()
    page.set_default_timeout(8000)
    assert page.goto('/login/').status == 200
    page.locator('[name=username]').fill(actor)
    page.locator('[name=password]').fill(os.environ['CPM_PASSWORD'])
    page.locator('button').click()
    expect(page).to_have_url(URL + ('/Q/plan/' if actor == 'outsider' else '/P/plan/'))

    return page

def send(page, selector, status=302, reason=None):
    with page.expect_response(lambda r: r.request.method == "POST") as result:
        page.locator("#"+selector+" button").click()
    response = result.value
    assert response.status == status, (response.status,selector,response.text()[:250] if response.status != 302 else "")
    if reason:
        expect(page.locator("body")).to_contain_text(reason)
        print("PASS refusal", reason)
    else:
        expect(page.locator("body")).to_contain_text(response.headers["x-receipt"])
        print("PASS screen",selector,response.headers["x-receipt"][:12])


def proposal(page, hours, cycle=False):
    assert page.reload().status == 200, page.locator("body").inner_text()[:200]
    page.fill("#submit [name=hours]",str(hours))
    page.fill("#submit [name=reason]","تغيير مدة التركيب" if hours==5 else "خطة أولى")
    if cycle:
        page.select_option("#submit [name=mode]", "cycle")


def decide(reviewer, manager, url, seq):
    for page in (reviewer, manager):
        page.goto(url)
        expect(page.locator("#decision")).to_contain_text(str(seq))
        send(page,"decision")


if not CPM_SETUP or not __debug__:
    raise SystemExit("setup required")
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ["FLOW_CHROMIUM"],args=["--no-proxy-server"],
        env={k:os.environ[k] for k in ("HOME","PATH","XDG_DATA_HOME","LANG") if k in os.environ},
    ) as browser:
        print("Chromium",browser.version,"PG",observer.info.server_version,observer.info.dbname)
        p,r,m,q = [login(browser,user) for user in ("planner","reviewer","manager","outsider")]
        assert q.goto("/P/plan/").status == 403
        q.goto("/Q/plan/")
        proposal(q,3)
        send(q,"submit")
        expect(q.locator(".task-D")).to_contain_text("2026-12-14 13:00")
        decide(r,m,"/Q/plan/",1)
        proposal(p,3,True)
        send(p,"submit",409,"دورة تبعية")
        p.goto("/P/plan/")
        proposal(p,200)
        send(p,"submit",409,"نافذة غير كافية")
        p.goto("/P/plan/")
        proposal(p,3)
        send(p,"submit")
        first=p.locator("#event-1")
        expect(first).to_contain_text("A → B · B → D")
        expect(first.locator(".task-C td").last).to_have_text("4")
        expect(first.locator(".risk")).to_have_count(2)
        for link in ("P-DEL7/2","P-PO7/2","P-SUB3/2","P-EQ5/2"):
            expect(first).to_contain_text(link)
        original=first.inner_text()
        m.goto("/P/plan/")
        expect(m.locator("#decision")).to_have_count(0)
        decide(r,m,"/P/plan/",1)
        p.reload()
        for index,kind in enumerate(("خطر","مشكلة","قرار","تأخير"),4):
            form=p.locator("#record")
            form.locator("[name=kind]").select_option(kind)
            form.locator("[name=node]").select_option("B")
            for field,value in dict(reason="تأخر النقل",owner="مهندس الموقع",due="2026-12-15",
                                    duration="2",parties="المورد والموقع",impact="امتداد التركيب",
                                    remedy="تعديل نافذة التركيب").items():
                form.locator("[name="+field+"]").fill(value)
            send(p,"record")
            event=p.locator("#event-"+str(index))
            for text in (kind,"المورد والموقع","تعديل نافذة التركيب","2 ساعة","مهندس الموقع"):
                expect(event).to_contain_text(text)
        proposal(p,5)
        send(p,"submit")
        expect(p.locator("#event-8")).to_contain_text("تأخير رقم 7")
        expect(p.locator("#event-8 .task-C td").last).to_have_text("6")
        expect(p.locator("#row-D td").nth(2)).to_contain_text("2026-12-15 11:00")
        decide(r,m,"/P/plan/",8)
        other=login(browser,"planner")
        assert other.locator("#event-1").inner_text() == original
        expect(other.locator("#row-D td").nth(1)).to_contain_text("2026-12-15 11:00")
        expect(other.locator("#row-D td").nth(2)).to_contain_text("2026-12-15 14:00")
        expect(other.locator("#row-D")).to_contain_text("غير مثبت")
        expect(other.locator("#row-A")).to_contain_text("P-LOG-4/1")
        assert observer.execute("""
            SELECT project,count(*), count(distinct receipt) FROM journal
            WHERE project IN ('P','Q') GROUP BY project ORDER BY project
        """).fetchall() == [("P",10,10),("Q",3,3)]
        print("PASS P baseline Tue 11 revised 14 actual A, critical ABD slack 4/6, four records and links, Q Mon 13")

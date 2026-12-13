"""Arabic staff journeys against the temporary loopback server, with a separate observer."""
import os
from decimal import Decimal

from playwright.sync_api import expect, sync_playwright

from .setup import FLEET_SETUP, connect

URL = os.environ['FLEET_URL']


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale='ar-EG').new_page()
    page.set_default_timeout(8000)
    assert page.goto('/login/').status == 200
    page.locator('[name=username]').fill(actor)
    page.locator('[name=password]').fill(os.environ['FLEET_PASSWORD'])
    page.locator('button').click()
    expect(page).to_have_url(URL + ('/Q/L1/' if actor == 'outsider' else '/P/DEC/'))
    return page


def visit(page, lot):
    assert page.goto(f'/P/{lot}/').status == 200


def submit(page, key):
    visit(page,'DEC')
    with page.expect_response(lambda r: r.request.method=='POST') as result:
        page.locator('#'+key).click()
    assert result.value.status==302, (key,result.value.status)
    receipt = result.value.headers['x-receipt']
    expect(page.locator('body')).to_contain_text(receipt)
    print('PASS',key,receipt)
    return receipt


def shown(page,selector,text):
    expect(page.locator(selector)).to_contain_text(text)


if not FLEET_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ['FLOW_CHROMIUM'],args=['--no-proxy-server'],
        env={k:os.environ[k] for k in ('HOME','PATH','XDG_DATA_HOME','LANG') if k in os.environ},
    ) as browser:
        print('Arabic Chromium',browser.version,'PostgreSQL',observer.info.server_version,
              observer.info.dbname)
        planner,operator,keeper,analyst = [login(browser,user) for user in
                                           ('planner','operator','keeper','analyst')]
        assert login(browser,'outsider').goto('/P/DEC/').status==403
        expect(operator.locator('#plan')).to_have_count(0)
        for code,method in [('EX','تحميل داخلي'),('HR','بالساعة'),('DY','يومي'),
                            ('MO','شهري'),('LS','مقطوع')]:
            shown(planner,'#asset-'+code,method)
        submit(planner,'plan')
        shown(planner,'#need-X','تعارض الطلبات')
        shown(planner,'#need-Y','مجموع متزامن 2')
        shown(planner,'#need-Z','متاح 0 · عجز 1')
        shown(planner,'#need-Z','MT')
        shown(planner,'#need-F','متاح 1 · عجز 0')
        submit(operator,'first')
        shown(operator,'#run-A','5 / 1')
        shown(operator,'#asset-EX','شرق')
        submit(operator,'stop')
        for code,label in [('FAULT','عطل'),('FIX','إصلاح'),('MT','صيانة دورية')]:
            shown(operator,'#run-'+code,label)
        submit(operator,'move')
        shown(operator,'#asset-EX','غرب')
        shown(operator,'#run-MOVE','نقل من الشرق إلى الغرب')
        submit(operator,'second')
        shown(operator,'#run-B','PB/W2')
        submit(operator,'rent')
        shown(operator,'#run-HM','صيانة دورية')
        submit(keeper,'issue')
        shown(keeper,'#tools','أمين الموقع')
        shown(keeper,'#tools','استهلاك')
        submit(keeper,'return')
        shown(keeper,'#tools','رد عهدة')
        receipt = submit(analyst,'allocate')
        for code,text in [('EX','تحميل 2000'),('EX','وقود 500 مشمول'),
                          ('EX','فعلي 1300 · إهلاك 600 · فرق 100'),
                          ('HR','وقود 500 مستقل'),('HR','تحميل 2500'),('HR','صيانة 100 مشمول'),
                          ('DY','تحميل 900'),('MO','تحميل 3000'),('LS','تحميل 1400')]:
            shown(analyst,'#book-'+code,text)
        shown(analyst,'#run-A','1200,00')
        shown(analyst,'#run-B','800,00')
        assert dict(observer.execute("SELECT code,amount FROM charge WHERE batch='DEC'").fetchall())=={
            'A':1200,'B':800,'H':2500,'D':900,'M':3000,'L':1400}
        assert observer.execute("""SELECT movement,quantity,value FROM tools WHERE batch='DEC'
            ORDER BY movement""").fetchall()==[('consume',3,30),('issue',1,600),('return',1,600)]
        submit(planner,'compare')
        shown(planner,'body','اكتملت المقارنة')
        shown(planner,'body',receipt)
        expect(planner.locator('.metric')).to_have_count(4)
        for i,expected in enumerate([(60,6,1200,10,20),(48,6,1200,8,25),
                                     (32,4,640,8,20),(40,4,800,10,20)]):
            row = planner.locator('.metric').nth(i).locator('td').all_text_contents()
            activity = "A" if i<2 else "B"
            source = "SCHEDULE-2" if i%2==0 else "SURVEY-"+activity
            assert row[:2]==[f"ACT-{activity} · {source}", "تقديري" if i%2==0 else "فعلي"]
            assert tuple(Decimal(value.split()[0]) for value in row[2:])==expected
        assert observer.execute("""SELECT count(*), count(DISTINCT measure) FROM comparison
            WHERE batch='DEC'""").fetchone()==(2,2)
        print('PASS actual vs planned, 2000 inclusive and 2500 separate, tools and machine history')

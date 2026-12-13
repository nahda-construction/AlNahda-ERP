"""Arabic staff journeys against the temporary loopback server, with a separate observer."""
import os

from playwright.sync_api import expect, sync_playwright

from .setup import WAGE_SETUP, connect

URL = os.environ['WAGE_URL']


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale='ar-EG').new_page()
    page.set_default_timeout(8000)
    assert page.goto('/login/').status == 200
    page.locator('[name=username]').fill(actor)
    page.locator('[name=password]').fill(os.environ['WAGE_PASSWORD'])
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


def verify(page,balance):
    for field,value in [('gross',4800),('net',4680)]:
        expect(page.locator('#'+field)).to_have_text(str(value))
    for person,gross,net in [('H',1000,1000),('M',3000,3000),('P',400,400),('D',400,280)]:
        card = page.locator('#worker-'+person)
        expect(card.locator('.cost')).to_have_text(str(gross))
        expect(card.locator('.due')).to_have_text(str(net))
        expect(card.locator('.balance')).to_have_text(balance if person=='D' else '0')
        expect(card).to_contain_text('LAB-DEC-v2')
    expect(page.locator('#worker-M')).to_contain_text('ADMIN · وزن 40 · تكلفة 750')
    expect(page.locator('#worker-P')).to_contain_text('PB/01 · وزن 2 · تكلفة 160')


def book(db):
    rows = db.execute("""SELECT w.person,w.gross,w.net,sum(d.amount)
        FROM wage w JOIN distribution d USING(batch,person) WHERE batch='DEC'
        GROUP BY w.person,w.gross,w.net ORDER BY w.person""").fetchall()
    assert rows==[('D',400,280,400),('H',1000,1000,1000),('M',3000,3000,3000),('P',400,400,400)]
    assert dict(db.execute("""SELECT target,sum(amount) FROM distribution WHERE batch='DEC'
        GROUP BY target""").fetchall())=={'PA/01':2140,'PA/02':600,'PB/01':1110,'ADMIN':950}
    return rows


if not WAGE_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ['FLOW_CHROMIUM'],args=['--no-proxy-server'],
        env={k:os.environ[k] for k in ('HOME','PATH','XDG_DATA_HOME','LANG') if k in os.environ},
    ) as browser:
        print('Arabic Chromium',browser.version,'PostgreSQL',observer.info.server_version,
              observer.info.dbname)
        clerk,payroll,reviewer,manager = [login(browser,user) for user in
                                          ('clerk','payroll','reviewer','manager')]
        assert login(browser,'outsider').goto('/P/DEC/').status==403
        expect(clerk.locator('body')).to_contain_text('إحالة لوحدة المقاولين')
        submit(clerk,'single')
        expect(clerk.locator('.work')).to_have_count(1)
        submit(clerk,'group')
        expect(clerk.locator('.work')).to_have_count(24)
        expect(clerk.locator('body')).to_contain_text('غياب')
        expect(clerk.locator('body')).to_contain_text('مسائية')
        submit(payroll,'issue')
        verify(payroll,'150,00')
        submit(payroll,'prepare')
        visit(manager,'DEC')
        expect(manager.locator('#approve')).to_have_count(0)
        verify(manager,'150,00')
        submit(reviewer,'review')
        verify(reviewer,'150,00')
        approval = submit(manager,'approve')
        expect(manager.locator('#statement')).to_contain_text('كشف معتمد')
        verify(manager,'50,00')
        before = book(observer)
        submit(payroll,'refund')
        verify(payroll,'0,00')
        submit(payroll,'refer')
        submit(payroll,'notice')
        verify(payroll,'0,00')
        visit(manager,'DEC')
        expect(manager.locator('body')).to_contain_text(approval)
        expect(manager.locator('body')).to_contain_text('اكتملت المحاكاة')
        visit(clerk,'DEC')
        expect(clerk.locator('#statement')).to_have_count(0)
        assert before==book(observer)
        assert observer.execute("""SELECT sum(amount) FROM advance
            WHERE batch='DEC' AND person='D'""").fetchone()[0]==0
        assert observer.execute("""SELECT approval::text,jsonb_array_length(statement)
            FROM referral WHERE batch='DEC'""").fetchall()==[(approval,4)]
        print('PASS hourly 1000 once, monthly, piece, daily, advance, distribution, referral')

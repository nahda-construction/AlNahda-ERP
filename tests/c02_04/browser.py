"""Real Arabic HTTP journeys and independent observation of the synthetic book."""
import os
from decimal import Decimal

from playwright.sync_api import expect, sync_playwright

from .setup import GRNI_SETUP, connect

URL = os.environ['GRNI_URL']


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale='ar-EG').new_page()
    page.set_default_timeout(8000)
    assert page.goto('/login/').status == 200
    page.locator('[name=username]').fill(actor)
    page.locator('[name=password]').fill(os.environ['GRNI_PASSWORD'])
    page.locator('button').click()
    expect(page).to_have_url(URL + ('/Q/L1/' if actor == 'outsider' else '/P/L1/'))
    return page


def visit(page, lot):
    assert page.goto(f'/P/{lot}/').status == 200


def send(page, doc, status=302):
    with page.expect_response(lambda r: r.request.method == 'POST') as result:
        page.locator(f'#{doc} button').click()
    assert result.value.status == status, (doc, result.value.status)
    return result.value.headers.get('x-receipt')


def balances(page, grni, ap):
    for field, expected in [('balance', grni), ('ap', ap), ('sub', ap)]:
        expect(page.locator('#' + field)).to_have_text(f'{expected},00')


def journey(db, accountant, manager, lot):
    visit(manager, lot)
    expect(manager.locator('article button')).to_have_count(0)
    expect(manager.locator('#FULL')).to_contain_text('لم يثبت')
    expect(manager.locator('#' + lot + '-A')).to_contain_text('معلق 5 · مرفوض 5')
    source = db.execute('SELECT evidence FROM sample WHERE lot=%s', (lot,)).fetchone()
    steps = [(lot+'-A',480,0), (lot+'-B',1080,0)]
    steps += [('FIRST',600,480), ('LAST',0,1080)] if lot == 'L2' else [('FULL',0,1080)]
    for doc, grni, ap in steps:
        visit(accountant, lot)
        assert send(accountant, doc)
        expect(accountant.locator('#'+doc)).to_contain_text('بانتظار المدير')
        visit(manager, lot)
        expect(manager.locator('#'+doc)).to_contain_text('accountant')
        receipt = send(manager, doc)
        assert receipt
        expect(manager.locator('#'+doc)).to_contain_text(receipt)
        balances(manager, grni, ap)
        if doc == lot+'-B':
            for id_, text in [('PRICE','فرق 90.00 جنيه للمحاسب'), ('EXCESS','اختلاف الكمية'),
                              ('WRONG','اختلاف المصدر'), ('CLOSED','مقفلة'), ('PENDING','غير معتمدة')]:
                expect(manager.locator('#'+id_)).to_contain_text(text)
                expect(manager.locator('#'+id_+' button')).to_have_count(0)
        if doc == 'FIRST':
            expect(manager.locator('#FULL')).to_contain_text('مسوى')
        print('PASS', lot, doc, 'GRNI', grni, 'AP', ap, receipt)
    visit(accountant, lot)
    balances(accountant, 0, 1080)
    expect(accountant.locator('#PRICE')).to_contain_text('فرق 90.00 جنيه للمحاسب')
    expect(accountant.locator('article button')).to_have_count(0)
    expect(accountant.locator('details')).to_have_count(len(steps)*2)
    assert source == db.execute('SELECT evidence FROM sample WHERE lot=%s', (lot,)).fetchone()
    result = db.execute("""SELECT debit,credit,sum(quantity),sum(amount) FROM pair
        JOIN decision USING(receipt) WHERE lot=%s GROUP BY debit,credit""", (lot,)).fetchall()
    debit = 'recovery' if lot == 'S1' else 'inventory'
    assert set(result) == {(debit,'GRNI',90,1080),('GRNI','AP',90,1080)}
    assert db.execute("""SELECT count(*), sum(amount) FROM supplier_item
        WHERE part IN (%s,%s)""", (lot+'-A',lot+'-B')).fetchone() == (2,Decimal('1080'))


if not GRNI_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ['FLOW_CHROMIUM'], args=['--no-proxy-server'],
        env={k: os.environ[k] for k in ('HOME', 'PATH', 'XDG_DATA_HOME', 'LANG') if k in os.environ},
    ) as browser:
        print('Arabic Chromium', browser.version, 'PostgreSQL', observer.info.server_version,
              observer.info.dbname)
        accountant = login(browser, 'accountant')
        manager = login(browser, 'manager')
        assert login(browser, 'outsider').goto('/P/L1/').status == 403
        assert manager.goto('/Q/L1/').status == 403
        visit(accountant, 'L1')
        observer.execute("UPDATE gate SET enabled=false WHERE actor='accountant'")
        assert not send(accountant, 'L1-A', 403)
        assert not observer.execute("SELECT 1 FROM decision WHERE lot='L1'").fetchone()
        observer.execute("UPDATE gate SET enabled=true WHERE actor='accountant'")
        for lot in ('L1','L2','S1'):
            journey(observer, accountant, manager, lot)
        for lot, expected in [('S1U','التزام النهضة 1080'), ('S2','حيازة فقط'),
                              ('S3','وكالة'), ('S4','لا يثبت الإبراء')]:
            for page in (accountant, manager):
                visit(page, lot)
                expect(page.locator('#label')).to_contain_text(expected)
                expect(page.locator('article button')).to_have_count(0)
                balances(page, 0, 0)
        print('PASS scope, revocation, custody, agency and unresolved obligations')

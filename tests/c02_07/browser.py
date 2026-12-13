"""Arabic staff journeys against the temporary loopback server, with a separate observer."""
import os
from decimal import Decimal

from playwright.sync_api import expect, sync_playwright

from .setup import MOVE_SETUP, connect

URL = os.environ['MOVE_URL']


def login(browser, actor):
    page = browser.new_context(base_url=URL, locale='ar-EG').new_page()
    page.set_default_timeout(8000)
    assert page.goto('/login/').status == 200
    page.locator('[name=username]').fill(actor)
    page.locator('[name=password]').fill(os.environ['MOVE_PASSWORD'])
    page.locator('button').click()
    expect(page).to_have_url(URL + ('/Q/L1/' if actor == 'outsider' else '/P/COST/'))
    return page


def visit(page, lot):
    assert page.goto(f'/P/{lot}/').status == 200


def verify(page, **values):
    for key, value in values.items():
        field = page.locator('#'+key)
        if value is None:
            expect(field).to_have_count(0)
        else:
            expect(field).to_have_text(str(value))


def send(page, key):
    with page.expect_response(lambda r: r.request.method == 'POST') as result:
        page.locator('#'+key).click()
    assert result.value.status == 302, (result.value.status, key)
    receipt = result.value.headers['x-receipt']
    expect(page.locator('main')).to_contain_text(receipt)
    return receipt


def journey(db, sender, receiver, review, lot, end):
    visit(sender,lot)
    verify(sender,target=None,stock=10,owned=10,transit=0,moved=0)
    send(sender,'dispatch')
    verify(sender,stock=0,owned=10,transit=10,moved=0,accept=None)
    visit(receiver,lot)
    verify(receiver,source=None,dispatch=None,transit=10)
    first = send(receiver,'accept')
    verify(receiver,source=None,transit=2,moved=8)
    visit(review,lot)
    verify(review,stock=0,owned=2,transit=2,moved=8,correct=None,
           outgoing='8000,00' if lot=='DELTA' else '800,00',
           price={'DELTA':'10000,00','FREE':'0,00'}.get(lot,'1000,00'))
    if lot == 'UNKNOWN':
        expect(review.locator('#pending')).to_contain_text('قيمة غير معتمدة')
        verify(review,average=None,total=None,acquired=None)
    elif lot == 'SERIAL':
        verify(review,average=None,acquired='800,00')
        expect(review.locator('#target')).to_contain_text('SERIAL-01 · 80,00')
        expect(review.locator('#target')).not_to_contain_text('SERIAL-09')
        expect(review.locator('body')).to_contain_text('SERIAL-09')
    else:
        unit = {'FREE':95, 'FIXED':125, 'COST':100, 'DELTA':1250}[lot]
        verify(review,acquired=f'{8*unit},00',total=f'{240+8*unit},00',
               average=f'{(240+8*unit)//10},0000')
    page = sender if end=='return' else receiver
    visit(page,lot)
    final = send(page,end)
    visit(review,lot)
    back = 2 if end=='return' else 0
    verify(review,owned=back,stock=back,transit=0,moved=10-back)
    expect(review.locator('main')).to_contain_text(first)
    expect(review.locator('main')).to_contain_text(final)
    assert db.execute("""SELECT count(*),count(DISTINCT piece),sum(carrying),sum(acquisition)
        FROM movement JOIN allocation USING(receipt)
        WHERE lot=%s AND action IN ('accept','later','return')""",(lot,)).fetchone() == (
            10,10,10000 if lot=='DELTA' else 1000,
            {'COST':800,'FIXED':1250,'FREE':760,'UNKNOWN':None,'SERIAL':800,'DELTA':12500}[lot])
    if lot=='SERIAL':
        expect(review.locator('#source')).to_contain_text('SERIAL-09')
        assert db.execute("""SELECT piece,carrying FROM movement JOIN allocation USING(receipt)
            WHERE lot='SERIAL' AND action='return' ORDER BY piece""").fetchall() == [
                ('SERIAL-09',85),('SERIAL-10',115)]
    if lot=='DELTA':
        target = review.locator('#target').inner_text()
        verify(review,outgoing='10000,00', price='12500,00', acquired='12500,00')
        send(review,'correct')
        verify(review,stock=0,owned=0,outgoing='10000,00',price='12500,00',moved=10,correct=None)
        assert target == review.locator('#target').inner_text()
        expect(review.locator('#diff')).to_contain_text('500,00 على PURCHASE-DELTA')
        assert db.execute("SELECT origin,delta FROM local_difference").fetchall() == [
            ('PURCHASE-DELTA',Decimal('500.00'))]
    print('PASS', lot, first, end, final)


if not MOVE_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as observer, sync_playwright() as driver:
    with driver.chromium.launch(
        executable_path=os.environ['FLOW_CHROMIUM'], args=['--no-proxy-server'],
        env={k: os.environ[k] for k in ('HOME','PATH','XDG_DATA_HOME','LANG') if k in os.environ},
    ) as browser:
        print('Arabic Chromium',browser.version,'PostgreSQL',observer.info.server_version,
              observer.info.dbname)
        a,b,c = [login(browser, name) for name in ('sender','receiver','controller')]
        assert login(browser,'outsider').goto('/P/COST/').status == 403
        for case in ('NO_DEED','NO_RIGHT','NO_APPROVAL','NO_TERM','NO_FREE'):
            visit(a,case)
            expect(a.locator('#blocked')).to_be_visible()
            verify(a,dispatch=None,stock=10,owned=10)
        for case in ('COST','FIXED','FREE','UNKNOWN','SERIAL','DELTA'):
            journey(observer,a,b,c,case,'later' if case in ('FIXED','DELTA') else 'return')

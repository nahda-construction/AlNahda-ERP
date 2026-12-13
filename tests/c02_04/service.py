"""Fixed GRNI cases only. Call inside a READ COMMITTED transaction."""
from decimal import Decimal
from hashlib import sha256
import json

from .fixtures import dossier


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


def money(quantity, price):
    return (Decimal(quantity) * Decimal(price)).quantize(Decimal('0.01'))


def classification(data):
    if data['obligor'] == 'owner':
        return None, ('وكالة بلا دين على النهضة أو دفع' if data['agent']
                      else 'حيازة فقط بلا دين على النهضة')
    if data['owner_payment']:
        return None, 'للمراجع · التزام النهضة 1080، دفع المالك لا يثبت الإبراء أو المقابل'
    if data['owner'] == 'N' and data['controlled']:
        return 'inventory', 'مخزون مملوك وتحت السيطرة'
    if data['recovery']:
        return 'recovery', 'حق استرداد مثبت من المالك'
    return None, 'للمراجع · التزام النهضة 1080، لم يثبت حق الاسترداد'


def locked(db, lot, actor):
    # Serialize all allocations of this order, including bills covering both GRNs.
    row = db.execute("SELECT evidence::text FROM sample WHERE lot=%s FOR UPDATE", (lot,)).fetchone()
    if not row:
        raise Denied
    person = db.execute("""SELECT duty FROM auth_user u JOIN gate g ON g.actor=u.username
        WHERE username=%s AND is_active AND enabled AND project='P' FOR SHARE OF u,g""",
                        (actor,)).fetchone()
    if not person:
        raise Denied
    periods = {p for p, active in db.execute(
        "SELECT period,opened FROM window_grni ORDER BY period FOR SHARE") if active}
    data = json.loads(row[0])
    if data != dossier(lot):
        raise Conflict
    return data, person[0], periods


def plan(data, doc, periods, available):
    debit, label = classification(data)
    if not debit:
        return label, []
    if doc in data['sources']:
        item = data['sources'][doc]
        if item['period'] not in periods:
            return 'فترة الاستلام مقفلة', []
        return '', [(doc, item['accepted'], money(item['accepted'], item['price']), debit, 'GRNI')]
    bill = data['invoices'][doc]
    if not bill['approved']:
        return 'غير معتمدة', []
    if bill['period'] not in periods:
        return 'فترة الفاتورة مقفلة', []
    if any(bill[k] != data[k] for k in ('supplier', 'unit', 'currency')):
        return 'اختلاف المورد أو الوحدة أو العملة', []
    lines = []
    delta = Decimal(0)
    covered = False
    for source, qty in sorted(bill['parts'].items()):
        item = data['sources'].get(source)
        if not item:
            return 'اختلاف المصدر', []
        if qty > item['accepted'] or qty <= 0:
            return 'اختلاف الكمية', []
        if source not in available:
            return 'لم يثبت الاستلام غير المفوتر', []
        if qty > available[source]:
            covered = True
        amount = money(qty, item['price'])
        delta += money(qty, bill['price']) - amount
        lines.append((source, qty, amount, 'GRNI', 'AP'))
    if delta:
        return f'فرق {delta} جنيه للمحاسب على نفس المصدر دون ترحيل', []
    if covered:
        return 'الجزء مسوى أو يتجاوز المتبقي', []
    return '', lines


def snapshot(db, lot, actor):
    data, duty, periods = locked(db, lot, actor)
    events = db.execute("""SELECT document,phase,actor,digest,receipt::text,recorded
        FROM decision WHERE lot=%s ORDER BY recorded""", (lot,)).fetchall()
    history = {(doc, phase): (who, digest, receipt)
               for doc, phase, who, digest, receipt, _ in events}
    available = {}
    balance = payable = Decimal('0.00')
    ledger = db.execute("""SELECT document,source,quantity,amount,debit,credit
        FROM pair JOIN decision USING(receipt) WHERE lot=%s ORDER BY recorded,source""",
                        (lot,)).fetchall()
    for _, source, qty, amount, _, credit in ledger:
        sign = 1 if credit == 'GRNI' else -1
        available[source] = available.get(source, 0) + sign * qty
        balance += sign * amount
        if credit == 'AP':
            payable += amount
    sub = db.execute("""SELECT coalesce(sum(s.amount),0.00) FROM supplier_item s
        JOIN pair p USING(company,effect,origin,part) JOIN decision d USING(receipt)
        WHERE d.lot=%s AND s.supplier=%s""", (lot, data['supplier'])).fetchone()[0]
    if sub != payable:
        raise Conflict
    cards = []
    for doc, item in (data['sources'] | data['invoices']).items():
        prepared = history.get((doc, 'prepare'))
        posted = history.get((doc, 'post'))
        digest = sha256(json.dumps([lot, doc, data], sort_keys=True).encode()).hexdigest()
        if prepared and prepared[1] != digest:
            raise Conflict
        reason, lines = plan(data, doc, periods, available)
        phase = 'post' if prepared else 'prepare'
        cards.append(dict(doc=doc, origin=doc if 'accepted' in item else lot + '-' + doc,
                          item=item, phase=phase, digest=digest, posted=posted,
                          prepared=prepared, reason='' if posted else reason, lines=lines,
                          allowed=not (posted or reason) and duty == phase))
    return dict(lot=lot, actor=actor, cards=cards, history=history, data=data, events=events,
                label=classification(data)[1], balance=balance, payable=payable, sub=sub,
                available=available, ledger=ledger, duty=duty)


def act(db, lot, actor, form):
    if set(form) != {'doc', 'phase', 'digest'}:
        raise ValueError
    with db.transaction():
        state = snapshot(db, lot, actor)
        phase, doc = form['phase'], form['doc']
        if phase != state['duty']:
            raise Denied
        card = next((c for c in state['cards'] if c['doc'] == doc), None)
        if not card or card['digest'] != form['digest']:
            raise Conflict
        previous = state['history'].get((doc, phase))
        if previous:
            return previous[2]
        if not card['allowed'] or not card['lines']:
            raise Conflict
        if phase == 'post' and card['prepared'][0] == actor:
            raise Denied
        receipt = db.execute("""INSERT INTO decision(lot,document,phase,digest,actor)
            VALUES (%s,%s,%s,%s,%s) RETURNING receipt::text""",
                             (lot, doc, phase, form['digest'], actor)).fetchone()[0]
        if phase == 'post':
            data = state['data']
            for source, qty, amount, debit, credit in card['lines']:
                effect = 'invoice' if credit == 'AP' else 'receipt'
                key = (data['company'], effect, card['origin'], source)
                db.execute("""INSERT INTO pair(company,effect,origin,part,supplier,receipt,
                    source,quantity,amount,debit,credit) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (*key, data['supplier'], receipt, source, qty, amount, debit, credit))
                if effect == 'invoice':
                    db.execute("INSERT INTO supplier_item VALUES (%s,%s,%s,%s,%s,%s)",
                               (*key, data['supplier'], amount))
        return receipt

"""Append-only transfer effects. Every pair of groups belongs to one lab dossier."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json

from .fixtures import CASES, dossier


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


ACTIONS = {
    'dispatch': ('sender', 'إرسال العشر إلى العبور'),
    'accept': ('receiver', 'قبض الثماني ونقل حقها'),
    'later': ('receiver', 'قبض لاحق للوحدتين'),
    'return': ('sender', 'تأكيد استرداد وحدتي العبور'),
    'correct': ('review', 'إثبات فرق المصدر محليًا'),
}
ACCESS = {'sender': 'PA', 'receiver': 'PB', 'review': 'PA+PB'}


def locked(db, lot, actor):
    if lot not in CASES:
        raise Denied
    raw = db.execute("SELECT dossier::text FROM transfer WHERE lot=%s FOR UPDATE", (lot,)).fetchone()
    right = db.execute("""SELECT duty,scope FROM mandate m JOIN auth_user u ON m.actor=u.username
        WHERE actor=%s AND enabled AND is_active FOR SHARE OF m,u""", (actor,)).fetchone()
    if not right or right[0] not in ACCESS or ACCESS[right[0]] != right[1]:
        raise Denied
    if not raw or json.loads(raw[0]) != dossier(lot):
        raise Conflict
    return json.loads(raw[0]), right[0]


def eligible(d):
    return (d['company_approval'] and d['deed'] and d['contract'] and d['conditions']
            and d['source']['title'] and d['target']['title']
            and d['source']['owner'] != d['target']['owner']
            and (d['agreed'] > 0 or d['free_allowed']))


def costs(d):
    if d['method'] == 'specific':
        return {unit: Decimal(price) for unit, price in sorted(d['units'].items())}
    count = sum(q for q, _ in d['pool'])
    average = sum(Decimal(q)*p for q, p in d['pool']) / count
    return {f"{d['material']}-slot-{i}": average for i in range(count)}


def incoming(d, cost):
    if not d['certificate']:
        return None
    return {'cost': cost, 'agreed': d['agreed'], 'certificate': d['certified_cost']}.get(d['basis'])


def signature(d, action, prior):
    return sha256(json.dumps([d, action, prior], sort_keys=True).encode()).hexdigest()


def history(db, lot):
    return db.execute("""SELECT action,step,fingerprint,receipt::text,actor,evidence FROM movement
        WHERE lot=%s ORDER BY step""", (lot,)).fetchall()


def permitted(d, actions):
    if not eligible(d):
        return []
    if not actions:
        return ['dispatch']
    if actions == ['dispatch']:
        return ['accept']
    if actions == ['dispatch','accept']:
        return ['later','return']
    if actions == ['dispatch','accept','later'] and d['correction']:
        return ['correct']
    return []


def act(db, lot, actor, form):
    if set(form) != {'action','digest'} or form['action'] not in ACTIONS:
        raise ValueError
    action = form['action']
    with db.transaction():
        d, duty = locked(db, lot, actor)
        if duty != ACTIONS[action][0]:
            raise Denied
        previous = history(db, lot)
        for name, _, fingerprint, receipt, _, _ in previous:
            if name == action:
                if form['digest'] != fingerprint:
                    raise Conflict
                return receipt
        step = len(previous) + 1
        actions = [r[0] for r in previous]
        if action not in permitted(d, actions) or form['digest'] != signature(d, action, actions):
            raise Conflict
        receipt = db.execute("""INSERT INTO movement(lot,step,action,evidence,fingerprint,actor)
            VALUES (%s,%s,%s,%s,%s,%s) RETURNING receipt::text""",
                             (lot, step, action, lot+'-'+action, form['digest'], actor)).fetchone()[0]
        if action == 'correct':
            db.execute("INSERT INTO local_difference VALUES (%s,%s,%s)",
                       (d['origin'], receipt, d['correction']))
            return receipt
        units = list(costs(d).items())
        if action == 'accept':
            units = units[:8]
        elif action != 'dispatch':
            units = units[8:]
        for piece, cost in units:
            owned = action in ('accept','later')
            db.execute("INSERT INTO allocation VALUES (%s,%s,%s,%s,%s)",
                       (receipt, piece, cost, d['agreed'] if owned else None,
                        incoming(d, cost) if owned else None))
        return receipt


def snapshot(db, lot, actor):
    d, duty = locked(db, lot, actor)
    records = history(db, lot)
    steps = [r[0] for r in records]
    entries = db.execute("""SELECT action,piece,carrying,consideration,acquisition
        FROM movement JOIN allocation USING(receipt) WHERE lot=%s ORDER BY step,piece""",
                         (lot,)).fetchall()
    source = costs(d)
    transit = {}
    target = {}
    outgoing = paid_basis = Decimal('0.00')
    for action, piece, cost, price, acquisition in entries:
        if action == 'dispatch':
            transit[piece] = source.pop(piece)
        elif action == 'return':
            source[piece] = transit.pop(piece)
        else:
            transit.pop(piece)
            target[piece] = acquisition
            outgoing += cost
            paid_basis += price
    pending = None in target.values()
    total = None if pending else sum(target.values(), Decimal('0.00'))
    count = len(target) + len(d['opening'])
    balance = None if pending else total + sum(d['opening'])
    average = None
    if not pending and d['method'] == 'average' and count:
        average = (balance/count).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP)
    show_a, show_b = duty != 'receiver', duty != 'sender'
    diff = db.execute("SELECT delta FROM local_difference WHERE origin=%s", (d['origin'],)).fetchone()
    return dict(lot=lot, actor=actor, show_a=show_a, show_b=show_b, specific=d['method']=='specific',
                ref=d['ref'], deed=d['deed'], contract=d['contract'], approval=d['company_approval'],
                basis=d['basis'], certificate=d['certificate'], blocked=not eligible(d),
                role=duty, pending=pending, series=target, source=source, transit=transit,
                a_owned=len(source)+len(transit), a_balance=sum(source.values(), Decimal('0.00')),
                in_transit=sum(transit.values(), Decimal('0.00')), moved=len(target),
                outgoing=outgoing, price=paid_basis, acquired=total, b_count=count, b_balance=balance,
                average=average, origin=d['origin'], difference=diff[0] if diff else None,
                events=[(ACTIONS[name][1], who, proof, receipt)
                        for name, _, _, receipt, who, proof in records],
                forms=[(key, ACTIONS[key][1], signature(d,key,steps))
                       for key in permitted(d,steps) if ACTIONS[key][0]==duty])

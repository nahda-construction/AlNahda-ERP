"""Closed evidence sets. Each batch is an independent synthetic employer."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from .fixtures import BATCHES, SCOPE, evidence

FLOW = {
    'single': ('time','تسجيل الحضور الفردي'),
    'group': ('time','تسجيل المجموعة'),
    'issue': ('payroll','تسجيل شاهد السلفة'),
    'prepare': ('payroll','إعداد الكشف'),
    'review': ('review','تأكيد المراجعة'),
    'approve': ('approve','اعتماد وتوزيع التكلفة'),
    'refund': ('payroll','تسجيل شاهد رد باقي السلفة'),
    'refer': ('payroll','إحالة إلى المحاسبة والمدفوعات'),
    'notice': ('payroll','إثبات إشعار دفع محاكى'),
}
METHOD = {'hour':'ساعة','day':'يوم','piece':'قطعة','month':'شهر'}


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


def require(ok):
    if not ok:
        raise Conflict


def calculate(data):
    seen = set()
    proofs = set()
    weights = defaultdict(lambda: defaultdict(int))
    gross = defaultdict(Decimal)
    days = defaultdict(int)
    for row in data['individual'] + data['group']:
        worker = row['worker']
        person = data['staff'][worker]
        require(person['relation'] != 'مقاول' and row.get('attested'))
        require(row.get('evidence') and row['evidence'] not in proofs)
        proofs.add(row['evidence'])
        rate = data['rules'].get(worker)
        require(rate and rate.get('version') and rate.get('amount') is not None)
        require(rate['approved'] and rate['start'] <= row['day'] <= rate['end'])
        key = worker, row['day'], row['shift']
        require(key not in seen)
        seen.add(key)
        method = rate['method']
        hours, extra, output = row['hours'], row['overtime'], row['accepted']
        if row['absent']:
            require(hours == extra == output == 0 and not row['split'] and rate.get('absent_pay') == 0)
            continue
        require(hours>0 and extra>=0 and (output>0) == (method=='piece'))
        require(sum(row['split'].values()) == (output if method=='piece' else hours+extra))
        for target, quantity in row['split'].items():
            require(quantity>0 and (target=='ADMIN' or target.split('/')[0] in person['history']))
            weights[worker][target] += quantity
        days[worker] += 1
        factor = {'hour':hours,'day':1,'piece':output,'month':0}[method]
        gross[worker] += Decimal(rate['amount']) * factor
        if extra:
            require(rate.get('extra') is not None)
            gross[worker] += Decimal(extra)*rate['extra']

    advance = data['advance']
    require(advance['offset']+advance['refund'] == advance['issue'])
    lines = []
    for worker, split in sorted(weights.items()):
        rule = data['rules'][worker]
        if rule['method']=='month':
            require(days[worker] == data['month_days'])
            gross[worker] += Decimal(rule['amount'])
        amount = gross[worker]
        offset = advance['offset'] if worker == advance['worker'] else 0
        require(rule.get('deduction') is not None)
        net = amount - rule['deduction'] - offset
        require(net >= 0)
        allocation = []
        for target, qty in sorted(split.items()):
            share = amount*qty/sum(split.values())
            # The authorised examples divide exactly. No implied rounding rule.
            require(share == share.quantize(Decimal('.01')))
            allocation.append((target,qty,share))
        require(sum(x[2] for x in allocation) == amount)
        lines.append(dict(worker=worker,rule=rule,method=METHOD[rule['method']],gross=amount,
                          offset=offset,net=net,allocation=allocation))
    return lines


def lock(db,batch,actor):
    if batch not in BATCHES:
        raise Denied
    raw = db.execute("SELECT evidence::text FROM cycle WHERE batch=%s FOR UPDATE",(batch,)).fetchone()
    right = db.execute("""SELECT duty FROM right_lab r JOIN auth_user u ON r.actor=u.username
        WHERE actor=%s AND enabled AND is_active AND scope @> %s::text[] FOR SHARE OF r,u""",
                       (actor,SCOPE)).fetchone()
    if not right:
        raise Denied
    require(raw and json.loads(raw[0]) == evidence(batch))
    return json.loads(raw[0]),right[0]


def fingerprint(batch,data):
    return sha256(json.dumps([batch,data],sort_keys=True).encode()).hexdigest()


def events(db,batch):
    return db.execute("""SELECT action,actor,receipt::text,proof FROM step
        WHERE batch=%s ORDER BY array_position(%s::text[],action)""", (batch,list(FLOW))).fetchall()


def balances(db,batch):
    return dict(db.execute("SELECT person,sum(amount) FROM advance WHERE batch=%s GROUP BY person",
                           (batch,)).fetchall())


def actual(db,batch):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT evidence::text FROM attendance WHERE batch=%s ORDER BY person,work_day,shift",
        (batch,))]


def act(db,batch,actor,form):
    require(set(form)=={'action','digest'} and form['action'] in FLOW)
    action = form['action']
    with db.transaction():
        data,duty = lock(db,batch,actor)
        if duty != FLOW[action][0]:
            raise Denied
        digest = fingerprint(batch,data)
        require(digest == form['digest'])
        past = events(db,batch)
        for name,who,receipt,proof in past:
            require(proof == digest)
            if name == action:
                return receipt
        require([e[0] for e in past] == list(FLOW)[:list(FLOW).index(action)])
        if action in ('review','approve') and any(actor==who for _,who,_,_ in past):
            raise Denied
        if action not in ('single','group'):
            expected = sorted(data['individual']+data['group'],
                              key=lambda r:(r['worker'],r['day'],r['shift']))
            require(actual(db,batch)==expected)
        if action != 'single':
            lines = calculate(data)
        receipt = db.execute("""INSERT INTO step(batch,action,proof,actor)
            VALUES (%s,%s,%s,%s) RETURNING receipt::text""",(batch,action,digest,actor)).fetchone()[0]
        adv = data['advance']
        if action in ('single','group'):
            for r in data['individual' if action=='single' else 'group']:
                db.execute("INSERT INTO attendance VALUES (%s,%s,%s,%s,%s,%s)",
                           (receipt,batch,r['worker'],r['day'],r['shift'],Jsonb(r)))
        if action in ('issue','approve','refund'):
            kind = 'offset' if action=='approve' else action
            change = adv[kind] if kind=='issue' else -adv[kind]
            require(balances(db,batch).get(adv['worker'],0)+change >= 0)
            db.execute("INSERT INTO advance VALUES (%s,%s,%s,%s,%s)",
                       (receipt,batch,adv['worker'],kind,change))
        if action=='approve':
            for line in lines:
                rule = line['rule']
                db.execute("""INSERT INTO wage(receipt,batch,person,basis,rate_version,gross,
                    deduction,recovered) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (receipt,batch,line['worker'],rule['method'],rule['version'],
                            line['gross'],rule['deduction'],line['offset']))
                for target,weight,amount in line['allocation']:
                    db.execute("INSERT INTO distribution VALUES (%s,%s,%s,%s,%s)",
                               (batch,line['worker'],target,weight,amount))
        if action=='refer':
            approval = next(r[2] for r in past if r[0]=='approve')
            db.execute("""INSERT INTO referral SELECT %s,%s,%s,jsonb_agg(to_jsonb(w) ORDER BY person)
                FROM wage w WHERE batch=%s AND receipt=%s""",(receipt,approval,batch,batch,approval))
        return receipt


def snapshot(db,batch,actor):
    data,duty = lock(db,batch,actor)
    past = events(db,batch)
    actions = [e[0] for e in past]
    key = list(FLOW)[len(past)] if len(past)<len(FLOW) else None
    pay_view = duty != 'time'
    lines = calculate(data) if pay_view and 'issue' in actions else []
    due = balances(db,batch)
    for line in lines:
        line['balance'] = due.get(line['worker'],0)
    return dict(batch=batch,actor=actor,staff=data['staff'],attendance=actual(db,batch),
                lines=lines,gross=sum(x['gross'] for x in lines),net=sum(x['net'] for x in lines),
                digest=fingerprint(batch,data),key=key,button=FLOW[key][1] if key else '',
                allowed=key and FLOW[key][0]==duty,approved='approve' in actions,
                history=[(FLOW[name][1],who,receipt) for name,who,receipt,_ in past])

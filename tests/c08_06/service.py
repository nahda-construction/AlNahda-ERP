"""Sealed fleet exercises with a single ordered writer per isolated training company."""
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from .domain import Conflict, capacity, hours, metrics, reconcile, require
from .fixtures import BATCHES, SCOPE, dossier

FLOW = {
    'plan': ('plan','فحص الاحتياج والتعارض',()),
    'first': ('run','تسجيل تكليف الشرق وتشغيل الحفارة',('A',)),
    'stop': ('run','توثيق العطل والإصلاح والصيانة',('FAULT','FIX','MT')),
    'move': ('run','نقل الحفارة إلى الغرب',('MOVE',)),
    'second': ('run','تسجيل تكليف الغرب وتشغيل الحفارة',('B',)),
    'rent': ('run','إثبات تشغيل المستأجر وصيانته',('H','HM','D','M','L')),
    'issue': ('tools','تسليم العهدة وصرف المستهلك',()),
    'return': ('tools','إثبات رد الأداة',()),
    'allocate': ('cost','توزيع الاستخدام ومطابقة الأصول',()),
    'compare': ('plan','مطابقة الكميات والإنتاجية',()),
}


class Denied(Exception):
    pass


def locked(db,batch,actor):
    if batch not in BATCHES:
        raise Denied
    raw = db.execute("SELECT dossier::text FROM fleet WHERE batch=%s FOR UPDATE",(batch,)).fetchone()
    role = db.execute("""SELECT duty FROM mandate m JOIN auth_user u ON u.username=m.actor
        WHERE actor=%s AND enabled AND is_active AND scope @> %s::text[] FOR SHARE OF m,u""",
                      (actor,SCOPE)).fetchone()
    if not role:
        raise Denied
    require(raw and json.loads(raw[0])==dossier(batch))
    return json.loads(raw[0]),role[0]


def digest(d,key):
    return sha256(json.dumps([d,key],sort_keys=True).encode()).hexdigest()


def events(db,batch):
    return db.execute("""SELECT action,actor,proof,receipt::text FROM event
        WHERE batch=%s ORDER BY array_position(%s::text[],action)""",(batch,list(FLOW))).fetchall()


def record(db,batch,receipt,code,row):
    # All writers hold the fleet lock before reading rights and querying intervals.
    require(row['attested'] and row['version'] and 0<=row['idle']<=hours(row))
    require(not db.execute("""SELECT 1 FROM logbook WHERE batch=%s AND asset=%s
        AND span && tsrange(%s::timestamp,%s::timestamp,'[)')""",
                           (batch,row['asset'],row['start'],row['end'])).fetchone())
    db.execute("""INSERT INTO logbook VALUES (%s,%s,%s,%s,%s,%s,%s,
        tsrange(%s::timestamp,%s::timestamp,'[)'))""",
               (batch,code,receipt,row['asset'],row['kind'],row['project'],row['item'],
                row['start'],row['end']))


def charges(db,batch):
    return dict(db.execute('SELECT code,amount FROM charge WHERE batch=%s',(batch,)).fetchall())


def act(db,batch,actor,form):
    require(set(form)=={'action','digest'} and form['action'] in FLOW)
    action = form['action']
    with db.transaction():
        d,duty = locked(db,batch,actor)
        if FLOW[action][0]!=duty:
            raise Denied
        proof = digest(d,action)
        require(proof==form['digest'])
        past = events(db,batch)
        for key,_,stored,receipt in past:
            require(stored==digest(d,key))
            if key==action:
                return receipt
        require([r[0] for r in past]==list(FLOW)[:list(FLOW).index(action)])
        receipt = db.execute("""INSERT INTO event(batch,action,evidence,actor,proof)
            VALUES (%s,%s,%s,%s,%s) RETURNING receipt::text""",
                             (batch,action,batch+'-'+action,actor,proof)).fetchone()[0]
        if action=='plan':
            capacity(d)
        for code in FLOW[action][2]:
            record(db,batch,receipt,code,d['logs'][code])
        kit = d['kit']
        if action in ('issue','return'):
            holder = kit['person'] if action=='issue' else 'المخزن'
            db.execute("INSERT INTO tools VALUES (%s,%s,%s,%s,%s,1,%s)",
                       (batch,receipt,kit['tool'],action,holder,kit['value']))
            if action=='issue':
                db.execute("INSERT INTO tools VALUES (%s,%s,%s,'consume',%s,%s,%s)",
                           (batch,receipt,kit['consumable'],kit['location'],kit['qty'],
                            kit['qty']*kit['unit_cost']))
        if action=='allocate':
            require(set(d['logs'])=={r[0] for r in db.execute(
                'SELECT code FROM logbook WHERE batch=%s',(batch,))})
            for asset,book in sorted(reconcile(d).items()):
                for c in book['components']:
                    db.execute("INSERT INTO component VALUES (%s,%s,%s,%s,%s,%s,%s)",
                               (batch,receipt,c['source'],asset,c['kind'],c['included'],c['amount']))
                for code,amount in book['shares'].items():
                    db.execute("INSERT INTO charge VALUES (%s,%s,%s,%s)",(batch,code,receipt,amount))
        if action=='compare':
            result = metrics(d,charges(db,batch))
            for code in ('A','B'):
                rows = [r for r in result if r['code']==code]
                db.execute("INSERT INTO comparison VALUES (%s,%s,%s,%s,%s)",
                           (batch,code,receipt,rows[0]['measure'],Jsonb(rows)))
        return receipt


def snapshot(db,batch,actor):
    data,duty = locked(db,batch,actor)
    past = events(db,batch)
    steps = [r[0] for r in past]
    key = list(FLOW)[len(steps)] if len(steps)<len(FLOW) else None
    logs = []
    amounts = charges(db,batch)
    for step in steps:
        for code in FLOW[step][2]:
            row = data['logs'][code]
            time = hours(row)
            logs.append(dict(row,ref=code,time=time,days=int(row['kind']=='run'),
                             productive=time-row['idle'] if row['kind']=='run' else 0,
                             cost=amounts.get(code)))
    if 'move' in steps:
        data['machines']['EX']['site']='غرب'
    summaries = [row for (raw,) in db.execute(
        'SELECT metrics::text FROM comparison WHERE batch=%s ORDER BY code',(batch,))
                 for row in json.loads(raw)]
    tools = db.execute("""SELECT tool,movement,holder,quantity,value FROM tools
        WHERE batch=%s ORDER BY array_position(ARRAY['issue','consume','return'],movement)""",
                       (batch,)).fetchall()
    return dict(actor=actor,data=data,logs=logs,needs=capacity(data) if steps else [],
                books=reconcile(data) if 'allocate' in steps else {},tools=tools,metrics=summaries,
                events=[(FLOW[name][1],who,receipt) for name,who,_,receipt in past],
                key=key,title=FLOW[key][1] if key else '',allowed=key and FLOW[key][0]==duty,
                digest=digest(dossier(batch),key))

"""Versioned synthetic December records. Times are whole local hours in Cairo."""
from psycopg.types.json import Jsonb

BATCHES = ('DEC','WAIT','ROLLBACK','RACE','OVERLAP')
SCOPE = ['PA','PB']


def dossier(batch):
    def at(day,hour):
        return f'2026-12-{day:02}T{hour:02}:00'

    def slot(asset,project,item,kind,day,start,end,idle=0):
        return dict(asset=asset,project=project,item=item,kind=kind,start=at(day,start),
                    end=at(day,end),idle=idle,attested=True,version=1)

    def asset(name,spec,method,rate,day,until):
        return dict(name=name,spec=spec,owner='النهضة' if method=='internal' else 'مؤجر',
                    method=method,rate=rate,site='شرق',status='جاهزة',
                    start=at(day,0),end=until,version='DEC-v2-'+method,approved=True)

    machines = {
        'EX': asset('حفارة','20 طن','internal',200,1,'2027-01-01T00:00'),
        'HR': asset('رافعة','5 طن','hour',200,5,at(6,0)),
        'DY': asset('سيارة نقل','3 طن','day',900,6,at(7,0)),
        'MO': asset('مولد','50 ك.ف.أ','month',3000,1,'2027-01-01T00:00'),
        'LS': asset('خلاطة','2 م³','fixed',1400,7,at(8,0)),
    }
    logs = {
        'A':slot('EX','PA','W1','run',1,8,14,1),
        'FAULT':slot('EX','PA','W1','fault',1,14,15),
        'FIX':slot('EX','PA','W1','repair',1,15,17),
        'MT':slot('EX','PA','W1','maintenance',2,8,10),
        'MOVE':slot('EX','PB','W2','transfer',2,10,12),
        'B':slot('EX','PB','W2','run',2,12,16),
        'H':slot('HR','PA','W1','run',5,8,18),
        'HM':slot('HR','PA','W1','maintenance',5,18,19),
        'D':slot('DY','PA','W1','run',6,8,16),
        'M':slot('MO','PA','W1','run',6,9,17),
        'L':slot('LS','PA','W1','run',7,8,14),
    }
    for code in ('A','B'):
        logs[code].update(activity='ACT-'+code, unit='م³', code=code)
    # Independent plan and survey records, not projected from the run log.
    def reference(key,project,item,day,start,end):
        return dict(activity='ACT-'+key,project=project,item=item,asset='EX',unit='م³',
                    start=at(day,start),end=at(day,end),code=key)
    plan = {
        'A':dict(reference('A','PA','W1',1,8,14),quantity=60,hours=6,budget=1200),
        'B':dict(reference('B','PB','W2',2,12,16),quantity=32,hours=4,budget=640),
    }
    measures = {
        'A':dict(reference('A','PA','W1',1,8,14),quantity=48,ref='SURVEY-A',accepted=True),
        'B':dict(reference('B','PB','W2',2,12,16),quantity=40,ref='SURVEY-B',accepted=True),
    }
    needs = [
        dict(reference('X','PB','W2',1,10,12),count=1),
        dict(reference('Y','PA','W1',1,10,12),count=1),
        dict(reference('Z','PA','W1',2,8,9),count=1),
        dict(reference('F','PB','W2',2,16,17),count=1),
    ]
    components = []
    for machine in machines:
        for kind,value in [('fuel',500 if machine in ('EX','HR') else 100),
                           ('operator',400),('transport',100),('mobilization',100)]:
            components.append(dict(asset=machine,kind=kind,source=machine+'-'+kind,
                                   included=not (machine=='HR' and kind=='fuel'),amount=value))
    for machine,kind,key,value in [('EX','maintenance','MT',100),('EX','repair','FIX',100),
                                   ('EX','depreciation','DEP',600),('HR','maintenance','HM',100)]:
        components.append(dict(asset=machine,kind=kind,source=key,included=True,amount=value))
    return dict(period=batch+'-2026-12',machines=machines,logs=logs,components=components,
                plan=dict(id='SCHEDULE-2',signed=True,issued='2026-11-27',version=2,
                          items=plan,needs=needs),
                survey=dict(id='SURVEY-3',signed=True,issued='2026-12-03',version=3,
                            plan_version=2,items=measures),
                kit=dict(tool='DRILL-1',value=600,person='أمين الموقع',location='PA/W1',
                         consumable='DISC-1',qty=3,unit_cost=10))


def seed_register(db):
    for user,role in [('planner','plan'),('operator','run'),('keeper','tools'),
                      ('analyst','cost'),('outsider','run')]:
        db.execute("INSERT INTO mandate(actor,duty,scope) VALUES (%s,%s,%s)",
                   (user,role,SCOPE if user!='outsider' else ['PA']))
    for batch in BATCHES:
        db.execute('INSERT INTO fleet(batch,dossier) VALUES (%s,%s)',(batch,Jsonb(dossier(batch))))

"""Pre-attested work and synthetic rates. No operating payroll formula."""
from psycopg.types.json import Jsonb

SCOPE = ['PA','PB','ADMIN']
BATCHES = ('DEC','RACE','WAIT','FAIL','MISSING','DUP','VENDOR')


def evidence(batch):
    def person(name, relation, job, projects):
        return dict(name=name, relation=relation, job=job, history=projects)

    def rate(method, amount, extra=0, deduction=0):
        return dict(method=method, amount=amount, extra=extra, deduction=deduction,
                    version='LAB-DEC-v2-'+method, start='2026-12-01', end='2026-12-31',
                    approved=True, absent_pay=0)

    def day(worker, date, shift, hours, split, overtime=0, output=0, absent=False):
        return dict(worker=worker, day=f'2026-12-{date:02}', shift=shift, hours=hours,
                    overtime=overtime, absent=absent, accepted=output, split=split,
                    evidence=f'{batch}-{worker}-{date}-v1', attested=True)

    staff = {
        'H': person('هادي','مؤقت','فني',['PA','PB']),
        'D': person('دينا','يومي','تشطيبات',['PA']),
        'M': person('مها','دائم','مهندسة',['PA','PB']),
        'P': person('باسم','مؤقت','تركيب',['PA','PB']),
        'X': person('مقاول تجريبي','مقاول','إحالة لوحدة المقاولين',[]),
    }
    rules = {'H': rate('hour',100), 'D': rate('day',300,50,20),
             'M': rate('month',3000), 'P': rate('piece',80)}
    individual = [day('H',1,'صباحية ممتدة',10,{'PA/01':4,'PA/02':2,'PB/01':2,'ADMIN':2})]
    group = [day('D',1,'مسائية',8,{'PA/02':10},overtime=2),
             day('D',2,'صباحية',0,{},absent=True),
             day('P',1,'صباحية',8,{'PA/01':3,'PB/01':2},output=5)]
    # Entire synthetic monthly roster. One fixed salary, not a daily multiplier.
    for i in range(1,21):
        target = 'PA/01' if i<=10 else 'PB/01' if i<=15 else 'ADMIN'
        group.append(day('M',i,'صباحية',8,{target:8}))
    if batch == 'DUP':
        group.append(individual[0])
    if batch == 'MISSING':
        del rules['D']['extra']
    if batch == 'VENDOR':
        group.append(day('X',1,'مسائية',8,{'PA/01':8}))
    return dict(staff=staff,rules=rules,individual=individual,group=group,month_days=20,
                advance=dict(worker='D',issue=150,offset=100,refund=50,id=batch+'-ADV-1'))


def seed_register(db):
    for actor,duty in [('clerk','time'),('reviewer','review'),('manager','approve'),
                       ('payroll','payroll'),('outsider','approve')]:
        db.execute("INSERT INTO right_lab(actor,duty,scope) VALUES (%s,%s,%s)",
                   (actor,duty,SCOPE if actor!='outsider' else ['PA']))
    for batch in BATCHES:
        db.execute("INSERT INTO cycle(batch,evidence) VALUES (%s,%s)",(batch,Jsonb(evidence(batch))))

"""PG18 rollback, coverage and reservation ordering. All parties are fixtures."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep

from psycopg.errors import CheckViolation

from .domain import Conflict, capacity, metrics, reconcile
from .fixtures import dossier
from .service import FLOW, Denied, act, digest, locked, record
from .setup import FLEET_SETUP, connect

ACTORS = {'plan':'planner','run':'operator','cost':'analyst','tools':'keeper'}


def message(batch,action):
    return dict(action=action,digest=digest(dossier(batch),action))


def send(db,batch,action):
    return act(db,batch,ACTORS[FLOW[action][0]],message(batch,action))


def reject(error,fn,*args):
    try:
        fn(*args)
    except error:
        return
    raise AssertionError('Unexpected success')


def domain_checks():
    for field,bad in [('project','PB'),('activity','X'),('item','W2'),('start','2026-12-01T09:00'),
                      ('unit','م²'),('accepted',False),('quantity',0),('ref','')]:
        d = dossier('DEC')
        d['survey']['items']['A'][field] = bad
        reject(Conflict,metrics,d,{'A':1200,'B':800})
    d = dossier('DEC')
    d['survey']['plan_version']=1
    reject(Conflict,metrics,d,{'A':1200,'B':800})
    d = dossier('DEC')
    d['plan']['signed']=False
    reject(Conflict,capacity,d)
    d = dossier('DEC')
    d['plan']['items']['A']['hours']=0
    reject(Conflict,metrics,d,{'A':1200,'B':800})
    for kind,channel in [('operator','payroll'),('fuel','expense')]:
        d = dossier('DEC')
        source = next(c for c in d['components'] if c['asset']=='EX' and c['kind']==kind)
        d['components'].append(dict(source,included=False,channel=channel))
        reject(Conflict,reconcile,d)
    d = dossier('DEC')
    d['components'] = [c for c in d['components'] if c['source']!='HM']
    reject(Conflict,reconcile,d)
    d = dossier('DEC')
    d['machines']['HR']['version']=''
    reject(Conflict,reconcile,d)
    d = dossier('DEC')
    d['machines']['HR']['end']='2026-12-05T17:00'
    reject(Conflict,reconcile,d)
    print('PASS evidence linkage, units, versions, denominators, operator and fuel coverage')


def counts(db,batch):
    return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE batch=%s",(batch,)).fetchone()[0]
                 for table in ('event','logbook','charge','component','comparison'))


def concurrent(pool,action):
    ready = Barrier(2,timeout=5)

    def submit():
        with connect(True) as db:
            ready.wait()
            return send(db,'RACE',action)
    a,b = [pool.submit(submit) for _ in range(2)]
    assert a.result()==b.result()
    return a.result()


def test_overlap(pool):
    # Two independently received requests for overlapping slots of the same asset.
    start = Barrier(2,timeout=5)

    def assign(code):
        with connect(True) as db:
            start.wait()
            try:
                with db.transaction():
                    data,_ = locked(db,'OVERLAP','operator')
                    receipt = db.execute("""INSERT INTO event(batch,action,evidence,actor,proof)
                        VALUES ('OVERLAP',%s,%s,'operator',%s) RETURNING receipt""",
                                         (code,code,digest(data,code))).fetchone()[0]
                    row = data['logs']['A'].copy()
                    if code=='SECOND':
                        row.update(project='PB',item='W2',start='2026-12-01T10:00')
                    record(db,'OVERLAP',receipt,code,row)
                return True
            except Conflict:
                return False
    assert sum(pool.map(assign,['FIRST','SECOND']))==1


def run(admin,db,pool):
    assert db.execute("SELECT current_user").fetchone()[0]=='fleet_web'
    for t in ('event','logbook','charge','component','tools','comparison'):
        assert not db.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",(t,)).fetchone()[0]
    test_overlap(pool)
    assert counts(admin,'OVERLAP')==(1,1,0,0,0)
    send(db,'WAIT','plan')
    cmd = message('WAIT','first')
    for actor in ('planner','outsider','keeper'):
        reject(Denied,act,db,'WAIT',actor,cmd)
    reject(Conflict,act,db,'WAIT','operator',dict(cmd,digest='stale'))
    with admin.transaction():
        admin.execute("SELECT FROM fleet WHERE batch='WAIT' FOR UPDATE")
        task = pool.submit(act,db,'WAIT','operator',cmd)
        deadline = monotonic()+5
        while not admin.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                                (db.info.backend_pid,)).fetchone()[0]:
            assert monotonic()<deadline
            sleep(.01)
        admin.execute("UPDATE mandate SET enabled=false WHERE actor='operator'")
    assert isinstance(task.exception(timeout=5),Denied)
    assert counts(admin,'WAIT')==(1,0,0,0,0)
    admin.execute("UPDATE mandate SET enabled=true WHERE actor='operator'")
    receipt = send(db,'WAIT','first')
    admin.execute("UPDATE mandate SET scope=ARRAY['PA'] WHERE actor='operator'")
    reject(Denied,act,db,'WAIT','operator',cmd)
    admin.execute("UPDATE mandate SET scope=ARRAY['PA','PB'] WHERE actor='operator'")
    assert receipt==send(db,'WAIT','first')
    print('PASS overlap race, withdrawal under lock and replay',receipt)
    admin.execute("UPDATE fleet SET dossier=jsonb_set(dossier,'{survey,version}','4') WHERE batch='WAIT'")
    reject(Conflict,send,db,'WAIT','stop')
    assert counts(admin,'WAIT')==(2,1,0,0,0)
    for action in FLOW:
        if action=='allocate':
            break
        send(db,'ROLLBACK',action)
        send(db,'RACE',action)
    for label in ('FIX','HM'):
        with admin.transaction():
            d,_ = locked(db,'ROLLBACK','operator')
            prior = db.execute("SELECT receipt FROM event WHERE batch='ROLLBACK' AND action='rent'").fetchone()[0]
            reject(Conflict,record,db,'ROLLBACK',prior,'interrupted',
                   dict(d['logs'][label],kind='run'))
    admin.execute("""ALTER TABLE charge ADD CONSTRAINT final_line
        CHECK (batch <> 'ROLLBACK' OR code <> 'M')""")
    reject(CheckViolation,send,db,'ROLLBACK','allocate')
    assert counts(admin,'ROLLBACK')==(8,11,0,0,0)
    admin.execute('ALTER TABLE charge DROP CONSTRAINT final_line')
    receipt = send(db,'ROLLBACK','allocate')
    assert admin.execute("""SELECT count(*) FROM charge c JOIN event e USING(receipt)
        WHERE receipt=%s AND c.xmin=e.xmin""",(receipt,)).fetchone()[0]==6
    print('PASS repair and downtime, rollback and retry',receipt)
    for key in ('allocate','compare'):
        receipt = concurrent(pool,key)
        assert receipt==send(db,'RACE',key)
        print('PASS concurrent',key,receipt)
    assert counts(admin,'RACE')==(10,11,6,24,2)


if not FLEET_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
domain_checks()
with connect() as admin, connect(True) as web, ThreadPoolExecutor(2) as pool:
    run(admin,web,pool)

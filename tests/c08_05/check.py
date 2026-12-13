"""Ordering, separation and source conservation on isolated synthetic companies."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep

from psycopg.errors import CheckViolation

from .fixtures import evidence
from .service import act, calculate, Conflict, Denied, fingerprint
from .setup import WAGE_SETUP, connect

ACTORS = dict(single='clerk',group='clerk',issue='payroll',prepare='payroll',review='reviewer',
              approve='manager',refund='payroll',refer='payroll',notice='payroll')


def request(batch,key):
    return dict(action=key,digest=fingerprint(batch,evidence(batch)))


def send(db,batch,key):
    return act(db,batch,ACTORS[key],request(batch,key))


def refuse(error,fn,*args):
    try:
        fn(*args)
    except error:
        return
    raise AssertionError('Unexpected success')


def state(db,batch):
    return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE batch=%s",(batch,)).fetchone()[0]
                 for table in ('step','attendance','advance','wage','distribution','referral'))


def concurrent(pool,key):
    barrier = Barrier(2,timeout=5)

    def submit():
        with connect(True) as db:
            barrier.wait()
            return send(db,'RACE',key)
    a,b = [pool.submit(submit) for _ in range(2)]
    assert a.result() == b.result()
    return a.result()


def run(admin,db,pool):
    assert db.execute("SELECT current_user").fetchone()[0]=='wage_web'
    for t in ('step','attendance','advance','wage','distribution','referral'):
        assert not db.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",(t,)).fetchone()[0]
    for batch in ('MISSING','VENDOR','DUP'):
        send(db,batch,'single')
        refuse(Conflict,send,db,batch,'group')
        assert state(admin,batch)==(1,1,0,0,0,0)
    for key in ('attested','evidence','amount','version'):
        missing = evidence('DEC')
        subject = missing['individual'][0] if key in ('attested','evidence') else missing['rules']['H']
        del subject[key]
        refuse(Conflict,calculate,missing)
    print('PASS missing source, attestation, base rate and version')
    changed = evidence('DEC')
    changed['individual'][0]['accepted'] = 2
    refuse(Conflict,calculate,changed)
    changed = evidence('DEC')
    changed['rules']['M']['end']='2026-12-19'
    refuse(Conflict,calculate,changed)
    print('PASS missing overtime rate, contractor, duplicate attendance, dual pay and expired rate')
    for batch in ('WAIT','FAIL','RACE'):
        for key in ('single','group','issue','prepare','review'):
            send(db,batch,key)
        assert state(admin,batch)==(5,24,1,0,0,0)
    cmd = request('WAIT','approve')
    for actor in ('clerk','reviewer','outsider'):
        refuse(Denied,act,db,'WAIT',actor,cmd)
    refuse(Conflict,act,db,'WAIT','manager',dict(cmd,digest='stale'))
    with admin.transaction():
        admin.execute("SELECT FROM cycle WHERE batch='WAIT' FOR UPDATE")
        task = pool.submit(act,db,'WAIT','manager',cmd)
        deadline = monotonic()+5
        while not admin.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                                (db.info.backend_pid,)).fetchone()[0]:
            assert monotonic()<deadline
            sleep(.01)
        admin.execute("UPDATE right_lab SET enabled=false WHERE actor='manager'")
    assert isinstance(task.exception(timeout=5),Denied)
    assert state(admin,'WAIT')==(5,24,1,0,0,0)
    admin.execute("UPDATE right_lab SET enabled=true WHERE actor='manager'")
    admin.execute("""UPDATE cycle SET evidence=jsonb_set(evidence,'{rules,M,amount}','3100')
        WHERE batch='WAIT'""")
    refuse(Conflict,act,db,'WAIT','manager',cmd)
    print('PASS locked withdrawal, scope, duties, stale preview and altered rate')
    admin.execute("""ALTER TABLE distribution ADD CONSTRAINT late_failure
        CHECK (batch<>'FAIL' OR person<>'P' OR target<>'PB/01')""")
    refuse(CheckViolation,send,db,'FAIL','approve')
    assert state(admin,'FAIL')==(5,24,1,0,0,0)
    admin.execute("ALTER TABLE distribution DROP CONSTRAINT late_failure")
    receipt = send(db,'FAIL','approve')
    assert admin.execute("""SELECT count(*) FROM step s JOIN wage w USING(receipt)
        JOIN distribution d ON d.batch=w.batch AND d.person=w.person
        JOIN advance a ON a.receipt=s.receipt WHERE s.receipt=%s AND w.xmin=s.xmin
        AND d.xmin=s.xmin AND a.xmin=s.xmin""",(receipt,)).fetchone()[0]==10
    print('PASS approval rollback and atomic retry',receipt)
    for key in ('approve','refund','refer','notice'):
        receipt = concurrent(pool,key)
        assert receipt==send(db,'RACE',key)
        print('PASS concurrent',key,receipt)
    admin.execute("UPDATE right_lab SET enabled=false WHERE actor='manager'")
    refuse(Denied,send,db,'RACE','approve')
    admin.execute("UPDATE right_lab SET enabled=true WHERE actor='manager'")
    assert state(admin,'RACE')==(9,24,3,4,10,1)


if not WAGE_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as admin, connect(True) as web, ThreadPoolExecutor(2) as pool:
    run(admin,web,pool)

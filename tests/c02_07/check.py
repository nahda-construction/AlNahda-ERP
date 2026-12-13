"""Observe rollback, scope and ordering through separate PG18 connections."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep

from psycopg.errors import CheckViolation

from .setup import MOVE_SETUP, connect
from .service import Denied, Conflict, act, snapshot, signature
from .fixtures import dossier


def read(db, lot, actor='controller'):
    with db.transaction():
        return snapshot(db, lot, actor)


def form(db, lot, actor, key):
    forms = read(db, lot, actor)['forms']
    return dict(action=key, digest=next(d for k, _, d in forms if k == key))


def perform(db, lot, actor, key):
    return act(db, lot, actor, form(db, lot, actor, key))


def refuse(error, *args):
    try:
        act(*args)
    except error:
        return
    raise AssertionError('Unexpected success')


def race(pool, *commands):
    start = Barrier(2, timeout=5)

    def submit(args):
        with connect(True) as client:
            start.wait()
            try:
                return act(client, 'RACE', *args)
            except Conflict:
                return None

    return list(pool.map(submit, commands))


def counts(db, lot):
    return db.execute("""SELECT count(DISTINCT receipt),count(piece)
        FROM movement LEFT JOIN allocation USING(receipt) WHERE lot=%s""", (lot,)).fetchone()


def run(admin, db, pool):
    assert db.execute('SELECT current_user').fetchone()[0] == 'move_web'
    for table in ('movement','allocation','local_difference'):
        assert not db.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",
                              (table,)).fetchone()[0]
    for lot in ('NO_DEED','NO_RIGHT','NO_TERM','NO_APPROVAL','NO_FREE'):
        assert read(db,lot)['blocked']
        refuse(Conflict, db, lot, 'sender', dict(action='dispatch', digest=signature(dossier(lot),"dispatch",[])))
        assert counts(admin,lot) == (0,0)
    sent = perform(db,'RACE','sender','dispatch')
    cmd = form(db,'RACE','receiver','accept')
    refuse(Denied, db,'RACE','sender',cmd)
    refuse(Denied, db,'RACE','outsider',cmd)
    refuse(Conflict, db,'RACE','receiver',dict(cmd,digest='stale'))
    assert counts(admin,'RACE') == (1,10)
    a,b = race(pool, ('receiver',cmd), ('receiver2',cmd))
    assert a == b == act(db,'RACE','receiver',cmd)
    assert counts(admin,'RACE') == (2,18)
    end = race(pool, ('receiver',form(db,'RACE','receiver','later')),
               ('sender',form(db,'RACE','sender','return')))
    assert end.count(None) == 1 and counts(admin,'RACE') == (3,20)
    current = read(db,'RACE')
    assert not current['transit'] and current['a_owned'] + current['moved'] == 10
    assert len(current['source']) in (0,2) and current['events'][0][-1] == sent
    print('PASS competing acceptance and last two, stable receipt', a, end)

    perform(db,'FAIL','sender','dispatch')
    cmd = form(db,'FAIL','receiver','accept')
    admin.execute("""ALTER TABLE allocation ADD CONSTRAINT late_failure
        CHECK (piece <> 'ITEM-FAIL-slot-7' OR acquisition IS NULL)""")
    refuse(CheckViolation, db,'FAIL','receiver',cmd)
    assert counts(admin,'FAIL') == (1,10) and len(read(db,'FAIL')['transit']) == 10
    admin.execute("ALTER TABLE allocation DROP CONSTRAINT late_failure")
    receipt = act(db,'FAIL','receiver',cmd)
    assert admin.execute("""SELECT count(*) FROM allocation a JOIN movement m USING(receipt)
        WHERE receipt=%s AND a.xmin=m.xmin""",(receipt,)).fetchone()[0] == 8
    print('PASS rollback on eighth allocation and atomic retry', receipt)

    perform(db,'WAIT','sender','dispatch')
    cmd = form(db,'WAIT','receiver','accept')
    with admin.transaction():
        admin.execute("SELECT FROM transfer WHERE lot='WAIT' FOR UPDATE")
        job = pool.submit(act,db,'WAIT','receiver',cmd)
        deadline = monotonic()+5
        while not admin.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                                (db.info.backend_pid,)).fetchone()[0]:
            assert monotonic()<deadline
            sleep(.01)
        admin.execute("UPDATE mandate SET enabled=false WHERE actor='receiver'")
    assert isinstance(job.exception(timeout=5),Denied)
    assert counts(admin,'WAIT') == (1,10)
    admin.execute("UPDATE mandate SET enabled=true WHERE actor='receiver'")
    receipt = act(db,'WAIT','receiver',cmd)
    admin.execute("UPDATE mandate SET scope='PA' WHERE actor='receiver'")
    refuse(Denied, db,'WAIT','receiver',cmd)
    assert receipt == act(db,'WAIT','receiver2',cmd)
    admin.execute("UPDATE mandate SET scope='PB' WHERE actor='receiver'")
    print('PASS lock wait, withdrawal, history and scope on replay', receipt)


if not MOVE_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as admin, connect(True) as web, ThreadPoolExecutor(2) as pool:
    run(admin, web, pool)

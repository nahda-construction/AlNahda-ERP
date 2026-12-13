"""Synthetic transaction and ordering checks, independent of the two browser orders."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep

from .service import Conflict, Denied, act, snapshot
from .setup import GRNI_SETUP, connect


def form(db, lot, doc, actor='accountant'):
    with db.transaction():
        view = snapshot(db, lot, actor)
        card = next(c for c in view['cards'] if c['doc'] == doc)
        return dict(doc=doc, phase=view['duty'], digest=card['digest'])


def post(db, lot, doc):
    request = form(db, lot, doc)
    act(db, lot, 'accountant', request)
    return dict(request, phase='post')


def both(db, lot, doc):
    return act(db, lot, 'manager', post(db, lot, doc))


def reject(error, *args):
    try:
        act(*args)
    except error:
        return
    raise AssertionError(args[1:3])


def race(pool, commands):
    start = Barrier(2, timeout=5)

    def parallel(args):
        with connect(True) as db:
            start.wait()
            try:
                return act(db, *args)
            except Conflict:
                return None

    return list(pool.map(parallel, commands))


def counts(db, lot):
    return db.execute("""SELECT count(*),count(p.receipt),count(s.part) FROM decision d
        LEFT JOIN pair p USING(receipt) LEFT JOIN supplier_item s USING(company,effect,origin,part)
        WHERE lot=%s""", (lot,)).fetchone()


def run(admin, db, pool):
    assert db.execute("SELECT current_user").fetchone()[0] == 'grni_web'
    for t in ('decision', 'pair', 'supplier_item'):
        assert not db.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')", (t,)).fetchone()[0]
    for lot in ('S2','S3','S4','S1U'):
        reject(Conflict, db, lot, 'accountant', form(db, lot, lot+'-A'))
        assert counts(admin, lot) == (0,0,0)

    lot = 'RACE'
    reject(Conflict, db, lot, 'accountant', form(db, lot, 'FULL'))
    req = form(db, lot, 'RACE-A')
    reject(Denied, db, lot, 'manager', req)
    reject(Denied, db, lot, 'outsider', req)
    reject(Conflict, db, lot, 'accountant', dict(req, digest='0'*64))
    cmd = post(db, lot, 'RACE-A')
    reject(Denied, db, lot, 'accountant', cmd)
    admin.execute("UPDATE gate SET duty='post' WHERE actor='accountant'")
    reject(Denied, db, lot, 'accountant', cmd)
    admin.execute("UPDATE gate SET duty='prepare' WHERE actor='accountant'")
    a, b = race(pool, [(lot, user, cmd) for user in ('manager','manager2')])
    assert a == b == act(db, lot, 'manager', cmd)
    assert counts(db, lot) == (2,1,0)
    both(db, lot, 'RACE-B')
    for doc in ('EXCESS','CLOSED','WRONG','PENDING','PRICE'):
        reject(Conflict, db, lot, 'accountant', form(db, lot, doc))
    both(db, lot, 'FIRST')
    commands = [(lot, 'manager', post(db, lot, doc)) for doc in ('LAST','OTHER')]
    results = race(pool, commands)
    assert results.count(None) == 1
    assert counts(db, lot) == (9,4,2)
    print('PASS rights, history, exceptions, concurrent receipt and final allocation', a)

    lot = 'FAIL'
    both(db, lot, 'FAIL-A')
    both(db, lot, 'FAIL-B')
    cmd = post(db, lot, 'FULL')
    from psycopg.errors import CheckViolation
    admin.execute("ALTER TABLE supplier_item ADD CHECK (part <> 'FAIL-B')")
    reject(CheckViolation, db, lot, 'manager', cmd)
    assert counts(db, lot) == (5,2,0)
    admin.execute("ALTER TABLE supplier_item DROP CONSTRAINT supplier_item_part_check")
    x, y = race(pool, [(lot, actor, cmd) for actor in ('manager','manager2')])
    assert x == y == act(db, lot, 'manager', cmd)
    assert counts(db, lot) == (7,4,2)
    assert admin.execute("""SELECT count(*) FROM pair p JOIN decision d USING(receipt)
        JOIN supplier_item s USING(company,effect,origin,part)
        WHERE d.lot='FAIL' AND p.xmin=d.xmin AND s.xmin=d.xmin AND s.amount=p.amount
        AND d.receipt=%s""", (x,)).fetchone()[0] == 2
    print('PASS rollback on second source, atomic replay of two allocations', x)

    cmd = post(db, 'WAIT', 'WAIT-A')
    with connect(True) as delayed:
        for table, field, where, error in [
            ('gate','enabled',"actor='manager'",Denied),
            ('auth_user','is_active',"username='manager'",Denied),
            ('window_grni','opened',"period='2026-12'",Conflict),
        ]:
            with admin.transaction():
                admin.execute("SELECT FROM sample WHERE lot='WAIT' FOR UPDATE")
                attempt = pool.submit(act, delayed, 'WAIT', 'manager', cmd)
                deadline = monotonic() + 5
                while not admin.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                                        (delayed.info.backend_pid,)).fetchone()[0]:
                    assert monotonic() < deadline
                    sleep(.01)
                admin.execute(f"UPDATE {table} SET {field}=false WHERE {where}")
            assert isinstance(attempt.exception(timeout=5), error)
            assert counts(db, 'WAIT') == (1,0,0)
            admin.execute(f"UPDATE {table} SET {field}=true WHERE {where}")
    admin.execute("UPDATE sample SET evidence=jsonb_set(evidence,'{version}','2') WHERE lot='WAIT'")
    reject(Conflict, db, 'WAIT', 'manager', cmd)
    assert counts(db, 'WAIT') == (1,0,0)
    admin.execute("UPDATE sample SET evidence=jsonb_set(evidence,'{version}','1') WHERE lot='WAIT'")
    saved = act(db,'WAIT','manager',cmd)
    admin.execute("UPDATE gate SET enabled=false WHERE actor='manager'")
    reject(Denied, db, 'WAIT','manager',cmd)
    assert saved == act(db,'WAIT','manager2',cmd)
    admin.execute("UPDATE gate SET enabled=true WHERE actor='manager'")
    print('PASS ordered revocation, deactivation, period closure and historical receipt', saved)


if not GRNI_SETUP or not __debug__:
    raise SystemExit('Setup and assertions required')
with connect() as admin, connect(True) as db, ThreadPoolExecutor(2) as pool:
    run(admin, db, pool)

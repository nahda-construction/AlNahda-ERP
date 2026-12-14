"""Control cases against real PG connections. No operational application."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

from psycopg.types.json import Jsonb

from tests.c06_02.check import refused
from tests.c06_02.setup import connect
from .settings import VALUATION_SETUP
from .service import (one, seal, act, lock, proposal, Denied, Conflict, history,
                      source, account, matching, certificate, previous_funds)


def form(actor,code,choice="oldest"):
    with connect(True) as db, db.transaction():
        snap=proposal(db,lock(db,actor),code,choice)
        assert snap
        return dict(stage=snap["stage"],key=uuid4().hex,choice=choice,token=seal(snap),
                    code=code,reason="فحص محلي مستقل")


def command(actor,data,barrier=None,fail=False):
    with connect(True) as db, db.transaction():
        if barrier:
            barrier.wait(timeout=10)
        receipt=act(db,actor,data)
        if fail:
            assert one(db,"SELECT 1 FROM ct_request WHERE receipt=%s",receipt)
            assert one(db,"""SELECT 1 FROM ct_execution JOIN ct_allocation USING(proof)
                JOIN ct_movement USING(proof) WHERE receipt=%s""",receipt)
            raise RuntimeError("before commit")
        return receipt


def advance(code,*actors):
    for actor in actors:
        command(actor,form(actor,code))


def counts(db):
    return one(db,"""SELECT (SELECT count(*) FROM ct_event),(SELECT count(*) FROM ct_request),
        (SELECT count(*) FROM ct_execution),(SELECT count(*) FROM ct_allocation),
        (SELECT count(*) FROM ct_movement),(SELECT count(*) FROM c604_match),
        (SELECT sum(amount) FROM ct_movement),(SELECT sum(amount) FROM ct_allocation)""")


def after_wait(db,data,mutation,error):
    with ThreadPoolExecutor(1) as pool:
        with db.transaction():
            db.execute(mutation)
            job=pool.submit(command,"cashier",data)
            deadline=monotonic()+6
            while not one(db,"""SELECT EXISTS(SELECT FROM pg_stat_activity WHERE
                usename='valuation_web' AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))""")[0]:
                assert monotonic()<deadline and not job.done()
                db.execute("SELECT pg_stat_clear_snapshot()")
                sleep(.01)
        refused(job.result,error)


def race(*requests):
    barrier=Barrier(2)
    def attempt(data):
        try:
            return command("cashier",data,barrier)
        except Conflict:
            return None
    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(attempt,requests))


def checks(db):
    assert counts(db)[:6]==(0,)*6
    assert not one(db,"""SELECT EXISTS(SELECT FROM pg_class WHERE relname IN
        ('ct_input','ct_gate','ct_period','supplier_item','pair','decision','sample','ce_event',
         'ce_fund','ce_source','ce_effect','c604_movement')
        AND has_table_privilege('valuation_web',oid,'INSERT,UPDATE,DELETE,TRUNCATE'))""")[0]
    original=previous_funds(db)
    refused(lambda:source(db,"L2-A"))
    for change in ["UPDATE decision SET digest='changed' WHERE document='FIRST' AND phase='post'",
                   "UPDATE supplier_item SET amount=amount+1 WHERE origin='L2-FIRST'",
                   "UPDATE sample SET evidence=evidence||jsonb_build_object('version',2) WHERE lot='L2'"]:
        with db.transaction(force_rollback=True):
            db.execute(change)
            refused(lambda:source(db,"FIRST"))
    refused(lambda:form("cashier","CASH"),Denied)
    refused(lambda:form("foreign","SUP"),Denied)
    refused(lambda:form("clerk","SOON"))
    refused(lambda:form("clerk","LOW"))
    refused(lambda:form("clerk","APPLYOUT"))
    refused(lambda:matching(db,certificate(db,"order","RECEIVE")))
    assert counts(db)[:6]==(0,)*6
    print("CT01–04/15/17/18 no GRNI, early, overdraft, missing advance, cross-project or statement cash")
    for code in ("SPLIT1","SPLIT2","PO","WAIT","RACE1","RACE2"):
        advance(code,"clerk","audit")
    for code in ("SPLIT1","SPLIT2","PO"):
        refused(lambda:form("delegate",code))
    refused(lambda:form("purchase","PO"),Denied)
    refused(lambda:form("cashier","PO"),Denied)
    delegated=form("delegate","WAIT")
    db.execute("UPDATE ct_period SET authorization_day='2026-12-26'")
    refused(lambda:command("delegate",delegated),Denied)
    db.execute("UPDATE ct_period SET authorization_day='2026-12-15'")
    db.execute("UPDATE ct_gate SET until_day='2026-12-14' WHERE actor='delegate'")
    refused(lambda:command("delegate",delegated),Denied)
    db.execute("UPDATE ct_gate SET until_day='2026-12-25',version=2 WHERE actor='delegate'")
    refused(lambda:command("delegate",delegated))
    advance("WAIT","chief")
    current=form("cashier","WAIT")
    db.execute("UPDATE ct_gate SET project='Q' WHERE actor='chief'")
    assert history(db,"WAIT")["approve"]["actor"]=="chief"
    refused(lambda:form("chief","PO"),Denied)
    db.execute("UPDATE ct_gate SET project='P',version=2 WHERE actor='chief'")
    print("CT05 independent delegation, expiry, split and PO denied; former approval preserved")
    before=counts(db)
    after_wait(db,current,"UPDATE ct_period SET opened=false",Conflict)
    db.execute("UPDATE ct_period SET opened=true,revision=revision+1")
    refused(lambda:command("cashier",current))
    current=form("cashier","WAIT")
    after_wait(db,current,"UPDATE ct_period SET cutoff='2026-12-19'",Conflict)
    db.execute("UPDATE ct_period SET cutoff='2026-12-31'")
    after_wait(db,current,"UPDATE ct_gate SET parties='{}' WHERE actor='cashier'",Denied)
    db.execute("UPDATE ct_gate SET parties=(SELECT parties FROM ct_gate WHERE actor='chief'),version=2 WHERE actor='cashier'")
    refused(lambda:command("cashier",current))
    current=form("cashier","WAIT")
    after_wait(db,current,"UPDATE ct_input SET active=false WHERE kind='terms' AND id='WAIT'",Conflict)
    db.execute("UPDATE ct_input SET active=true WHERE kind='terms' AND id='WAIT'")
    for sql in [
        "UPDATE ct_input SET digest='stale' WHERE kind='prior' AND id='WAIT'",
        "UPDATE ct_input SET active=false WHERE kind='execution' AND id='EXEC-WAIT'",
        "UPDATE ct_input SET data=data||jsonb_build_object('party','wrong') WHERE id='WAIT'",
        "UPDATE ct_input SET data=data||jsonb_build_object('currency','wrong') WHERE id='EXEC-WAIT'",
    ]:
        with db.transaction(force_rollback=True):
            db.execute(sql)
            refused(lambda:act(db,"cashier",current))
    assert counts(db)==before
    print("CT19 observed blockers then denied stale rights, source, period and cutoff")
    refused(lambda:command("cashier",current,fail=True),RuntimeError)
    assert counts(db)==before
    first,second=race(current,dict(current,key=uuid4().hex))
    assert first and first==second==command("cashier",current)
    refused(lambda:command("cashier",dict(current,reason="مختلف")))
    assert counts(db)[:5]==tuple(x+y for x,y in zip(before,(1,2,1,1,1)))
    for code in ("RACE1","RACE2"):
        advance(code,"chief")
    results=race(form("cashier","RACE1"),form("cashier","RACE2"))
    assert results.count(None)==1
    assert source(db,"RACE")["left"] in ("150.00","200.00")
    assert previous_funds(db)==original
    # #203 must reject even correctly sealed, but unrelated, evidence.
    wait_doc=certificate(db,"order","WAIT")
    for field,value in (("day","2026-12-21"),("move","wrong"),("direction","IN"),
                        ("amount","61.00"),("account","till1")):
        with db.transaction(force_rollback=True):
            line=certificate(db,"statement","EXEC-WAIT-bank")
            line[field]=value
            db.execute("UPDATE ct_input SET data=%s,digest=%s WHERE kind='statement' AND id=%s",
                       (Jsonb(line),seal(line),line["id"]))
            refused(lambda:matching(db,wait_doc))
    advance("WAIT","reconcile")
    winner="RACE1" if results[0] else "RACE2"
    advance(winner,"reconcile")
    refused(lambda:matching(db,wait_doc))
    print("CT18 #203 mismatches and reuse denied")
    print("CT20/21 late rollback, stable receipt",first,"one winner 300/350 against 500")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin:
        checks(admin)

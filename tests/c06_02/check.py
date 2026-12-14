"""Functional checks on the isolated cluster, outside the web session."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

from .setup import VALUATION_SETUP, connect
from .service import Conflict, Denied, act, authorize, events, fingerprint, one, verify, window


def form(actor,code):
    with connect(True) as db, db.transaction():
        grant = authorize(db,actor)
        data = verify(db,code,grant)[0]
        phase = grant[0]
        return dict(code=code,phase=phase,key=uuid4().hex,reason="مراجعة تجريبية مستقلة",
                    token=fingerprint(data,events(db,code),phase,grant,window(db)))


def command(actor,data,barrier=None,fail=False):
    with connect(True) as db, db.transaction():
        if barrier:
            barrier.wait(timeout=8)
        receipt=act(db,actor,data)
        if fail:
            assert one(db,"SELECT count(*) FROM ce_effect WHERE source=%s",data["code"])[0]
            assert one(db,"SELECT count(*) FROM ce_request WHERE receipt=%s",receipt)[0]
            raise RuntimeError("injected")
        return receipt


def ready(code):
    for who in ("maker","checker"):
        command(who,form(who,code))
    return form("manager",code)


def refused(fn, error=Conflict):
    try:
        fn()
    except error:
        return
    raise AssertionError("unexpected acceptance")


def counts(db):
    return one(db,"""SELECT (SELECT count(*) FROM ce_event),(SELECT count(*) FROM ce_effect),
                      (SELECT count(*) FROM ce_share),(SELECT count(*) FROM ce_request),
                      (SELECT coalesce(sum(amount),0) FROM ce_effect)""")


def race(*forms):
    barrier=Barrier(2)
    def execute(request):
        try:
            return command("manager",request,barrier)
        except Conflict:
            return None
    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(execute,forms))


def after_wait(db,data,change,error):
    with ThreadPoolExecutor(1) as pool:
        with db.transaction():
            db.execute(change)
            result=pool.submit(command,"manager",data)
            limit=monotonic()+5
            while not one(db,"""SELECT EXISTS(SELECT FROM pg_stat_activity WHERE
                      usename='valuation_web' AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))""")[0]:
                assert monotonic()<limit and not result.done()
                sleep(.01)
                db.execute("SELECT pg_stat_clear_snapshot()")
        refused(result.result,error)


def checks(db):
    assert counts(db)==(0,0,0,0,0)
    assert not one(db,"""SELECT EXISTS (SELECT FROM pg_class WHERE relname LIKE 'ce_%'
                     AND relkind='r' AND (has_table_privilege('valuation_web',oid,'UPDATE,DELETE,TRUNCATE')
                     OR (relname IN ('ce_fund','ce_file','ce_source','ce_access','ce_origin','ce_window')
                     AND has_table_privilege('valuation_web',oid,'INSERT'))))""")[0]
    for code in ["TAX","WRONG","OTHER","TYPE","SERVICE","REUSE"]:
        refused(lambda:form("maker",code))
    for code in ["BACK","REST"]:
        refused(lambda:command("maker",form("maker",code)))
    assert counts(db)==(0,0,0,0,0)
    print("CE-03/07/11/12 restricted publisher, wrong node, party, kind, tax, early returns, invoice/service overlap denied")
    request=ready("CHECK")
    refused(lambda:command("second",request))
    before=counts(db)
    after_wait(db,request,"UPDATE ce_window SET opened=false",Conflict)
    db.execute("UPDATE ce_window SET opened=true,revision=revision+1")
    refused(lambda:command("manager",request))
    request=form("manager","CHECK")
    after_wait(db,request,"UPDATE ce_source SET eligible=false WHERE id='CHECK'",Conflict)
    db.execute("UPDATE ce_source SET eligible=true WHERE id='CHECK'")
    after_wait(db,request,"UPDATE ce_access SET scopes='{}' WHERE actor='manager'",Denied)
    db.execute("UPDATE ce_access SET scopes='{ADMIN,P1,P2,POOL}',revision=revision+1 WHERE actor='manager'")
    refused(lambda:command("manager",request))
    request=form("manager","CHECK")
    db.execute("UPDATE ce_access SET duty='approve' WHERE actor='maker'")
    refused(lambda:command("maker",form("maker","CHECK")))
    db.execute("UPDATE ce_access SET duty='prepare' WHERE actor='maker'")
    for change in [
        "UPDATE ce_file SET bytes='stale' WHERE source='CHECK'",
        "DELETE FROM ce_file WHERE source='CHECK'",
        "UPDATE ce_source SET packet=packet||jsonb_build_object('version',2) WHERE id='CHECK'",
        "UPDATE ce_origin SET seal='old' WHERE origin='R1'",
    ]:
        with db.transaction(force_rollback=True):
            db.execute(change)
            refused(lambda:act(db,"manager",request))
    assert before==counts(db)
    print("CE-14/15 observed blockers then revalidated scope, period, authority, source/version and bytes")
    refused(lambda:command("manager",request,fail=True),RuntimeError)
    assert before==counts(db)
    first,second=race(request,dict(request,key=uuid4().hex))
    assert first and first==second==command("manager",request)
    refused(lambda:command("manager",dict(request,reason="تغيير")))
    assert counts(db)==(3,1,1,4,45)
    db.execute("UPDATE ce_access SET scopes='{}' WHERE actor='manager'")
    refused(lambda:command("manager",request),Denied)
    assert events(db,"CHECK")["approve"]["receipt"]==first
    db.execute("UPDATE ce_access SET scopes='{ADMIN,P1,P2,POOL}' WHERE actor='manager'")
    print("CE-13/16/17 late rollback, retry and concurrent keys: one effect; revocation preserves history")
    result=race(ready("RACE1"),ready("RACE2"))
    assert result.count(None)==1
    assert one(db,"SELECT sum(amount) FROM ce_effect WHERE fund='F5'")[0] in (350,300)
    print("CE-16 competing 350+300 against 500: exactly one committed")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin:
        checks(admin)

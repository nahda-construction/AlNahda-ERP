"""PostgreSQL 18 checks with real lock waits in project T (not routed)."""
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

from psycopg.types.json import Jsonb

from .service import Conflict, Denied, act, digest, reserve_invoice, snapshot
from .setup import VALUATION_SETUP, connect, invoice_connection


@contextmanager
def refused(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("expected refusal")


def wait(db):
    for _ in range(500):
        db.execute("SELECT pg_stat_clear_snapshot()")
        if db.execute("""
            SELECT EXISTS(SELECT FROM pg_stat_activity WHERE usename IN ('valuation_web','invoice_probe')
                          AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
        """).fetchone()[0]:
            return
        time.sleep(.01)
    raise AssertionError("expected a waiting connection")


def screen(code,actor="director"):
    with connect(True) as db, db.transaction():
        return snapshot(db,"T",code,actor)


def form(code,actor="director"):
    view = screen(code,actor)
    return dict(action=view["duty"],request=view["request_key"],token=view["token"],origin=view["origin"])


def submit(code,data,actor="director"):
    with connect(True) as db, db.transaction():
        return act(db,"T",code,actor,data)


def review(code):
    data = form(code,"finance")
    receipt = submit(code,data,"finance")
    assert submit(code,data,"finance")==receipt
    return form(code)


def invoice(code,parts):
    with invoice_connection() as db, db.transaction():
        reserve_invoice(db,"T",code,"invoice","INV-"+code,parts)


def counts(db,code):
    return db.execute("""
        SELECT (SELECT count(*) FROM approval WHERE origin=v.receipt),
               (SELECT count(*) FROM approval a JOIN entitlement_event e ON a.receipt=e.decision
                WHERE a.origin=v.receipt),
               (SELECT count(*) FROM claim c JOIN approval a ON c.decision=a.receipt WHERE a.origin=v.receipt),
               (SELECT count(*) FROM action_log WHERE origin=v.receipt AND action='manager'),
               (SELECT count(DISTINCT r.receipt) FROM replay r JOIN approval a ON a.receipt=r.receipt
                WHERE a.origin=v.receipt)
        FROM valuation v WHERE project='T' AND code=%s
    """,(code,)).fetchone()


EMPTY = (0,0,0,0,0)
ONCE = (1,1,4,1,1)


def races(admin,web,probe,pool):
    for code in ("INVOICE","AFTER"):
        data = review(code)
        if code=="INVOICE":
            with probe.transaction():
                reserve_invoice(probe,"T",code,"invoice","new",["W1"])
                loser = pool.submit(submit,code,data)
                wait(probe)
            with refused():
                loser.result()
            view = screen(code)
            assert len(view["preserved"])==3 and len(view["overlap"])==1
            assert counts(admin,code)==EMPTY
            with refused():
                submit(code,form(code))
        else:
            with web.transaction():
                act(web,"T",code,"director",data)
                loser = pool.submit(invoice,code,["STAGE"])
                wait(web)
            with refused():
                loser.result()
            assert counts(admin,code)==ONCE
        print("PASS CA06/07",code,"first writer won after real wait")
    data = review("RACE")
    with web.transaction():
        rid = act(web,"T","RACE","director",data)
        same = pool.submit(submit,"RACE",dict(data,request="alias"))
        wait(web)
    assert rid==same.result()==submit("RACE",data)
    with refused():
        submit("RACE",dict(data,token="different"))
    assert counts(admin,"RACE")==ONCE
    data2 = review("DUAL")
    second = form("DUAL","second")
    with web.transaction():
        act(web,"T","DUAL","director",data2)
        other = pool.submit(submit,"DUAL",second,"second")
        wait(web)
    with refused():
        other.result()
    assert counts(admin,"DUAL")==ONCE
    print("PASS CA08 lost reply, same/new keys, changed payload, two managers")
    return data


def changes(admin,pool,data):
    with admin.transaction():
        admin.execute("UPDATE auth_user SET is_active=false WHERE username='director'")
        pending_replay = pool.submit(submit,"RACE",data)
        wait(admin)
    with refused(Denied):
        pending_replay.result()
    admin.execute("UPDATE auth_user SET is_active=true WHERE username='director'")
    print("PASS disabled account while waiting for replay")
    for code,sql in [
        ("CHANGE","UPDATE packet SET evidence=jsonb_set(evidence,'{parts,0,qty}','\"6\"') WHERE project='T' AND code='CHANGE'"),
        ("NET","UPDATE valuation SET result=jsonb_set(result,'{net,due}','\"3547.50\"') WHERE project='T' AND code='NET'"),
        ("CLOSE","UPDATE packet SET closed=true WHERE project='T' AND code='CLOSE'"),
        ("SCOPE","UPDATE packet SET party='ELSE' WHERE project='T' AND code='SCOPE'"),
        ("REVOKE","DELETE FROM mandate WHERE project='T' AND actor='director'"),
    ]:
        pending = review(code)
        with admin.transaction():
            admin.execute("SELECT 1 FROM packet WHERE project='T' AND code=%s FOR UPDATE",(code,))
            admin.execute(sql)
            future = pool.submit(submit,code,pending)
            wait(admin)
        with refused((Conflict,Denied)):
            future.result()
        assert counts(admin,code)==EMPTY
        print("PASS CA05/09 denied after real wait",code)
    with refused(Denied):
        screen("RACE")
    with refused(Denied):
        submit("RACE",data)
    assert counts(admin,"RACE")==ONCE and screen("RACE","second")["decision"]
    print("PASS CA10 historical event survives withdrawal without receipt disclosure")


def controls(admin,web,probe,pool):
    for code in ("BEFORE","BASIS","MISSING","DATE","STAGE"):
        assert screen(code)["error"]
        with refused():
            submit(code,dict(form("MAIN"),origin="missing"))
    with refused():
        submit("MAIN",form("MAIN"))
    for actor in ("delegate","foreign","alternate","valuer","viewer","outsider"):
        with refused(Denied):
            submit("MAIN",form("MAIN"),actor)
    invoice("MAIN",["W1","W2","W3","STAGE"])
    assert screen("MAIN")["preserved"]==[]
    with refused():
        submit("MAIN",form("MAIN","finance"),"finance")
    data = review("CENT")
    with refused(Denied):
        submit("CENT",data,"finance")
    assert counts(admin,"MAIN")==EMPTY
    print("PASS CA01/02/04/05 missing, technical-only, unknown net, delegated PO, wrong scope/role")
    old = review("STALE")
    source = admin.execute("SELECT evidence FROM packet WHERE project='T' AND code='STALE'").fetchone()[0]
    source["terms"]["advance"]["balance"]="550"
    admin.execute("UPDATE packet SET evidence=%s,seal=%s WHERE project='T' AND code='STALE'",
                  (Jsonb(source),digest(source)))
    with refused():
        submit("STALE",old)
    assert counts(admin,"STALE")==EMPTY
    pending = review("FAULT")
    with refused(RuntimeError),web.transaction():
        act(web,"T","FAULT","director",pending)
        assert counts(web,"FAULT")==ONCE
        raise RuntimeError("before commit")
    assert counts(admin,"FAULT")==EMPTY and screen("FAULT")["review"]
    print("PASS CA05/11 replaced sealed source, rollback decision, entitlement, coverage, audit, receipt")
    completed = races(admin,web,probe,pool)
    changes(admin,pool,completed)
    # The earlier review of CENT is complete. A later withdrawal affects the
    # reviewer's access, not the evidence that the second manager sees.
    evidence = screen("CENT","second")["review"]
    eligible = form("CENT","second")
    admin.execute("DELETE FROM mandate WHERE project='T' AND actor='finance'")
    with refused(Denied):
        screen("CENT","finance")
    rid = submit("CENT",eligible,"second")
    saved = screen("CENT","second")
    assert saved["review"]==evidence and saved["decision"][0]==rid
    assert counts(admin,"CENT")== (1,1,1,1,1)
    print("PASS CA10 earlier review survives reviewer withdrawal without granting access")


if not VALUATION_SETUP or not __debug__:
    raise SystemExit("isolated checks only")

with connect() as admin, connect(True) as web, invoice_connection() as probe, ThreadPoolExecutor(1) as pool:
    for table in ("packet","valuation","covered","delivery","approval","entitlement_event","claim","replay"):
        assert not web.execute("SELECT has_table_privilege(%s,'DELETE,TRUNCATE')",(table,)).fetchone()[0]
    for table in ("valuation","covered","delivery"):
        assert not web.execute("SELECT has_table_privilege(%s,'INSERT,UPDATE')",(table,)).fetchone()[0]
    assert not probe.execute("SELECT has_table_privilege('approval','INSERT')").fetchone()[0]
    controls(admin,web,probe,pool)

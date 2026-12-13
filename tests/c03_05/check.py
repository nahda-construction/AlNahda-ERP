"""Functional contract checks. T is independent of the browser's P project."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from uuid import uuid4
import time

import psycopg

from tests.c06_04.fixtures import BANK_ROWS, INSTRUMENTS
from tests.c03_04.setup import invoice_connection
from tests.c03_04.service import reserve_invoice
from .domain import allocated, blockers, corrected
from .service import Conflict, Denied, act, snapshot
from .setup import VALUATION_SETUP, connect


@contextmanager
def refused(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("missing expected refusal")


def view(code,actor="director"):
    with connect(True) as db, db.transaction():
        return snapshot(db,"T",code,actor)


def form(code,actor="director"):
    state = view(code,actor)
    assert state["eligible"]
    return dict(request=state["request_key"],token=state["token"],action=state["role"])


def send(code,data,actor="director"):
    with connect(True) as db, db.transaction():
        return act(db,"T",code,actor,data)


def ready(code):
    for actor in ("valuer","finance"):
        data = form(code,actor)
        first = send(code,data,actor)
        assert first==send(code,data,actor)
    return form(code)


def wait(admin, minimum=1):
    for _ in range(500):
        admin.execute("SELECT pg_stat_clear_snapshot()")
        if admin.execute("""
            WITH RECURSIVE blocked(pid) AS (
                SELECT pg_backend_pid()
                UNION
                SELECT a.pid FROM pg_stat_activity a JOIN blocked b
                  ON b.pid=ANY(pg_blocking_pids(a.pid)) WHERE a.usename='valuation_web'
            )
            SELECT count(*) FROM blocked WHERE pid<>pg_backend_pid()
        """).fetchone()[0]>=minimum:
            return
        time.sleep(.01)
    raise AssertionError("no PostgreSQL wait")


def evidence(admin):
    normal = view("CHAIN")
    src,v = normal["source"],normal["voucher"]
    assert BANK_ROWS[0]["amount"]==v["amount"]=="8000.00"
    records = [i for i in INSTRUMENTS if i[1]=="OUT" and i[2]==v["amount"]]
    assert {i[5] for i in records}=={"CLEARED","RETURNED"}
    for instrument in records:
        with refused():
            allocated(src,dict(id=instrument[0],amount=instrument[2],day=instrument[6],status=instrument[5]))
    for wrong in (None,dict(v,day=BANK_ROWS[0]["day"]),dict(v,status="RETURNED"),
                  dict(v,day="2026-12-26"),dict(v,allocations=[]),dict(v,allocations=v["allocations"]*2),
                  dict(v,allocations=[dict(v["allocations"][0],decision="unrelated")])):
        with refused():
            allocated(src,wrong)
    print("PASS CC02 #203 BNK-113, returned, missing, cutoff, unrelated and duplicate allocation refused")
    base = view("MAIN")
    original = admin.execute("SELECT evidence FROM packet WHERE project='T' AND code='MAIN'").fetchone()[0]
    source = base["source"]
    doc = source["docs"][0]
    paid = allocated(source,base["voucher"])
    for field in ("measurement","annex"):
        missing = deepcopy(doc)
        del missing[field]
        with refused():
            corrected(source,missing,original,base["base"],paid)
    for i,changes in ((5,{"status":"unknown"}),(1,{"basis":None}),(4,{"value":None})):
        bad = deepcopy(original)
        bad["terms"]["components"][i].update(changes)
        with refused():
            corrected(source,doc,bad,base["base"],paid)
    for group,key in (("advance","balance"),("retention","cap")):
        bad = deepcopy(original)
        bad["terms"][group][key]="210"
        with refused():
            corrected(source,doc,bad,base["base"],paid)
    for effect in doc["effects"]:
        missing = deepcopy(doc)
        del missing["effects"][effect]
        assert blockers(missing,True)
    print("PASS CC05–07 missing measurement/annex, unknown basis/tax, advance/cap and six effects")
    token = ready("MAIN")
    receipt = send("MAIN",token)
    assert receipt==send("MAIN",dict(token,request=uuid4().hex))
    work = source["order"]+"/W1"
    with refused(), invoice_connection() as db, db.transaction():
        reserve_invoice(db,"T","MAIN","invoice","NEW-BILL",["W1"])
    assert admin.execute("SELECT decision,invoice FROM claim WHERE work=%s",(work,)).fetchone()==(
        source["decision"],None)
    print("PASS CC07 same W1 retained after 5→3, #223 new invoice rejected")


def counts(admin,code):
    scope = "T/SUB/"+code
    return admin.execute("""
        SELECT (SELECT count(*) FROM step WHERE scope=%s),
               (SELECT count(*) FROM revision WHERE scope=%s),
               (SELECT count(*) FROM transport JOIN step USING(receipt) WHERE scope=%s)
    """,(scope,scope,scope)).fetchone()


def atomic(admin):
    data = ready("FAULT")
    before = counts(admin,"FAULT")
    assert before==(2,0,2)
    admin.execute("""
        CREATE FUNCTION fail_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'simulated receipt failure'; END $$;
        CREATE TRIGGER late_failure BEFORE INSERT ON transport
        FOR EACH ROW EXECUTE FUNCTION fail_receipt()
    """)
    try:
        with refused(psycopg.errors.RaiseException):
            send("FAULT",data)
        assert counts(admin,"FAULT")==before
    finally:
        admin.execute("DROP TRIGGER late_failure ON transport; DROP FUNCTION fail_receipt()")
    assert send("FAULT",data)==send("FAULT",data)
    assert counts(admin,"FAULT")== (3,1,3)
    print("PASS CC12 forced late failure: steps/versions/receipts 2/0/2 → 2/0/2 → 3/1/3")


def separation(admin):
    data = ready("OTHER")
    admin.execute("UPDATE mandate SET duty='manager' WHERE actor='finance' AND project='T'")
    try:
        state = view("OTHER","finance")
        assert state["role"]=="approve" and not state["eligible"]
        with refused():
            send("OTHER",dict(data,token=state["token"]),"finance")
        assert counts(admin,"OTHER")== (2,0,2)
        assert send("OTHER",data)==view("OTHER")["history"][0]["receipt"]
    finally:
        admin.execute("UPDATE mandate SET duty='review' WHERE actor='finance' AND project='T'")
    with admin.transaction(force_rollback=True):
        admin.execute("UPDATE packet SET party='DIFFERENT' WHERE project='T' AND code='MAIN'")
        # Same transaction sees the temporary change, rolled back before the next case.
        with refused(Denied):
            snapshot(admin,"T","MAIN","director")
    print("PASS CC03/09 reject same reviewer after role change, independent approval, party mismatch")


def races(admin,pool):
    data = ready("RACE")
    rival = form("RACE","second")
    with connect(True) as db, db.transaction():
        rid = act(db,"T","RACE","director",data)
        retry = pool.submit(send,"RACE",dict(data,request=uuid4().hex))
        wait(db)
        loser = pool.submit(send,"RACE",rival,"second")
        wait(db,2)
    assert retry.result()==rid
    with refused():
        loser.result()
    assert counts(admin,"RACE")== (3,1,4)
    with refused():
        send("RACE",dict(data,token="changed"))
    with refused():
        send("OTHER",data)
    print("PASS CC11 concurrent retry, competing manager, stale view, key conflict and one revision")
    pending = ready("WAIT")
    for table,selector,column,error in (
        ("gate","scope='T/SUB/WAIT'","valid",Conflict),
        ("gate","scope='T/SUB/WAIT'","open_day",Conflict),
        ("auth_user","username='director'","is_active",Denied),
    ):
        with admin.transaction():
            admin.execute(f"UPDATE {table} SET {column}=false WHERE {selector}")
            future = pool.submit(send,"WAIT",pending)
            wait(admin)
        with refused(error):
            future.result()
        admin.execute(f"UPDATE {table} SET {column}=true WHERE {selector}")
    with admin.transaction():
        admin.execute("DELETE FROM mandate WHERE actor='director' AND project='T'")
        future = pool.submit(send,"WAIT",pending)
        wait(admin)
    with refused(Denied):
        future.result()
    assert counts(admin,"WAIT")== (2,0,2)
    with refused(Denied):
        send("RACE",data)
    assert view("RACE","second")["history"][0]["receipt"]==rid
    print("PASS CC09/10 real waits for source, period, active status and mandate; prior receipt preserved")


if __name__=="__main__":
    if not VALUATION_SETUP or not __debug__:
        raise SystemExit("disposable only")
    with connect() as admin, ThreadPoolExecutor(max_workers=2) as pool:
        evidence(admin)
        atomic(admin)
        separation(admin)
        races(admin,pool)

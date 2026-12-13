"""PG18 functional checks on T, which has no HTTP route."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import time

from psycopg.types.json import Jsonb

from .domain import Conflict
from .fixtures import envelope
from .service import Denied, act, snapshot
from .setup import RETURNS_SETUP, connect


@contextmanager
def denied(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("unexpected success")


def wait(db):
    for _ in range(400):
        db.execute("SELECT pg_stat_clear_snapshot()")
        if db.execute("""
            SELECT EXISTS(SELECT FROM pg_stat_activity a WHERE usename='returns_web'
                          AND pg_backend_pid()=ANY(pg_blocking_pids(a.pid)))
        """).fetchone()[0]:
            return
        time.sleep(.01)
    raise AssertionError("expected a real lock wait")


def read(lot, actor="keeper"):
    with connect(web=True) as db, db.transaction():
        return snapshot(db,"T",lot,actor)


def request(lot,key,role="keeper"):
    state = read(lot,role)
    form = dict(token=state["token"], document=key,request=key+"-1",action=state["duty"])
    if role=="manager":
        form["report"] = next(e["receipt"] for e in state["events"] if e["key"]==key)
    else:
        form.update(reason="قرار المختبر", follower="مشرف")
    return form


def write(lot,form,actor="keeper"):
    with connect(web=True) as db, db.transaction():
        return act(db,"T",lot,actor,form)


def prepare(lot,key="BACK"):
    form = request(lot,key)
    rid = write(lot,form)
    assert write(lot,dict(form,request=key+"-2"))==rid
    with denied():
        write(lot,dict(form,reason="مختلف"))
    return request(lot,key,"manager")


def approve(lot,key):
    return write(lot,prepare(lot,key),"manager")


def effects(db,lot):
    return db.execute("""
        SELECT count(d.receipt),count(a.decision_id),sum(a.qty),sum(a.amount)
        FROM report r LEFT JOIN decision d ON d.report_id=r.receipt
        LEFT JOIN effect a ON a.decision_id=d.receipt
        WHERE r.project='T' AND r.lot=%s
    """,(lot,)).fetchone()


def races(admin,web,pool):
    for lot,winner,loser in (("FIRST","REPORT","COUNT"),("LAST","COUNT","REPORT")):
        prepare(lot,"REPORT")
        prepare(lot,"COUNT")
        a,b = [request(lot,key,"manager") for key in (winner,loser)]
        with web.transaction():
            act(web,"T",lot,"manager",a)
            competing = pool.submit(write,lot,b,"manager")
            wait(web)
        with denied():
            competing.result()
        with denied():
            write(lot,request(lot,loser,"manager"),"manager")
        assert effects(admin,lot)==(1,1,-2,-220)
        print("PASS incident",lot,winner,"committed once and blocked",loser)
    approve("COUNT","COUNT")
    with denied():
        prepare_loss = request("COUNT","REPORT")
        write("COUNT",prepare_loss)
    hold = prepare("DAMAGE","REPORT")
    assert read("DAMAGE")["balance"]["available"]==18
    with denied():
        write("DAMAGE",request("DAMAGE","COUNT"))
    with denied(RuntimeError),web.transaction():
        act(web,"T","DAMAGE","manager",hold)
        assert effects(web,"DAMAGE")== (1,1,-2,-220)
        raise RuntimeError("precommit")
    assert effects(admin,"DAMAGE")== (0,0,None,None)
    assert read("DAMAGE")["balance"]["held"]==2
    with web.transaction():
        did = act(web,"T","DAMAGE","manager",hold)
        other = pool.submit(write,"DAMAGE",dict(hold,request="3"),"manager")
        wait(web)
    assert other.result()==did==write("DAMAGE",hold,"manager")
    assert read("DAMAGE")["balance"]["held"]==0
    assert effects(admin,"DAMAGE")== (1,1,-2,-220)
    print("PASS reservation, rollback after effect, concurrent retries and lost response")


def changes(admin,pool):
    prepare("DOUBLE","BACK")
    stale = prepare("DOUBLE","REST")
    write("DOUBLE",request("DOUBLE","BACK","manager"),"manager")
    for form in (stale, request("DOUBLE","REST","manager")):
        with denied():
            write("DOUBLE",form,"manager")
    assert effects(admin,"DOUBLE")== (1,1,2,200)
    assert read("DOUBLE")["events"][1]["witness"]["opening"]["qty"]==20
    print("PASS stale second report bound to 20/2200 after first approval, even on refresh")
    for lot,sql in (
        ("COST", "UPDATE book SET evidence=jsonb_set(evidence,'{stock,2,value}','1300') WHERE project='T' AND lot='COST'"),
        ("STALE", "UPDATE book SET revision=2 WHERE project='T' AND lot='STALE'"),
        ("WINDOW","UPDATE period SET ends='2026-12-30' WHERE project='T' AND code='OPEN'"),
        ("RACE","UPDATE period SET closed=true WHERE project='T' AND code='OPEN'"),
    ):
        form = prepare(lot)
        with admin.transaction():
            assert admin.execute(sql).rowcount==1
            task = pool.submit(write,lot,form,"manager")
            wait(admin)
        with denied():
            task.result()
        with denied():
            write(lot,request(lot,"BACK","manager"),"manager")
        assert effects(admin,lot)==(0,0,None,None)
        print("PASS blocked",lot,"after wait and refresh")
    admin.execute("UPDATE period SET closed=false WHERE project='T' AND code='OPEN'")
    form = prepare("REVOKE")
    with admin.transaction():
        admin.execute("UPDATE auth_user SET is_active=false WHERE username='manager'")
        task = pool.submit(write,"REVOKE",form,"manager")
        wait(admin)
    with denied(Denied):
        task.result()
    admin.execute("UPDATE auth_user SET is_active=true WHERE username='manager'")
    print("PASS deactivated account denied after lock wait")
    revoke = "DELETE FROM entitlement WHERE project='T' AND actor='manager' AND site='S1' AND owner_id='O1'"
    with admin.transaction():
        assert admin.execute(revoke).rowcount==1
        task = pool.submit(write,"REVOKE",form,"manager")
        wait(admin)
    with denied(Denied):
        task.result()
    assert effects(admin,"REVOKE")== (0,0,None,None)
    admin.execute("INSERT INTO entitlement VALUES('T','O1','S1','manager','approve')")
    write("REVOKE",form,"manager")
    admin.execute(revoke)
    with denied(Denied):
        write("REVOKE",form,"manager")
    assert effects(admin,"REVOKE")== (1,1,2,200)
    print("PASS current right after wait, approval preserved after revocation; replay denied")


def examples(admin):
    for actor in ("outsider","remote","second"):
        with denied(Denied):
            read("WORK",actor)
    with denied(Denied):
        write("WORK",request("WORK","BACK"),"manager")
    for lot,key in (("CLOSED","BACK"),("AFTER","BACK"),("INVALID","BACK"),
                    ("SERIAL","WRONG"),("VENDOR","NOTE")):
        with denied():
            write(lot,request(lot,key))
    for patch in ({"incident":None},{"source":"unknown"},{"source_version":0},{"eligible":False}):
        data = envelope("T","MISSING","O1","S1")[1]
        data["docs"]["BACK"].update(patch)
        admin.execute("UPDATE book SET evidence=%s WHERE project='T' AND lot='MISSING'",(Jsonb(data),))
        with denied():
            write("MISSING",request("MISSING","BACK"))
    assert not admin.execute("SELECT 1 FROM report").fetchone()
    approve("WORK","BACK")
    with denied():
        write("WORK",request("WORK","OVER"))
    for alias in ("BACK-1","BACK-2"):
        with denied():
            write("WORK",dict(request("WORK","REST"),request=alias))
    assert len(read("WORK")["events"])==1
    print("PASS changed document on both original and retry keys refused")
    approve("WORK","REST")
    assert effects(admin,"WORK")== (2,2,4,400)
    assert read("WORK")["balance"]["item"]==0
    for lot,difference in (("NEG",-20),("EVEN",0),("FULL",200),("VENDOR",40)):
        approve(lot,"SHIP")
        approve(lot,"NOTE")
        result = read(lot)
        assert result["events"][-1]["variance"]==difference
        assert result["balance"]["qty"]==(10 if lot=="FULL" else 18)
    with denied():
        write("VENDOR",request("VENDOR","OVER"))
    rest = approve("VENDOR","REST")
    approve("VENDOR","NOTE2")
    note = read("VENDOR")["events"][-1]
    assert note["outbound"]==rest and note["variance"]==160
    assert effects(admin,"VENDOR")== (4,4,-10,-1100)
    print("PASS scope, invalid evidence, cumulative returns, variance -20/0/200/40, no duplicate stock")


if not RETURNS_SETUP or not __debug__:
    raise SystemExit("isolated tests only")
with connect() as admin, connect(web=True) as web, ThreadPoolExecutor(1) as pool:
    for t in ("book","report","decision","effect"):
        assert not web.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",(t,)).fetchone()[0]
    examples(admin)
    races(admin,web,pool)
    changes(admin,pool)

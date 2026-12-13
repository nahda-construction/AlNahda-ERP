"""Commit boundaries and deterministic waits on PG18; project T is not exposed over HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import time

from .service import Conflict, Denied, act, snapshot
from .setup import COUNT_SETUP, connect


@contextmanager
def rejects(error):
    try:
        yield
    except error:
        pass
    else:
        raise AssertionError("unexpected success")


def read(db, lot, actor="counter"):
    with db.transaction():
        return snapshot(db,"T",lot,actor)


def write(lot, actor, data):
    with connect(web=True) as db, db.transaction():
        return act(db,"T",lot,actor,data)


def count(db, lot):
    return dict(action="count", token=read(db,lot)["token"], observed="48",
                reason="عجز مؤيد", follower="فريق المراجعة", missing="")


def approval(db, lot):
    view = read(db,lot,"manager")
    return dict(action="approve", token=view["token"], report=view["report"]["id"],
                request="first")


def wait_for_lock(admin):
    for _ in range(400):
        admin.execute("SELECT pg_stat_clear_snapshot()")
        if admin.execute("""
            SELECT EXISTS(SELECT FROM pg_stat_activity a WHERE usename='stocktake_web'
                          AND pg_backend_pid()=ANY(pg_blocking_pids(a.pid)))
        """).fetchone()[0]:
            return
        time.sleep(.01)
    raise AssertionError("the worker never waited")


def totals(admin):
    return admin.execute("""
        SELECT (SELECT count(*) FROM decision),count(*),sum(qty),sum(amount) FROM adjustment
    """).fetchone()


def run():
    with connect() as admin, connect(web=True) as web, ThreadPoolExecutor(2) as pool:
        for table in ("origin","report","decision","adjustment"):
            assert not web.execute(
                "SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",(table,)
            ).fetchone()[0]
        assert not web.execute("SELECT has_table_privilege('adjustment','INSERT')").fetchone()[0]
        first = count(web,"BULK")
        for actor in ("outsider","second","manager"):
            with rejects(Denied):
                write("BULK",actor,first)
        with rejects(ValueError):
            write("BULK","counter",dict(first,reason=" "))
        with rejects(Conflict):
            write("SERIAL","counter",dict(count(web,"SERIAL"),observed="1"))
        with rejects(Conflict):
            write("SERIAL","counter",dict(count(web,"SERIAL"),observed="1",missing="SN-3"))
        with web.transaction():
            receipt = act(web,"T","BULK","counter",first)
            rival = pool.submit(write,"BULK","counter",dict(first,observed="47"))
            wait_for_lock(web)
        with rejects(Conflict):
            rival.result()
        assert write("BULK","counter",first)==receipt
        assert read(web,"BULK")["available"]==50
        print("PASS project, owner, role, reason, piece identity and competing counts after wait")

        for lot, observed in (("UNKNOWN","48"),("EXTRA","51"),("CLOSED","48"),("EQUAL","50")):
            write(lot,"counter",dict(count(web,lot),observed=observed))
            with rejects(Conflict):
                write(lot,"manager",approval(web,lot))
            state = read(web,lot)
            assert state["available"]==50 and state["report"]["hold"]
        admin.execute("""
            INSERT INTO origin VALUES('T','SERIAL','NEW','2026-12-12 17:00+02',1,700,'SN-3')
        """)
        write("SERIAL","counter",dict(count(web,"SERIAL"),observed="1",missing="SN-2"))
        later = read(web,"SERIAL")
        assert later["proof"]["qty"]==2 and later["report"]["cost"]=="-270.00"
        assert "لاحقة" in later["report"]["hold"]
        with rejects(Conflict):
            write("SERIAL","manager",approval(web,"SERIAL"))
        write("STALE","counter",count(web,"STALE"))
        stale = approval(web,"STALE")
        admin.execute("UPDATE book SET revision=revision+1 WHERE project='T' AND lot='STALE'")
        for form in (stale,approval(web,"STALE")):
            with rejects(Conflict):
                write("STALE","manager",form)
        # The cutoff stays within December even when its end moves. Source identity
        # must change for either edit, even if the browser refreshes after the wait.
        for lot, edit in (
            ("COST", "UPDATE origin SET amount=1710 WHERE project='T' AND ref='T-COST-1'"),
            ("WINDOW", "UPDATE period SET last_day='2026-12-30' WHERE project='T' AND code='DEC'"),
        ):
            write(lot,"counter",count(web,lot))
            before = approval(web,lot)
            with admin.transaction():
                assert admin.execute(edit).rowcount == 1
                pending = pool.submit(write,lot,"manager",before)
                wait_for_lock(admin)
            with rejects(Conflict):
                pending.result()
            after = approval(web,lot)
            assert before["token"] != after["token"]
            with rejects(Conflict):
                write(lot,"manager",after)
            assert totals(admin)==(0,0,None,None)
        print("PASS locked receipt correction and period boundary changes, stale and refreshed approval refused")
        admin.execute("UPDATE period SET last_day='2026-12-31' WHERE project='T' AND code='DEC'")
        write("RACE","counter",count(web,"RACE"))
        closing = approval(web,"RACE")
        with admin.transaction():
            admin.execute("UPDATE period SET closed=true WHERE project='T' AND code='DEC'")
            waiting = pool.submit(write,"RACE","manager",closing)
            wait_for_lock(admin)
        with rejects(Conflict):
            waiting.result()
        assert totals(admin)==(0,0,None,None)
        # Reset only the synthetic clock fixture to test an independent permission race.
        admin.execute("UPDATE period SET closed=false WHERE project='T' AND code='DEC'")
        print("PASS blocked surplus, unsupported value, no difference, closed, stale and period race")

        request = approval(web,"BULK")
        with rejects(Denied):
            write("BULK","counter",request)
        revoke = "DELETE FROM permission WHERE project='T' AND actor='manager' AND owner_id='O1'"
        with admin.transaction():
            admin.execute(revoke)
            waiting = pool.submit(write,"BULK","manager",request)
            wait_for_lock(admin)
        with rejects(Denied):
            waiting.result()
        assert totals(admin)==(0,0,None,None)
        admin.execute("INSERT INTO permission VALUES ('T','O1','manager','approve')")
        with rejects(RuntimeError), web.transaction():
            act(web,"T","BULK","manager",request)
            assert totals(web)==(1,1,-2,-200)
            raise RuntimeError("synthetic pre-commit failure")
        assert totals(admin)==(0,0,None,None) and read(web,"BULK")["available"]==50
        with web.transaction():
            result = act(web,"T","BULK","manager",request)
            waiting = pool.submit(write,"BULK","manager",dict(request,request="second"))
            wait_for_lock(web)
        assert waiting.result()==result==write("BULK","manager",request)
        with admin.transaction():
            admin.execute(revoke)
        with rejects(Denied):
            write("BULK","manager",request)
        assert totals(admin)==(1,1,-2,-200)
        state = read(web,"BULK")
        assert state["available"]==48 and state["amount"]=="4800.00"
        assert state["report"]["decision"]==result and state["report"]["liability"]=="PENDING"
        print("PASS revoke before/after, rollback after leg, approval race and replay: 1 decision, 1 delta -2/-200")


if not COUNT_SETUP or not __debug__:
    raise SystemExit("setup only")
run()

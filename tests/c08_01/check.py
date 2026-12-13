"""Numeric oracles, rejection and commit boundaries, on project T only."""
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager


from .domain import Conflict, network, schedule
from .fixtures import scenario
from .service import Denied, act, snapshot
from .setup import CPM_SETUP, connect


@contextmanager
def rejects(error, text=""):
    try:
        yield
    except error as exc:
        assert text in str(exc)
    else:
        raise AssertionError("unexpected success")


def numbers():
    src = scenario("P")
    edges = src["edges"]
    end, es, ls, links = network(src["durations"], edges)
    assert end == 10 and es == dict(A=0,B=5,C=2,D=8)
    assert ls == dict(A=0,B=5,C=6,D=8) and links == [("A","B"),("B","D")]
    assert network(dict(X=6,Y=2,Z=2), [("X","Y","FF",-1), ("Y","Z","SF",2)])[:3] == (
        6, dict(X=0,Y=3,Z=3), dict(X=0,Y=4,Z=4))
    assert network(dict(X=4,Y=3), [("X","Y","FS",-2)])[1]["Y"] == 2
    assert network(dict(X=2,Y=3), [("X","Y","SF",-1)])[1]["Y"] == 0
    for edge in (["D","A","SS",-25], ["A","X","FS",0], ["A","B","?",1]):
        with rejects(Conflict):
            network(src["durations"], edges+[edge])
    p = schedule(src, 3, edges)
    assert p["rows"]["A"]["finish"] == "2026-12-13 14:00"
    assert p["rows"]["C"]["start"] == "2026-12-13 11:00"
    assert p["rows"]["D"]["finish"] == "2026-12-15 11:00"
    assert schedule(src, 2, edges)["rows"]["B"]["finish"] == "2026-12-13 17:00"
    assert schedule(src, 2, edges)["rows"]["D"]["start"] == "2026-12-15 08:00"
    assert schedule(scenario("Q"), 3, edges)["rows"]["D"]["finish"] == "2026-12-14 13:00"
    assert schedule(src, 5, edges)["rows"]["C"]["slack"] == 6
    with rejects(Conflict, "نافذة"):
        schedule(src, 200, edges)
    missing = scenario("P")
    missing["links"].pop()
    with rejects(Conflict, "نقص"):
        schedule(missing, 3, edges)
    for change in (dict(available=""), dict(project="Q"), dict(approved=False), dict(version=None), dict(item="W2")):
        bad = scenario("P")
        bad["links"][0].update(change)
        with rejects(Conflict):
            schedule(bad, 3, edges)
    print("PASS CPM forward/backward, FS/SS/FF/SF, signed lag, closed days, break, stop, window, cycle and sources")


def request(db, actor, action, **fields):
    with db.transaction():
        return dict(action=action, token=snapshot(db,"T",actor)["token"], **fields)


def write(actor, data):
    with connect(web=True) as db, db.transaction():
        return act(db,"T",actor,data)


def controls():
    with connect() as admin, connect(web=True) as db, ThreadPoolExecutor(2) as pool:
        def count():
            return admin.execute("SELECT count(*) FROM journal WHERE project='T'").fetchone()[0]

        submit = request(db,"planner","submit",hours="3",mode="normal",reason="أساس")
        with rejects(Denied):
            write("manager",submit)
        with rejects(Denied):
            write("outsider",submit)
        with rejects(RuntimeError), db.transaction():
            act(db,"T","planner",submit)
            raise RuntimeError("rollback")
        assert count() == 0
        futures = [pool.submit(write,"planner",submit) for _ in range(2)]
        assert len({f.result() for f in futures}) == count() == 1
        with rejects(Conflict):
            write("planner",dict(submit,hours="9"))
        review = request(db,"reviewer","review")
        write("reviewer", review)
        approve = request(db,"manager","approve")
        admin.execute("UPDATE source SET edition=2 WHERE project='T'")
        with rejects(Conflict):
            write("manager",approve)
        with rejects(Conflict,"إصدار"):
            write("manager",request(db,"manager","approve"))
        assert count() == 2
        # Restore the fixture for an independent permissions experiment.
        admin.execute("UPDATE source SET edition=1 WHERE project='T'")
        with admin.transaction():
            admin.execute("DELETE FROM access_right WHERE project='T' AND actor='manager'")
            future = pool.submit(write,"manager",approve)
            for _ in range(300):
                admin.execute("SELECT pg_stat_clear_snapshot()")
                if admin.execute("""
                    SELECT EXISTS(SELECT FROM pg_stat_activity a
                    WHERE pg_backend_pid()=ANY(pg_blocking_pids(a.pid)))
                """).fetchone()[0]:
                    break
                time.sleep(.01)
            else:
                raise AssertionError("no lock wait")
        with rejects(Denied):
            future.result()
        assert count() == 2
        admin.execute("INSERT INTO access_right(project,actor,duty) VALUES('T','manager','manager')")
        results = [pool.submit(write,"manager",approve) for _ in range(2)]
        assert len({f.result() for f in results}) == 1 and count() == 3
        assert write("manager",approve) == results[0].result()
        admin.execute("DELETE FROM access_right WHERE project='T' AND actor='manager'")
        with rejects(Denied):
            write("manager",approve)
        assert count() == 3
        assert not db.execute("SELECT has_table_privilege('journal','UPDATE,DELETE,TRUNCATE')").fetchone()[0]
        print("PASS rollback, replay, concurrent submit/approval, stale input, actual lock wait and revocation, immutable journal")


if not CPM_SETUP or not __debug__:
    raise SystemExit("isolated setup only")
numbers()
controls()

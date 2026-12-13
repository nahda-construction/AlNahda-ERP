"""Database cases before the browser starts its own independent timeline."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from time import sleep
from uuid import uuid4

import psycopg

from .setup import VALUATION_SETUP, connect
from .service import act, snapshot, transition, Conflict, Denied
from .evidence import check_cut, check_scope, in_warranty, package

PROJECT = "DEMO-B"


@contextmanager
def refused(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("unexpected acceptance")


def command(db, action, actor="manager", reason=""):
    state = snapshot(db,PROJECT,actor)
    return dict(action=action,token=state["token"],request=uuid4().hex,reason=reason)


def invoke(db,action,actor="manager",reason=""):
    return act(db,PROJECT,actor,command(db,action,actor,reason))


def proofs(admin):
    annex = admin.execute("SELECT annex FROM dossier").fetchone()[0]
    first,second = [r[0] for r in admin.execute("SELECT report FROM certified_cut ORDER BY seq")]
    identity = annex["binding"]
    assert not check_cut(identity,first)
    assert check_cut(identity,second,first)
    for field in identity:
        with refused():
            check_cut(dict(identity,**{field:"wrong"}),second,first)
    for field in ("previous","approval","date","issuer"):
        with refused():
            check_cut(identity,dict(second,**{field:"stale"}),first)
    for field in ("amount","source","binding","approved"):
        with refused():
            check_cut(identity,dict(second,allocation=dict(second["allocation"],**{field:"invalid"})),first)
    for i in range(4):
        bad = deepcopy(second)
        del bad["categories"][i]
        with refused():
            check_cut(identity,bad,first)
    netting = deepcopy(second)
    plus = netting["categories"][2]
    plus.update(amount="4000.00")
    netting["categories"].append(dict(plus,amount="-4000.00",binding=dict(identity,owner="another")))
    with refused():
        check_cut(identity,netting,first)
    with refused():
        check_cut(identity,dict(second,allocation=None),first)
    for label in ("A","B"):
        scope = check_scope(annex,label)
        for day in ("2026-12-12","2027-07-01"):
            with refused():
                in_warranty(scope,day)
        for field in ("scope","version","source"):
            bad = deepcopy(annex)
            bad["scopes"][label]["certificate"][field] = "foreign"
            with refused():
                check_scope(bad,label)
    # Exhibit a wrongly issued record, not byte corruption. The original bytes still match.
    for field,value in (("scope",annex["scopes"]["A"]["scope"]),("kind","manual"),("version",1)):
        bad = deepcopy(annex)
        bad["files"]["B-test"][field] = value
        state = dict(annex=bad,ready=True,report=first,events={"note":{"receipt":"prior"}})
        with refused():
            transition(admin,state,"acceptB","")
    bad = deepcopy(annex)
    bad["files"]["B-test"] = bad["files"]["A-test"]
    with refused():
        package(admin,bad)
    print("PASS H01/02/04/05/06 version, scope, expiry, missing category, allocation, binding and offset refused")


def submit(form,actor="manager"):
    with connect(True) as db, db.transaction():
        return act(db,PROJECT,actor,form)


def waiting(admin):
    for _ in range(500):
        admin.execute("SELECT pg_stat_clear_snapshot()")
        if admin.execute("""
            SELECT EXISTS (SELECT FROM pg_stat_activity WHERE usename='valuation_web'
            AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
        """).fetchone()[0]:
            return
        sleep(.01)
    raise AssertionError("missing lock wait")


SUPERSEDE = "UPDATE contracts_contractrevision SET status='SUPERSEDED' WHERE status='APPROVED' RETURNING id"


def supersession_first(admin):
    # Last operation in the disposable database, never restore approved history in place.
    with connect(True) as db,db.transaction():
        data = command(db,"reopen","deputy","فحص أهلية العقد")
    with ThreadPoolExecutor(1) as pool:
        with admin.transaction():
            assert len(admin.execute(SUPERSEDE).fetchall())==1
            pending = pool.submit(submit,data,"deputy")
            waiting(admin)
        try:
            pending.result()
        except Conflict as error:
            assert str(error)=="عقد غير نافذ"
        else:
            raise AssertionError("superseded contract still eligible")
        assert admin.execute("SELECT count(*) FROM milestone").fetchone()==(14,)
    print("PASS H09 committed supersession first blocks stale action after lock wait")


def controls(admin,db,pool):
    assert not db.execute("""
        SELECT has_any_column_privilege(current_user,'contracts_contractrevision','UPDATE')
    """).fetchone()[0]
    # Inspect blockers as admin since the opposing writer uses the setup role.
    with admin.transaction():
        with db.transaction(force_rollback=True):
            invoke(db,"stop",reason="اختبار ترتيب العقد")
            def change():
                with connect() as other,other.transaction(force_rollback=True):
                    return other.execute(SUPERSEDE).fetchall()
            writer = pool.submit(change)
            for _ in range(500):
                admin.execute("SELECT pg_stat_clear_snapshot()")
                if admin.execute("""
                    SELECT EXISTS(SELECT FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid)))
                """,(db.info.backend_pid,)).fetchone()[0]:
                    break
                sleep(.01)
            else:
                raise AssertionError("supersession did not wait for milestone")
        assert len(writer.result())==1
    print("PASS H09 milestone lock blocks revision writer until transaction end")
    with db.transaction(force_rollback=True):
        stop = command(db,"stop",reason="توقف توريد")
        with refused():
            act(db,PROJECT,"manager",dict(stop,balance="0"))
        invoke(db,"stop",reason="إيقاف")
        with refused():
            invoke(db,"acceptA")
        invoke(db,"cancel",reason="فسخ تجريبي")
        with refused():
            invoke(db,"resume",reason="محاولة")
        events = snapshot(db,PROJECT,"manager")["events"]
        for field in ("cut","costs","rights","status"):
            assert events["cancel"]["data"][field]==events["stop"]["data"][field]
    # Actual database waits, without changing any production grant.
    for change,restore,error in (
        ("UPDATE duty SET role='verify' WHERE actor='manager'",
         "UPDATE duty SET role='manager' WHERE actor='manager'",Denied),
        ("UPDATE auth_user SET is_active=false WHERE username='manager'",
         "UPDATE auth_user SET is_active=true WHERE username='manager'",Denied),
        ("UPDATE dossier SET latest=2","UPDATE dossier SET latest=1",Conflict),
    ):
        with admin.transaction():
            admin.execute(change)
            future = pool.submit(submit,stop)
            waiting(admin)
        with refused(error):
            future.result()
        admin.execute(restore)
    # The whole command, including its audit record, rolls back on a late failure.
    admin.execute("""
        CREATE FUNCTION fault() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'late failure'; END $$;
        CREATE TRIGGER fail BEFORE INSERT ON dispatch FOR EACH ROW EXECUTE FUNCTION fault()
    """)
    with refused(psycopg.errors.RaiseException):
        submit(stop)
    admin.execute("DROP TRIGGER fail ON dispatch; DROP FUNCTION fault()")
    assert admin.execute("SELECT count(*) FROM milestone").fetchone()==(0,)
    print("PASS H08/09 cancellation, reason, manual zero refused, waits for revocation/account/cut, rollback")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin, connect(True) as db, ThreadPoolExecutor(2) as pool:
        proofs(admin)
        controls(admin,db,pool)

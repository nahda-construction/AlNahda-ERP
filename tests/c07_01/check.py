"""Functional cuts, evidence refusals, real waits and rollback before the screen run."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from time import sleep
from uuid import uuid4

import psycopg

from .setup import VALUATION_SETUP, connect
from .domain import Conflict, digest, evaluate, check_limit
from .service import Denied, inspect, snapshot, freeze

A,B = "DEMO-A","DEMO-B"


@contextmanager
def refused(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("unexpected acceptance")


def proof(db,code):
    _,_,packet,context = inspect(db,code,"recorder")
    rows,groups = evaluate(packet,*context)
    docs = {e["data"]["ref"]:e["data"] for e in packet["records"]}

    def reject(ref,**bad):
        copy = deepcopy(packet)
        doc = next(e for e in copy["records"] if e["data"]["ref"]==ref)
        doc["data"].update(bad)
        doc["hash"] = digest(doc["data"])
        with refused((Conflict,KeyError)):
            evaluate(copy,*context)

    for field in packet["binding"]:
        with refused():
            evaluate(packet,dict(context[0],**{field:"different"}),*context[1:])
    with refused():
        evaluate(dict(packet,records=packet["records"][:-1]),*context)
    if code==A:
        assert set(rows)=={"I1","I2","I3"}
        assert rows["I1"]["links"]==["ISSUE","USE1","USE2","VAR","VOID"]
        assert docs["VAR"]["amount"]=="400" and docs["ISSUE"]["amount"]=="4000"
        assert rows["I1"]["original"]=="11700.00" and rows["I1"]["available"]=="4700.00"
        assert rows["I2"]["recover"]=="0.00" and rows["I2"]["fee"]=="1700.00"
        assert rows["I3"]["original"]=="2200.00"
        check_limit(rows["I1"],"4700")
        with refused():
            check_limit(rows["I1"],"5000")
        reject("OWNER-PAID",payer="another")
        reject("USE2",allocation_id=docs["USE1"]["allocation_id"])
        reject("USE1",amount="10000")
        reject("MANDATE",authorization="")
        reject("I1",signer="engineer")
        reject("ISSUE",fingerprint="stale")
        reject("I1",kind="receipt")
        reject("I3",kind="receipt")
        print("CTR04/05/06/15 approved, owner-paid, agency, active vs cancelled, duplicate, issue and variance")
        return
    for zone in ("east","west"):
        assert [rows[zone+suffix]["fee"] for suffix in ("-1","-2")]==["320.00","0.00"]
    print("CTR04 fixed fees: east 320+0 and west 320+0 for one component in February")
    assert groups=={"GROUP":"77000.00"}
    assert rows["OLD"]["revision"]!=rows["NEW"]["revision"]
    assert len({docs["Q"+str(i)]["item"] for i in range(3)})==3
    assert docs["Q0"]["item"]==docs["SHARE"]["item"]
    assert rows["MEASURE"]["net"]=="8000.00"
    assert rows["ADV"]["advance"]=="200000.00" and rows["ADV"]["fee"]=="0.00"
    with refused():
        check_limit(rows["MEASURE"],"1")
    reject("SHARE",offset="39")
    reject("F1",kind="receipt")
    reject("OTHER-BILL",signer="engineer")
    reject("F2",origin="F1",capacity="1400")
    reject("PM-ACT",kind="invoice",signer="manager")
    reject("DESIGN",item=docs["Q0"]["item"])
    reject("DESIGN",approved=False)
    reject("DESIGN",kind="receipt")
    reject("DESIGN",day="2026-01-25")
    reject("DESIGN",kind="invoice",signer="manager")
    reject("TIME",day="2026-03-01")
    reject("TIME",period="2026-01")
    reject("SUP/main/2026-02-01",terms=dict(days="30",price="30000",prorate=False))
    reject("Q2",item="wrong")
    reject("Q2",cut="2026-01-31")
    reject("Q2",unit="ton")
    reject("Q2",version=2)
    reject("Q-OLD-2",quantity="31")
    reject("GROUP",members=["MIX-Q","MIX-Q"])
    reject("OLD",revision=docs["NEW"]["revision"])
    reject("NEW",revision=docs["OLD"]["revision"])
    reject("RETRO",owner_consent="pending")
    reject("CHANGE/main/2026-02-01",approved=False)
    reject("CHANGE/main/2026-02-01",owner_consent="pending")
    reject("CORRECT",publication="elsewhere")
    with refused():
        check_limit(rows["FIRST"],"0.01")
    check_limit(rows["EXT"],"88000")
    reject("EXT",scope="old")
    reject("EXT",origin="FIRST")
    reject("ADV",condition="")
    reject("B-labor",scope="east")
    print("CTR01–03/07–14/16/17 dates, shares, units, service evidence, amendment, advance, cut refusals OK")


def form(db,code,actor="recorder"):
    return dict(token=snapshot(db,code,actor)["token"],key=uuid4().hex)


def submit(code,actor,data):
    with connect(True) as db,db.transaction():
        return freeze(db,code,actor,data)


def waiters(db,count):
    for _ in range(600):
        db.execute("SELECT pg_stat_clear_snapshot()")
        if db.execute("""SELECT count(*) FROM pg_stat_activity
            WHERE usename='valuation_web' AND wait_event_type='Lock'""").fetchone()[0]>=count:
            return
        sleep(.01)
    raise AssertionError("missing database wait")


def wait_cases(admin,web):
    data = form(web,A)
    for change,restore,error in (
        ("UPDATE mandate SET duty='read' WHERE actor='recorder'",
         "UPDATE mandate SET duty='freeze' WHERE actor='recorder'",Denied),
        ("UPDATE envelope SET valid=false","UPDATE envelope SET valid=true",Conflict),
        ("UPDATE auth_user SET is_active=false WHERE username='recorder'",
         "UPDATE auth_user SET is_active=true WHERE username='recorder'",Denied),
    ):
        with ThreadPoolExecutor(1) as pool:
            with admin.transaction():
                admin.execute(change)
                pending = pool.submit(submit,A,"recorder",data)
                waiters(admin,1)
            with refused(error):
                pending.result()
            admin.execute(restore)
    print("3 PostgreSQL waits: current grant, source and account refused after commit")


def counts(db):
    return tuple(db.execute("SELECT count(*) FROM "+t).fetchone()[0]
                 for t in ("register","entitlement","transport"))


def checks():
    with connect() as admin,connect(True) as web:
        assert web.execute("SELECT current_user").fetchone()==("valuation_web",)
        for table in ("envelope","certification","mandate","contracts_contractrevision"):
            assert not web.execute("SELECT has_table_privilege(%s,'INSERT,UPDATE,DELETE')",(table,)).fetchone()[0]
        assert not web.execute("SELECT has_column_privilege('envelope','witness','UPDATE')").fetchone()[0]
        for code in (A,B):
            with web.transaction():
                proof(web,code)
        wait_cases(admin,web)
        with refused(Denied):
            submit(A,"viewer",form(web,A,"viewer"))
        with refused(Denied):
            snapshot(web,B,"viewer")
        with refused(Conflict):
            submit(A,"recorder",form(web,B))
        admin.execute("""
            CREATE FUNCTION late_failure() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'late receipt failure'; END $$;
            CREATE TRIGGER late BEFORE INSERT ON transport FOR EACH ROW EXECUTE FUNCTION late_failure();
        """)
        with refused(psycopg.errors.RaiseException):
            submit(A,"recorder",form(web,A))
        admin.execute("DROP TRIGGER late ON transport; DROP FUNCTION late_failure()")
        assert counts(admin)==(0,0,0)
        with web.transaction(force_rollback=True):
            data = form(web,A)
            receipt = freeze(web,A,"recorder",data)
            assert freeze(web,A,"recorder",data)==receipt
            assert freeze(web,A,"recorder",form(web,A))==receipt
            assert counts(web)==(1,3,2)
            with refused(Conflict):
                freeze(web,B,"recorder",dict(form(web,B),key=data["key"]))
        assert counts(admin)==(0,0,0)
        print("restricted web, project/role, stale token, late failure rollback, replay and key conflict OK")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    checks()

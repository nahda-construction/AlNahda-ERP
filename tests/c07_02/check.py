"""Functional refusals and PostgreSQL controls. No writes to the issuer's evidence."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

import psycopg

from tests.c07_01.check import refused,waiters
from tests.c07_01.domain import Conflict,digest
from .service import A,B,Denied,act,screen,authorize,live,verify_exposure
from .setup import VALUATION_SETUP,connect


def command(db,code,actor,slot,**inputs):
    state = screen(db,code,actor)
    cmd, = [c for c in state["commands"] if c["slot"]==slot]
    return {k:v for k,v in cmd.items() if k!="label"} | inputs


def submit(code,actor,form):
    with connect(True) as db,db.transaction():
        return act(db,code,actor,form)


def counts(db):
    return tuple(db.execute("SELECT count(*) FROM "+t).fetchone()[0]
                 for t in ("decision","allocation","replay"))


def upstream(db):
    return digest([db.execute(f"SELECT to_jsonb(t)::text FROM {t} t ORDER BY 1").fetchall()
                   for t in ("register","entitlement","envelope","certification","transport","exposure")])


def check_input(web):
    for t in ("register","entitlement","transport","envelope","certification","exposure","mandate"):
        assert not web.execute("""SELECT has_table_privilege(%s,'INSERT,UPDATE,DELETE,TRUNCATE')
              OR has_any_column_privilege(%s,'INSERT,UPDATE')""",(t,t)).fetchone()[0]
    assert web.execute("SELECT count(*),count(DISTINCT receipt) FROM register").fetchone()==(2,2)
    assert web.execute("SELECT count(*) FROM entitlement").fetchone()==(28,)
    pid,anchor,_,_ = authorize(web,B,"maker")
    pin,rows,docs,packet = live(web,B,pid,anchor)
    assert rows["MEASURE"]["prior"]=="10000.00" and rows["MEASURE"]["net"]=="8000.00"
    assert rows["MEASURE"]["delta"]=="-2000.00"
    for group,fields in {
        "issue":["binding","revision","claim","version","manager","origin","component","past","source","day","amount","measurement","terms","allocation"],
        "shown":["issue","owner","authorized_by","delegate","day"],
        "notice":["claim","exposure","by","day"],
        "bridge":["pin","correct","past","notice","issuer","day"],
    }.items():
        for field in fields:
            wrong = deepcopy(packet)
            wrong[group][field] = "1" if field=="amount" else "2027-01-01" if field=="day" else "other"
            with refused(Conflict):
                verify_exposure(wrong,pin,rows,docs)
    pid,anchor,_,_ = authorize(web,A,"maker")
    _,rows,docs,_ = live(web,A,pid,anchor)
    assert [docs[k]["amount"] for k in ("USE1","USE2","VOID")]==["5000","2000","900"]
    assert docs["VOID"]["status"]=="cancelled" and rows["I1"]["available"]=="4700.00"
    print("CL01/04 read-only inputs, 2 real receipts, sealed exposure and crosswalk refusals")


def race_refusal(admin,code,actor,data,statement,restore,error):
    before = counts(admin)
    with ThreadPoolExecutor(1) as pool:
        with admin.transaction():
            admin.execute(statement)
            worker = pool.submit(submit,code,actor,data)
            waiters(admin,1)
        with refused(error):
            worker.result()
        admin.execute(restore)
    assert counts(admin)==before


def approval_waits(admin,approval):
    # Re-authorizing the same person cannot reuse a command from the earlier grant.
    clause = " WHERE actor='manager' AND project=(SELECT id FROM projects_project WHERE code='DEMO-A')"
    race_refusal(admin,A,"manager",approval,"UPDATE claim_access SET duty='read'"+clause,
                 "UPDATE claim_access SET duty='decide',generation=gen_random_uuid()"+clause,Denied)
    with refused():
        submit(A,"manager",approval)
    with connect(True) as web:
        fresh = command(web,A,"manager","multi")
    race_refusal(admin,A,"manager",fresh,"UPDATE envelope SET valid=false",
                 "UPDATE envelope SET valid=true",Conflict)
    race_refusal(admin,A,"manager",fresh,"UPDATE auth_user SET is_active=false WHERE username='manager'",
                 "UPDATE auth_user SET is_active=true WHERE username='manager'",Denied)
    before = counts(admin)
    admin.execute("""
        CREATE FUNCTION fail_last() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic late failure'; END $$;
        CREATE TRIGGER fail_last BEFORE INSERT ON replay FOR EACH ROW EXECUTE FUNCTION fail_last();
    """)
    with refused(psycopg.errors.RaiseException):
        submit(A,"manager",fresh)
    admin.execute("DROP TRIGGER fail_last ON replay; DROP FUNCTION fail_last()")
    assert counts(admin)==before and before[1]==0
    print("CL03/06 approval waits for grant, source, account. Regrant stale. Late failure rolled back",before)


def checks():
    with connect() as admin,connect(True) as web:
        before = upstream(admin)
        assert admin.execute("SELECT count(*) FROM transport").fetchone()==(2,)
        with web.transaction(force_rollback=True):
            check_input(web)
            with refused(Denied):
                screen(web,B,"inspector",archive=True)
            with refused(Denied):
                screen(web,A,"recorder")
            draft = command(web,A,"maker","multi",I1="4700",I2="600")
            for invalid in (dict(I1="5000"),dict(I2="1700.01"),dict(I1="0"),dict(I1="1.111"),
                            dict(origin="I3"),dict(token="old"),dict(phase="approve")):
                with refused((Denied,Conflict)):
                    act(web,A,"maker",draft|invalid)
            with refused(Denied):
                act(web,A,"inspector",draft)
            with refused():
                act(web,B,"maker",draft)
            rid = act(web,A,"maker",draft)
            assert act(web,A,"maker",draft)==rid
            assert act(web,A,"maker",dict(draft,key=uuid4().hex))==rid
            with refused():
                act(web,A,"maker",dict(draft,I1="1"))
            with refused():
                act(web,A,"manager",dict(draft,phase="approve"))
            assert counts(web)==(1,0,2)
            act(web,A,"checker",command(web,A,"checker","multi"))
            approval = command(web,A,"manager","multi")
            with refused():
                act(web,A,"manager",dict(approval,token=draft["token"]))
            act(web,A,"manager",approval)
            with refused():
                act(web,A,"manager",dict(command(web,A,"manager","multi"),I1="1"))
            assert counts(web)==(3,2,4)
        assert counts(web)==(0,0,0)
        assert before==upstream(admin)
        print("CL02/03/06 wrong sources, roles, stale phase and replay checks, rollback 0/0/0",before)


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    checks()

"""Observer and functional refusal cases. No test switches in HTTP."""
import copy
import os
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import django
import psycopg
from psycopg.types.json import Jsonb

if os.environ.get("DJANGO_SETTINGS_MODULE")!="tests.c06_05.settings":
    raise RuntimeError("lab only")
django.setup()

from tests.c03_03.setup import connect, VALUATION_SETUP
from .report import Hold, match, report, source, controls, rows


def refused(fn):
    try:
        fn()
    except Hold as e:
        print("HOLD",e)
        return
    raise AssertionError("expected discrepancy")


def denial(db,query,state):
    try:
        with db.transaction(force_rollback=True):
            db.execute(query)
    except psycopg.Error as exc:
        assert exc.sqlstate==state,exc
        return
    raise AssertionError(query)


def scalar(db,sql,args=()):
    return db.execute(sql,args).fetchone()[0]


def wait_case(owner,worker,change,restore,state):
    def attempt():
        try:
            worker.execute("""select cl_decide((select id from auth_user where username='acc-preparer'),
                           1,'review',%s,'lab')""",[Jsonb(report_one)])
        except psycopg.Error as exc:
            return exc.sqlstate
        raise AssertionError("stale request accepted")
    report_one=scalar(owner,"select report from cl_certificate where period=1")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with owner.transaction():
            owner.execute(change)
            result=pool.submit(attempt)
            for _ in range(500):
                if scalar(owner,"select pg_backend_pid()=ANY(pg_blocking_pids(%s))",[worker.info.backend_pid]):
                    break
                sleep(.01)
            else:
                raise AssertionError("not blocked")
        assert result.result()==state
        owner.execute(restore)
        print("CL21 observed",owner.info.backend_pid,"blocking",worker.info.backend_pid,state)
    assert not scalar(owner,"select count(*) from cl_event")


def verify(owner,worker):
    for query in ["update cl_source set digest='x'","delete from cl_event",
                  "update accounting_analysiswindow set closed=true",
                  "select acc_close_company_window(id) from cl_calendar",
                  "select acc_create_cutoff(id) from cl_calendar",
                  "update accounting_ledgerline set amount=1"]:
        denial(worker,query,"42501")
    original=source()
    from .report import calendar
    months = rows("select starts_on,ends_on from cl_calendar order by starts_on")
    calendar(months)
    refused(lambda:calendar(months[:2]+months[3:]))
    refused(lambda:calendar(months[:3]+months[2:]))
    report(12,original)
    # Standalone sensitivity fixture, excluded from both populations in the statements.
    end="2027-01-01"
    for kind in ("supplier","customer","contractor","staff","custody","inventory"):
        gl=[dict(company="N",kind=kind,party=p,project=q,owner=p,pool="stock-1",ref="R"+p,
                 cut=end,id=p,proof="GL",amount=n) for p,q,n in (("X","A",10000),("Y","B",6000))]
        book=[dict(gl[1],id="J",proof="aux-2"),dict(gl[0],id="K",proof="aux-1")]
        expected=controls(gl,"control",end)
        match(expected,controls(book,"aux",end),kind)
        for field in ("party","project","owner","pool","cut","ref","amount"):
            bad=copy.deepcopy(book)
            bad[0][field]={"party":"X","project":"A","owner":"X","pool":"other","cut":"2027-02-01",
                           "ref":"RX","amount":7000}[field]
            try:
                match(expected,controls(bad,"aux",end),kind)
            except Hold:
                continue
            raise AssertionError(field)
        swapped=[dict(book[0],amount=10000),dict(book[1],amount=6000)]
        refused(lambda:match(expected,controls(swapped,"aux",end),kind))
    print("CL07 equal 160 with 100/60 swapped, 170 vs 160, six dimensions denied")
    wrong_cut=copy.deepcopy(original)
    wrong_cut["controls"]["12"][0]["cut"]="2026-12-01"
    refused(lambda:report(12,wrong_cut))
    for field,value in [("opening_batch","other"),("centers",{"DEMO-A":"P-B"})]:
        refused(lambda:report(12,original|{field:value}))
    for path,wrong in [(("confirmations","12","stock"),40000),
                       (("confirmations","12","bank"),169999),
                       (("journal",1,"amount"),-999999),
                       (("journal",1,"key"),"OB1/cash"),
                       (("classification","output","state"),"unknown"),
                       (("classification","input","reviewer"),"publisher"),
                       (("inactive","staff","ref"),"")]:
        data=copy.deepcopy(original)
        data[path[0]][path[1]][path[2]]=wrong
        refused(lambda:report(12,data))
    print("CL04/05/06/07/09/14/17 control holds and restricted DML")
    wait_case(owner,worker,"update auth_user set is_active=false where username='acc-preparer'",
              "update auth_user set is_active=true where username='acc-preparer'","42501")
    digest=scalar(owner,"select digest from cl_source")
    wait_case(owner,worker,"update cl_source set digest='stale'",
              "update cl_source set digest='"+digest+"'","P0001")
    # Between actual review and manager approval the independent source changes.
    with owner.transaction(force_rollback=True):
        owner.execute("""select cl_decide((select id from auth_user where username='acc-preparer'),
                    1,'review',%s,'signed')""",[Jsonb(report(1,source()))])
        owner.execute("update cl_source set digest='replaced'")
        denial(owner,"""select cl_decide((select id from auth_user where username='acc-approver'),
            1,'close',(select report from cl_event where period=1),'late')""","P0001")
        assert scalar(owner,"select count(*) from cl_event")==1
    print("CL15 changed source after review denied")
    # Simulate late failure after closing, including the sealed #31 membership.
    with owner.transaction(force_rollback=True):
        owner.execute("""create function cl_late() returns trigger language plpgsql as $$
            begin if new.step='close' then raise exception 'late'; end if; return new; end $$;
            create trigger cl_abort after insert on cl_event for each row execute function cl_late()""")
        owner.execute("set local role valuation_web")
        body=Jsonb(report(1,source()))
        for user,op in [("acc-preparer","review"),("acc-approver","close")]:
            try:
                with owner.transaction():
                    owner.execute("""select cl_decide((select id from auth_user where username=%s),
                                1,%s,%s,'test')""",[user,op,body])
            except psycopg.errors.RaiseException as exc:
                assert op=="close" and exc.diag.message_primary=="late"
        assert scalar(owner,"select count(*) from cl_event")==1
        assert not scalar(owner,"select count(*) from cl_calendar where closed")
        assert not scalar(owner,"select count(*) from accounting_analysiscutoff")
        print("CL16/21 late abort preserved review only, no closure/cutoff")


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    with connect() as admin,connect(True) as web:
        verify(admin,web)

"""Owner observers and rollback-only checks on the dedicated cluster."""
import os
from uuid import uuid4
import django

if os.environ.get("DJANGO_SETTINGS_MODULE")!="tests.c05_03.settings":
    raise RuntimeError("isolated settings only")
django.setup()

from django.db import transaction
from django.contrib.auth.models import User
from tests.c03_03.setup import connect, VALUATION_SETUP
from .source import query, m, cost, expenses, current, packet


def scalar(db,sql,args=()):
    return db.execute(sql,args).fetchone()[0]


def counts(db):
    return [scalar(db,"SELECT count(*) FROM "+table) for table in (
        "costing_costeffect","costing_costmovement","costing_costreceipt","costing_costaudit",
        "costing_periodauthorization","cr_history","costing_costrequest")]


def refused_allocation(code):
    with transaction.atomic():
        query("SET LOCAL ROLE valuation_web")
        maker=User.objects.get(username="operator")
        manager=User.objects.get(username="manager")
        src=packet(manager,code)
        p=src["projects"][0]
        source=current(src)
        content=dict(part_id=src["proof"],amount="70000" if code=="MOVE" else "60000" if code=="CLOSED" else "48000",
                     distribution_reference="OVER",weights={src["destinations"]["CR-A"]:"4",
                                                            src["destinations"]["CR-B"]:"3"})
        draft=cost.save_draft(maker,p,source["scope"],kind="ALLOCATE",content=content)
        draft=cost.submit(maker,p,draft.pk,expected_revision=draft.revision)
        result=cost.decide(manager,p,draft.pk,expected_revision=draft.revision,request_key=uuid4())
        assert result.status=="HELD" and not m.CostEffect.objects.filter(request=draft).exists()
        assert current(src)==source
        transaction.set_rollback(True)
        print("CR04/06 held",code,content["amount"])


def basis_and_right():
    from .source import Hold, seal
    from .service import context
    with transaction.atomic():
        query("SET LOCAL ROLE valuation_web")
        maker=User.objects.get(username="operator")
        manager=User.objects.get(username="manager")
        fee=packet(manager,"FEE")
        for right in [None,fee["right"]|{"owner":"other"}]:
            try:
                current(fee|{"right":right,"right_seal":seal(right)})
            except Hold:
                continue
            raise AssertionError("missing or mismatched contract review")
        src=packet(manager,"MOVE")
        base=current(src)
        project=src["projects"][0]
        draft=cost.save_draft(maker,project,base["scope"],kind="ALLOCATE",content=dict(
            part_id=src["proof"],distribution_reference="OTHER-APPROVAL",amount="60000",
            weights={src["destinations"]["CR-A"]:"1"}))
        draft=cost.submit(maker,project,draft.pk,expected_revision=draft.revision)
        cost.decide(manager,project,draft.pk,expected_revision=draft.revision,request_key=uuid4())
        assert current(src)["basis"]!=base["basis"]
        try:
            context(src)
        except Hold:
            print("CR10/14 missing right, owner mismatch, competing basis rejected")
        else:
            raise AssertionError("different basis accepted")
        transaction.set_rollback(True)


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    shared=expenses()
    assert shared["SPLIT"]["shares"]=={"P1_W1":60000,"P2_W1":40000}
    assert shared["POOL"]["shares"]=={"P1_W2":50000,"POOL":30000}
    assert shared["POOL"]["receipt"]!=shared["SPLIT"]["receipt"]
    print("CR08 verified",shared)
    refused_allocation("MOVE")
    refused_allocation("CLOSED")
    basis_and_right()


def delayed(page,data,statement,restore,expected):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import sleep
    locked=Event()

    def change():
        with connect() as db,db.transaction():
            db.execute(statement)
            locked.set()
            for _ in range(600):
                db.execute("SELECT pg_stat_clear_snapshot()")
                waiters=db.execute("""SELECT pid FROM pg_stat_activity
                    WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)) AND usename='valuation_web'""").fetchall()
                if waiters:
                    print("CR14 blocked",db.info.backend_pid,waiters,expected)
                    return
                sleep(.01)
            raise AssertionError("no waiting HTTP session")

    with ThreadPoolExecutor(1) as pool:
        task=pool.submit(change)
        assert locked.wait(5)
        outcome=page.request.post("/",form=data,max_redirects=0)
        task.result()
        assert outcome.status==expected,(outcome.status,outcome.text()[:100])
    with connect() as db:
        db.execute(restore)


def controls(page,db,data):
    before=counts(db)
    for change in [dict(party="wrong"),dict(token="old"),dict(phase="permit")]:
        assert page.request.post("/",form=data|change,max_redirects=0).status in (403,409)
    delayed(page,data,"update auth_user set is_active=false where username='manager'",
            "update auth_user set is_active=true where username='manager'",403)
    delayed(page,data,"update cr_source set active=false where code='MOVE'",
            "update cr_source set active=true where code='MOVE'",409)
    delayed(page,data,"update cr_source set seal='old' where code='MOVE'",
            "update cr_source set seal='"+scalar(db,"select seal from cr_source where code='MOVE'")+"' where code='MOVE'",409)
    db.execute("""create function fail_late() returns trigger language plpgsql as $$
        begin raise exception 'late'; end $$;
        create trigger abort_late after insert on cr_history for each row execute function fail_late()""")
    failure=page.request.post("/",form=data,max_redirects=0)
    db.execute("drop trigger abort_late on cr_history; drop function fail_late()")
    assert failure.status==409 and counts(db)==before
    print("CR13/15 stale, wrong party, authority and late rollback",before)


def competing(page,code):
    result=page.evaluate("""async (code) => Promise.all([0,1].map(async n=>{
        let f=new FormData(document.querySelector('#'+code+' form'));
        if(n) f.set('key',crypto.randomUUID().replaceAll('-',''));
        return (await fetch('/',{method:'POST',body:f})).status;
    }))""",code)
    assert sorted(result)==[200,409],result
    print("CR14 competing HTTP",result)

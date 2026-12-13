"""Functional PG18 checks against project T, unavailable over HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import time

from psycopg.types.json import Jsonb

from .domain import Conflict, digest, evaluate
from .fixtures import packet
from .service import act, snapshot, Denied
from .setup import connect, VALUATION_SETUP


@contextmanager
def refused(error=Conflict):
    try:
        yield
    except error:
        return
    raise AssertionError("expected refusal")


def form_for(code):
    with connect(True) as db, db.transaction():
        state = snapshot(db,"T",code,"valuer")
        return dict(cut=str(state["index"]),token=state["token"],request=state["request_key"])


def post(code,form,actor="valuer"):
    with connect(True) as db, db.transaction():
        return act(db,"T",code,actor,form)


def counts(db,code):
    return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE project='T' AND code=%s",
                            (code,)).fetchone()[0] for table in ("valuation","covered","delivery"))


def wait(db):
    for _ in range(400):
        db.execute("SELECT pg_stat_clear_snapshot()")
        if db.execute("""
            SELECT EXISTS(SELECT FROM pg_stat_activity a WHERE usename='valuation_web'
                          AND pg_backend_pid()=ANY(pg_blocking_pids(a.pid)))
        """).fetchone()[0]:
            return
        time.sleep(.01)
    raise AssertionError("missing PG lock wait")


def cases(db):
    original = packet("T","MAIN")
    def check(name,change,*,net=False):
        data = deepcopy(original)
        change(data)
        db.execute("UPDATE packet SET evidence=%s,seal=%s WHERE project='T' AND code='MAIN'",
                   (Jsonb(data),digest(data)))
        with connect(True) as web, web.transaction():
            s = snapshot(web,"T","MAIN","valuer")
            if net:
                assert s["preview"]["gross"]=="4200.00" and s["preview"]["blocked"]
            else:
                assert s["error"]
        with refused():
            post("MAIN",form_for("MAIN"))
        assert counts(db,"MAIN")== (0,0,0)
        print("PASS blocked",name)
    check("overlapping price",lambda d:d["rates"][0].update(end=15))
    check("missing price",lambda d:d["rates"][1].update(start=16))
    check("unverified",lambda d:d["cuts"][0].update(approved=False))
    check("cutoff",lambda d:d["cuts"][0].update(through=14))
    check("period",lambda d:d.update(month="2026-11"))
    check("source twice",lambda d:d["cuts"][0]["works"].append(d["parts"][0]["work"]))
    check("invoice overlap",lambda d:d["invoiced"].append(d["stage"]["work"]))
    check("mixed coverage",lambda d:d["stage"].update(work=d["parts"][0]["work"]))
    check("missing stage evidence",lambda d:d["stage"].update(completion=""))
    check("missing manager",lambda d:d["stage"].update(by=None))
    for substitute in ("recorded","verified"):
        check(substitute,lambda d:d["parts"][0].update(certified=d["parts"][0][substitute]))
    for label,field,value in (("basis","basis",None),("after fine","basis","gross-discount-fine"),
                              ("unknown","status","unknown")):
        check(label,lambda d:d["terms"]["components"][1].update({field:value}),net=True)
    check("cap",lambda d:d["terms"]["retention"].update(used="300"),net=True)
    check("advance",lambda d:d["terms"]["advance"].update(balance="299"),net=True)
    check("duplicate component",lambda d:d["terms"]["components"].append(
        d["terms"]["components"][0]),net=True)
    check("wrong annex",lambda d:d["terms"].update(contract="other"),net=True)
    net = evaluate(original,1,None)["net"]
    assert list(net.values())==["4100.00","205.00","405.00","95.00","200.00","3545.00"]
    print("PASS retained base/net, confirmed zero, non-applicable tax and unknown")


def cent_series(db):
    def history():
        return db.execute("""
            SELECT receipt,result,witness,created,xmin::text FROM valuation
            WHERE project='T' AND code='CENT' ORDER BY cut
        """).fetchall()

    frozen = []
    requests = []
    for cut in range(1,4):
        form = form_for("CENT")
        receipt = post("CENT",form)
        requests.append((form,receipt))
        series = history()
        assert series[:-1]==frozen and len(series)==cut
        frozen = series
        for original,rid in requests:
            assert post("CENT",original)==rid
            assert post("CENT",dict(original,request="retry-"+original["cut"]))==rid
        assert counts(db,"CENT")== (cut,cut,cut*2)
        assert history()==frozen
        if cut==1:
            revised = packet("T","CENT")
            revised["rates"][0]["price"]="0.9999"
            with refused(RuntimeError), db.transaction():
                db.execute("UPDATE packet SET evidence=%s,seal=%s WHERE project='T' AND code='CENT'",
                           (Jsonb(revised),digest(revised)))
                state = snapshot(db,"T","CENT","valuer")
                assert state["error"]=="تغيرت نسخة السلسلة"
                raise RuntimeError("rollback fixture change")
    rows = [record[1]["rows"][0] for record in frozen]
    assert [row["exact"] for row in rows]==["0.3333","0.6666","0.9999"]
    assert [row["total"] for row in rows]==["0.33","0.67","1.00"]
    assert [row["previous"] for row in rows]==["0.00","0.33","0.67"]
    assert [row["period"] for row in rows]==["0.33","0.34","0.33"]
    separate = Decimal("0.3333").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)*3
    assert separate==Decimal("0.99") and separate!=Decimal(rows[-1]["total"])
    print("PASS PG series immutable including xmin; retries same and new keys; standalone 0.99 excluded")


def controls(admin,web,pool):
    for actor in ("other","outsider","viewer"):
        with refused(Denied):
            post("FAULT",form_for("FAULT"),actor)
    form = form_for("FAULT")
    with refused(RuntimeError), web.transaction():
        act(web,"T","FAULT","valuer",form)
        assert counts(web,"FAULT")== (1,4,1)
        raise RuntimeError("precommit")
    assert counts(admin,"FAULT")== (0,0,0)
    print("PASS unauthorized action; rollback after coverage and receipt")
    form = form_for_race = form_for("RACE")
    with web.transaction():
        receipt = act(web,"T","RACE","valuer",form)
        other = pool.submit(post,"RACE",dict(form,request="alias"))
        wait(web)
    assert other.result()==receipt==post("RACE",form)
    for key in (form["request"],"alias"):
        with refused():
            post("RACE",dict(form,request=key,token="changed"))
    assert counts(admin,"RACE")== (1,4,2)
    print("PASS concurrent replay, response loss and conflicting transport")
    with refused(RuntimeError), admin.transaction():
        admin.execute("UPDATE auth_user SET is_active=false WHERE username='valuer'")
        future = pool.submit(post,"RACE",form_for_race)
        wait(admin)
        raise RuntimeError("rollback leaves current actor eligible")
    assert future.result()==receipt
    with admin.transaction():
        admin.execute("UPDATE auth_user SET is_active=false WHERE username='valuer'")
        future = pool.submit(post,"RACE",form_for_race)
        wait(admin)
    with refused(Denied):
        future.result()
    admin.execute("UPDATE auth_user SET is_active=true WHERE username='valuer'")
    print("PASS actor rollback vs deactivation during receipt wait")
    for code,sql in [
        ("CHANGE","UPDATE packet SET evidence=jsonb_set(evidence,'{parts,0,qty}','\"7\"') WHERE project='T' AND code='CHANGE'"),
        ("CLOSE","UPDATE packet SET closed=true WHERE project='T' AND code='CLOSE'"),
        ("REVOKE","DELETE FROM access_right WHERE project='T' AND actor='valuer'"),
    ]:
        form = form_for(code)
        with admin.transaction():
            admin.execute(sql)
            future = pool.submit(post,code,form)
            wait(admin)
        with refused(Denied if code=="REVOKE" else Conflict):
            future.result()
        assert counts(admin,code)==(0,0,0)
        print("PASS after real wait",code)
    with refused(Denied):
        post("RACE",form_for_race)
    assert counts(admin,"RACE")== (1,4,2)
    print("PASS no receipt access after revocation, history retained")


if not VALUATION_SETUP or not __debug__:
    raise SystemExit("isolated checks only")

with connect() as admin, connect(True) as web, ThreadPoolExecutor(1) as pool:
    for table in ("valuation","covered","delivery"):
        assert not web.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE')",(table,)).fetchone()[0]
    cases(admin)
    cent_series(admin)
    controls(admin,web,pool)

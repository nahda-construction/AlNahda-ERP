"""All commands run in one caller-owned READ COMMITTED transaction."""
from datetime import date
from uuid import uuid4

from tests.c03_03.domain import Conflict, digest, evaluate, require
from tests.c03_03.service import Denied, decode


# Business date of this December simulation only. The audit clock is separate.
LAB_DAY = date(2026,12,23)


def lock_source(db,project,code,actor,duties):
    # A waiting action reads each mutable input only under its protecting lock.
    access = db.execute("""
        SELECT m.party,m.duty FROM packet p JOIN mandate m USING(project,party)
        JOIN auth_user u ON u.username=m.actor
        WHERE p.project=%s AND code=%s AND m.actor=%s AND u.is_active
        FOR SHARE OF m,u
    """,(project,code,actor)).fetchone()
    if not access or access[1] not in duties:
        raise Denied
    party,duty = access
    locked = db.execute("""
        SELECT seal,evidence,closed FROM packet
        WHERE project=%s AND code=%s AND party=%s FOR UPDATE
    """,(project,code,party)).fetchone()
    if not locked:
        raise Denied
    seal,raw,closed = locked
    src = decode(raw)
    if src.get("scope")!=f"{project}/{party}/{code}":
        raise Denied
    require(digest(src)==seal,"تغير دليل المصدر")
    return duty,src,closed


def claims(db,works):
    return dict(db.execute("""
        SELECT work,coalesce(invoice,decision) FROM claim WHERE work=ANY(%s)
    """,(works,)).fetchall())


def reserve_invoice(db,project,code,actor,invoice,parts):
    """Fixture-only invoice coverage; no payment data and no HTTP endpoint."""
    _,src,closed = lock_source(db,project,code,actor,{"invoice"})
    require(not closed and invoice.strip() and parts and len(set(parts))==len(parts))
    allowed = set(src["cuts"][0]["works"])
    if src["stage"]:
        allowed.add(src["stage"]["work"])
    works = [src["order"]+"/"+part for part in parts]
    require(set(works)<=allowed and not claims(db,works),"تداخل تغطية")
    for work in works:
        db.execute("INSERT INTO claim(work,invoice) VALUES(%s,%s)",(work,invoice))


def read_origin(db,project,code,src):
    key = (project,code)
    row = db.execute("""
        SELECT cut,actor,receipt,witness,result FROM valuation
        WHERE project=%s AND code=%s ORDER BY cut DESC LIMIT 1
    """,key).fetchone()
    if not row:
        if src["invoiced"]:
            raise Conflict("فاتورة سابقة للتقييم")
        raise Conflict("الصافي مجهول" if code=="BASIS" else "لا تقييم محفوظ مؤهل")
    cut,author,origin,raw,result = row
    witness,value = decode(raw),decode(result)
    if witness["scope"]!=src["scope"]:
        raise Denied
    # Only the first saved cut per closed sample is in this lab.
    require(cut==1 and src==witness, "نسخة مستبدلة")
    require("net" in value and value==evaluate(src,cut,None),"تغير التقييم أو الصافي")
    works = value["coverage"]
    covered = db.execute("""
        SELECT work FROM covered WHERE project=%s AND code=%s AND cut=%s ORDER BY work
    """,(*key,cut)).fetchall()
    require(sorted(works)==[w for w, in covered],"أجزاء غير مطابقة")
    seal = digest(src)
    token = digest([project,code,author,"value",src,seal,False,cut])
    payload = digest([str(cut),token])
    require(origin==digest([project,code,cut,author,payload,value]) and db.execute("""
        SELECT 1 FROM delivery WHERE project=%s AND code=%s AND actor=%s
        AND fingerprint=%s AND receipt=%s
    """,(*key,author,payload,origin)).fetchone(),"إيصال تقييم غير مطابق")
    require(src["month"]==LAB_DAY.strftime("%Y-%m") and src["cuts"][0]["reviewed"]<=LAB_DAY.day,
            "التقييم خارج يوم العينة")
    return origin,value,digest([origin,seal,cut,value,sorted(works),LAB_DAY.isoformat()])


def snapshot(db,project,code,actor):
    duty,src,closed = lock_source(db,project,code,actor,{"review","manager"})
    try:
        origin,value,stamp = read_origin(db,project,code,src)
    except Conflict as exc:
        return {"error":str(exc)}
    review = db.execute("""
        SELECT receipt,reviewer,stamp,reviewed_at FROM financial_review WHERE origin=%s
    """,(origin,)).fetchone()
    decision = db.execute("""
        SELECT a.receipt,a.manager,a.approved_at,e.net,e.recorded_at,a.stamp,e.event_day
        FROM approval a JOIN entitlement_event e ON a.receipt=e.decision WHERE a.origin=%s
    """,(origin,)).fetchone()
    works = value["coverage"]
    links = claims(db,works)
    state = dict(day=LAB_DAY,origin=origin,source=src,value=value,stamp=stamp,review=review,
                 decision=decision,duty=duty,request_key=uuid4().hex,
                 token=digest([actor,duty,origin,stamp,review[0] if review else None]))
    if review:
        require(review[2]==stamp,"تغير دليل المراجعة")
    if decision:
        require(decision[5]==stamp and decision[6]==LAB_DAY and all(links.get(w)==decision[0] for w in works))
    elif closed:
        state["error"] = "فترة مقفلة"
    elif links:
        state.update(error="تداخل فاتورة، حجب المستخلص كله",overlap=sorted(links),
                     preserved=sorted(set(works)-links.keys()))
    elif duty=="manager" and not review:
        state["error"] = "لم تتم المراجعة المالية"
    else:
        state["eligible"] = (duty=="review" and not review) or (duty=="manager" and review[1]!=actor)
    return state


def act(db,project,code,actor,form):
    state = snapshot(db,project,code,actor)
    require(set(form)=={"action","token","origin","request"} and all(v.strip() for v in form.values()))
    action = form["action"]
    if action!=state.get("duty") and "duty" in state:
        raise Denied
    require(state.get("origin")==form["origin"],"تقييم غير مطابق")
    origin,stamp = state["origin"],state["stamp"]
    payload = digest([actor,action,origin,form["token"]])
    key = (actor,form["request"])
    old = db.execute("SELECT payload,receipt FROM replay WHERE actor=%s AND request=%s",key).fetchone()
    if old:
        require(old[0]==payload,"تغير الطلب")
        return old[1]
    prior = db.execute("""
        SELECT receipt,actor FROM action_log WHERE origin=%s AND action=%s
    """,(origin,action)).fetchone()
    if prior:
        require(prior[1]==actor and db.execute("""
            SELECT 1 FROM replay WHERE actor=%s AND payload=%s AND receipt=%s
        """,(actor,payload,prior[0])).fetchone(),"قرار سابق على النسخة")
        receipt = prior[0]
    else:
        require(state.get("eligible") and form["token"]==state["token"],
                state.get("error","تغيرت المعاينة"))
        receipt = digest([action,actor,stamp,payload])
        if action=="review":
            db.execute("""
                INSERT INTO financial_review(origin,stamp,reviewer,receipt) VALUES(%s,%s,%s,%s)
            """,(origin,stamp,actor,receipt))
        else:
            value = state["value"]
            db.execute("""
                INSERT INTO approval(origin,stamp,manager,receipt) VALUES(%s,%s,%s,%s)
            """,(origin,stamp,actor,receipt))
            db.execute("""
                INSERT INTO entitlement_event(decision,gross,net,currency,event_day) VALUES(%s,%s,%s,'EGP',%s)
            """,(receipt,value["gross"],value["net"]["due"],LAB_DAY))
            for work in value["coverage"]:
                db.execute("INSERT INTO claim(work,decision) VALUES(%s,%s)",(work,receipt))
        db.execute("""
            INSERT INTO action_log(receipt,origin,action,actor,stamp) VALUES(%s,%s,%s,%s,%s)
        """,(receipt,origin,action,actor,stamp))
    # Different packets have independent locks but share the actor's transport keys.
    inserted = db.execute("""
        INSERT INTO replay VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING receipt
    """,(*key,payload,receipt)).fetchone()
    require(inserted, "مفتاح مستخدم لطلب آخر")
    return receipt

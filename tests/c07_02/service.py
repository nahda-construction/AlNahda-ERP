"""One caller-owned READ COMMITTED transaction per request."""
from collections import defaultdict
from uuid import uuid4

from psycopg.types.json import Jsonb

from tests.c03_03.service import Denied, decode
from tests.c07_01.domain import digest, require, number, money
from .source import sources, verify_exposure


A,B = "DEMO-A","DEMO-B"
WORK = ("draft","review","approve","issue")
FOLLOW = ("assign","reply","close")
ROLES = dict(draft="prepare",review="review",approve="decide",issue="decide",
             assign="prepare",reply="follow",close="review")
LABELS = dict(draft="إعداد",review="مراجعة",approve="اعتماد",issue="إصدار داخلي",
              assign="تسجيل الاعتراض وتكليف المتابع",reply="رد المسؤول",close="إغلاق الاعتراض")
SLOTS = {A:{"multi":WORK,"rival":WORK},B:{"objection":FOLLOW,"correction":WORK}}


def authorize(db,code,actor):
    # A coarse gate is sufficient for the two synthetic packets. Re-read after any wait.
    gate = db.execute("""
        SELECT g.project,g.pin FROM claim_gate g JOIN projects_project p ON g.project=p.id
        WHERE p.code=%s AND EXISTS (SELECT FROM claim_access a WHERE a.project=g.project AND a.actor=%s)
        FOR UPDATE OF g
    """,(code,actor)).fetchone()
    if not gate or code not in SLOTS:
        raise Denied
    pid,pin = gate
    grant = db.execute("""
        SELECT a.duty,a.generation FROM claim_access a JOIN auth_user u ON u.username=a.actor
        WHERE a.project=%s AND a.actor=%s AND u.is_active FOR SHARE OF a,u
    """,(pid,actor)).fetchone()
    if not grant or grant[0] not in {*ROLES.values(),"read"}:
        raise Denied
    return pid,pin,grant[0],str(grant[1])


def history(db,pid):
    events = {}
    for slot,phase,actor,receipt,logged,details,seal in db.execute("""
        SELECT slot,phase,actor,receipt,logged,details,seal FROM decision
        WHERE project=%s ORDER BY logged,receipt
    """,(pid,)):
        data = decode(details)
        require(digest(data)==seal and data["actor"]==actor and data["project"]==str(pid))
        require(data["slot"]==slot and data["phase"]==phase and data["receipt"]==receipt)
        events[slot,phase] = dict(data=data,seal=seal,receipt=receipt,logged=logged,label=LABELS[phase])
    return events


def live(db,code,pid,anchor):
    pin,rows,docs = sources(db,pid,code)
    packet = None
    if code==B:
        row = db.execute("SELECT packet,seal,valid FROM exposure WHERE project=%s",(pid,)).fetchone()
        require(row and row[2] and digest(decode(row[0]))==row[1],"تعرض غير صالح")
        packet = verify_exposure(decode(row[0]),pin,rows,docs)
    require(digest([pin,packet])==anchor,"لم يطابق أصل القطع")
    return pin,rows,docs,packet


def allocated(db,pid):
    return defaultdict(lambda:money(0),db.execute("""
        SELECT origin,sum(amount) FROM allocation WHERE project=%s GROUP BY origin
    """,(pid,)).fetchall())


def document(slot,inputs,context,used):
    pin,rows,docs,packet = context
    if slot=="correction":
        require(set(inputs)=={"reason"} and 0<len(inputs["reason"].strip())<=200)
        ref = packet["issue"]["origin"]
        require(not used[ref])
        amounts = {ref:-money(rows[ref]["deficit"])}
    else:
        require(set(inputs)=={"I1","I2"})
        amounts = {"I1":number(inputs["I1"],2)}
        if inputs["I2"]:
            amounts["I2"] = number(inputs["I2"],2)
    lines = []
    prior = current = money(0)
    for ref,value in amounts.items():
        r,f = rows[ref],docs[ref]
        rule = docs[r["rule"]]
        require(rule["frequency"]=="monthly" and f["day"][:7]==pin["cut"][:7])
        before = money(r["prior"])+used[ref]
        if slot=="correction":
            require(before+value==money(r["net"]) and value<0)
        else:
            require(0<value<=money(r["available"])-used[ref],"يتجاوز متاح الأصل")
        prior += before
        current += value
        lines.append(dict(origin=ref,component=r["component"],revision=r["revision"],
                          evidence=f,rule=rule,share=r,links=[docs[k] for k in r["links"]],
                          previous=str(before),amount=str(money(value)),total=str(before+value)))
    return dict(pin=pin,period=pin["cut"][:7],claim=packet["issue"]["claim"] if packet else slot,
                version=2 if packet else 1,history=packet,reason=inputs.get("reason",""),
                lines=lines,previous=str(prior),amount=str(current),total=str(prior+current))


def ticket(code,actor,grant,anchor,slot,phase,events):
    path = SLOTS[code][slot]
    idx = path.index(phase)
    parent = events[slot,path[idx-1]]["seal"] if idx else None
    return digest([code,actor,grant,anchor,slot,phase,parent])


def screen(db,code,actor,archive=False):
    pid,anchor,duty,grant = authorize(db,code,actor)
    events = history(db,pid)
    state = dict(code=code,archive=archive,events=list(events.values()),commands=[])
    if archive:
        return state
    pin,rows,docs,packet = live(db,code,pid,anchor)
    used = allocated(db,pid)
    refs = ["I1","I2"] if code==A else ["MEASURE"]
    state.update(pin=pin,packet=packet,balances=[
        dict(ref=k,net=rows[k]["net"],previous=str(money(rows[k]["prior"])+used[k]),
             available=str(max(money(0),money(rows[k]["net"])-money(rows[k]["prior"])-used[k])))
        for k in refs])
    for slot,path in SLOTS[code].items():
        phase = next((p for p in path if (slot,p) not in events),None)
        if phase=="close" and events[slot,"reply"]["data"]["actor"]==actor:
            continue
        if phase and ROLES[phase]==duty:
            state["commands"].append(dict(slot=slot,phase=phase,label=LABELS[phase],
                token=ticket(code,actor,grant,anchor,slot,phase,events),key=uuid4().hex))
    return state


def follow(phase,inputs,actor,events,packet):
    expected = {"reply"} if phase=="reply" else set()
    require(set(inputs)==expected)
    if phase=="assign":
        return dict(history=packet,responsible="handler",status="مفتوح",date="2026-03-01")
    case = events["objection","assign"]["data"]["body"]
    require(case["history"]==packet)
    if phase=="reply":
        require(actor==case["responsible"] and 0<len(inputs["reply"].strip())<=300)
        return dict(case,reply=inputs["reply"],status="تم الرد",date="2026-03-02")
    reply = events["objection","reply"]["data"]
    if reply["actor"]==actor:
        raise Denied
    return dict(reply["body"],status="مغلق",date="2026-03-03")


def transition(events,slot,phase,inputs,actor,context,used):
    if slot=="objection":
        return follow(phase,inputs,actor,events,context[3])
    if phase=="draft":
        return document(slot,inputs,context,used)
    require(not inputs)
    original = events[slot,"draft"]["data"]
    doc = original["body"]
    require(actor!=original["actor"])
    if phase=="issue":
        approved = events[slot,"approve"]["data"]["body"]
        require(approved==doc and context[0]==doc["pin"] and context[3]==doc["history"])
        return approved
    if phase=="approve":
        review = events[slot,"review"]["data"]
        require(review["actor"]!=actor and review["body"]==doc)
    fresh = document(slot,original["inputs"],context,used)
    require(fresh==doc,"تغيرت نسخة المطالبة")
    return fresh


def act(db,code,actor,form):
    pid,anchor,duty,grant = authorize(db,code,actor)
    slot,phase,key = form["slot"],form["phase"],form["key"]
    require(slot in SLOTS[code] and phase in SLOTS[code][slot] and 0<len(key.strip())<=100)
    if duty!=ROLES[phase]:
        raise Denied
    events = history(db,pid)
    path = SLOTS[code][slot]
    require(all((slot,s) in events for s in path[:path.index(phase)]))
    require(form["token"]==ticket(code,actor,grant,anchor,slot,phase,events),"نسخة أو منحة قديمة")
    inputs = {k:v for k,v in form.items() if k not in ("slot","phase","key","token")}
    request = digest([code,actor,slot,phase,form["token"],inputs])
    old = db.execute("SELECT request,receipt FROM replay WHERE actor=%s AND key=%s",(actor,key)).fetchone()
    previous = events.get((slot,phase))
    if old:
        require(previous and old==(request,previous["receipt"]))
        return old[1]
    if previous:
        require(previous["data"]["request"]==request,"سبق تثبيت قرار مختلف")
        receipt = previous["receipt"]
    else:
        context = live(db,code,pid,anchor)
        body = transition(events,slot,phase,inputs,actor,context,allocated(db,pid))
        receipt = str(uuid4())
        data = dict(project=str(pid),actor=actor,grant=grant,slot=slot,phase=phase,
                    inputs=inputs,body=body,receipt=receipt,request=request,token=form["token"])
        db.execute("""INSERT INTO decision(project,slot,phase,actor,receipt,details,seal)
                      VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                   (pid,slot,phase,actor,receipt,Jsonb(data),digest(data)))
        if phase=="approve":
            for line in body["lines"]:
                db.execute("INSERT INTO allocation(project,slot,origin,amount) VALUES(%s,%s,%s,%s)",
                           (pid,slot,line["origin"],line["amount"]))
    # The same actor can submit a key on two projects with different project gates.
    inserted = db.execute("""INSERT INTO replay VALUES(%s,%s,%s,%s)
                              ON CONFLICT DO NOTHING RETURNING receipt""",
                          (actor,key,request,receipt)).fetchone()
    require(inserted,"مفتاح مستخدم بطلب مختلف")
    return receipt

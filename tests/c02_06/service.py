"""Serialized actions on one isolated origin envelope; callers own the transaction."""
import hashlib
import json
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .domain import Conflict, balances, movement, require


class Denied(Exception):
    pass


def decode(data):
    return json.loads(data) if isinstance(data,str) else data


def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()


def snapshot(db,project,lot,actor):
    right = db.execute("""
        SELECT g.duty,b.owner_id,b.site,b.period_code FROM book b
        JOIN entitlement g USING(project,owner_id,site)
        JOIN auth_user u ON u.username=g.actor
        WHERE b.project=%s AND b.lot=%s AND g.actor=%s AND u.is_active
        FOR SHARE OF g,u
    """,(project,lot,actor)).fetchone()
    if not right:
        raise Denied
    duty,owner,site,period = right
    start,end,closed = db.execute("""
        SELECT starts,ends,closed FROM period WHERE project=%s AND code=%s FOR SHARE
    """,(project,period)).fetchone()
    row = db.execute("""
        SELECT material,cutoff,revision,evidence FROM book
        WHERE project=%s AND lot=%s AND owner_id=%s AND site=%s AND period_code=%s
        FOR UPDATE
    """,(project,lot,owner,site,period)).fetchone()
    require(row, "تغير النطاق")
    material,cutoff,revision,data = row
    cutoff = cutoff.astimezone(ZoneInfo("Africa/Cairo"))
    src = decode(data)
    require(src["scope"]==dict(project=project,owner=owner,site=site,material=material,unit="EA")
            and start<=cutoff.date()<=end)
    src.update(prefix=f"{project}-{lot}",revision=revision,period=period,closed=closed,
               start=str(start),end=str(end),cutoff=cutoff.isoformat())
    rows = db.execute("""
        SELECT r.receipt,r.document,r.actor,r.reason,r.follower,r.witness,r.created,r.reserved,
               d.receipt,d.actor,d.created,a.qty,a.amount,a.item_delta,a.release_qty,
               a.outbound,a.credit,a.variance
        FROM report r LEFT JOIN decision d ON d.report_id=r.receipt
        LEFT JOIN effect a ON a.decision_id=d.receipt
        WHERE r.project=%s AND r.lot=%s ORDER BY r.created,r.receipt
    """,(project,lot)).fetchall()
    events = []
    for r in rows:
        proof = decode(r[5])
        doc = proof["docs"][r[1]]
        events.append(dict(receipt=r[0],key=r[1],actor=r[2],reason=r[3],follower=r[4],
                           witness=proof,doc=doc,kind=doc["kind"],created=r[6].isoformat(),
                           reserved=r[7],decision=r[8],manager=r[9],when=r[10],qty=r[11],
                           amount=r[12],item=r[13],released=r[14],outbound=r[15],
                           credit=r[16],variance=r[17]))
    token = digest([actor,duty,src,[(e["receipt"],e["decision"]) for e in events]])
    for event in events:
        event["awaiting"] = (event["kind"]=="ship" and event["decision"]
                             and not any(e["outbound"]==event["decision"] for e in events))
    return dict(project=project,lot=lot,duty=duty,source=src,balance=balances(src,events),
                events=events,token=token,
                options=[k for k in src["docs"] if k!="COUNT" and not any(e["key"]==k for e in events)])


def witness(state, own=None):
    # The hold created by this very report was not part of its opening balance.
    prior = [e for e in state["events"] if e["receipt"] != own]
    balance = balances(state["source"], prior)
    cut = dict(qty=balance["qty"], held=balance["held"], pieces=balance["pieces"],
               value=str(balance["value"]), item=str(balance["item"]),
               movements=[e["decision"] for e in prior if e["decision"] and e["qty"]],
               reservations=[e["receipt"] for e in prior if e["reserved"] and not e["decision"]])
    return dict(state["source"], opening=cut)


def act(db,project,lot,actor,form):
    state = snapshot(db,project,lot,actor)
    src,action,key = state["source"],form["action"],form["document"]
    if action!=state["duty"] or (key=="COUNT" and project!="T"):
        raise Denied
    base = {"action","token","document","request"}
    fields = {"reason","follower"} if action=="prepare" else {"report"}
    if set(form)!=base|fields or not all(s.strip() for s in form.values()):
        raise ValueError
    # The book lock serializes the transport namespace, including aliases on replay.
    binding = (project,lot,actor,form["request"])
    payload = digest({k:v for k,v in form.items() if k!="request"})
    previous = db.execute("""
        SELECT payload FROM transmission WHERE project=%s AND lot=%s AND actor=%s AND transport=%s
    """,binding).fetchone()
    if previous:
        require(previous[0]==payload, "تغير محتوى الطلب بالمفتاح نفسه")
    else:
        db.execute("INSERT INTO transmission VALUES (%s,%s,%s,%s,%s)", (*binding,payload))
    old = next((e for e in state["events"] if e["key"]==key), None)
    if old:
        if action=="prepare":
            require((actor,form["reason"],form["follower"]) ==
                    (old["actor"],old["reason"],old["follower"]), "تعارض مع المحضر المحفوظ")
            return old["receipt"]
        if actor==old["actor"] or form["report"]!=old["receipt"]:
            raise Denied
        if old["decision"]:
            return old["decision"]
    require(form["token"]==state["token"], "تغير السجل أو الدليل، أعد القراءة")
    if action=="prepare":
        movement(state,key)
        doc = src["docs"][key]
        proof = witness(state)
        receipt = digest([project,lot,key,actor,proof,form["reason"],form["follower"]])
        db.execute("""
            INSERT INTO report(receipt,project,lot,document,event_id,kind,actor,reason,
                               follower,witness,reserved)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,(receipt,project,lot,key,doc["incident"],doc["kind"],actor,form["reason"],
              form["follower"],Jsonb(proof),doc["qty"] if doc["kind"]=="damage" else 0))
        return receipt
    require(old and old["witness"]==witness(state,old["receipt"]),
            "تغير أصل المحضر أو رصيد إعداده، يلزم فحص مستقل")
    effect = movement(state,key,own=old["receipt"])
    decision = digest([actor,old["receipt"],"approved"])
    db.execute("INSERT INTO decision(receipt,report_id,event_id,actor) VALUES(%s,%s,%s,%s)",
               (decision,old["receipt"],old["doc"]["incident"],actor))
    db.execute("""
        INSERT INTO effect(decision_id,qty,amount,item_delta,release_qty,outbound,credit,variance)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
    """,(decision,effect["qty"],effect["amount"],effect["item"],effect["released"],
          effect["outbound"],effect["credit"],effect["variance"]))
    return decision

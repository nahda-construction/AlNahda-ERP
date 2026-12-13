"""One immutable count cut per isolated group. All writes use the caller's transaction."""
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb


class Conflict(Exception):
    pass


class Denied(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def cairo(ts):
    return ts.astimezone(ZoneInfo("Africa/Cairo"))


def money(value):
    return None if value is None else str(value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def snapshot(db, project, lot, actor):
    access = db.execute("""
        SELECT g.duty,b.owner_id,b.period_code FROM book b
        JOIN permission g USING(project,owner_id)
        JOIN auth_user u ON u.username=g.actor
        WHERE b.project=%s AND b.lot=%s AND g.actor=%s AND u.is_active
        FOR SHARE OF g,u
    """, (project,lot,actor)).fetchone()
    if not access:
        raise Denied
    duty, owner, period = access
    first, last, closed = db.execute("""
        SELECT first_day,last_day,closed FROM period
        WHERE project=%s AND code=%s FOR SHARE
    """, (project,period)).fetchone()
    book = db.execute("""
        SELECT location,material,unit,holder,method,cutoff,revision FROM book
        WHERE project=%s AND lot=%s AND owner_id=%s AND period_code=%s FOR UPDATE
    """, (project,lot,owner,period)).fetchone()
    if not book:
        raise Conflict("تغير نطاق الجرد")
    site,material,unit,holder,method,cutoff,revision = book
    if not first <= cairo(cutoff).date() <= last:
        raise Conflict("تاريخ القطع خارج الفترة")
    rows = db.execute("""
        SELECT ref,effective,qty,amount,piece FROM origin
        WHERE project=%s AND lot=%s ORDER BY effective,ref FOR SHARE
    """, (project,lot)).fetchall()
    if not rows or any((piece is not None) != (method=="ID") for *_,piece in rows):
        raise Conflict("مصدر الرصيد غير مؤيد")
    sources = [dict(ref=ref, date=cairo(ts).isoformat(), qty=q, amount=money(v), piece=sn)
               for ref,ts,q,v,sn in rows if ts<=cutoff]
    if not sources:
        raise Conflict("لم يثبت الرصيد عند القطع")
    qty = sum(s["qty"] for s in sources)
    value = (sum(Decimal(s["amount"]) for s in sources)
             if all(s["amount"] is not None for s in sources) else None)
    proof = dict(project=project,lot=lot,owner=owner,site=site,material=material,unit=unit,
                 holder=holder,method=method,cutoff=cairo(cutoff).isoformat(),period=period,
                 first=first.isoformat(),last=last.isoformat(),
                 revision=revision,closed=closed,qty=qty,value=money(value),sources=sources,
                 later=len(rows)!=len(sources))
    record = db.execute("""
        SELECT r.receipt,r.created,r.actor,r.reason,r.follower,r.observed,r.missing,
               r.delta,r.value_delta,r.hold,r.witness,r.liability,d.receipt,d.created,d.actor,a.qty,a.amount
        FROM report r LEFT JOIN decision d ON d.report_id=r.receipt
        LEFT JOIN adjustment a ON a.decision_id=d.receipt
        WHERE r.project=%s AND r.lot=%s
    """, (project,lot)).fetchone()
    result = None
    remaining = [s["piece"] for s in sources if s["piece"]]
    available = qty
    if record:
        rid,created,author,reason,who,count,missing,delta,cost,hold,old,liability,did,when,manager,dq,dv = record
        if isinstance(old,str):
            old = json.loads(old)
        if did:
            available += dq
            value = value + dv if value is not None else None
            if missing in remaining:
                remaining.remove(missing)
        elif old != proof:
            hold = "تغيرت الفترة أو نسخة الرصيد"
        result = dict(id=rid,liability=liability,created=cairo(created).isoformat(),author=author,reason=reason,
                      follower=who,count=count,missing=missing,delta=delta,cost=money(cost),
                      hold=hold,original=old,decision=did,manager=manager,
                      when=cairo(when).isoformat() if when else None)
    return dict(project=project,lot=lot,duty=duty,proof=proof,report=result,
                available=available,amount=money(value),remaining=remaining,
                average=money(Decimal(proof["value"])/qty)
                if method=="MWA" and proof["value"] is not None else None,
                token=digest([actor,duty,proof,record[0] if record else None]))


def evaluate(proof, observed, missing):
    delta = observed - proof["qty"]
    pieces = {s["piece"]:s["amount"] for s in proof["sources"] if s["piece"]}
    cost = None
    if proof["method"]=="ID" and delta < 0:
        if delta != -1 or missing not in pieces:
            raise Conflict("يلزم تعيين القطعة الناقصة من أصلها")
        if pieces[missing] is not None:
            cost = -Decimal(pieces[missing])
    elif missing:
        raise Conflict("هوية قطعة غير منطبقة")
    elif delta < 0 and proof["value"] is not None:
        cost = Decimal(proof["value"]) * delta / proof["qty"]
    if proof["closed"]:
        hold = "فترة مغلقة دون أثر رجعي"
    elif proof["later"]:
        hold = "حركة لاحقة تستلزم المراجعة"
    elif delta > 0:
        hold = "زيادة بلا سند"
    elif not delta:
        hold = "مطابق دون تسوية"
    elif cost is None or proof["value"] is None:
        hold = "قيمة غير مؤكدة"
    else:
        hold = ""
    return delta, money(cost), hold


def act(db, project, lot, actor, form):
    state = snapshot(db, project, lot, actor)
    proof, report = state["proof"], state["report"]
    action = form["action"]
    if action != state["duty"]:
        raise Denied
    receipt = digest([project,lot,actor,form])
    if report and receipt in (report["id"],report["decision"]):
        return receipt
    if state["token"] != form["token"]:
        raise Conflict("تغيرت النسخة، أعد القراءة")
    if action == "count":
        if set(form) != {"action","token","observed","missing","reason","follower"}:
            raise ValueError
        if report:
            raise Conflict("سبق إثبات العد")
        observed = int(form["observed"])
        reason, follower = form["reason"].strip(), form["follower"].strip()
        if not reason or not follower or not 0 <= observed <= 2147483647:
            raise ValueError
        missing = form["missing"] or None
        delta, cost, hold = evaluate(proof,observed,missing)
        db.execute("""
            INSERT INTO report(receipt,project,lot,cutoff,actor,reason,follower,witness,
                               observed,missing,delta,value_delta,hold)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (receipt,project,lot,proof["cutoff"],actor,reason,follower,Jsonb(proof),
              observed,missing,delta,cost,hold))
    else:
        if set(form) != {"action","token","report","request"} or not form["request"].strip():
            raise ValueError
        if not report or report["id"] != form["report"] or report["author"] == actor:
            raise Denied
        if report["decision"]:
            return report["decision"]
        if report["hold"]:
            raise Conflict(report["hold"])
        if evaluate(proof,report["count"],report["missing"]) != (report["delta"],report["cost"],""):
            raise Conflict("تعذر إثبات الفرق")
        db.execute("INSERT INTO decision(receipt,report_id,actor) VALUES(%s,%s,%s)",
                   (receipt,report["id"],actor))
    return receipt

"""One locked packet for the contract, period, supporting acts and balances."""
import json
from uuid import uuid4

from psycopg.types.json import Jsonb

from .domain import Conflict, digest, evaluate, require


class Denied(Exception):
    pass


def decode(value):
    return json.loads(value) if isinstance(value,str) else value


def snapshot(db,project,code,actor):
    access = db.execute("""
        SELECT a.party,a.duty FROM packet p
        JOIN access_right a USING(project,party)
        JOIN auth_user u ON u.username=a.actor
        WHERE p.project=%s AND code=%s AND a.actor=%s AND u.is_active
        FOR SHARE OF u,a
    """,(project,code,actor)).fetchone()
    if not access:
        raise Denied
    party,duty = access
    row = db.execute("""
        SELECT seal,evidence,closed FROM packet
        WHERE project=%s AND code=%s AND party=%s FOR UPDATE
    """,(project,code,party)).fetchone()
    if not row:
        raise Denied
    seal,raw,closed = row
    src = decode(raw)
    require(src.get("scope")==f"{project}/{party}/{code}")
    history = [dict(cut=n,actor=user,receipt=r,result=decode(value),created=created,source=decode(proof))
               for n,user,r,value,created,proof in db.execute("""
        SELECT cut,actor,receipt,result,created,witness FROM valuation
        WHERE project=%s AND code=%s ORDER BY cut
    """,(project,code))]
    # A replacement packet must never transfer the former contractor's history.
    if any(entry["source"].get("scope")!=src["scope"] for entry in history):
        raise Denied
    index = len(history)+1
    token = digest([project,code,actor,duty,src,seal,closed,index])
    state = dict(source=src,history=history,token=token,request_key=uuid4().hex,
                 can_save=duty=="value",index=index)
    try:
        require(not closed,"الفترة مقفلة")
        require(digest(src)==seal,"تغير المصدر المعتمد")
        # A closed lab series cannot switch the basis of earlier cuts.
        if history:
            require(digest(history[-1]["source"])==seal,"تغيرت نسخة السلسلة")
        if index<=len(src["cuts"]):
            state["preview"] = evaluate(src,index,history[-1]["result"] if history else None)
    except Conflict as exc:
        state["error"] = str(exc)
    except (TypeError,KeyError,ValueError,ArithmeticError):
        state["error"] = "دليل ناقص"
    return state


def act(db,project,code,actor,form):
    state = snapshot(db,project,code,actor)
    if not state["can_save"]:
        raise Denied
    require(set(form)=={"request","token","cut"} and all(x.strip() for x in form.values()))
    ns = (project,code,actor,form["request"])
    payload = digest([form["cut"],form["token"]])
    existing = db.execute("""
        SELECT fingerprint,receipt FROM delivery WHERE project=%s AND code=%s AND actor=%s AND request=%s
    """,ns).fetchone()
    if existing:
        require(existing[0]==payload,"تعارض مفتاح الطلب")
        return existing[1]
    index = int(form["cut"])
    require(1<=index<=state["index"])
    if index<state["index"]:
        # Reconnect only to this actor's original submission, never advance to a later cut.
        receipt = db.execute("""
            SELECT receipt FROM delivery WHERE project=%s AND code=%s AND actor=%s AND fingerprint=%s
        """,(*ns[:3],payload)).fetchone()
        require(receipt,"نسخة عرض مختلفة")
        receipt = receipt[0]
    else:
        require(not state.get("error"),state.get("error"))
        require(form["token"]==state["token"],"تغير المصدر بعد العرض")
        value = state.get("preview")
        require(value and "net" in value,"الصافي محجوب")
        receipt = digest([project,code,index,actor,payload,value])
        db.execute("""
            INSERT INTO valuation(project,code,cut,actor,receipt,witness,result)
            VALUES(%s,%s,%s,%s,%s,%s,%s)
        """,(project,code,index,actor,receipt,Jsonb(state["source"]),Jsonb(value)))
        for work in value["coverage"]:
            db.execute("INSERT INTO covered VALUES(%s,%s,%s,%s)",(project,code,work,index))
    db.execute("INSERT INTO delivery VALUES(%s,%s,%s,%s,%s,%s)",(*ns,payload,receipt))
    return receipt

"""One caller-owned READ COMMITTED transaction for each screen operation."""
from uuid import uuid4
from psycopg.types.json import Jsonb

from tests.c03_03.domain import Conflict, digest, money, number, require
from tests.c03_03.service import Denied, decode
from tests.c03_04.service import claims, read_origin
from .domain import allocated, blockers, corrected


def authority(db, project, actor):
    # Mandate and preparation rights already belong to the disposable predecessor fixture.
    if actor=="valuer":
        row = db.execute("""
            SELECT 'draft' FROM access_right m JOIN auth_user u ON u.username=m.actor
            WHERE project=%s AND party='SUB' AND actor=%s AND u.is_active AND duty='value'
            FOR SHARE OF u,m
        """,(project,actor)).fetchone()
    else:
        row = db.execute("""
            SELECT duty FROM mandate m JOIN auth_user u ON u.username=m.actor
            WHERE project=%s AND party='SUB' AND actor=%s AND u.is_active AND duty IN ('review','manager')
            FOR SHARE OF u,m
        """,(project,actor)).fetchone()
    if not row:
        raise Denied
    return "approve" if row[0]=="manager" else row[0]


def predecessor(db,project,source,src):
    origin,value,stamp = read_origin(db,project,"MAIN",src)
    decision = source["decision"]
    require(origin==source["origin"] and stamp==source["stamp"] and source["scope"]==src["scope"]
            and source["contract"]==src["contract"] and source["order"]==src["order"])
    row = db.execute("""
        SELECT r.receipt,a.receipt,e.gross,e.net,e.currency,e.event_day
        FROM financial_review r JOIN approval a USING(origin,stamp)
        JOIN entitlement_event e ON e.decision=a.receipt
        WHERE a.origin=%s AND a.stamp=%s
    """,(origin,stamp)).fetchone()
    require(row and row[:5]==(source["review"],decision,money(value["gross"]),
            money(value["net"]["due"]),source["currency"]) and row[5].isoformat()==source["event_day"]
            and claims(db,value["coverage"])==dict.fromkeys(value["coverage"],decision),
            "قرار أو تغطية غير مؤيدة")
    return dict(qty=src["parts"][0]["qty"],due=value["net"]["due"],gross=value["gross"],
                components=value["net"],day=source["event_day"],terms=src["terms"])


def snapshot(db,project,code,actor):
    role = authority(db,project,actor)
    scope = f"{project}/SUB/{code}"
    src,closed = None,False
    if code=="MAIN":
        packet = db.execute("""
            SELECT seal,evidence,closed FROM packet WHERE project=%s AND code='MAIN'
            AND party='SUB' FOR UPDATE
        """,(project,)).fetchone()
        if not packet:
            raise Denied
        seal,raw,closed = packet
        src = decode(raw)
        require(seal==digest(src))
    gate = db.execute("SELECT open_day,valid FROM gate WHERE scope=%s FOR UPDATE",(scope,)).fetchone()
    if not gate:
        raise Denied
    require(gate[1],"سند غير متاح")
    raw,seal,proof,checksum = db.execute("""
        SELECT source,seal,voucher,proof FROM evidence_set WHERE scope=%s
    """,(scope,)).fetchone()
    source,voucher = decode(raw),decode(proof)
    require(source["scope"]==scope and digest(source)==seal and digest(voucher)==checksum)
    paid = allocated(source,voucher)
    if src:
        base = predecessor(db,project,source,src)
    else:
        gross = str(money(number(source["quantity"])*number(source["price"])))
        base = dict(qty=source["quantity"],due=gross,gross=gross,day=source["event_day"])
    require(paid<money(base["due"]))
    rows = db.execute("""
        SELECT r.receipt,s.details FROM revision r JOIN step s USING(scope,receipt)
        WHERE scope=%s ORDER BY version
    """,(scope,)).fetchall()
    history = [dict(receipt=r,**decode(data)) for r,data in rows]
    state = dict(scope=scope,source=source,voucher=voucher,base=base,history=history,
                 role=role,actor=actor,request_key=uuid4().hex)
    if len(rows)==len(source["docs"]):
        return state
    parent = rows[-1][0] if rows else source["decision"]
    prior = history[-1]["result"] if rows else base
    doc = source["docs"][len(rows)]
    result = corrected(source,doc,src,prior,paid)
    errors = blockers(doc,gate[0] and not closed)
    details = dict(doc=doc,result=result,errors=errors,source_seal=seal,payment_seal=checksum)
    stamp = digest([scope,parent,details])
    steps = db.execute("""
        SELECT action,receipt,actor FROM step WHERE scope=%s AND parent=%s AND stamp=%s
    """,(scope,parent,stamp)).fetchall()
    done = {action:receipt for action,receipt,_ in steps}
    participants = {who for _,_,who in steps}
    next_role = "draft" if not done else None if errors else "review" if "review" not in done else "approve"
    state.update(details=details,parent=parent,stamp=stamp,done=done,eligible=next_role==role and actor not in participants,
                 token=digest([actor,role,stamp,done]))
    return state


def act(db,project,code,actor,form):
    view = snapshot(db,project,code,actor)
    require(set(form)=={"action","request","token"} and all(x.strip() for x in form.values()))
    role,scope = view["role"],view["scope"]
    if form["action"]!=role:
        raise Denied
    payload = digest([scope,actor,role,form["token"]])
    key = actor,form["request"]
    old = db.execute("SELECT payload,receipt FROM transport WHERE actor=%s AND key=%s",key).fetchone()
    if old:
        require(old[0]==payload,"مفتاح مستخدم")
        return old[1]
    receipt = digest([payload,"step"])
    if not db.execute("SELECT 1 FROM step WHERE receipt=%s",(receipt,)).fetchone():
        require(view.get("eligible") and view["token"]==form["token"],"تغيرت النسخة أو الأهلية")
        details = view["details"]
        db.execute("""
            INSERT INTO step(receipt,scope,parent,action,actor,stamp,details)
            VALUES(%s,%s,%s,%s,%s,%s,%s)
        """,(receipt,scope,view["parent"],role,actor,view["stamp"],Jsonb(details)))
        if role=="approve":
            db.execute("INSERT INTO revision VALUES(%s,%s,%s,%s,%s)",
                       (scope,len(view["history"])+1,view["parent"],receipt,details["doc"]["id"]))
    require(db.execute("""
        INSERT INTO transport VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING receipt
    """,(*key,payload,receipt)).fetchone(),"تعارض النقل")
    return receipt

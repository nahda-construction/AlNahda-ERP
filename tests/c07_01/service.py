"""One immutable February packet per contract. Caller owns the transaction."""
from uuid import uuid4
from psycopg.types.json import Jsonb
from tests.c03_03.service import Denied, decode
from .domain import digest, evaluate, money, require


def inspect(db,code,actor):
    access = db.execute("""
        SELECT m.duty,p.id FROM mandate m JOIN auth_user u ON m.actor=u.username
        JOIN projects_project p ON p.id=m.project
        WHERE m.actor=%s AND u.is_active AND p.code=%s FOR SHARE OF m,u
    """,(actor,code)).fetchone()
    if not access:
        raise Denied
    duty,pid = access
    raw,seal,valid = db.execute("""
        SELECT witness,seal,valid FROM envelope WHERE project=%s FOR UPDATE
    """,(pid,)).fetchone()
    packet = decode(raw)
    require(valid and digest(packet)==seal,"تغير الدليل")
    db.execute("SELECT lock_rights_sources(%s)",(pid,))
    contract = db.execute("""
        SELECT o.id,c.id FROM projects_project p JOIN projects_party o ON p.owner_party_id=o.id
        JOIN contracts_ownercontract c ON c.project_id=p.id
        WHERE p.id=%s AND p.code=%s AND p.status='ACTIVE' AND o.active AND c.status='ACTIVE'
    """,(pid,code)).fetchone()
    require(contract)
    owner,cid = contract
    binding = dict(code=code,project=str(pid),owner=str(owner),contract=str(cid),currency="EGP")
    revisions = db.execute("""
        SELECT id,valid_from,status FROM contracts_contractrevision
        WHERE contract_id=%s AND approved_by_id IS NOT NULL AND approved_at IS NOT NULL
        ORDER BY valid_from
    """,(cid,)).fetchall()
    require(revisions and [s for _,_,s in revisions]==["SUPERSEDED"]*(len(revisions)-1)+["APPROVED"])
    starts = [d.isoformat() for _,d,_ in revisions]+["9999-12-31"]
    require(len(set(starts))==len(starts))
    windows = [(str(r[0]),starts[i],starts[i+1]) for i,r in enumerate(revisions)]
    items = {str(i) for i, in db.execute("""
        SELECT n.id FROM projects_worknode n JOIN projects_worknode s ON s.id=n.parent_id
        WHERE n.project_id=%s AND s.project_id=n.project_id AND n.status='ACTIVE'
          AND s.status='ACTIVE' AND s.node_type='SCOPE' AND n.node_type='ITEM' AND n.unit='م²'
    """,(pid,))}
    certs = {who:(role,start.isoformat(),end.isoformat()) for who,role,start,end in db.execute(
        "SELECT signer,capacity,first_day,last_day FROM certification WHERE project=%s",(pid,))}
    return duty,seal,packet,(binding,windows,items,certs)


def snapshot(db,code,actor):
    duty,seal,packet,context = inspect(db,code,actor)
    rows,groups = evaluate(packet,*context)
    pid = packet["binding"]["project"]
    saved = db.execute("SELECT receipt,actor,logged,seal FROM register WHERE project=%s",(pid,)).fetchone()
    if saved:
        stored = {ref:decode(raw) for ref,raw in db.execute(
            "SELECT origin,details FROM entitlement WHERE project=%s",(pid,))}
        require(saved[3]==seal and stored==rows,"اختلاف النسخة المثبتة")
    totals = {}
    for row in rows.values():
        total = totals.setdefault(row["component"],{})
        for field in ("original","prior","available","delta","deficit"):
            total[field] = str(money(total.get(field,0))+money(row[field]))
    return dict(code=code,packet=packet,duty=duty,rows=rows,totals=totals,groups=groups,
                saved=saved,seal=seal,token=digest([actor,duty,seal,rows,groups]))


def freeze(db,code,actor,form):
    state = snapshot(db,code,actor)
    if state["duty"]!="freeze":
        raise Denied
    require(set(form)=={"key","token"} and form["token"]==state["token"])
    key = form["key"]
    require(isinstance(key,str) and 0<len(key.strip())<=100)
    packet = state["packet"]
    pid = packet["binding"]["project"]
    old = db.execute("SELECT payload,receipt FROM transport WHERE actor=%s AND key=%s",
                     (actor,key)).fetchone()
    if old:
        require(state["saved"] and old==(state["token"],state["saved"][0]))
        return old[1]
    if state["saved"]:
        receipt = state["saved"][0]
    else:
        receipt = str(uuid4())
        db.execute("INSERT INTO register(project,receipt,actor,seal,cut) VALUES(%s,%s,%s,%s,%s)",
                   (pid,receipt,actor,state["seal"],packet["cut"]))
        for ref,row in state["rows"].items():
            db.execute("INSERT INTO entitlement VALUES(%s,%s,%s,%s)",(pid,ref,row["component"],Jsonb(row)))
    result = db.execute("""
        INSERT INTO transport VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING receipt
    """,(actor,key,state["token"],receipt)).fetchone()
    require(result)
    return receipt

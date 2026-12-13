"""Current eligibility is checked separately from immutable history."""
from datetime import timezone
from tests.c03_03.service import decode
from tests.c07_01.domain import digest, evaluate, require, money


def sources(db,pid,code):
    db.execute("SELECT lock_claim_input(%s)",(pid,))
    rec = db.execute("""
        SELECT e.witness,e.seal,r.receipt,r.cut,r.logged,p.owner_party_id,c.id
        FROM envelope e JOIN register r USING(project)
        JOIN projects_project p ON p.id=r.project JOIN projects_party o ON o.id=p.owner_party_id
        JOIN contracts_ownercontract c ON c.project_id=p.id
        WHERE e.valid AND e.seal=r.seal AND r.actor='recorder' AND r.project=%s AND p.code=%s
          AND p.status='ACTIVE' AND o.active AND c.status='ACTIVE'
    """,(pid,code)).fetchone()
    require(rec,"تغيّر مصدر الحق")
    raw,seal,receipt,cut,logged,owner,cid = rec
    packet = decode(raw)
    require(digest(packet)==seal and cut.isoformat()==packet["cut"])
    binding = dict(code=code,project=str(pid),contract=str(cid),owner=str(owner),currency="EGP")
    revisions = db.execute("""
        SELECT id,valid_from,status FROM contracts_contractrevision
        WHERE approved_at IS NOT NULL AND approved_by_id IS NOT NULL AND contract_id=%s ORDER BY valid_from
    """,(cid,)).fetchall()
    starts = [d.isoformat() for _,d,_ in revisions]+["9999-12-31"]
    require(len(starts)==len(set(starts)) and
            [s for _,_,s in revisions]==["SUPERSEDED"]*(len(revisions)-1)+["APPROVED"])
    windows = [(str(r[0]),starts[i],starts[i+1]) for i,r in enumerate(revisions)]
    items = {str(i) for i, in db.execute("""
        SELECT n.id FROM projects_worknode n JOIN projects_worknode s ON s.id=n.parent_id
        WHERE n.project_id=%s AND n.project_id=s.project_id AND s.node_type='SCOPE'
          AND n.node_type='ITEM' AND n.status='ACTIVE' AND s.status='ACTIVE' AND n.unit='م²'
    """,(pid,))}
    certs = {who:(role,start.isoformat(),end.isoformat()) for who,role,start,end in db.execute(
        "SELECT signer,capacity,first_day,last_day FROM certification WHERE project=%s",(pid,))}
    expected,_ = evaluate(packet,binding,windows,items,certs)
    rows = {}
    for ref,component,details in db.execute(
            "SELECT origin,component,details FROM entitlement WHERE project=%s",(pid,)):
        row = decode(details)
        require(component==row["component"] and ref==row["source"])
        rows[ref] = row
    require(expected==rows,"اختلاف الحق المثبت")
    # Stable across different session time zones.
    pin = dict(binding=binding,receipt=receipt,seal=seal,cut=packet["cut"],
               logged=logged.astimezone(timezone.utc).isoformat(),rows=digest(rows))
    docs = {e["data"]["ref"]:e["data"] for e in packet["records"]}
    return pin,rows,docs


def verify_exposure(packet,pin,rows,docs):
    old,shown,notice,bridge = (packet[k] for k in ("issue","shown","notice","bridge"))
    past,correct = docs["PAST"],docs["CORRECT"]
    r = rows["MEASURE"]
    require(old["binding"]==pin["binding"] and old["revision"]==r["revision"])
    require(old["claim"]=="B-20" and old["version"]==1 and old["manager"]=="manager")
    require(old["origin"]==past["target"]==correct["target"]=="MEASURE")
    require(old["component"]==r["component"] and old["past"]==digest(past))
    require(old["source"]==digest(docs["MEASURE"]) and old["day"]==past["day"])
    require(old["measurement"]==docs["MEASURE"] and old["terms"]==docs[r["rule"]])
    require(old["allocation"]==past)
    require(past["status"]=="published" and past["ref"]==correct["publication"])
    require(money(old["amount"])==money(past["amount"])==money(r["prior"]))
    require(shown["issue"]==digest(old) and shown["owner"]==pin["binding"]["owner"])
    require(shown["authorized_by"]==old["manager"] and shown["delegate"]=="delegate-B")
    require(notice["by"]==shown["delegate"] and notice["exposure"]==digest(shown))
    require(notice["text"] and notice["ref"] and notice["claim"]==old["claim"])
    require(old["day"]<=shown["day"]<=notice["day"]<correct["day"]<=bridge["day"]==pin["cut"])
    require(bridge==dict(day=pin["cut"],pin=pin,notice=digest(notice),correct=digest(correct),
                         past=digest(past),issuer="independent-controller"))
    require(money(r["prior"])-money(r["net"])==money(r["deficit"])>0 and money(r["available"])==0)
    return packet

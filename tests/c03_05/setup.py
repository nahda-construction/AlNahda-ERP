"""Disposable fixture issuer, independent of the web role and correction commands."""
from pathlib import Path
from psycopg.types.json import Jsonb

from tests.c03_04 import service as approval
from tests.c03_04.setup import VALUATION_SETUP, connect, generate
from tests.c03_03.domain import digest

EFFECTS = dict(payment="retain", invoices="clear", demand="none", publication="none",
               rights="cleared", coverage="preserve")
CASES = ("MAIN","CHAIN","OVER","CLOSED","HOLD","RACE","FAULT","WAIT","OTHER")


def original(db, project):
    for actor in ("finance", "director"):
        with db.transaction():
            view = approval.snapshot(db, project, "MAIN", actor)
            receipt = approval.act(db, project, "MAIN", actor, dict(
                action=view["duty"], token=view["token"], origin=view["origin"],
                request=view["request_key"]))
    if project == "P":
        assert receipt == "1ce09b3ede51dfbcb80878ef7e00c023d5be203c24e7bf193d1687ade2d5e25a"
        print("CC01 #223 regenerated", receipt)
    return receipt, view


def issue(project, code, original_id, view):
    scope = f"{project}/SUB/{code}"
    mixed = code == "MAIN"
    contract = scope + "/K1"
    order = contract + "/ORDER"
    decision = original_id if mixed else scope + "/N07-approved"
    docs = []
    for index, qty in enumerate((["3"] if mixed else ["6"] if code=="OVER" else ["18","16"]),1):
        ref = scope + f"/C{index}"
        doc = dict(id=ref, decision=decision, day=f"2026-12-{25+index}", reason="تصحيح قياس مؤيد",
                   effects=dict(EFFECTS), impact_ref=ref+"/IMPACT", tax="na",
                   measurement=dict(work=order+"/W1", ref=ref+"/SITE", by="engineer",
                                    old="5" if mixed else "20" if index==1 else "18", qty=qty))
        if mixed:
            doc["measurement"]["original"] = view["source"]["certificates"][order+"/W1"]["ref"]
            doc["annex"] = dict(id=ref+"/ADV-2", contract=contract, replaces="NET-1",
                                ref=contract+"/ADV", approved_by="terms-issuer", recover="250")
        if code=="HOLD":
            doc["effects"]["publication"] = "pending"
        docs.append(doc)
    source = dict(scope=scope, decision=decision, event_day="2026-12-23", through="2026-12-25",
                  contract=contract, order=order, currency="EGP", docs=docs)
    if mixed:
        source.update(origin=view["origin"], stamp=view["stamp"], review=view["review"][0])
    else:
        source.update(basis="N07-v1", quantity="20", price="1000", deductions="na")
    amount = "1200.00" if mixed else "8000.00"
    voucher = dict(id=scope+"/PV1", version=1, issuer="payment-register", approved="voucher-controller",
                   day="2026-12-24", currency="EGP", status="executed", amount=amount,
                   allocations=[dict(decision=decision, scope=scope, order=order, amount=amount)])
    return source, voucher


if __name__=="__main__":
    if not VALUATION_SETUP or not __debug__:
        raise SystemExit("setup only")
    generate()
    packets = []
    with connect() as admin, connect(True) as writer:
        for project in ("P","T"):
            rid, view = original(writer, project)
            for code in CASES:
                src, voucher = issue(project,code,rid,view)
                packets.append((src,voucher,code))
        with admin.transaction():
            admin.execute(Path(__file__).with_name("schema.sql").read_text())
            for src,voucher,code in packets:
                admin.execute("INSERT INTO evidence_set VALUES(%s,%s,%s,%s,%s)",
                              (src["scope"],Jsonb(src),digest(src),Jsonb(voucher),digest(voucher)))
                admin.execute("INSERT INTO gate(scope,open_day) VALUES(%s,%s)",(src["scope"],code!="CLOSED"))

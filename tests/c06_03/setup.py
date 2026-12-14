"""Test-only certificate authorities. No HTTP issuer or client-supplied money."""
import os
from pathlib import Path
from decimal import Decimal

from psycopg.types.json import Jsonb
from tests.c06_02.setup import seed, connect
from tests.c06_02.service import seal
from .settings import VALUATION_SETUP
from .upstream import payable, replay


def publish(db):
    from django.contrib.auth.models import User

    def put(category, ref, **fields):
        data = dict(company="N", project="P", currency="EGP", version=1, id=ref,
                    cut="2026-12-31", issuer=category+"-office", **fields)
        db.execute("INSERT INTO ct_input VALUES (%s,%s,%s,%s)",(category,ref,Jsonb(data),seal(data)))
        return data

    db.execute("INSERT INTO ct_period VALUES ('2026-12',true,'2026-12-31',1)")
    accounts = ["till1","till2","bank","wallet","small","facility"]
    for name, amount, extra in zip(accounts,[20000,10000,80000,9000,500,500],[0,0,0,0,0,200],strict=True):
        put("account",name,opening=str(amount),facility=str(extra),
            authority="FACILITY-1" if extra else None, owner="N")
    origins = {}

    def debt(ref, party, amount, direction="OUT", due=18, early=False, group=None):
        if ref in ("FIRST","LAST"):
            row = payable(db,ref)
            assert row and row[5:10]==("N",party,"P","EGP","1")
            source = dict(id=ref, upstream=seal(row), receipt=row[0])
        else:
            source = put("prior",ref,party=party,amount=str(amount),direction=direction,
                         accepted="2026-12-13",approval="PRIOR-"+ref,group=group or ref)
        origins[ref]=put("terms",ref,party=party,source=seal(source),direction=direction,
                         due=f"2026-12-{due:02}",early=early,contract="TERM-"+ref,
                         approved="2026-12-14",condition="confirmed",group=group or ref)

    debt("FIRST","V1",None,due=20,group="L2")
    debt("LAST","V1",None,due=21,group="L2")
    debt("SUP","V2",8000)
    debt("SUB","builder",10000)
    debt("REC","customer",10000,"IN")
    debt("EXCESS","customer",10000,"IN")
    debt("OLDER","client",600,"IN",16)
    debt("NEWER","client",700,"IN",17)
    debt("SOON","V2",200,due=25)
    debt("EARLY","V2",200,due=25,early=True)
    debt("SPLIT1","V2",800,group="together")
    debt("SPLIT2","V2",800,group="together")
    for ref,party,value in (("REC08","worker",1250),("LIMIT","V2",1000),
                            ("NOFUNDS","V2",600),("CREDIT","V2",600),
                            ("RACE","V2",500),("WAIT","V2",60),("PO","V2",2000)):
        debt(ref,party,value)
    parties = ["V1","V2","customer","client","builder","worker","N","employee1","vendor1","builder1"]
    for name,duty in [("clerk","prepare"),("audit","review"),("chief","approve"),
                      ("delegate","delegate"),("purchase","po"),("cashier","execute"),
                      ("reconcile","match"),("foreign","execute"),("partial","read")]:
        User.objects.create_user(name,password=os.environ["VALUATION_PASSWORD"])
        db.execute("INSERT INTO ct_gate VALUES (%s,%s,%s,%s,%s,%s,'2026-12-25',1)",
                   (name,duty,"Q" if name=="foreign" else "P",
                    ["V1"] if name=="partial" else parties,accounts,1000 if duty=="delegate" else 0))

    db.execute("UPDATE ct_gate SET history_p1=true WHERE actor IN ('chief','audit')")

    # A grant authorizes only a decision on the lab clock, never a bank instruction.
    def case(code, refs, amount, account="bank", *, direction="OUT", party=None,
             kind="debt", day=20, result=None, target=None, linked=None, proof=None):
        if refs:
            party=origins[refs[0]]["party"]
            direction=origins[refs[0]]["direction"]
        date=f"2026-12-{day:02}"
        facts=dict(direction=direction,party=party,account=account,amount=f"{Decimal(str(amount)):.2f}",
                   kind=kind,target=target,linked=linked,refs=refs,day=date)
        if result:
            facts.update(instrument="CH-"+code,issue="2026-12-16",maturity="2026-12-19")
        proof=proof or "EXEC-"+code
        put("order",code,**facts,proof=proof,terms=[seal(origins[r]) for r in refs])
        if code=="DUP":
            return
        put("execution",proof,**facts,status=result or "confirmed",reference="REF-"+proof,
            witness="allocation-review" if kind=="apply" else {"bank":"bank-confirmation","wallet":"wallet-confirmation"}.get(account,"signed-voucher"))
        if result:
            put("cheque","CH-"+code,**facts,serial="SER-"+code,proof=proof)
        if result in (None,"cleared") and kind!="apply":
            for acct,flow in [(account,direction)]+([(target,"IN")] if target else []):
                put("statement",proof+"-"+acct,account=acct,direction=flow,day=date,
                    amount=f"{Decimal(str(amount)):.2f}",move="REF-"+proof+"-"+acct,
                    instrument=facts.get("instrument"))

    for ref in ("FIRST","LAST"):
        case(ref,[ref],payable(db,ref)[4],day=20 if ref=="FIRST" else 22)
    case("SUP",["SUP"],3000,"till1")
    case("SUB",["SUB"],4000,"wallet")
    case("RECEIVE",["REC"],4000)
    case("DUP",["REC"],4000,proof="EXEC-RECEIVE")
    case("OVER",["EXCESS"],12000,"till2")
    case("MULTI",["OLDER","NEWER"],900,"wallet")
    case("SOON",["SOON"],200)
    case("EARLY",["EARLY"],200)
    for ref in ("SPLIT1","SPLIT2","LIMIT","WAIT","PO"):
        case(ref,[ref],db.execute("SELECT data->>'amount' FROM ct_input WHERE kind='prior' AND id=%s",
                                  (ref,)).fetchone()[0])
    case("CASH",["REC08"],1250,"till2")
    case("LOW",["NOFUNDS"],600,"small")
    case("CREDIT",["CREDIT"],600,"facility")
    case("RACE1",["RACE"],300)
    case("RACE2",["RACE"],350)
    case("TRANSFER",[],500,"till1",party="N",kind="transfer",target="bank")
    case("CUSTODY",[],5000,"till1",party="worker",kind="custody")
    for flow,party in (("OUT","V2"),("IN","customer")):
        case("ADV"+flow,[],500,party=party,direction=flow,kind="advance")
        debt("LATER"+flow,party,700,flow,21)
        case("APPLY"+flow,["LATER"+flow],400,kind="apply",linked="ADV"+flow,day=23)
        for outcome in ("cleared","returned","cancelled"):
            ref=flow+outcome.upper()
            debt(ref,party,8000,flow,19)
            case(ref,[ref],8000,result=outcome)
        case("OVERLAP"+flow,[flow+"CLEARED"],8000)


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    seed()
    with connect() as db:
        replay(db)
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        publish(db)

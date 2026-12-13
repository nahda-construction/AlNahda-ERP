"""Independent closed specimen publisher. No evaluator, web code or computed rights."""
from tests.c03_03.domain import digest

CUT = "2026-02-28"


def publish(identity, revisions, items):
    records = []

    def certify(ref, kind, signer, component, scope, day, **values):
        rev = revisions[0] if day < "2026-02-01" else revisions[-1]
        data = dict(ref=ref, version=1, kind=kind, signer=signer, approved=True, binding=identity,
                    revision=rev, component=component, scope=scope, day=day, cut=CUT, **values)
        records.append(dict(data=data, hash=digest(data)))
        return data

    def rule(component, method, scope="main", day="2026-02-01", **terms):
        return certify(component+"/"+scope+"/"+day,"rule","contract-officer",component,scope,day,
                       start=day, end="2026-02-01" if day<"2026-02-01" else "2026-03-01",
                       method=method, frequency="monthly", owner_consent="signed", terms=terms)

    def fact(ref, component, kind, amount, scope="main", day="2026-02-12",
             item=None, origin=None, offset="0", capacity=None, **extra):
        signer = "manager" if kind=="invoice" else "engineer"
        return certify(ref,kind,signer,component,scope,day,origin=origin or ref, offset=offset,
                       capacity=capacity or amount, amount=amount, item=item, **extra)

    def link(ref, kind, target, amount, signer="controller", day="2026-02-20", **extra):
        if kind=="allocation":
            extra.update(allocation_id="CLAIM/"+ref)
        return certify(ref,kind,signer,target["component"],target["scope"],day,
                       target=target["ref"], fingerprint=digest(target), amount=amount, **extra)

    def get(ref):
        return next(row["data"] for row in records if row["data"]["ref"]==ref)

    def invoice(ref,code,amount,scope="main",category="material",**extra):
        return fact(ref,code,"invoice",amount,scope,item=items[0],category=category,
                    liability=extra.pop("liability","company"),**extra)

    if identity["code"]=="DEMO-A":
        rule("MGMT","percent",rate="17.0000",unpaid=True,owner_fee=True)
        bill = invoice("I1","MGMT","10000")
        paid = invoice("I2","MGMT","10000",liability="owner")
        link("OWNER-PAID","owner_payment",paid,"10000",payer=identity["owner"])
        link("USE1","allocation",bill,"5000",status="active")
        link("USE2","allocation",bill,"2000",status="active")
        link("VOID","allocation",bill,"900",status="cancelled")
        link("ISSUE","stock_issue",bill,"4000",signer="store")
        link("VAR","variance",bill,"400",signer="store")
        rule("AGENCY","percent",rate="10",unpaid=False,owner_fee=False,agency_recovery=True,agency_fee=True)
        agent = invoice("I3","AGENCY","2000",liability="agency")
        link("MANDATE","agency",agent,"2000",authorization="AG-1",paid_by="company")
    else:
        rule("OTHER","percent",rate="12",unpaid=True,owner_fee=False)
        invoice("OTHER-BILL","OTHER","10000")
        rule("FIX","fixed",unpaid=True,fee="320",cycle="2026-02")
        invoice("F1","FIX","1400")
        invoice("F2","FIX","600")
        # Two independent activations of one pricing component, each with two bills.
        for zone in ("east","west"):
            rule("DUAL","fixed",zone,unpaid=True,fee="320",cycle="2026-02")
            invoice(zone+"-1","DUAL","100",zone)
            invoice(zone+"-2","DUAL","200",zone)
        for zone,category,rate in (("east","material","10"),("west","labor","6"),("east","freight",None)):
            # The category schedule belongs to the scope, not each invoice.
            if zone=="east" and category=="material":
                rule("BAND","bands",zone,unpaid=True,rates={"material":"10","freight":None})
            if zone=="west":
                rule("BAND","bands",zone,unpaid=True,rates={category:rate})
            invoice("B-"+category,"BAND","1000",zone,category)

        rule("UNIT","unit",rate="500",unit="m2",nodes=items)
        for index,node in enumerate(items):
            fact("Q"+str(index),"UNIT","quantity","40",item=node,unit="m2",
                 capacity="50" if index==0 else "40")
        rule("SECOND","unit",rate="100",unit="m2",nodes=[items[0]])
        fact("SHARE","SECOND","quantity","10",item=items[0],unit="m2",
             origin="Q0",offset="40",capacity="50")
        link("Q-OLD-1","allocation",get("Q0"),"20000",status="active",quantity="40")
        link("Q-OLD-2","allocation",get("Q1"),"15000",status="active",quantity="30")
        rule("LUMP","stage",price="1000000",percent="25",phase="L1")
        stage = fact("STAGE","LUMP","completion","25",phase="L1")
        link("STAGE-OLD","allocation",stage,"100000",status="active")
        rule("DES","design",price="200000",percent="20",phase="D1")
        fact("DESIGN","DES","delivery","20",phase="D1")
        rule("SUP","supervision",price="30000",days="30",prorate=True)
        fact("TIME","SUP","time","15",period="2026-02")
        rule("PM","management",fee="17000",cycle="2026-02")
        fact("PM-ACT","PM","activation","1",period="2026-02")
        rule("MIX","unit",rate="500",unit="m2",nodes=[items[1]])
        fact("MIX-Q","MIX","quantity","120",item=items[1],unit="m2")
        certify("GROUP","group","contract-officer","MIX","main","2026-02-22",
                members=["MIX-Q","PM-ACT"])

        rule("CHANGE","unit",day="2026-01-01",rate="500",unit="m2",nodes=[items[2]])
        rule("CHANGE","unit",rate="550",unit="m2",nodes=[items[2]])
        past = fact("OLD","CHANGE","quantity","60",day="2026-01-12",item=items[2],unit="m2")
        link("PUBLISHED","allocation",past,"30000",day="2026-01-25",status="published",quantity="60")
        fact("NEW","CHANGE","quantity","20",item=items[2],unit="m2")
        link("RETRO","retro",past,"60",signer="contract-officer",owner_consent="signed",
             amendment="AM-2",rule="CHANGE/main/2026-02-01")
        rule("SWITCH","stage","old","2026-01-01",price="300000",percent="100",phase="END")
        fact("FIRST","SWITCH","completion","100","old","2026-01-17",phase="END")
        link("FIRST-USED","allocation",get("FIRST"),"300000",day="2026-01-29",status="published")
        rule("SWITCH","percent","extension",rate="10",unpaid=True,owner_fee=False)
        invoice("EXT","SWITCH","80000","extension")
        rule("CORR","unit",rate="500",unit="m2",nodes=[items[0]])
        measured = fact("MEASURE","CORR","quantity","20",item=items[0],unit="m2")
        link("PAST","allocation",measured,"10000",status="published",quantity="20")
        link("CORRECT","correction",measured,"16",signer="manager",day="2026-02-24",
             approval="ENG-DELTA",publication="PAST")
        rule("PRE","advance",price="1000000",percent="20")
        fact("ADV","PRE","advance_notice","20",condition="signed-start")
    return dict(binding=identity,cut=CUT,records=records,inventory=sorted(r["data"]["ref"] for r in records))

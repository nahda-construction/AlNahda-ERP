"""Read-committed laboratory settlement. No payment instructions or ledger."""
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb
from tests.c06_02.service import Conflict, Denied, money, one, require, seal
from tests.c06_04.service import _outcome
from .upstream import payable, previous_funds


def lock(db, actor):
    db.execute("SELECT pg_advisory_xact_lock(603,1)")
    grant = one(db, """SELECT g.actor,duty,project,parties,accounts,ceiling::text,until_day::text,version,starts::text,history_p1,
        (SELECT authorization_day::text FROM ct_period WHERE code='2026-12')
        FROM ct_gate g JOIN auth_user u ON u.username=g.actor
        WHERE g.actor=%s AND u.is_active FOR SHARE OF u""",actor)
    if not grant or grant[2]!="P":
        raise Denied
    return grant


def period(db):
    return one(db,"SELECT opened,cutoff::text,revision FROM ct_period WHERE code='2026-12'")


def certificate(db,kind,ref):
    row=one(db,"SELECT data,digest FROM ct_input WHERE kind=%s AND id=%s AND active",kind,ref)
    require(row and seal(row[0])==row[1],"شهادة مفقودة أو متغيرة")
    data=row[0]
    require(data["id"]==ref and data["issuer"]==kind+"-office" and data["version"]==1
            and data["project"]=="P" and data["company"]=="N" and data["currency"]=="EGP"
            and data["cut"]=="2026-12-31")
    return data


def scoped(grant,doc):
    if (doc["party"] not in grant[3] or doc["account"] not in grant[4]
            or (doc["target"] and doc["target"] not in grant[4])):
        raise Denied


def source(db,ref):
    term=certificate(db,"terms",ref)
    if ref in ("FIRST","LAST"):
        row=payable(db,ref)
        require(row and row[5:10]==("N",term["party"],"P","EGP","1") and term["direction"]=="OUT")
        prior=dict(id=ref,upstream=seal(row),receipt=row[0])
        amount=money(row[4])
    else:
        prior=certificate(db,"prior",ref)
        require(prior["party"]==term["party"] and prior["direction"]==term["direction"]
                and prior["approval"] and prior["accepted"]<=term["approved"])
        amount=Decimal(prior["amount"])
        require(amount>0 and amount==amount.quantize(Decimal(".01")))
    require(seal(prior)==term["source"] and term["contract"] and term["condition"]=="confirmed")
    used=one(db,"SELECT coalesce(sum(amount),0) FROM ct_allocation WHERE origin=%s",ref)[0]
    held=one(db,"SELECT coalesce(sum((shares->>%s)::numeric),0) FROM ct_pending",ref)[0]
    return dict(ref=ref,term=term,prior=prior,amount=str(amount),left=str(amount-used),held=str(held))


def account(db,ref):
    cert=certificate(db,"account",ref)
    require(cert["owner"]=="N")
    delta=one(db,"""SELECT coalesce(sum(CASE direction WHEN 'IN' THEN amount ELSE -amount END),0)
                 FROM ct_movement WHERE account=%s""",ref)[0]
    held=one(db,"""SELECT coalesce(sum((doc->>'amount')::numeric),0) FROM ct_pending
                   WHERE doc->>'account'=%s AND doc->>'direction'='OUT'""",ref)[0]
    realized=Decimal(cert["opening"])+delta
    extra=Decimal(cert["facility"])
    require(not extra or cert["authority"])
    return dict(ref=ref,realized=str(realized),held=str(held),available=str(realized-held+extra),
                facility=str(extra),stamp=seal(cert))


def path(doc):
    steps=["prepare","review"]
    if doc["direction"]=="OUT" and doc["kind"]!="apply":
        steps.append("approve")
    if doc.get("instrument"):
        steps.extend(["issue","mature","resolve"])
    else:
        steps.append("execute")
    return steps


def permitted(grant,stage,doc):
    if stage=="approve" and grant[1]=="delegate":
        return grant[8]<=grant[10]<=grant[6] and grant[10]<=doc.get("issue",doc["day"])
    duty="execute" if stage in ("issue","mature","resolve") else stage
    return grant[1]==duty


def history(db,code):
    return {stage:dict(actor=actor,receipt=receipt,snapshot=snap,digest=digest,at=at)
            for stage,actor,receipt,snap,digest,at in db.execute(
                """SELECT stage,actor,receipt,snapshot,digest,recorded FROM ct_event
                   WHERE code=%s ORDER BY recorded,stage""",(code,))}


def dossier(db,grant,code):
    doc=certificate(db,"order",code)
    scoped(grant,doc)
    debt=[source(db,ref) for ref in doc["refs"]]
    require(len(set(doc["refs"]))==len(debt))
    require([seal(item["term"]) for item in debt]==doc["terms"])
    for item in debt:
        t=item["term"]
        require(t["party"]==doc["party"] and t["direction"]==doc["direction"])
    accounts=[account(db,k) for k in (doc["account"],doc["target"]) if k]
    require(doc["direction"] in ("IN","OUT") and doc["kind"] in
            ("debt","advance","custody","transfer","apply"))
    require(bool(debt)==(doc["kind"] in ("debt","apply")))
    require(bool(doc["target"])==(doc["kind"]=="transfer") and doc["account"]!=doc["target"])
    require(doc["kind"] not in ("transfer","custody") or doc["direction"]=="OUT")
    require(bool(doc["linked"])==(doc["kind"]=="apply"))
    root=seal([doc,[(s["term"],s["prior"]) for s in debt],[a["stamp"] for a in accounts]])
    log=history(db,code)
    for item in log.values():
        snap=item["snapshot"]
        scoped(grant,snap["order"])
        require(snap["root"]==root and item["digest"]==seal(snap),"تغير الأصل")
    return doc,debt,accounts,root,log


def distribution(doc,debt,choice):
    amount=money(doc["amount"])
    if not debt:
        require(choice=="oldest")
        return {},Decimal(0)
    require(choice=="oldest" or (len(debt)>1 and choice in doc["refs"]))
    shares={}
    for item in sorted(debt,key=lambda s:(s["ref"]!=choice,s["term"]["due"],s["ref"])):
        t=item["term"]
        require(t["approved"]<=doc["day"] and (doc["day"]>=t["due"] or t["early"]),
                "لم يحل الأجل ولا إذن بالتبكير")
        free=Decimal(item["left"])-Decimal(item["held"])
        portion=min(amount,free)
        if portion>0:
            shares[item["ref"]]=str(portion)
            amount-=portion
    require(shares and (not amount or (doc["direction"]=="IN" and doc["kind"]=="debt"
                                      and not any(Decimal(s["held"]) for s in debt))),
            "التغطية غير متاحة")
    return shares,amount


def delegate_limit(db,grant,doc,debt):
    # Test mandate covers the full economic obligation, not one instalment.
    groups={s["term"]["group"] for s in debt}
    require(groups and doc["kind"]=="debt","خارج التفويض")
    total=Decimal(0)
    for ref, in db.execute("""SELECT id FROM ct_input WHERE kind='terms'
              AND data->>'party'=%s AND data->>'group'=ANY(%s)""",(doc["party"],list(groups))):
        t=certificate(db,"terms",ref)
        if t["group"] in groups and t["party"]==doc["party"] and t["direction"]=="OUT":
            total+=Decimal(source(db,ref)["amount"])
    require(max(total,money(doc["amount"]))<=Decimal(grant[5]),"تجاوز أو تجزئة التفويض")


def compare(doc,proof):
    for key in ("company","project","currency","version","party","direction","amount","account",
                "target","refs","kind","day","linked","instrument","issue","maturity"):
        require(doc.get(key)==proof.get(key),"دليل لا يخص العملية")


def execution(db,doc):
    proof=certificate(db,"execution",doc["proof"])
    compare(doc,proof)
    require(not one(db,"SELECT 1 FROM ct_execution WHERE reference=%s",proof["reference"]),
            "شاهد تنفيذ سبق استخدامه")
    expected="allocation-review" if doc["kind"]=="apply" else {
        "bank":"bank-confirmation","wallet":"wallet-confirmation"
    }.get(doc["account"],"signed-voucher")
    require(proof["reference"] and proof["witness"]==expected)
    if "instrument" in doc:
        require(proof["status"] in ("cleared","returned","cancelled"))
    else:
        require(proof["status"]=="confirmed")
    return proof


def matching(db,doc):
    rows=[]
    for acct in (doc["account"],doc["target"]):
        if not acct:
            continue
        line=certificate(db,"statement",doc["proof"]+"-"+acct)
        require(line["account"]==acct and line["instrument"]==doc.get("instrument"))
        with db.cursor() as cur:
            outcome=_outcome(cur,dict(line,window=line["day"][:7]),set())
        require(outcome["status"]=="MATCHED" and outcome["movement"]==doc["proof"]+"-"+acct,
                "المطابقة غير مؤيدة أو سابقة")
        rows.append(line)
    return rows


def applied(db,code):
    return one(db,"""SELECT coalesce(sum((snapshot->'order'->>'amount')::numeric),0)
                    FROM ct_event WHERE stage='execute' AND snapshot->'order'->>'linked'=%s""",code)[0]


def proposal(db,grant,code,choice="oldest"):
    doc,debt,accounts,root,log=dossier(db,grant,code)
    steps=path(doc)
    if steps[-1] in log:
        if not one(db,"SELECT 1 FROM ct_movement WHERE proof=%s",doc["proof"]) or "match" in log:
            return None
        steps.append("match")
    stage=steps[len(log)]
    if not permitted(grant,stage,doc):
        raise Denied
    win=period(db)
    require(win and win[0] and "2026-12-01"<=doc["day"]<=win[1]<=doc["cut"],"الفترة أو القطع")
    date.fromisoformat(doc["day"])
    if stage=="approve":
        require("2026-12-01"<=grant[10]<=doc.get("issue",doc["day"]),"تاريخ اعتماد غير مؤهل")
    approvals=[log[s]["actor"] for s in ("prepare","review","approve") if s in log]
    require(grant[0] not in approvals,"يلزم فصل الأدوار")
    if stage=="match":
        require(grant[0] not in [e["actor"] for e in log.values()])
    if stage=="approve" and grant[1]=="delegate":
        delegate_limit(db,grant,doc,debt)
    if log:
        require(choice==log["prepare"]["snapshot"]["choice"],"تغير اختيار التخصيص")

    proof=None
    if stage=="match":
        proof=matching(db,doc)
    else:
        require(not one(db,"SELECT 1 FROM ct_execution WHERE proof=%s",doc["proof"]),"تنفيذ سابق")
    if stage in ("issue","mature","resolve"):
        instrument=certificate(db,"cheque",doc["instrument"])
        compare(doc,instrument)
        require(instrument["proof"]==doc["proof"] and instrument["serial"]
                and "2026-12-01"<=doc["issue"]<=doc["maturity"]<=doc["day"])
        if stage=="issue":
            require(not one(db,"SELECT 1 FROM ct_event WHERE stage='issue' AND snapshot->'order'->>'instrument'=%s",
                            doc["instrument"]),"شيك سبق تسجيله")
        else:
            require(log["issue"]["snapshot"]["proof"]==instrument)
        proof=instrument
    if stage in ("execute","resolve"):
        proof=execution(db,doc)
    if stage in ("match","mature","resolve"):
        allocation=log["prepare"]["snapshot"]["allocation"]
        residue=log["prepare"]["snapshot"]["residue"]
        if stage!="match":
            for item in debt:
                require(Decimal(item["left"])>=Decimal(item["held"]))
    else:
        allocation,residue=distribution(doc,debt,choice)
        residue=str(residue)
        if log:
            first=log["prepare"]["snapshot"]
            require(first["allocation"]==allocation and first["residue"]==residue,"تغير المتاح للتخصيص")
        if doc["kind"]=="apply":
            parent=certificate(db,"order",doc["linked"])
            scoped(grant,parent)
            require(parent["kind"]=="advance" and parent["party"]==doc["party"]
                    and parent["direction"]==doc["direction"] and parent["day"]<=doc["day"])
            original=history(db,parent["id"]).get("execute")
            require(original and original["snapshot"]["order"]==parent,"المقدم غير منفذ")
            consumed=applied(db,parent["id"])
            require(consumed+money(doc["amount"])<=money(parent["amount"]))
        elif doc["direction"]=="OUT":
            require(money(doc["amount"])<=Decimal(accounts[0]["available"]),"المتاح لا يكفي")
    return dict(order=doc,stage=stage,root=root,choice=choice,allocation=allocation,
                residue=residue,proof=proof,grant=grant,period=win,
                previous=[log[s]["digest"] for s in steps[:len(log)]])


def commit_effect(db,snap,receipt):
    doc=snap["order"]
    proof=snap["proof"]
    if snap["stage"]=="match":
        for row in proof:
            db.execute("INSERT INTO c604_match VALUES (%s,%s,%s)",(row["id"],seal(row),receipt))
        return
    if snap["stage"] not in ("execute","resolve") or proof["status"] in ("returned","cancelled"):
        return
    ref=proof["id"]
    db.execute("INSERT INTO ct_execution VALUES (%s,%s,%s,%s,%s)",
               (ref,doc["id"],receipt,snap["residue"],proof["reference"]))
    for origin,amount in snap["allocation"].items():
        db.execute("INSERT INTO ct_allocation VALUES (%s,%s,%s)",(ref,origin,amount))
    if doc["kind"]!="apply":
        for acct in (doc["account"],doc["target"]):
            if acct:
                db.execute("INSERT INTO ct_movement VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                           (ref+"-"+acct,ref,proof["reference"]+"-"+acct,acct,proof["day"],
                            "IN" if acct==doc["target"] else proof["direction"],
                            proof["amount"],proof.get("instrument")))


def act(db,actor,form):
    grant=lock(db,actor)
    require(set(form)=={"stage","key","code","token","choice","reason"})
    stage,key,code=form["stage"],form["key"],form["code"]
    require(re.fullmatch("[a-f0-9]{32}",key) and 0<len(form["reason"].strip())<=180)
    doc,_,_,_,log=dossier(db,grant,code)
    if not permitted(grant,stage,doc):
        raise Denied
    sig=seal({k:v for k,v in form.items() if k!="key"})
    prior=one(db,"SELECT signature,receipt FROM ct_request WHERE actor=%s AND token=%s",actor,key)
    if prior:
        require(prior[0]==sig,"المفتاح مستخدم")
        return prior[1]
    if stage in log:
        event=log[stage]
        require(event["actor"]==actor and event["snapshot"]["signature"]==sig,"قرار مخالف")
        receipt=event["receipt"]
    else:
        snap=proposal(db,grant,code,form["choice"])
        require(snap and snap["stage"]==stage and seal(snap)==form["token"],"تغيرت المعاينة")
        snap.update(signature=sig,reason=form["reason"])
        receipt=uuid4().hex
        db.execute("INSERT INTO ct_event(code,stage,actor,receipt,snapshot,digest) VALUES (%s,%s,%s,%s,%s,%s)",
                   (code,stage,actor,receipt,Jsonb(snap),seal(snap)))
        commit_effect(db,snap,receipt)
    db.execute("INSERT INTO ct_request VALUES (%s,%s,%s,%s)",(actor,key,sig,receipt))
    return receipt


def screen(db,actor,selected=None):
    grant=lock(db,actor)
    cards=[]
    for code, in db.execute("SELECT id FROM ct_input WHERE kind='order' ORDER BY id").fetchall():
        if selected and code!=selected:
            continue
        try:
            doc,debt,_,_,log=dossier(db,grant,code)
        except Denied:
            continue
        except Conflict:
            continue
        card=dict(doc=doc,debt=debt,log=log,forms=[])
        cards.append(card)
        options=[log["prepare"]["snapshot"]["choice"]] if log else ["oldest"]
        if not log and len(debt)>1:
            options+=doc["refs"]
        for choice in options:
            try:
                snap=proposal(db,grant,code,choice)
                if snap:
                    card["forms"].append(dict(stage=snap["stage"],key=uuid4().hex,
                                              choice=choice,token=seal(snap),allocation=snap["allocation"]))
            except Conflict as error:
                card["error"]=str(error)
            except Denied:
                break
    full=grant[1]!="read" and bool(grant[4])
    advances=[]
    for card in cards:
        order=card["doc"]
        if order["kind"] in ("advance","custody") and "execute" in card["log"]:
            used=applied(db,order["id"])
            advances.append(dict(code=order["id"],party=order["party"],amount=order["amount"],
                                 left=money(order["amount"])-used,used=used))
    return dict(actor=actor,cards=cards,advances=advances,
                funds=previous_funds(db) if full and grant[9] and {"employee1","vendor1","builder1"}<=set(grant[3]) else [],
                balances=[account(db,k) for k in grant[4]] if full else [])

"""One append-only laboratory transaction. No posting or treasury adapter."""
import hashlib
import json
import re
from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb


class Conflict(Exception):
    pass


class Denied(Exception):
    pass


def require(ok, reason="الدليل ناقص أو متغير"):
    if not ok:
        raise Conflict(reason)


def seal(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def money(value):
    require(isinstance(value,str) and re.fullmatch(r"[0-9]{1,14}\.[0-9]{2}",value)
            and Decimal(value)>0, "قيمة غير مؤيدة")
    return Decimal(value)


NODES = {"P1_W1":"P1","P1_W2":"P1","P2_W1":"P2"}
SCOPE = dict(NODES, ADMIN="ADMIN", POOL="POOL")
EXPENSE = {"admin", "direct", "shared", "custody"}
REQUIRED = {"custody":"custody", "payroll":"employee", "invoice":"supplier", "statement":"contractor"}
PHASES = ["prepare","review","approve"]


def one(db, statement, *args):
    return db.execute(statement, args or None).fetchone()


def authorize(db, actor):
    # Only this disposable cluster has this guard. Re-read both grant and account
    # in new READ COMMITTED statements after acquiring the transaction lock.
    db.execute("SELECT pg_advisory_xact_lock(602,1)")
    grant = one(db,"""SELECT g.duty,g.scopes,g.parties,g.revision,g.actor
                       FROM ce_access g JOIN auth_user u ON u.username=g.actor
                       WHERE actor=%s AND u.is_active FOR SHARE OF u""",actor)
    if not grant or not grant[1]:
        raise Denied
    return grant


def permitted(grant,p):
    needed = {SCOPE.get(dest) for row in p["lines"] for dest in row["shares"]}
    if p["fund"]:
        needed.add("P1")
    return needed <= set(grant[1]) and p["party"] in grant[2]


def balance(db,cert):
    used = one(db,"SELECT coalesce(sum(amount),0) FROM ce_effect WHERE fund=%s",cert["id"])[0]
    return money(cert["amount"]) - used


def verify(db,code,grant):
    record = one(db,"SELECT packet,seal,fund,eligible FROM ce_source WHERE id=%s",code)
    if not record or not permitted(grant,record[0]):
        raise Denied
    p, stamp, fund, eligible = record
    require(eligible and stamp==seal(p) and p["id"]==code and p["fund"]==fund and p["version"]==1)
    # Never project an old receipt or shares through a newly scoped packet.
    for event in events(db,code).values():
        frozen = event["payload"]["source"]
        if not permitted(grant,frozen):
            raise Denied
        require(frozen==p and seal(event["payload"])==event["seal"],"تغيّر سند سابق")
    require(p["tax"]=="NA" and p["ownership"]=="company", "التصنيف أو المعالجة الضريبية غير محسومة")
    require(p["policy"]=="CE-LAB-1" and p["authorized"]=="controller"
            and p["currency"]=="EGP" and p["company"]=="LAB"
            and "2026-11-01"<=p["day"]<=p["cut"]=="2026-11-30")
    kind = p["kind"]
    cert = None
    if fund:
        cert, digest = one(db,"SELECT packet,seal FROM ce_fund WHERE id=%s",fund)
        require(digest==seal(cert)==p["funding"] and cert["id"]==fund and cert["revision"]==1
                and cert["party"]==p["party"] and cert["scope"]=="P1"
                and cert["company"]==p["company"] and cert["currency"]==p["currency"]
                and cert["decision"] and cert["delivery"] and cert["witness"]
                and cert["approved"]<=cert["delivered"]<=p["day"],"تمويل أو طرف غير مطابق")
        require(kind=="return" or REQUIRED.get(kind)==cert["kind"],"نوع المستند لا يسوي هذا التمويل")
    else:
        require(kind in {"admin","direct","shared"} and p["party"]=="company")
    require(p["lines"])
    total = Decimal("0.00")
    originals = []
    files = {}
    for row in p["lines"]:
        part = row["origin"],row["part"]
        record = one(db,"SELECT witness,seal FROM ce_origin WHERE origin=%s AND part=%s",*part)
        require(record and seal(record[0])==record[1]==row["origin_seal"])
        w = record[0]
        if kind in EXPENSE:
            require(not w["occupied_by"],"تكلفة مثبتة من فاتورة أو خدمة")
        require(w["origin"]==part[0] and w["part"]==part[1] and w["fund"]==fund
                and w["nature"]==(kind if fund else "performance")
                and w["shares"]==row["shares"] and w["amount"]==row["amount"] and w["party"]==p["party"]==row["party"]
                and w["version"]==row["version"]==1 and w["company"]==p["company"]
                and w["currency"]=="EGP" and w["authority"]=="independent-reviewer"
                and row["day"]<=w["approved"]<=p["day"] and row["proof"]
                and row["authorized"]=="evidence-office" and row["title"])
        require(part not in originals,"جزء مكرر")
        originals.append(part)
        blob = one(db,"SELECT bytes FROM ce_file WHERE source=%s AND part=%s",code,row["line"])
        require(blob and blob[0] and hashlib.sha256(blob[0]).hexdigest()==row["digest"],"المرفق غير مطابق")
        files[row["line"]] = blob[0]
        amount = money(row["amount"])
        total += amount
        shares = row["shares"]
        if kind in EXPENSE:
            allowed = {"ADMIN"} if kind=="admin" else set(NODES)
            if kind=="shared":
                allowed.add("POOL")
            require(shares.keys()<=allowed and sum(map(money,shares.values()))==amount,
                    "البند أو مجموع التوزيع غير صحيح")
            if kind in ("direct","custody"):
                require(len(shares)==1 and NODES[next(iter(shares))]=="P1","بند خارج المشروع")
        else:
            require(not shares)
    require(len(files)==len(originals))
    return p,cert,files,total


def events(db,code):
    return {phase:dict(actor=actor,receipt=receipt,payload=data,seal=digest,at=at)
            for phase,actor,receipt,data,digest,at in db.execute(
                "SELECT phase,actor,receipt,payload,seal,recorded FROM ce_event WHERE source=%s",(code,))}


def window(db):
    return one(db,"SELECT opened,revision FROM ce_window WHERE code='2026-11'")


def fingerprint(p,history,phase,grant,period):
    previous = [history[name]["seal"] for name in PHASES[:PHASES.index(phase)]]
    return seal([p,previous,phase,grant,period])


def check_available(db,p,cert,total):
    if cert:
        left = balance(db,cert)
        require(total<=left,"يتجاوز رصيد التمويل")
        if p["kind"]=="return":
            require(total==left and one(db,"""SELECT 1 FROM ce_effect
                    WHERE source=%s AND fund=%s AND family<>'return'""",p["prior"],cert["id"]),
                    "محضر الرد لا يطابق التسوية السابقة")
    for row in p["lines"]:
        require(not one(db,"""SELECT 1 FROM ce_effect WHERE company=%s AND origin=%s
                    AND part=%s AND family=%s""",p["company"],row["origin"],row["part"],family(p)),
                "سبق استخدام الأصل")


def family(p):
    return "expense" if p["kind"] in EXPENSE else ("return" if p["kind"]=="return" else "allocation")


def act(db,actor,form):
    """Caller holds a database transaction through receipt and commit."""
    grant = authorize(db,actor)
    phase,code,key = form["phase"],form["code"],form["key"]
    if phase!=grant[0] or phase not in PHASES:
        raise Denied
    require(set(form)=={"phase","code","key","token","reason"} and re.fullmatch("[a-f0-9]{32}",key))
    require(0<len(form["reason"].strip())<=240,"يلزم مبرر")
    p,cert,files,total = verify(db,code,grant)
    history = events(db,code)
    period = window(db)
    required = PHASES[:PHASES.index(phase)]
    require(all(x in history for x in required),"المرحلة السابقة غير مكتملة")
    signature = seal({k:v for k,v in form.items() if k!="key"})
    prior = one(db,"SELECT signature,receipt FROM ce_request WHERE actor=%s AND token=%s",actor,key)
    if prior:
        require(prior[0]==signature,"مفتاح مستخدم بطلب مختلف")
        return prior[1]
    if phase in history:
        event = history[phase]
        require(event["actor"]==actor and event["payload"]["signature"]==signature,"قرار سابق مختلف")
        receipt = event["receipt"]
    else:
        require(period and period[0],"الفترة مقفلة")
        require(form["token"]==fingerprint(p,history,phase,grant,period),"تغيرت النسخة أو الصلاحية")
        for prior_phase in required:
            event = history[prior_phase]
            require(event["actor"]!=actor,"يلزم شخص مستقل")
            require(event["payload"]["source"]==p and seal(event["payload"])==event["seal"])
        check_available(db,p,cert,total)
        receipt = uuid4().hex
        payload = dict(source=p,signature=signature,actor=actor,receipt=receipt,
                       phase=phase,reason=form["reason"],total=str(total),
                       previous=[history[x]["seal"] for x in required],
                       grant=seal(grant),period=period[1])
        db.execute("INSERT INTO ce_event(source,phase,actor,receipt,payload,seal) VALUES (%s,%s,%s,%s,%s,%s)",
                   (code,phase,actor,receipt,Jsonb(payload),seal(payload)))
        if phase=="approve":
            for row in p["lines"]:
                db.execute("""INSERT INTO ce_effect(company,origin,part,family,source,line,amount,fund)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (p["company"],row["origin"],row["part"],family(p),code,row["line"],
                            money(row["amount"]),p["fund"]))
                for destination,amount in row["shares"].items():
                    db.execute("INSERT INTO ce_share VALUES (%s,%s,%s,%s)",
                               (code,row["line"],destination,money(amount)))
    db.execute("INSERT INTO ce_request VALUES (%s,%s,%s,%s)",(actor,key,signature,receipt))
    return receipt


def screen(db,actor):
    grant = authorize(db,actor)
    period = window(db)
    cards = []
    funds = {}
    totals = {}
    for code, in db.execute("SELECT id FROM ce_source ORDER BY id").fetchall():
        try:
            p,cert,_,total = verify(db,code,grant)
        except Denied:
            continue
        except Conflict as error:
            cards.append(dict(code=code,error=str(error)))
            continue
        if cert:
            funds[cert["id"]] = dict(cert=cert,left=balance(db,cert))
        history = events(db,code)
        posted = "approve" in history
        card = dict(code=code,p=p,history=history,total=total,posted=posted,
                    family=family(p),stamp=seal(p))
        if posted:
            for dest,amount in db.execute("SELECT destination,amount FROM ce_share WHERE source=%s",(code,)):
                totals[dest] = totals.get(dest,0)+amount
        else:
            phase = PHASES[len(history)]
            try:
                require(period and period[0],"الفترة مقفلة")
                require(all(e["payload"]["source"]==p for e in history.values()),"تغيّر الأصل")
                check_available(db,p,cert,total)
                if grant[0]==phase:
                    card.update(phase=phase,key=uuid4().hex,token=fingerprint(p,history,phase,grant,period))
            except Conflict as error:
                card.update(error=str(error))
        cards.append(card)
    return dict(actor=actor,cards=cards,funds=funds.values(),totals=totals)

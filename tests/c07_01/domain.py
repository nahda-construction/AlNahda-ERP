"""Closed, signed-off specimen vocabulary. Pure inspection; never issue a document."""
from collections import defaultdict
from datetime import date

from tests.c03_03.domain import Conflict, digest, money, number, require

KINDS = dict(percent="invoice", fixed="invoice", bands="invoice", unit="quantity",
             design="delivery", stage="completion", supervision="time",
             management="activation", advance="advance_notice")
AUTHORITY = dict(rule="contract-officer", group="contract-officer", retro="contract-officer",
                 allocation="controller", agency="controller", owner_payment="controller",
                 stock_issue="store", variance="store", correction="manager",
                 **{k:"engineer" for k in KINDS.values()})
AUTHORITY["invoice"] = "manager"


def scope(doc):
    return doc["component"],doc["scope"]


def documents(packet,binding,windows,certs):
    require(packet["binding"]==binding and packet["cut"]=="2026-02-28")
    docs = {}
    for entry in packet["records"]:
        d = entry["data"]
        require(entry["hash"]==digest(d) and d["binding"]==binding and d["version"]==1)
        ref,day = d["ref"],d["day"]
        require(ref and ref not in docs and all(scope(d)) and d["approved"] is True)
        require(day==date.fromisoformat(day).isoformat() and day<=d["cut"]==packet["cut"])
        capacity,start,end = certs[d["signer"]]
        require(start<=day<=end and capacity==AUTHORITY[d["kind"]])
        require([rev for rev,first,last in windows if first<=day<last]==[d["revision"]],
                "إصدار غير نافذ يوم الأصل")
        docs[ref] = d
    require(docs and sorted(docs)==packet["inventory"])
    return docs


def link_index(docs,facts):
    linked = defaultdict(lambda:defaultdict(list))
    allocations = set()
    for d in docs.values():
        k = d["kind"]
        if k in {*KINDS.values(),"rule","group"}:
            continue
        f = facts[d["target"]]
        require(scope(d)==scope(f) and digest(f)==d["fingerprint"] and d["day"]>=f["day"])
        if k=="allocation":
            require(d["allocation_id"] and d["allocation_id"] not in allocations)
            allocations.add(d["allocation_id"])
        if k in ("variance","stock_issue"):
            require(number(d["amount"],2)>0)
        if k!="allocation":
            require(not linked[f["ref"]][k])
            require(f["kind"]==("quantity" if k in ("retro","correction") else "invoice"))
        linked[f["ref"]][k].append(d)
    return linked


def validate_rules(rules,windows,items):
    for r in rules:
        require(r["method"] in KINDS and r["owner_consent"]=="signed" and r["frequency"]=="monthly")
        require(r["day"]==r["start"]<r["end"] and date.fromisoformat(r["end"]).isoformat()==r["end"])
        require(any(r["revision"]==rev and r["end"]<=end for rev,_,end in windows))
        if r["method"]=="unit":
            t = r["terms"]
            require(t["unit"]=="m2" and t["nodes"] and all(i in items for i in t["nodes"]))
        for other in rules:
            if other!=r and scope(other)==scope(r):
                require(other["end"]<=r["start"] or r["end"]<=other["start"],"تداخل نفاذ")


def cost(f,rule,links,cycles):
    t,method = rule["terms"],rule["method"]
    basis = number(f["amount"],2)
    recovery = money(0)
    party = f["liability"]
    require(bool(links["owner_payment"])==(party=="owner"))
    require(bool(links["agency"])==(party=="agency"))
    if party=="owner":
        paid, = links["owner_payment"]
        require(paid["payer"]==f["binding"]["owner"] and number(paid["amount"],2)==basis)
        require(t["owner_fee"] is True)
    elif party=="agency":
        agency, = links["agency"]
        require(agency["authorization"] and agency["paid_by"]=="company" and number(agency["amount"],2)==basis)
        require(t["agency_recovery"] is True and t["agency_fee"] is True)
        recovery = basis
    else:
        require(party=="company" and t.get("unpaid") is True)
        recovery = basis
    if method=="fixed":
        cycle = (*scope(f),method,t["cycle"])
        require(f["day"][:7]==t["cycle"])
        fee = money(0) if cycle in cycles else number(t["fee"],2)
        cycles.add(cycle)
    else:
        rate = t["rates"][f["category"]] if method=="bands" else t["rate"]
        if rate is None and method=="bands":
            return money(0),money(0),money(0),"excluded"
        fee = money(basis*number(rate)/100)
    return recovery,basis,fee,party


def previous(f,t,links,gross):
    prior = money(0)
    published = {}
    for a in links["allocation"]:
        require(a["status"] in ("active","published","cancelled"))
        require(a["allocation_id"])
        if a["status"]=="cancelled":
            continue
        amount = number(a["amount"],2)
        if f["kind"]=="quantity":
            require(amount==money(number(a["quantity"])*number(t["rate"])))
        prior += amount
        if a["status"]=="published":
            published[a["ref"]] = a
    require(prior<=gross)
    changes = links["retro"]+links["correction"]
    require(len(changes)<=1)
    return prior,published,changes


def adjustment(f,rule,docs,published,changes):
    if not changes:
        return money(0)
    d, = changes
    qty,rate = number(f["amount"]),number(rule["terms"]["rate"])
    require(published and all(p["day"]<=d["day"] for p in published.values()))
    if d["kind"]=="retro":
        new = docs[d["rule"]]
        require(d["amendment"] and d["owner_consent"]=="signed" and number(d["amount"])==qty)
        require(new["kind"]=="rule" and new["method"]=="unit" and scope(new)==scope(f))
        require(f["day"]<new["start"]<=d["day"]<new["end"] and f["item"] in new["terms"]["nodes"])
        return money(qty*number(new["terms"]["rate"]))-money(qty*rate)
    require(d["approval"] and d["publication"] in published and number(d["amount"])<=qty)
    return money(number(d["amount"])*rate)-money(qty*rate)


def calculate(f,r,links,docs,cycles):
    method,t = r["method"],r["terms"]
    require(f["kind"]==KINDS[method],"مصدر لا يؤهل هذه الطريقة")
    n = number(f["amount"])
    recovery = basis = fee = advance = money(0)
    status = "eligible"
    slot = None
    if f["kind"]=="invoice":
        require(f["item"] and f["category"])
        recovery,basis,fee,status = cost(f,r,links,cycles)
        gross = money(recovery+fee)
    elif method=="unit":
        require(f["item"] in t["nodes"] and f["unit"]==t["unit"])
        gross = money(n*number(t["rate"]))
    else:
        require(f["item"] is None)
        if method in ("stage","design","advance"):
            require(n==number(t["percent"])<=100)
            gross = money(number(t["price"],2)*n/100)
            if method=="advance":
                require(f["condition"]=="signed-start")
                advance = gross
                slot = "advance"
            else:
                require(f["phase"]==t["phase"])
                slot = f["phase"]
        else:
            slot = f["period"]
            require(slot==f["day"][:7])
            if method=="management":
                require(n==1 and t["cycle"]==slot)
                gross = money(number(t["fee"],2))
            else:
                days = number(t["days"])
                require(n<=days and (n==days or t["prorate"] is True))
                gross = money(number(t["price"],2)*n/days)
        key = (*scope(f),method,slot)
        require(slot and key not in cycles)
        cycles.add(key)
    prior,published,changes = previous(f,t,links,gross)
    delta = adjustment(f,r,docs,published,changes)
    net = gross+delta
    return dict(component=f["component"],scope=f["scope"],revision=f["revision"],method=method,
                status=status,rule=r["ref"],source=f["ref"],original=str(gross),prior=str(prior),
                basis=str(money(basis)),fee=str(money(fee)),recover=str(money(recovery)),advance=str(advance),
                delta=str(delta),net=str(net),available=str(max(money(0),net-prior)),
                deficit=str(max(money(0),prior-net)),links=sorted(d["ref"] for group in links.values() for d in group))


def evaluate(packet,binding,windows,items,certs):
    docs = documents(packet,binding,windows,certs)
    facts = {ref:d for ref,d in docs.items() if d["kind"] in KINDS.values()}
    rules = [d for d in docs.values() if d["kind"]=="rule"]
    validate_rules(rules,windows,items)
    links = link_index(docs,facts)
    coverage = defaultdict(list)
    rows,cycles = {},set()
    for f in sorted(facts.values(),key=lambda d:(d["day"],d["ref"])):
        start,amount,capacity = map(number,(f["offset"],f["amount"],f["capacity"]))
        end = start+amount
        require(f["origin"] and amount>0 and end<=capacity)
        if f["item"] is not None:
            require(f["item"] in items)
        identity = (capacity,f["kind"],f["item"],f.get("unit"),f["revision"],f["day"])
        for left,right,source in coverage[f["origin"]]:
            require(source==identity and (end<=left or start>=right),"تكرار حصة مصدر")
        coverage[f["origin"]].append((start,end,identity))
        matches = [r for r in rules if scope(r)==scope(f) and r["start"]<=f["day"]<r["end"]]
        require(len(matches)==1 and matches[0]["revision"]==f["revision"])
        rows[f["ref"]] = calculate(f,matches[0],links[f["ref"]],docs,cycles)
    require(rows and {r["ref"] for r in rules}=={row["rule"] for row in rows.values()})
    groups = {}
    for d in docs.values():
        if d["kind"]=="group":
            refs = d["members"]
            require(len(refs)==2 and len(set(refs))==2 and scope(d)==scope(facts[refs[0]]))
            require([rows[k]["method"] for k in refs]==["unit","management"])
            require(all(facts[k]["day"]<=d["day"] for k in refs))
            groups[d["ref"]] = str(sum(money(rows[k]["original"]) for k in refs))
    return rows,groups


def check_limit(row,text):
    require(0<number(text,2)<=money(row["available"]),"يتجاوز المتاح")

"""Pure calculation for December 2026, Egyptian calendar days. No financial posting."""
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json


class Conflict(Exception):
    pass


def require(ok, reason="تعارض في مرجع الدليل"):
    if not ok:
        raise Conflict(reason)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def number(text, scale=4):
    require(isinstance(text,str) and text.isascii() and len(text)<=12)
    whole, dot, fraction = text.partition(".")
    require(whole.isdigit() and (not dot or fraction.isdigit() and len(fraction)<=scale))
    return Decimal(text)


def money(n):
    return Decimal(n).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def net(src, gross):
    t = src["terms"]
    contract = src["contract"]
    require(t["contract"]==contract and t["version"]=="NET-1" and t["ref"]==contract+"/ANNEX")
    parts = t["components"]
    order = ["discount","hold","fine","recover","other","tax"]
    require([p["name"] for p in parts]==order, "ترتيب أو تكرار مكوّن")
    values = {}
    for p,basis in zip(parts,["fixed","gross-discount","fixed","advance","fixed",None],strict=True):
        name = p["name"]
        require(p["ref"]==t["ref"]+"/"+name)
        require(p["status"] in ("confirmed","na"), "مكوّن مجهول")
        if p["status"]=="na":
            require(p["value"] is None and p["basis"] is None)
            require(name=="tax" or src["previous"] is None)
            values[name] = Decimal(0)
        else:
            require(name!="tax" and src["previous"] is not None)
            require(p["basis"]==basis, "أساس الاستقطاع غير مؤيد")
            values[name] = number(p["value"],4 if name=="hold" else 2)
    h, a = t["retention"], t["advance"]
    require(h["ref"]==contract+"/H0" and a["ref"]==contract+"/ADV")
    base = gross-values["discount"]
    require(base>=0 and values["hold"]<=100)
    held = money(base*values["hold"]/100)
    used = number(h["used"],2)+held
    left = number(h["cap"],2)-used
    remaining = number(a["balance"],2)-values["recover"]
    require(left>=0, "تجاوز سقف المحتجز")
    require(remaining>=0, "تجاوز رصيد السلفة")
    due = base-held-values["fine"]-values["recover"]-values["other"]
    require(due>=0)
    result = dict(base=base, held=held, used=used, left=left, remaining=remaining, due=due)
    return {k:str(money(v)) for k,v in result.items()}


def evaluate(src, index, last):
    """The only histories here are one mixed statement or three unit cuts."""
    contract, order = src["contract"], src["order"]
    require(contract==src["scope"]+"/K1" and order==contract+"/ORDER" and src["month"]=="2026-12")
    small = src["scope"].endswith("/CENT")
    require(set(src["lines"])==({"U"} if small else {"A","B"}))
    require(len(src["cuts"])==(3 if small else 1) and 1<=index<=len(src["cuts"]))
    cut = src["cuts"][index-1]
    require(cut["number"]==index and cut["approved"] is True and cut["engineer"]=="engineer"
            and cut["decision"]==order+f"/R{index}" and 1<=cut["through"]<=cut["reviewed"]<=31)
    previous = src["previous"]
    require((previous is None)==small and bool(last)==(index>1))
    start = last["through"] if last else 0
    taken = set(src["invoiced"])
    prior = {}
    if previous:
        p = previous
        require(p["receipt"]==src["scope"]+"/S0" and p["work"]==order+"/PREVIOUS"
                and p["work"] not in taken and p["line"]=="A" and p["unit"]==src["lines"]["A"][1]
                and 1<=p["date"]<=p["through"] and p["version"]=="v1")
        require(number(p["quantity"])*number(p["rate"])==number(p["exact"],8)
                and money(p["exact"])==number(p["frozen"],2))
        start = p["through"]
        prior["A"] = (number(p["quantity"]),Decimal(p["exact"]),Decimal(p["frozen"]))
        taken.add(p["work"])
    if last:
        for row in last["rows"]:
            prior[row["line"]] = tuple(Decimal(row[k]) for k in ("quantity","exact","total"))
    works = [w for c in src["cuts"] for w in c["works"]]
    parts = {p["work"]:p for p in src["parts"]}
    require(len(works)==len(set(works))==len(src["parts"])==len(parts)
            and set(works)==set(parts) and not taken.intersection(works), "تكرار أو نقص أصل")
    slices = {line:[] for line in src["lines"]}
    for work in cut["works"]:
        p = parts[work]
        cert = src["certificates"].get(work)
        require(cert and cert["kind"]=="execution" and cert["ref"]==work+"/SITE"
                and cert["measure"]==p["measure"]==work+"/M1" and cert["day"]==p["certified"]
                and cert["fingerprint"]==digest(p), "شهادة التنفيذ مفقودة أو مختلفة")
        day = cert["day"]
        require(type(day) is int and start<day<=cut["through"], "خارج تاريخ القطع")
        require(p["approved"] is True and day<=p["recorded"]<=p["verified"]<=cut["reviewed"],
                "قياس غير معتمد")
        line = p["line"]
        require(p["order"]==order and work.startswith(order+"/") and p["unit"]==src["lines"][line][1])
        rates = [r for r in src["rates"] if r["line"]==line and r["start"]<=day<=r["end"]]
        require(len(rates)==1, "إصدار السعر غير محدد")
        rate = rates[0]
        require(rate["contract"]==contract and rate["unit"]==p["unit"] and rate["version"]
                and 1<=rate["start"]<=rate["end"]<=31)
        qty, price = number(p["qty"]),number(rate["price"])
        require(qty>0 and price>0)
        slices[line].append(dict(part=p, certificate=cert["ref"], version=rate["version"],
                                 price=rate["price"], value=str(qty*price)))
    gross = money(0)
    rows = []
    for line in sorted(slices):
        group = slices[line]
        require(group, "بند ناقص")
        old_qty, old_exact, frozen = prior.get(line,(0,0,money(0)))
        current = sum(number(s["part"]["qty"]) for s in group)
        exact = old_exact + sum(Decimal(s["value"]) for s in group)
        total = money(exact)
        period = total-frozen
        gross += period
        name,unit = src["lines"][line]
        rows.append(dict(line=line,name=name,unit=unit,slices=group,prior=str(old_qty),
                         current=str(current),quantity=str(current+old_qty),previous=str(frozen),
                         exact=str(exact),total=str(total),period=str(period)))
    stage = src["stage"]
    require((stage is None)==small)
    coverage = list(cut["works"])
    if stage:
        require(stage["work"] not in taken.union(works) and stage["work"]==order+"/STAGE"
                and stage["contract"]==contract and stage["stage"]=="S1"
                and stage["completion"]==order+"/DONE" and stage["by"]=="manager"
                and start<stage["day"]<=cut["through"] and stage["day"]<=stage["approved"]<=cut["reviewed"],
                "إثبات المرحلة أو اعتماد المدير غير مكتمل")
        gross += number(stage["amount"],2)
        coverage.append(stage["work"])
    result = dict(rows=rows,stage=stage,through=cut["through"],decision=cut["decision"],
                  gross=str(gross),cumulative=str(gross+sum(v[2] for v in prior.values())),
                  coverage=coverage)
    try:
        result["net"] = net(src,gross)
    except (KeyError,TypeError,ValueError,Conflict) as exc:
        result["blocked"] = str(exc) if isinstance(exc,Conflict) else "نقص الملحق"
    return result

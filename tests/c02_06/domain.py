"""Value and custody rules for the sealed examples in the C02-06 contract."""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP


class Conflict(Exception):
    pass


def require(condition, message="دليل غير مؤهل أو ناقص"):
    if not condition:
        raise Conflict(message)


def money(amount):
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def attest(source, row):
    require(row and row.get("scope") == source["scope"] and row.get("eligible") is True
            and row.get("ref") and row.get("revision") == 1 and row.get("at"))
    moment = datetime.fromisoformat(row["at"])
    require(moment.utcoffset() is not None and moment <= datetime.fromisoformat(source["cutoff"]),
            "دليل بعد القطع")


def balances(source, events):
    cutoff = datetime.fromisoformat(source["cutoff"])
    qty = held = 0
    value = item = Decimal(0)
    pieces = {}
    later = False
    seen = set()
    for event in events:
        # A later note may augment the envelope but must not reprice an approved movement.
        if event["decision"] or event["reserved"]:
            old = event["witness"]
            require(all(old.get(k)==source.get(k) for k in
                        ("scope","stock","cutoff","invoice","holder")),
                    "تغير أصل حركة مثبتة، يلزم فحص مستقل")
    for line in source["stock"]:
        if datetime.fromisoformat(line["at"]) > cutoff:
            later = True
            continue
        require(line["ref"] not in seen and type(line["qty"]) is int and line["qty"] != 0
                and type(line["value"]) is int and line["qty"]*line["value"] > 0)
        seen.add(line["ref"])
        serial = line["piece"]
        if line["qty"] < 0:
            require(line.get("item"))
            if serial:
                require(line["qty"] == -1 and pieces.pop(serial,None) == -line["value"])
            else:
                require(qty and money(value*line["qty"]/qty) == line["value"])
            item -= line["value"]
        elif serial:
            require(line["qty"] == 1 and serial not in pieces)
            pieces[serial] = line["value"]
        value += line["value"]
        qty += line["qty"]
        require(qty >= 0 and value >= 0)
    for event in events:
        held += event["reserved"]
        if event["decision"]:
            qty += event["qty"]
            value += event["amount"]
            item += event["item"]
            held -= event["released"]
            if event["doc"]["piece"]:
                pieces[event["doc"]["piece"]] = event["amount"]
    require(0 <= held <= qty and min(item,value) >= 0)
    return dict(qty=qty, value=money(value), item=money(item), held=held, available=qty-held,
                later=later, pieces=sorted(pieces),
                average=(value/qty).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
                if qty and not pieces else None)


def movement(state, key, own=None):
    src, bal, history = state["source"], state["balance"], state["events"]
    require(not src["closed"], "فترة مغلقة")
    require(not bal["later"], "حركة لاحقة للقطع")
    for line in src["stock"]:
        attest(src,line)
    doc = src["docs"].get(key)
    attest(src,doc)
    n, kind = doc["qty"], doc["kind"]
    require(type(n) is int and n>0 and doc.get("incident")
            and doc["ref"] == src["prefix"]+"-"+key)
    approved = [e for e in history if e["decision"]]
    for e in history:
        if e["doc"]["incident"] == doc["incident"] and e["receipt"] != own:
            require(not e["decision"] and not e["reserved"], "واقعة مرتبطة سبق حجزها أو تسويتها")
    stock = src["stock"]
    invoice = src.get("invoice")
    if kind == "restore":
        matches = [s for s in stock if s["qty"] < 0 and s["ref"]==doc["source"]]
        require(len(matches)==1)
        origin = matches[0]
    elif kind == "ship":
        origin = invoice
    elif kind == "note":
        matches = [d for d in src["docs"].values()
                   if d["kind"]=="ship" and d["ref"]==doc["source"]]
        require(len(matches)==1)
        origin = matches[0]
    else:
        origin = stock[0]
    attest(src,origin)
    require(doc["source"]==origin["ref"] and doc["source_version"]==origin["revision"]
            and datetime.fromisoformat(doc["at"]) >= datetime.fromisoformat(origin["at"]))
    effect = dict(qty=0, amount=money(0), item=money(0), released=0,
                  outbound=None, credit=None, variance=None)
    if kind=="restore":
        require(doc["piece"]==origin["piece"] and doc["piece"] not in bal["pieces"],
                "يجب رد القطعة المصروفة نفسها")
        returned = sum(e["qty"] for e in approved if e["kind"]=="restore")
        require(n+returned <= -origin["qty"], "تجاوز المتبقي من الصرف")
        amount = money(Decimal(origin["value"])*n/origin["qty"])
        require(amount <= bal["item"])
        effect.update(qty=n,amount=amount,item=-amount)
    elif kind=="note":
        attest(src,invoice)
        related = [e for e in approved if e["kind"]=="ship" and e["doc"]==origin]
        require(len(related)==1, "يلزم الخروج المؤيد أولاً")
        shipment = related[0]
        require(origin["source"]==invoice["ref"] and origin["source_version"]==invoice["revision"]
                and shipment["witness"]["invoice"] == invoice and doc["invoice"] == invoice["ref"]
                and doc["supplier"]==invoice["supplier"] and doc["currency"]==invoice["currency"]
                and n == -shipment["qty"] and type(doc["credit"]) is int and doc["credit"]>0)
        require(not any(e["outbound"]==shipment["decision"] for e in approved))
        effect.update(outbound=shipment["decision"], credit=money(doc["credit"]),
                      variance=money(doc["credit"]+shipment["amount"]))
    else:
        require(kind in ("ship","loss","damage","count"))
        if kind=="ship":
            receipt = stock[-1]
            require(receipt.get("supplier") and receipt["supplier"]==invoice["supplier"]
                    and receipt["ref"]==invoice["receipt"] and receipt["qty"]==invoice["qty"]
                    and receipt["value"]==invoice["value"] and invoice["currency"]=="EGP"
                    and receipt["at"]<=invoice["at"])
            used = sum(-e["qty"] for e in approved if e["kind"]=="ship")
            require(used+n <= invoice["qty"], "تجاوز المقبول المفوتر")
        if kind=="count":
            require(doc["book"]==bal["qty"] and doc["observed"]==bal["qty"]-n)
        if kind=="damage" and own:
            cert = src.get("disposal")
            attest(src,cert)
            require(cert["incident"]==doc["incident"] and cert["qty"]==n
                    and cert["at"]>=doc["at"] and bal["held"]==n)
            effect["released"] = n
        else:
            require(n <= bal["available"], "الرصيد المتاح غير كاف")
        effect.update(qty=-n,amount=-money(bal["value"]*n/bal["qty"]))
    return effect

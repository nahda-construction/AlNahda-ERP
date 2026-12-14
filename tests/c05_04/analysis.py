"""Bounded test vocabulary. A metric carries its calculation inputs."""

from datetime import date
from decimal import Decimal as D
from tests.c08_02.domain import seal, require

FIELDS = ("scope", "item", "material", "vendor", "contractor")


def validate(p, packet):
    b = packet["binding"]
    require(
        b["project"] == p
        and b["company"] == "LAB"
        and b["currency"] == "EGP"
        and b["contract"] == "OWN-" + p
        and b["revision"] == 1
    )
    docs = packet["docs"]
    for name, d in docs.items():
        require(
            d["binding"] == b
            and d["ref"] == p + "/" + name
            and d["day"] <= b["cut"]
            and d["issuer"]
            and d["stamp"] == seal({k: v for k, v in d.items() if k != "stamp"})
        )
    groups = {
        "contract": "terms",
        "engineer": "earned plan sub",
        "control": "estimate",
        "accountant": "cost",
        "director": "general rules",
        "controller": "owner",
        "estimator": "budget",
        "buyer": "supply",
        "store": "pieces pool use0 use1 use2",
        "treasurer": "opening",
        "treasury-plan": "in out",
        "bank-confirmation": "in-paid out-paid",
    }
    for issuer, refs in groups.items():
        require(all(docs[k]["issuer"] == issuer for k in refs.split()))
    facts = {k: d["facts"] for k, d in docs.items()}
    actual = facts["general"]
    if not (
        actual.get("coverage") == "through-cut"
        and actual.get("through") == b["cut"]
        and actual.get("approved") == docs["general"]["issuer"]
    ):
        facts["general"] = dict(actual, coverage=None)
    future = docs.get("future_general")
    if future:
        h = future["facts"]
        if not (
            future["issuer"] == h.get("approved") == "director"
            and h.get("estimate") == docs["estimate"]["stamp"]
            and h.get("after") == b["cut"]
            and h.get("through") == "completion"
            and h.get("source") == p + "/HQ-next"
            and h["source"] != actual["source"]
        ):
            facts.pop("future_general")
    return facts


def ratio(n, d):
    require(0 <= n <= d and d > 0)
    return str((D(n) * 100 / d).quantize(D(".01"))) + "%"


def remaining_cost(x, h):
    """The forecast slice can occur only inside uncommitted cost or alongside it."""
    mode, amount = h.get("coverage"), h.get("amount")
    if type(amount) is not int or amount < 0 or not h.get("source"):
        return None
    if mode not in ("included", "separate", "none") or (
        (amount == 0) != (mode == "none")
    ):
        return None
    if not all(
        type(x.get(k)) is int and x[k] >= 0
        for k in ("commitment", "direct", "uncommitted")
    ):
        return None
    included = mode == "included"
    expected = dict(source=h["source"], amount=amount) if included else None
    if "overhead_slice" not in x or x["overhead_slice"] != expected:
        return None
    if x["uncommitted"] != x["direct"] + (amount if included else 0):
        return None
    return x["commitment"] + x["uncommitted"] + (0 if included else amount)


def profit(f, materials):
    t, e, c, g, x = f["terms"], f["earned"], f["cost"], f["general"], f["estimate"]
    require(
        t["control"] == "over-time"
        and t["status"] == "ACTIVE"
        and e["rule"] == "terms"
        and e["recognition"] == "approved"
    )
    require(0 <= e["accepted"] <= t["quantity"] and c["material_source"] == "issues")
    require(
        0 < g["weight"] <= g["denominator"]
        and g["allocation_basis"]
    )
    require(0 <= c["unassigned"] <= c["shared"] and g["source"] and g["pool"] >= 0)
    charge = D(g["pool"]) * g["weight"] / g["denominator"]
    if g.get("coverage") != "through-cut":
        charge = None
    earned = e["accepted"] * t["rate"]
    expense = c["wages"] + c["plant"] + c["shared"] + materials
    before = earned - expense
    after = before - charge if charge is not None else None
    complete = (
        x.get("approved")
        and x.get("includes_commitment")
        and x.get("remaining") == t["quantity"] - e["accepted"]
        and all(x.get(k) is not None for k in ("uncommitted", "commitment"))
    )
    future = x["remaining"] * t["rate"] if complete else None
    h = f.get("future_general", {})
    remaining = remaining_cost(x, h) if complete else None
    supported = c.get("unresolved") is False
    return {
        "الإيراد المكتسب": earned,
        "تكلفة الشركة": expense,
        "أجور": c["wages"],
        "معدات": c["plant"],
        "المشترك ضمن التكلفة": c["shared"],
        "غير موزع على البنود ضمن المشترك": c["unassigned"],
        "الهامش قبل العام": before if supported else None,
        "نصيب العام": charge,
        "الهامش بعد العام": after if supported else None,
        "المقابل المتبقي": future,
        "العام بعد القطع حتى الإتمام": h["amount"] if remaining is not None else None,
        "تكلفة الشركة المتبقية شاملة الالتزام": remaining,
        "صافي الإتمام المتوقع": after + future - remaining
        if supported and after is not None and remaining is not None
        else None,
    }


def liquidity(f, docs, cut, emit):
    acc = f["opening"]["account"]
    require(
        acc["project"] == docs["opening"]["binding"]["project"]
        and acc["currency"] == "EGP"
        and acc["company"] == "LAB"
    )
    keys = "opening in out in-paid out-paid rules"
    opening = f["opening"]["balance"]
    streams = []
    require(docs["opening"]["day"] <= cut and f["rules"]["version"] == 1)
    for name in ("in", "out"):
        plan, move = f[name], f[name + "-paid"]
        require(
            plan["account"] == move["account"] == acc
            and move["applied"] == name
            and plan["origin"]
            and plan["expected"]
            and plan["direction"] == (1 if name == "in" else -1)
            and 0 < move["amount"] <= plan["amount"]
        )
        if name == "out":
            require(
                plan["origin"] == "supply"
                and plan["amount"] == f["supply"]["invoice_qty"] * f["supply"]["price"]
            )
        require(
            docs[name]["day"] <= docs[name + "-paid"]["day"] <= cut < plan["expected"]
            and move["reference"]
        )
        settled = move["amount"] if docs[name + "-paid"]["day"] <= cut else 0
        streams.append(
            (docs[name + "-paid"]["day"], settled * plan["direction"], "فعلي")
        )
        streams.append(
            (plan["expected"], (plan["amount"] - settled) * plan["direction"], "متوقع")
        )
    require(f["in-paid"]["reference"] != f["out-paid"]["reference"])
    balance = opening + sum(a for _, a, kind in streams if kind == "فعلي")
    emit("الرصيد عند القطع", balance, keys)
    if balance < f["rules"]["min_cash"]:
        emit("تنبيه سيولة عند القطع", balance, keys)
    for freq, fmt in [("أسبوع", "%G-W%V"), ("شهر", "%Y-%m")]:
        buckets = {}
        for day, amount, kind in streams:
            if not amount:
                continue
            period = date.fromisoformat(day).strftime(fmt)
            group = buckets.setdefault((period, kind), [0, 0])
            group[amount < 0] += abs(amount)
        end = opening
        for (period, kind), (inc, out) in sorted(buckets.items()):
            end += inc - out
            for label, v in [("قبض", inc), ("صرف", out), ("ختامي", end)]:
                emit(f"{freq} {period} {kind} {label}", v, keys)
            if end < f["rules"]["min_cash"]:
                emit(f"تنبيه سيولة {freq} {period}", end, keys)


def portfolio(p, packet, q, financial, add):
    f = validate(p, packet)
    docs = packet["docs"]

    def emit(label, value, keys):
        sources = {k: docs[k] for k in keys.split()}
        if not financial:
            allowed = {
                "status",
                "quantity",
                "unit",
                "accepted",
                "submitted",
                "on_time",
                "delivered",
                "vendor",
                "contractor",
                "planned",
                "lag",
                "reason",
                "max_lag",
                "assignment",
                "allocation",
                "material",
                "scope",
                "item",
            }
            sources = {
                k: dict(d, facts={a: x for a, x in d["facts"].items() if a in allowed})
                for k, d in sources.items()
            }
            for document in sources.values():
                document.pop("stamp")
                document["projection"] = seal(document)
        add(label, value, sources)

    t = f["terms"]
    supply, sub, pool, piece, bd = (
        f[k] for k in ("supply", "sub", "pool", "pieces", "budget")
    )
    uses = [k for k in docs if k.startswith("use")]
    require(set(uses) == {"use0", "use1", "use2"})
    require(
        pool["method"] == "MWA"
        and supply["delivered"] <= supply["ordered"]
        and supply["invoice_qty"] <= supply["delivered"]
    )
    rate = D(pool["value"] + supply["delivered"] * supply["price"]) / (
        pool["opening"] + supply["delivered"]
    )
    selected = []
    for k in uses:
        u = f[k]
        require(
            u["material"] == supply["material"] == bd["material"]
            and u["unit"] == bd["unit"] == supply["unit"]
            and u["assignment"] == "sub"
            and u["contractor"] == sub["contractor"]
        )
        require(
            (not u["vendor"] and not u["allocation"])
            or (u["allocation"] == "supply" and u["vendor"] == supply["vendor"])
        )
        if (
            docs["supply"]["day"] <= q["cut"]
            and q["start"] <= docs[k]["day"] <= q["cut"]
            and all(not q[j] or q[j] == u[j] for j in FIELDS)
        ):
            selected.append(k)
    if selected:
        amount = sum(f[k]["quantity"] for k in selected)
        emit("كمية الصرف المرشحة", amount, " ".join(selected))
        if financial:
            emit(
                "قيمة الصرف المرشحة", amount * rate, "pool supply " + " ".join(selected)
            )
        for k in selected:
            u = f[k]
            label = " • ".join(
                (u["item"], u["vendor"] or "دون إسناد مورد", docs[k]["day"])
            )
            emit(label, u["quantity"], k)

    if any(q[k] for k in FIELDS):
        return
    if q["cut"] < packet["binding"]["cut"]:
        add("مؤشرات إقفال المشروع", None, {"required": packet["binding"]["cut"]})
        return
    used = sum(f[k]["quantity"] for k in uses)
    remain = pool["opening"] + supply["delivered"] - used
    require(remain >= 0)
    emit("مشروع نشط", t["status"], "terms")
    emit("إنجاز معتمد", ratio(f["earned"]["accepted"], t["quantity"]), "terms earned")
    emit("مخطط", ratio(f["plan"]["planned"], t["quantity"]), "terms plan")
    emit("تأخير بالأيام", f["plan"]["lag"], "plan")
    if f["plan"]["lag"] > f["rules"]["max_lag"]:
        emit("تنبيه تأخير", f["plan"]["reason"], "plan rules")
    emit(
        "المورد في الموعد من المستلم " + supply["vendor"],
        ratio(supply["on_time"], supply["delivered"]),
        "supply",
    )
    emit(
        "المقاول المقبول من المقدم " + sub["contractor"],
        ratio(sub["accepted"], sub["submitted"]),
        "sub",
    )
    if not financial:
        return
    if "correction" in docs["cost"]:
        emit("سبب التصحيح", docs["cost"]["correction"]["reason"], "cost")
    computed = profit(f, used * rate)
    for label, v in computed.items():
        keys = "terms earned estimate cost general pool supply use0 use1 use2"
        if "future_general" in docs:
            keys += " future_general"
        emit(label, v, keys)
    expense = computed["تكلفة الشركة"]
    if expense > f["rules"]["cost_ceiling"]:
        emit(
            "تنبيه تجاوز التكلفة",
            expense - f["rules"]["cost_ceiling"],
            "rules cost pool supply use0 use1 use2",
        )
    o = f["owner"]
    require(
        o["proof"]
        and (
            o["classification"] == "agency"
            or o["classification"] == "company-only"
            and not any(o[k] for k in ("consumed", "direct_paid", "eligible"))
        )
    )
    emit(
        "التكلفة الاقتصادية",
        expense + o["consumed"],
        "cost owner pool supply use0 use1 use2",
    )
    for label, key in [
        ("استهلاك المالك", "consumed"),
        ("دفع المالك المباشر", "direct_paid"),
        ("أهلية المطالبة", "eligible"),
    ]:
        emit(label, o[key], "owner")
    for label, v in [
        ("كمية تقديرية", bd["qty"]),
        ("سعر تقديري", bd["price"]),
        ("كمية مشتراة مستلمة", supply["delivered"]),
        ("سعر الشراء", supply["price"]),
        ("فرق السعر عن العرض المقارن", supply["price"] - supply["benchmark"]),
        ("طلبات غير مستلمة", supply["ordered"] - supply["delivered"]),
        ("مدفوع المورد", f["out-paid"]["amount"]),
        (
            "مستحق المورد",
            supply["invoice_qty"] * supply["price"] - f["out-paid"]["amount"],
        ),
        ("أجل المورد", supply["due"]),
    ]:
        emit(label, v, "supply budget out out-paid")
    for label, v in [
        ("خامات مستهلكة", used * rate),
        ("سعر الصرف المتوسط", rate),
        ("رصيد كمية", remain),
        ("قيمة الرصيد بالمتوسط", remain * rate),
        ("فرق الكمية عن التقدير", used - bd["qty"]),
        ("فرق قيمة الاستهلاك", used * rate - bd["qty"] * bd["price"]),
    ]:
        emit(label, v, "pool supply use0 use1 use2 budget")
    idle = (date.fromisoformat(q["cut"]) - date.fromisoformat(piece["last_move"])).days
    emit("قيمة القطعة المحددة", piece["value"], "pieces")
    if idle > f["rules"]["stale_days"]:
        emit("أيام ركود القطعة", idle, "pieces rules")
    emit("قيمة الشراء المستلم", supply["delivered"] * supply["price"], "supply")
    emit(
        "فرق الشراء على المستلم",
        supply["delivered"] * (supply["price"] - supply["benchmark"]),
        "supply",
    )
    for label, v in [
        ("صافي المقاول", sub["net"]),
        ("سلفة متبقية", sub["advance"]),
        ("محتجز المقاول", sub["retention"]),
        ("مدفوع المقاول", sub["paid"]),
        ("أجل المقاول", sub["due"]),
        ("رصيد المقاول", sub["net"] - sub["paid"]),
    ]:
        emit(label, v, "sub")
    liquidity(f, docs, q["cut"], emit)

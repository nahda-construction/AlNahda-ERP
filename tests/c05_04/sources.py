"""Cutoff projections on immutable upstream decisions, amounts in EGP."""

from datetime import date
from decimal import Decimal as D
from tests.c07_03 import service as fin
from tests.c06_03 import service as ct
from tests.c08_02.domain import require, seal


def earned(feed, cut, add):
    b = feed["body"]
    require(
        feed["stamp"] == seal(b)
        and feed["receipt"]
        and b["approval_scope"] == "internal"
    )
    src = b["source"]
    link = src["map"]
    ep_day = link["until"][:10]
    if cut < ep_day:
        return
    evt = src["cost"]["events"]["approve"]
    packet = src["cost"]["packet"]
    m = b["metrics"]
    r = evt["report"]
    require(
        link["project"] == packet["project"]
        and link["owner"] == packet["owner"]
        and link["company"] == packet["company"]
        and link["currency"] == packet["currency"] == "EGP"
        and link["valuation"] == evt["receipt"]
        and link["baseline"] == packet["budget"]["original"]["fingerprint"]
        and m["ac"] == r["actual"]
        and m["eac"] == m["ac"] + m["etc"] == r["eac"]
        and m["etc"] == r["open"] + r["stock"] + r["extra"]
        and m["cv"] == m["ev"] - m["ac"]
        and m["sv"] == m["ev"] - m["pv"]
    )
    for key in ("bac", "current", "pv", "ev", "ac", "etc", "eac", "cv", "sv"):
        add(key.upper(), D(m[key]) / 100, feed)
    for key in (
        "open",
        "stock",
        "extra",
        "due",
        "paid",
        "original_delta",
        "effective_delta",
    ):
        add(key, D(r[key]) / 100, feed)
    add("يوم الأداء", ep_day, feed)
    add("نسبة الإنجاز", m["budget_percent"] + "%", feed)
    add("نسبة المخطط", m["planned_percent"] + "%", feed)


def owner(db, p, actor, cut, add, known):
    _, root, rights, docs, events, _, _ = fin.packet(db, p, actor)
    if cut < root["pin"]["cut"]:
        return
    # History reconstructed by effective day, not by current balances or settlement totals.
    if p == fin.A:
        for name in ["I1", "I2"]:
            add(
                name + " أتعاب مستحقة",
                rights[name]["fee"],
                dict(source=docs[name], line=rights[name], pin=root["pin"]),
            )
        if cut >= "2026-03-31":
            for key in ("S1", "S2"):
                add(key + " إيراد خدمة", events[key]["delta"]["revenue"], events[key])
    require(known["root"] == root)
    if cut >= known["known"]:
        pid = root["pin"]["binding"]["project"]
        slot = "multi" if p == fin.A else "correction"
        issue = fin.claims.history(db, pid)[slot, "issue"]["data"]
        add(
            "المطالبة • إصدار داخلي" if p == fin.A else "تصحيح المطالبة • إصدار داخلي",
            root["amount"],
            issue,
        )
        if p == fin.A:
            for line in issue["body"]["lines"]:
                # Do not infer the fee slice on a combined reimbursement without attribution.
                add(
                    line["origin"] + " أتعاب ضمن الإصدار",
                    line["amount"] if D(line["share"]["recover"]) == 0 else None,
                    line,
                )
    if p == fin.A:
        return
    docsets = {
        "N11": ["unit", "release", "invoice", "revision"],
        "N12": ["advance", "advance_bill", "earn"],
    }
    flows = []
    for code, (ref, bill) in fin.LANES.items():
        picked = {
            k: events[k] for k in docsets[code] if events[k]["cert"]["day"] <= cut
        }
        if not picked:
            continue
        proof = dict(events=picked)

        def total(name):
            return sum((D(e["delta"].get(name, 0)) for e in picked.values()), D(0))

        log = ct.history(db, code)
        row = db.execute(
            """SELECT m.day::text,m.amount::text,m.id,a.origin,m.account,m.direction,h.receipt
         FROM ct_execution x JOIN ct_movement m USING(proof) JOIN ct_allocation a USING(proof)
         JOIN c604_match h ON h.movement=m.id WHERE x.code=%s AND x.receipt=%s""",
            (code, log["execute"]["receipt"]),
        ).fetchone()
        require(
            row
            and row[3:6] == (ref, "bank", "IN")
            and row[6] == log["match"]["receipt"]
        )
        collected = D(0)
        if row[0] <= cut:
            require(bill in picked)
            collected = D(row[1])
            proof.update(
                movement=row, execution=log["execute"]["receipt"], match=row[6]
            )
            flows.append(row)
        left = total("ar") - collected
        require(left >= 0)

        def metric(name, value):
            add(code + " " + name, value, proof)

        metric("إيراد", total("revenue"))
        metric("أصل عقد", total("asset"))
        metric("فاتورة", total("invoice"))
        metric("تحصيل", collected)
        metric("التزام عقد", total("liability"))
        metric("ذمة", left)
        if not left:
            continue
        facts = picked[ref]["cert"]["facts"]
        due = facts["due"]
        age = (date.fromisoformat(cut) - date.fromisoformat(due)).days
        metric("الأجل", due)
        metric("الحالة", "متأخر" if age > 0 else "اليوم" if not age else "لم يحل")
        metric("أيام التأخر", max(0, age))
        forecast = (
            picked["revision"]["delta"]["forecast"]
            if "revision" in picked
            else facts["forecast"]
        )
        metric("تاريخ التوقع", forecast)
        metric("توقع فات" if forecast < cut else "متوقع", left)
    if cut >= "2026-12-01":
        account = ct.certificate(db, "account", "bank")
        require(account["owner"] == "N" and account["currency"] == "EGP")
        add(
            "رصيد بنك الشاهدين",
            D(account["opening"]) + sum(D(x[1]) for x in flows),
            dict(account=account, flows=flows),
        )

from tests.c07_01.domain import Conflict

"""Synthetic recognition. Caller owns one READ COMMITTED transaction."""
from uuid import uuid4
from datetime import date
from tests.c07_02 import service as claims
from tests.c06_03 import service as ct
from tests.c07_01.domain import digest, require, money
from tests.c03_03.service import Denied
from psycopg.types.json import Jsonb

A, B = claims.A, claims.B


def source(db, p):
    pid, anchor = db.execute(
        "SELECT project,pin FROM claim_gate g JOIN projects_project p ON g.project=p.id WHERE p.code=%s",
        (p,),
    ).fetchone()
    pin, rows, docs, _ = claims.live(db, p, pid, anchor)
    events = claims.history(db, pid)
    slot = "multi" if p == A else "correction"
    issue = events[slot, "issue"]
    body = issue["data"]["body"]
    require(body == events[slot, "approve"]["data"]["body"] and body["pin"] == pin)
    require(
        dict(claims.allocated(db, pid))
        == {l["origin"]: money(l["amount"]) for l in body["lines"]}
    )
    return (
        dict(
            pin=pin,
            issue=issue["receipt"],
            seal=issue["seal"],
            claim=body["claim"],
            version=body["version"],
            amount=body["amount"],
        ),
        rows,
        docs,
    )


def access(db, p, actor):
    db.execute("SELECT pg_advisory_xact_lock(603,1)")
    grant = db.execute(
        """SELECT can_decide,version FROM scope9 s JOIN auth_user u ON u.username=s.actor
        WHERE actor=%s AND project=%s AND u.is_active FOR SHARE OF u""",
        (actor, p),
    ).fetchone()
    if not grant:
        raise Denied
    return grant


def history(db, p):
    events = {}
    for ref, receipt, data, stamp in db.execute(
        "SELECT ref,receipt,data,stamp FROM effect WHERE project=%s", (p,)
    ):
        require(
            digest(data) == stamp
            and data["receipt"] == receipt
            and data["cert"]["ref"] == ref
        )
        events[ref] = data
    return events


def tranche(cert, row, events):
    """A signed partition controls both channels, even if deposit arrives first."""
    f = cert["facts"]
    plan = f["schedule"]
    require(
        f["stamp"] == digest(plan)
        and plan["issuer"] == "contract-office"
        and plan["version"] == 1
        and plan["origin"] == row["source"]
        and plan["source"] == digest(row)
        and plan["pin"] == cert["root"]["pin"]
        and plan["day"] <= cert["day"]
    )
    shares = plan["shares"]
    end = 0
    for _, lo, hi in sorted(shares.values(), key=lambda part: part[1]):
        require(end <= lo < hi <= money(row["advance"]), "تداخل أو تجاوز حصة المقدم")
        end = hi
    require(f["tranche"] in shares)
    kind, lo, hi = shares[f["tranche"]]
    require(kind == cert["kind"] and hi - lo == f["amount"], "الحصة لا تخص هذا السند")
    for ref, event in events.items():
        old = event["cert"]
        if (
            ref != cert["ref"]
            and old["origin"] == cert["origin"]
            and old["kind"] in ("advance", "deposit")
        ):
            require(
                old["facts"]["stamp"] == f["stamp"]
                and old["facts"]["tranche"] != f["tranche"],
                "تكرار حصة المقدم",
            )


def delta(cert, row, docs, events, paid):
    """Return changes, never an account or instruction."""
    facts = cert["facts"]
    kind = cert["kind"]
    origin = cert["origin"]
    parent = events.get(cert["parent"])
    if cert["parent"]:
        require(
            parent
            and parent["cert"]["day"] <= cert["day"]
            and parent["cert"]["origin"] == origin,
            "بانتظار الأصل المثبت",
        )
    if kind == "performance":
        method = row["method"]
        service = {
            "percent": "continuous",
            "management": "continuous",
            "stage": "stage",
            "unit": "measured",
            "design": "delivery",
            "supervision": "period",
        }
        require(
            facts.get("control") and facts.get("service") == service[method],
            "لا دليل أداء وسيطرة مؤهل",
        )
        require(
            facts.get("attestation")
            and facts.get("measured") == docs[origin]["amount"]
            and facts.get("performance_day") == cert["day"]
            and facts.get("unit") == docs[origin].get("unit")
            and type(facts.get("conditional")) is bool,
            "شهادة أداء أو شرط مفقود",
        )
        if method == "design":
            require(facts.get("accepted"), "لم يثبت قبول التصميم")
        if origin in ("MIX-Q", "PM-ACT"):
            require(set(docs[facts["group"]]["members"]) == {"PM-ACT", "MIX-Q"})
        if origin == "I2":
            require(
                docs[facts["payment"]]["payer"]
                == cert["root"]["pin"]["binding"]["owner"]
            )
        total = money(row["fee"] if method == "percent" else row["net"])
        value = money(facts.get("portion", total))
        require(0 < value <= total)
        return dict(
            revenue=str(value),
            **{"asset" if facts.get("conditional") else "ar": str(value)},
        )
    if kind == "hold":
        require(False, "إحالة مستقلة • لا معالجة مالية مفوضة")
    if kind == "invoice":
        return dict(invoice=parent["delta"]["ar"])
    if kind == "forecast":
        require(
            0 < paid < money(parent["delta"]["invoice"]), "ينتظر التحصيل الجزئي المؤيد"
        )
        return dict(forecast=facts["forecast"])
    value = money(facts["amount"])
    require(value > 0)
    if kind in ("release", "advance"):
        require(
            facts.get("last_condition") == "cleared"
            and facts.get("due")
            and facts.get("forecast")
            and cert["day"] <= facts["due"],
            "لم يثبت زوال آخر شرط أو الأجل",
        )
    if kind == "release":
        require(facts.get("certificate") and value <= money(parent["delta"]["asset"]))
        return dict(asset=str(-value), ar=str(value))
    if kind == "earn":
        require(
            facts.get("performance")
            and facts["accepted"]
            and value <= paid <= money(parent["delta"]["liability"]),
            "لم يثبت تحصيل المقدم",
        )
        return dict(liability=str(-value), revenue=str(value))
    require(kind in ("advance", "deposit") and value <= money(row["advance"]))
    tranche(cert, row, events)
    if kind == "deposit":
        require(facts["proof"])
        return dict(liability=str(value), received=str(value))
    return dict(liability=str(value), ar=str(value))


# Treasury uses P only inside this B-specific certificate set.
LANES = {"N11": ("release", "invoice"), "N12": ("advance", "advance_bill")}


def bridge(events, code):
    ar, bill = LANES[code]
    right = events[ar]
    cert = right["cert"]
    invoice = events[bill]
    require(
        invoice["parent"] == right["receipt"]
        and invoice["delta"]["invoice"] == right["delta"]["ar"]
    )
    return dict(
        pin=cert["root"]["pin"],
        condition=cert["version"],
        revision=cert["revision"],
        component=cert["component"],
        origin=cert["origin"],
        receipt=right["receipt"],
        seal=digest(right),
        invoice=invoice["receipt"],
    )


def treasury(db, events):
    paid = {}
    codes = {r[0] for r in db.execute("SELECT id FROM ct_input WHERE kind='order'")}
    require(not codes or codes == set(LANES), "تسليم غير مكتمل")
    require(
        all(r[0] in codes for r in db.execute("SELECT DISTINCT code FROM ct_event")),
        "تعذر تثبيت أصل التحصيل",
    )
    for code in sorted(codes):
        require(code in LANES)
        ref, bill = LANES[code]
        require(bill in events)
        link = bridge(events, code)
        debt = ct.source(db, ref)
        order = ct.certificate(db, "order", code)
        require(
            debt["prior"]["bridge"] == link
            and debt["prior"]["approval"] == link["receipt"]
            and order["party"]
            == link["pin"]["binding"]["owner"]
            == debt["term"]["party"]
            and order["refs"] == [ref]
            and order["direction"] == "IN"
            and order["bridge"] == digest(link)
            and debt["prior"]["party"] == link["pin"]["binding"]["owner"]
            and debt["term"]["contract"] == link["pin"]["binding"]["contract"]
            and debt["term"]["due"] == events[ref]["cert"]["facts"]["due"]
            and debt["amount"] == events[ref]["delta"]["ar"]
            and money(order["amount"]) <= money(debt["amount"])
        )
        log = ct.history(db, code)
        if "execute" in log:
            snap = log["execute"]["snapshot"]
            require(ct.certificate(db, "execution", order["proof"]) == snap["proof"])
            require(
                ct.seal(snap) == log["execute"]["digest"] and snap["order"] == order
            )
            row = db.execute(
                """SELECT a.amount,m.amount,m.direction,e.residue,m.id FROM ct_execution e JOIN ct_allocation a USING(proof)
             JOIN ct_movement m USING(proof) WHERE e.code=%s AND e.receipt=%s AND a.origin=%s""",
                (code, log["execute"]["receipt"], ref),
            ).fetchone()
            require(
                row
                and row[0] == row[1] == money(order["amount"])
                and row[2] == "IN"
                and not row[3]
            )
            require(money(debt["left"]) == money(debt["amount"]) - row[0])
            paid[ref] = row[0]
    return paid


def packet(db, p, actor):
    grant = access(db, p, actor)
    root, rows, docs = source(db, p)
    events = history(db, p)
    certificates = {}
    for ref, doc, stamp, active in db.execute(
        "SELECT ref,doc,stamp,active FROM evidence WHERE project=%s ORDER BY doc->>'day',ref",
        (p,),
    ):
        require(
            doc["signer"]
            == (
                "performance-office"
                if doc["kind"] == "performance"
                else "control-panel"
            )
        )
        require(
            stamp == digest(doc)
            and doc["root"] == root
            and doc["ref"] == ref
            and doc["version"] == 1
        )
        origin = doc["origin"]
        row = rows[origin]
        require(
            doc["source"] == digest([row, docs[origin]])
            and row["revision"] == doc["revision"]
            and row["component"] == doc["component"]
        )
        require(
            doc["rule"] == row["rule"]
            and root["pin"]["cut"] < doc["day"] <= "2026-12-31"
        )
        if ref in events:
            require(events[ref]["cert"] == doc and active, "تعليق لتغير الأصل")
        certificates[ref] = (doc, active)
    require(events.keys() <= certificates.keys())
    paid = treasury(db, events) if p == B else {}
    return grant, root, rows, docs, events, certificates, paid


def proposal(db, ctx, ref, actor):
    grant, root, rows, docs, events, certs, paid = ctx
    require(ref in certs)
    cert, active = certs[ref]
    require(active, "سند موقوف")
    window = db.execute(
        "SELECT opened,version FROM window9 WHERE month=%s", (cert["day"][:7],)
    ).fetchone()
    require(window and window[0], "فترة مغلقة")
    value = delta(
        cert,
        rows[cert["origin"]],
        docs,
        events,
        paid.get("advance" if ref == "earn" else "release", 0),
    )
    parent = events.get(cert["parent"], {}).get("receipt")
    proof = None
    if cert["kind"] in ("earn", "forecast"):
        proof = ct.history(db, "N12" if ref == "earn" else "N11")["execute"]["receipt"]
    return dict(
        actor=actor,
        grant=grant[1],
        window=window[1],
        cert=cert,
        parent=parent,
        proof=proof,
        delta=value,
    )


def act(db, p, actor, form):
    ctx = packet(db, p, actor)
    grant, root, rows, docs, events, certs, paid = ctx
    if "stage" in form:
        if p != B:
            raise Denied
        require(
            form.get("code") in LANES and form.get("scope") == str(grant[1]),
            "منحة غير مطابقة",
        )
        return ct.act(db, actor, {k: v for k, v in form.items() if k != "scope"})
    if not grant[0]:
        raise Denied
    require(
        set(form) == {"ref", "channel", "key", "token"}
        and form["channel"] in ("register", "document")
        and 0 < len(form["key"]) <= 64
    )
    ref = form["ref"]
    data = proposal(db, ctx, ref, actor)
    require(digest(data) == form["token"], "تغير السند أو التفويض")
    old = db.execute(
        "SELECT receipt FROM request9 WHERE actor=%s AND id=%s", (actor, form["key"])
    ).fetchone()
    if ref in events:
        event = events[ref]
        require(event["token"] == form["token"])
        receipt = event["receipt"]
    else:
        cert = data["cert"]
        key = digest(
            [
                root["pin"]["binding"],
                docs[cert["origin"]]["origin"],
                docs[cert["origin"]]["offset"],
                ("prepayment", cert["facts"]["tranche"])
                if cert["kind"] in ("advance", "deposit")
                else cert["kind"],
            ]
        )
        require(
            not db.execute(
                "SELECT 1 FROM effect WHERE identity_key=%s", (key,)
            ).fetchone(),
            "سبق استهلاك الأصل",
        )
        receipt = uuid4().hex
        data.update(receipt=receipt, channel=form["channel"], token=form["token"])
        db.execute(
            "INSERT INTO effect VALUES (%s,%s,%s,%s,%s,%s)",
            (p, ref, key, receipt, Jsonb(data), digest(data)),
        )
    if old:
        require(old == (receipt,))
    else:
        db.execute(
            "INSERT INTO request9 VALUES(%s,%s,%s)", (actor, form["key"], receipt)
        )
    return receipt


def balances(events, paid):
    for code, (ref, bill) in LANES.items():
        if ref not in events and not (code == "N11" and "unit" in events):
            continue
        refs = (
            ["unit", "release", "invoice", "revision"]
            if code == "N11"
            else ["advance", "advance_bill", "earn"]
        )

        def total(k):
            return sum(money(events[r]["delta"].get(k, 0)) for r in refs if r in events)

        cash = paid.get(ref, 0)
        left = total("ar") - cash
        facts = events[ref]["cert"]["facts"] if ref in events else {}
        forecast = (
            events["revision"]["delta"]["forecast"]
            if ref == "release" and "revision" in events
            else facts.get("forecast")
        )
        age = (
            max(0, (date(2026, 12, 31) - date.fromisoformat(facts["due"])).days)
            if left
            else None
        )
        yield dict(
            age=age,
            code=code,
            revenue=total("revenue"),
            asset=total("asset"),
            ar=left,
            cash=cash,
            liability=total("liability"),
            due=facts.get("due"),
            expected=forecast if left else None,
            invoice=total("invoice"),
        )


def screen(db, p, actor):
    ctx = packet(db, p, actor)
    grant, root, rows, docs, events, certs, paid = ctx
    cards = []
    for ref, (cert, _) in certs.items():
        card = dict(cert=cert, event=events.get(ref), line=rows[cert["origin"]])
        cards.append(card)
        if ref in events:
            continue
        try:
            candidate = proposal(db, ctx, ref, actor)
            if grant[0]:
                card.update(
                    token=digest(candidate), key=uuid4().hex, preview=candidate["delta"]
                )
        except Conflict as e:
            card["error"] = str(e)
    controls = []
    if p == B and not grant[0]:
        controls = ct.screen(db, actor)["cards"]
    return dict(
        project=p,
        actor=actor,
        root=root,
        cards=cards,
        scope_version=grant[1],
        controls=controls,
        balances=list(balances(events, paid)),
    )

"""All report money is in piastres. The only writable objects are local receipts and snapshots."""

import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.timezone import now

from apps.access_control.policies import Action
from apps.budgets.policies import BudgetPermission, has_budget_permission
from apps.projects.models import Project
from tests.c05_03.source import allowed, check, digest, query, seal, serial


def at(raw):
    return datetime.fromisoformat(raw)


def compute(s):
    """Fail closed on a missing witness. A forecast never implies a stock issue."""
    order, src, actual = s["order"], s["source"], s["actual"]
    basis = order["basis"]
    (row,) = basis["rows"]
    cutoff = at(s["cut"])
    check(
        basis["eligible"]
        and basis["kind"] == "GOODS"
        and basis["authority"]
        and basis["order_digest"]
        and basis["project"] == s["project"]
        and src["projects"] == [s["project"]]
        and basis["currency"] == s["currency"] == src["currency"]
        and order["item"] == row["node"] == src["destinations"]["CR-A"]
        and row["unit"] == "EA"
        and basis["supplier"]
        and row["code"]
    )
    check(
        actual["basis"] == s["corrected"]["effect"]
        and actual["balance"] == s["corrected"]["after"]
        and actual["amount"] == sum(actual["balance"].values())
        and src["proof"]
        == s["corrected"]["origin"]["proof"]
        == s["move"]["origin"]["proof"]
        and at(s["move"]["approved"]) < at(s["corrected"]["approved"]) <= cutoff
        and s["maker"] != s["manager"]
    )
    link = dict(
        project=s["project"],
        supplier=basis["supplier"],
        currency=s["currency"],
        authority=basis["authority"],
        line=row["line"],
        node=row["node"],
        record=basis["record"],
        unit=row["unit"],
        digest=basis["order_digest"],
    )
    # This contract admits exactly one cancellation certificate per order line.
    (cancel,) = s["cancellations"]
    paid, stock, need, plan = (s[k] for k in ("paid", "stock", "need", "plan"))
    check(
        s["mandate"]
        == dict(
            company=s["company"],
            project=s["project"],
            owner=s["owner"],
            alias=src["owner"],
            proof=src["proof"],
            task=order["task"],
            approved=s["manager"],
            reference="SCOPE-A/1",
        )
        and order["company"] == s["company"] == "SYN-N"
        and order["review"]
        and order["revision"]
    )
    check(
        set(s["budget"]) == {"original", "effective"}
        and s["budget"]["original"]["id"] != s["budget"]["effective"]["id"]
        and at(s["budget"]["original"]["effective"])
        < at(s["budget"]["effective"]["effective"])
    )
    check(
        src["basis"] in actual["members"]
        and s["move"]["effect"] in actual["members"]
        and s["corrected"]["before"]
        == s["move"]["after"]
        == s["moved"]["actual"]["balance"]
        and s["moved"]["actual"]["basis"] == s["move"]["effect"]
        and at(s["move"]["approved"])
        <= at(s["moved"]["cut"])
        <= at(s["corrected"]["approved"])
    )
    independent = dict(
        project=s["project"],
        node=row["node"],
        currency=s["currency"],
        material=row["code"],
        unit=row["unit"],
    )
    for witness in [cancel, paid, stock, need, plan]:
        unattributed = witness is need or (witness is paid and paid["paid"] == 0)
        check(
            witness["link"] == (independent if unattributed else link)
            and witness["actor"] == s["manager"]
            and witness["ref"]
            and at(witness["approved"]) <= cutoff
        )
    check(
        cancel["reason"]
        and stock["consumed"] == 0
        and stock["basis"]
        and need["evidence"]
    )
    check(
        plan["covers"] == [stock["ref"], row["line"], need["ref"]]
        and len(set(plan["covers"])) == 3
    )
    check(
        all(
            type(v) is int
            for v in (cancel["qty"], need["qty"], need["price"], paid["paid"])
        )
    )
    price = int(row["price"]) * 100
    check(price > 0 and need["price"] > 0 and need["qty"] > 0)
    lots = {}
    documents = {d["version"]: d for d in basis["receipts"]}
    for part in row["receipts"]:
        key = part["version"]
        doc = documents[key]
        check(
            key not in lots
            and doc["status"] == "ACCEPTED"
            and doc["digest"] == part["digest"]
            and doc["receipt"] == part["receipt"]
            and doc["history"][-1]["version"] == key
            and at(doc["history"][-1]["time"]) <= at(cancel["approved"]) <= cutoff
        )
        lots[key] = int(part["accepted"])
    check(
        lots == stock["lots"]
        and lots.keys() == documents.keys()
        and len(lots) == len(order["allocated"]) == len(basis["receipts"])
    )
    accepted = sum(lots.values())
    check(accepted == int(row["accepted"]) and min(lots.values()) > 0)
    before = int(row["ordered"]) - accepted
    check(0 < cancel["qty"] <= before)
    # An invoice allocates the receipt; never subtract it again from the order.
    billed = {
        origin: (Decimal(qty), Decimal(amount) * 100)
        for origin, qty, amount in order["allocated"]
    }
    check(billed == {origin: (qty, qty * price) for origin, qty in lots.items()})
    check(
        order["stamp"]
        and order["receipt"] == paid["receipt"]
        and order["invoice"] == paid["invoice"]
        and order["due"] * 100 == accepted * price
        and 0 <= paid["paid"] <= order["due"]
    )
    opened = (before - cancel["qty"]) * price
    extra = need["qty"] * need["price"] * 100
    etc = accepted * price + opened + extra
    eac = actual["amount"] + etc
    report = dict(
        actual=actual["amount"],
        before=before * price,
        open=opened,
        stock=accepted * price,
        extra=extra,
        etc=etc,
        eac=eac,
        paid=paid["paid"] * 100,
        due=(order["due"] - paid["paid"]) * 100,
    )
    for label, budget in s["budget"].items():
        check(
            budget["revision"]
            and budget["fingerprint"]
            and at(budget["effective"]) <= cutoff
            and set(budget["items"]) == set(src["destinations"].values())
            and sum(v[1] for v in budget["items"].values()) == budget["amount"]
        )
        report[label] = budget["amount"]
        report[label + "_delta"] = eac - budget["amount"]
        report[label + "_actual"] = actual["amount"] - budget["amount"]
    return report


def authorize(actor, s):
    if not (
        allowed(actor, [s["project"], s["other"]])
        and has_budget_permission(actor, s["project"], BudgetPermission.VIEW_APPROVED)
        and Project.objects.filter(pk=s["project"], owner_party_id=s["owner"]).exists()
        and actor.pk in (s["manager"], s["maker"])
    ):
        raise PermissionDenied


def load(actor, rev, *, historical=False):
    query("SELECT cb_lock()")
    rows = query("SELECT body,stamp,enabled FROM cb_basis WHERE rev=%s", [rev])
    if not rows:
        raise PermissionDenied
    raw, stamp, active = rows[0]
    s = json.loads(bytes(raw))
    authorize(actor, s)
    check(seal(s) == stamp and s["plan"]["revision"] == rev and at(s["cut"]) <= now())
    check(active or historical, "سند غير سارٍ")
    return s, stamp


def events(rev):
    rows = query("SELECT phase,body,stamp FROM cb_event WHERE rev=%s", [rev])
    result = {}
    for phase, raw, stamp in rows:
        check(digest(bytes(raw)) == stamp)
        result[phase] = json.loads(bytes(raw))
    return result


def next_revision():
    return query("SELECT coalesce(max(rev),0)+1 FROM cb_event WHERE phase='approve'")[
        0
    ][0]


def report(s):
    try:
        return compute(s)
    except (IndexError, KeyError, ValueError, TypeError, ArithmeticError):
        return None


@transaction.atomic
def save(actor, data):
    rev, phase = int(data["rev"]), data["phase"]
    check(1 <= rev <= 3)
    s, stamp = load(actor, rev)
    check(
        data["stamp"] == stamp
        and data["project"] == s["project"]
        and data["owner"] == s["owner"]
    )
    check(phase in ("prepare", "approve") and 0 < len(data["reason"].strip()) <= 200)
    duty, action = (
        ("maker", Action.COST_PREPARE)
        if phase == "prepare"
        else ("manager", Action.COST_APPROVE_ALLOCATE)
    )
    if actor.pk != s[duty] or not allowed(actor, [s["project"]], action):
        raise PermissionDenied
    key = UUID(data["key"])
    signature = seal([actor.pk, {k: v for k, v in data.items() if k != "key"}])
    old = query("SELECT signature,receipt FROM cb_request WHERE token=%s", [key])
    if old:
        check(old[0][0] == signature)
        return str(old[0][1])
    seen = events(rev)
    if phase in seen:
        record = seen[phase]
        check(record["signature"] == signature)
    else:
        check(
            next_revision() == rev
            and phase == ("approve" if "prepare" in seen else "prepare")
        )
        if seen:
            check(seen["prepare"]["source"] == stamp)
        prior = digest(serial(seen["prepare"])) if seen else ""
        check(data["prior"] == prior)
        amounts = report(s)
        check(
            amounts is not None and data["eac"] == str(amounts["eac"]),
            "توقع غير متاح أو مكرر",
        )
        record = dict(
            source=stamp,
            prior=prior,
            report=amounts,
            version=rev,
            signature=signature,
            reason=data["reason"],
            phase=phase,
            actor=actor.pk,
            receipt=str(uuid4()),
            at=now().isoformat(),
            cut=s["cut"],
        )
    query(
        "SELECT cb_record(%s,%s,%s,%s,%s,%s,%s)",
        [rev, phase, actor.pk, serial(record), UUID(record["receipt"]), key, signature],
    )
    return record["receipt"]

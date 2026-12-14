"""Retrospective EVM for the commissioned synthetic profile. Money in piastres."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from tests.c08_01.service import digest as plan_digest


def require(ok):
    if not ok:
        raise ValueError("دليل ناقص أو متعارض")


def raw(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def seal(obj):
    return sha(raw(obj))


def basis(bundle):
    plan = bundle["time"]
    proposal, review, approval = plan["history"]
    p = proposal["payload"]
    require(
        plan["project"] == plan["source"]["project"] == "P"
        and plan_digest([plan["edition"], plan["source"]])
        == plan["source_id"]
        == p["source_id"]
    )
    require(
        [x["action"] for x in plan["history"]] == ["submit", "review", "approve"]
        and len({x["actor"] for x in plan["history"]}) == 3
        and review["payload"]
        == approval["payload"]
        == dict(proposal=proposal["seq"], version=plan_digest(p))
    )
    cost = bundle["cost"]
    s = cost["packet"]
    source = s["source"]
    prepare, approved = (cost["events"][k] for k in ("prepare", "approve"))
    require(
        cost["stamp"]
        == hashlib.sha256(
            json.dumps(s, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == approved["source"]
        == prepare["source"]
    )
    require(
        approved["version"] == prepare["version"] == 1
        and approved["phase"] == "approve"
        and prepare["phase"] == "prepare"
        and approved["actor"] == s["manager"] != s["maker"] == prepare["actor"]
        and approved["receipt"]
        and approved["prior"] == seal(prepare)
        and approved["report"] == prepare["report"]
        and approved["cut"] == s["cut"] == prepare["cut"]
    )
    link = bundle["map"]
    require(
        link["company"] == s["company"]
        and link["owner"] == s["owner"]
        and link["project"] == s["project"]
        and source["projects"] == [s["project"]]
        and link["currency"] == s["currency"] == source["currency"] == "EGP"
        and link["plan"] == approval["receipt"]
        and link["valuation"] == approved["receipt"]
        and link["schedule"] == plan["project"]
        and link["time_hash"] == seal(plan)
        and link["cost_hash"] == seal(cost)
    )
    when = datetime.fromisoformat
    require(
        when(approval["created"])
        <= when(s["cut"])
        <= when(prepare["at"])
        <= when(approved["at"])
        <= when(link["known"])
        and link["from"] <= source["date"] <= link["until"][:10]
        and when(link["until"]) <= when(link["known"])
    )
    base = s["budget"]["original"]
    require(
        link["baseline"] == base["fingerprint"]
        and base["id"] != s["budget"]["effective"]["id"]
    )
    ids = source["destinations"]
    require(
        link["nodes"] == {"W1": ids["CR-A"], "W2": ids["CR-B"]}
        and len(set(ids.values())) == 2
        and set(base["items"]) == set(ids.values())
    )
    rows = p["plan"]["rows"]
    require(
        link["activities"]
        == {k: r["item"] for k, r in rows.items()}
        == dict(A="W1", B="W1", C="W2", D="W2")
    )
    profile = link["profile"]
    require(set(profile) == {"A", "B1", "B2", "C1", "C2", "D"})
    by_item = {w: 0 for w in link["nodes"]}
    planned = by_item.copy()
    for name, (stamp, part) in profile.items():
        row = rows[name[0]]
        require(
            row["start"] <= stamp <= row["finish"] and type(part) is int and part > 0
        )
        by_item[row["item"]] += part
        if when(stamp).replace(tzinfo=when(link["until"]).tzinfo) <= when(
            link["until"]
        ):
            planned[row["item"]] += part
    require(by_item == dict(W1=100, W2=100))
    require(
        set(link["weights"]) == set(by_item)
        and all(type(w) is int and w > 0 for w in link["weights"].values())
        and sum(link["weights"].values()) == 100
    )
    values = {w: base["items"][node][1] for w, node in link["nodes"].items()}
    report = approved["report"]
    require(
        sum(values.values()) == base["amount"] == report["original"]
        and report["actual"]
        == s["actual"]["amount"]
        == sum(s["actual"]["balance"].values())
        and report["eac"] == report["actual"] + report["etc"]
        and report["etc"] == report["stock"] + report["open"] + report["extra"]
    )
    proof = bundle["evidence"]
    require(proof["day"] == link["until"][:10] and proof["unit"] == "م²")
    for k, stage, unit, ref in (
        ("measurement", "A", "م²", "SURVEY-A-13"),
        ("acceptance", "C1", "مرحلة", "STAGE-C1-13"),
    ):
        cert = proof[k]
        require(
            cert["ref"] == ref
            and cert["project"] == link["project"]
            and cert["plan"] == link["plan"]
            and cert["node"] == link["nodes"][link["activities"][stage[0]]]
            and cert["activity"] == stage[0]
            and cert["stage"] == stage
            and cert["version"] == 1
            and cert["verified_by"] == review["actor"]
            and cert["day"] == proof["day"]
            and cert["unit"] == unit
            and cert["amount"] == profile[stage][1]
        )
    return values, planned, report


def assess(bundle, entry):
    values, planned, r = basis(bundle)
    profile = bundle["map"]["profile"]
    proof = bundle["evidence"]
    require(
        entry["day"] == proof["day"] == bundle["map"]["until"][:10]
        and entry["quantity"] == proof["quantity"] == proof["measurement"]["amount"]
        and entry["stages"] == proof["stages"] == [proof["acceptance"]["stage"]]
        and proof["activity_log"] == bundle["time"]["source"]["actual"]["A"]["origin"]
        and proof["delay"]["node"] == "B"
        and proof["delay"]["hours"] > 0
        and proof["delay"]["origin"]
        in {
            x["origin"]
            for x in bundle["time"]["source"]["links"]
            if x["activity"] == "B"
        }
    )
    require(
        all(
            entry[k].strip()
            for k in ("work", "crew", "plant", "delivery", "weather", "obstacle")
        )
    )
    actual = dict(W1=entry["quantity"], W2=sum(profile[n][1] for n in entry["stages"]))

    def weighted(progress, weights):
        return sum(progress[k] * weights[k] for k in values)

    pv, ev = [weighted(x, values) // 100 for x in (planned, actual)]
    ac = r["actual"]
    return dict(
        pv=pv,
        ev=ev,
        ac=ac,
        etc=r["etc"],
        eac=r["eac"],
        sv=ev - pv,
        cv=ev - ac,
        planned=planned,
        actual=actual,
        bac=sum(values.values()),
        current=r["effective"],
        budget_percent=str(
            (Decimal(ev) * 100 / sum(values.values())).quantize(Decimal("0.01"))
        ),
        custom_percent=str(Decimal(weighted(actual, bundle["map"]["weights"])) / 100),
        planned_percent=str(
            (Decimal(pv) * 100 / sum(values.values())).quantize(Decimal("0.01"))
        ),
        custom_planned=str(Decimal(weighted(planned, bundle["map"]["weights"])) / 100),
        activity=dict(A=entry["quantity"], B=0, C=actual["W2"], D=0),
    )

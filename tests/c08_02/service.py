"""Serial, one-cut progress journal. No commands for external release."""

from datetime import datetime, timezone
import json
from base64 import b64decode
from uuid import UUID
from django.core.exceptions import PermissionDenied
from django.db import connection
from tests.c08_01.service import digest, plans
from .domain import assess, basis, raw, require, seal, sha

FLOW = {
    "bind": "manager",
    "log": "engineer",
    "review": "technical",
    "edit": "engineer",
    "check": "technical",
    "approve": "manager",
}
NOTES = ("work", "crew", "plant", "delivery", "obstacle", "weather")


def rows(sql, *args):
    with connection.cursor() as db:
        db.execute(sql, args)
        return db.fetchall() if db.description else []


def read_json(value):
    return json.loads(value) if isinstance(value, str) else value


def scoped(b):
    # Keep the upstream seal as a pointer. Do not export cross-project analyses.
    cost = b["cost"]
    fields = (
        "project",
        "company",
        "currency",
        "owner",
        "cut",
        "budget",
        "source",
        "actual",
    )
    return b | {"cost": cost | {"packet": {k: cost["packet"][k] for k in fields}}}


def current(actor, project):
    if not actor.is_authenticated or project != "P":
        raise PermissionDenied
    src = rows(
        "SELECT body,stamp,enabled FROM ep_source WHERE project=%s FOR UPDATE", project
    )
    rights = rows(
        """SELECT r.duty FROM ep_right r JOIN auth_user u ON r.actor=u.username
      WHERE u.id=%s AND r.project=%s AND r.active AND u.is_active FOR SHARE OF r,u""",
        actor.pk,
        project,
    )
    if not rights:
        raise PermissionDenied
    ((body, stamp, enabled),) = src
    require(enabled and sha(bytes(body)) == stamp)
    bundle = json.loads(bytes(body))
    basis(bundle)
    documents(bundle)
    t = bundle["time"]
    ((edition, src_data),) = rows("SELECT edition,data FROM ep_plan()")
    require(digest([edition, read_json(src_data)]) == t["source_id"])
    history = [
        dict(
            seq=n,
            actor=a,
            action=k,
            receipt=r,
            payload=read_json(p),
            created=d.isoformat(),
        )
        for n, a, k, r, p, d in rows(
            "SELECT seq,actor,action,receipt,payload,created FROM journal WHERE project=%s ORDER BY seq",
            project,
        )
    ]
    for item in history:
        item["created"] = (
            datetime.fromisoformat(item["created"]).astimezone(timezone.utc).isoformat()
        )
    for item in t["history"]:
        require(
            datetime.fromisoformat(item["created"]).utcoffset().total_seconds() == 0
        )
    require(history[:3] == t["history"])
    approved, _ = plans(dict(history=history))
    latest = approved[-1]
    require(
        any(
            h["action"] == "approve"
            and h["payload"]
            == dict(proposal=latest["seq"], version=digest(latest["payload"]))
            for h in history
        )
    )
    events = {}
    for stage, who, token, signature, receipt, data, check, at in rows(
        """SELECT stage,actor,token,signature,receipt,body,stamp,created
        FROM ep_entry WHERE project=%s ORDER BY created""",
        project,
    ):
        value = json.loads(bytes(data))
        require(check == sha(bytes(data)) and value["basis"] == stamp)
        events[stage] = dict(
            actor=who,
            key=str(token),
            signature=signature,
            receipt=str(receipt),
            body=value,
            stamp=check,
            at=at.isoformat(),
        )
    stage = next((k for k in FLOW if k not in events), None)
    return dict(
        bundle=bundle,
        stamp=stamp,
        events=events,
        stage=stage,
        duty=rights[0][0],
        can=FLOW.get(stage) == rights[0][0],
        time=latest["payload"],
        history=history,
        version=seal(
            [stamp, history[-1]["receipt"], {k: e["stamp"] for k, e in events.items()}]
        ),
    )


def documents(b):
    docs = b["evidence"]["docs"]
    require(set(docs) == {"A-13", "B-13"})
    for ref, d in docs.items():
        require(
            ref == d["ref"]
            and d["source"]
            and d["project"] == b["map"]["project"]
            and d["day"] == b["evidence"]["day"]
            and d["activity"] == ref[0]
            and d["scope"] == "W1"
            and sha(b64decode(d["data"], validate=True)) == d["stamp"]
        )
    delay = b["evidence"]["delay"]
    note = b64decode(docs["B-13"]["data"]).decode()
    require(
        delay["document"] == "B-13"
        and delay["origin"] == "P-DEL7"
        and delay["hours"] == 2
        and delay["reason"]
        and delay["reason"] in note
        and delay["owner"]
        and delay["owner"] in note
    )
    return docs


def drafts(b, entry, metrics):
    out = {}
    for period, start in (
        ("daily", "2026-12-13"),
        ("weekly", "2026-12-13"),
        ("monthly", "2026-12-01"),
    ):
        prior = b["previous"][period]
        require(
            prior["project"] == b["map"]["project"]
            and prior["end"] < start <= entry["day"]
            and prior["ref"]
            and prior["verified_by"]
            and not prior["stages"]
            and prior["quantity"] == 0
        )
        out[period] = dict(
            start=start,
            end=entry["day"],
            previous=prior,
            change=entry["quantity"] - prior["quantity"],
            added=entry["stages"],
            diary=entry,
            comment=entry["work"],
            cumulative=metrics,
        )
    return out


def act(state, actor, form):
    data = form.copy()
    stage = data.pop("stage")
    key = str(UUID(data.pop("key")))
    version = data.pop("version")
    require(stage in FLOW)
    if FLOW[stage] != state["duty"]:
        raise PermissionDenied
    log = state["events"]
    signature = seal([actor.username, stage, version, data])
    reused = rows("SELECT receipt::text FROM ep_key WHERE token=%s", key)
    if reused:
        require(stage in log and log[stage]["receipt"] == reused[0][0])
    if stage in log:
        event = log[stage]
        require(event["signature"] == signature)
        if not reused:
            rows("INSERT INTO ep_key VALUES (%s,%s)", key, event["receipt"])
        return event["receipt"]
    require(
        stage == state["stage"]
        and version == state["version"]
        and len(state["history"]) == 3
    )
    b = state["bundle"]
    docs = documents(b)
    value = dict(
        basis=state["stamp"],
        version=version,
        prior={k: e["stamp"] for k, e in log.items()},
    )
    if stage == "log":
        require(set(data) == set(NOTES) | {"day", "quantity", "phase"})
        data["quantity"] = int(data["quantity"])
        data["stages"] = [data.pop("phase")]
        assess(b, data)
        value.update(diary=data, attachments={k: d["stamp"] for k, d in docs.items()})
    elif stage == "edit":
        reports = log["review"]["body"]["reports"]
        require(
            set(data) == set(reports)
            and all(v.strip() and len(v) <= 240 for v in data.values())
        )
        value["reports"] = {
            k: report | dict(comment=data[k]) for k, report in reports.items()
        }
    else:
        require(
            set(data) == {"reason"}
            and data["reason"].strip()
            and len(data["reason"]) <= 240
        )
        value.update(data)
        if stage == "bind":
            value["mapping"] = b["map"]
        else:
            entry = log["log"]["body"]["diary"]
            metrics = assess(b, entry)
            reports = drafts(b, entry, metrics)
            if stage != "review":
                edited = log["edit"]["body"]["reports"]
                require(
                    all(
                        edited[k] | dict(comment=v["comment"]) == v
                        for k, v in reports.items()
                    )
                )
                reports = edited
            value.update(metrics=metrics, reports=reports)
            if stage == "approve":
                require(log["check"]["body"]["reports"] == reports)
                value.update(source=scoped(b), approval_scope="internal")
    ((receipt,),) = rows(
        """INSERT INTO ep_entry(project,stage,actor,token,signature,body)
       VALUES('P',%s,%s,%s,%s,%s) RETURNING receipt""",
        stage,
        actor.username,
        key,
        signature,
        raw(value),
    )
    rows("INSERT INTO ep_key VALUES (%s,%s)", key, receipt)
    return str(receipt)

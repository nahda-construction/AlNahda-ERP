"""Only the disposable web process invokes these commands, inside one atomic block."""

from datetime import date
from hashlib import sha256
import json
from uuid import UUID
from django.core.exceptions import PermissionDenied
from django.utils.timezone import now
from apps.projects.models import Party, Project, WorkNode
from apps.contracts.models import OwnerContract, ContractRevision, ContractComponent
from apps.contracts.services import approve_revision
from tests.c05_01.domain import raw, stamp, sql, require, bill

CHECKS = {"contract", "rights", "scope", "budget", "schedule", "permit"}


def verify(k, s):
    require(s["code"] == k and len(s["history"]) == 2)
    for v, h in enumerate(s["history"], 1):
        q = h["quote"]
        doc = q["attachment"]
        require(
            h["seal"] == stamp(q)
            and q["owner"] == s["history"][0]["quote"]["owner"]
            and q["version"] == v
            and q["id"] == f"CLIENT-{k}/{v}"
            and q["opportunity"] == "LEAD-" + k
            and q["client"] == "CLIENT-" + k
            and doc["id"] == "DOC-" + q["id"]
            and doc["content"]
            and sha256(doc["content"].encode()).hexdigest() == doc["sha"]
        )
    seal = h["seal"]
    grant = s["authority"]
    mandate = s["mandate"]
    require(
        grant["grant"] == "APPROVE-" + k
        and grant["manager"] == "SALES-MANAGER"
        and mandate
        == dict(
            id="MANDATE-" + k,
            client=q["client"],
            owner=q["owner"],
            rep="CLIENT-REP-" + k,
        )
    )
    require(
        [(e["event"], e["by"], e["seal"]) for e in s["proof"]]
        == [
            ("approved", grant["manager"], seal),
            ("sent", "SALES", seal),
            ("accepted", mandate["rep"], seal),
        ]
    )
    approved, sent, accepted = [date.fromisoformat(e["at"]) for e in s["proof"]]
    require(
        date.fromisoformat(grant["start"])
        <= approved
        <= date.fromisoformat(grant["end"])
        and approved < sent < accepted <= date.fromisoformat(s["start"]) <= now().date()
    )
    require(
        s["survey"]["opportunity"] == q["opportunity"]
        and q["template"]["approved"]
        and all(
            q[f]
            for f in ("scope", "excluded", "days", "method", "fee", "payment", "title")
        )
        and q["currency"] == "EGP"
    )
    require(
        set(s["ready"]) <= CHECKS
        and all(d == dict(id=n + "-" + k, seal=seal) for n, d in s["ready"].items())
    )
    require(
        Party.objects.filter(
            pk=q["owner"], code="OWNER-" + k, identity_kind="EXTERNAL", active=True
        ).exists()
    )
    require(
        q["template"]["id"] == "FINISH/1"
        and q["template"]["approved"] == "LIBRARY/1"
        and [(item[0], item[2]) for item in q["template"]["items"]]
        == [("W1", "م²"), ("W2", "م²")]
        and [
            (line["id"], line["node"], line["method"], line["unit"])
            for line in q["lines"]
        ]
        == [("E1", "W1", "UNIT_PRICE", "م²"), ("E2", "W2", "LUMP_SUM", "%")]
        and all(line["price"] > 0 and line["quantity"] == 100 for line in q["lines"])
    )
    return q


def state(user, k):
    if not user.is_authenticated:
        raise PermissionDenied
    sql("SELECT co_guard(%s,%s)", k, user.pk)
    rights = sql(
        """SELECT duty FROM co_right JOIN auth_user ON actor=id
        WHERE code=%s AND actor=%s AND active AND is_active""",
        k,
        user.pk,
    )
    if not rights:
        raise PermissionDenied
    ((body, seal),) = sql(
        "SELECT body,seal FROM co_offer WHERE code=%s AND issuer='co_issuer'", k
    )
    source = json.loads(bytes(body))
    require(stamp(source) == seal)
    q = verify(k, source)
    events = {}
    for action, actor, signature, body, digest, receipt in sql(
        "SELECT action,actor,signature,body,stamp,receipt FROM co_event WHERE code=%s ORDER BY recorded",
        k,
    ):
        data = json.loads(bytes(body))
        require(stamp(data) == digest and data["source"] == seal)
        events[action] = dict(
            actor=actor,
            signature=signature,
            data=data,
            stamp=digest,
            receipt=str(receipt),
        )
    return dict(
        code=k,
        source=source,
        q=q,
        seal=seal,
        version=stamp(q),
        events=events,
        duty=rights[0][0],
        missing=sorted(CHECKS - set(source["ready"])),
        cut=stamp([seal, [e["stamp"] for e in events.values()]]),
    )


def publish(s, user, amend):
    q = s["q"]
    src = s["source"]
    k = s["code"]
    start = date.fromisoformat(src["start"])
    lines = {r["id"]: dict(r) for r in q["lines"]}
    require(len(q["lines"]) == 2 and set(lines) == {"E1", "E2"})
    if amend:
        prior = s["events"]["activate"]["data"]["result"]
        project = Project.objects.get(
            pk=prior["project"], owner_party_id=q["owner"], status="ACTIVE"
        )
        contract = OwnerContract.objects.select_for_update().get(
            project=project, pk=prior["contract"], status="ACTIVE"
        )
        old = bill(project)
        require(old == prior and old["version"] == 1)
        a = src["annex"]
        valid = date.fromisoformat(a["from_date"])
        require(
            a["id"] == "ADD-" + k
            and a["base"] == s["version"]
            and a["signed_by"] == src["mandate"]["rep"]
            and a["owner"] == q["owner"]
            and stamp(a) == src["annex_seal"]
            and start < valid <= now().date()
            and a["component"] == "E1"
            and a["price"] > 0
        )
        start = valid
        lines["E1"]["price"] = a["price"]
        nodes = old["nodes"]
        for code, node in nodes.items():
            require(
                WorkNode.objects.filter(
                    pk=node, project=project, code=code, status="ACTIVE"
                ).exists()
            )
    else:
        project = Project.objects.create(
            code="JOB-" + k, name=q["title"], owner_party_id=q["owner"], status="ACTIVE"
        )
        contract = OwnerContract.objects.create(project=project, code="MAIN-" + k)
        scope = WorkNode.objects.create(
            project=project, code="S", name=q["scope"], node_type="SCOPE"
        )
        nodes = {}
        for code, title, unit in q["template"]["items"]:
            n = WorkNode.objects.create(
                project=project,
                parent=scope,
                parent_type="SCOPE",
                code=code,
                node_type="ITEM",
                name=title,
                unit=unit,
            )
            nodes[code] = str(n.pk)
    revision = ContractRevision.objects.create(
        contract=contract, revision_no=2 if amend else 1, valid_from=start
    )
    outputs = {}
    for code, line in lines.items():
        key = "unit_price" if code == "E1" else "stage_amount"
        price = {key: line["price"]}
        component = ContractComponent.objects.create(
            revision=revision,
            component_code=code,
            name=line["node"],
            pricing_method=line["method"],
            **price,
        )
        outputs[code] = dict(
            id=code,
            version=1,
            limit=line["quantity"],
            method=line["method"],
            unit=line["unit"],
            component=str(component.pk),
            node=nodes[line["node"]],
            **price,
        )
    service = ContractComponent.objects.create(
        revision=revision,
        component_code="MGMT",
        name=q["fee"],
        pricing_method="COST_PLUS",
        fee_rate=q["management_rate"],
    )
    revision = approve_revision(revision.pk, approved_by=user)
    record = dict(
        project=str(project.pk),
        contract=str(contract.pk),
        revision=str(revision.pk),
        version=revision.revision_no,
        owner=q["owner"],
        start=start.isoformat(),
        approved=revision.approved_at.isoformat(),
        by=user.pk,
        currency=q["currency"],
        lines=outputs,
        service=str(service.pk),
        nodes=nodes,
        template=q["template"]["id"],
        offer=s["version"],
        annex=src["annex_seal"] if amend else None,
    )
    sql(
        "INSERT INTO co_bill(project,revision,body) VALUES(%s,%s,%s)",
        project.pk,
        revision.pk,
        raw(record),
    )
    require(bill(project) == record)
    return record


def act(s, user, d):
    key = UUID(d.pop("key"))
    action = d["action"]
    require(action in ("convert", "except", "activate", "amend"))
    if s["duty"] != ("convert" if action == "convert" else "manager"):
        raise PermissionDenied
    require(
        set(d) == {"action", "seal", "version", "reason", "cut"}
        and d["seal"] == s["seal"]
        and d["version"] == s["version"]
    )
    reason = d["reason"].strip()
    require(
        (action == "except" and 1 <= len(reason) <= 240)
        or (action != "except" and not reason)
    )
    events = s["events"]
    signature = stamp([user.pk, d])
    prior = sql("SELECT receipt FROM co_retry WHERE token=%s", key)
    if action in events:
        e = events[action]
        require(
            e["signature"] == signature
            and (not prior or str(prior[0][0]) == e["receipt"])
        )
        if not prior:
            sql("INSERT INTO co_retry VALUES(%s,%s)", key, e["receipt"])
        return e["receipt"]
    require(not prior and d["cut"] == s["cut"])
    if action == "convert":
        require(not events)
        result = dict(offer=s["q"], proof=s["source"]["proof"], status="PENDING")
    else:
        require(
            "convert" in events
            and events["convert"]["data"]["result"]["offer"] == s["q"]
        )
        if action == "except":
            require(s["missing"] == ["permit"] and "activate" not in events)
            result = dict(document="permit", reason=reason)
        elif action == "activate":
            require(
                not s["missing"] or (s["missing"] == ["permit"] and "except" in events)
            )
            result = publish(s, user, False)
        else:
            require("activate" in events)
            result = publish(s, user, True)
    data = dict(
        action=action,
        actor=user.pk,
        source=s["seal"],
        cut=s["cut"],
        result=result,
        recorded=now(),
        previous={k: e["receipt"] for k, e in events.items()},
    )
    ((receipt,),) = sql(
        """INSERT INTO co_event(code,action,actor,signature,body)
        VALUES(%s,%s,%s,%s,%s) RETURNING receipt""",
        s["code"],
        action,
        user.pk,
        signature,
        raw(data),
    )
    sql("INSERT INTO co_retry VALUES(%s,%s)", key, receipt)
    return str(receipt)

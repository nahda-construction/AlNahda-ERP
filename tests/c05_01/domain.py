"""BOQ quantities are integers in this fixture, shares are whole percentages."""

from decimal import Decimal
from hashlib import sha256
import json
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.utils.timezone import now
from apps.budgets.reads import budget_page, budget_resources
from apps.budgets.policies import BudgetPermission, has_budget_permission
from apps.contracts.models import ContractRevision
from apps.projects.models import Project


def raw(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")
    ).encode()


def stamp(obj):
    return sha256(raw(obj)).hexdigest()


def require(condition):
    if not condition:
        raise ValueError("تعارض في الدليل أو الكمية")


def sql(query, *args):
    with connection.cursor() as c:
        c.execute(query, args)
        return c.fetchall() if c.description else []


def bill(project):
    ((body, seal),) = sql(
        "SELECT body,stamp FROM tm_source WHERE project=%s", project.pk
    )
    s = json.loads(bytes(body))
    rev = ContractRevision.objects.get(contract__project=project, status="APPROVED")
    require(
        stamp(s) == seal
        and s["project"] == str(project.pk)
        and s["owner"] == str(project.owner_party_id)
        and s["contract"] == str(rev.contract_id)
        and s["revision"] == str(rev.pk)
        and rev.contract.status == "ACTIVE"
        and rev.approved_at <= now()
        and s["approved"] == rev.approved_at.isoformat()
        and s["by"] == rev.approved_by_id
        and rev.valid_from <= now().date()
        and s["start"] == rev.valid_from.isoformat()
        and s["currency"] == "EGP"
        and str(rev.components.get(component_code="MGMT").pk) == s["service"]
    )
    for code, method, unit in [("E1", "UNIT_PRICE", "م²"), ("E2", "LUMP_SUM", "%")]:
        component = rev.components.get(component_code=code)
        line = s["lines"][code]
        require(
            line["component"] == str(component.pk)
            and line["method"] == component.pricing_method == method
            and line["unit"] == unit
            and line["id"] == code
            and line["version"] == 1
            and line["limit"] == 100
            and component.unit_price == line.get("unit_price")
            and component.stage_amount == line.get("stage_amount")
        )
    return s


def budget(user, project, cut):
    page = budget_page(user, project.pk, at=cut, page_size=2)
    v = page["version"]
    if not v:
        return None
    require(
        v["project_id"] == str(project.pk)
        and v["fingerprint"]
        and v["status"] == "APPROVED"
        and v["effective_at"] <= cut
    )
    items = list(page["items"])
    for i in range(2, (page["total"] + 1) // 2 + 1):
        more = budget_page(
            user,
            project.pk,
            v["id"],
            at=cut,
            page=i,
            page_size=2,
            revision=v["revision"],
        )
        require(more["version"]["fingerprint"] == v["fingerprint"])
        items.extend(more["items"])
    require(len(items) == page["total"] == len({x["id"] for x in items}))
    for row in items:
        if row["method"] == "RESOURCE":
            resources = budget_resources(
                user, project.pk, v["id"], row["id"], revision=v["revision"]
            )
            for number in range(2, (resources["total"] + 49) // 50 + 1):
                extra = budget_resources(
                    user,
                    project.pk,
                    v["id"],
                    row["id"],
                    page=number,
                    revision=v["revision"],
                )
                resources["items"].extend(extra["items"])
            require(
                resources["total"]
                == len(resources["items"])
                == len({r["id"] for r in resources["items"]})
            )
            row["resources"] = resources["items"]
    total = page["totals"]["economic_budget_total"]
    require(total == sum(x["amount"] for x in items))
    return dict(
        version=v, original=page["baseline"]["original"], items=items, total=total
    )


def state(user, code):
    if not user.is_authenticated or code not in ("A", "B"):
        raise PermissionDenied
    sql("SELECT tm_guard()")
    project = Project.objects.get(code="DEMO-" + code, status="ACTIVE")
    p = project.pk
    ((parent,),) = sql("SELECT parent FROM tm_scope WHERE project=%s FOR UPDATE", p)
    rights = sql(
        """SELECT r.duty FROM tm_right r JOIN auth_user u ON u.id=r.actor
 JOIN access_control_projectaccess a ON a.user_id=u.id AND a.project_id=r.project
 WHERE r.project=%s AND u.id=%s AND r.active AND u.is_active AND a.active
 AND ((r.duty='library' AND a.role='MANAGER') OR (r.duty='copy' AND a.role='OPERATOR'))
 FOR SHARE OF r""",
        p,
        user.pk,
    )
    if not rights or not has_budget_permission(user, p, BudgetPermission.VIEW_APPROVED):
        raise PermissionDenied
    sql("SELECT tm_stabilize(%s)", p)
    project.refresh_from_db()
    require(
        project.status == "ACTIVE"
        and sql(
            "SELECT 1 FROM projects_worknode WHERE id=%s AND project_id=%s AND node_type='SCOPE' AND status='ACTIVE'",
            parent,
            p,
        )
    )
    library = sql("""SELECT t.version,t.approved_by,t.approved_at,l.item,l.title,l.unit
 FROM tm_template t JOIN tm_leaf l USING(version) ORDER BY version,item FOR UPDATE OF t""")
    copies = sql(
        """SELECT c.item,w.id,w.name,w.unit,c.version,l.title,w.parent_id,w.project_id,w.status,w.node_type,l.unit
 FROM tm_copy c JOIN projects_worknode w ON c.node=w.id JOIN tm_leaf l USING(version,item)
 WHERE c.project=%s ORDER BY c.item""",
        p,
    )
    require(
        all(
            r[6:10] == (parent, p, "ACTIVE", "ITEM") and r[3] == r[10] == "م²"
            for r in copies
        )
    )
    events = {}
    for action, receipt, signature, body, digest in sql(
        "SELECT action,receipt,signature,body,stamp FROM tm_event WHERE project=%s ORDER BY created",
        p,
    ):
        require(sha256(bytes(body)).hexdigest() == digest)
        events[action] = dict(
            receipt=str(receipt),
            signature=signature,
            stamp=digest,
            data=json.loads(bytes(body)),
        )
    source = bill(project) if code == "A" else None
    if source and copies:
        # Fix the cut only after waiting for a competing budget writer.
        sql(
            "SELECT budget_scope_read_lock(id) FROM budgets_budgetscope WHERE project_id=%s",
            p,
        )
    cut = now()
    economy = budget(user, project, cut) if source and copies else None
    token = stamp(
        [
            p,
            parent,
            library,
            copies,
            source,
            economy,
            [e["stamp"] for e in events.values()],
        ]
    )
    return dict(
        project=p,
        code=code,
        parent=parent,
        library=library,
        copies=copies,
        events=events,
        source=source,
        seal=stamp(source),
        cut=cut,
        budget=economy,
        token=token,
        duty=rights[0][0],
    )


def distribute(s, data, complete):
    source = s["source"]
    nodes = {r[0]: str(r[1]) for r in s["copies"]}
    require(set(nodes) == set("123") and data.pop("source") == s["seal"])
    lines = s["budget"]["items"]
    require({l["work_node_id"] for l in lines} == set(nodes.values()))
    for line in lines:
        node = line["snapshot"]["nodes"][0]
        require(
            node["id"] == line["work_node_id"]
            and node["unit"] == "م²"
            and node["node_type"] == "ITEM"
            and node["parent_id"] == str(s["parent"])
        )
    totals = {node: Decimal(0) for node in nodes.values()}
    parts = []
    remaining = {}
    for code, line in source["lines"].items():
        require(data.pop(code) == line["unit"])
        available = line["limit"]
        for key, node in nodes.items():
            require(data.pop(code + "node" + key) == node)
            amount = data.pop(code + key)
            require(amount.isascii() and amount.isdecimal() and len(amount) <= 3)
            n = int(amount)
            available -= n
            require(available >= 0)
            if n:
                value = (
                    Decimal(n) * line["unit_price"]
                    if code == "E1"
                    else Decimal(n) * line["stage_amount"] / line["limit"]
                )
                totals[node] += value
                parts.append(
                    dict(
                        line=code,
                        revision=line["version"],
                        unit=line["unit"],
                        allocated=n,
                        node=node,
                        value=value,
                    )
                )
        remaining[code] = available
    require(not data and (not complete or not any(remaining.values())))
    return dict(
        parts=parts,
        remaining=remaining,
        totals=totals,
        total=sum(totals.values()),
        service=source["service"],
    )


def act(user, s, data):
    key = UUID(data.pop("key"))
    token = data.pop("version")
    action = data.pop("action")
    p = s["project"]
    events = s["events"]
    allowed = (
        ("copy", "rename")
        if s["duty"] == "copy"
        else ("publish", "draft", "map1", "map2", "map3")
    )
    if action not in allowed:
        raise PermissionDenied
    signature = stamp([user.pk, p, action, token, data])
    prior = sql("SELECT receipt FROM tm_retry WHERE token=%s", key)
    if action in events:
        event = events[action]
        require(event["signature"] == signature)
        receipt = event["receipt"]
        if prior:
            require(str(prior[0][0]) == receipt)
    else:
        require(not prior and token == s["token"])
        body = dict(
            project=p,
            actor=user.pk,
            cut=s["cut"].isoformat(),
            action=action,
            basis=token,
        )
        if action in ("copy", "rename", "publish"):
            v = int(data.pop("template"))
            label = data.pop("label").strip() if action == "rename" else None
            require(not data and v in (1, 2))
            leaves = [r for r in s["library"] if r[0] == v]
            require(len(leaves) == 3)
            if action == "copy":
                require(not s["copies"] and all(r[1] for r in leaves))
            elif action == "publish":
                require(v == 2 and not any(r[1] for r in leaves))
            else:
                require(
                    label
                    and len(label) <= 160
                    and s["copies"]
                    and v == s["copies"][0][4]
                    and not s["budget"]
                )
            sql("SELECT tm_apply(%s,%s,%s,%s,%s)", p, user.pk, action, v, label)
            body.update(
                template=leaves,
                scope=s["parent"],
                label=label,
                nodes=sql(
                    "SELECT item,node FROM tm_copy WHERE project=%s ORDER BY item", p
                ),
            )
        else:
            require(s["budget"] and s["source"])
            previous = [k for k in events if k.startswith("map")]
            require(action == "draft" or action == "map" + str(len(previous) + 1))
            allocation = distribute(s, data, action != "draft")
            if previous and action != "draft":
                old = events[previous[-1]]["data"]
                require(
                    old["budget"]["version"]["id"] != s["budget"]["version"]["id"]
                    or old["allocation"] != json.loads(raw(allocation))
                )
            require(action != "draft" or any(allocation["remaining"].values()))
            body.update(
                allocation=allocation,
                source=s["source"],
                budget=s["budget"],
                prior=events[previous[-1]]["receipt"] if previous else None,
            )
        ((receipt,),) = sql(
            "INSERT INTO tm_event(project,action,actor,signature,body) VALUES(%s,%s,%s,%s,%s) RETURNING receipt",
            p,
            action,
            user.pk,
            signature,
            raw(body),
        )
    if not prior:
        sql("INSERT INTO tm_retry VALUES(%s,%s)", key, receipt)
    return str(receipt)

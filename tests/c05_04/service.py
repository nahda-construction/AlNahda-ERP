from decimal import Decimal as D
from datetime import date
from psycopg.types.json import Jsonb
from tests.c08_02.domain import seal, require
from tests.c03_03.service import Denied
from tests.c07_03.service import access, packet
from .analysis import FIELDS, portfolio
from .sources import earned, owner


def check(ok):
    if not ok:
        raise Denied


def grants(db, actor):
    db.execute("SELECT pg_advisory_xact_lock(603,1)")
    g = {
        p: flags
        for p, *flags in db.execute(
            """SELECT project,finance,detail,download,archive FROM scope54
      JOIN auth_user u ON u.username=actor WHERE actor=%s AND is_active ORDER BY project FOR SHARE OF u""",
            (actor,),
        )
    }
    for p in list(g):
        if p.startswith("DEMO-"):
            try:
                access(db, p, actor)
            except Denied:
                del g[p]
    check(g)
    return g


def read(db, p, v=None):
    row = db.execute(
        "SELECT version,body,stamp,enabled FROM signed54 WHERE project=%s AND (%s::int IS NULL OR version=%s) ORDER BY version DESC LIMIT 1",
        (p, v, v),
    ).fetchone()
    require(row and row[3] and seal(row[1]) == row[2])
    if row[0] > 1:
        require(p in ("R", "S") and row[0] == 2)
        _, old, stamp = read(db, p, 1)
        current = row[1]
        change = current["docs"]["cost"]["correction"]
        require(
            current["previous"] == stamp
            and change["prior"] == old["docs"]["cost"]["stamp"]
            and change["approval"]
            and change["reason"]
            and old["binding"] == current["binding"]
            and old["docs"] | {"cost": current["docs"]["cost"]} == current["docs"]
        )
    return row[:3]


def options(args, g):
    q = dict(
        project="",
        start="2026-01-01",
        cut="2026-12-31",
        template="full",
        age="show",
        **dict.fromkeys(FIELDS, ""),
    )
    require(set(args) <= set(q))
    q.update(args)
    require(q["age"] in ("show", "hide"))
    check(not q["project"] or q["project"] in g)
    require(
        "2026-01-01" <= q["start"] <= q["cut"] <= "2026-12-31"
        and q["template"] in ("full", "operations")
    )
    for k in ["start", "cut"]:
        require(date.fromisoformat(q[k]).isoformat() == q[k])
    require(all(len(q[k]) <= 32 for k in FIELDS))
    return q


def build(db, actor, args, g):
    q = options(args, g)
    items = []
    evidence = {}
    rights = {}
    versions = {}
    pools = []
    for p in [q["project"]] if q["project"] else sorted(g):
        financial = g[p][0] and q["template"] == "full"
        if (p not in ("R", "S")) and (not financial or any(q[k] for k in FIELDS)):
            continue
        rights[p] = financial

        def add(label, value, proof):
            if q["age"] == "hide" and label.endswith("أيام التأخر"):
                return
            key = seal(proof)
            evidence[key] = proof
            items.append(
                dict(
                    project=p,
                    label=label,
                    value="غير متاح" if value is None else str(value),
                    key=key,
                )
            )

        version, doc, stamp = read(db, p)
        versions[p] = [version, stamp]
        if p.startswith("DEMO-"):
            owner(db, p, actor, q["cut"], add, doc)
            continue
        if p == "EP":
            earned(doc, q["cut"], add)
        else:
            if (
                financial
                and q["cut"] == doc["binding"]["cut"]
                and not any(q[k] for k in FIELDS)
            ):
                pools.append(doc["docs"]["general"])
            portfolio(p, doc, q, financial, add)
    if len(pools) == 2:
        p = "LAB"
        a, b = [x["facts"] for x in pools]
        require(
            all(
                a[k] == b[k]
                for k in ("source", "pool", "denominator", "allocation_basis")
            )
            and a["weight"] + b["weight"] == a["denominator"]
        )
        known = all(
            r["value"] != "غير متاح" for r in items if r["label"] == "نصيب العام"
        )
        add("إجمالي العام الموزع", a["pool"] if known else None, pools)
        for label in (
            "مستحق المورد",
            "رصيد المقاول",
            "سلفة متبقية",
            "محتجز المقاول",
            "مدفوع المورد",
            "مدفوع المقاول",
            "تكلفة الشركة",
            "الهامش بعد العام",
        ):
            members = [
                r for r in items if r["project"] in ("R", "S") and r["label"] == label
            ]
            require(len(members) == 2)
            amount = (
                None
                if any(r["value"] == "غير متاح" for r in members)
                else sum(D(r["value"]) for r in members)
            )
            add("الشركة • " + label, amount, [evidence[r["key"]] for r in members])
    return dict(
        actor=actor,
        q=q,
        items=items,
        evidence=evidence,
        rights=rights,
        versions=versions,
    )


def save(db, actor, g, body):
    check(body["items"] and all(g[p][3] for p in body["rights"]))
    key = seal(body)
    db.execute(
        "INSERT INTO archive54 VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
        (key, actor, Jsonb(body)),
    )
    return key


def archive(db, actor, g, key, cap):
    row = db.execute(
        "SELECT body FROM archive54 a WHERE id=%s AND (actor=%s OR EXISTS(SELECT FROM reviewer54 r WHERE r.actor=%s AND r.maker=a.actor))",
        (key, actor, actor),
    ).fetchone()
    check(row and seal(row[0]) == key)
    body = row[0]
    for p, money in body["rights"].items():
        check(p in g and g[p][3] and g[p][cap] and (not money or g[p][0]))
        if p in body["versions"]:
            v, stamp = body["versions"][p]
            require(read(db, p, v)[2] == stamp)
            if p.startswith("DEMO-"):
                packet(db, p, actor)
    return body

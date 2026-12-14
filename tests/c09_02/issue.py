"""Independent synthetic witness. No Django, project input or converter credentials."""

import json, os, re
from hashlib import sha256
import psycopg


def raw(x):
    return json.dumps(
        x, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def digest(x):
    return sha256(raw(x)).hexdigest()


def issue(k, owner):
    rep = "CLIENT-REP-" + k
    history = []
    for v in (1, 2):
        ref = f"CLIENT-{k}/{v}"
        data = f"Scope/{ref}/finishing"
        quote = dict(
            id=ref,
            version=v,
            opportunity="LEAD-" + k,
            client="CLIENT-" + k,
            owner=owner,
            title="تشطيبات " + k,
            scope="تشطيب داخلي",
            excluded="الأعمال الخارجية",
            days=90,
            method="مختلط",
            management_rate=0,
            fee="الإدارة مشمولة بلا أتعاب إضافية",
            payment="على مراحل",
            currency="EGP",
            template=dict(
                id="FINISH/1",
                approved="LIBRARY/1",
                items=[["W1", "محارة", "م²"], ["W2", "دهان", "م²"]],
            ),
            attachment=dict(
                id="DOC-" + ref, content=data, sha=sha256(data.encode()).hexdigest()
            ),
            lines=[
                dict(
                    id="E1",
                    method="UNIT_PRICE",
                    unit="م²",
                    quantity=100,
                    price=80 + 10 * v,
                    node="W1",
                ),
                dict(
                    id="E2",
                    method="LUMP_SUM",
                    unit="%",
                    quantity=100,
                    price=3000,
                    node="W2",
                ),
            ],
        )
        history.append(dict(quote=quote, seal=digest(quote)))
    seal = history[-1]["seal"]
    witnesses = [
        dict(event=e, by=a, at=f"2025-01-0{i}", seal=seal)
        for i, (e, a) in enumerate(
            [("approved", "SALES-MANAGER"), ("sent", "SALES"), ("accepted", rep)], 1
        )
    ]
    ready = {
        name: dict(id=name + "-" + k, seal=seal)
        for name in ("contract", "rights", "scope", "budget", "schedule", "permit")
    }
    if k == "A":
        del ready["permit"]
    if k == "C":
        witnesses.pop()
    if k == "D":
        history[-1]["quote"]["attachment"]["content"] += "!"
    if k == "E":
        witnesses[-1]["by"] = "OTHER"
    annex = dict(
        id="ADD-" + k,
        base=seal,
        from_date="2099-01-01" if k == "F" else "2025-03-01",
        price=110,
        signed_by=rep,
        component="E1",
        owner=owner,
    )
    return dict(
        code=k,
        history=history,
        proof=witnesses,
        authority=dict(
            manager="SALES-MANAGER",
            grant="APPROVE-" + k,
            start="2024-01-01",
            end="2024-12-31" if k == "G" else "2025-01-31",
        ),
        mandate=dict(owner=owner, client=quote["client"], rep=rep, id="MANDATE-" + k),
        survey=dict(
            ref="VISIT-" + k, opportunity=quote["opportunity"], amount="750.00"
        ),
        ready=ready,
        start="2025-02-01",
        annex=annex,
        annex_seal=digest(annex),
    )


if __name__ == "__main__":
    db = os.environ["POSTGRES_DB"]
    if not re.fullmatch("erp_co_[a-f0-9]{12}", db) or not __debug__:
        raise SystemExit
    with psycopg.connect(
        host="127.0.0.1",
        port=os.environ["POSTGRES_PORT"],
        dbname=db,
        user="co_issuer",
        password=os.environ["POSTGRES_PASSWORD"],
    ) as c:
        assert c.execute(
            "SELECT current_setting('cluster_name'),session_user"
        ).fetchone() == ("nahda-co-" + db[-12:], "co_issuer")
        for owner, code in c.execute(
            "SELECT id,code FROM projects_party ORDER BY code"
        ).fetchall():
            k = code[-1]
            c.execute(
                "INSERT INTO co_offer(code,body) VALUES(%s,%s)",
                [k, raw(issue(k, str(owner)))],
            )

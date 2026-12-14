"""Read sealed outcomes from the three original, isolated synthetic writers."""

from decimal import Decimal
import hashlib
import json
import os
import sys
from pathlib import Path

BATCH = "DEC"


def run_steps(service, check, last):
    with check.connect(True) as db:
        for action in service.FLOW:
            receipt = check.send(db, BATCH, action)
            if action == last:
                assert check.send(db, BATCH, action) == receipt
                return receipt
    raise AssertionError(last)


def wage():
    from tests.c08_05 import check, service

    receipt = run_steps(service, check, "approve")
    data = check.evidence(BATCH)
    with check.connect() as db:
        rows = db.execute(
            """SELECT w.person,w.rate_version,w.gross,d.target,d.weight,d.amount,
          s.proof,s.actor,s.at_time FROM step s JOIN wage w USING(batch,receipt)
          JOIN distribution d USING(batch,person)
          WHERE s.batch=%s AND s.action='approve' AND s.receipt=%s""",
            (BATCH, receipt),
        ).fetchall()
    expected = [
        (l["worker"], l["rule"]["version"], l["gross"], *part)
        for l in service.calculate(data)
        for part in l["allocation"]
    ]
    assert sorted(r[:6] for r in rows) == sorted(expected)
    for worker, version, gross, target, weight, amount, proof, actor, at in rows:
        assert (
            proof == service.fingerprint(BATCH, data)
            and actor == check.ACTORS["approve"]
        )
        if target == "ADMIN":
            continue
        project, item = target.split("/")
        yield dict(
            key=worker + "/" + target,
            project=project,
            item=item,
            # Synthetic DEC payroll closing certificate, not validity of the wage rate.
            day="2026-12-31",
            cycle="DEC-2026/" + receipt,
            amount=amount,
            receipt=receipt,
            proof=proof,
            actor=actor,
            at=at,
            version=version,
            weight=weight,
        )


def fleet():
    from tests.c08_06 import check, service

    receipt = run_steps(service, check, "allocate")
    data = check.dossier(BATCH)
    books = check.reconcile(data)
    with check.connect() as db:
        rows = db.execute(
            """SELECT c.code,c.amount,l.asset,l.project,l.item,lower(l.span),upper(l.span),
          e.proof,e.actor,e.at_time,l.receipt FROM event e JOIN charge c USING(batch,receipt)
          JOIN logbook l USING(batch,code) WHERE e.batch=%s AND e.action='allocate' AND e.receipt=%s""",
            (BATCH, receipt),
        ).fetchall()
        components = db.execute(
            """SELECT source,asset,kind,included,amount FROM component
           WHERE batch=%s AND receipt=%s""",
            (BATCH, receipt),
        ).fetchall()
    assert sorted(components) == sorted(
        (c["source"], k, c["kind"], c["included"], c["amount"])
        for k, b in books.items()
        for c in b["components"]
    )
    assert sorted(r[:3] for r in rows) == sorted(
        (code, amt, k) for k, b in books.items() for code, amt in b["shares"].items()
    )
    for code, amount, asset, project, item, start, end, proof, actor, at, log in rows:
        row = data["logs"][code]
        assert (
            asset,
            project,
            item,
            start.isoformat(timespec="minutes"),
            end.isoformat(timespec="minutes"),
        ) == tuple(row[k] for k in ("asset", "project", "item", "start", "end"))
        assert proof == service.digest(data, "allocate") and row["attested"]
        assert actor == check.ACTORS[service.FLOW["allocate"][0]]
        yield dict(
            key=code,
            project=project,
            item=item,
            day=start.date(),
            amount=amount,
            receipt=receipt,
            proof=proof,
            actor=actor,
            at=at,
            version=row["version"],
            log=log,
            asset=asset,
            coverage={
                c[2]: c[3]
                for c in components
                if c[1] == asset and c[2] in ("operator", "fuel")
            },
            reconciliation=hashlib.sha256(
                json.dumps(
                    sorted(c for c in components if c[1] == asset), default=str
                ).encode()
            ).hexdigest(),
        )


def assignment():
    from tests import c03b_technical_draft_writer_browser as writer

    writer.django.setup()
    f = writer.setup()
    with (
        writer.runtime_connection(f.db, f.db["USER"], f.db["PASSWORD"]) as admin,
        writer.sync_playwright() as driver,
    ):
        admin.autocommit = True
        f.browser = driver.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"],
            args=[
                f"--host-resolver-rules=MAP {writer.STAFF} 127.0.0.1, MAP {writer.OWNER} 127.0.0.1",
                "--no-proxy-server",
            ],
        )
        with writer.staging(f.lab) as (f.origin, f.owner):
            f.project = (
                f.origin
                + "/employees/projects/"
                + f.scope["project"]
                + "/technical-drafts/"
            )
            writer.journey(f, admin)
        f.browser.close()
    with writer.runtime_connection(
        f.db, "tw_web", f.lab["POSTGRES_PASSWORD"]
    ) as reader:
        packet = reader.execute(
            "select tw.read_scope(%s::jsonb,%s)",
            (json.dumps(f.scope), f.scope["preparer"]),
        ).fetchone()[0]
    origin = packet["origin"]
    decision = next(x for x in packet["history"] if x["id"] == packet["event"])
    assert decision["action"] == "decide" and decision["pairs"] == packet["pairs"]
    executed = sum(Decimal(pair["quantity"]) for pair in packet["pairs"])
    assert executed == Decimal(decision["total"]) and 0 < executed < Decimal(
        packet["limit"]
    )
    yield dict(
        key=origin["assignment"],
        origin=origin["id"],
        proof=origin["digest"],
        project=f.scope["project"],
        item=f.scope["item"],
        party=f.scope["party"],
        capacity=packet["limit"],
        unit=packet["unit"],
        revision=packet["source"],
        version=decision["revision"],
        receipt=decision["id"],
        at=decision["at"],
        pairs=packet["pairs"],
        executed=executed,
        contract=origin["contract"],
        issued=origin["issued"],
        day=decision["at"][:10],
    )


if __name__ == "__main__":
    name = sys.argv[1]
    rows = list(
        dict(batch=BATCH, **r)
        for r in {"assignment": assignment, "wage": wage, "fleet": fleet}[name]()
    )
    raw = json.dumps(rows, default=str, sort_keys=True).encode()
    directory = Path(os.environ["VALUATION_DIR"])
    (directory / name).write_bytes(raw)
    (directory / (name + ".sha")).write_text(hashlib.sha256(raw).hexdigest())
    print("Verified", name, len(rows))

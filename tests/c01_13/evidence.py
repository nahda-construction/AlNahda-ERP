"""Disposable commissioning only. No web role can supply accounting terms or certify its own input."""

from decimal import Decimal

from psycopg.types.json import Jsonb

from tests.c02_04.service import plan


def register(db, s, code):
    basis = db.execute("SELECT d.facts(%s)", [s.task]).fetchone()[0]
    assert basis["eligible"] and len(basis["rows"]) == 1
    (line,) = basis["rows"]
    scenario = code if code in ("S1", "S1U", "S2", "S3", "S4", "SERVICE") else "OWN"
    terms = {
        "owner": "owner"
        if code in ("S1", "S1U", "S2", "S3", "S4", "SERVICE") and code != "SERVICE"
        else "N",
        "obligor": "owner" if code in ("S2", "S3") else "N",
        "agent": code == "S3",
        "recovery": code == "S1",
        "owner_payment": code == "S4",
        "controlled": scenario == "OWN",
        "payer": "owner" if code in ("S2", "S4") else "N",
        "reference": "SYN-DEC02-" + s.task,
        "approved": "SYN-FIN5-6/v1",
    }
    sources = {
        r["row"]: {
            "accepted": Decimal(r["accepted"]),
            "price": Decimal(line["price"]),
            "period": "2026-12",
        }
        for r in line["receipts"]
    }
    with db.transaction():
        db.execute(
            """INSERT INTO b2.rule(task,project,supplier,company,currency,basis,scenario,terms,booked,due)
          VALUES (%s,%s,%s,'SYN-N',%s,%s,%s,%s,'2026-12-14','2026-12-30')""",
            [
                s.task,
                basis["project"],
                basis["supplier"],
                basis["currency"],
                Jsonb(basis),
                scenario,
                Jsonb(terms),
            ],
        )
        if code in ("SERVICE", "NO_GRNI"):
            return
        for row in line["receipts"]:
            # Call the real #209 planner on each native row. Never import its dossier IDs.
            _, pairs = plan(terms | {"sources": sources}, row["row"], {"2026-12"}, {})
            assert bool(pairs) == (scenario in ("OWN", "S1"))
            for rid, qty, amount, debit, credit in pairs:
                db.execute(
                    "INSERT INTO b2.grni VALUES(%s,%s,%s,%s,%s,%s,%s)",
                    [rid, s.task, row["version"], qty, amount, debit, credit],
                )


def certify(db, s, inv, net, tax="NA"):
    # The signed-off test net is independent of the sum calculated by b2.convert.
    assert (
        db.execute(
            """INSERT INTO b2.witness
      SELECT e.invoice,e.id,v.preparer,%s,%s,'SYN-NET-'||i.digest,r.version
      FROM d.event e JOIN d.revision v ON v.id=e.revision JOIN d.draft i ON i.id=e.invoice
      JOIN b2.rule r ON r.task=i.task WHERE i.task=%s AND e.invoice=%s AND e.status='REVIEWED'
      AND e.actor<>v.preparer""",
            [net, tax, s.task, inv],
        ).rowcount
        == 1
    )

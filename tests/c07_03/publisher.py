"""Offline treasury test issuer. The web role has SELECT only."""

from psycopg.types.json import Jsonb
from tests.c06_03.service import seal
from .service import B, LANES, bridge, packet, digest, require, money
from .setup import connect, VALUATION_SETUP

# Independent synthetic bank confirmations, not amounts typed into the screen.
PROOFS = {
    "N11": ("40000.00", "2026-12-20", "confirmation-11"),
    "N12": ("20000.00", "2026-12-21", "confirmation-12"),
}


def publish():
    if not VALUATION_SETUP:
        raise RuntimeError
    with connect() as db, db.transaction():
        _, root, _, _, events, _, _ = packet(db, B, "manager")

        def put(category, ref, **fields):
            data = dict(
                company="N",
                project="P",
                currency="EGP",
                version=1,
                id=ref,
                cut="2026-12-31",
                issuer=category + "-office",
                **fields,
            )
            old = db.execute(
                "SELECT digest FROM ct_input WHERE kind=%s AND id=%s", (category, ref)
            ).fetchone()
            if old:
                require(old == (seal(data),))
            else:
                db.execute(
                    "INSERT INTO ct_input VALUES (%s,%s,%s,%s)",
                    (category, ref, Jsonb(data), seal(data)),
                )
            return data

        put("account", "bank", owner="N", opening="0", facility="0")
        for code, (ref, bill) in LANES.items():
            require(bill in events)
            link = bridge(events, code)
            ar = events[ref]
            binding = root["pin"]["binding"]
            require(binding["code"] == B and binding["currency"] == "EGP")
            party = binding["owner"]
            prior = put(
                "prior",
                ref,
                bridge=link,
                approval=ar["receipt"],
                accepted=ar["cert"]["day"],
                direction="IN",
                amount=ar["delta"]["ar"],
                party=party,
            )
            term = put(
                "terms",
                ref,
                contract=binding["contract"],
                approved=events[bill]["cert"]["day"],
                party=party,
                direction="IN",
                condition="confirmed",
                early=False,
                source=seal(prior),
                due=ar["cert"]["facts"]["due"],
                group=ref,
            )
            amount, day, proof = PROOFS[code]
            require(money(amount) <= money(prior["amount"]))
            facts = dict(
                direction="IN",
                party=party,
                account="bank",
                amount=amount,
                kind="debt",
                target=None,
                linked=None,
                refs=[ref],
                day=day,
                bridge=digest(link),
            )
            put("order", code, **facts, terms=[seal(term)], proof=proof)
            put(
                "execution",
                proof,
                **facts,
                status="confirmed",
                reference="bank-" + proof,
                witness="bank-confirmation",
            )
            put(
                "statement",
                proof + "-bank",
                account="bank",
                direction="IN",
                day=day,
                amount=amount,
                move="bank-" + proof + "-bank",
                instrument=None,
            )

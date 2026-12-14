"""Replay existing publishers and consume their committed receipts read-only."""
import os
from pathlib import Path

from tests.c02_04 import service as grni
from tests.c02_04.fixtures import seed_register
from tests.c06_02 import check as custody
from tests.c06_02.service import one, require, seal


def replay(db):
    from django.contrib.auth.models import User

    for name in ("accountant", "manager2"):
        User.objects.create_user(name, password=os.environ["VALUATION_PASSWORD"])
    db.execute("CREATE ROLE grni_web NOLOGIN")
    db.execute(Path(grni.__file__).with_name("schema.sql").read_text())
    seed_register(db)
    for doc in ("L2-A", "L2-B", "FIRST", "LAST"):
        for actor in ("accountant", "manager"):
            with db.transaction():
                view = grni.snapshot(db, "L2", actor)
                card = next(c for c in view["cards"] if c["doc"] == doc)
                grni.act(db, "L2", actor, {k:card[k] for k in ("doc","phase","digest")})
        with db.transaction():
            view = grni.snapshot(db, "L2", "manager")
            print("#209", doc, "GRNI", view["balance"], "AP", view["sub"])
            if doc == "L2-B":
                assert not view["sub"] and not payable(db,"FIRST")
            if doc == "FIRST":
                assert (view["balance"],view["sub"]) == (600,480) and not payable(db,"LAST")
    for code in ("SPEND","BACK","STAFF","REST","VENDOR","BUILDER"):
        request = custody.ready(code)
        receipt = custody.command("manager",request)
        assert custody.command("manager",request) == receipt
    print("#233", previous_funds(db))


def payable(db, doc):
    return one(db, """SELECT d.receipt::text,d.digest,p.origin,p.part,s.amount::text,
             p.company,p.supplier,a.evidence->>'project',a.evidence->>'currency',
             a.evidence->>'version',a.evidence
        FROM decision d JOIN pair p USING(receipt)
        JOIN supplier_item s USING(company,effect,origin,part)
        JOIN sample a USING(lot)
        WHERE d.lot='L2' AND d.phase='post' AND d.document=%s AND p.effect='invoice'
          AND p.debit='GRNI' AND p.credit='AP' AND s.supplier=p.supplier AND p.amount=s.amount
          AND p.source=p.part AND p.origin='L2-'||d.document""",doc)


def previous_funds(db):
    result = []
    for fund, packet, digest in db.execute("SELECT id,packet,seal FROM ce_fund WHERE id<>'F5' ORDER BY id"):
        require(seal(packet)==digest)
        effects = db.execute("""SELECT e.source,e.family,e.amount,v.receipt,v.payload,v.seal,s.packet
                FROM ce_effect e JOIN ce_event v USING(source,phase) JOIN ce_source s ON s.id=e.source
                WHERE e.fund=%s ORDER BY e.source,e.line""",(fund,)).fetchall()
        for _,_,_,_,payload,stamp,source in effects:
            require(seal(payload)==stamp and payload["source"]==source and source["funding"]==digest)
        from decimal import Decimal
        left = Decimal(packet["amount"])-sum(e[2] for e in effects)
        result.append((fund,packet["kind"],packet["party"],packet["amount"],
                       [(e[0],str(e[2]),e[3]) for e in effects],str(left)))
    assert [item[-1] for item in result]==["0.00","0.00","1800.00","3000.00"]
    return result

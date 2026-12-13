"""Independent lab publisher. No SQL construction of a right."""
import os
from pathlib import Path
from uuid import uuid4

from psycopg import sql
from psycopg.types.json import Jsonb
from tests.c07_01.setup import generate, connect
from tests.c07_01.service import freeze, snapshot
from .settings import VALUATION_SETUP
from .source import digest, sources, verify_exposure


def issue_history(pin,rows,docs):
    past = docs["PAST"]
    issue = dict(claim="B-20",version=1,manager="manager",day=past["day"],binding=pin["binding"],
                 revision=past["revision"],component=past["component"],origin=past["target"],
                 source=digest(docs[past["target"]]),past=digest(past),amount=past["amount"],
                 measurement=docs[past["target"]],terms=docs[rows[past["target"]]["rule"]],
                 allocation=past)
    shown = dict(issue=digest(issue),owner=pin["binding"]["owner"],authorized_by="manager",
                 delegate="delegate-B",day="2026-02-21")
    notice = dict(exposure=digest(shown),claim=issue["claim"],day="2026-02-22",ref="OBJ-B-1",
                  by="delegate-B",text="مراجعة الكمية المعتمدة بالمحضر")
    bridge = dict(pin=pin,notice=digest(notice),correct=digest(docs["CORRECT"]),past=digest(past),
                  issuer="independent-controller",day=pin["cut"])
    return verify_exposure(dict(issue=issue,shown=shown,notice=notice,bridge=bridge),pin,rows,docs)


def prepare():
    generate()
    from django.contrib.auth.models import User
    duties = dict(maker="prepare",checker="review",manager="decide",handler="follow",inspector="read")
    for actor in duties.keys()-{"manager"}:
        User.objects.create_user(actor,password=os.environ["VALUATION_PASSWORD"])
    receipts = {}
    with connect(True) as writer:
        for code in ("DEMO-A","DEMO-B"):
            with writer.transaction():
                data = snapshot(writer,code,"recorder")
                assert data["saved"] is None
                receipts[code] = freeze(writer,code,"recorder",dict(token=data["token"],key=uuid4().hex))
    with connect() as db,db.transaction():
        db.execute("ALTER ROLE valuation_web NOLOGIN")
        db.execute("ALTER ROLE valuation_web RENAME TO rights_writer")
        db.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        for code,receipt in receipts.items():
            pid, = db.execute("SELECT project FROM register WHERE receipt=%s",(receipt,)).fetchone()
            pin,rows,docs = sources(db,pid,code)
            assert pin["receipt"]==receipt
            history = issue_history(pin,rows,docs) if code=="DEMO-B" else None
            db.execute("INSERT INTO claim_gate(project,pin) VALUES(%s,%s)",(pid,digest([pin,history])))
            for actor,duty in duties.items():
                if actor=="inspector" and history or actor=="handler" and not history:
                    continue
                db.execute("INSERT INTO claim_access(project,actor,duty,generation) VALUES(%s,%s,%s,%s)",
                           (pid,actor,duty,uuid4()))
            if history:
                db.execute("INSERT INTO exposure(project,packet,seal) VALUES(%s,%s,%s)",
                           (pid,Jsonb(history),digest(history)))
            print("CL01 real freeze",code,receipt,pin["seal"],"history",digest(history))


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    prepare()

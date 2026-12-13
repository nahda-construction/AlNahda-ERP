"""Populate the existing valuation harness before switching to approval-only rights."""
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from tests.c03_03 import service as producer
from tests.c03_03.domain import digest
from tests.c03_03.fixtures import packet
from tests.c03_03.setup import connect, seed
from .settings import VALUATION_SETUP, db


def invoice_connection():
    return psycopg.connect(host=db["HOST"],port=db["PORT"],dbname=db["NAME"],
                           user="invoice_probe",password=os.environ["INVOICE_KEY"],
                           autocommit=True,options="-c statement_timeout=15000")


def generate():
    seed()
    from django.contrib.auth.models import User

    for name in ("finance","director","delegate","foreign","alternate","invoice","second"):
        User.objects.create_user(name,password=os.environ["VALUATION_PASSWORD"])
    with connect() as admin, connect(True) as writer:
        for project in ("P","T"):
            for code in ("BEFORE","PARTIAL","MISSING","STALE","NET","INVOICE","AFTER","SCOPE","DUAL"):
                data = packet(project,code)
                if code=="BEFORE":
                    data["invoiced"] = [data["parts"][0]["work"]]
                admin.execute("""
                    INSERT INTO packet(project,code,party,seal,evidence) VALUES(%s,%s,'SUB',%s,%s)
                """,(project,code,digest(data),Jsonb(data)))
            for code, in admin.execute("SELECT code FROM packet WHERE project=%s",(project,)).fetchall():
                if code=="MISSING":
                    continue
                with writer.transaction():
                    state = producer.snapshot(writer,project,code,"valuer")
                    if code in ("BEFORE","BASIS","DATE","STAGE"):
                        if code=="BASIS":
                            assert state["preview"]["blocked"] and "net" not in state["preview"]
                        else:
                            assert state["error"]
                        continue
                    form = dict(cut="1",token=state["token"],request=state["request_key"])
                    receipt = producer.act(writer,project,code,"valuer",form)
                    if (project,code)==("P","MAIN"):
                        # Comparison oracle only. Never used to build a decision or any amount.
                        assert receipt=="eae8310cb1c0824996486b6dda89faba80546842fa85a8a0a50902c461bab1fb"
                        print("PASS regenerated #221 P/MAIN",receipt,"seal",digest(state["source"]))
        with admin.transaction():
            admin.execute(sql.SQL("CREATE ROLE invoice_probe LOGIN NOINHERIT PASSWORD {}").format(
                sql.Literal(os.environ["INVOICE_KEY"])))
            admin.execute(Path(__file__).with_name("schema.sql").read_text())
            for project in ("P","T"):
                for name,party,duty in (("finance","SUB","review"),("director","SUB","manager"),
                                        ("delegate","SUB","purchase"),("foreign","ELSE","manager"),
                                        ("second","SUB","manager"),("invoice","SUB","invoice")):
                    admin.execute("INSERT INTO mandate(actor,project,party,duty) VALUES(%s,%s,%s,%s)",
                                  (name,project,party,duty))
            admin.execute("INSERT INTO mandate(actor,project,party,duty) VALUES('alternate','Q','SUB','manager')")
        from .service import reserve_invoice
        with invoice_connection() as probe, probe.transaction():
            for project in ("P","T"):
                for code in ("BEFORE","PARTIAL"):
                    reserve_invoice(probe,project,code,"invoice","INV-"+project+"-"+code,["W1"])


if __name__=="__main__":
    if not VALUATION_SETUP or not __debug__:
        raise SystemExit("disposable setup only")
    generate()

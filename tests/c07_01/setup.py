"""Publish only in the temporary database before starting the read-only evidence consumer."""
import os
from pathlib import Path

import django
from psycopg import sql
from psycopg.types.json import Jsonb

from tests.c03_03.setup import connect
from .issuer import publish, digest
from .settings import VALUATION_SETUP


def generate():
    django.setup()
    from django.contrib.auth.models import User
    from django.core.management import call_command
    from apps.projects.models import Project, WorkNode
    from apps.contracts.services import approve_revision

    call_command("loaddata","s1_03_demo",verbosity=0)
    users = {name:User.objects.create_user(name,password=os.environ["VALUATION_PASSWORD"])
             for name in ("manager","recorder","peer","viewer","outside")}
    with connect() as db:
        db.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
        db.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db.info.dbname)))
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        for code in ("DEMO-A","DEMO-B"):
            p = Project.objects.get(code=code)
            c = p.ownercontract
            revisions = [str(approve_revision(r.pk,approved_by=users["manager"]).pk)
                         for r in c.revisions.order_by("revision_no")]
            items = [WorkNode.objects.get(project=p,code="A-ITEM")] if code=="DEMO-A" else [
                WorkNode.objects.create(id=f"b0700000-0000-4000-8000-{i:012d}",project=p,node_type="ITEM",code="LAB-"+str(i),name="تشطيب "+str(i),
                    parent=WorkNode.objects.get(project=p,code="B-SCOPE"),parent_type="SCOPE",unit="م²")
                for i in range(3)]
            binding = dict(project=str(p.pk),code=code,owner=str(p.owner_party_id),contract=str(c.pk),currency="EGP")
            packet = publish(binding,revisions,[str(n.pk) for n in items])
            db.execute("INSERT INTO envelope(project,witness,seal) VALUES(%s,%s,%s)",
                       (p.pk,Jsonb(packet),digest(packet)))
            for actor in ("recorder","peer","viewer"):
                if actor!="viewer" or code=="DEMO-A":
                    db.execute("INSERT INTO mandate(actor,project,duty) VALUES(%s,%s,%s)",
                               (actor,p.pk,"read" if actor=="viewer" else "freeze"))
            for role in ("manager","controller","contract-officer","store","engineer"):
                db.execute("INSERT INTO certification VALUES(%s,%s,%s,'2026-01-01','2026-02-28')",
                           (p.pk,role,role))
            print(code,revisions,digest(packet))


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    generate()

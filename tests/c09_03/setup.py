"""The issuer runs before the HTTP process. The web identity cannot issue or replace evidence."""
import os
from pathlib import Path
import django
from psycopg import sql
from psycopg.types.json import Jsonb

from tests.c03_03.setup import connect
from tests.c08_04.assets import _picture, _pdf
from .settings import VALUATION_SETUP
from .evidence import CATEGORIES, KINDS, QUALITY, digest, sha256


def reports(binding):
    previous = None
    for seq,day in ((1,"2026-12-13"),(2,"2026-12-29")):
        rows = []
        for kind in CATEGORIES:
            status = "na" if kind=="claims" else "clear"
            if kind=="balances":
                status = "open" if seq==1 else "cleared"
            rows.append(dict(kind=kind, proof=f"C{seq}/{kind}", binding=binding, status=status,
                             item="OPEN-01" if kind=="balances" else None,
                             amount="4000.00" if status=="open" else "0.00"))
        allocation = None if seq==1 else dict(ref="SET-01",source="OPEN-01",amount="4000.00",
                                              binding=binding,day="2026-12-28",approved="CTRL-SET")
        report = dict(binding=binding, seq=seq, approval=f"CTRL-{seq}", date=day, previous=previous,
                      issuer="synthetic-clearing-register", allocation=allocation, categories=rows)
        previous = digest(report)
        yield seq,Jsonb(report),previous


def generate():
    django.setup()
    from django.contrib.auth.models import User
    from django.core.management import call_command
    from apps.projects.models import Project, WorkNode
    from apps.contracts.services import approve_revision

    call_command("loaddata","s1_03_demo",verbosity=0)
    roles = dict(manager="manager", deputy="manager", engineer="engineer", crew="repair",
                 auditor="verify", controller="finance", outside="manager")
    for actor in roles:
        User.objects.create_user(actor,password=os.environ["VALUATION_PASSWORD"])
    project = Project.objects.get(code="DEMO-B")
    contract = project.ownercontract
    for n in (1,2):
        revision = approve_revision(contract.revisions.get(revision_no=n).pk,
                                    approved_by=User.objects.get(username="manager"))
    assert contract.revisions.get(revision_no=1).status=="SUPERSEDED"
    scope = WorkNode.objects.create(project=project,node_type="SCOPE",code="LAB-A",name="نطاق تسليم أ")
    item = WorkNode.objects.create(project=project,node_type="ITEM",code="LAB-A1",name="أعمال التشطيب",
                                   parent=scope,parent_type="SCOPE",unit="م²")
    binding = dict(project=str(project.pk), owner=str(project.owner_party_id), contract=str(contract.pk),
                   revision=str(revision.pk), version=revision.revision_no, currency="EGP")
    quality = Path("docs/evidence/c08-04-quality.md").read_bytes()
    assert sha256(quality).hexdigest()==QUALITY
    annex = dict(binding=binding, ref="HO-ANNEX/2", approved="SYN-OWNER-B/02",
                 trail=["VISIT-B/1","QUOTE-B/2",contract.code,"PREP-B/1","EXEC-B/1"],
                 costs=dict(ref="COST-B/1", through="2026-12-13", amount="600.00", currency="EGP"),
                 rights=dict(ref="RIGHTS-B/1", binding=binding, preserve=True),
                 scopes={},files={},required=[])
    blobs = {"punch":_picture("PUNCH-A-01"),"repair":_picture("RECTIFIED-A-01"),
             "quality":quality,"warranty-job":_pdf("WR-01","Repair record","1200 EGP. Review only.")}
    for label,node,start,end in (
        ("A",item,"2026-12-16","2027-06-16"),
        ("B",WorkNode.objects.get(project=project,code="B-ITEM"),"2026-12-19","2027-03-19"),
    ):
        sid = str(node.parent_id)
        cert = dict(scope=sid,item=str(node.pk),contract=binding,version=2,approved=True,
                    source="P/W2/L1" if label=="A" else "LAB/B/INSPECT-2")
        if label=="A":
            cert.update(sha=QUALITY, consultant="approved-L1", dossier="DO-L1/01",
                        drawing="D01/B", asbuilt="AB-L1/01", checks=["inspect","reinspect","release"])
        else:
            cert.update(dossier="B-DO/02",drawing="B-PLAN/02",asbuilt="B-AB/02",checks=["B-TEST/02"])
        annex["scopes"][label] = dict(scope=sid,item=str(node.pk),start=start,end=end,trigger="minutes",
                                      required=2,certificate=cert)
        for kind in KINDS:
            code = label+"-"+kind
            annex["required"].append(code)
            text = dict(asbuilt=cert["asbuilt"],test="/".join(cert["checks"]),acceptance=cert["dossier"],
                        manual="Operation and isolation sequence", safety="Safety and maintenance sheet",
                        warranty=start+" through "+end+" on signed minutes")[kind]
            blobs[code] = _pdf(code+"/2",kind,cert["source"]+" "+text)
    for key,blob in blobs.items():
        label,kind = key.split("-",1) if key.startswith(("A-","B-")) else ("A",key)
        annex["files"][key] = dict(binding=binding, sha=sha256(blob).hexdigest(),kind=kind,
                                   scope=annex["scopes"][label]["scope"],version=2)
    with connect() as db,db.transaction():
        db.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
            sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
        db.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db.info.dbname)))
        db.execute(Path(__file__).with_name("schema.sql").read_text())
        for actor,role in roles.items():
            pid = Project.objects.get(code="DEMO-A").pk if actor=="outside" else project.pk
            db.execute("INSERT INTO duty(project,actor,role) VALUES(%s,%s,%s)",(pid,actor,role))
        for key,blob in blobs.items():
            db.execute("INSERT INTO asset VALUES(%s,%s)",(key,blob))
        for cut in reports(binding):
            db.execute("INSERT INTO certified_cut VALUES(%s,%s,%s)",cut)
        db.execute("INSERT INTO dossier(project,annex,seal) VALUES(%s,%s,%s)",
                   (project.pk,Jsonb(annex),digest(annex)))
    print("H01 DEMO-B",binding,"annex",digest(annex),"#208 static only",QUALITY)


if __name__=="__main__" and VALUATION_SETUP and __debug__:
    generate()

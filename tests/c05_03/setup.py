"""Owner-only fixture publication on the attested disposable cluster."""
import os
from datetime import date
from pathlib import Path

import django
from django.conf import settings

if (os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c05_03.settings"
        or not settings.VALUATION_SETUP or not __debug__):
    raise RuntimeError("isolated setup required")
django.setup()

from apps.access_control.models import ProjectAccess
from django.utils import timezone
from django.core.management import call_command
from django.db import connection, transaction
from psycopg import sql
import json
from uuid import uuid4
from tests.test_s2_cst_01_acceptance import CostSourceAcceptanceTests, WorkNode, models, services
from tests.c06_02 import setup as expense
from tests.c06_02.check import ready, command
from tests.c06_02.service import seal
from .source import current, serial, digest


def grants(cur):
    cur.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
        sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
    cur.execute(sql.SQL("REVOKE CREATE,TEMP ON DATABASE {} FROM PUBLIC").format(
        sql.Identifier(settings.DATABASES["default"]["NAME"])))
    cur.execute("""
        GRANT SELECT ON auth_user,auth_group,auth_permission,auth_user_groups,
            auth_user_user_permissions,auth_group_permissions,projects_project,projects_worknode,
            access_control_projectaccess,django_content_type TO valuation_web;
        SELECT set_config('erp.runtime_role','valuation_web',true)
    """)
    policy = Path("ops/postgres/s2_cst_01_runtime_grants.sql").read_text()
    cur.execute("DO "+policy.partition("DO ")[2].rpartition("COMMIT;")[0])
    cur.execute(Path(expense.__file__).with_name("schema.sql").read_text())
    cur.execute(Path(__file__).with_name("guard.sql").read_text())


@transaction.atomic
def seed():
    call_command("loaddata","s1_03_demo",verbosity=0)
    case=CostSourceAcceptanceTests()
    case.setUp()
    a,b=case.project,case.other_project
    for user,role in [(case.manager,"MANAGER"),(case.operator,"OPERATOR")]:
        ProjectAccess.objects.create(user=user,project=b,role=role,granted_at=timezone.now(),granted_by=user)
    limited=case.employee("limited","OPERATOR","cost_prepare")
    outside=case.employee("outside","OPERATOR",project=b)
    for user in (case.manager,case.operator,case.accountant,limited,outside):
        user.set_password(os.environ["VALUATION_PASSWORD"])
        user.save()
    parent=WorkNode.objects.get(project=a,code="A-SCOPE")
    nodes=[WorkNode.objects.create(project=a,parent=parent,parent_type="SCOPE",node_type="ITEM",
            code="CR-"+code,name="بند "+code) for code in ("A","B")]
    october=case.make_window(a,date(2026,10,1),date(2026,11,1))
    case.make_window(b,date(2026,11,1),date(2026,12,1))
    with connection.cursor() as cur:
        grants(cur)
        def issue(code, packet):
            initial_report=serial(dict(source=packet,snapshot=current(packet)))
            cur.execute("INSERT INTO cr_archive VALUES(%s,%s,%s)",[code,initial_report,digest(initial_report)])
            cur.execute("INSERT INTO cr_source(code,packet,seal) VALUES(%s,%s,%s)",
                        [code,json.dumps(packet),seal(packet)])
        for code,total,initial in [("CLOSED","60000",[2,1]),("MOVE","60000",[2,1]),
                                   ("FEE","10000",[4,1]),("BILL","100",None)]:
            cur.execute("SET LOCAL ROLE valuation_web")
            case.scope=services.create_scope(case.manager,a.pk,reference="JOB-"+code,
                agreement_revision="V1-"+code,unit="H",cap="3.0000")
            proof=case.approved("PROOF",case.proof(part=code,net=total,
                performance_date="2026-10-20" if code=="CLOSED" else "2026-11-20",
                evidence_reference="WORK-"+code,net_evidence_reference="PRICE-"+code))
            basis=proof
            if initial:
                basis=case.approved("ALLOCATE",dict(part_id=str(proof.pk),amount=total,
                    distribution_reference="BASE-"+code,
                    weights={str(n.pk):str(w) for n,w in zip(nodes,initial,strict=True)}))
            cur.execute("RESET ROLE")
            packet=dict(code=code,projects=[str(a.pk)],party="CONTRACTOR-"+code,owner="OWNER-A",
                currency="EGP",version=1,proof=str(proof.pk),agreement=case.scope.agreement_evidence,
                permission="cost_approve_allocate",basis=str(basis.pk),revision=basis.request.revision,
                receipt=str(models.CostReceipt.objects.get(request=basis.request,actor=case.manager).pk),
                manager=case.manager.pk,approved=basis.approved_at.isoformat(),
                date=str(proof.performance_date),window=str(case.window.pk),
                destinations={n.code:str(n.pk) for n in nodes},document="ORDER-"+code)
            if code=="CLOSED":
                snap=case.cut(october)
                packet.update(cut=str(snap.pk),at=snap.cut_at.isoformat(),
                              members=sorted(str(x.effect_id) for x in snap.memberships.all()))
            if code=="FEE":
                right=dict(origin=str(proof.pk),prior="RIGHT-1",approval="LAB-OWNER-1",
                           basis="Cost Plus",contract="LAB-CP",version=1,component="LAB-SERVICE",
                           project=str(a.pk),owner=packet["owner"],receipt=packet["receipt"],
                           reimbursable=1000000,fee=170000,entitlement=1170000,
                           review="no-contract-change",cut="2026-11-21")
                packet.update(right=right,right_seal=seal(right))
            if code=="BILL":
                packet.update(permission="cost_approve_settle",invoice=case.invoice(proof,"103"))
            if code in ("MOVE","CLOSED","FEE"):
                packet["weights"]=[3,7] if code=="FEE" else [5,7]
            issue(code,packet)
            if code=="MOVE":
                issue("VALUE",packet|dict(code="VALUE",permission="cost_approve_correct",
                      document="EVIDENCED-RETURN-1",quantity="0.6000"))
        issue("COMPANY",dict(code="COMPANY",projects=[str(a.pk),str(b.pk)],owner="COMPANY",
            currency="EGP",party="COMPANY",version=1,proof="COMMON-12",receipt="EXP-12-V1",
            window=str(case.window.pk),manager=case.manager.pk,date="2026-11-20",
            document="COMMON-MANDATE-1",permission="cost_approve_allocate",
            before={"P1":700000,"P2":500000},target={"P1":600000,"P2":600000}))
    return case


def shared():
    from django.contrib.auth.models import User
    for actor in ("maker","checker"):
        User.objects.create_user(actor)
    with expense.connect() as db,db.transaction():
        for actor,duty in [("maker","prepare"),("checker","review"),("manager","approve")]:
            db.execute("INSERT INTO ce_access VALUES (%s,%s,%s,%s,1)",
                       (actor,duty,["ADMIN","P1","P2","POOL"],["company"]))
        expense.publish(db)
    for code in ("SPLIT","POOL"):
        print("CR08",code,command("manager",ready(code)))
    with connection.cursor() as cur:
        cur.execute("REVOKE INSERT ON ce_event,ce_request,ce_share,ce_effect FROM valuation_web")


if __name__=="__main__":
    seed()
    shared()

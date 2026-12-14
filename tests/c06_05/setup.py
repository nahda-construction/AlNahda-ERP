"""Owner-only fixture publication on the attested disposable cluster."""
import os
from datetime import date
from pathlib import Path

import django
from django.conf import settings

if (os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.c06_05.settings"
        or not settings.VALUATION_SETUP or not __debug__):
    raise RuntimeError("isolated setup required")
django.setup()

from apps.access_control.models import ProjectAccess
from django.utils import timezone
from django.core.management import call_command
from django.db import connection, transaction
from psycopg import sql

from tests.test_s2_acc_01_acceptance import AccountingDraftAcceptanceTests, models
from .report import TYPES, CLASSES, interval, seal, report, json


def pack(company):
    journal = []

    def pair(ref, day, debit, credit, value, flow):
        for account, amount in [(debit,value),(credit,-value)]:
            journal.append(dict(ref=ref,key=ref+"/"+account,account=account,day=day,
                                document=day,amount=amount,flow=flow,version=1,center="admin"))

    pair("OB1", "2025-12-31", "cash", "capital", 1000000, "opening")
    pair("TR1", "2026-12-01", "bank", "cash", 200000, "internal")
    pair("EX1", "2026-12-02", "admin", "bank", 30000, "operating")
    manual = {}
    for key, value in zip(TYPES, [1200, 0, None, 350], strict=True):
        manual[key] = dict(value=value,state="known" if value is not None else "na",
                           document="LAB-"+key, version="V1", author="publisher", reviewer="checker",
                           classified="2025-12-30", reviewed="2025-12-31")
    # Separate confirmed control balances, not calculated from the lines above.
    confirmed = {str(i): dict(cash=1000000,bank=0,stock=0,admin=0,service=0,supplier=0)
                 for i in range(1,12)}
    confirmed["12"] = dict(cash=800000,bank=170000,stock=0,admin=30000,service=100000,supplier=100000)
    scope = [
        dict(company=str(company),kind=k,party="none",project=q,owner="N",pool="stock-1",
             ref=k+"-"+q,id=k+q,proof="AUX-"+k,amount=0)
        for k in sorted(CLASSES) for q in ("DEMO-A","DEMO-B")]
    return dict(company=str(company),centers={"DEMO-A":"P-A","DEMO-B":"P-B"},
                opening=dict(reference="OB1",version=1,approved="MGR-OB1",cut="2026-01-01",
                             balances={"cash":1000000,"capital":-1000000}),controls={
                    str(i):[dict(item,cut=str(interval(i)[1])) for item in scope]
                    for i in range(1,13)},currency="EGP",opening_batch="OB1",approval="LAB-Approved-V1",
                references=dict(prepared=os.environ["CL_OPEN"],settlement=os.environ["CL_CONTROL"]),
                journal=journal, classification=manual, confirmations=confirmed,
                inactive={k:dict(ref="NONE-"+k,amount=0,basis="zero") for k in sorted(CLASSES)})


def grants(cur):
    cur.execute(sql.SQL("CREATE ROLE valuation_web LOGIN NOINHERIT PASSWORD {}").format(
        sql.Literal(os.environ["VALUATION_WEB_PASSWORD"])))
    cur.execute(sql.SQL("REVOKE CREATE,TEMP ON DATABASE {} FROM PUBLIC").format(
        sql.Identifier(settings.DATABASES["default"]["NAME"])))
    cur.execute("""
        GRANT SELECT ON auth_user,auth_group,auth_permission,auth_user_groups,
            auth_user_user_permissions,auth_group_permissions,projects_project,projects_worknode,
            projects_party,access_control_projectaccess,django_content_type TO valuation_web;
        GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO valuation_web;
        SELECT set_config('erp.runtime_role','valuation_web',true)
    """)
    policy = Path("ops/postgres/s2_acc_01_runtime_grants.sql").read_text()
    cur.execute("DO "+policy.partition("DO ")[2].rpartition("COMMIT;")[0])
    cur.execute(Path(__file__).with_name("guard.sql").read_text())


@transaction.atomic
def seed():
    call_command("loaddata","s1_03_demo",verbosity=0)
    case = AccountingDraftAcceptanceTests()
    case.setUp()
    case.window.delete()
    for i in range(1,14):
        first,last = interval(i) if i<=12 else (date(2027,1,1),date(2027,2,1))
        models.AnalysisWindow.objects.create(company=case.company,starts_on=first,ends_on=last)
    limited = case.employee("restricted","OPERATOR")
    case.approver.user_permissions.add(case.permission("acc_post"))
    with connection.cursor() as cur:
        grants(cur)
        for user,duty in ((case.preparer,"review"),(case.approver,"close"),
                          (limited,"limited"),(case.outside,None)):
            user.set_password(os.environ["VALUATION_PASSWORD"])
            user.save()
            if duty:
                cur.execute("INSERT INTO cl_duty VALUES(%s,%s)",[user.pk,duty])
            if duty in ("review","close"):
                user.user_permissions.add(case.permission("acc_company"))
                ProjectAccess.objects.create(user=user,project=case.other_project,granted_by=user,
                    role="MANAGER" if duty=="close" else "OPERATOR",granted_at=timezone.now())
        cur.execute("SET LOCAL ROLE valuation_web")
        receipt = case.post(case.review(case.submit(case.prepare(document_date=date(2026,11,30)))))
        print("CL02 #31 receipt",receipt.pk,receipt.fingerprint)
        cur.execute("RESET ROLE")
        data = pack(case.company.pk)
        cur.execute("INSERT INTO cl_source VALUES(true,%s,%s,%s,%s)",
                    [case.company.pk,case.project.pk,json.dumps(data),seal(data)])
        for i in range(1,14):
            cur.execute("INSERT INTO cl_certificate VALUES(%s,cl_population(%s),%s)",
                        [i,i,json.dumps(report(i,data))])
        print("CL01/03 seal",seal(data),data["references"])


if __name__ == "__main__":
    seed()

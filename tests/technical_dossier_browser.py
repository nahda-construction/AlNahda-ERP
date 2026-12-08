"""Real #51 + #53 browser records and an isolated GET-only dossier."""
from datetime import date, datetime
from contextlib import contextmanager
from decimal import Decimal
import os
import re
from secrets import token_hex
from types import SimpleNamespace

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection
from tests.milestone_reference_browser import PAGE as STAGE_PAGE, provision as provision_stage
from tests.technical_history_browser import PAGE as QUANTITY_PAGE, provision as provision_quantity

DOSSIER = "/employees/contracts/technical-dossier/"
PROFILES = {
    "quantity": ("erp_technical_history_", "erp_history_", "technical_history", QUANTITY_PAGE, provision_quantity),
    "stage": ("erp_milestone_ref_", "erp_milestone_", "milestone_reference", STAGE_PAGE, provision_stage),
    "dossier": ("erp_technical_dossier_", "erp_dossier_", "technical_dossier", DOSSIER, None),
}
TRANSITIONS = {("quantity", "stage"), ("stage", "dossier"), ("dossier", "quantity"),
               ("quantity", "dossier"), ("dossier", "stage")}


def provision_reader(connection, db, role, password):
    ident = sql.Identifier(role)
    with connection.cursor() as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(ident,sql.Literal(password)))
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]),ident))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident))
        c.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
            GRANT EXECUTE ON FUNCTION public.contracts_dossier_read(bigint,bigint,uuid,integer) TO {};
        """).format(ident,ident,ident,ident))
    with runtime_connection(db,role,password) as read:
        assert read.execute("""
            SELECT has_table_privilege(current_user,'contracts_synthetictechnicalhistorymeasurement','SELECT,INSERT,UPDATE,DELETE'),
               has_table_privilege(current_user,'contracts_synthetictechnicalhistorycheck','SELECT,INSERT,UPDATE,DELETE'),
               has_table_privilege(current_user,'contracts_syntheticmilestonereference','SELECT,INSERT,UPDATE,DELETE'),
               has_table_privilege(current_user,'contracts_syntheticmilestonereview','SELECT,INSERT,UPDATE,DELETE'),
               has_table_privilege(current_user,'contracts_synthetictechnicalmeasureassignment','SELECT,INSERT,UPDATE,DELETE'),
               has_table_privilege(current_user,'contracts_syntheticmilestoneassignment','SELECT,INSERT,UPDATE,DELETE'),
               has_function_privilege(current_user,'public.contracts_history_record(bigint,uuid,integer,uuid,smallint,uuid,text,text)','EXECUTE'),
               has_function_privilege(current_user,'public.contracts_history_check(bigint,uuid,integer,uuid,uuid)','EXECUTE'),
               has_function_privilege(current_user,'public.contracts_milestone_record(bigint,uuid,integer,uuid,text)','EXECUTE'),
               has_function_privilege(current_user,'public.contracts_milestone_check(bigint,uuid,integer,uuid,text,uuid)','EXECUTE')
        """).fetchone() == (False,)*10


def rotate(db, old, new, oid, role, tag):
    old_prefix, retired_prefix, *_ = PROFILES[old]
    new_prefix = PROFILES[new][0]
    if not ((old,new) in TRANSITIONS and re.fullmatch(r"[a-f0-9]{12}",tag)
        and db["NAME"]==old_prefix+tag and db["HOST"]=="127.0.0.1"
        and re.fullmatch(retired_prefix+r"[a-f0-9]{10}",role)):
        raise RuntimeError("Refusing to rotate a non-fixture database/runtime.")
    with runtime_connection(db,db["USER"],db["PASSWORD"]) as setup:
        assert setup.execute("""
            SELECT oid FROM pg_database WHERE datname=current_database()
            AND datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
        """).fetchone()==(oid,)
        assert setup.execute("SELECT count(*) FROM pg_stat_activity WHERE datid=%s AND pid<>pg_backend_pid()",[oid]).fetchone()==(0,)
        assert setup.execute("""
            SELECT count(*) FROM pg_shdepend JOIN pg_roles ON refobjid=oid
            WHERE rolname=%s AND deptype='o' AND refclassid='pg_authid'::regclass
        """,[role]).fetchone()==(0,)
        for statement in ("ALTER ROLE {} NOLOGIN","DROP OWNED BY {}","DROP ROLE {}"):
            setup.execute(sql.SQL(statement).format(sql.Identifier(role)))
    with runtime_connection(db|{"NAME":"postgres"},db["USER"],db["PASSWORD"]) as setup:
        setup.autocommit=True
        name=new_prefix+tag
        assert setup.execute("SELECT oid FROM pg_database WHERE datname=%s",[db["NAME"]]).fetchone()==(oid,)
        assert setup.execute("SELECT count(*) FROM pg_stat_activity WHERE datid=%s",[oid]).fetchone()==(0,)
        assert setup.execute("SELECT to_regrole(%s)",[role]).fetchone()==(None,)
        assert setup.execute("SELECT oid FROM pg_database WHERE datname=%s",[name]).fetchone() is None
        setup.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(db["NAME"]),sql.Identifier(name)))
        assert setup.execute("SELECT oid FROM pg_database WHERE datname=%s",[name]).fetchone()==(oid,)
        return name


def run():
    name=os.environ.get("POSTGRES_DB","")
    start=re.fullmatch(r"erp_technical_history_([a-f0-9]{12})",name)
    if not __debug__ or not start or os.environ.get("POSTGRES_HOST")!="127.0.0.1":
        raise SystemExit("Use only a fresh dedicated PostgreSQL 18 cluster on loopback.")
    scenario=os.environ.get("DOSSIER_CASE","both")
    assert scenario in {"both","single"}
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404, resolve
    from django.utils import timezone
    from apps.access_control.models import ProjectAccess
    from apps.accounting import models as acc
    from apps.contracts import models as contracts
    from apps.costing.models import CostEffect
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project, WorkNode
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for urls in ("config.urls","config.owner_urls","config.technical_measure_urls",
                 "config.technical_history_urls","config.milestone_reference_urls"):
        try:
            resolve(DOSSIER,urlconf=urls)
        except Resolver404:
            continue
        raise AssertionError("Dossier leaked into an existing route tree.")
    db=settings.DATABASES["default"].copy()
    version=connection.pg_version
    assert version//10000==18 and not Project.objects.exists()
    with connection.cursor() as c:
        c.execute("""SELECT d.oid,host(inet_server_addr()),inet_server_port(),r.rolname
          FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE datname=current_database()""")
        oid,host,port,owner=c.fetchone()
    assert (host,port,owner)==("127.0.0.1",int(db["PORT"]),db["USER"])
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture=AtomicInvoicePayableTests()
    fixture.setUp()
    case=fixture.case
    common=fixture.employee("synthetic-dossier-quantity",case.project,role="VIEWER")
    stage_engineer=(fixture.employee("synthetic-dossier-stage-only",case.project,role="VIEWER")
                    if scenario=="single" else common)
    other_named=fixture.employee("synthetic-dossier-other",fixture.other_project,role="VIEWER")
    same_project_unnamed=fixture.employee("synthetic-dossier-no-pair",case.project,role="VIEWER")
    stage_leaf=WorkNode.objects.create(project=case.project,parent=case.node.parent,parent_type="SCOPE",node_type="ITEM",
        code="SYN-DOSSIER-STAGE",name="Distinct milestone execution leaf")
    foreign_parent=WorkNode.objects.create(project=fixture.other_project,node_type="SCOPE",
        code="SYN-DOSSIER-FOREIGN",name="Outside project")
    foreign_leaf=WorkNode.objects.create(project=fixture.other_project,parent=foreign_parent,parent_type="SCOPE",node_type="ITEM",
        code="SYN-DOSSIER-FOREIGN-LEAF",name="Outside stage leaf")
    quantity=contracts.SyntheticTechnicalMeasureAssignment.objects.create(
        project=case.project,execution_item=case.node,recorder=fixture.operator,engineer=common,
        assignment_reference="SYN-INDEPENDENT-QUANTITIES")
    milestone=contracts.SyntheticMilestoneAssignment.objects.create(project=case.project,execution_item=stage_leaf,
        recorder=fixture.operator,engineer=stage_engineer,milestone_code="SYN-INDEPENDENT-STAGE",evidence_version="V1")
    other_stage=contracts.SyntheticMilestoneAssignment.objects.create(project=fixture.other_project,execution_item=foreign_leaf,
        recorder=fixture.other,engineer=other_named,milestone_code="SYN-FOREIGN-STAGE",evidence_version="V9")
    # A synthetic external/owner-side account, deliberately outside ERP_EMPLOYEE membership.
    from django.contrib.auth import get_user_model
    owner_user=get_user_model().objects.create_user(username="synthetic-dossier-owner")
    actors=(common,stage_engineer,other_named,same_project_unnamed,fixture.operator,fixture.other,owner_user)
    password=token_hex(16)
    for user in actors:
        user.set_password(password)
        user.save(update_fields=["password"])

    def source_rows():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            contracts.SyntheticTechnicalHistoryMeasurement,contracts.SyntheticTechnicalHistoryCheck,
            contracts.SyntheticMilestoneReference,contracts.SyntheticMilestoneReview,
        ))

    def no_effects():
        assert not any(model.objects.exists() for model in (
            purch.PurchaseEvidence,purch.ReceiptEvidence,purch.SupplierInvoice,purch.MatchDecision,purch.SupplierInvoiceApproval,
            acc.JournalDraft,acc.LedgerPosting,acc.LedgerLine,acc.SupplierMovement,acc.PostingReceipt,acc.ServiceAccrualClaim,
            StockMovement,CostEffect,contracts.SyntheticTechnicalMeasurement,contracts.SyntheticTechnicalMeasureCheck,
        ))

    assert source_rows()==([],[],[],[])
    no_effects()
    os.environ["GUNICORN_CMD_ARGS"]="--workers 2"
    launch=os.environ.get("FLOW_CHROMIUM")
    live=SimpleNamespace(profile="quantity",role=None)

    @contextmanager
    def app(profile, **overrides):
        prefix,role_prefix,settings_module,page,provision=PROFILES[profile]
        assert db["NAME"]==prefix+start[1]
        if live.role is None:
            live.role=role_prefix+token_hex(5)
            live.password=token_hex(16)
            (provision or provision_reader)(connection,db,live.role,live.password)
            connection.close()
        secret=token_hex(48)
        params={"project":str(case.project.id),"oid":oid,"database":db["NAME"],"role":live.role,"port":db["PORT"]}
        if profile=="dossier":
            params|={"quantity_assignment":quantity.id,"milestone_assignment":milestone.id,"employee":common.id}
        else:
            params["entitlement"]=(quantity if profile=="quantity" else milestone).id
        params|=overrides
        scope=signing.dumps(params,key=secret,salt="erp.synthetic-"+settings_module.replace("_","-"))
        with serve(f"config.{settings_module}_settings",db["NAME"],live.role,live.password,secret,
            **{f"ERP_{settings_module.upper()}_SCOPE":scope}) as origin:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(**({"executable_path":launch} if launch else {}))
                yield browser,origin,page
                browser.close()

    def advance(profile):
        connection.close()
        db["NAME"]=rotate(db,live.profile,profile,oid,live.role,start[1])
        connection.settings_dict["NAME"]=db["NAME"]
        live.profile=profile
        live.role=None

    def record_quantity(browser,origin,page,source,amount,execution_document_date=None):
        recorder=login(browser,origin,fixture.operator,password,page,use_next=False)
        expect(recorder.locator('[name="source"]')).to_have_value("")
        for field,val in {"source":source,"quantity":amount}.items():
            recorder.locator(f'[name="{field}"]').fill(val)
        if execution_document_date is not None:
            recorder.locator('[name="execution_document_date"]').fill(execution_document_date)
        recorder.get_by_role("button",name="حفظ الحصر الفني").click()
        return recorder.locator("[data-saved]").get_attribute("data-saved")

    def check_quantity(browser,origin,page,snapshot):
        engineer=login(browser,origin,common,password,page,use_next=False)
        expect(engineer.locator('[name="snapshot"]')).to_have_value(snapshot)
        engineer.get_by_role("button",name="تحقق فنيًا من النسخة الحالية").click()
        expect(engineer.locator("[data-saved]")).to_have_attribute("data-saved",snapshot)

    def assert_denied(response):
        assert response.status==404, response.status
        assert not {"x-dossier-count","x-source-count"} & response.headers.keys()
        body=response.text()
        assert "data-review-time" not in body
        assert all(marker not in body for marker in ("SYN-DOSSIER","SYN-EXTERNAL-STAGE","SYN-INDEPENDENT","SYN-FOREIGN","2024-02-29"))

    def assert_review_time(node, stored):
        if stored is None:
            expect(node).to_have_count(0)
            return
        expect(node).to_have_count(1)
        raw = node.get_attribute("datetime")
        assert raw and re.fullmatch(r"\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})", raw), raw
        shown = datetime.fromisoformat(raw)
        assert shown.utcoffset() is not None and stored.utcoffset() is not None and shown == stored
        expect(node).to_have_attribute("dir", "ltr")
        expect(node).to_have_text(raw.replace("T", " ", 1))

    def stage_status(view,state,snapshot=None,reviewed_at=None):
        section=view.locator('section[aria-labelledby="milestone-section"]')
        expect(section.get_by_text("SYN-INDEPENDENT-STAGE",exact=True)).to_have_count(1)
        expect(section.get_by_text("V1",exact=True)).to_have_count(1)
        for kind,label in {
            "absent":"لا يوجد مرجع مسجل.",
            "pending":"المرجع محفوظ وينتظر المراجعة الفنية",
            "reviewed":"تمت مراجعة مرجع دليل المرحلة فنيًا",
        }.items():
            expect(section.get_by_text(label,exact=True)).to_have_count(1 if kind==state else 0)
        expect(section.get_by_text("مراجعة المرجع لا تثبت صحة المستند أو إنجاز المرحلة.",exact=True)).to_have_count(1)
        expect(section.get_by_text(re.compile(r"^المرحلة مكتملة|^تم إنجاز المرحلة|^مستحق|^تم اعتماد المرحلة"))).to_have_count(0)
        assert_review_time(section.locator("time[data-review-time]"),reviewed_at)
        expect(section.get_by_text("وقت المراجعة الفنية للمرجع:",exact=False)).to_have_count(1 if state=="reviewed" else 0)
        if state=="absent":
            expect(section.locator("[data-reference]")).to_have_count(0)
        else:
            expect(section.locator(f'[data-reference="{snapshot}"]')).to_have_text("SYN-EXTERNAL-STAGE-REFERENCE")

    with app("quantity") as (browser,origin,page):
        first=record_quantity(browser,origin,page,"SYN-DOSSIER-FROM-20","20","2024-02-29")
        check_quantity(browser,origin,page,first)
        second=record_quantity(browser,origin,page,"SYN-DOSSIER-FROM-15","15")
        if scenario=="single":
            missing=login(browser,origin,stage_engineer,password,page)
            assert_denied(missing.request.get(origin+page))
    baseline=source_rows()
    assert [str(row["id"]) for row in baseline[0]]==sorted([first,second])
    dates={str(row["id"]):row["execution_document_date"] for row in baseline[0]}
    assert dates=={first:date(2024,2,29),second:None}
    assert len(baseline[1])==1 and str(baseline[1][0]["measurement_id"])==first
    if scenario=="both":
        advance("dossier")
        with app("dossier") as (browser,origin,page):
            view=login(browser,origin,common,password,page,use_next=False)
            stage_status(view,"absent")
            view.reload()
            stage_status(view,"absent")
        assert source_rows()==baseline
    advance("stage")
    assert source_rows()==baseline

    def record_stage(browser,origin,page):
        recorder=login(browser,origin,fixture.operator,password,page,use_next=False)
        expect(recorder.locator('[name="source"]')).to_have_value("")
        recorder.locator('[name="source"]').fill("SYN-EXTERNAL-STAGE-REFERENCE")
        recorder.get_by_role("button",name="حفظ مرجع الدليل").click()
        return recorder.locator("[data-snapshot]").get_attribute("data-snapshot")

    def review_stage(browser,origin,page,snapshot):
        engineer=login(browser,origin,stage_engineer,password,page,use_next=False)
        expect(engineer.locator('[name="snapshot"]')).to_have_value(snapshot)
        engineer.get_by_role("button",name="راجع المرجع فنيًا").click()
        expect(engineer.locator("p[role=status]")).to_have_text("تمت مراجعة مرجع دليل المرحلة فنيًا")

    with app("stage") as (browser,origin,page):
        stage_id=record_stage(browser,origin,page)
        if scenario=="single":
            review_stage(browser,origin,page,stage_id)
            missing=login(browser,origin,common,password,page)
            assert_denied(missing.request.get(origin+page))
    if scenario=="both":
        unreviewed=source_rows()
        assert unreviewed[:2]==baseline[:2] and len(unreviewed[2])==1 and not unreviewed[3]
        advance("dossier")
        with app("dossier") as (browser,origin,page):
            view=login(browser,origin,common,password,page,use_next=False)
            stage_status(view,"pending",stage_id)
            view.reload()
            stage_status(view,"pending",stage_id)
        assert source_rows()==unreviewed
        advance("stage")
        with app("stage") as (browser,origin,page):
            review_stage(browser,origin,page,stage_id)
        assert source_rows()[:3]==unreviewed[:3]
    pending=source_rows()
    assert pending[:2]==baseline[:2] and len(pending[2])==len(pending[3])==1
    assert str(pending[2][0]["id"])==str(pending[3][0]["reference_id"])==stage_id
    no_effects()
    advance("dossier")
    assert source_rows()==pending

    def assert_dossier(view,total,status,witnessed):
        checks={str(row["measurement_id"]):row["checked_at"] for row in witnessed[1]}
        expect(view.locator("#technical-total")).to_have_text(re.compile(rf"{total}(?:[.,]0+)?\s*m²"))
        expect(view.locator(f'[data-measurement="{first}"]')).to_contain_text(
            re.compile(r"SYN-DOSSIER-FROM-20.*20(?:[.,]0+)?.*تم التحقق الفني",re.S))
        expect(view.locator(f'[data-measurement="{second}"]')).to_contain_text(status)
        expect(view.locator(f'[data-measurement="{second}"]')).to_contain_text(re.compile(r"15(?:[.,]0+)?\s*m²"))
        dated=view.locator(f'[data-measurement="{first}"]')
        expect(dated).to_contain_text("تاريخ التنفيذ الوارد في الدليل")
        expect(dated.locator("time:not([data-review-time])")).to_have_attribute("datetime","2024-02-29")
        expect(dated.locator("time:not([data-review-time])")).to_have_text("2024-02-29")
        undated=view.locator(f'[data-measurement="{second}"]')
        expect(undated).to_contain_text("تاريخ التنفيذ غير مثبت")
        expect(undated.locator("time:not([data-review-time])")).to_have_count(0)
        assert_review_time(dated.locator("time[data-review-time]"),checks[first])
        assert_review_time(undated.locator("time[data-review-time]"),checks.get(second))
        stage_status(view,"reviewed",stage_id,witnessed[3][0]["reviewed_at"])
        expect(view.locator("form,button")).to_have_count(0)
        assert "SYN-FOREIGN-STAGE" not in view.content()

    if scenario=="single":
        # Both manifests select the correct employee, project and exact fixture pair.
        # Each employee successfully used their own normal source above. Neither
        # independently commissioned source entitlement is sufficient for this view.
        for actor in (common,stage_engineer):
            with app("dossier",employee=actor.id) as (browser,origin,page):
                signed_login=login(browser,origin,actor,password,page)
                assert "sessionid" in {cookie["name"] for cookie in signed_login.context.cookies()}
                assert_denied(signed_login.request.get(origin+page))
        assert source_rows()==pending
        no_effects()
        print(f"single: same-project exactly-one-source engineers denied (both directions), same DB OID {oid}; unchanged evidence")
        return

    with app("dossier") as (browser,origin,page):
        view=login(browser,origin,common,password,page,use_next=False)
        assert_dossier(view,20,"في انتظار التحقق الفني",pending)
        head=view.request.head(origin+page)
        assert head.status==200 and head.body()==b""
        csrf=next(cookie["value"] for cookie in view.context.cookies() if cookie["name"]=="csrftoken")
        assert view.request.post(origin+page,form={"action":"publish","csrfmiddlewaretoken":csrf}).status==405
        assert_denied(view.request.get(origin+page+f"?milestone={other_stage.id}"))
        assert_denied(browser.new_page().goto(origin+page))
        for user in (other_named,same_project_unnamed,fixture.operator):
            hidden=login(browser,origin,user,password,page)
            assert_denied(hidden.request.get(origin+page))
        assert browser.new_page().goto(origin+page).status==404
    with app("dossier",milestone_assignment=other_stage.id) as (browser,origin,page):
        mismatch=login(browser,origin,common,password,page)
        assert_denied(mismatch.request.get(origin+page))
    with app("dossier",employee=owner_user.id) as (browser,origin,page):
        # Owner/nonemployee cannot get a dossier even if named by a bad local commissioning manifest.
        outside=browser.new_page()
        outside.goto(origin+"/employees/login/")
        outside.locator('[name="username"]').fill(owner_user.username)
        outside.locator('[name="password"]').fill(password)
        outside.locator('button[type="submit"]').click()
        assert_denied(outside.request.get(origin+page))
    assert source_rows()==pending
    no_effects()
    advance("quantity")
    with app("quantity") as (browser,origin,page):
        check_quantity(browser,origin,page,second)
    reviewed=source_rows()
    assert reviewed[0]==pending[0] and reviewed[2:]==pending[2:] and len(reviewed[1])==2
    assert pending[1][0] in reviewed[1]
    assert [row["current"] for row in sorted(reviewed[0],key=lambda item:item["ordinal"]) ]==[Decimal(20),Decimal(15)]
    advance("dossier")
    assert source_rows()==reviewed
    with app("dossier") as (browser,origin,page):
        browser_version=browser.version
        view=login(browser,origin,common,password,page,use_next=False)
        assert_dossier(view,35,"تم التحقق الفني",reviewed)
        view.reload()
        assert_dossier(view,35,"تم التحقق الفني",reviewed)
        session=next(c["value"] for c in view.context.cookies() if c["name"]=="sessionid")

        @owner_db
        def revoke_current_scope():
            assert ProjectAccess.objects.filter(user=common,project=case.project,active=True).update(
                active=False,revoked_at=timezone.now())==1

        revoke_current_scope()
        assert_denied(view.reload())
        assert next(c["value"] for c in view.context.cookies() if c["name"]=="sessionid")==session
    assert source_rows()==reviewed
    no_effects()
    print("Technical-review timestamps: exact stored aware quantities and milestone times, separate from documentary dates;"
          " hidden on pending and after same-session authorization withdrawal.")
    print(f"Chromium {browser_version}; PostgreSQL {version}; same DB OID {oid}; "
          f"two distinct assignment leaves, original {first}/{second}/{stage_id}; "
          "stage absent → unreviewed → reviewed; dated and undated source rows; 20 pending → 35; zero writes from reader")


if __name__=="__main__":
    run()

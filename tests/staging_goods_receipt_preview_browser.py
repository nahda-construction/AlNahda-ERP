"""Real staging HTTPS and the original #90 witness, no matching or stock mutations."""
from datetime import timedelta
from hashlib import sha256
import os
from pathlib import Path
import re
from secrets import token_hex

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql
from psycopg.types.json import Jsonb

from tests.invoice_pilot_browser_acceptance import owner_db,runtime_connection
from tests.staging_progress_browser import LOGIN,OWNER,STAFF,staging

PAGE="/employees/purchasing/goods-receipt-preview/"


def run():
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection
    from django.urls import Resolver404,resolve
    from django.utils import timezone
    from apps.access_control.models import ProjectAccess
    from apps.access_control.policies import EMPLOYEE_GROUP
    from apps.accounting import models as accounting
    from apps.costing import models as costing
    from apps.inventory import models as inventory
    from apps.projects.models import Party,Project
    from apps.purchasing import models as purchasing
    from tests.goods_witness_acceptance import GoodsWitnessTests
    from tests.goods_witness_entry import SALT,MAX_AGE_SECONDS,record_goods_witness
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    db=settings.DATABASES["default"]
    assert db["PORT"]=="5432" and connection.pg_version//10000==18 and not Project.objects.exists()
    for urlconf in ("config.urls","config.owner_urls","config.service_acceptance_urls"):
        try:
            resolve(PAGE,urlconf=urlconf)
        except Resolver404:
            pass
        else:
            raise AssertionError("GOODS preview mounted in uncommissioned URLConf")
    with connection.cursor() as cur:
        cur.execute("""SELECT oid,current_database(),host(inet_server_addr()),inet_server_port(),
                       datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
                       FROM pg_database WHERE datname=current_database()""")
        oid,name,host,port,admin=cur.fetchone()
        assert (name,host,port,admin)==(db["NAME"],"127.0.0.1",5432,True)
        cur.execute(Path(__file__).with_name("fixtures").joinpath("goods_witness.sql").read_text(),params=None)
        cur.execute(Path(__file__).with_name("fixtures").joinpath("goods_preview_reader.sql").read_text(),params=None)
    call_command("loaddata","s1_03_demo",verbosity=0)
    fixture=GoodsWitnessTests()
    fixture.project=Project.objects.get(code="DEMO-A")
    fixture.vendor=Party.objects.create(code="SYN-GOODS-READ-SUP",name="Synthetic supplier",identity_kind="EXTERNAL")
    company=Party.objects.get(identity_kind="COMPANY")
    owner=fixture.project.owner_party
    recorder=get_user_model().objects.create_user(username="synthetic-goods-preview-retired")
    recorder.groups.add(Group.objects.get_or_create(name=EMPLOYEE_GROUP)[0])
    subject=PurchasingMatchTests.employee("synthetic-goods-preview-named",fixture.project,role="VIEWER")
    peer=PurchasingMatchTests.employee("synthetic-goods-preview-peer",fixture.project,role="VIEWER")
    foreign_project=Project.objects.get(code="DEMO-B")
    other=PurchasingMatchTests.employee("synthetic-goods-preview-other",foreign_project,role="VIEWER")
    password=token_hex(16)
    for actor in (subject,peer,other):
        actor.set_password(password)
        actor.save(update_fields=["password"])
    purchase_line=fixture.purchase(kind="GOODS")
    line=fixture.receipt(purchase_line,40,rejected=10,received=55,coverage="SYN-RECEIPT-PREVIEW")
    material=inventory.Material.objects.create(code="SYN-ITEM",name="Synthetic goods",base_unit="EA",valuation_method="DEMO_METHOD")
    wh=inventory.Warehouse.objects.create(code="SYN-RECEIVE",name="Synthetic receiving warehouse")
    other_wh=inventory.Warehouse.objects.create(code="SYN-OTHER",name="Other synthetic warehouse")
    pool=inventory.ValuationPool.objects.create(scope_type="PROJECT_STOCK",project=fixture.project,owner=owner,material=material)
    inventory.StockLocationBalance.objects.create(pool=pool,warehouse=wh)
    source={"company":str(company.pk),"project":str(fixture.project.pk),"line":str(line.pk),"pool":str(pool.pk),
            "owner":str(owner.pk),"warehouse":str(wh.pk),"material":str(material.pk),"unit":line.unit}
    old_role="goods_witness_"+token_hex(5)
    old_password=token_hex(16)
    permit={"database":name,"oid":oid,"port":port,"role":old_role,
            "actor":recorder.pk,"username":recorder.username,"source":source}
    token=signing.dumps(permit,salt=SALT)
    role,role_password,secret="erp_goodsread_"+token_hex(5),token_hex(16),token_hex(48)
    with connection.cursor() as cur:
        cur.execute("INSERT INTO goods_witness_test.admission(scope,token_digest,expires_at) VALUES(%s,%s,%s)",
                    [Jsonb(permit),sha256(token.encode()).digest(),timezone.now()+timedelta(seconds=MAX_AGE_SECONDS)])
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(sql.Identifier(old_role),sql.Literal(old_password)))
        cur.execute(sql.SQL("""GRANT USAGE ON SCHEMA goods_witness_test TO {};
          GRANT EXECUTE ON FUNCTION goods_witness_test.record(text,bigint,jsonb) TO {};""").format(sql.Identifier(old_role),sql.Identifier(old_role)))
    with runtime_connection(db,old_role,old_password) as write:
        saved=record_goods_witness(write,token=token,actor=recorder,source=source)
    with connection.cursor() as cur:
        cur.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(old_role)))
        cur.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION goods_witness_test.record(text,bigint,jsonb) FROM {}").format(sql.Identifier(old_role)))
        cur.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=%s",[old_role])
        assert cur.fetchone()==(False,)
        role_ident=sql.Identifier(role)
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(role_ident,sql.Literal(role_password)))
        cur.execute(sql.SQL("""GRANT USAGE ON SCHEMA public,goods_witness_test TO {};
          GRANT EXECUTE ON FUNCTION goods_witness_test.read_preview(text,integer) TO {};
          GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {};
          GRANT UPDATE(last_login,password) ON public.auth_user TO {};
          GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};""").format(*([role_ident]*5)))
    recorder.is_active=False
    recorder.save(update_fields=["is_active"])

    @owner_db
    def snapshot():
        with connection.cursor() as cur:
            cur.execute("SELECT source_line,id,evidence,fingerprint FROM goods_witness_test.witness")
            witness=cur.fetchall()
        watched=(purchasing.PurchaseEvidence,purchasing.PurchaseLine,purchasing.ReceiptEvidence,
            purchasing.ReceiptLine,purchasing.MatchDecision,purchasing.MatchAllocation,purchasing.SupplierInvoice,
            inventory.StockLocationBalance,inventory.StockMovement,costing.CostEffect,
            accounting.JournalDraft,accounting.LedgerPosting,accounting.LedgerLine,accounting.SupplierMovement)
        return witness,tuple(tuple(m.objects.order_by("pk").values()) for m in watched)

    def commission(src):
        @owner_db
        def install():
            scope={"database":name,"oid":oid,"port":port,"role":role,"employee":subject.pk,
                   "retired_recorder":old_role,"source":src,"witness":saved["id"]}
            signed=signing.dumps(scope,key=secret,salt="erp.goods-receipt-preview.synthetic")
            with connection.cursor() as cur:
                cur.execute("""INSERT INTO goods_witness_test.reader(scope,token_digest,expires_at) VALUES(%s,%s,%s)
                    ON CONFLICT(singleton) DO UPDATE SET scope=excluded.scope,token_digest=excluded.token_digest,
                        expires_at=excluded.expires_at""",
                    [Jsonb(scope),sha256(signed.encode()).digest(),timezone.now()+timedelta(minutes=10)])
            return signed
        return install()

    @owner_db
    def add_second_receipt():
        refreshed_line=purchasing.PurchaseLine.objects.select_related("purchase").get(pk=purchase_line.pk)
        fixture.receipt(refreshed_line,20,rejected=0,received=20,coverage="SYN-RECEIPT-SECOND")

    @owner_db
    def revoke():
        assert ProjectAccess.objects.filter(project=fixture.project,user=subject,active=True).update(
            active=False,revoked_at=timezone.now())==1

    stable=snapshot()
    assert len(stable[0])==1
    assert stable[0][0][1].hex==saved["id"].replace("-","")
    with runtime_connection(db,role,role_password) as read:
        assert read.execute("""SELECT
          has_table_privilege(current_user,'goods_witness_test.witness','SELECT,INSERT,UPDATE,DELETE'),
          has_table_privilege(current_user,'public.purchasing_receiptline','SELECT,INSERT,UPDATE'),
          has_function_privilege(current_user,'goods_witness_test.record(text,bigint,jsonb)','EXECUTE'),
          has_table_privilege(current_user,'public.inventory_stocklocationbalance','UPDATE'),
          has_table_privilege(current_user,'public.accounting_ledgerposting','INSERT')
        """).fetchone()==(False,)*5
    common_env={"DJANGO_SETTINGS_MODULE":"config.staging_settings","DJANGO_SECRET_KEY":secret,
                "ERP_STAGING_INTERNAL_HOST":STAFF,"ERP_STAGING_OWNER_HOST":OWNER,
                "POSTGRES_USER":role,"POSTGRES_PASSWORD":role_password}

    def signin(browser,origin,user):
        page=browser.new_context(ignore_https_errors=True).new_page()
        page.goto(origin+LOGIN+"?next="+PAGE)
        page.locator('[name="username"]').fill(user.username)
        page.locator('[name="password"]').fill(password)
        with page.expect_response(lambda r:r.request.method=="POST" and r.url.startswith(origin+LOGIN)) as result:
            page.locator('button[type="submit"]').click()
        assert result.value.status==302
        page.wait_for_url(origin+PAGE)
        return page

    def denial(response):
        assert response.status==404 and "no-store" in response.headers["cache-control"]
        assert response.text()=="معاينة الاستلام غير متاحة."

    def enabled(src):
        return common_env|{"ERP_STAGING_GOODS_RECEIPT_PREVIEW":"1","ERP_STAGING_GOODS_RECEIPT_SCOPE":commission(src)}

    with sync_playwright() as pw:
        options={"args":[f"--host-resolver-rules=MAP {STAFF} 127.0.0.1, MAP {OWNER} 127.0.0.1","--no-proxy-server"]}
        if os.environ.get("FLOW_CHROMIUM"):
            options["executable_path"]=os.environ["FLOW_CHROMIUM"]
        browser=pw.chromium.launch(**options)
        with staging(common_env) as (origin,_):
            off=signin(browser,origin,subject)
            assert off.goto(origin+PAGE).status==404
        for bad in (source|{"owner":str(company.pk)},source|{"warehouse":str(other_wh.pk)},source|{"project":str(foreign_project.pk)}):
            with staging(enabled(bad)) as (origin,_):
                page=signin(browser,origin,subject)
                denial(page.goto(origin+PAGE))
        with staging(enabled(source)) as (origin,owner_origin):
            anonymous=browser.new_context(ignore_https_errors=True).new_page()
            denial(anonymous.goto(origin+PAGE))
            assert anonymous.goto(owner_origin+PAGE).status==404
            for outside in (peer,other):
                denied=signin(browser,origin,outside)
                denial(denied.goto(origin+PAGE))
            def assert_single_receipt_preview(page):
                expect(page.locator("html")).to_have_attribute("dir","rtl")
                for field,val in (("purchased",100),("received",55),("accepted",40),("rejected",10),("pending",5)):
                    expect(page.locator("#goods-"+field)).to_have_text(re.compile(rf"^{val}\.0{{4}}$"))
                expect(page.locator("main")).to_contain_text(wh.name)
                expect(page.locator("main")).to_contain_text(owner.name)
                expect(page.locator("main")).to_contain_text("SYN-RECEIPT-PREVIEW")
                expect(page.locator("main")).to_contain_text("من المستلم: بانتظار الفحص")
                expect(page.locator("#goods-followup-remaining-summary")).to_have_attribute("data-line-remaining-verified","false")
                expect(page.locator("#goods-not-received")).to_have_attribute("data-line-remaining-verified","false")
                expect(page.locator("#goods-not-received")).to_contain_text("غير متاح")
                expect(page.locator("#goods-not-received")).not_to_contain_text("45.0000")
                expect(page.locator("#goods-receipt-scope-note")).to_contain_text("SYN-RECEIPT-PREVIEW")
                expect(page.locator("#goods-line-remaining-note")).to_contain_text("محضر استلام واحدًا فقط")
                expect(page.locator("form,button")).to_have_count(0)

            named=signin(browser,origin,subject)
            response=named.goto(origin+PAGE)
            assert response.status==200 and "no-store" in response.headers["cache-control"]
            assert_single_receipt_preview(named)
            csrf=next(c["value"] for c in named.context.cookies() if c["name"]=="csrftoken")
            for method,status in (("HEAD",200),("POST",405)):
                result=named.evaluate("""async ([path,method,csrf])=>{
                    const r=await fetch(path,{method,headers:{"X-CSRFToken":csrf}});
                    return [r.status,await r.text()];
                }""",[PAGE,method,csrf])
                assert result[0]==status and (method!="HEAD" or result[1]=="")
            denial(named.goto(origin+PAGE+"?warehouse=other"))
            assert named.goto(origin+PAGE).status==200 and named.reload().status==200
            assert snapshot()==stable
            add_second_receipt()
            stable_with_second=snapshot()
            assert len(stable_with_second[0])==1 and len(stable_with_second[1][3])==2
            second_response=named.goto(origin+PAGE)
            assert second_response.status==200 and "no-store" in second_response.headers["cache-control"]
            assert_single_receipt_preview(named)
            expect(named.locator("main")).not_to_contain_text("45.0000")
            expect(named.locator("main")).not_to_contain_text("25.0000")
            expect(named.locator("main")).not_to_contain_text("SYN-RECEIPT-SECOND")
            assert snapshot()==stable_with_second
            revoke()
            denial(named.goto(origin+PAGE))
            assert snapshot()==stable_with_second
        print(f"Chromium {browser.version}; PostgreSQL18 OID {oid}; native HTTPS staging scope read 100/55/40/10/5 with line remaining unavailable across single and multi-receipt purchase line; default off, wrong dimensions/employee and revocation denied; no writes")
        browser.close()


if __name__=="__main__":
    if not (re.fullmatch(r"test_erp_goodswitness_[a-f0-9]{12}",os.environ.get("POSTGRES_DB","")) and os.environ.get("POSTGRES_HOST")=="127.0.0.1"):
        raise SystemExit("Use only the isolated GOODS witness test database.")
    os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
    django.setup()
    run()

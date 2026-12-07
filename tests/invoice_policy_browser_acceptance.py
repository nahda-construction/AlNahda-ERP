"""Test the independent policy-bound entry and readiness portion in real Chromium."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import os
import re
from secrets import token_hex
from threading import Event
from time import monotonic, sleep
from uuid import UUID

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import INPUTS, login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/purchasing/invoice-workflow/"
QUEUE = PAGE + "review/"
FUNCTIONS = (
    "purch_workflow_sources(bigint,uuid,integer)", "purch_workflow_queue(bigint,uuid,integer)",
    "purch_workflow_read(bigint,uuid,integer,uuid)",
    "purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text)",
    "purch_workflow_offer(bigint,uuid,integer,uuid)", "purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)",
)


def provision(connection, db, role, password):
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        name = sql.Identifier(role)
        cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db["NAME"]), name))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
        cursor.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user, public.auth_group, public.auth_user_groups TO {};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {};
        """).format(name, name, name))
        for signature in FUNCTIONS:
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public." + signature + " TO {}").format(name))
    with runtime_connection(db, role, password) as runtime:
        assert runtime.execute("""
            SELECT has_table_privilege(current_user,'purchasing_supplierinvoice','SELECT,INSERT'),
                   has_table_privilege(current_user,'purchasing_atomicinvoicerule','INSERT'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'public.purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text)','EXECUTE'),
                   has_function_privilege(current_user,'public.acc_approve_and_post(uuid,integer,integer,uuid)','EXECUTE'),
                   has_table_privilege(current_user,'purchasing_workflow_post_intent','INSERT'),
                   has_table_privilege(current_user,'purchasing_workflow_first_payable','INSERT')
        """).fetchone() == (False,) * 8


def simultaneous_browser_post(page, db, role, project_id, form, action):
    # The owner locks the synthetic project until both HTTP-triggered SQL
    # statements are observed waiting. Then release both to test one first write.
    locked = Event()

    def gate():
        with runtime_connection(db, db["USER"], db["PASSWORD"]) as lock:
            lock.execute("SELECT id FROM public.projects_project WHERE id=%s FOR UPDATE",[project_id])
            locked.set()
            with runtime_connection(db, db["USER"], db["PASSWORD"]) as observer:
                observer.autocommit = True
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    if observer.execute("""
                        SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND usename=%s
                        AND state='active' AND wait_event_type='Lock' AND query LIKE 'SELECT public.purch_workflow_post(%%'
                    """, [role]).fetchone()[0] == 2:
                        return
                    sleep(0.05)
                raise AssertionError("Two concurrent workflow SQL requests were not observed.")

    with ThreadPoolExecutor(max_workers=1) as pool:
        observer = pool.submit(gate)
        assert locked.wait(timeout=4)
        result = page.evaluate(
            """([action, payload]) => Promise.all([0,1].map(async () => {
                const response = await fetch(action, {method: "POST", body: new URLSearchParams(payload)});
                const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
                return [response.status, parsed.querySelector("output")?.textContent.trim()];
            }))""", [action, form],
        )
        observer.result()
    assert result[0] == result[1] and result[0][0] == 200 and result[0][1], result
    return UUID(result[0][1])


def run():
    name = os.environ.get("POSTGRES_DB", "")
    if not __debug__ or not re.fullmatch(r"erp_invoice_entry_policy_[a-f0-9]{12}", name) or os.environ.get("POSTGRES_HOST") != "127.0.0.1":
        raise SystemExit("Use only a fresh uniquely named PostgreSQL 18 database in a disposable loopback cluster.")
    scenario = os.environ.get("POLICY_SCENARIO", "posting")
    revocations = {"revoked", "review-revoked", "post-revoked"}
    if scenario not in {"posting", "stale", "closed", "late-failure", "historical", "held"} | revocations:
        raise SystemExit("Unknown POLICIES scenario.")
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["GUNICORN_CMD_ARGS"] = "--workers 2"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import DatabaseError, connection, transaction
    from django.utils import timezone
    from apps.purchasing.services import invoice_readiness
    from django.urls import Resolver404, resolve

    from apps.accounting import models as acc
    from apps.accounting import services as accounting
    from apps.inventory.models import StockMovement
    from apps.projects.models import Project, WorkNode
    from apps.purchasing import models as purch
    from tests.test_s2_purch_atomic_payable import AtomicInvoicePayableTests

    for urls in ("config.urls", "config.owner_urls", "config.invoice_pilot_urls", "config.invoice_entry_urls"):
        for path in (PAGE, QUEUE, PAGE + "start/"):
            try:
                resolve(path, urlconf=urls)
            except Resolver404:
                pass
            else:
                raise AssertionError("Synthetic workflow opened in another app route set.")

    db = settings.DATABASES["default"]
    version = connection.pg_version
    assert version // 10000 == 18
    with connection.cursor() as cursor:
        cursor.execute("SELECT oid,host(inet_server_addr()),inet_server_port() FROM pg_database WHERE datname=current_database()")
        oid, host, port = cursor.fetchone()
    assert (host, port) == ("127.0.0.1", int(db["PORT"]))
    assert not Project.objects.exists()
    call_command("loaddata", "s1_03_demo", verbosity=0)
    fixture = AtomicInvoicePayableTests()
    fixture.setUp()
    case = fixture.case
    policy = purch.SyntheticInvoiceWorkflowPolicy.objects.create(project=case.project, company=case.company,
        expense=case.direct, payable=case.control, center=case.center)

    day = timezone.localdate()
    window = case.window
    if not window.starts_on <= day < window.ends_on:
        window = acc.AnalysisWindow.objects.create(company=case.company,starts_on=day,ends_on=day+timedelta(days=1))
    fixture.operator.user_permissions.add(case.permission("acc_view"),case.permission("acc_prepare"))
    fixture.manager.user_permissions.add(case.permission("acc_view"),case.permission("acc_review"),case.permission("acc_post"))

    def evidence(kind, supplemental=False, accepted_quantity=80, work_node=None):
        base = fixture.purchase(route="DIRECT", kind=kind, supplier=case.vendor)
        item = purch.PurchaseLine.objects.create(
            purchase=base.purchase, number=2, item_code=base.item_code, kind=kind,
            work_node=work_node or case.node, quantity=80, unit="EA", unit_price="12.5000",
        )
        proof = fixture.receipt(item, accepted_quantity)
        if supplemental:
            fixture.receipt(item, 80)
        return proof

    accepted = [evidence("SERVICE", accepted_quantity=70 if scenario=="held" else 80), evidence("SERVICE")]
    foreign_buy = fixture.purchase(route="DIRECT", kind="SERVICE", supplier=case.vendor, project=case.other_project)
    activity_parent = WorkNode.objects.create(project=case.project, parent=case.node.parent,
        parent_type="SCOPE", node_type="ITEM", code="SYN-ACT-PARENT", name="Synthetic separate parent")
    activity = WorkNode.objects.create(project=case.project, parent=activity_parent,
        parent_type="ITEM", node_type="ACTIVITY_1", code="SYN-ACT-LEAF", name="Unsupported activity leaf")
    already = [evidence("GOODS"), evidence("SERVICE", supplemental=True), evidence("SERVICE", work_node=activity)]
    excluded = [*already, fixture.receipt(foreign_buy,80)]
    password = token_hex(16)
    for actor in (fixture.operator, fixture.manager, fixture.other):
        actor.set_password(password)
        actor.save(update_fields=["password"])

    @owner_db
    def counts():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence, purch.SyntheticInvoiceEntry,
            purch.SyntheticInvoiceWorkflowDraft, purch.AtomicInvoiceRule, purch.SupplierInvoiceApproval,
            acc.JournalDraft, acc.LedgerPosting, acc.SupplierMovement, acc.PostingReceipt, StockMovement,
        ))

    @owner_db
    def verify_witnesses():
        rows = list(purch.SyntheticInvoiceWorkflowDraft.objects.order_by(
            "invoice__invoice__supplier_reference").values_list(
                "policy_id", "invoice__receipt_line_id", "invoice__preparer_id"))
        assert rows == [(policy.id, proof.id, fixture.operator.id) for proof in accepted], rows
        assert purch.MatchAllocation.objects.count() == (1 if scenario=="held" else 2)

    @owner_db
    def effects():
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.purchasing_workflow_first_payable")
            linked = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM public.purchasing_workflow_post_intent")
            intent = cursor.fetchone()[0]
        return (
            linked, intent, purch.SupplierInvoiceApproval.objects.count(),
            acc.JournalDraft.objects.count(), acc.LedgerPosting.objects.count(), acc.LedgerLine.objects.count(),
            acc.SupplierMovement.objects.count(), acc.PostingReceipt.objects.count(), StockMovement.objects.count(),
        )

    @owner_db
    def verify_final():
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT invoice.supplier_reference, link.approval_id, link.journal_id, link.posting_id, link.receipt_id
                FROM public.purchasing_workflow_first_payable link
                JOIN public.purchasing_supplierinvoice invoice ON invoice.id=link.invoice_id
                ORDER BY invoice.supplier_reference
            """)
            links = cursor.fetchall()
        assert len(links) == 2 and all(len(set(row[1:])) == 4 for row in links)
        for i, (ref, approval, journal, posting, receipt) in enumerate(links, start=1):
            assert ref == f"SYN-POLICY-{i}"
            assert purch.SupplierInvoiceApproval.objects.get(pk=approval).approver_id == fixture.manager.id
            assert acc.JournalDraft.objects.get(pk=journal).created_by_id == fixture.operator.id
            assert acc.PostingReceipt.objects.get(pk=receipt).posting_id == posting
            assert acc.SupplierMovement.objects.get(ledger_line__posting_id=posting).signed_amount == Decimal("1000.00")
            assert list(acc.LedgerLine.objects.filter(posting_id=posting).order_by("position").values_list("side","amount","account_id")) == [
                ("DEBIT",Decimal("1000.00"),case.direct.id),("CREDIT",Decimal("1000.00"),case.control.id),
            ]
            assert acc.JournalAudit.objects.filter(journal_id=journal, actor=fixture.manager,
                event="APPROVED",approval_witnessed=True).exists()
        return links

    @owner_db
    def verify_reversal():
        original = acc.PostingReceipt.objects.get(pk=first_receipt)
        reversal_draft = accounting.prepare_reversal(
            case.preparer, original.posting_id, entry_date=day, reason="Synthetic first-payable reversal",
            voucher_reference="SYN-POLICY-REVERSAL",
        )
        reversed_receipt = case.post(case.review(case.submit(reversal_draft)))
        assert reversed_receipt.posting.reversal_of_id == original.posting_id
        assert acc.SupplierMovement.objects.get(ledger_line__posting_id=reversed_receipt.posting_id).signed_amount == Decimal("-1000.00")
        with connection.cursor() as cursor:
            cursor.execute("SELECT receipt_id FROM public.purchasing_workflow_first_payable WHERE posting_id=%s",
                           [original.posting_id])
            assert cursor.fetchone() == (first_receipt,)

    def old_manual(reference, *, amount="1000.00"):
        debit, credit = case.lines(amount)
        credit["payable_reference"] = reference
        return case.post(case.review(case.submit(case.prepare(
            voucher_reference="LEGACY:" + reference, payable_reference=reference, lines=[debit,credit],
            document_date=day, entry_date=day, service_date=day, accepted_on=day,
        ))))

    @owner_db
    def refusals():
        # Check actual legacy operations with existing scoped employees.
        invoice = purch.SupplierInvoice.objects.get(supplier_reference="SYN-POLICY-1")
        readiness = invoice_readiness(fixture.operator, invoice.pk)
        if not acc.LedgerPosting.objects.exists():
            assert readiness["ready"]
            with fixture.assertRaisesMessage(DatabaseError, "cannot be approved outside its atomic payable"):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT public.purch_approve_invoice(%s,%s,%s)",
                                   [invoice.pk,fixture.manager.pk,readiness["fingerprint"]])
        else:
            assert purch.SupplierInvoiceApproval.objects.filter(invoice=invoice).count() == 1
        for reference, message in (
            ("SYN-POLICY-1", "only the policy-controlled first payable"),
            ("UNLINKED-DIFFERENT-REF", "Unidentified payable overlaps synthetic invoice evidence"),
        ):
            debit, credit = case.lines()
            credit["payable_reference"] = reference
            with transaction.atomic():
                existing = case.review(case.submit(case.prepare(
                    voucher_reference="LEGACY:BLOCKED:" + reference,payable_reference=reference,
                    lines=[debit,credit],document_date=day,entry_date=day,service_date=day,accepted_on=day,
                )))
                with fixture.assertRaisesMessage(DatabaseError, message):
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute("SELECT public.acc_post(%s,%s,%s,gen_random_uuid())",
                            [existing.pk,case.publisher.pk,existing.revision])
                transaction.set_rollback(True)


    @owner_db
    def unrelated_legacy():
        with transaction.atomic():
            assert old_manual("UNRELATED-LEGACY", amount="123.00")
            transaction.set_rollback(True)

    @owner_db
    def perturb():
        if scenario == "closed":
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.acc_close_company_window(%s)",[window.id])
        elif scenario == "stale":
            invoice=purch.SupplierInvoice.objects.get(supplier_reference="SYN-POLICY-1")
            fixture.net(invoice,"1000.00",revision=2)
        elif scenario == "revoked":
            fixture.operator.user_permissions.remove(case.permission("acc_prepare"))
        elif scenario in {"review-revoked", "post-revoked"}:
            permission = "acc_review" if scenario == "review-revoked" else "acc_post"
            fixture.manager.user_permissions.remove(case.permission(permission))
        elif scenario == "late-failure":
            # Roll back after #31 generated the actual receipt: test fixture only.
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE FUNCTION public.test_workflow_fail_link() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'Synthetic finalization failure' USING ERRCODE='23514'; END $$;
                    CREATE TRIGGER test_workflow_fail_link BEFORE INSERT ON public.purchasing_workflow_first_payable
                    FOR EACH ROW EXECUTE FUNCTION public.test_workflow_fail_link();
                """)

    @owner_db
    def create_historical():
        old_manual("AMBIGUOUS-HISTORICAL", amount="1000.00")

    if scenario=="historical":
        create_historical()
    before_finance=effects()
    baseline=counts()
    assert baseline[:7] == (0,) * 7
    role, role_password, key = "erp_entry_" + token_hex(5), token_hex(16), token_hex(48)
    provision(connection, db, role, role_password)
    shared = {"project": str(case.project.id), "oid": oid, "database": db["NAME"], "role": role, "port": db["PORT"]}
    entry = signing.dumps(shared, key=key, salt="erp.synthetic-invoice-entry")
    scope = signing.dumps(shared | {"id": policy.id}, key=key, salt="erp.synthetic-invoice-workflow")
    with serve("config.invoice_workflow_settings", db["NAME"], role, role_password, key,
        ERP_INVOICE_ENTRY_SCOPE=entry, ERP_INVOICE_WORKFLOW_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            executable = os.environ.get("FLOW_CHROMIUM")
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            operator = login(browser, origin, fixture.operator, password, PAGE, use_next=False)
            manager = login(browser, origin, fixture.manager, password, QUEUE, use_next=False)
            for rejected in excluded:
                expect(operator.locator(f'option[value="{rejected.id}"]')).to_have_count(0)
            for i, proof in enumerate(accepted, start=1):
                operator.goto(origin + PAGE)
                assert operator.locator('[name="supplier_reference"]').input_value() == ""
                for name, value in {"supplier_reference": f"SYN-POLICY-{i}", "quantity": "80",
                                    "price": "12.5000", "net": "1000.00", "document": f"SYN-NET-{i}"}.items():
                    operator.locator(f'[name="{name}"]').fill(value)
                operator.locator('[name="acceptance"]').select_option(str(proof.id))
                payload = {key: operator.locator(f'[name="{key}"]').input_value() for key in INPUTS}
                for rejected in excluded:
                    bad = operator.request.post(origin + PAGE, form=payload | {"acceptance": str(rejected.id)})
                    assert bad.status == 400, bad.status
                assert counts() == (i - 1,) * 5 + baseline[5:]
                operator.get_by_role("button", name="حفظ الفاتورة للمراجعة").click()
                expect(operator.get_by_role("status")).to_have_text(
                    "محفوظة وموقوفة للمراجعة" if scenario=="held" and i==1 else "جاهزة للمراجعة")
                assert operator.request.post(origin + PAGE, form=payload).url == operator.url
                manager.goto(origin + QUEUE)
                manager.get_by_role("link", name=f"SYN-POLICY-{i}").click()
                assert manager.request.post(manager.url, form={"action": "approve"}).status in {403, 405}
                assert counts() == (i,) * 5 + baseline[5:]
            verify_witnesses()
            if scenario=="posting":
                refusals()
                unrelated_legacy()
            expected_failure = {
                "stale":"تغيّر دليل الفاتورة", "closed":"الفترة المحاسبية غير متاحة",
                "late-failure":"لم يُحفظ الاعتماد أو القيد",
            }
            for i in range(1,3):
                manager.goto(origin+QUEUE)
                manager.get_by_role("link",name=f"SYN-POLICY-{i}").click()
                button=manager.get_by_role("button",name="اعتماد وترحيل")
                if scenario=="historical":
                    expect(manager.locator('[role="status"]')).to_contain_text("يوجد أثر مالي سابق")
                    expect(button).to_have_count(0)
                    assert effects()==before_finance
                    break
                if scenario=="held":
                    expect(manager.locator('[role="status"]')).to_contain_text("لم تجتز أدلة الفاتورة")
                    expect(button).to_have_count(0)
                    assert effects()==before_finance
                    break
                expect(button).to_be_visible()
                form=manager.locator("form")
                action=form.get_attribute("action")
                payload={key:form.locator(f'[name="{key}"]').input_value() for key in ("witness","csrfmiddlewaretoken")}
                details=manager.url
                if scenario=="posting":
                    if i==1:
                        receipt=simultaneous_browser_post(manager, db, role, case.project.id, payload, action)
                        first_receipt, first_action, first_payload = receipt, action, payload
                        manager.goto(details)
                        expect(manager.locator("output")).to_have_text(str(receipt))
                    else:
                        button.click()
                        expect(manager.locator('[role="status"]')).to_contain_text("حُفظ الاعتماد وقيد الذمة معًا")
                        receipt=UUID(manager.locator("output").text_content())
                    replay=manager.request.post(origin+action,form=payload)
                    assert replay.ok and str(receipt) in replay.text()
                    assert effects()==(i,0,i,i,i,2*i,i,i,0)
                else:
                    perturb()
                    with manager.expect_response(lambda result: result.url==origin+action) as response:
                        button.click()
                    assert response.value.status==(404 if scenario in revocations else 409),response.value.status
                    if scenario not in revocations:
                        expect(manager.locator('[role="status"]')).to_contain_text(expected_failure[scenario])
                    assert effects()==before_finance
                    break
            if scenario=="posting":
                verify_final()
                refusals()
                assert effects()==(2,0,2,2,2,4,2,2,0)
                verify_reversal()
                replay=manager.request.post(origin+first_action,form=first_payload)
                assert replay.ok and str(first_receipt) in replay.text()
                assert effects()==(2,0,2,3,3,6,3,3,0)
            print(f"PASS {scenario}: Chromium {browser.version}, PostgreSQL {version}; two fresh scoped browser drafts. "
                  + ("Two correctly linked payable/receipts, concurrent and sequential replay, legacy guard and unrelated preservation."
                     if scenario=="posting" else "Expected hold/refusal with no new approval, journal, receipt or financial effects."))
            browser.close()


if __name__ == "__main__":
    run()

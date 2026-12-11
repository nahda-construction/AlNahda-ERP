"""Run the review-only profile in a fresh synthetic PostgreSQL 18 loopback cluster."""
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import os
from pathlib import Path
import re
from secrets import token_hex

import django
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

from tests.invoice_browser_flow_acceptance import serve
from tests.invoice_entry_browser_acceptance import login
from tests.invoice_pilot_browser_acceptance import owner_db, runtime_connection

PAGE = "/employees/purchasing/invoice-workflow/"
ROOT = Path(__file__).resolve().parents[1]


def run():
    assert re.fullmatch(r"erp_invoice_entry_policy_[a-f0-9]{12}", os.environ["POSTGRES_DB"])
    assert os.environ["POSTGRES_HOST"] == "127.0.0.1"
    django.setup()
    from django.conf import settings
    from django.core import signing
    from django.core.management import call_command
    from django.db import connection, transaction
    from django.urls import Resolver404, resolve
    from django.utils import timezone
    from apps.accounting import models as acc
    from apps.inventory.models import StockMovement
    from apps.projects.models import Party, Project, WorkNode
    from apps.purchasing import models as purch
    from apps.purchasing.services import match_invoice
    from tests.test_s1_05_storage import synthetic_pdf
    from tests.test_s2_acc_01_acceptance import AccountingDraftAcceptanceTests
    from tests.test_s2_purchasing_match_01 import PurchasingMatchTests

    for urlconf in ("config.urls", "config.owner_urls"):
        try:
            resolve(PAGE, urlconf=urlconf)
        except Resolver404:
            continue
        raise AssertionError("Review must be absent from normal and owner routes")
    original_entry = resolve(PAGE, urlconf="config.invoice_workflow_urls")
    assert original_entry.func.__module__ == "apps.purchasing.invoice_workflow"
    assert resolve(PAGE + "00000000-0000-4000-8000-000000000001/post/",
                   urlconf="config.invoice_workflow_urls").url_name == "invoice_workflow_post"
    print("Default configuration retains existing entry and posting route; mode adds no independent URL")

    db = settings.DATABASES["default"]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_setting('server_version_num')::int, d.oid,
                   host(inet_server_addr()), (SELECT count(*) FROM pg_tables WHERE schemaname='public')
            FROM pg_database d WHERE d.datname=current_database()
        """)
        name, version, oid, host, tables = cursor.fetchone()
    assert name == db["NAME"] and version // 10000 == 18 and host == "127.0.0.1" and tables == 0
    print(f"Preflight PG={version} host={host} oid={oid} tables={tables}")
    call_command("migrate", interactive=False, verbosity=0)
    call_command("check")
    call_command("makemigrations", check=True, dry_run=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.synthetic_invoice_review_event')")
        assert cursor.fetchone() == (None,)
    print("Default migration leaves the review store absent")
    call_command("loaddata", "s1_03_demo", verbosity=0)

    # Reuse only account/dimension fixtures needed to enter the existing signed policy.
    case = AccountingDraftAcceptanceTests()
    case.company = Party.objects.get(code="DEMO-COMPANY")
    case.project = Project.objects.get(code="DEMO-A")
    vendor = Party.objects.create(code="SYN-REVIEW", name="Synthetic invoice supplier", identity_kind="EXTERNAL")
    acc.SupplierEnrollment.objects.create(company=case.company, party=vendor)
    policy = purch.SyntheticInvoiceWorkflowPolicy.objects.create(
        project=case.project, company=case.company,
        expense=case.account("T-510", "Direct service", "EXPENSE", "DEBIT"),
        payable=case.account("T-210", "Supplier control", "LIABILITY", "CREDIT", control_kind="SUPPLIER"),
        center=case.center_for("P-A", "PROJECT", case.project),
    )
    operator = PurchasingMatchTests.employee("review-accountant", case.project)
    operator.user_permissions.add(case.permission("acc_view"), case.permission("acc_prepare"))
    manager = PurchasingMatchTests.employee("review-manager", case.project, role="MANAGER")
    manager.user_permissions.add(case.permission("acc_view"), case.permission("acc_review"), case.permission("acc_post"))
    other = PurchasingMatchTests.employee("review-foreign", Project.objects.get(code="DEMO-B"), role="MANAGER")
    day = timezone.localdate()
    acc.AnalysisWindow.objects.create(company=case.company, starts_on=day, ends_on=day + timedelta(days=1))
    password = token_hex(20)
    for actor in (operator, manager, other):
        actor.set_password(password)
        actor.save(update_fields=["password"])
    purchase = purch.PurchaseEvidence.objects.create(
        project=case.project, supplier=vendor, identity="SYN-REVIEW-BUY", document_reference="SYN-PURCHASE",
        route="DIRECT", currency="EGP",
    )
    node = WorkNode.objects.create(
        project=case.project, parent=WorkNode.objects.get(project=case.project, code="A-SCOPE"),
        parent_type="SCOPE", node_type="ITEM", code="SYN-REVIEW-LEAF", name="Synthetic service item",
    )
    line = purch.PurchaseLine.objects.create(
        purchase=purchase, number=1, item_code="SYN-SERVICE", work_node=node, kind="SERVICE",
        quantity=80, unit="EA", unit_price="12.5000",
    )
    receipt = purch.ReceiptEvidence.objects.create(purchase=purchase, document_reference="SYN-RECEIPT")
    accepted = purch.ReceiptLine.objects.create(
        receipt=receipt, purchase_line=line, coverage_reference="SYN-COVERAGE",
        unit="EA", received=80, accepted=80, rejected=0,
    )
    excluded = purch.ReceiptLine.objects.create(
        receipt=receipt, purchase_line=line, coverage_reference="SYN-REJECTED",
        unit="EA", received=5, accepted=0, rejected=5,
    )
    extra_sources = []
    for sequence in (2, 3, 4):
        separate_line = purch.PurchaseLine.objects.create(
            purchase=purchase, number=sequence, item_code=line.item_code, work_node=node, kind="SERVICE",
            quantity=60, unit=line.unit, unit_price=line.unit_price,
        )
        separate_receipt = purch.ReceiptEvidence.objects.create(
            purchase=purchase, document_reference=f"SYN-RECEIPT-{sequence}",
        )
        extra_sources.append(purch.ReceiptLine.objects.create(
            receipt=separate_receipt, purchase_line=separate_line, coverage_reference=f"SYN-COVERAGE-{sequence}",
            unit=line.unit, received=60, accepted=60, rejected=0,
        ))
    prior_invoice = purch.SupplierInvoice.objects.create(
        supplier=vendor, project=case.project, currency="EGP", supplier_reference="EXISTING-ALLOCATION",
    )
    prior_line = purch.InvoiceLine.objects.create(
        invoice=prior_invoice, number=1, purchase_line=line, item_code=line.item_code,
        quantity=20, unit=line.unit, unit_price=line.unit_price,
    )

    @owner_db
    def allocate_existing():
        assert [outcome.reason for outcome in match_invoice(operator, prior_invoice.pk)] == ["MATCHED"]

    attachments = {proof.pk: synthetic_pdf(600 + index) for index, proof
                   in enumerate((accepted, *extra_sources[:2]), start=1)}
    role, role_password, key = "erp_entry_" + token_hex(5), token_hex(20), token_hex(48)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute((ROOT / "apps/purchasing/synthetic_invoice_review.sql").read_text())
        cursor.execute("INSERT INTO public.synthetic_invoice_review_scope VALUES (%s,%s,%s,%s,%s)",
                       [policy.pk, role, oid, operator.pk, manager.pk])
        cursor.executemany(
            "INSERT INTO public.synthetic_invoice_review_attachment VALUES (%s,%s,%s,%s)",
            [(policy.pk, source_id, f"SYN-ACCEPT-FILE-{index}", pdf)
             for index, (source_id, pdf) in enumerate(attachments.items(), start=1)],
        )
        runtime = sql.Identifier(role)
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(runtime, sql.Literal(role_password)))
        cursor.execute(sql.SQL("""
            GRANT SELECT ON public.auth_user,public.auth_group,public.auth_user_groups TO {r};
            GRANT UPDATE(last_login,password) ON public.auth_user TO {r};
            GRANT SELECT,INSERT,UPDATE,DELETE ON public.django_session TO {r};
            GRANT EXECUTE ON FUNCTION public.purch_workflow_sources(bigint,uuid,integer),
                public.synthetic_invoice_review(bigint,uuid,integer,text,uuid,integer,jsonb) TO {r}
        """).format(r=runtime))
    with runtime_connection(db, role, role_password) as scoped:
        assert scoped.execute("""
            SELECT has_table_privilege(current_user,'synthetic_invoice_review_event','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'accounting_ledgerposting','INSERT'),
                   has_function_privilege(current_user,'purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date)','EXECUTE'),
                   has_function_privilege(current_user,'purch_approve_invoice(uuid,integer,text)','EXECUTE'),
                   has_function_privilege(current_user,'purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text)','EXECUTE'),
                   has_table_privilege(current_user,'purchasing_supplierinvoiceapproval','INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'synthetic_invoice_review_attachment','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege('public','synthetic_invoice_review(bigint,uuid,integer,text,uuid,integer,jsonb)','EXECUTE')
        """).fetchone() == (False,) * 8
    print("Restricted runtime: no direct history, approval or ledger writes; no direct create, approve or posting EXECUTE; PUBLIC denied")

    @owner_db
    def persisted():
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT supplier_reference,sequence,state,actor,source_id,snapshot->>'document',
                       snapshot->>'matched',note,snapshot->>'entry_mode' FROM public.synthetic_invoice_review_event
                ORDER BY supplier_reference,sequence
            """)
            rows = cursor.fetchall()
        assert purch.MatchAllocation.objects.get(
            decision_id=prior_line.pk, receipt_line_id=accepted.pk,
        ).quantity == 20
        assert not purch.InvoicePayableWitness.objects.exists() and not StockMovement.objects.exists()
        return rows

    def read_approval_rows(name):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT sequence,state,contract_invoice_id,evidence_id,readiness_fingerprint,posting_receipt_id,review_fingerprint
                FROM public.synthetic_invoice_review_event WHERE supplier_reference=%s ORDER BY sequence
            """, [name])
            events = cursor.fetchall()
        return events, list(purch.SupplierInvoiceApproval.objects.filter(
            invoice__supplier_reference=name,
        ).values_list("id", "invoice_id", "evidence_id", "readiness_fingerprint", "approver_id", "evidence__prepared_by_id"))

    def approval_rows(name):
        return owner_db(lambda: read_approval_rows(name))()

    def allocate_competing(proof):
        invoice = purch.SupplierInvoice.objects.create(supplier=vendor, project=case.project,
            currency="EGP", supplier_reference="SYN-COMPETING-ALLOCATION")
        purch.InvoiceLine.objects.create(invoice=invoice, number=1, purchase_line=proof.purchase_line,
            item_code=proof.purchase_line.item_code, quantity=1, unit=proof.unit, unit_price=proof.purchase_line.unit_price)
        assert [outcome.reason for outcome in match_invoice(operator, invoice.pk)] == ["MATCHED"]

    @owner_db
    def intake_state():
        return tuple(model.objects.count() for model in (
            purch.SupplierInvoice, purch.InvoiceLine, purch.InvoiceNetEvidence,
            purch.MatchDecision, purch.MatchAllocation, purch.SyntheticInvoiceEntry,
        ))

    def history(name):
        def read():
            with connection.cursor() as cursor:
                cursor.execute("""SELECT to_jsonb(e)::text FROM public.synthetic_invoice_review_event e
                                  WHERE supplier_reference=%s ORDER BY sequence""", [name])
                return cursor.fetchall()
        return owner_db(read)()

    @owner_db
    def effects():
        with connection.cursor() as cursor:
            counts = []
            for table in ("purchasing_workflow_first_payable", "purchasing_workflow_post_intent"):
                cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
                counts.append(cursor.fetchone()[0])
        return tuple(counts) + tuple(model.objects.count() for model in (
            purch.SupplierInvoiceApproval, acc.JournalDraft, acc.LedgerPosting,
            acc.LedgerLine, acc.SupplierMovement, acc.PostingReceipt, StockMovement,
        ))

    def configure_late_failure(enabled):
        with connection.cursor() as cursor:
            if enabled:
                cursor.execute("""
                    CREATE FUNCTION public.c01a_fixture_fail_link() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'Synthetic C01a finalization failure' USING ERRCODE='23514'; END $$;
                    CREATE TRIGGER c01a_fixture_fail_link BEFORE INSERT ON public.purchasing_workflow_first_payable
                    FOR EACH ROW EXECUTE FUNCTION public.c01a_fixture_fail_link()
                """)
            else:
                cursor.execute("""DROP TRIGGER c01a_fixture_fail_link ON public.purchasing_workflow_first_payable;
                                  DROP FUNCTION public.c01a_fixture_fail_link()""")

    refuse_late = owner_db(lambda: configure_late_failure(True))
    refuse_late_off = owner_db(lambda: configure_late_failure(False))

    @owner_db
    def assert_final_counts():
        assert purch.SupplierInvoice.objects.count() == 4
        assert purch.MatchAllocation.objects.count() == 4
        assert effects() == (2, 0, 2, 2, 2, 4, 2, 2, 0)
        for approval in purch.SupplierInvoiceApproval.objects.order_by("id"):
            with connection.cursor() as cursor:
                cursor.execute("""SELECT journal_id,posting_id,receipt_id FROM public.purchasing_workflow_first_payable
                                  WHERE approval_id=%s""", [approval.pk])
                journal, posting, receipt_id = cursor.fetchone()
            assert acc.JournalDraft.objects.get(pk=journal).created_by_id == operator.pk
            assert acc.PostingReceipt.objects.get(pk=receipt_id).posting_id == posting
            assert list(acc.LedgerLine.objects.filter(posting_id=posting).order_by("position").values_list(
                "side", "amount", "account_id",
            )) == [("DEBIT", Decimal("750.00"), policy.expense_id), ("CREDIT", Decimal("750.00"), policy.payable_id)]
            assert acc.SupplierMovement.objects.get(ledger_line__posting_id=posting).signed_amount == Decimal("750.00")

    def fill(page, fields):
        for field, value in fields.items():
            page.locator(f'[name="{field}"]').fill(value)

    shared = {"project": str(case.project.pk), "oid": oid, "database": db["NAME"], "role": role, "port": db["PORT"]}
    entry = signing.dumps(shared, key=key, salt="erp.synthetic-invoice-entry")
    scope = signing.dumps(shared | {"id": policy.pk}, key=key, salt="erp.synthetic-invoice-workflow")
    with serve("config.invoice_review_settings", db["NAME"], role, role_password, key,
               ERP_INVOICE_ENTRY_SCOPE=entry, ERP_INVOICE_WORKFLOW_SCOPE=scope) as origin:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("FLOW_CHROMIUM", "/usr/bin/chromium"))
            print(f"Chromium={browser.version}")
            maker = login(browser, origin, operator, password, PAGE, use_next=False)
            reviewer = login(browser, origin, manager, password, PAGE + "review/", use_next=False)
            assert effects() == (0,) * 9
            assert reviewer.request.get(origin + PAGE).status == 404
            assert maker.request.get(origin + "/employees/purchasing/invoice-review/").status == 404

            def choose(source=accepted):
                maker.goto(origin + PAGE)
                expect(maker.locator(f'option[value="{excluded.pk}"]')).to_have_count(0)
                expect(maker.locator(f'option[value="{source.pk}"]')).to_contain_text("SYN-RECEIPT")
                maker.locator('[name="acceptance"]').select_option(str(source.pk))
                maker.get_by_role("button", name="عرض بيانات الاستلام").click()

            assert maker.request.get(origin + PAGE + f"?acceptance={excluded.pk}").status == 404
            choose(extra_sources[2])
            expect(maker.get_by_text("غير متاح", exact=True)).to_be_visible()
            assert maker.request.get(maker.url + "&attachment=1").status == 404
            choose()
            expect(maker.locator("#source-available")).to_contain_text("80.0000")
            fill(maker, {"supplier_reference": "STALE-QUOTE", "document": "DOC-STALE"})
            maker.locator('[name="confirm_source"]').check()
            allocate_existing()
            with maker.expect_navigation() as stale_source:
                maker.get_by_role("button", name="تقديم للمراجعة").click()
            assert stale_source.value.status == 400
            assert persisted() == []
            print("Excluded receipt 404; quote became stale after a genuine allocation and save was rejected")

            choose()
            expect(maker.locator("#source-available")).to_contain_text("60.0000")
            expect(maker.locator("#source-net")).to_contain_text("750.00")
            fill(maker, {"supplier_reference": "UNCONFIRMED", "document": "DOC-UNCONFIRMED"})
            with maker.expect_navigation() as unconfirmed:
                maker.get_by_role("button", name="تقديم للمراجعة").click()
            assert unconfirmed.value.status == 400
            assert persisted() == []

            cases = (("MATCH", None, accepted), ("REF-CHANGED", "DOC-AFTER", extra_sources[0]),
                     ("REF-SAME-STALE", "DOC-BEFORE", extra_sources[1]))
            for name, revised, source in cases:
                choose(source)
                pdf = attachments[source.pk]
                expect(maker.locator("#source-available")).to_contain_text("60.0000")
                expect(maker.locator("#source-net")).to_contain_text("750.00")
                maker_attachment = maker.request.get(origin + PAGE + maker.locator("#source-attachment").get_attribute("href"))
                assert maker_attachment.ok and sha256(maker_attachment.body()).digest() == sha256(pdf).digest()
                fill(maker, {"supplier_reference": name, "document": "DOC-BEFORE"})
                if revised is not None:
                    fill(maker, {"price": "13.0000", "net": "780.00"})
                maker.locator('[name="confirm_source"]').check()
                payload = {field: maker.locator(f'[name="{field}"]').input_value()
                           for field in ("supplier_reference", "document", "quantity", "price", "net",
                                         "acceptance", "replay_key", "quote_token", "csrfmiddlewaretoken")}
                payload["confirm_source"] = "on"
                maker_csrf = payload["csrfmiddlewaretoken"]
                expect(maker.locator("#source-accepted")).to_contain_text("80.0000" if source == accepted else "60.0000")
                expect(maker.locator("#current-source")).to_contain_text(source.receipt.document_reference)
                maker.get_by_role("button", name="تقديم للمراجعة").click()
                expect(maker.get_by_role("status")).to_have_text("بانتظار قرار المدير")
                frozen = persisted()
                assert maker.request.post(origin + PAGE, form=payload | {"document": "WRONG-REPLAY"}).status == 400
                assert persisted() == frozen
                assert reviewer.goto(origin + PAGE + "review/").status == 200
                reviewer.get_by_role("link", name=name, exact=True).click()
                assert reviewer.url == maker.url
                expect(reviewer.locator("#invoice-number")).to_have_text(name)
                assert reviewer.request.get(reviewer.url + "post/").status == 404
                expect(reviewer.get_by_text(source.receipt.document_reference, exact=True)).to_be_visible()
                expect(reviewer.locator('[name="document"]')).to_have_count(0)
                proof = reviewer.request.get(reviewer.url + "?attachment=1")
                assert proof.ok and proof.body() == pdf
                denied = login(browser, origin, other, password, "/healthz/", use_next=True)
                assert denied.request.get(reviewer.url + "?attachment=1").status == 404
                denied.context.close()
                wrong_actor = maker.request.post(maker.url, form={
                    "csrfmiddlewaretoken": maker_csrf, "revision": "1", "action": "review",
                })
                assert wrong_actor.status == 404
                if revised is not None:
                    expect(reviewer.get_by_text("يوجد فرق", exact=True)).to_be_visible()
                    expect(reviewer.get_by_text("0.5000", exact=True)).to_be_visible()
                    reviewer.locator('[name="action"]').select_option("review")
                    with reviewer.expect_navigation() as refused:
                        reviewer.get_by_role("button", name="حفظ قرار المراجعة").click()
                    assert refused.value.status == 400
                    expect(reviewer.get_by_role("status")).to_have_text("بانتظار قرار المدير")
                    reviewer.locator('[name="action"]').select_option("return")
                    fill(reviewer, {"note": "راجع سعر الوحدة في مستند الشراء"})
                    reviewer.get_by_role("button", name="حفظ قرار المراجعة").click()
                    expect(reviewer.get_by_role("status")).to_have_text("أُعيدت للمعِد")
                    maker.reload()
                    fill(maker, {"document": revised})
                    attempt = {field: maker.locator(f'[name="{field}"]').input_value()
                               for field in ("document", "quantity", "price", "net", "quote_token",
                                             "revision", "csrfmiddlewaretoken")}
                    state = persisted()
                    assert maker.request.post(maker.url, form=attempt | {
                        "supplier_reference": "RENUMBERED-ATTEMPT", "confirm_source": "on",
                    }).status == 400
                    assert persisted() == state
                    maker.locator('[name="confirm_source"]').check()
                    if revised != "DOC-BEFORE":
                        with maker.expect_navigation() as no_reason:
                            maker.get_by_role("button", name="إعادة التقديم").click()
                        assert no_reason.value.status == 400
                        assert persisted() == state
                        fill(maker, {"correction_reason": "المرجع على المستند المصحح"})
                    maker.get_by_role("button", name="إعادة التقديم").click()
                    expect(maker.get_by_role("status")).to_have_text("بانتظار قرار المدير")
                    reviewer.reload()
                    assert reviewer.url == maker.url
                    expect(reviewer.locator("#invoice-number")).to_have_text(name)
                    assert [row for row in persisted() if row[0] == name and row[1] == 1] == [
                        row for row in frozen if row[0] == name and row[1] == 1
                    ]
                    stale = reviewer.request.post(reviewer.url, form={
                        "csrfmiddlewaretoken": reviewer.locator('[name="csrfmiddlewaretoken"]').input_value(),
                        "revision": "1", "action": "review",
                    })
                    assert stale.status == 400
                    expect(reviewer.locator('[data-field="price"] td')).to_have_text(
                        ["13.0000", "13.0000", "12.5000", "تغيّرت"])
                    expect(reviewer.locator('[data-field="net"] td')).to_have_text(
                        ["780.00", "780.00", "750.00", "تغيّرت"])
                    expect(reviewer.locator('[data-field="quantity"] td')).to_have_text(
                        ["60.0000", "60.0000", "60.0000", "بلا تغيير"])
                    expect(reviewer.locator('[data-field="document"] td')).to_have_text(
                        ["DOC-BEFORE", "DOC-BEFORE", revised, "تغيّرت" if revised != "DOC-BEFORE" else "بلا تغيير"])
                before_intake = intake_state()
                balance = effects()
                finalize = "اعتماد النسخة المعروضة وإثبات الاستحقاق"

                def prepare_review():
                    expect(reviewer.get_by_text("مطابق", exact=True)).to_be_visible()
                    reviewer.locator('[name="action"]').select_option("review")
                    reviewer.get_by_role("button", name="حفظ قرار المراجعة").click()
                    expect(reviewer.get_by_role("status")).to_have_text("اكتملت المراجعة الإدارية")
                    maker.reload()
                    maker.get_by_role("button", name="تجهيز دليل النسخة المراجعة").click()
                    expect(maker.get_by_role("status")).to_have_text("دليل النسخة جاهز لقرار الاستحقاق")
                    reviewer.reload()
                    assert reviewer.request.get(reviewer.url + "?attachment=1").body() == pdf
                    expect(reviewer.locator("#approval-evidence")).to_have_count(0)
                    assert intake_state() == before_intake and effects() == balance
                    events, approvals = approval_rows(name)
                    assert approvals == []
                    assert events[-1][1:6] == ("PREPARED", None, None, None, None)
                    expect(reviewer.locator("#review-fingerprint")).to_have_text(events[-1][-1])
                    return events

                before = prepare_review()
                if name == "REF-CHANGED":
                    original_history = history(name)
                    old_review = reviewer.context.new_page()
                    old_review.goto(reviewer.url)
                    expect(old_review.locator("#review-fingerprint")).to_have_text(before[-1][-1])
                    fill(reviewer.locator("#return-prepared"), {"note": "راجع مرجع النسخة المجهزة"})
                    reviewer.get_by_role("button", name="إرجاع النسخة المجهزة للمعِد").click()
                    expect(reviewer.get_by_role("status")).to_have_text("أُعيدت للمعِد")
                    assert history(name)[:-1] == original_history
                    assert intake_state() == before_intake and effects() == balance

                    maker.context.close()
                    maker = login(browser, origin, operator, password, PAGE, use_next=False)
                    maker.get_by_role("link", name="فواتير المراجعة").click()
                    maker.get_by_role("link", name=name, exact=True).click()
                    expect(maker.get_by_role("status")).to_have_text("أُعيدت للمعِد")
                    fill(maker, {"document": "DOC-FINAL", "correction_reason": "المرجع النهائي للمستند"})
                    maker.locator('[name="confirm_source"]').check()
                    maker.get_by_role("button", name="إعادة التقديم").click()
                    reviewer.reload()
                    expect(reviewer.locator("#invoice-number")).to_have_text(name)
                    assert reviewer.url == maker.url == old_review.url
                    expect(reviewer.locator('[data-field="document"] td')).to_have_text(
                        ["DOC-BEFORE", "DOC-AFTER", "DOC-FINAL", "تغيّرت"])
                    old_fingerprint = before[-1][-1]
                    before = prepare_review()
                    assert before[-1][-1] != old_fingerprint
                    with old_review.expect_navigation() as stale_review:
                        old_review.get_by_role("button", name=finalize).click()
                    assert stale_review.value.status == 409
                    assert approval_rows(name) == (before, [])
                    assert intake_state() == before_intake and effects() == balance
                    assert history(name)[:len(original_history)] == original_history
                    old_review.close()
                    print("REF-CHANGED: returned a displayed prepared version with no intake; older approval refused (409)")
                sequence, _, _, _, _, _, review_fingerprint = before[-1]
                if name == "REF-SAME-STALE":
                    owner_db(lambda: allocate_competing(source))()
                    before_intake = intake_state()
                    with reviewer.expect_navigation() as stale_display:
                        reviewer.get_by_role("button", name=finalize).click()
                    assert stale_display.value.status == 409
                    expect(reviewer.locator(".errorlist")).to_contain_text("تغيّرت حالة الفاتورة أو بيانات المصدر")
                    assert approval_rows(name) == (before, []) and effects() == balance and intake_state() == before_intake
                    reviewer.goto(reviewer.url)
                    expect(reviewer.get_by_role("button", name=finalize)).to_have_count(0)
                    owner_db(lambda: operator.user_permissions.remove(case.permission("acc_prepare")))()
                    assert maker.request.get(maker.url).status == 404
                    assert maker.request.get(maker.url + "?attachment=1").status == 404
                    assert effects() == balance
                    print("REF-SAME-STALE: stale evidence refused (409); original preparer revoked; no new effects")
                    continue
                if name == "REF-CHANGED":
                    owner_db(lambda: manager.user_permissions.remove(case.permission("acc_post")))()
                    with reviewer.expect_navigation() as revoked:
                        reviewer.get_by_role("button", name=finalize).click()
                    assert revoked.value.status == 404
                    assert approval_rows(name) == (before, []) and effects() == balance and intake_state() == before_intake
                    owner_db(lambda: manager.user_permissions.add(case.permission("acc_post")))()
                    reviewer.goto(reviewer.url)
                    print("REF-CHANGED: posting permission revoked in the existing session; no effects")
                    refuse_late()
                    with reviewer.expect_navigation() as fault:
                        reviewer.get_by_role("button", name=finalize).click()
                    assert fault.value.status == 409
                    assert approval_rows(name) == (before, []) and effects() == balance and intake_state() == before_intake
                    refuse_late_off()
                    reviewer.goto(reviewer.url)
                    print("REF-CHANGED: failure after accounting posting computation rolled back the whole transaction")
                second_tab = reviewer.context.new_page()
                second_tab.goto(reviewer.url)
                reviewer.get_by_role("button", name=finalize).click()
                expect(reviewer.get_by_role("status")).to_have_text("حُفظ الاعتماد والاستحقاق")
                receipt_id = reviewer.locator("#review-receipt").inner_text()
                events, approvals = approval_rows(name)
                assert events[:-1] == before and len(approvals) == 1
                _, invoice_id, evidence_id, fingerprint, approver_id, preparer_id = approvals[0]
                assert (approver_id, preparer_id) == (manager.pk, operator.pk)
                assert events[-1][0:5] == (sequence+1, "POSTED", invoice_id, evidence_id, fingerprint)
                assert str(events[-1][-2]) == receipt_id and events[-1][-1] == review_fingerprint
                expect(reviewer.locator("#review-fingerprint")).to_have_text(review_fingerprint)
                expect(reviewer.locator("#approval-evidence")).to_have_text(str(evidence_id))
                expect(reviewer.locator("#approval-fingerprint")).to_have_text(fingerprint)

                @owner_db
                def verify_materialized_evidence():
                    evidence = purch.InvoiceNetEvidence.objects.get(pk=evidence_id)
                    document = "DOC-FINAL" if name == "REF-CHANGED" else "DOC-BEFORE"
                    assert (evidence.invoice_id, evidence.prepared_by_id, evidence.reference) == (
                        invoice_id, operator.pk, document,
                    )
                    intake = purch.SyntheticInvoiceEntry.objects.get(invoice_id=invoice_id)
                    assert intake.receipt_line_id == source.pk
                    assert purch.SupplierInvoice.objects.get(pk=invoice_id).supplier_reference == name
                    assert purch.MatchAllocation.objects.get(
                        decision__invoice_line__invoice_id=invoice_id,
                    ).receipt_line_id == source.pk

                verify_materialized_evidence()
                posted = effects()
                posted_intake = intake_state()
                second_tab.get_by_role("button", name=finalize).click()
                expect(second_tab.locator("#review-receipt")).to_have_text(receipt_id)
                assert approval_rows(name) == (events, approvals) and effects() == posted and intake_state() == posted_intake
                second_tab.close()
                print(f"{name}: exact #36 evidence={evidence_id}; #44 receipt={receipt_id}; identical replay stable")

    rows = persisted()
    for name, revised, source in cases:
        actual = [row[1:] for row in rows if row[0] == name]
        source_id = source.pk
        mode = "SOURCE_CONFIRMED" if revised is None else "MANUAL_VALUES"
        expected = [(1, "SUBMITTED", operator.pk, source_id, "DOC-BEFORE", "true" if revised is None else "false", "", mode)]
        if revised is not None:
            expected += [(2, "RETURNED", manager.pk, source_id, "DOC-BEFORE", "false", "راجع سعر الوحدة في مستند الشراء", "MANUAL_VALUES"),
                         (3, "SUBMITTED", operator.pk, source_id, revised, "true",
                          "المرجع على المستند المصحح" if revised != "DOC-BEFORE" else "", "SOURCE_CONFIRMED")]
        document = revised or "DOC-BEFORE"
        tail = [("REVIEWED", manager.pk, document, ""), ("PREPARED", operator.pk, document, "")]
        if name == "REF-CHANGED":
            tail.extend([
                ("RETURNED", manager.pk, document, "راجع مرجع النسخة المجهزة"),
                ("SUBMITTED", operator.pk, "DOC-FINAL", "المرجع النهائي للمستند"),
                ("REVIEWED", manager.pk, "DOC-FINAL", ""),
                ("PREPARED", operator.pk, "DOC-FINAL", ""),
            ])
            document = "DOC-FINAL"
        if name != "REF-SAME-STALE":
            tail.append(("POSTED", manager.pk, document, ""))
        expected.extend(
            (sequence, state, actor, source_id, doc, "true", note, "SOURCE_CONFIRMED")
            for sequence, (state, actor, doc, note) in enumerate(tail, start=len(expected) + 1)
        )
        assert actual == expected, actual
    assert_final_counts()
    print(f"PASS {len(rows)} immutable history rows; two balanced #44 payables; exact #36 links, stale/replay/atomic rollback")


if __name__ == "__main__":
    run()

"""Protected synthetic invoice approval and payable bundle."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from psycopg import sql

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from django.db.migrations.executor import MigrationExecutor

from apps.accounting import models as acc
from apps.accounting.services import TransitionConflict, prepare_reversal
from apps.inventory.models import StockMovement
from apps.projects.models import WorkNode
from apps.purchasing import models as purch
from apps.purchasing.services import invoice_readiness, prepare_invoice_payable
from tests import test_s2_acc_01_acceptance, test_s2_purch_invoice_approve_01


class AtomicInvoicePayableTests(TransactionTestCase):
    approval_fixture = test_s2_purch_invoice_approve_01.InvoiceApprovalTests
    fixture = approval_fixture.fixture
    fixtures = approval_fixture.fixtures
    employee = staticmethod(approval_fixture.employee)
    invoice = approval_fixture.invoice
    invoice_line = approval_fixture.invoice_line
    purchase = approval_fixture.purchase
    receipt = approval_fixture.receipt
    net = approval_fixture.net
    approve = approval_fixture.approve
    ordered = approval_fixture.ordered
    effect_counts = staticmethod(approval_fixture.effect_counts)

    def setUp(self):
        self.approval_fixture.setUp(self)
        self.case = test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests()
        self.case.setUp()

    def build(self, *, expected=None, enroll=True, accepted=80):
        case = self.case
        source = self.purchase(route="DIRECT", kind="SERVICE", supplier=case.vendor)
        source = purch.PurchaseLine.objects.create(
            purchase=source.purchase, number=2, item_code=source.item_code, kind="SERVICE",
            work_node=case.node, quantity=100, unit="EA", unit_price="12.5000",
        )
        self.receipt(source, accepted)
        invoice = self.invoice(supplier=case.vendor)
        line = self.invoice_line(source, invoice=invoice, quantity=80)
        self.net(invoice, amount="1000.00")
        readiness = invoice_readiness(self.operator, invoice.pk)
        self.assertEqual(readiness["ready"], accepted >= 80)
        day = timezone.localdate()
        window = case.window
        if not window.starts_on <= day < window.ends_on:
            window = acc.AnalysisWindow.objects.create(
                company=case.company, starts_on=day, ends_on=day + timedelta(days=1),
            )
        configuration = dict(
            invoice=invoice, company=case.company, project=self.project, supplier=case.vendor,
            expense=case.direct, payable=case.control, center=case.center, window=window,
            document_date=day, service_date=day, accepted_on=day, entry_date=day,
            readiness_fingerprint=expected or readiness["fingerprint"], rule_version="S2-PURCH-INVOICE-PAYABLE-01/v1",
            maker=get_user_model().objects.create_user(username="atomic-maker", is_active=False),
            publisher=get_user_model().objects.create_user(username="atomic-publisher", is_active=False),
        )
        if enroll:
            purch.AtomicInvoiceRule.objects.create(**configuration)
        return line, readiness["fingerprint"], configuration

    def assert_no_bundle(self):
        for model in (purch.SupplierInvoiceApproval, purch.AtomicInvoicePosting, acc.LedgerPosting,
                      acc.LedgerLine, acc.SupplierMovement, acc.PostingReceipt):
            self.assertFalse(model.objects.exists(), model)

    def test_manual_block_before_first_save_and_one_atomic_bundle_under_race(self):
        line, fingerprint, _ = self.build()
        reference = line.invoice.supplier_reference
        debit, credit = self.case.lines()
        manual = self.case.prepare(payable_reference=reference,
                                   lines=[debit, credit | {"payable_reference": reference}])
        manual = self.case.review(self.case.submit(manual))
        with self.assertRaises(ValidationError):
            self.case.post(manual)
        self.assert_payable_fence(manual)
        self.assert_no_bundle()
        preview = prepare_invoice_payable(self.operator, line.invoice_id)
        self.assertTrue(preview["ready"])
        self.assertIsNone(preview["payable_blocker"])
        with self.assertRaises(PermissionDenied):
            self.approve(line, fingerprint, self.operator)
        with self.assertRaises(PermissionDenied):
            prepare_invoice_payable(self.other, line.invoice_id)
        save = lambda: self.approve(line, fingerprint)
        initial, replay = self.ordered(save, save)
        self.assertTrue(initial["approved"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(initial["receipt_id"], replay["receipt_id"])
        self.assertEqual(str(acc.PostingReceipt.objects.get().pk), initial["receipt_id"])
        self.assertEqual(purch.SupplierInvoiceApproval.objects.count(), 1)
        self.assertEqual(acc.LedgerPosting.objects.count(), 1)
        self.assertEqual(purch.MatchAllocation.objects.count(), 1)
        self.assertEqual(list(acc.LedgerLine.objects.order_by("position").values_list("side", "amount")),
                         [("DEBIT", 1000), ("CREDIT", 1000)])
        self.assertEqual(acc.SupplierMovement.objects.get().signed_amount, 1000)
        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual(prepare_invoice_payable(self.operator, line.invoice_id)["payable_blocker"], "ALREADY_POSTED")
        with self.assertRaises(PermissionDenied):
            self.case.prepare(actor=self.manager)
        self.assertFalse(acc.PostingDependency.objects.exists())
        self.net(line.invoice, amount="1000.00", revision=2)
        changed = invoice_readiness(self.operator, line.invoice_id)
        self.assertFalse(self.approve(line, changed["fingerprint"])["approved"])
        self.assertEqual(save()["receipt_id"], initial["receipt_id"])
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.invoice(supplier=line.invoice.supplier, supplier_reference=line.invoice.supplier_reference)

    def assert_payable_fence(self, draft):
        with self.assertRaisesMessage(DatabaseError, "Synthetic invoice scope requires atomic automatic posting"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT public.acc_post(%s,%s,%s,%s)",
                               [draft.pk, self.case.publisher.pk, draft.revision, uuid4()])

    def test_same_supplier_without_project_cannot_prove_independence_by_reference(self):
        self.build()
        case = self.case
        for actor in (case.preparer, case.approver, case.publisher):
            actor.user_permissions.add(case.permission("acc_company"))
        center = case.center_for("PIP-COMPANY", "SHARED")
        account = case.account("T-530", "Shared expense", "EXPENSE", "DEBIT")
        _, credit = case.lines()
        draft = case.prepare(
            project_id=None, payable_reference="ALTERNATE-REFERENCE",
            lines=[
                {"account_id": str(account.pk), "amount": "1000.00", "side": "DEBIT",
                 "center_id": str(center.pk)},
                {key: value for key, value in credit.items() if key != "project_id"}
                | {"payable_reference": "ALTERNATE-REFERENCE"},
            ],
        )
        draft = case.review(case.submit(draft))
        self.assert_payable_fence(draft)
        self.assert_no_bundle()

    def test_different_supplier_in_same_project_keeps_ordinary_manual_posting(self):
        line, fingerprint, _ = self.build()
        acc.SupplierEnrollment.objects.create(company=self.case.company, party=self.vendor)
        debit, credit = self.case.lines()
        draft = self.case.prepare(supplier_id=self.vendor.pk,
                                  lines=[debit, credit | {"vendor_id": str(self.vendor.pk)}])
        self.case.post(self.case.review(self.case.submit(draft)))
        self.assertTrue(self.approve(line, fingerprint)["approved"])
        self.assertEqual(
            set(acc.SupplierMovement.objects.values_list("supplier_id", flat=True)),
            {self.vendor.pk, line.invoice.supplier_id},
        )

    def test_same_supplier_independent_invoice_in_other_project_keeps_manual_posting(self):
        sample, fingerprint, _ = self.build()
        case = self.case
        project = self.other_project
        node = WorkNode.objects.get(project=project, code="B-ITEM")
        purchase = purch.PurchaseEvidence.objects.create(
            project=project, supplier=case.vendor, identity=uuid4().hex,
            document_reference="INDEPENDENT-DIRECT-PURCHASE", route="DIRECT", currency="EGP",
        )
        source = purch.PurchaseLine.objects.create(
            purchase=purchase, number=1, item_code="SYN-ITEM", kind="SERVICE", work_node=node,
            quantity=80, unit="EA", unit_price="12.5000",
        )
        self.receipt(source, 80)
        invoice = self.invoice(project=project, supplier=case.vendor)
        independent = self.invoice_line(source, invoice=invoice, quantity=80)
        evidence = self.net(invoice, amount="1000.00", prepared_by=self.other)
        readiness = invoice_readiness(self.other, invoice.pk)
        result = self.approve(independent, readiness["fingerprint"], self.other_manager)
        self.assertTrue(result["approved"])
        self.assertNotIn("receipt_id", result)
        self.assert_no_accounting_posting()

        preparer = case.employee("other-acc-preparer", "OPERATOR", "acc_prepare", project=project)
        reviewer = case.employee("other-acc-reviewer", "MANAGER", "acc_review", project=project)
        publisher = case.employee("other-acc-publisher", "MANAGER", "acc_post", project=project)
        debit, credit = case.lines()
        reference = invoice.supplier_reference
        draft = case.prepare(
            actor=preparer, project_id=project.pk, payable_reference=reference,
            evidence_reference=evidence.reference,
            lines=[
                debit | {"project_id": str(project.pk), "center_id": str(case.other_center.pk),
                         "work_node_id": str(node.pk)},
                credit | {"project_id": str(project.pk), "payable_reference": reference},
            ],
        )
        draft = case.review(case.submit(draft, actor=preparer), actor=reviewer)
        manual_receipt = case.post(draft, actor=publisher)
        self.assertEqual(acc.SupplierMovement.objects.get().project_id, project.pk)
        self.assertTrue(prepare_invoice_payable(self.operator, sample.invoice_id)["ready"])
        automatic = self.approve(sample, fingerprint)
        self.assertTrue(automatic["approved"])
        self.assertNotEqual(str(manual_receipt.pk), automatic["receipt_id"])
        self.assertEqual(
            set(acc.SupplierMovement.objects.values_list("supplier_id", "project_id", "payable_reference")),
            {(case.vendor.pk, project.pk, reference),
             (case.vendor.pk, sample.invoice.project_id, sample.invoice.supplier_reference)},
        )
        self.assertEqual(purch.AtomicInvoicePosting.objects.get().rule_id, sample.invoice_id)

    def assert_no_accounting_posting(self):
        self.assertFalse(acc.LedgerPosting.objects.exists())
        self.assertFalse(acc.SupplierMovement.objects.exists())
        self.assertFalse(acc.PostingReceipt.objects.exists())

    def independent_in_sample_project(self):
        purchase = self.purchase(route="DIRECT", kind="SERVICE", supplier=self.case.vendor).purchase
        source = purch.PurchaseLine.objects.create(
            purchase=purchase, number=2, item_code="SYN-ITEM", kind="SERVICE",
            work_node=self.case.node, quantity=80, unit="EA", unit_price="12.5000",
        )
        self.receipt(source, 80)
        invoice = self.invoice(supplier=self.case.vendor)
        line = self.invoice_line(source, invoice=invoice, quantity=80)
        self.net(invoice, amount="1000.00")
        readiness = invoice_readiness(self.operator, invoice.pk)
        decision = self.approve(line, readiness["fingerprint"])
        self.assertTrue(decision["approved"])
        self.assertNotIn("receipt_id", decision)
        return invoice, decision["approval"]["id"]

    def linked_manual(self, invoice, approval_id):
        debit, credit = self.case.lines()
        draft = self.case.prepare(
            supplier_invoice_approval_id=approval_id, payable_reference=invoice.supplier_reference,
            lines=[debit, credit | {"payable_reference": invoice.supplier_reference}],
        )
        return self.case.review(self.case.submit(draft))

    def test_structured_independent_invoice_can_commit_before_reserved_invoice(self):
        sample, fingerprint, _ = self.build()
        independent, approval_id = self.independent_in_sample_project()
        first = self.linked_manual(independent, approval_id)
        duplicate = self.linked_manual(independent, approval_id)

        def post_duplicate():
            try:
                self.case.post(duplicate)
            except TransitionConflict:
                return "duplicate"
            self.fail("A second draft posted the same invoice.")

        first_and_sample = self.ordered(
            lambda: self.case.post(first), lambda: self.approve(sample, fingerprint),
        )
        receipt, sample_result = first_and_sample
        self.assertTrue(sample_result["approved"])
        self.assertNotEqual(str(receipt.pk), sample_result["receipt_id"])
        self.assertEqual(purch.ManualInvoicePosting.objects.get(invoice=independent).posting_id, receipt.posting_id)
        self.assertEqual(purch.AtomicInvoicePosting.objects.get().rule_id, sample.invoice_id)
        self.assertEqual(acc.SupplierMovement.objects.count(), 2)
        self.assertEqual(post_duplicate(), "duplicate")
        self.assertEqual(acc.SupplierMovement.objects.count(), 2)

    def test_reserved_invoice_can_commit_before_independent_manual_invoice(self):
        sample, fingerprint, _ = self.build()
        independent, approval_id = self.independent_in_sample_project()
        manual = self.linked_manual(independent, approval_id)
        sample_result, receipt = self.ordered(
            lambda: self.approve(sample, fingerprint), lambda: self.case.post(manual),
        )
        self.assertTrue(sample_result["approved"])
        self.assertNotEqual(str(receipt.pk), sample_result["receipt_id"])
        self.assertEqual(purch.ManualInvoicePosting.objects.get(invoice=independent).posting_id, receipt.posting_id)
        self.assertEqual(acc.SupplierMovement.objects.count(), 2)

    def test_independent_invoice_duplicate_concurrent_manual_publication_claims_once(self):
        self.build()
        invoice, approval_id = self.independent_in_sample_project()
        first = self.linked_manual(invoice, approval_id)
        duplicate = self.linked_manual(invoice, approval_id)

        def try_duplicate():
            try:
                self.case.post(duplicate)
            except TransitionConflict:
                return "duplicate"
            self.fail("A concurrent draft posted the same invoice.")

        key = uuid4()
        receipt, result = self.ordered(lambda: self.case.post(first, key=key), try_duplicate)
        self.assertEqual(result, "duplicate")
        self.assertEqual(self.case.post(first, key=key).pk, receipt.pk)
        self.assertEqual(purch.ManualInvoicePosting.objects.count(), 1)
        self.assertEqual(acc.SupplierMovement.objects.count(), 1)

    def test_scoped_manual_requires_current_approval_and_cannot_name_the_reserved_invoice(self):
        sample, fingerprint, _ = self.build()
        independent, approval_id = self.independent_in_sample_project()
        linked = self.linked_manual(independent, approval_id)
        with self.assertRaises(ValidationError):
            self.linked_manual(sample.invoice, approval_id)
        self.net(independent, amount="1000.00", revision=2)
        with self.assertRaises(ValidationError):
            self.case.post(linked)
        self.assert_no_accounting_posting()

        sample_result = self.approve(sample, fingerprint)
        self.assertTrue(sample_result["approved"])
        with self.assertRaises(ValidationError):
            self.linked_manual(sample.invoice, sample_result["approval"]["id"])
        self.assertFalse(purch.ManualInvoicePosting.objects.exists())
        self.assertEqual(acc.SupplierMovement.objects.count(), 1)

    def test_linked_draft_revision_requires_explicit_proof_and_protects_rollback(self):
        self.build()
        invoice, approval_id = self.independent_in_sample_project()
        debit, credit = self.case.lines()
        values = {
            "payable_reference": invoice.supplier_reference,
            "lines": [debit, credit | {"payable_reference": invoice.supplier_reference}],
        }
        draft = self.case.prepare(**values, supplier_invoice_approval_id=approval_id)
        old = acc.JournalRevision.objects.get(journal=draft)
        with self.assertRaises(ValidationError):
            self.case.prepare(**values, draft_id=draft.pk, expected_revision=1,
                              voucher_reference=draft.voucher_reference)
        draft.refresh_from_db()
        self.assertEqual(draft.revision, 1)
        self.assertEqual(str(purch.ManualInvoiceBinding.objects.get(revision=old).approval_id), approval_id)
        with self.assertRaisesMessage(DatabaseError, "Protected manual invoice identity prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("purchasing", "0007_atomic_invoice_payable")])

    def test_atomic_payable_full_reversal_preserves_history_and_reservation(self):
        line, fingerprint, _ = self.build()
        decision = self.approve(line, fingerprint)
        original_receipt = acc.PostingReceipt.objects.get(pk=decision["receipt_id"])
        original = original_receipt.posting
        bridge = purch.AtomicInvoicePosting.objects.values().get()
        original_lines = list(acc.LedgerLine.objects.filter(posting=original).order_by("position").values())
        original_audit = list(original.journal.audit_events.order_by("pk").values())
        approval = purch.SupplierInvoiceApproval.objects.values().get()
        previous = [("purchasing", "0008_structured_invoice_identity")]
        executor = MigrationExecutor(connection)
        full_schema = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate(previous)
        finally:
            MigrationExecutor(connection).migrate(full_schema)
        purchase_reversal = lambda: prepare_reversal(
            self.case.preparer, original.pk, entry_date=original.entry_date,
            reason="Synthetic correction of atomic invoice", voucher_reference=f"PIP-REV-{uuid4().hex}",
        )
        reversal = self.case.review(self.case.submit(purchase_reversal()))
        competitor = self.case.review(self.case.submit(purchase_reversal()))

        def compete():
            try:
                self.case.post(competitor)
            except ValidationError:
                return None
            self.fail("The same atomic payable was reversed twice.")

        key = uuid4()
        receipt, rejected = self.ordered(lambda: self.case.post(reversal, key=key), compete)
        self.assertIsNone(rejected)
        self.assertEqual(receipt.posting.reversal_of_id, original.pk)
        self.assertEqual(self.case.post(reversal, key=key).pk, receipt.pk)
        with self.assertRaises(ValidationError):
            purchase_reversal()
        self.assertEqual(list(acc.LedgerLine.objects.filter(posting=receipt.posting).order_by("position").values_list(
            "side", "amount", "account_id", "currency",
        )), [
            ({"DEBIT": "CREDIT", "CREDIT": "DEBIT"}[row["side"]], row["amount"], row["account_id"], row["currency"])
            for row in original_lines
        ])
        self.assertEqual(list(acc.LedgerLine.objects.filter(posting=original).order_by("position").values()), original_lines)
        self.assertEqual(list(original.journal.audit_events.order_by("pk").values()), original_audit)
        self.assertEqual(purch.SupplierInvoiceApproval.objects.values().get(), approval)
        self.assertEqual(purch.AtomicInvoicePosting.objects.values().get(), bridge)
        self.assertEqual(set(acc.SupplierMovement.objects.values_list("signed_amount", flat=True)), {-1000, 1000})
        self.net(line.invoice, amount="1000.00", revision=2)
        changed = invoice_readiness(self.operator, line.invoice_id)
        self.assertNotEqual(changed["fingerprint"], fingerprint)
        self.assertFalse(self.approve(line, changed["fingerprint"])["approved"])
        self.assertEqual(self.approve(line, fingerprint)["receipt_id"], str(original_receipt.pk))
        self.assert_payable_fence(self.case.review(self.case.submit(self.case.prepare())))
        self.assertFalse(purch.ManualInvoicePosting.objects.exists())
        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual((acc.LedgerPosting.objects.count(), acc.PostingReceipt.objects.count()), (2, 2))
        with self.assertRaisesMessage(DatabaseError, "Protected atomic payable reversal prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate(previous)
        independent, approval_id = self.independent_in_sample_project()
        independent_receipt = self.case.post(self.linked_manual(independent, approval_id))
        self.assertEqual(purch.ManualInvoicePosting.objects.get(invoice=independent).posting_id,
                         independent_receipt.posting_id)

    def test_missing_accepted_coverage_holds_without_allocating(self):
        line, fingerprint, _ = self.build(accepted=79)
        preview = prepare_invoice_payable(self.operator, line.invoice_id)
        self.assertFalse(preview["ready"])
        self.assertEqual(preview["payable_blocker"], "INVOICE_EVIDENCE_HELD")
        self.assertFalse(self.approve(line, fingerprint)["approved"])
        self.assertFalse(purch.MatchAllocation.objects.exists())
        self.assert_no_bundle()

    def test_rule_version_and_window_block_before_save(self):
        line, fingerprint, values = self.build(expected="b" * 64, enroll=False)
        with self.assertRaises(IntegrityError), transaction.atomic():
            purch.AtomicInvoiceRule.objects.create(**(values | {"rule_version": "unknown"}))
        purch.AtomicInvoiceRule.objects.create(**values)
        self.assertEqual(prepare_invoice_payable(self.operator, line.invoice_id)["payable_blocker"],
                         "RULE_EVIDENCE_CHANGED")
        self.assertFalse(self.approve(line, fingerprint)["approved"])
        self.assert_no_bundle()

    def test_closed_window_after_preparation_leaves_neither_approval_nor_posting(self):
        line, fingerprint, values = self.build()
        self.assertTrue(prepare_invoice_payable(self.operator, line.invoice_id)["ready"])
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.acc_close_company_window(%s)", [values["window"].pk])
        self.assertEqual(prepare_invoice_payable(self.operator, line.invoice_id)["payable_blocker"],
                         "POSTING_PERIOD_UNAVAILABLE")
        self.assertEqual(self.approve(line, fingerprint)["reasons"], ["POSTING_PERIOD_UNAVAILABLE"])
        self.assert_no_bundle()

    def test_failure_in_ledger_bundle_rolls_back_invoice_approval(self):
        line, fingerprint, _ = self.build()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION pg_temp.qa_fail_payable_receipt() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN RAISE EXCEPTION 'synthetic receipt failure'; END $$;
                CREATE TRIGGER qa_fail_payable_receipt BEFORE INSERT ON public.accounting_postingreceipt
                FOR EACH ROW EXECUTE FUNCTION pg_temp.qa_fail_payable_receipt();
            """)
            with self.assertRaisesMessage(DatabaseError, "synthetic receipt failure"):
                self.approve(line, fingerprint)
            self.assert_no_bundle()
            transaction.set_rollback(True)
        self.assertTrue(self.approve(line, fingerprint)["approved"])

    def test_historic_manual_commit_before_enrollment_is_held_and_preserved(self):
        line, fingerprint, values = self.build(enroll=False)
        manual = self.case.review(self.case.submit(self.case.prepare()))

        def enroll():
            purch.AtomicInvoiceRule.objects.create(**values)
            return self.approve(line, fingerprint)

        receipt, result = self.ordered(lambda: self.case.post(manual), enroll)
        self.assertFalse(result["approved"])
        self.assertEqual(prepare_invoice_payable(self.operator, line.invoice_id)["payable_blocker"],
                         "EXISTING_OR_AMBIGUOUS_PAYABLE")
        result = self.approve(line, fingerprint)
        self.assertFalse(result["approved"])
        self.assertEqual(acc.PostingReceipt.objects.get().pk, receipt.pk)
        self.assertFalse(purch.SupplierInvoiceApproval.objects.exists())

    def test_migration_can_round_trip_before_reservation_and_refuses_after_it(self):
        target = [("purchasing", "0006_invoice_payable_witness")]
        executor = MigrationExecutor(connection)
        full_schema = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate(target)
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass('public.purchasing_atomicinvoicerule')")
                self.assertIsNone(cursor.fetchone()[0])
        finally:
            MigrationExecutor(connection).migrate(full_schema)
        line, fingerprint, _ = self.build()
        with self.assertRaisesMessage(DatabaseError, "reservation prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate(target)
        self.assertTrue(self.approve(line, fingerprint)["approved"])

    def test_restricted_runtime_can_save_but_cannot_write_bridge_or_call_accounting_bundle(self):
        line, fingerprint, _ = self.build()
        scripts = Path(__file__).resolve().parents[1] / "ops/postgres"
        with transaction.atomic(), connection.cursor() as cursor:
            name = f"invoice_payable_runtime_{uuid4().hex}"
            role = sql.Identifier(name)
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [name])
            for script, tag in (
                ("s2_purchasing_match_01", "$purchasing_grants$"),
                ("s2_purch_invoice_ready_01", "$readiness_grants$"),
                ("s2_purch_invoice_approve_01", "$invoice_approval_grants$"),
                ("s2_purch_atomic_payable", "$atomic_payable_grants$"),
            ):
                statement = (scripts / f"{script}_runtime_grants.sql").read_text(encoding="utf-8")
                cursor.execute(statement[statement.index(f"DO {tag}"):statement.rindex("COMMIT;")])
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            self.assertTrue(prepare_invoice_payable(self.operator, line.invoice_id)["ready"])
            self.assertTrue(self.approve(line, fingerprint)["approved"])
            for query in (
                "SELECT * FROM public.purchasing_atomicinvoiceposting",
                "SELECT * FROM public.purchasing_atomicinvoicerule",
                "SELECT public.purch_atomic_blocker(NULL,NULL)",
            ):
                with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                    cursor.execute(query)
                self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            cursor.execute("""
                SELECT has_function_privilege(current_user, oid, 'EXECUTE')
                FROM pg_proc WHERE proname = 'acc_commit_posting_bundle'
            """)
            self.assertEqual(cursor.fetchall(), [(False,)])
            transaction.set_rollback(True)

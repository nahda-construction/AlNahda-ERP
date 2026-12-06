"""Synthetic PostgreSQL 18 tests of the invoice approval decision."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

from psycopg import sql

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.accounting import models as accounting
from apps.purchasing import models as procurement
from apps.purchasing.services import approve_invoice, invoice_readiness
from tests import test_s2_acc_01_acceptance, test_s2_cst_acc_01_acceptance, test_s2_purch_invoice_ready_01


class InvoiceApprovalTests(TransactionTestCase):
    fixture = test_s2_purch_invoice_ready_01.InvoiceReadinessTests
    fixtures = fixture.fixtures
    employee = staticmethod(fixture.employee)
    invoice = fixture.invoice
    invoice_line = fixture.invoice_line
    purchase = fixture.purchase
    receipt = fixture.receipt

    def setUp(self):
        self.fixture.setUp(self)
        self.manager = self.employee("invoice-manager", self.project, role="MANAGER")
        self.other_manager = self.employee("other-invoice-manager", self.other_project, role="MANAGER")

    @staticmethod
    def effect_counts():
        return InvoiceApprovalTests.fixture.effect_counts() + (
            accounting.AnalysisCutoff.objects.count(), accounting.PostingDependency.objects.count(),
        )

    def tearDown(self):
        self.assertEqual(self.initial_effects, self.effect_counts())

    def net(self, invoice, amount="12.50", revision=1, **changes):
        return procurement.InvoiceNetEvidence.objects.create(**({
            "invoice": invoice, "reference": f"SYN-NET-{revision}", "revision": revision,
            "shape": "LINE_NET_ONLY", "documented_net": amount, "prepared_by": self.operator,
        } | changes))

    def ready(self, *, source=None, **changes):
        source = source or self.purchase()
        self.receipt(source, 1)
        line = self.invoice_line(source, **changes)
        self.net(line.invoice)
        status = invoice_readiness(self.operator, line.invoice_id)
        self.assertTrue(status["ready"])
        return line, status["fingerprint"]

    def approve(self, line, fingerprint, actor=None):
        return approve_invoice(actor or self.manager, line.invoice_id, readiness_fingerprint=fingerprint)

    def ordered(self, first, second):
        backend = Queue()

        def contender():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend.put(cursor.fetchone()[0])
                return second()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                value = first()
                pending = pool.submit(contender)
                pid = backend.get(timeout=5)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                        if cursor.fetchone()[0]:
                            break
                    if pending.done():
                        self.fail("The concurrent action completed before the fenced write committed")
                    sleep(0.02)
                else:
                    self.fail("The concurrent action did not wait on the expected transaction")
            return value, pending.result(timeout=10)

    def test_manager_direct_purchase_and_idempotent_replay(self):
        line, fingerprint = self.ready(source=self.purchase(route="DIRECT"))
        owner = Client()
        owner.force_login(self.manager)
        self.assertEqual(owner.get("/employees/accounting/", HTTP_HOST="owner.localhost").status_code, 404)
        created, replay = self.ordered(lambda: self.approve(line, fingerprint), lambda: self.approve(line, fingerprint))
        self.assertTrue(created["approved"])
        self.assertFalse(created["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(created["approval"], replay["approval"])
        event = procurement.SupplierInvoiceApproval.objects.get()
        self.assertEqual((event.approver_id, event.evidence.prepared_by_id), (self.manager.pk, self.operator.pk))
        self.assertFalse(event.same_preparer_and_approver)
        self.assertFalse(created["approval"]["same_preparer_and_approver"])
        self.assertEqual(created["approval"]["prepared_by_id"], self.operator.pk)
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)
        self.assertEqual(owner.get("/employees/accounting/", HTTP_HOST="owner.localhost").status_code, 404)
        with self.assertRaises(DatabaseError), transaction.atomic():
            procurement.SupplierInvoiceApproval.objects.filter(pk=event.pk).update(approver=self.other_manager)

    def test_authority_and_unproven_preparer(self):
        line, fingerprint = self.ready()
        for actor in (self.operator, self.other_manager, self.viewer):
            with self.assertRaises(PermissionDenied):
                self.approve(line, fingerprint, actor=actor)
        self.net(line.invoice, revision=2, prepared_by=None)
        current = invoice_readiness(self.manager, line.invoice_id)
        self.assertTrue(current["ready"])
        self.assertEqual(procurement.MatchDecision.objects.get(pk=line.pk).actor_id, self.operator.pk)
        self.assertEqual(self.approve(line, current["fingerprint"]),
                         {"approved": False, "reasons": ["PREPARER_UNPROVEN"]})
        self.assertFalse(procurement.SupplierInvoiceApproval.objects.exists())
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)

    def test_manager_preparing_own_ready_revision_is_audited_and_replayed(self):
        source = self.purchase(route="DIRECT")
        self.receipt(source, 1)
        line = self.invoice_line(source)
        evidence = self.net(line.invoice, prepared_by=self.manager)
        # The matching actor is separate and must not supply preparation identity.
        fingerprint = invoice_readiness(self.operator, line.invoice_id)["fingerprint"]
        created, replay = self.ordered(lambda: self.approve(line, fingerprint), lambda: self.approve(line, fingerprint))
        self.assertTrue(created["approved"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(created["approval"], replay["approval"])
        self.assertEqual(created["approval"]["prepared_by_id"], self.manager.pk)
        event = procurement.SupplierInvoiceApproval.objects.get()
        self.assertTrue(event.same_preparer_and_approver)
        self.assertTrue(created["approval"]["same_preparer_and_approver"])
        self.assertEqual((event.approver_id, event.evidence_id), (self.manager.pk, evidence.pk))
        self.net(line.invoice, revision=2, prepared_by=None)
        current = invoice_readiness(self.operator, line.invoice_id)
        self.assertNotEqual(current["fingerprint"], fingerprint)
        self.assertEqual(self.approve(line, current["fingerprint"])["reasons"], ["PREPARER_UNPROVEN"])
        self.assertEqual(self.approve(line, fingerprint)["approval"], created["approval"])
        self.assertEqual(procurement.SupplierInvoiceApproval.objects.count(), 1)
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)
        with self.assertRaisesMessage(DatabaseError, "same-actor invoice approvals prevent rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("purchasing", "0004_invoice_approval")])

    def test_bad_stale_or_held_inputs_do_not_match_or_allocate(self):
        source = self.purchase()
        self.receipt(source, 1)
        line = self.invoice_line(source)
        self.net(line.invoice)
        for invalid in (None, "", "invalid"):
            with self.assertRaises(ValidationError):
                self.approve(line, invalid)
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT public.purch_approve_invoice(%s,%s,NULL)", [line.invoice_id, self.manager.pk])
        denied = self.approve(line, "f" * 64)
        self.assertFalse(denied["approved"])
        self.assertIn("STALE_SNAPSHOT", denied["reasons"])
        self.assertFalse(procurement.MatchDecision.objects.exists())
        self.assertFalse(procurement.MatchAllocation.objects.exists())
        self.assertFalse(procurement.SupplierInvoiceApproval.objects.exists())

    def test_held_line_amount_keeps_exact_cents(self):
        large = self.invoice_line(
            self.purchase(), quantity=Decimal("99999999999999.9999"), unit_price=Decimal("100"),
        )
        result = self.approve(large, "f" * 64)
        self.assertFalse(result["approved"])
        amount = result["lines"][0]["amount"]
        self.assertIsInstance(amount, Decimal)
        self.assertEqual(amount, Decimal("9999999999999999.99"))
        self.assertFalse(procurement.MatchAllocation.objects.exists())

    def test_new_net_or_line_serializes_both_commit_orders(self):
        for kind in ("line", "net"):
            for approve_first in (False, True):
                with self.subTest(kind=kind, approve_first=approve_first):
                    source = self.purchase()
                    line, fingerprint = self.ready(source=source)

                    def change():
                        if kind == "line":
                            return self.invoice_line(source, invoice=line.invoice, number=2)
                        return self.net(line.invoice, revision=2)

                    decision = lambda: self.approve(line, fingerprint)
                    if approve_first:
                        result, _ = self.ordered(decision, change)
                        self.assertTrue(result["approved"])
                        self.assertTrue(decision()["replayed"])
                        current = invoice_readiness(
                            self.operator, line.invoice_id, expected_fingerprint=fingerprint,
                        )
                        self.assertFalse(current["ready"])
                    else:
                        _, result = self.ordered(change, decision)
                        self.assertFalse(result["approved"])
                        self.assertIn("STALE_SNAPSHOT", result["reasons"])
                    self.assertEqual(procurement.SupplierInvoiceApproval.objects.filter(
                        invoice=line.invoice,
                    ).count(), int(approve_first))
                    self.assertEqual(procurement.MatchAllocation.objects.filter(
                        decision__invoice_line__invoice=line.invoice,
                    ).count(), 1)

    def test_revocation_serializes_both_orders_and_preserves_history(self):
        for approve_first in (False, True):
            line, fingerprint = self.ready()
            membership = ProjectAccess.objects.get(user=self.manager, project=self.project)

            def revoke():
                ProjectAccess.objects.filter(pk=membership.pk).update(active=False, revoked_at=timezone.now())

            decision = lambda: self.approve(line, fingerprint)
            if approve_first:
                result, _ = self.ordered(decision, revoke)
                self.assertTrue(result["approved"])
                with self.assertRaises(PermissionDenied):
                    decision()
                self.assertTrue(procurement.SupplierInvoiceApproval.objects.filter(invoice=line.invoice).exists())
            else:
                with self.assertRaises(PermissionDenied):
                    self.ordered(revoke, decision)
                self.assertFalse(procurement.SupplierInvoiceApproval.objects.filter(invoice=line.invoice).exists())
            ProjectAccess.objects.filter(pk=membership.pk).update(active=True, revoked_at=None)

    def test_accrual_competes_with_approval_without_altering_procurement_evidence(self):
        case = test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests()
        case.setUp()
        for approve_first, reference in [(False, "SYNTHETIC-CONTROL-01"), (True, "SYNTHETIC-CONTROL-02")]:
            source = self.purchase(supplier=case.vendor)
            invoice = self.invoice(supplier=case.vendor, supplier_reference=reference)
            line, fingerprint = self.ready(source=source, invoice=invoice)
            prepared = case.prepare(payable_reference=reference, lines=[
                entry | {"payable_reference": reference} if entry["side"] == "CREDIT" else entry
                for entry in case.lines()
            ])
            approved = case.review(case.submit(prepared))
            accrual = lambda: case.post(approved)
            decision = lambda: self.approve(line, fingerprint)
            if approve_first:
                result, _ = self.ordered(decision, accrual)
                self.assertTrue(result["approved"])
                self.assertTrue(decision()["replayed"])
            else:
                _, result = self.ordered(accrual, decision)
                self.assertFalse(result["approved"])
                self.assertEqual(result["lines"][0]["current_reason"], "ACCRUAL_OVERLAP")
            self.initial_effects = self.effect_counts()
            self.assertEqual(procurement.MatchAllocation.objects.filter(decision_id=line.pk).count(), 1)

    def test_receipt_with_new_service_link_waits_or_invalidates_approval(self):
        case = test_s2_cst_acc_01_acceptance.SyntheticServiceAccrualTests()
        try:
            case.setUp()
            self.initial_effects = self.effect_counts()
            for approve_first in (False, True):
                source = self.purchase()
                line, fingerprint = self.ready(source=source)

                def link_receipt():
                    self.receipt(source, 1, service_effect_id=case.source.effect_id)

                decision = lambda: self.approve(line, fingerprint)
                if approve_first:
                    result, _ = self.ordered(decision, link_receipt)
                    self.assertTrue(result["approved"])
                    self.assertTrue(decision()["replayed"])
                else:
                    _, result = self.ordered(link_receipt, decision)
                    self.assertFalse(result["approved"])
                    self.assertEqual(result["lines"][0]["current_reason"], "ACCRUAL_OVERLAP")
                self.assertEqual(procurement.MatchAllocation.objects.filter(decision_id=line.pk).count(), 1)
        finally:
            case.doCleanups()

    def test_restricted_runtime_can_approve_without_table_access(self):
        line, fingerprint = self.ready()
        role_name = f"invoice_approval_qa_{uuid4().hex}"
        scripts = Path(__file__).resolve().parents[1] / "ops/postgres"
        with transaction.atomic(), connection.cursor() as cursor:
            role = sql.Identifier(role_name)
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [role_name])
            for script, tag in [
                ("s2_purchasing_match_01_runtime_grants.sql", "$purchasing_grants$"),
                ("s2_purch_invoice_ready_01_runtime_grants.sql", "$readiness_grants$"),
                ("s2_purch_invoice_approve_01_runtime_grants.sql", "$invoice_approval_grants$"),
            ]:
                statement = (scripts / script).read_text(encoding="utf-8")
                cursor.execute(statement[statement.index(f"DO {tag}"):statement.rindex("COMMIT;")])
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            self.assertTrue(self.approve(line, fingerprint)["approved"])
            with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                cursor.execute("SELECT * FROM public.purchasing_supplierinvoiceapproval")
            self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            transaction.set_rollback(True)

    def test_rollback_preserves_preparation_provenance(self):
        line, _ = self.ready()
        with self.assertRaisesMessage(DatabaseError, "approval provenance prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("purchasing", "0003_invoice_readiness")])
        self.assertEqual(procurement.InvoiceNetEvidence.objects.get(invoice=line.invoice).prepared_by_id,
                         self.operator.pk)

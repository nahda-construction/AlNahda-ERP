"""Synthetic PostgreSQL 18 acceptance of supplier invoice readiness."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from psycopg import sql

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.purchasing import models as procurement
from apps.purchasing.services import invoice_readiness, match_invoice
from tests import test_s2_acc_01_acceptance, test_s2_cst_acc_01_acceptance, test_s2_purchasing_match_01


class InvoiceReadinessTests(TransactionTestCase):
    fixture = test_s2_purchasing_match_01.PurchasingMatchTests
    fixtures = fixture.fixtures
    setUp = fixture.setUp
    tearDown = fixture.tearDown
    employee = staticmethod(fixture.employee)
    effect_counts = staticmethod(fixture.effect_counts)
    purchase = fixture.purchase
    receipt = fixture.receipt
    invoice_line = fixture.invoice_line

    def invoice(self, **changes):
        return procurement.SupplierInvoice.objects.create(**({
            "project": self.project, "supplier": self.vendor, "supplier_reference": uuid4().hex, "currency": "EGP",
        } | changes))

    def net(self, invoice, amount, *, revision=1, shape="LINE_NET_ONLY"):
        return procurement.InvoiceNetEvidence.objects.create(
            invoice=invoice, revision=revision, reference=f"SYN-NET-{revision}",
            shape=shape, documented_net=amount,
        )

    def assess(self, invoice, **options):
        return invoice_readiness(self.operator, invoice.pk, **options)

    def test_empty_and_missing_documented_net_are_held(self):
        invoice = self.invoice()
        self.net(invoice, "0.00")
        empty = self.assess(invoice)
        self.assertFalse(empty["ready"])
        self.assertIn("EMPTY_INVOICE", empty["reasons"])
        self.assertEqual(empty["lines"], [])
        source = self.purchase()
        self.receipt(source, 1)
        line = self.invoice_line(source)
        result = self.assess(line.invoice)
        self.assertFalse(result["ready"])
        self.assertIn("MISSING_NET_EVIDENCE", result["reasons"])
        self.assertEqual(result["lines"][0]["current_reason"], "MATCHED")

    def test_direct_and_mixed_partial_coverage_then_later_receipt(self):
        direct, formal = self.purchase(route="DIRECT"), self.purchase()
        self.receipt(direct, 1)
        self.receipt(formal, 35, rejected=5)
        first = self.invoice_line(direct)
        second = self.invoice_line(formal, invoice=first.invoice, number=2, quantity=40)
        self.net(first.invoice, "512.50")
        held = self.assess(first.invoice)
        self.assertEqual((held["ready"], held["reasons"]), (False, ["LINE_HOLD"]))
        self.assertEqual([line["current_reason"] for line in held["lines"]], ["MATCHED", "ACCEPTED_QUANTITY"])
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)
        self.receipt(formal, 5)
        ready = self.assess(first.invoice)
        self.assertTrue(ready["ready"])
        self.assertEqual([line["current_reason"] for line in ready["lines"]], ["MATCHED", "MATCHED"])
        self.assertEqual(sum(procurement.MatchAllocation.objects.filter(
            decision_id=second.pk,
        ).values_list("quantity", flat=True)), 40)
        self.assertEqual(ready, self.assess(first.invoice, expected_fingerprint=ready["fingerprint"]))
        self.assertEqual(procurement.MatchAllocation.objects.count(), 3)

    def test_formal_invoice_for_40_uses_only_40_from_order_for_100(self):
        source = self.purchase()
        self.receipt(source, 40)
        line = self.invoice_line(source, quantity=40)
        self.net(line.invoice, "500.00")
        self.assertTrue(self.assess(line.invoice)["ready"])
        self.assertEqual(procurement.MatchAllocation.objects.get().quantity, 40)

    def test_exact_net_and_unsupported_components_no_rounding(self):
        source = self.purchase(route="DIRECT")
        self.receipt(source, 10)
        line = self.invoice_line(source)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.net(line.invoice, "12.500")
        self.net(line.invoice, "12.49")
        self.assertIn("NET_DIFFERENCE", self.assess(line.invoice)["reasons"])
        self.net(line.invoice, "12.50", revision=2, shape="UNCLASSIFIED")
        self.assertIn("UNCLASSIFIED_NET", self.assess(line.invoice)["reasons"])
        precise = self.invoice_line(source, quantity=Decimal("0.0004"))
        self.invoice_line(source, quantity=Decimal("0.0004"), invoice=precise.invoice, number=2)
        self.net(precise.invoice, "0.01")
        fractional = self.assess(precise.invoice)
        self.assertFalse(fractional["ready"])
        self.assertIn("SUBCENT_LINE", fractional["reasons"])

    def test_existing_witness_is_stale_after_line_set_or_document_revision_changes(self):
        source = self.purchase()
        self.receipt(source, 5)
        line = self.invoice_line(source)
        self.net(line.invoice, "12.50")
        first = self.assess(line.invoice)
        self.assertTrue(first["ready"])
        added = self.invoice_line(source, invoice=line.invoice, number=2)
        stale = self.assess(line.invoice, expected_fingerprint=first["fingerprint"])
        self.assertIn("STALE_NET_EVIDENCE", stale["reasons"])
        self.assertIn("STALE_SNAPSHOT", stale["reasons"])
        self.assertFalse(procurement.MatchAllocation.objects.filter(decision_id=added.pk).exists())
        self.net(line.invoice, "25.00", revision=2)
        current = self.assess(line.invoice)
        self.assertTrue(current["ready"])
        self.assertNotEqual(first["fingerprint"], current["fingerprint"])
        self.net(line.invoice, "25.00", revision=3)
        recheck = self.assess(line.invoice, expected_fingerprint=current["fingerprint"])
        self.assertEqual((recheck["ready"], recheck["reasons"]), (False, ["STALE_SNAPSHOT"]))
        self.assertEqual(procurement.MatchAllocation.objects.count(), 2)

    def test_matching_recheck_observes_later_posting_without_rewriting_old_result(self):
        case = test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests()
        case.setUp()
        source = self.purchase(supplier=case.vendor)
        self.receipt(source, 1)
        invoice = self.invoice(supplier=case.vendor, supplier_reference="SYNTHETIC-CONTROL-01")
        line = self.invoice_line(source, invoice=invoice)
        self.net(invoice, "12.50")
        prior = self.assess(invoice)
        self.assertTrue(prior["ready"])
        case.post(case.review(case.submit(case.prepare())))
        self.initial_effects = self.effect_counts()
        held = self.assess(invoice, expected_fingerprint=prior["fingerprint"])
        self.assertFalse(held["ready"])
        self.assertEqual(held["lines"][0]["current_reason"], "ACCRUAL_OVERLAP")
        self.assertEqual(held["lines"][0]["match_reason"], "MATCHED")
        self.assertEqual(procurement.MatchDecision.objects.get(pk=line.pk).reason, "MATCHED")
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)

    def test_service_reservation_blocks_after_old_match(self):
        source = self.purchase(kind="SERVICE", route="DIRECT")
        self.receipt(source, 1)
        line = self.invoice_line(source)
        self.net(line.invoice, "12.50")
        self.assertEqual(match_invoice(self.operator, line.invoice_id)[0].reason, "MATCHED")
        case = test_s2_cst_acc_01_acceptance.SyntheticServiceAccrualTests()
        try:
            case.setUp()
            self.initial_effects = self.effect_counts()
            result = self.assess(line.invoice)
            self.assertEqual([item["current_reason"] for item in result["lines"]], ["ACCRUAL_OVERLAP"])
            self.assertFalse(result["ready"])
            self.assertEqual(procurement.MatchAllocation.objects.count(), 1)
        finally:
            case.doCleanups()

    def test_two_readiness_transactions_reserve_once_and_reuse_own_coverage(self):
        source = self.purchase()
        self.receipt(source, 1)
        invoices = [self.invoice_line(source).invoice for _ in range(2)]
        for invoice in invoices:
            self.net(invoice, "12.50")
        start = Barrier(2)

        def evaluate(invoice):
            try:
                start.wait(timeout=5)
                return self.assess(invoice)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            checks = [pool.submit(evaluate, invoice) for invoice in invoices]
            outcomes = [future.result(timeout=15) for future in checks]
        self.assertEqual(sum(outcome["ready"] for outcome in outcomes), 1)
        winner = next(index for index, outcome in enumerate(outcomes) if outcome["ready"])
        self.assertEqual(self.assess(invoices[winner]), outcomes[winner])
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)

    def test_restricted_runtime_can_evaluate_without_reading_or_writing_net_evidence(self):
        source = self.purchase()
        self.receipt(source, 1)
        line = self.invoice_line(source)
        self.net(line.invoice, "12.50")
        role_name = f"readiness_qa_{uuid4().hex}"
        scripts = Path(__file__).resolve().parents[1] / "ops/postgres"
        with transaction.atomic(), connection.cursor() as cursor:
            role = sql.Identifier(role_name)
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [role_name])
            for script, tag in [
                ("s2_purchasing_match_01_runtime_grants.sql", "$purchasing_grants$"),
                ("s2_purch_invoice_ready_01_runtime_grants.sql", "$readiness_grants$"),
            ]:
                statement = (scripts / script).read_text(encoding="utf-8")
                command = statement[statement.index(f"DO {tag}"):statement.rindex("COMMIT;")]
                cursor.execute(command)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            self.assertTrue(self.assess(line.invoice)["ready"])
            for statement in [
                "SELECT * FROM public.purchasing_invoicenetevidence",
                "UPDATE public.purchasing_invoicenetevidence SET revision = revision",
                "SELECT public.purch_readiness_snapshot(NULL)",
            ]:
                with self.subTest(statement=statement):
                    with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                        cursor.execute(statement)
                    self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            transaction.set_rollback(True)

    def test_permission_and_audited_evidence_are_protected(self):
        invoice = self.invoice()
        row = self.net(invoice, "0.00")
        for actor in [self.other, self.viewer]:
            with self.assertRaises(PermissionDenied):
                invoice_readiness(actor, invoice.pk)
        ProjectAccess.objects.filter(user=self.operator, project=self.project).update(
            active=False, revoked_at=timezone.now(),
        )
        with self.assertRaises(PermissionDenied):
            self.assess(invoice)
        with self.assertRaises(DatabaseError), transaction.atomic():
            procurement.InvoiceNetEvidence.objects.filter(pk=row.pk).update(documented_net="1.00")
        with self.assertRaisesMessage(DatabaseError, "net history prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("purchasing", "0002_match_controls")])

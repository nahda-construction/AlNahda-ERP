"""Synthetic verification of payable evidence and the unresolved writer boundary."""

import json
from datetime import timedelta
from uuid import uuid4

import psycopg
from psycopg import sql

from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from apps.accounting import models as accounting
from apps.purchasing import models as procurement
from apps.purchasing.services import invoice_readiness
from tests import test_s2_acc_01_acceptance, test_s2_cst_01_acceptance, test_s2_purch_invoice_approve_01


class InvoicePayableEvidenceTests(TransactionTestCase):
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
        self.accounting = test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests()
        self.accounting.setUp()
        self.login = f"payable_qa_{uuid4().hex}"
        self.password = uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(self.login), sql.Literal(self.password),
            ))
            self.addCleanup(self.remove_role)
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(self.login)))
            cursor.execute(sql.SQL(
                "GRANT EXECUTE ON FUNCTION public.purch_assess_invoice_payable(uuid) TO {}"
            ).format(sql.Identifier(self.login)))
            cursor.execute("SELECT oid FROM pg_roles WHERE rolname = %s", [self.login])
            self.oid = cursor.fetchone()[0]

    def remove_role(self):
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(self.login)))
            cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(self.login)))

    def build(self, *, kind="SERVICE", reference=None):
        case = self.accounting
        source = self.purchase(route="DIRECT", kind=kind, supplier=case.vendor)
        # The purchase fixture creates its line directly. Bind the project's
        # cost item using a separate source line rather than editing evidence.
        line_source = procurement.PurchaseLine.objects.create(
            purchase=source.purchase, number=2, item_code=source.item_code, kind=kind,
            work_node=case.node, quantity=100, unit="EA", unit_price="12.5000",
        )
        self.receipt(line_source, 80)
        invoice = self.invoice(supplier=case.vendor, supplier_reference=reference or f"PAYABLE-{uuid4().hex}")
        line = self.invoice_line(line_source, invoice=invoice, quantity=80)
        self.net(invoice, amount="1000.00")
        readiness = invoice_readiness(self.operator, invoice.pk)
        approval = self.approve(line, readiness["fingerprint"])
        self.assertTrue(approval["approved"])
        # Explicit synthetic entry date: reuse the accounting fixture period.
        # Approval is current, so create a later project/company accounting
        # window if the pinned date is outside the fixture's original sample.
        payable_date = timezone.localdate()
        window = case.window
        if not window.starts_on <= payable_date < window.ends_on:
            window, _ = accounting.AnalysisWindow.objects.get_or_create(
                company=case.company, starts_on=payable_date, ends_on=payable_date + timedelta(days=1),
            )
        return procurement.InvoicePayableWitness.objects.create(
            approval_id=approval["approval"]["id"], company=case.company,
            expense=case.direct, payable=case.control, center=case.center, window=window, entry_date=payable_date,
            rule_reference="SYNTHETIC-INVOICE-SERVICE-ACCRUAL-v1", login_name=self.login, login_oid=self.oid,
        )

    def assess(self, witness):
        params = connection.get_connection_params()
        with psycopg.connect(**(params | {"user": self.login, "password": self.password})) as worker:
            return json.loads(worker.execute("SELECT public.purch_assess_invoice_payable(%s)::text",
                                             [witness.pk]).fetchone()[0])

    def assess_in_current_connection(self, witness):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql.SQL("SET LOCAL SESSION AUTHORIZATION {}").format(sql.Identifier(self.login)))
            cursor.execute("SELECT public.purch_assess_invoice_payable(%s)::text", [witness.pk])
            result = json.loads(cursor.fetchone()[0])
            cursor.execute("RESET SESSION AUTHORIZATION")
            return result

    def test_approved_direct_use_is_held_stably_by_real_restricted_login(self):
        witness = self.build()
        expected = self.effect_counts()
        observed = self.assess(witness)
        self.assertEqual((observed["status"], observed["reason"]), ("HELD", "SHARED_IDENTITY_UNPROVEN"))
        self.assertEqual(observed, self.assess(witness))
        self.assertEqual(observed["business_identity"][1], str(witness.approval.invoice_id))
        self.assertEqual(self.effect_counts(), expected)
        self.assertFalse(accounting.PostingReceipt.objects.exists())
        params = connection.get_connection_params()
        with psycopg.connect(**(params | {"user": self.login, "password": self.password})) as worker:
            for command, parameters in (
                ("SELECT * FROM public.purchasing_invoicepayablewitness", []),
                ("SELECT public.purch_assess_invoice_payable(%s)", [uuid4()]),
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                    worker.execute(command, parameters)
        with self.assertRaisesMessage(DatabaseError, "payable evidence prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("purchasing", "0005_invoice_preparer_decision")])

    def test_closed_period_changed_net_and_goods_are_held(self):
        witness = self.build()
        outside = self.build(kind="GOODS")
        expected = self.effect_counts()
        self.assertEqual(self.assess(outside)["reason"], "OUTSIDE_SYNTHETIC_RULE")
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.acc_close_company_window(%s)", [witness.window_id])
        self.assertEqual(self.assess(witness)["reason"], "POSTING_PERIOD_UNAVAILABLE")
        self.net(witness.approval.invoice, amount="1000.00", revision=2)
        self.assertEqual(self.assess(witness)["reason"], "APPROVAL_EVIDENCE_CHANGED")
        self.assertEqual(self.effect_counts(), expected)

    def test_later_service_effect_link_is_held_without_an_accounting_effect(self):
        witness = self.build()
        case = test_s2_cst_01_acceptance.CostSourceAcceptanceTests()
        case.setUp()
        proof = case.approved("PROOF", case.proof())
        target = witness.approval.invoice.lines.get().purchase_line
        self.receipt(target, 1, service_effect_id=proof.pk)
        expected = self.effect_counts()
        self.assertEqual(self.assess(witness)["reason"], "ACCRUAL_OVERLAP")
        self.assertEqual(self.effect_counts(), expected)
        self.assertFalse(accounting.SupplierMovement.objects.exists())

    def test_ordered_manual_post_is_detected_but_no_cross_path_claim_exists(self):
        case = self.accounting
        witness = self.build(reference="SYNTHETIC-CONTROL-01")
        manual = case.review(case.submit(case.prepare()))
        receipt, assessment = self.ordered(
            lambda: case.post(manual), lambda: self.assess_in_current_connection(witness),
        )
        self.assertIsNotNone(receipt.pk)
        self.assertEqual((assessment["status"], assessment["reason"]), ("HELD", "ACCRUAL_OVERLAP"))
        self.assertEqual(accounting.SupplierMovement.objects.count(), 1)

        other = self.build(reference="LATER-REFERENCE")
        draft = case.prepare(payable_reference="LATER-REFERENCE", lines=[
            entry | {"payable_reference": "LATER-REFERENCE"} if entry["side"] == "CREDIT" else entry
            for entry in case.lines()
        ])
        draft = case.review(case.submit(draft))
        before, committed = self.ordered(
            lambda: self.assess_in_current_connection(other), lambda: case.post(draft),
        )
        self.assertEqual(before["reason"], "SHARED_IDENTITY_UNPROVEN")
        self.assertIsNotNone(committed.pk)
        self.assertEqual(accounting.LedgerPosting.objects.count(), 2)
        self.assertEqual(self.assess(other)["reason"], "ACCRUAL_OVERLAP")

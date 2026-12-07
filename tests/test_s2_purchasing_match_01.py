"""PostgreSQL 18 acceptance of procurement evidence, with no financial outputs."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP
from apps.accounting import models as accounting
from apps.costing.models import CostEffect
from apps.inventory.models import StockMovement
from apps.projects.models import Party, Project
from apps.purchasing import models as procurement
from apps.purchasing.services import match_invoice
from tests import test_s2_acc_01_acceptance, test_s2_cst_acc_01_acceptance


class PurchasingMatchTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        self.assertEqual(connection.pg_version // 10000, 18)
        self.project = Project.objects.get(code="DEMO-A")
        self.other_project = Project.objects.get(code="DEMO-B")
        self.vendor = Party.objects.create(code="PURCH-SYN", name="Synthetic supplier", identity_kind="EXTERNAL")
        self.operator = self.employee("purch-operator", self.project)
        self.other = self.employee("purch-other", self.other_project)
        self.viewer = self.employee("purch-viewer", self.project, role="VIEWER")
        self.initial_effects = self.effect_counts()

    @staticmethod
    def employee(username, project, role="OPERATOR"):
        user = get_user_model().objects.create_user(username=username)
        user.groups.add(Group.objects.get_or_create(name=EMPLOYEE_GROUP)[0])
        ProjectAccess.objects.create(user=user, project=project, role=role, granted_by=user, granted_at=timezone.now())
        return user

    @staticmethod
    def effect_counts():
        return tuple(model.objects.count() for model in (
            accounting.LedgerPosting, accounting.SupplierMovement, accounting.ServiceAccrualClaim,
            StockMovement, CostEffect,
        ))

    def tearDown(self):
        self.assertEqual(self.effect_counts(), self.initial_effects)

    def purchase(self, *, route="FORMAL", quantity=100, kind="GOODS", **changes):
        document = procurement.PurchaseEvidence.objects.create(**({
            "project": self.project, "supplier": self.vendor, "identity": uuid4().hex,
            "document_reference": uuid4().hex, "route": route, "currency": "EGP",
        } | changes))
        return procurement.PurchaseLine.objects.create(
            purchase=document, number=1, item_code="SYN-ITEM", kind=kind,
            quantity=quantity, unit="EA", unit_price="12.5000",
        )

    def receipt(self, source, accepted, *, rejected=0, coverage=None, **changes):
        document = procurement.ReceiptEvidence.objects.create(
            purchase=source.purchase, document_reference=uuid4().hex,
        )
        return procurement.ReceiptLine.objects.create(**({
            "receipt": document, "purchase_line": source, "coverage_reference": coverage or uuid4().hex,
            "received": accepted + rejected, "accepted": accepted, "rejected": rejected, "unit": source.unit,
        } | changes))

    def invoice_line(self, source, *, quantity=1, invoice=None, number=1, **changes):
        if invoice is None:
            invoice = procurement.SupplierInvoice.objects.create(
                project=self.project, supplier=self.vendor, supplier_reference=uuid4().hex, currency="EGP",
            )
        return procurement.InvoiceLine.objects.create(**({
            "invoice": invoice, "number": number, "purchase_line": source,
            "item_code": "SYN-ITEM", "quantity": quantity, "unit": "EA", "unit_price": "12.5000",
        } | changes))

    def reason(self, line, actor=None):
        results = match_invoice(actor or self.operator, line.invoice_id)
        return next(result.reason for result in results if result.invoice_line_id == line.pk)

    def test_partial_three_way_receipts_and_held_recheck(self):
        source = self.purchase()
        first = self.receipt(source, 40, coverage="1")
        first_invoice = self.invoice_line(source, quantity=30)
        self.assertEqual(self.reason(first_invoice), "MATCHED")
        next_invoice = self.invoice_line(source, quantity=70)
        self.assertEqual(self.reason(next_invoice), "ACCEPTED_QUANTITY")
        self.assertFalse(procurement.MatchAllocation.objects.filter(decision_id=next_invoice.pk).exists())

        second = self.receipt(source, 60, coverage="2")
        self.assertEqual(self.reason(next_invoice), "MATCHED")
        self.assertEqual(dict(procurement.MatchAllocation.objects.filter(decision_id=next_invoice.pk).values_list(
            "receipt_line_id", "quantity",
        )), {first.pk: 10, second.pk: 60})
        witness = match_invoice(self.operator, next_invoice.invoice_id)
        self.assertEqual(match_invoice(self.operator, next_invoice.invoice_id), witness)
        self.assertEqual(procurement.MatchAllocation.objects.count(), 3)
        self.assertEqual(self.reason(self.invoice_line(source)), "ORDER_QUANTITY")

    def test_goods_two_partial_receipts_allocate_55_accepted_and_hold_56(self):
        source = self.purchase(kind="GOODS")
        first = self.receipt(source, 40, rejected=10, coverage="SYN-GOODS-PART-01")
        second = self.receipt(source, 15, rejected=5, coverage="SYN-GOODS-PART-02")
        self.assertEqual(
            (first.received, first.accepted, first.rejected,
             second.received, second.accepted, second.rejected),
            (50, 40, 10, 20, 15, 5),
        )

        over = self.invoice_line(source, quantity=56)
        self.assertEqual(self.reason(over), "ACCEPTED_QUANTITY")
        self.assertFalse(procurement.MatchAllocation.objects.exists())

        exact = self.invoice_line(source, quantity=55)
        matched = match_invoice(self.operator, exact.invoice_id)
        self.assertEqual([decision.reason for decision in matched], ["MATCHED"])
        self.assertEqual(match_invoice(self.operator, exact.invoice_id), matched)
        self.assertEqual(
            list(procurement.MatchAllocation.objects.order_by("quantity").values_list(
                "decision_id", "receipt_line_id", "quantity",
            )),
            [(exact.pk, second.pk, Decimal("15.0000")), (exact.pk, first.pk, Decimal("40.0000"))],
        )

    def test_direct_evidence_no_formal_order_or_quotation_with_item_holds(self):
        direct = self.purchase(route="DIRECT")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.purchase(route="DIRECT", document_reference=" \t ")
        with self.assertRaises(IntegrityError), transaction.atomic():
            procurement.ReceiptEvidence.objects.create(purchase=direct.purchase, document_reference=" \t ")
        self.receipt(direct, 10, rejected=20)
        self.assertFalse(procurement.PurchaseEvidence.objects.filter(route="FORMAL").exists())
        matching = self.invoice_line(direct, quantity=10)
        self.invoice_line(direct, invoice=matching.invoice, number=2, quantity=15)
        self.invoice_line(direct, invoice=matching.invoice, number=3, unit_price="12.5001")
        self.invoice_line(None, invoice=matching.invoice, number=4)
        self.invoice_line(direct, invoice=matching.invoice, number=5, unit="BOX")
        self.invoice_line(direct, invoice=matching.invoice, number=6, item_code="OTHER")
        results = match_invoice(self.operator, matching.invoice_id)
        self.assertEqual([result.reason for result in results], [
            "MATCHED", "ACCEPTED_QUANTITY", "PRICE_DIFFERENCE", "MISSING_PURCHASE", "WRONG_UNIT", "WRONG_ITEM",
        ])
        self.assertEqual(results[2].reason_label, "سعر الوحدة غير مطابق")
        self.assertEqual(procurement.MatchAllocation.objects.count(), 1)

    def test_purchase_scope_currency_and_operator_project_are_independent(self):
        source = self.purchase(project=self.other_project)
        self.receipt(source, 100)
        wrong_project = self.invoice_line(source)
        self.assertEqual(self.reason(wrong_project), "WRONG_SCOPE")
        different_vendor = Party.objects.create(code="PURCH-ALT", name="Other synthetic supplier", identity_kind="EXTERNAL")
        self.assertEqual(self.reason(self.invoice_line(self.purchase(supplier=different_vendor))), "WRONG_SCOPE")
        self.assertEqual(self.reason(self.invoice_line(self.purchase(currency="USD"))), "WRONG_CURRENCY")
        for actor in (self.other, self.viewer):
            with self.assertRaises(PermissionDenied):
                match_invoice(actor, wrong_project.invoice_id)
        ProjectAccess.objects.filter(user=self.operator, project=self.project).update(
            active=False, revoked_at=timezone.now(),
        )
        with self.assertRaises(PermissionDenied):
            match_invoice(self.operator, wrong_project.invoice_id)

    def test_canonical_identity_guards_across_routes(self):
        direct = self.purchase(route="DIRECT", identity="SYN-CANONICAL")
        self.receipt(direct, 100, coverage="SYN-COVERAGE")
        first = self.invoice_line(direct)
        self.assertEqual(self.reason(first), "MATCHED")

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.purchase(route="FORMAL", identity="SYN-CANONICAL")
        formal = self.purchase()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.receipt(formal, 100, coverage="SYN-COVERAGE")
        with self.assertRaises(IntegrityError), transaction.atomic():
            procurement.SupplierInvoice.objects.create(
                project=self.other_project, supplier=self.vendor, supplier_reference=first.invoice.supplier_reference,
                currency="EGP",
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            procurement.MatchAllocation.objects.update(quantity=2)

    def test_concurrent_invoices_do_not_double_consume(self):
        source = self.purchase()
        self.receipt(source, 100)
        invoice_lines = [self.invoice_line(source, quantity=70) for _ in range(2)]
        barrier = Barrier(2)

        def worker(line_id):
            try:
                local_line = procurement.InvoiceLine.objects.get(pk=line_id)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                return pid, self.reason(local_line)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, [line.pk for line in invoice_lines]))
        pids, outcomes = zip(*results)
        self.assertEqual(len(set(pids)), 2)
        self.assertCountEqual(outcomes, ["MATCHED", "ORDER_QUANTITY"])
        self.assertEqual(list(procurement.MatchAllocation.objects.values_list("quantity", flat=True)), [70])

    def test_posted_exact_reference_stays_within_project_scope(self):
        case = test_s2_acc_01_acceptance.AccountingDraftAcceptanceTests()
        case.setUp()
        case.post(case.review(case.submit(case.prepare())))
        self.initial_effects = self.effect_counts()
        source = self.purchase(supplier=case.vendor)
        self.receipt(source, 100)
        invoice = procurement.SupplierInvoice.objects.create(
            project=self.project, supplier=case.vendor, supplier_reference="SYNTHETIC-CONTROL-01", currency="EGP",
        )
        self.assertEqual(self.reason(self.invoice_line(source, invoice=invoice)), "ACCRUAL_OVERLAP")
        other_source = self.purchase(project=self.other_project, supplier=case.vendor)
        self.receipt(other_source, 100)
        # A second supplier reference cannot be cloned across projects in this
        # app. Evaluate the explicitly other-project scope after a source-only
        # copy in the protected accounting tables and only one purchasing invoice.
        second_post = case.prepare(payable_reference="PRJ-A-REF", lines=[
            line | {"payable_reference": "PRJ-A-REF"} if line["side"] == "CREDIT" else line
            for line in case.lines()
        ])
        case.post(case.review(case.submit(second_post)))
        self.initial_effects = self.effect_counts()
        other_invoice = procurement.SupplierInvoice.objects.create(
            project=self.other_project, supplier=case.vendor, supplier_reference="PRJ-A-REF", currency="EGP",
        )
        self.assertEqual(self.reason(self.invoice_line(other_source, invoice=other_invoice), self.other), "MATCHED")

    def test_linked_candidate_and_project_reservation_hold_without_guessing_supplier(self):
        case = test_s2_cst_acc_01_acceptance.SyntheticServiceAccrualTests()
        try:
            case.setUp()
            self.initial_effects = self.effect_counts()
            service = self.purchase(kind="SERVICE", route="DIRECT")
            self.receipt(service, 30)
            self.assertEqual(self.reason(self.invoice_line(service)), "ACCRUAL_OVERLAP")
            goods = self.purchase(route="DIRECT")
            self.receipt(goods, 30, service_effect_id=case.source.effect_id)
            self.assertEqual(self.reason(self.invoice_line(goods)), "ACCRUAL_OVERLAP")
            different_project = self.purchase(project=self.other_project)
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.receipt(different_project, 30, service_effect_id=case.source.effect_id)
        finally:
            case.doCleanups()

    def test_repeatable_read_is_refused_before_allocating(self):
        source = self.purchase()
        self.receipt(source, 100)
        line = self.invoice_line(source)
        with self.assertRaises(DatabaseError) as error, transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            match_invoice(self.operator, line.invoice_id)
        self.assertEqual(error.exception.__cause__.sqlstate, "25000")
        self.assertFalse(procurement.MatchDecision.objects.exists())

    def test_protected_role_can_match_in_scope_but_cannot_read_or_write_evidence_tables(self):
        source = self.purchase(route="DIRECT")
        self.receipt(source, 100)
        line = self.invoice_line(source)
        settings = connection.get_connection_params()
        username = f"purch_runtime_{uuid4().hex}"
        password = uuid4().hex
        grants = (Path(__file__).resolve().parents[1] / "ops/postgres/s2_purchasing_match_01_runtime_grants.sql")
        grant_sql = grants.read_text(encoding="utf-8").split("DO $purchasing_grants$", 1)[1].rsplit("COMMIT;", 1)[0]
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(username), sql.Literal(password),
            ))
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [username])
                cursor.execute("DO $purchasing_grants$" + grant_sql)
            with psycopg.connect(**(settings | {"user": username, "password": password}), autocommit=True) as runtime:
                with runtime.cursor() as cursor:
                    for statement in (
                        "SELECT * FROM public.purchasing_matchdecision",
                        "DELETE FROM public.purchasing_matchallocation",
                        "SELECT public.erp_lock_authorization()",
                    ):
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                            cursor.execute(statement)
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        cursor.execute("SELECT * FROM public.purch_match_invoice(%s,%s)", (line.invoice_id, self.other.pk))
                    cursor.execute("SELECT * FROM public.purch_match_invoice(%s,%s)", (line.invoice_id, self.operator.pk))
                    self.assertEqual(cursor.fetchone()[:3], (line.pk, "MATCHED", self.operator.pk))
        finally:
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(username)))
                cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(username)))

    def test_schema_reverses_and_reapplies_only_before_protected_evidence(self):
        initial = ("purchasing", "0001_initial")
        executor = MigrationExecutor(connection)
        full_schema = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([initial])
            MigrationExecutor(connection).migrate([("purchasing", None)])
        finally:
            MigrationExecutor(connection).migrate(full_schema)
        self.project.refresh_from_db()
        source = self.purchase()
        self.receipt(source, 100)
        line = self.invoice_line(source)
        self.assertEqual(self.reason(line), "MATCHED")
        with self.assertRaises(DatabaseError), transaction.atomic():
            MigrationExecutor(connection).migrate([initial])
        self.assertEqual(self.reason(line), "MATCHED")

"""Defensive PostgreSQL 18 acceptance for the synthetic recognition slice."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from apps.accounting import models as acc, services as accounting
from apps.costing import models as cst, services as costing
from tests import test_s2_acc_01_acceptance as accounting_fixture
from tests import test_s2_cst_01_acceptance as costing_fixture


class SyntheticServiceAccrualTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]
    employee = accounting_fixture.AccountingDraftAcceptanceTests.employee
    permission = staticmethod(accounting_fixture.AccountingDraftAcceptanceTests.permission)
    account = accounting_fixture.AccountingDraftAcceptanceTests.account
    center_for = accounting_fixture.AccountingDraftAcceptanceTests.center_for
    lines = accounting_fixture.AccountingDraftAcceptanceTests.lines
    parameters = accounting_fixture.AccountingDraftAcceptanceTests.parameters
    prepare = accounting_fixture.AccountingDraftAcceptanceTests.prepare
    submit = accounting_fixture.AccountingDraftAcceptanceTests.submit
    review = accounting_fixture.AccountingDraftAcceptanceTests.review
    setup_function = accounting_fixture.AccountingDraftAcceptanceTests.setup_function

    def setUp(self):
        accounting_fixture.AccountingDraftAcceptanceTests.setUp(self)
        scope_maker = self.employee("service-operator", "OPERATOR", "cost_prepare", "cost_view")
        scope_approver = self.employee(
            "service-approver", "MANAGER", "cost_scope", "cost_approve_prove", "cost_view",
        )
        scope = costing.create_scope(
            scope_approver, self.project.pk, reference="SYNTHETIC-ONE", agreement_revision="AGREEMENT-SAMPLE",
            unit="H", cap="3.0000",
        )
        day = accounting_fixture.DAY
        cst.AnalysisWindow.objects.create(project=self.project, starts_on=day, ends_on=date(2026, 12, 3))
        proof = costing_fixture.CostSourceAcceptanceTests.proof(self, net="1000.00", performance_date=day.isoformat())
        draft = costing.save_draft(scope_maker, self.project.pk, scope.pk, kind="PROOF", content=proof)
        draft = costing.submit(scope_maker, self.project.pk, draft.pk, expected_revision=draft.revision)
        costing.decide(scope_approver, self.project.pk, draft.pk, expected_revision=draft.revision, request_key=str(uuid4()))
        self.source = cst.ServiceAccrualCandidate.objects.get()
        self.service_actor = get_user_model().objects.create_user(
            username="service-audit-principal", is_active=False,
        )
        self.login = f"cst_acc_{uuid4().hex}"
        self.secret = uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(self.login), sql.Literal(self.secret),
            ))
            self.addCleanup(self.drop_login)
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public.acc_post_service_accrual(uuid,text,text) TO {}").format(
                sql.Identifier(self.login),
            ))
            cursor.execute("SELECT oid FROM pg_roles WHERE rolname = %s", [self.login])
            oid = cursor.fetchone()[0]
        self.sample = acc.ServiceAccrualSample.objects.create(
            candidate=self.source, company=self.company, project=self.project, supplier=self.vendor,
            work_node=self.node, expense=self.direct, payable=self.control, window=self.window,
            payable_reference="SYNTHETIC-CONTROL-01", login_name=self.login, login_oid=oid,
            service_actor=self.service_actor,
        )
        self.journal = self.review(self.submit(self.prepare(rule_version="S2-CST-ACC-01/v1")))
        self.version = self.journal.revisions.get()
        self.hashes = (self.source.source_fingerprint, self.version.fingerprint)

    def drop_login(self):
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION public.acc_post_service_accrual(uuid,text,text) FROM {}").format(
                sql.Identifier(self.login),
            ))
            cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(self.login)))

    def worker(self):
        return psycopg.connect(**(connection.get_connection_params() | {"user": self.login, "password": self.secret}))

    def bind(self, *, actor=None, journal=None, source_hash=None):
        actor = actor or self.approver
        journal = journal or self.journal
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.acc_bind_service_witness(%s, %s, %s, %s::integer, %s::integer)", [
                self.source.pk, source_hash or self.hashes[0], journal.pk, actor.pk, journal.revision,
            ])
            return cursor.fetchone()[0]

    def run_auto(self, worker, *, sample=None, hashes=None):
        with worker.cursor() as cursor:
            cursor.execute("SELECT public.acc_post_service_accrual(%s, %s, %s)",
                           (sample or self.sample.pk, *(hashes or self.hashes)))
            return cursor.fetchone()[0]

    def assert_no_accounting_effect(self):
        for model in (acc.LedgerPosting, acc.LedgerLine, acc.SupplierMovement,
                      acc.PostingReceipt, acc.ServiceAccrualClaim):
            self.assertFalse(model.objects.exists(), model)
        self.assertFalse(acc.JournalAudit.objects.filter(event="POSTED").exists())

    def ensure_bundle(self, receipt_id, *, publisher):
        receipt = acc.PostingReceipt.objects.get()
        self.assertEqual((receipt.pk, receipt.actor_id), (receipt_id, publisher.pk))
        claim = acc.ServiceAccrualClaim.objects.get()
        self.assertEqual((claim.sample_id, claim.posting_id), (self.sample.pk, receipt.posting_id))
        self.assertEqual(list(acc.LedgerLine.objects.order_by("position").values_list(
            "account_id", "currency", "side", "amount",
        )), [
            (self.direct.pk, "EGP", "DEBIT", 1000),
            (self.control.pk, "EGP", "CREDIT", 1000),
        ])
        movement = acc.SupplierMovement.objects.get()
        self.assertEqual((movement.supplier_id, movement.signed_amount), (self.vendor.pk, 1000))
        self.assertEqual(movement.ledger_line.amount, movement.signed_amount)
        self.assertEqual(acc.JournalAudit.objects.get(event="POSTED").actor_id, publisher.pk)
        self.assertEqual(acc.LedgerPosting.objects.count(), 1)

    def test_recognition_rollback_and_replay_with_historical_approval(self):
        self.assertEqual(self.bind(), self.version.pk)
        self.approver.is_active = False
        self.approver.save(update_fields=["is_active"])
        # Failure after all writes but before transaction commit leaves no bundle.
        with self.worker() as worker:
            self.run_auto(worker)
            worker.rollback()
        self.assert_no_accounting_effect()
        with self.worker() as worker:
            stable = self.run_auto(worker)
        with self.worker() as worker:
            self.assertEqual(self.run_auto(worker), stable)
            # Replay remains stable once committed, although a new post cannot start.
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                worker.execute("SELECT * FROM public.accounting_serviceaccrualclaim")
        self.ensure_bundle(stable, publisher=self.service_actor)
        with self.assertRaisesMessage(DatabaseError, "reservation prevents rollback"), transaction.atomic():
            MigrationExecutor(connection).migrate([("accounting", "0008_posting_scope_lock")])

    def test_cutoffs_before_and_after_service_accrual_remain_stable_on_replay(self):
        from apps.accounting.reporting import report_at_cutoff

        self.preparer.user_permissions.add(self.permission("acc_company"))
        self.assertEqual(self.bind(), self.version.pk)
        self.assert_no_accounting_effect()
        original = cst.CostEffect.objects.get()
        self.assertEqual(original.amount, Decimal("1000.00"))

        def snapshot():
            cutoff_id = self.setup_function("acc_create_cutoff", self.window.pk)
            return report_at_cutoff(self.preparer, cutoff_id)

        def read_evidence(report):
            return (
                report.posting_count, report.trial_balance, report.activity,
                report.reconciliation, report.total_debit, report.total_credit,
                frozenset(report.cutoff.posting_memberships.values_list("posting_id", flat=True)),
                frozenset(report.cutoff.payable_memberships.values_list("movement_id", flat=True)),
            )

        # A precedes accounting recognition, not the approved technical cost.
        before = snapshot()
        before_evidence = read_evidence(before)
        self.assertEqual(before_evidence, (
            0, (), (), (), Decimal("0.00"), Decimal("0.00"), frozenset(), frozenset(),
        ))

        with self.worker() as worker:
            first_backend = worker.info.backend_pid
            receipt_id = self.run_auto(worker)
        after = snapshot()
        after_evidence = read_evidence(after)
        self.assertNotEqual(after.cutoff.pk, before.cutoff.pk)
        self.assertEqual(after.posting_count, 1)
        self.assertEqual((after.total_debit, after.total_credit), (Decimal("1000.00"), Decimal("1000.00")))
        self.assertEqual({row.account_code: row.closing_balance for row in after.trial_balance}, {
            self.direct.code: Decimal("1000.00"),
            self.control.code: Decimal("-1000.00"),
        })
        self.assertTrue(after.matches)
        (supplier,) = after.reconciliation
        self.assertEqual(supplier.supplier_id, self.vendor.pk)
        self.assertEqual(supplier.payable_reference, self.sample.payable_reference)
        self.assertEqual((supplier.ledger.movement, supplier.subledger.movement),
                         (Decimal("1000.00"), Decimal("1000.00")))
        receipt = acc.PostingReceipt.objects.get(pk=receipt_id)
        self.assertEqual(after_evidence[-2], {receipt.posting_id})
        self.assertEqual(after_evidence[-1], {acc.SupplierMovement.objects.get().pk})

        with self.worker() as worker:
            self.assertNotEqual(worker.info.backend_pid, first_backend)
            self.assertEqual(self.run_auto(worker), receipt_id)
        self.ensure_bundle(receipt_id, publisher=self.service_actor)
        self.assertEqual(cst.CostEffect.objects.get(), original)
        self.assertEqual(cst.CostEffect.objects.get().amount, Decimal("1000.00"))
        self.assertEqual(cst.ServiceAccrualCandidate.objects.get(), self.source)
        self.assertEqual(read_evidence(report_at_cutoff(self.preparer, before.cutoff.pk)), before_evidence)
        self.assertEqual(read_evidence(report_at_cutoff(self.preparer, after.cutoff.pk)), after_evidence)

    def test_reject_missing_binding_wrong_hash_actor_scope_and_closed_period(self):
        with self.worker() as worker:
            with self.assertRaises(psycopg.errors.InvalidParameterValue), worker.transaction():
                self.run_auto(worker)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                self.run_auto(worker, sample=uuid4())
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.bind(actor=self.publisher)
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.bind(source_hash="1" * 64)
        alt = self.review(self.submit(self.prepare(rule_version="S2-CST-ACC-01/v1", lines=self.lines("999.00"))))
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.bind(journal=alt)
        self.bind()
        with self.worker() as worker:
            with self.assertRaises(psycopg.errors.InvalidParameterValue), worker.transaction():
                self.run_auto(worker, hashes=(self.hashes[0], "3" * 64))
            acc.ServiceAccrualSample.objects.filter(pk=self.sample.pk).update(active=False)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                self.run_auto(worker)
            acc.ServiceAccrualSample.objects.filter(pk=self.sample.pk).update(active=True)
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.acc_close_company_window(%s)", [self.window.pk])
            with self.assertRaises(psycopg.errors.InvalidParameterValue), worker.transaction():
                self.run_auto(worker)
        self.assert_no_accounting_effect()

    def test_unbound_manual_entries_in_reserved_project_fail_closed(self):
        self.bind()
        unbound = self.review(self.submit(self.prepare(rule_version="S2-CST-ACC-01/v1")))
        with self.assertRaises(ValidationError):
            accounting.post(self.publisher, unbound.pk, expected_revision=unbound.revision, request_key=uuid4())
        self.assert_no_accounting_effect()
        key = uuid4()
        receipt = accounting.post(self.publisher, self.journal.pk, expected_revision=self.journal.revision, request_key=key)
        self.assertEqual(accounting.post(
            self.publisher, self.journal.pk, expected_revision=self.journal.revision, request_key=key,
        ).pk, receipt.pk)
        with self.worker() as worker:
            self.assertEqual(self.run_auto(worker), receipt.pk)
        self.ensure_bundle(receipt.pk, publisher=self.publisher)

    def start_waiter(self, executor, run):
        ready = Event()
        backend = []

        def job():
            try:
                with self.worker() as worker:
                    backend.append(worker.info.backend_pid)
                    ready.set()
                    return run(worker)
            finally:
                ready.set()

        outcome = executor.submit(job)
        self.assertTrue(ready.wait(5))
        self.assertTrue(backend)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", [backend[0]])
                if cursor.fetchone()[0] > 0:
                    return outcome
            sleep(0.02)
        self.fail(f"Competing transaction did not block; completed={outcome.done()}")

    def test_other_project_ledger_is_unchanged_and_changing_supplier_cannot_escape_reservation(self):
        self.bind()
        other_preparer = self.employee("outside-service-maker", "OPERATOR", "acc_prepare", project=self.other_project)
        other_approver = self.employee("outside-service-review", "MANAGER", "acc_review", project=self.other_project)
        other_publisher = self.employee("outside-service-publish", "MANAGER", "acc_post", project=self.other_project)
        lines = self.lines()
        for line in lines:
            line["project_id"] = str(self.other_project.pk)
        lines[0]["center_id"] = str(self.other_center.pk)
        lines[0]["work_node_id"] = str(self.other_project.worknode_set.get(code="B-ITEM").pk)
        unrelated = self.review(self.submit(self.prepare(
            actor=other_preparer, project_id=self.other_project.pk, lines=lines,
        ), actor=other_preparer), actor=other_approver)
        accounting.post(other_publisher, unrelated.pk, expected_revision=unrelated.revision, request_key=uuid4())
        self.assertEqual(acc.LedgerPosting.objects.count(), 1)
        self.assertFalse(acc.ServiceAccrualClaim.objects.exists())

        other_vendor = type(self.vendor).objects.create(
            code="OTHER-SYNTH-SUPPLIER", name="Other synthetic supplier", identity_kind="EXTERNAL",
        )
        acc.SupplierEnrollment.objects.create(company=self.company, party=other_vendor)
        changed_lines = self.lines()
        changed_lines[1]["vendor_id"] = str(other_vendor.pk)
        unbound = self.review(self.submit(self.prepare(supplier_id=other_vendor.pk, lines=changed_lines)))
        with self.assertRaises(ValidationError):
            accounting.post(self.publisher, unbound.pk, expected_revision=unbound.revision, request_key=uuid4())
        self.assertEqual(acc.LedgerPosting.objects.count(), 1)
        self.assertFalse(acc.ServiceAccrualClaim.objects.exists())

    def test_service_revocation_wins_while_consumer_waits(self):
        self.bind()
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                acc.ServiceAccrualSample.objects.filter(pk=self.sample.pk).update(active=False)
                waiting = self.start_waiter(executor, self.run_auto)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                waiting.result(timeout=5)
        self.assert_no_accounting_effect()

    def test_committed_service_claim_survives_later_revocation(self):
        self.bind()
        with self.worker() as worker:
            receipt_id = self.run_auto(worker)
        acc.ServiceAccrualSample.objects.filter(pk=self.sample.pk).update(active=False)
        with self.worker() as worker:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                self.run_auto(worker)
        self.ensure_bundle(receipt_id, publisher=self.service_actor)

    def test_django_witness_entrypoint_and_service_role_cannot_attest_or_post_as_human(self):
        self.assertEqual(accounting.bind_service_witness(
            self.approver, self.journal.pk, expected_revision=self.journal.revision,
            candidate_id=self.source.pk, source_fingerprint=self.hashes[0],
        ), self.version.pk)
        with self.worker() as worker:
            for command, parameters in (
                ("SELECT public.acc_post(%s,%s::integer,%s::integer,%s)",
                 [self.journal.pk, self.publisher.pk, self.journal.revision, uuid4()]),
                ("SELECT public.acc_bind_service_witness(%s,%s,%s,%s::integer,%s::integer)",
                 [self.source.pk, self.hashes[0], self.journal.pk, self.approver.pk, self.journal.revision]),
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), worker.transaction():
                    worker.execute(command, parameters)
        self.assert_no_accounting_effect()

    def test_concurrent_manual_then_service_returns_one_receipt(self):
        self.bind()
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                manual = accounting.post(
                    self.publisher, self.journal.pk, expected_revision=self.journal.revision, request_key=uuid4(),
                )
                pending = self.start_waiter(executor, self.run_auto)
            self.assertEqual(pending.result(timeout=5), manual.pk)
        self.ensure_bundle(manual.pk, publisher=self.publisher)

    def test_concurrent_service_then_manual_raises_without_second_effect(self):
        self.bind()
        with self.worker() as worker, ThreadPoolExecutor(max_workers=1) as executor:
            receipt_id = self.run_auto(worker)
            ready = Event()
            backend = []

            def manual():
                params = connection.get_connection_params()
                with psycopg.connect(**params) as publisher:
                    backend.append(publisher.info.backend_pid)
                    ready.set()
                    publisher.execute("SELECT public.acc_post(%s, %s::integer, %s::integer, %s)",
                                      [self.journal.pk, self.publisher.pk, self.journal.revision, uuid4()])

            pending = executor.submit(manual)
            try:
                self.assertTrue(ready.wait(5))
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [worker.info.backend_pid, backend[0]])
                        if cursor.fetchone()[0]:
                            break
                    sleep(0.02)
                else:
                    self.fail("Manual transaction did not wait for service claim")
            finally:
                worker.commit()
            with self.assertRaises(psycopg.errors.SerializationFailure):
                pending.result(timeout=5)
        self.ensure_bundle(receipt_id, publisher=self.service_actor)

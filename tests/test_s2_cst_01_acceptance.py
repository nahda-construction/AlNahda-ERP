"""Synthetic PostgreSQL integration evidence for the approved service cost slice."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from importlib import import_module
from pathlib import Path
from queue import Queue
from decimal import Decimal
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from psycopg import sql
from psycopg.types.json import Jsonb

from apps.accounting.ledger_models import LedgerPosting
from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP
from apps.costing import models, services
from apps.projects.models import Project, WorkNode


APPROVAL_PERMISSIONS = (
    "cost_approve_prove",
    "cost_approve_settle",
    "cost_approve_allocate",
    "cost_approve_correct",
    "cost_approve_reverse",
    "cost_reject",
)
REFUSALS = (PermissionDenied, ValidationError, Http404, services.TransitionConflict)


class CostSourceAcceptanceTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        self.assertEqual(connection.pg_version // 10000, 18)
        self.project = Project.objects.get(code="DEMO-A")
        self.other_project = Project.objects.get(code="DEMO-B")
        self.operator = self.employee("operator", ProjectAccess.Role.OPERATOR, "cost_prepare")
        self.manager = self.employee("manager", ProjectAccess.Role.MANAGER, "cost_scope", *APPROVAL_PERMISSIONS)
        self.accountant = self.employee("accountant", ProjectAccess.Role.OPERATOR, "cost_period")
        self.scope = services.create_scope(
            self.manager, self.project.pk,
            reference="SERVICE-01", agreement_revision="AGREEMENT-2", unit="H", cap="3.0000",
        )
        self.window = self.make_window(self.project, date(2026, 11, 1), date(2026, 12, 1))

    def employee(self, name, role, *actions, project=None):
        actor = get_user_model().objects.create_user(username=name)
        employee_group, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
        actor.groups.add(employee_group)
        for action in ("cost_view", *actions):
            permission, _ = Permission.objects.get_or_create(
                codename=action, content_type=ContentType.objects.get_for_model(ProjectAccess),
                defaults={"name": action},
            )
            actor.user_permissions.add(permission)
        ProjectAccess.objects.create(
            user=actor, project=project or self.project, role=role,
            granted_by=actor, granted_at=timezone.now(),
        )
        return actor

    def make_window(self, project, starts_on, ends_on):
        return models.AnalysisWindow.objects.create(project=project, starts_on=starts_on, ends_on=ends_on)

    def proof(self, part="PART-A", start="0", end="3", net="300.00", **details):
        return {
            "part_reference": part,
            "begin": start,
            "end": end,
            "evidence_reference": "ACTUAL-PERFORMANCE",
            "evidence_revision": "1",
            "performance_date": "2026-11-20",
            "accepted": True,
            "non_stock": True,
            "net": net,
            "net_evidence_reference": "AGREED-PRICE",
            **details,
        }

    def invoice(self, source, net, line="INV-LINE-1", revision="1", **details):
        return {
            "part_id": str(source.pk),
            "invoice_line_reference": line,
            "invoice_revision": revision,
            "net": net,
            "coverage_evidence_reference": "ATTACHED-COVERAGE",
            **details,
        }

    def prepare(self, kind, content, *, scope=None, actor=None):
        draft = services.save_draft(
            actor or self.operator, self.project.pk, (scope or self.scope).pk, kind=kind, content=content,
        )
        return services.submit(actor or self.operator, self.project.pk, draft.pk, expected_revision=draft.revision)

    def decide(self, request, *, actor=None, key=None):
        return services.decide(
            actor or self.manager, self.project.pk, request.pk,
            expected_revision=request.revision, request_key=key or str(uuid4()),
        )

    def effect(self, request):
        return models.CostEffect.objects.get(request_id=request.pk)

    def approved(self, kind, content):
        return self.effect(self.decide(self.prepare(kind, content)))

    def refused(self, request):
        try:
            self.decide(request)
        except REFUSALS:
            pass
        self.assertFalse(models.CostEffect.objects.filter(request_id=request.pk).exists())

    def race(self, *operations):
        barrier = Barrier(len(operations), timeout=8)

        def run(operation):
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend_pid = cursor.fetchone()[0]
                barrier.wait()
                try:
                    return backend_pid, operation()
                except REFUSALS as exc:
                    return backend_pid, exc
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(operations)) as workers:
            results = [future.result(timeout=20) for future in [workers.submit(run, op) for op in operations]]
        self.assertEqual(len({pid for pid, _ in results}), len(operations))
        return [result for _, result in results]

    def correction(self, source, quantity="1"):
        return {"part_id": str(source.pk), "quantity": quantity, "correction_evidence_reference": "COR-01"}

    def reversal(self, source, movement):
        return {
            "part_id": str(source.pk),
            "movement_id": str(movement.pk),
            "reversal_evidence_reference": "REV-01",
        }

    def assert_no_effect(self, kind, data):
        before = models.CostEffect.objects.count()
        try:
            self.refused(self.prepare(kind, data))
        except REFUSALS:
            pass
        self.assertEqual(models.CostEffect.objects.count(), before)

    def test_d01_accepted_net_without_invoice_and_retries_do_not_create_extra_coverage(self):
        first_key = str(uuid4())
        first = self.prepare("PROOF", self.proof(end="1", net="100"))
        result = self.decide(first, key=first_key)
        original = self.effect(result)
        self.assertEqual(self.effect(self.decide(first, key=first_key)).pk, original.pk)
        self.assert_no_effect("PROOF", self.proof(end="1", net="100", evidence_revision="2"))
        self.assert_no_effect("PROOF", self.proof(part="OTHER-DOC", end="1", net="100"))
        self.assert_no_effect("PROOF", self.proof(part="UNACCEPTED", start="1", accepted=False))
        self.assert_no_effect("PROOF", self.proof(part="NO-NET-SUPPORT", start="1", net_evidence_reference=""))
        self.assert_no_effect("PROOF", self.proof(part="OVER-CAP", start="2", end="4"))
        self.approved("PROOF", self.proof(part="PART-B", start="1", net="200"))
        self.assertEqual(models.CostEffect.objects.count(), 2)

    def test_d01_contending_overlapping_parts_create_one_effect(self):
        one = self.prepare("PROOF", self.proof())
        two = self.prepare("PROOF", self.proof(part="PART-B", start="2"))
        self.race(lambda: self.decide(one), lambda: self.decide(two))
        self.assertEqual(models.CostEffect.objects.filter(request_id__in=[one.pk, two.pk]).count(), 1)

    def test_d02_settlement_tracks_latest_approved_net_and_idempotency(self):
        source = self.approved("PROOF", self.proof())
        settle = self.prepare("INVOICE", self.invoice(source, "305"))
        key = str(uuid4())
        result = self.decide(settle, key=key)
        positive = self.effect(result)
        self.assertEqual(positive.amount, Decimal("5.00"))
        self.assertEqual(self.effect(self.decide(settle, key=key)).pk, positive.pk)
        negative = self.approved("INVOICE", self.invoice(
            source, "302", revision="2", previous_invoice_id=str(positive.pk),
            negative_assignments={"unallocated": "3.00"},
            negative_evidence_reference="ATTACHED-NEGATIVE-ASSIGNMENT",
        ))
        self.assertEqual(negative.amount, Decimal("-3.00"))
        self.assert_no_effect("INVOICE", self.invoice(source, "302", revision="3", coverage_evidence_reference=""))
        self.assertEqual(models.CostEffect.objects.count(), 3)

    def test_d03_corrections_use_cumulative_rounding_and_latest_active_reversal(self):
        source = self.approved("PROOF", self.proof(net="100.00"))
        corrections = [self.approved("CORRECT", self.correction(source)) for _ in range(3)]
        self.assertEqual([m.amount for m in corrections], [Decimal("-33.33"), Decimal("-33.34"), Decimal("-33.33")])
        self.assert_no_effect("REVERSE", self.reversal(source, corrections[0]))
        pending = [self.prepare("REVERSE", self.reversal(source, corrections[-1])) for _ in range(2)]
        self.race(*(lambda req=req: self.decide(req) for req in pending))
        reversals = models.CostEffect.objects.filter(request_id__in=[req.pk for req in pending])
        self.assertEqual(reversals.count(), 1)
        self.assertEqual(reversals.get().amount, Decimal("33.33"))
        source.refresh_from_db()
        self.assertEqual(source.amount, Decimal("100.00"))

    def test_d06_two_invoice_siblings_race_and_corrected_full_coverage_is_not_resettled(self):
        source = self.approved("PROOF", self.proof())
        self.approved("CORRECT", self.correction(source))
        self.assert_no_effect("INVOICE", self.invoice(source, "305"))

        second_scope = services.create_scope(
            self.manager, self.project.pk,
            reference="SERVICE-02", agreement_revision="AGREEMENT-1", unit="H", cap="3",
        )
        second_source = self.effect(self.decide(self.prepare("PROOF", self.proof(), scope=second_scope)))
        candidates = [
            self.prepare("INVOICE", self.invoice(second_source, "305", line=f"INVOICE-{i}"), scope=second_scope)
            for i in range(2)
        ]
        self.race(*(lambda req=req: self.decide(req) for req in candidates))
        self.assertEqual(models.CostEffect.objects.filter(request_id__in=[req.pk for req in candidates]).count(), 1)
        correction = self.prepare("CORRECT", self.correction(second_source), scope=second_scope)
        self.refused(correction)

    def test_d10_quantity_and_money_precision_are_rejected_before_any_effect(self):
        for data in (
            self.proof(end="1.00001"),
            self.proof(net="1.001"),
            self.proof(net="NaN"),
            self.proof(net="1000000000000000000.00"),
        ):
            with self.subTest(data=data):
                self.assert_no_effect("PROOF", data)
        self.approved("PROOF", self.proof(net="999999999999999999.99"))

    def test_d04_allocation_moves_value_without_recognizing_new_cost(self):
        source = self.approved("PROOF", self.proof())
        parent = WorkNode.objects.get(project=self.project, code="A-SCOPE")
        first_node = WorkNode.objects.create(
            project=self.project, parent=parent, parent_type=WorkNode.NodeType.SCOPE,
            node_type=WorkNode.NodeType.ITEM, code="CST-1", name="Synthetic first leaf",
        )
        second_node = WorkNode.objects.create(
            project=self.project, parent=parent, parent_type=WorkNode.NodeType.SCOPE,
            node_type=WorkNode.NodeType.ITEM, code="CST-2", name="Synthetic second leaf",
        )

        def allocation(ref, node, amount="20.00"):
            return {
                "part_id": str(source.pk), "distribution_reference": ref,
                "amount": amount, "weights": {str(node.pk): "1"},
            }

        foreign_node = WorkNode.objects.get(project=self.other_project, code="B-ITEM")
        self.assert_no_effect("ALLOCATE", allocation("FORBIDDEN", foreign_node))
        old = self.approved("ALLOCATE", allocation("ASSIGN-1", first_node))
        handoff = self.approved("ALLOCATE", allocation("ASSIGN-2", second_node))
        self.assertEqual(old.amount, Decimal("0.00"))
        self.assertEqual(handoff.amount, Decimal("0.00"))
        self.assertEqual(dict(handoff.movements.values_list("destination_id", "amount")), {
            first_node.pk: Decimal("-20.00"), second_node.pk: Decimal("20.00"),
        })
        self.assertEqual(source.amount, Decimal("300.00"))

    def cut(self, window, *, only_close=False):
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.cst_cut_window(%s, %s, %s)", [window.pk, uuid4(), only_close])
        if not only_close:
            return models.ReportSnapshot.objects.get(window=window)

    def test_d05_cut_is_immutable_and_open_alternate_period_requires_authorization(self):
        first = self.prepare("PROOF", self.proof(end="1", net="100.00"))
        key = str(uuid4())
        earlier = self.effect(self.decide(first, key=key))
        candidate = models.ServiceAccrualCandidate.objects.get(effect_id=earlier.pk)
        snapshot = self.cut(self.window)
        self.assertEqual(list(snapshot.memberships.values_list("effect_id", flat=True)), [earlier.pk])
        self.assertEqual(self.effect(self.decide(first, key=key)).pk, earlier.pk)
        alternate = self.make_window(self.project, date(2026, 12, 1), date(2027, 1, 1))
        new_part = self.proof(part="PART-B", start="1", end="2", net="100")
        held = self.prepare("PROOF", new_part)
        self.refused(held)
        self.assertEqual(models.CostRequest.objects.get(pk=held.pk).status, "HELD")
        submitted = self.prepare("INVOICE", self.invoice(earlier, "103"))
        for review, previous_status, classification in (
            (held, "HELD", "LATE"),
            (submitted, "SUBMITTED", "SETTLEMENT"),
        ):
            with self.subTest(previous_status=previous_status):
                review.refresh_from_db()
                self.assertEqual(review.status, previous_status)
                reason = f"Accounting approved a later window for {previous_status}"
                services.authorize_alternate_period(
                    self.accountant, self.project.pk, review.pk,
                    expected_revision=review.revision, period_id=alternate.pk, reason=reason,
                )
                authorization_event = review.audit_events.get(event="PERIOD_AUTHORIZED")
                self.assertEqual(authorization_event.reason, reason)
                self.assertEqual(authorization_event.actor_id, self.accountant.pk)
                review.refresh_from_db()
                movement = self.effect(self.decide(review))
                self.assertEqual(movement.classification, classification)
                self.assertEqual(movement.window_id, alternate.pk)
                self.assertEqual(movement.performance_date, date(2026, 11, 20))
                self.assertFalse(models.ServiceAccrualCandidate.objects.filter(effect=movement).exists())
        self.assertEqual(list(snapshot.memberships.values_list("effect_id", flat=True)), [earlier.pk])
        self.assertEqual(list(models.ServiceAccrualCandidate.objects.all()), [candidate])

    def test_d07_zero_cash_correction_reverses_quantity_and_original_cent_vector_is_preserved(self):
        source = self.approved("PROOF", self.proof(net="0.02"))
        leaf = WorkNode.objects.create(
            project=self.project, parent=WorkNode.objects.get(project=self.project, code="A-SCOPE"),
            parent_type=WorkNode.NodeType.SCOPE, node_type=WorkNode.NodeType.ITEM,
            code="CST-SMALL", name="Synthetic small leaf",
        )
        self.approved("ALLOCATE", {
            "part_id": str(source.pk), "distribution_reference": "ONE-CENT",
            "amount": "0.01", "weights": {str(leaf.pk): "1"},
        })
        first, second, third = [self.approved("CORRECT", self.correction(source)) for _ in range(3)]
        self.assertEqual((first.amount, second.amount, third.amount), (Decimal("-0.01"), 0, Decimal("-0.01")))
        self.assertEqual(second.quantity, Decimal("-1"))
        self.assertEqual(
            set(first.movements.values_list("destination_id", flat=True)) |
            set(third.movements.values_list("destination_id", flat=True)),
            {None, leaf.pk},
        )
        reverse_third = self.approved("REVERSE", self.reversal(source, third))
        self.assertEqual(
            dict(reverse_third.movements.values_list("destination_id", "amount")),
            {key: -value for key, value in third.movements.values_list("destination_id", "amount")},
        )
        reverse_second = self.approved("REVERSE", self.reversal(source, second))
        self.assertEqual((reverse_second.amount, reverse_second.quantity), (0, Decimal("1")))

    def test_d07_audit_failure_cannot_leave_approval_effect_movements_or_receipt(self):
        draft = self.prepare("PROOF", self.proof())
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION pg_temp.qa_cost_audit_failure() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN RAISE EXCEPTION 'synthetic audit failure'; END $$;
                CREATE TRIGGER qa_cost_audit_failure BEFORE INSERT ON costing_costaudit
                FOR EACH ROW EXECUTE FUNCTION pg_temp.qa_cost_audit_failure();
            """)
        try:
            with self.assertRaises(DatabaseError):
                self.decide(draft)
            draft.refresh_from_db()
            self.assertEqual(draft.status, "SUBMITTED")
            self.assertFalse(models.CostEffect.objects.filter(request_id=draft.pk).exists())
            self.assertFalse(models.CostReceipt.objects.filter(request_id=draft.pk).exists())
            self.assertFalse(models.CostMovement.objects.exists())
            self.assertFalse(models.ServiceAccrualCandidate.objects.exists())
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER qa_cost_audit_failure ON costing_costaudit")

    def test_d08_half_open_dates_gaps_and_overlap_are_not_arbitrarily_assigned(self):
        self.approved("PROOF", self.proof(end="1", performance_date="2026-11-01"))
        self.assert_no_effect("PROOF", self.proof(part="END", start="1", performance_date="2026-12-01"))
        self.make_window(self.project, date(2026, 11, 15), date(2026, 12, 2))
        self.assert_no_effect("PROOF", self.proof(part="OVERLAP-WIN", start="1", performance_date="2026-11-20"))

    def test_d08_cut_and_approval_are_serialized_by_commit_in_both_orders(self):
        first = self.prepare("PROOF", self.proof(end="1"))
        other_window = self.make_window(self.other_project, date(2026, 11, 1), date(2026, 12, 1))
        entered = Event()
        release = Event()
        cut_pid = Queue()
        approval_pid = Queue()

        def approve_and_hold():
            with transaction.atomic():
                effect = self.effect(self.decide(first))
                entered.set()
                self.assertTrue(release.wait(8))
                return effect.pk

        def cut_after_approval():
            self.send_pid(cut_pid)
            self.assertTrue(entered.wait(8))
            return self.cut(self.window).pk

        with ThreadPoolExecutor(max_workers=2) as workers:
            approve = workers.submit(self.on_connection, approve_and_hold)
            self.assertTrue(entered.wait(8))
            cut = workers.submit(self.on_connection, cut_after_approval)
            try:
                self.wait_for_lock(cut_pid.get(timeout=8))
                self.assertFalse(models.ReportSnapshot.objects.filter(window=self.window).exists())
            finally:
                release.set()
            first_id = approve.result(timeout=12)
            snapshot_id = cut.result(timeout=12)

        self.assertEqual(list(models.ReportMembership.objects.filter(snapshot_id=snapshot_id)
                              .values_list("effect_id", flat=True)), [first_id])
        other_snapshot = self.cut(other_window)
        self.assertFalse(other_snapshot.memberships.exists())

        late_window = self.make_window(self.project, date(2026, 12, 1), date(2027, 1, 1))
        late = self.prepare("PROOF", self.proof(part="LATE", start="1", performance_date="2026-12-01"))
        entered.clear()
        release.clear()

        def cut_and_hold():
            with transaction.atomic():
                self.cut(late_window, only_close=True)
                entered.set()
                self.assertTrue(release.wait(8))

        def approve_after_cut():
            self.send_pid(approval_pid)
            return self.decide(late)

        with ThreadPoolExecutor(max_workers=2) as workers:
            cut = workers.submit(self.on_connection, cut_and_hold)
            self.assertTrue(entered.wait(8))
            approval = workers.submit(self.on_connection, approve_after_cut)
            try:
                self.wait_for_lock(approval_pid.get(timeout=8))
            finally:
                release.set()
            cut.result(timeout=12)
            held = approval.result(timeout=12)
        self.assertEqual(held.status, "HELD")
        self.assertFalse(models.CostEffect.objects.filter(request_id=late.pk).exists())

    def wait_for_lock(self, backend_pid):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [backend_pid])
                if cursor.fetchone() == ("Lock",):
                    return
            sleep(0.01)
        self.fail(f"PostgreSQL backend {backend_pid} did not reach a lock wait")

    def send_pid(self, queue):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            queue.put(cursor.fetchone()[0])

    def on_connection(self, fn, *args):
        connections.close_all()
        try:
            return fn(*args)
        finally:
            connections.close_all()

    def test_d09_replay_needs_current_permissions_and_owner_host_is_hidden(self):
        draft = self.prepare("PROOF", self.proof())
        key = str(uuid4())
        self.effect(self.decide(draft, key=key))
        self.manager.user_permissions.remove(Permission.objects.get(codename="cost_approve_prove"))
        with self.assertRaises(REFUSALS):
            self.decide(draft, key=key)
        url = reverse("costing:register", args=[self.project.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.operator)
        self.assertContains(client.get(url, HTTP_HOST="localhost"), 'dir="rtl"')
        self.assertEqual(client.get(url, HTTP_HOST="owner.localhost").status_code, 404)
        cross_project = reverse("costing:register", args=[self.other_project.pk])
        self.assertIn(client.get(cross_project, HTTP_HOST="localhost").status_code, (403, 404))
        update = reverse("costing:action", args=[self.project.pk, draft.pk])
        self.assertEqual(client.post(update, {}, HTTP_HOST="localhost").status_code, 403)
        patterns = import_module("apps.costing.urls").urlpatterns
        self.assertFalse(any("cut" in route.name for route in patterns))

    def test_d09_draft_author_cannot_approve_even_with_explicit_manager_permission(self):
        self.manager.user_permissions.add(Permission.objects.get(codename="cost_prepare"))
        ProjectAccess.objects.create(
            user=self.manager, project=self.project, role=ProjectAccess.Role.OPERATOR,
            granted_by=self.manager, granted_at=timezone.now(),
        )
        draft = self.prepare("PROOF", self.proof(), actor=self.manager)
        with self.assertRaises(REFUSALS):
            self.decide(draft)
        self.assertFalse(models.CostEffect.objects.filter(request_id=draft.pk).exists())

    def test_d02_conflicting_idempotency_key_and_unassignable_negative_do_not_move_value(self):
        source = self.approved("PROOF", self.proof())
        key = str(uuid4())
        first = self.prepare("INVOICE", self.invoice(source, "305"))
        positive = self.effect(self.decide(first, key=key))
        second = self.prepare("INVOICE", self.invoice(
            source, "302", revision="2", previous_invoice_id=str(positive.pk),
        ))
        with self.assertRaises(REFUSALS):
            self.decide(second, key=key)
        self.refused(second)
        self.assertEqual(list(models.CostEffect.objects.filter(original=source)
                              .values_list("pk", flat=True)), [positive.pk])
        self.assertEqual(dict(positive.movements.values_list("destination_id", "amount")), {
            None: Decimal("5.00"),
        })

    def test_d06_distinct_proven_parts_settle_independently_after_other_part_is_corrected(self):
        corrected = self.approved("PROOF", self.proof(end="1", net="100"))
        separate = self.approved("PROOF", self.proof(part="PART-B", start="1", net="200"))
        self.approved("CORRECT", self.correction(corrected))
        net_change = self.approved("INVOICE", self.invoice(separate, "207"))
        self.assertEqual((net_change.original_id, net_change.amount), (separate.pk, Decimal("7.00")))
        self.assertEqual(models.CostEffect.objects.filter(original=corrected).count(), 1)

    def test_d09_revoked_membership_wins_before_approval_after_lock_wait(self):
        draft = self.prepare("PROOF", self.proof())
        approval_pid = Queue()

        def try_approve():
            self.send_pid(approval_pid)
            try:
                return self.decide(draft)
            except REFUSALS as exc:
                return exc

        with ThreadPoolExecutor(max_workers=1) as workers:
            with transaction.atomic():
                membership = ProjectAccess.objects.select_for_update().get(
                    user=self.manager, project=self.project,
                )
                approval = workers.submit(self.on_connection, try_approve)
                self.wait_for_lock(approval_pid.get(timeout=8))
                membership.active = False
                membership.revoked_at = timezone.now()
                membership.save(update_fields=("active", "revoked_at"))
            self.assertIsInstance(approval.result(timeout=12), REFUSALS)
        self.assertFalse(models.CostEffect.objects.filter(request_id=draft.pk).exists())
        self.assertFalse(models.CostReceipt.objects.filter(request_id=draft.pk).exists())

    def test_d09_arabic_employee_web_submission_and_approval_are_same_workflow(self):
        create_url = reverse("costing:draft", args=[self.project.pk, self.scope.pk, "PROOF"])
        operator = Client(enforce_csrf_checks=True)
        operator.force_login(self.operator)
        self.assertContains(operator.get(create_url, HTTP_HOST="localhost"), "إثبات خدمة مقبولة")
        csrf = operator.cookies["csrftoken"].value
        denied = operator.post(create_url, self.proof(net="42.50"), HTTP_HOST="localhost")
        self.assertEqual(denied.status_code, 403)
        data = self.proof(net="42.50")
        data.update(accepted="on", non_stock="on")
        entered = operator.post(create_url, data, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(entered.status_code, 302)
        draft = models.CostRequest.objects.get(scope=self.scope)
        review_url = reverse("costing:request", args=[self.project.pk, draft.pk])
        action_url = reverse("costing:action", args=[self.project.pk, draft.pk])
        self.assertEqual(entered.url, review_url)
        submitted = operator.post(action_url, {
            "expected_revision": draft.revision, "operation": "SUBMIT",
        }, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(submitted.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, "SUBMITTED")
        self.assertEqual(operator.get(reverse("costing:draft_edit", args=[self.project.pk, draft.pk]),
                                      HTTP_HOST="localhost").status_code, 404)
        approver = Client(enforce_csrf_checks=True)
        approver.force_login(self.manager)
        self.assertContains(approver.get(review_url, HTTP_HOST="localhost"), "مقدمة للاعتماد")
        csrf = approver.cookies["csrftoken"].value
        key = str(uuid4())
        for _ in range(2):
            submitted = approver.post(action_url, {
                "expected_revision": draft.revision, "operation": "APPROVE", "request_key": key,
            }, HTTP_HOST="localhost", HTTP_X_CSRFTOKEN=csrf)
            self.assertEqual(submitted.status_code, 302)
        self.assertEqual(self.effect(draft).amount, Decimal("42.50"))
        self.assertEqual(models.CostReceipt.objects.filter(key=key).count(), 1)
        self.assertContains(approver.get(review_url, HTTP_HOST="localhost"), "الأثر المعتمد")

    def test_d10_exact_posting_avoids_double_rounding_just_below_a_half_cent(self):
        large_scope = services.create_scope(
            self.manager, self.project.pk, reference="SERVICE-CAPACITY",
            agreement_revision="AGREEMENT-1", unit="H", cap="9999999999999999.9999",
        )
        proof = self.prepare("PROOF", self.proof(
            end="9999999999999999.9999", net="499999999999999999.99",
        ), scope=large_scope)
        original = self.effect(self.decide(proof))
        req = self.prepare("CORRECT", self.correction(original, quantity="0.0001"), scope=large_scope)
        movement = self.effect(self.decide(req))
        self.assertEqual(movement.amount, Decimal("0.00"))
        self.assertEqual(movement.quantity, Decimal("-0.0001"))

    def test_d09_actual_runtime_grants_and_definer_post_reject_unqualified_writes(self):
        req = self.prepare("PROOF", self.proof(end="1", net="100"))
        two_cents = self.approved("PROOF", self.proof(part="PART-B", start="1", net="0.02"))
        parent = WorkNode.objects.get(project=self.project, code="A-SCOPE")
        left, right = WorkNode.objects.bulk_create([
            WorkNode(
                project=self.project, parent=parent, parent_type=WorkNode.NodeType.SCOPE,
                node_type=WorkNode.NodeType.ITEM, code=f"CST-GUARD-{key}", name="Synthetic guarded destination",
            )
            for key in ("A", "B")
        ])
        role_name = f"cst_qa_{uuid4().hex}"
        role = sql.Identifier(role_name)
        grant_path = Path(__file__).resolve().parents[1] / "ops/postgres/s2_cst_01_runtime_grants.sql"
        _, marker, policy = grant_path.read_text(encoding="utf-8").partition("DO $costing_grants$")
        self.assertTrue(marker)
        policy, marker, _ = policy.rpartition("COMMIT;")
        self.assertTrue(marker)
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            # The pre-existing S1 grants cover application reads. Only the S2
            # delta under test may grant access to costing tables or functions.
            cursor.execute(sql.SQL("""
                GRANT SELECT ON public.auth_user, public.auth_group, public.auth_permission,
                    public.auth_user_groups, public.auth_user_user_permissions,
                    public.auth_group_permissions, public.projects_project, public.projects_worknode,
                    public.access_control_projectaccess, public.django_content_type TO {}
            """).format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [role_name])
            cursor.execute("DO $costing_grants$" + policy)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            cursor.execute("SELECT current_user, session_user")
            runtime, owner = cursor.fetchone()
            self.assertEqual(runtime, role_name)
            self.assertNotEqual(runtime, owner)
            for model in (
                models.ServiceScope, models.CostEffect, models.CostMovement, models.CostReceipt,
                models.CostAudit, models.ReportMembership,
            ):
                table = sql.Identifier("public", model._meta.db_table)
                for statement in (
                    sql.SQL("INSERT INTO {} DEFAULT VALUES").format(table),
                    sql.SQL("UPDATE {} SET id = id").format(table),
                    sql.SQL("DELETE FROM {}").format(table),
                ):
                    with self.subTest(statement=statement):
                        with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                            cursor.execute(statement)
                        self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            for statement in (
                "SELECT effect_id FROM public.costing_serviceaccrualcandidate",
                "INSERT INTO public.costing_serviceaccrualcandidate DEFAULT VALUES",
                "UPDATE public.costing_serviceaccrualcandidate SET source_revision = 2",
                "DELETE FROM public.costing_serviceaccrualcandidate",
            ):
                with self.subTest(statement=statement):
                    with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                        cursor.execute(statement)
                    self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                cursor.execute("SELECT public.cst_cut_window(%s, %s, false)", [self.window.pk, uuid4()])
            self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            wrong = {
                "window": str(self.window.pk), "quantity": "1.0000", "amount": "101.00",
                "coverage_start": "0.0000", "coverage_end": "1.0000", "original": None,
                "performance_date": "2026-11-20", "snapshot": {},
                "movements": [{"destination": None, "amount": "101.00"}],
            }
            with self.assertRaises(DatabaseError) as guarded, transaction.atomic():
                cursor.execute(
                    "SELECT public.cst_post(%s, %s::integer, %s::integer, %s, %s::text, %s)",
                    [req.pk, self.manager.pk, req.revision, uuid4(), "a" * 64, Jsonb(wrong)],
                )
            self.assertEqual(guarded.exception.__cause__.sqlstate, "22023", guarded.exception.__cause__)
            self.assertFalse(models.CostEffect.objects.filter(request_id=req.pk).exists())
            self.assertFalse(models.CostReceipt.objects.filter(request_id=req.pk).exists())
            credible = wrong | {"amount": "100.00", "movements": [{"destination": None, "amount": "100.00"}]}
            self.assert_guarded_post(cursor, req, credible, revision=None)
            self.assertEqual(self.effect(self.decide(req)).amount, Decimal("100.00"))

            allocation = self.prepare("ALLOCATE", {
                "part_id": str(two_cents.pk), "distribution_reference": "FIXED-DESTINATION",
                "amount": "0.01", "weights": {str(left.pk): "1"},
            })
            claimed_allocation = {
                "window": str(self.window.pk), "quantity": "0.0000", "amount": "0.00",
                "original": str(two_cents.pk), "performance_date": "2026-11-20", "snapshot": {},
                "movements": [
                    {"destination": None, "amount": "-0.01"},
                    {"destination": str(right.pk), "amount": "0.01"},
                ],
            }
            self.assert_guarded_post(cursor, allocation, claimed_allocation, revision=allocation.revision)
            self.effect(self.decide(allocation))

            correction = self.prepare("CORRECT", self.correction(two_cents))
            credible_correction = services._effect_body(correction)
            legitimate_destination = credible_correction["movements"][0]["destination"]
            wrong_destination = str(left.pk) if legitimate_destination is None else None
            wrong_correction = credible_correction | {
                "movements": [{"destination": wrong_destination, "amount": "-0.01"}],
                "snapshot": {"historical_balances": {"unallocated": 2}},
            }
            self.assert_guarded_post(cursor, correction, wrong_correction, revision=correction.revision)
            self.assertEqual(self.effect(self.decide(correction)).amount, Decimal("-0.01"))
            transaction.set_rollback(True)

    def assert_guarded_post(self, cursor, req, claimed, *, revision):
        with self.assertRaises(DatabaseError) as guarded, transaction.atomic():
            cursor.execute(
                "SELECT public.cst_post(%s, %s::integer, %s::integer, %s, %s::text, %s)",
                [req.pk, self.manager.pk, revision, uuid4(), "f" * 64, Jsonb(claimed)],
            )
        self.assertEqual(guarded.exception.__cause__.sqlstate, "22023", guarded.exception.__cause__)
        self.assertFalse(models.CostEffect.objects.filter(request_id=req.pk).exists())
        self.assertFalse(models.CostReceipt.objects.filter(request_id=req.pk).exists())

    def test_d07_changing_the_historical_destination_after_reversal_blocks_further_corrections(self):
        source = self.approved("PROOF", self.proof(end="2", net="200.00"))
        other = self.approved("PROOF", self.proof(part="PART-B", start="2", net="100.00"))
        parent = WorkNode.objects.get(project=self.project, code="A-SCOPE")
        destination = WorkNode.objects.create(
            project=self.project, parent=parent, parent_type=WorkNode.NodeType.SCOPE,
            node_type=WorkNode.NodeType.ITEM, code="CST-NEW", name="Synthetic new destination",
        )
        initial = self.approved("CORRECT", self.correction(source))
        self.approved("REVERSE", self.reversal(source, initial))
        self.approved("ALLOCATE", {
            "part_id": str(other.pk), "distribution_reference": "UNRELATED",
            "amount": "100", "weights": {str(destination.pk): "1"},
        })
        again = self.approved("CORRECT", self.correction(source))
        self.approved("REVERSE", self.reversal(source, again))
        self.approved("ALLOCATE", {
            "part_id": str(source.pk), "distribution_reference": "CHANGED-ORIGINAL-DESTINATION",
            "amount": "200", "weights": {str(destination.pk): "1"},
        })
        self.assert_no_effect("CORRECT", self.correction(source))
        for name in ("historical_balances", "historical_value", "historical_quantity", "historical_allocation_id"):
            with self.subTest(name=name):
                self.assertEqual(initial.snapshot[name], again.snapshot[name])

    def test_d08_approval_rolled_back_while_snapshot_waits_is_not_in_report(self):
        draft = self.prepare("PROOF", self.proof())
        approval_open = Event()
        abort = Event()
        cut_pid = Queue()

        def approve_then_abort():
            with transaction.atomic():
                self.effect(self.decide(draft))
                approval_open.set()
                self.assertTrue(abort.wait(8))
                transaction.set_rollback(True)

        def cut_after_uncommitted_approval():
            self.send_pid(cut_pid)
            return self.cut(self.window).pk

        with ThreadPoolExecutor(max_workers=2) as workers:
            approval = workers.submit(self.on_connection, approve_then_abort)
            self.assertTrue(approval_open.wait(8))
            cut = workers.submit(self.on_connection, cut_after_uncommitted_approval)
            try:
                self.wait_for_lock(cut_pid.get(timeout=8))
            finally:
                abort.set()
            approval.result(timeout=12)
            snapshot = models.ReportSnapshot.objects.get(pk=cut.result(timeout=12))
        self.assertFalse(snapshot.memberships.exists())
        self.assertFalse(models.CostEffect.objects.filter(request_id=draft.pk).exists())
        self.assertFalse(models.CostReceipt.objects.filter(request_id=draft.pk).exists())
        draft.refresh_from_db()
        self.assertEqual(draft.status, "SUBMITTED")

    def test_d10_representative_32_destination_posting_and_exact_exhaustion(self):
        source = self.approved("PROOF", self.proof(end="2", net="0.32"))
        parent = WorkNode.objects.get(project=self.project, code="A-SCOPE")
        destinations = WorkNode.objects.bulk_create([
            WorkNode(
                project=self.project, parent=parent, parent_type=WorkNode.NodeType.SCOPE,
                node_type=WorkNode.NodeType.ITEM, code=f"CST-LOAD-{index}", name="Synthetic load destination",
            )
            for index in range(31)
        ])
        self.approved("ALLOCATE", {
            "part_id": str(source.pk), "distribution_reference": "EQUAL-32",
            "amount": "0.31", "weights": {str(destination.pk): "1" for destination in destinations},
        })
        first, second = [self.approved("CORRECT", self.correction(source)) for _ in range(2)]
        for correction in (first, second):
            self.assertEqual((correction.amount, correction.quantity), (Decimal("-0.16"), Decimal("-1")))
            self.assertEqual(correction.movements.count(), 16)
        expected = {None, *(destination.pk for destination in destinations)}
        actual = set((first.movements.all() | second.movements.all()).values_list("destination_id", flat=True))
        self.assertEqual(actual, expected)
        reversal = self.approved("REVERSE", self.reversal(source, second))
        self.assertEqual(reversal.movements.count(), 16)
        self.assertEqual((reversal.amount, reversal.quantity), (Decimal("0.16"), Decimal("1")))

    def test_d09_migration_rollback_refuses_to_delete_an_approved_effect(self):
        executor = MigrationExecutor(connection)
        full_schema = executor.loader.graph.leaf_nodes()
        executor.migrate([("costing", "0002_protected_writes")])
        try:
            proof = self.approved("PROOF", self.proof())
            with self.assertRaisesMessage(DatabaseError, "approved effects"):
                MigrationExecutor(connection).migrate([("costing", None)])
            self.assertTrue(models.CostEffect.objects.filter(pk=proof.pk).exists())
            self.assertTrue(models.CostReceipt.objects.filter(request_id=proof.request_id).exists())
            self.assertTrue(models.CostAudit.objects.filter(request_id=proof.request_id).exists())
        finally:
            # Restore dependent app migrations as well as the costing tables.
            MigrationExecutor(connection).migrate(full_schema)
        self.assertFalse(models.ServiceAccrualCandidate.objects.exists())

    def test_accrual_candidate_is_immutable_and_replay_preserves_source_identity(self):
        draft = self.prepare("PROOF", self.proof(net="1000.00"))
        key = str(uuid4())
        with self.assertRaisesMessage(RuntimeError, "synthetic interruption"):
            with transaction.atomic():
                pending = self.effect(self.decide(draft, key=key))
                self.assertTrue(models.ServiceAccrualCandidate.objects.filter(effect=pending).exists())
                raise RuntimeError("synthetic interruption")
        self.assertFalse(models.ServiceAccrualCandidate.objects.exists())
        source = self.effect(self.decide(draft, key=key))
        self.assertEqual(self.effect(self.decide(draft, key=key)).pk, source.pk)
        candidate = models.ServiceAccrualCandidate.objects.get()
        self.assertEqual((candidate.pk, candidate.source_revision), (source.pk, draft.revision))
        self.assertRegex(candidate.source_fingerprint, r"^[0-9a-f]{64}$")
        self.assertFalse(LedgerPosting.objects.exists())
        with self.assertRaisesMessage(DatabaseError, "Service accrual candidates are immutable"):
            with transaction.atomic():
                models.ServiceAccrualCandidate.objects.filter(pk=candidate.pk).update(source_revision=2)
        with self.assertRaisesMessage(DatabaseError, "protected candidates"), transaction.atomic():
            MigrationExecutor(connection).migrate([("costing", "0002_protected_writes")])
        self.assertEqual(models.ServiceAccrualCandidate.objects.get().source_fingerprint,
                         candidate.source_fingerprint)

    def test_d01_purchase_order_and_payment_cannot_be_recognized_as_service_proof(self):
        for kind in ("PURCHASE_ORDER", "PAYMENT"):
            with self.subTest(kind=kind), self.assertRaises(ValidationError):
                self.prepare(kind, self.proof())
        self.assertFalse(models.CostEffect.objects.exists())

    def test_d03_pending_invoice_bound_to_correction_blocks_reversal_until_explicit_decision(self):
        source = self.approved("PROOF", self.proof())
        reduced = self.approved("CORRECT", self.correction(source))
        invoice = self.prepare("INVOICE", self.invoice(source, "305", line="OVERLAPPING-SERIES"))
        held = self.decide(invoice)
        self.assertEqual(held.status, "HELD")
        self.assert_no_effect("REVERSE", self.reversal(source, reduced))
        cancelled = services.decide(
            self.manager, self.project.pk, invoice.pk, expected_revision=held.revision,
            request_key=str(uuid4()), decision="CANCEL", reason="Unresolved shared coverage",
        )
        self.assertEqual(cancelled.status, "CANCELLED")
        restored = self.approved("REVERSE", self.reversal(source, reduced))
        self.assertEqual((restored.quantity, restored.amount), (Decimal("1"), Decimal("100.00")))

    def test_d02_concurrent_same_invoice_identity_does_not_apply_the_difference_twice(self):
        source = self.approved("PROOF", self.proof())
        same_invoice = self.invoice(source, "305")
        first, second = [self.prepare("INVOICE", same_invoice) for _ in range(2)]
        self.race(lambda: self.decide(first), lambda: self.decide(second))
        self.assertEqual(
            list(models.CostEffect.objects.filter(request_id__in=(first.pk, second.pk))
                 .values_list("amount", flat=True)),
            [Decimal("5.00")],
        )

    def test_d03_half_cent_correction_reverses_zero_cash_and_then_original_cent(self):
        source = self.approved("PROOF", self.proof(end="2", net="0.01"))
        first, second = [self.approved("CORRECT", self.correction(source)) for _ in range(2)]
        self.assertEqual((first.amount, second.amount), (Decimal("-0.01"), Decimal("0.00")))
        return_second = self.approved("REVERSE", self.reversal(source, second))
        return_first = self.approved("REVERSE", self.reversal(source, first))
        self.assertEqual(
            [(movement.quantity, movement.amount) for movement in (return_second, return_first)],
            [(Decimal("1.0000"), Decimal("0.00")), (Decimal("1.0000"), Decimal("0.01"))],
        )
        self.assertEqual(list(return_first.movements.values_list("destination_id", "amount")), [
            (None, Decimal("0.01")),
        ])

    def test_d06_correction_does_not_release_proven_coverage_for_recognition(self):
        source = self.approved("PROOF", self.proof())
        self.approved("CORRECT", self.correction(source))
        held = self.decide(self.prepare("PROOF", self.proof(part="ATTEMPTED-REACCEPTANCE", end="1", net="100")))
        self.assertEqual(held.status, "HELD")
        self.assertFalse(models.CostEffect.objects.filter(request_id=held.pk).exists())

    def test_d07_attributed_invoice_change_that_exceeds_the_traced_increase_is_held(self):
        source = self.approved("PROOF", self.proof())
        increase = self.approved("INVOICE", self.invoice(source, "305"))
        amendment = self.prepare("INVOICE", self.invoice(
            source, "299", revision="2", previous_invoice_id=str(increase.pk),
            negative_assignments={"unallocated": "6.00"}, negative_evidence_reference="ATTACHED-ASSIGNMENT",
        ))
        held = self.decide(amendment)
        self.assertEqual(held.status, "HELD")
        self.assertEqual(list(increase.movements.values_list("destination_id", "amount")), [
            (None, Decimal("5.00")),
        ])
        self.assertFalse(models.CostEffect.objects.filter(request_id=held.pk).exists())

    def test_d09_cross_project_employee_cannot_submit_or_approve_using_leaked_identifiers(self):
        draft = self.prepare("PROOF", self.proof())
        outsider = self.employee(
            "restricted-peer", ProjectAccess.Role.MANAGER,
            "cost_prepare", "cost_approve_prove", project=self.other_project,
        )
        with self.assertRaises(REFUSALS):
            self.decide(draft, actor=outsider)
        with self.assertRaises(REFUSALS):
            services.submit(outsider, self.other_project.pk, draft.pk, expected_revision=draft.revision)
        self.assertFalse(models.CostEffect.objects.filter(request_id=draft.pk).exists())
        self.assertFalse(models.CostReceipt.objects.filter(request_id=draft.pk).exists())

    def test_d08_protected_correction_waits_for_cut_without_blocking_snapshot_membership(self):
        source = self.approved("PROOF", self.proof())
        correction = self.prepare("CORRECT", self.correction(source))
        body = services._effect_body(correction)
        correction_pid = Queue()

        def direct_post():
            self.send_pid(correction_pid)
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT public.cst_post(%s, %s::integer, %s::integer, %s, %s::text, %s)",
                        [correction.pk, self.manager.pk, correction.revision, uuid4(), "e" * 64, Jsonb(body)],
                    )
            except DatabaseError as exc:
                return exc.__cause__.sqlstate
            self.fail("Correction posted after a committed cut of its only eligible window")

        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT public.cst_lock_windows(%s)", [self.project.pk])
                approval = worker.submit(self.on_connection, direct_post)
                self.wait_for_lock(correction_pid.get(timeout=8))
                snapshot = self.cut(self.window)
                self.assertEqual(list(snapshot.memberships.values_list("effect_id", flat=True)), [source.pk])
            self.assertEqual(approval.result(timeout=12), "22023")
        self.assertFalse(models.CostEffect.objects.filter(request_id=correction.pk).exists())

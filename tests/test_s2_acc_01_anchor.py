"""Prove that native authorization writers and accounting share a PostgreSQL lock."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP, Action, projects_for
from apps.access_control.services import grant_project_access, revoke_project_access
from apps.projects.models import Party, Project


class AuthorizationAnchorTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        accounts = get_user_model().objects
        self.project = Project.objects.get(code="DEMO-A")
        self.company = Party.objects.get(identity_kind=Party.Kind.COMPANY)
        self.actor = accounts.create_user(username="acc-anchor-actor")
        self.operator = accounts.create_user(username="acc-anchor-revoker")
        self.staff = Group.objects.create(name=EMPLOYEE_GROUP)
        self.approvers = Group.objects.create(name="ACC_ANCHOR_TEST_APPROVERS")
        self.staff.user_set.add(self.actor, self.operator)
        project_access = ContentType.objects.get_for_model(ProjectAccess)
        self.operator.user_permissions.add(Permission.objects.get(
            content_type=project_access, codename="manage_project_access",
        ))
        # TransactionTestCase flushes permissions seeded by data migrations.
        self.review = self.synthetic_permission(project_access, Action.ACC_REVIEW)
        self.post = self.synthetic_permission(project_access, Action.ACC_POST)
        self.actor.user_permissions.add(self.synthetic_permission(project_access, Action.ACC_VIEW))
        self.membership = ProjectAccess.objects.create(
            user=self.actor, project=self.project, role=ProjectAccess.Role.MANAGER,
            granted_by=self.operator, granted_at=timezone.now(),
        )

    @staticmethod
    def synthetic_permission(content_type, action):
        permission, _ = Permission.objects.get_or_create(
            content_type=content_type, codename=action, defaults={"name": str(action)},
        )
        return permission

    @staticmethod
    def pid():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            return cursor.fetchone()[0]

    @staticmethod
    def lock_authorization():
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.erp_lock_authorization()")

    @staticmethod
    def run_independently(pid_queue, operation):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '12s'")
                pid_queue.put(AuthorizationAnchorTests.pid())
                return operation()
        finally:
            connections.close_all()

    def assert_waiting_on(self, waiter_pid, holder_pid):
        self.assertNotEqual(waiter_pid, holder_pid)
        deadline = monotonic() + 5
        with connection.cursor() as cursor:
            while monotonic() < deadline:
                cursor.execute("SELECT pg_blocking_pids(%s)", [waiter_pid])
                if holder_pid in cursor.fetchone()[0]:
                    return
                sleep(0.02)
        self.fail(f"backend {waiter_pid} did not wait for authorization holder {holder_pid}")

    def eligible(self, action):
        return projects_for(self.actor, action).filter(pk=self.project.pk).exists()

    def check_as_reader(self, action):
        self.lock_authorization()
        # Separate statement: under READ COMMITTED, observe state after the wait.
        return self.eligible(action)

    def assert_serialized_in_both_orders(self, action, change, reset, *, before=True):
        with ThreadPoolExecutor(max_workers=1) as writer:
            with transaction.atomic():
                holder_pid = self.pid()
                self.assertEqual(self.check_as_reader(action), before)
                pid_queue = Queue(maxsize=1)
                pending = writer.submit(self.run_independently, pid_queue, change)
                self.assert_waiting_on(pid_queue.get(timeout=5), holder_pid)
                self.assertEqual(self.eligible(action), before)
            pending.result(timeout=12)
            self.assertEqual(self.eligible(action), not before)

        reset()
        self.assertEqual(self.eligible(action), before)
        with ThreadPoolExecutor(max_workers=1) as reader:
            with transaction.atomic():
                holder_pid = self.pid()
                change()
                self.assertEqual(self.eligible(action), not before)
                pid_queue = Queue(maxsize=1)
                pending = reader.submit(
                    self.run_independently, pid_queue, lambda: self.check_as_reader(action),
                )
                self.assert_waiting_on(pid_queue.get(timeout=5), holder_pid)
            self.assertEqual(pending.result(timeout=12), not before)

    def test_direct_approver_revocation_waits_and_is_seen_in_reverse_order(self):
        self.actor.user_permissions.add(self.review)
        self.assert_serialized_in_both_orders(
            Action.ACC_REVIEW,
            lambda: self.actor.user_permissions.remove(self.review),
            lambda: self.actor.user_permissions.add(self.review),
        )

    def test_direct_publisher_grant_waits_and_is_seen_in_reverse_order(self):
        self.assert_serialized_in_both_orders(
            Action.ACC_POST,
            lambda: self.actor.user_permissions.add(self.post),
            lambda: self.actor.user_permissions.remove(self.post),
            before=False,
        )

    def test_group_publisher_revocation_waits_and_is_seen_in_reverse_order(self):
        self.actor.groups.add(self.approvers)
        self.approvers.permissions.add(self.post)
        self.assert_serialized_in_both_orders(
            Action.ACC_POST,
            lambda: self.approvers.permissions.remove(self.post),
            lambda: self.approvers.permissions.add(self.post),
        )

    def test_permission_group_membership_removal_serializes(self):
        self.actor.groups.add(self.approvers)
        self.approvers.permissions.add(self.post)
        self.assert_serialized_in_both_orders(
            Action.ACC_POST,
            lambda: self.actor.groups.remove(self.approvers),
            lambda: self.actor.groups.add(self.approvers),
        )

    def test_employee_role_removal_serializes(self):
        self.actor.user_permissions.add(self.review)
        self.assert_serialized_in_both_orders(
            Action.ACC_REVIEW,
            lambda: self.actor.groups.remove(self.staff),
            lambda: self.actor.groups.add(self.staff),
        )

    def test_employee_group_rename_serializes(self):
        self.actor.user_permissions.add(self.review)
        employee_group = Group.objects.filter(pk=self.staff.pk)
        self.assert_serialized_in_both_orders(
            Action.ACC_REVIEW,
            lambda: employee_group.update(name="ACC_ANCHOR_INACTIVE_EMPLOYEES"),
            lambda: employee_group.update(name=EMPLOYEE_GROUP),
        )

    def test_account_deactivation_serializes(self):
        self.actor.user_permissions.add(self.post)
        actor = get_user_model().objects.filter(pk=self.actor.pk)
        self.assert_serialized_in_both_orders(
            Action.ACC_POST,
            lambda: actor.update(is_active=False),
            lambda: actor.update(is_active=True),
        )

    def test_project_membership_revocation_serializes(self):
        self.actor.user_permissions.add(self.review)
        self.assert_serialized_in_both_orders(
            Action.ACC_REVIEW,
            lambda: revoke_project_access(actor=self.operator, membership_id=self.membership.pk),
            lambda: grant_project_access(
                actor=self.operator,
                user=self.actor,
                project=self.project,
                role=ProjectAccess.Role.MANAGER,
            ),
        )

    def test_protected_gate_waits_then_rechecks_the_database_permission(self):
        self.actor.groups.add(self.approvers)
        self.approvers.permissions.add(self.post)

        def acquire_protected_gate():
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT public.acc_authorize_preposting(%s, %s, %s, %s, %s)", [
                        self.actor.pk, self.company.pk, self.project.pk, Action.ACC_POST, ProjectAccess.Role.MANAGER,
                    ])
            except DatabaseError as exc:
                return getattr(exc.__cause__, "sqlstate", None)
            return "allowed"

        self.assertEqual(acquire_protected_gate(), "allowed")
        with ThreadPoolExecutor(max_workers=1) as reader:
            with transaction.atomic():
                holder_pid = self.pid()
                self.approvers.permissions.remove(self.post)
                pid_queue = Queue(maxsize=1)
                waiting = reader.submit(self.run_independently, pid_queue, acquire_protected_gate)
                self.assert_waiting_on(pid_queue.get(timeout=5), holder_pid)
            self.assertEqual(waiting.result(timeout=12), "42501")

    def test_rollback_leaves_the_waiting_reader_authorized(self):
        self.actor.user_permissions.add(self.review)
        with ThreadPoolExecutor(max_workers=1) as reader:
            with transaction.atomic():
                holder_pid = self.pid()
                self.actor.user_permissions.remove(self.review)
                pid_queue = Queue(maxsize=1)
                waiting = reader.submit(
                    self.run_independently, pid_queue, lambda: self.check_as_reader(Action.ACC_REVIEW),
                )
                self.assert_waiting_on(pid_queue.get(timeout=5), holder_pid)
                transaction.set_rollback(True)
            self.assertTrue(waiting.result(timeout=12))

    def test_legacy_advisory_lock_alone_is_not_the_shared_authorization_anchor(self):
        self.actor.user_permissions.add(self.review)
        with ThreadPoolExecutor(max_workers=1) as writer, transaction.atomic():
            holder_pid = self.pid()
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [20101, self.actor.pk])
            self.assertTrue(self.eligible(Action.ACC_REVIEW))
            pid_queue = Queue(maxsize=1)
            pending = writer.submit(
                self.run_independently,
                pid_queue,
                lambda: self.actor.user_permissions.remove(self.review),
            )
            self.assertNotEqual(pid_queue.get(timeout=5), holder_pid)
            pending.result(timeout=12)
            self.assertFalse(self.eligible(Action.ACC_REVIEW))

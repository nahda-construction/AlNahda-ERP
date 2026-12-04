"""Diagnostic evidence for the missing accounting publication authorization anchor."""

from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP, Action, projects_for
from apps.access_control.services import revoke_project_access
from apps.projects.models import Project


class AuthorizationAnchorDiagnosticTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        account = get_user_model()
        self.project = Project.objects.get(code="DEMO-A")
        self.actor = account.objects.create_user(username="acc-anchor-actor")
        self.operator = account.objects.create_user(username="acc-anchor-revoker")
        self.staff = Group.objects.create(name=EMPLOYEE_GROUP)
        self.approvers = Group.objects.create(name="ACC_ANCHOR_TEST_APPROVERS")
        self.staff.user_set.add(self.actor, self.operator)
        self.operator.user_permissions.add(self.permission("manage_project_access"))
        # TransactionTestCase flushes permission rows created by data migrations.
        project_access = ContentType.objects.get_for_model(ProjectAccess)
        self.review = self.synthetic_permission(project_access, Action.ACC_REVIEW)
        self.post = self.synthetic_permission(project_access, Action.ACC_POST)
        self.membership = ProjectAccess.objects.create(
            user=self.actor, project=self.project, role=ProjectAccess.Role.MANAGER,
            granted_by=self.operator, granted_at=timezone.now(),
        )

    @staticmethod
    def permission(codename):
        return Permission.objects.get(
            content_type__app_label="access_control",
            content_type__model="projectaccess", codename=codename,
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
    def run_writer(operation):
        try:
            pid = AuthorizationAnchorDiagnosticTests.pid()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1s'")
                    operation()
            except OperationalError as exc:
                if getattr(exc.__cause__, "sqlstate", None) != "55P03":
                    raise
                return pid, "blocked"
            return pid, "committed"
        finally:
            connections.close_all()

    def while_candidate_rows_are_locked(self, operation, *, action=None, lock_membership=True):
        """Lock both baseline candidates without adding a publication route."""
        with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
            reader_pid = self.pid()
            get_user_model().objects.select_for_update().get(pk=self.actor.pk)
            if lock_membership:
                ProjectAccess.objects.select_for_update().get(pk=self.membership.pk)
            if action is not None:
                self.assertTrue(projects_for(self.actor, action).filter(pk=self.project.pk).exists())
            writer_pid, outcome = worker.submit(self.run_writer, operation).result(timeout=10)
            self.assertNotEqual(writer_pid, reader_pid)
            if action is not None:
                self.assertFalse(projects_for(self.actor, action).filter(pk=self.project.pk).exists())
            return outcome

    def test_membership_and_active_account_wait_but_permission_revocations_bypass_both_locks(self):
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: revoke_project_access(actor=self.operator, membership_id=self.membership.pk)
            ),
            "blocked",
        )
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: get_user_model().objects.filter(pk=self.actor.pk).update(is_active=False)
            ),
            "blocked",
        )

        self.actor.user_permissions.add(self.review)
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: self.actor.user_permissions.remove(self.review), action=Action.ACC_REVIEW,
            ),
            "committed",
        )

        self.actor.groups.add(self.approvers)
        self.approvers.permissions.add(self.post)
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: self.approvers.permissions.remove(self.post), action=Action.ACC_POST,
            ),
            "committed",
        )

        self.approvers.permissions.add(self.post)
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: self.actor.groups.remove(self.approvers), action=Action.ACC_POST,
            ),
            "committed",
        )

        self.actor.user_permissions.add(self.review)
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: self.actor.groups.remove(self.staff), action=Action.ACC_REVIEW,
            ),
            "committed",
        )

    def test_account_row_alone_does_not_serialize_project_membership_revocation(self):
        self.actor.user_permissions.add(self.review)
        self.assertEqual(
            self.while_candidate_rows_are_locked(
                lambda: revoke_project_access(actor=self.operator, membership_id=self.membership.pk),
                action=Action.ACC_REVIEW, lock_membership=False,
            ),
            "committed",
        )

    def test_accounting_only_advisory_anchor_does_not_serialize_shared_permission_revoke(self):
        self.actor.user_permissions.add(self.review)
        with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
            reader_pid = self.pid()
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [20101, self.actor.pk])
            self.assertTrue(projects_for(self.actor, Action.ACC_REVIEW).filter(pk=self.project.pk).exists())
            writer_pid, outcome = worker.submit(
                self.run_writer, lambda: self.actor.user_permissions.remove(self.review),
            ).result(timeout=10)
            self.assertNotEqual(reader_pid, writer_pid)
            self.assertEqual(outcome, "committed")
            self.assertFalse(projects_for(self.actor, Action.ACC_REVIEW).filter(pk=self.project.pk).exists())

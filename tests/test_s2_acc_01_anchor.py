"""Diagnostic evidence for the missing accounting publication authorization anchor."""

from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP, has_internal_permission
from apps.access_control.services import revoke_project_access
from apps.projects.models import Project


class AuthorizationAnchorDiagnosticTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def setUp(self):
        account = get_user_model()
        project = Project.objects.get(code="DEMO-A")
        self.actor = account.objects.create_user(username="acc-anchor-actor")
        self.operator = account.objects.create_user(username="acc-anchor-revoker")
        self.staff = Group.objects.create(name=EMPLOYEE_GROUP)
        self.approvers = Group.objects.create(name="ACC_ANCHOR_TEST_APPROVERS")
        self.staff.user_set.add(self.actor, self.operator)
        self.operator.user_permissions.add(self.permission("manage_project_access"))
        self.grant = self.permission("view_internal_api_docs")
        self.membership = ProjectAccess.objects.create(
            user=self.actor, project=project, role=ProjectAccess.Role.MANAGER,
            granted_by=self.operator, granted_at=timezone.now(),
        )

    @staticmethod
    def permission(codename):
        return Permission.objects.get(
            content_type__app_label="access_control",
            content_type__model="projectaccess", codename=codename,
        )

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

    def while_candidate_rows_are_locked(self, operation):
        """Lock both baseline candidates without adding a publication route."""
        with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
            reader_pid = self.pid()
            get_user_model().objects.select_for_update().get(pk=self.actor.pk)
            ProjectAccess.objects.select_for_update().get(pk=self.membership.pk)
            writer_pid, outcome = worker.submit(self.run_writer, operation).result(timeout=10)
            self.assertNotEqual(writer_pid, reader_pid)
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

        self.actor.user_permissions.add(self.grant)
        self.assertTrue(has_internal_permission(self.actor, self.grant.codename))
        self.assertEqual(
            self.while_candidate_rows_are_locked(lambda: self.actor.user_permissions.remove(self.grant)),
            "committed",
        )
        self.assertFalse(has_internal_permission(self.actor, self.grant.codename))

        self.actor.groups.add(self.approvers)
        self.approvers.permissions.add(self.grant)
        self.assertTrue(has_internal_permission(self.actor, self.grant.codename))
        self.assertEqual(
            self.while_candidate_rows_are_locked(lambda: self.approvers.permissions.remove(self.grant)),
            "committed",
        )
        self.assertFalse(has_internal_permission(self.actor, self.grant.codename))

        self.approvers.permissions.add(self.grant)
        self.assertTrue(has_internal_permission(self.actor, self.grant.codename))
        self.assertEqual(
            self.while_candidate_rows_are_locked(lambda: self.actor.groups.remove(self.approvers)),
            "committed",
        )
        self.assertFalse(has_internal_permission(self.actor, self.grant.codename))

        self.actor.user_permissions.add(self.grant)
        self.assertTrue(has_internal_permission(self.actor, self.grant.codename))
        self.assertEqual(
            self.while_candidate_rows_are_locked(lambda: self.actor.groups.remove(self.staff)),
            "committed",
        )
        self.assertFalse(has_internal_permission(self.actor, self.grant.codename))

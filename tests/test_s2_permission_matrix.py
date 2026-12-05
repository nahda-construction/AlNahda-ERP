"""Synthetic acceptance for the staff permissions matrix on PostgreSQL 18."""

from concurrent.futures import ThreadPoolExecutor
from os import environ
from pathlib import Path
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from psycopg import sql

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client, LiveServerTestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.access_control import permission_matrix as matrix
from apps.access_control.models import ProjectAccess
from apps.access_control.policies import EMPLOYEE_GROUP
from apps.projects.models import Party, Project


REFUSALS = (PermissionDenied, ValidationError)
MANAGE = "perm_matrix_manage"


class MatrixFixture:
    fixtures = ["s1_03_demo"]

    def setUp(self):
        super().setUp()
        self.assertEqual(connection.pg_version // 10000, 18)
        self.project = Project.objects.get(code="DEMO-A")
        self.other_project = Project.objects.get(code="DEMO-B")
        self.employee_group, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
        self.manager = self.employee("matrix-manager", ProjectAccess.Role.MANAGER, MANAGE, "acc_review", "acc_view")
        self.accountant = self.employee("matrix-accountant", ProjectAccess.Role.OPERATOR, "acc_view", "acc_prepare")
        self.inherited = Group.objects.create(name="synthetic-accountants")
        self.inherited.permissions.add(self.permission("acc_view"))
        self.accountant.groups.add(self.inherited)

    def permission(self, code):
        return Permission.objects.get_or_create(codename=code, content_type=ContentType.objects.get_for_model(
            ProjectAccess), defaults={"name": code},
        )[0]

    def employee(self, username, role, *codes, project=None):
        actor = get_user_model().objects.create_user(username=username, password="synthetic-matrix-test")
        actor.groups.add(self.employee_group)
        actor.user_permissions.add(*(self.permission(code) for code in codes))
        ProjectAccess.objects.create(user=actor, project=project or self.project, role=role,
                                     granted_by=actor, granted_at=timezone.now())
        return actor

    def preview(self, operation, action="acc_view", subject=None):
        return matrix.preview(self.manager, subject_id=(subject or self.accountant).pk,
                              action=action, operation=operation, reason="سبب اختبار اصطناعي")

    def apply(self, planned):
        return matrix.apply(self.manager, planned["token"])


class PermissionMatrixTests(MatrixFixture, TransactionTestCase):
    def test_view_preview_revoke_direct_keeps_group_and_records_change(self):
        planned = self.preview("revoke")
        self.assertTrue(planned["before"]["direct"])
        self.assertFalse(planned["after"]["direct"])
        self.assertTrue(planned["after"]["effective"])
        self.assertIn(self.inherited.name, planned["after"]["groups"])
        self.assertTrue(self.accountant.user_permissions.filter(codename="acc_view").exists())
        self.apply(planned)
        self.assertFalse(self.accountant.user_permissions.filter(codename="acc_view").exists())
        self.assertTrue(self.accountant.has_perm("access_control.acc_view"))
        audit = matrix.PermissionMatrixAudit.objects.get()
        self.assertEqual((audit.actor_id, audit.subject_id, audit.action, audit.operation, audit.reason), (
            self.manager.pk, self.accountant.pk, "acc_view", "revoke", "سبب اختبار اصطناعي",
        ))
        self.assertTrue(audit.before["direct"])
        self.assertFalse(audit.after["direct"])

    def test_grant_is_explicit_and_financial_actions_are_not_inherited(self):
        self.accountant.user_permissions.remove(self.permission("acc_prepare"))
        self.apply(self.preview("grant", "acc_prepare"))
        self.assertTrue(self.accountant.user_permissions.filter(codename="acc_prepare").exists())
        self.assertFalse(self.accountant.user_permissions.filter(codename="acc_post").exists())
        with self.assertRaises(REFUSALS):
            self.preview("grant", "acc_post")
        with self.assertRaises(REFUSALS):
            self.preview("grant", "acc_prepare", self.manager)

    def test_preview_stales_on_scope_permission_or_manager_change(self):
        plan = self.preview("revoke")
        self.inherited.permissions.remove(self.permission("acc_view"))
        with self.assertRaises(REFUSALS):
            self.apply(plan)
        self.inherited.permissions.add(self.permission("acc_view"))
        plan = self.preview("revoke")
        ProjectAccess.objects.create(user=self.accountant, project=self.other_project, role=ProjectAccess.Role.VIEWER,
                                     granted_by=self.manager, granted_at=timezone.now())
        with self.assertRaises(REFUSALS):
            self.apply(plan)
        self.manager.user_permissions.remove(self.permission(MANAGE))
        with self.assertRaises(REFUSALS):
            self.apply(plan)
        self.assertTrue(self.accountant.user_permissions.filter(codename="acc_view").exists())
        self.assertFalse(matrix.PermissionMatrixAudit.objects.exists())

    def test_last_active_approver_and_dormant_posting_are_protected(self):
        self.manager.user_permissions.remove(self.permission("acc_review"))
        reviewer = self.employee("matrix-reviewer", ProjectAccess.Role.MANAGER, "acc_view", "acc_review")
        self.employee("matrix-ineligible-reviewer", ProjectAccess.Role.MANAGER, "acc_review")
        with self.assertRaisesMessage(ValidationError, "مدير اعتماد فعّال"):
            self.preview("revoke", "acc_review", reviewer)
        with self.assertRaisesMessage(ValidationError, "مدير اعتماد فعّال"):
            self.preview("revoke", "acc_view", reviewer)
        dormant = self.employee("matrix-dormant-poster", ProjectAccess.Role.MANAGER, "acc_post")
        with self.assertRaises(ValidationError):
            self.preview("grant", "acc_view", dormant)
        poster = self.employee("matrix-effective-poster", ProjectAccess.Role.MANAGER, "acc_view", "acc_post")
        with self.assertRaises(ValidationError):
            self.preview("grant", "acc_review", poster)
        self.assertFalse(matrix.PermissionMatrixAudit.objects.exists())

    def test_intervening_assignment_change_requires_a_fresh_preview(self):
        planned = self.preview("revoke")
        self.inherited.permissions.remove(self.permission("acc_view"))
        self.inherited.permissions.add(self.permission("acc_view"))
        with self.assertRaises(ValidationError):
            self.apply(planned)
        self.assertTrue(self.accountant.user_permissions.filter(codename="acc_view").exists())
        self.assertFalse(matrix.PermissionMatrixAudit.objects.exists())

    def test_two_saves_of_same_preview_write_one_audit_record(self):
        planned = self.preview("revoke")
        together = Barrier(2)

        def contender():
            try:
                together.wait(timeout=5)
                self.apply(planned)
                return "APPLIED"
            except ValidationError:
                return "STALE"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]
        self.assertCountEqual(results, ["APPLIED", "STALE"])
        self.assertEqual(matrix.PermissionMatrixAudit.objects.count(), 1)

    def test_partial_project_visibility_does_not_expose_company_permissions(self):
        self.accountant.user_permissions.add(self.permission("acc_company"))
        rows = matrix.matrix_for(self.manager)
        company = [row for row in rows if row["subject_id"] == self.accountant.pk and row["action"] == "acc_company"]
        self.assertFalse(any(row["direct"] or row["groups"] or row["company"] for row in company))
        with self.assertRaises(PermissionDenied):
            self.preview("revoke")

    def test_inactive_company_disables_accounting_and_blocks_changes(self):
        Party.objects.filter(identity_kind=Party.Kind.COMPANY).update(active=False)
        rows = matrix.matrix_for(self.manager)
        accounting_rows = [row for row in rows if row["action"].startswith("acc_")]
        self.assertTrue(accounting_rows)
        self.assertFalse(any(row["effective"] or row["editable"] for row in accounting_rows))
        with self.assertRaises(REFUSALS):
            self.preview("revoke")
        self.assertFalse(matrix.PermissionMatrixAudit.objects.exists())

    def test_restricted_runtime_only_executes_protected_commands(self):
        role_name = f"matrix_qa_{uuid4().hex}"
        role = sql.Identifier(role_name)
        path = Path(__file__).resolve().parents[1] / "apps/access_control/migrations/permission_matrix_runtime_grants.sql"
        _, marker, statement = path.read_text().partition("DO $permissions_matrix$")
        self.assertTrue(marker)
        statement, marker, _ = statement.rpartition("COMMIT;")
        self.assertTrue(marker)
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute("SELECT set_config('erp.runtime_role', %s, true)", [role_name])
            cursor.execute("DO $permissions_matrix$" + statement)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            rows = matrix.matrix_for(self.manager)
            self.assertTrue(any(row["subject_id"] == self.accountant.pk for row in rows))
            preview = self.preview("revoke")
            digest = signing.loads(preview["token"], salt=matrix.TOKEN_SALT)["digest"]
            with self.assertRaises(DatabaseError) as stale, transaction.atomic():
                cursor.execute("SELECT public.perm_matrix_apply(%s,%s,%s,%s,%s,%s)", [
                    self.manager.pk, self.accountant.pk, "acc_prepare", "revoke", "اختبار نطاق المعاينة", digest,
                ])
            self.assertEqual(stale.exception.__cause__.sqlstate, "40001")
            audit = self.apply(preview)
            self.assertEqual(audit.subject_id, self.accountant.pk)
            with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                cursor.execute("DELETE FROM public.auth_user_user_permissions WHERE false")
            self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            transaction.set_rollback(True)

    def test_unauthorized_http_and_employee_action_views(self):
        page = reverse("permission_matrix:index")
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.accountant)
        self.assertIn(client.get(page).status_code, (403, 404))
        client.force_login(self.manager)
        self.assertContains(client.get(page), "حسب الموظف")
        self.assertContains(client.get(page, {"by": "action"}), self.inherited.name)
        self.assertEqual(client.post(page, {"intent": "apply", "token": "not-a-token"}).status_code, 403)


@skipUnless(environ.get("ERP_MATRIX_CHROMIUM"), "Set ERP_MATRIX_CHROMIUM to the local Chromium executable")
class PermissionMatrixBrowserTests(MatrixFixture, LiveServerTestCase):
    def test_arabic_staff_preview_and_save(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=environ["ERP_MATRIX_CHROMIUM"], args=["--no-sandbox"])
            page = browser.new_page()
            page.goto(self.live_server_url + reverse("permission_matrix:index"))
            page.locator("#id_username").fill(self.manager.username)
            page.locator("#id_password").fill("synthetic-matrix-test")
            page.get_by_role("button", name="تسجيل الدخول").click()
            expect(page.locator("html")).to_have_attribute("dir", "rtl")
            page.get_by_role("link", name="حسب الإجراء").click()
            expect(page.get_by_role("link", name="حسب الإجراء")).to_have_attribute("aria-current", "page")
            page.locator("#id_subject").select_option(str(self.accountant.pk))
            page.locator("#id_action").select_option("acc_view")
            page.get_by_label("نوع التغيير").select_option("revoke")
            page.get_by_label("سبب التغيير").fill("توثيق سحب مباشر اصطناعي")
            page.get_by_role("button", name="معاينة التغيير").click()
            expect(page.get_by_role("heading", name="معاينة التغيير")).to_be_visible()
            expect(page.get_by_role("region", name="معاينة التغيير").get_by_text(
                self.inherited.name, exact=True,
            )).to_have_count(2)
            page.get_by_role("button", name="حفظ التغيير").click()
            expect(page.get_by_role("heading", name="معاينة التغيير")).to_have_count(0)
            browser.close()
        self.assertFalse(self.accountant.user_permissions.filter(codename="acc_view").exists())
        self.assertTrue(matrix.PermissionMatrixAudit.objects.filter(subject=self.accountant).exists())

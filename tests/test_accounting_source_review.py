from importlib import reload
import os
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.backends.postgresql.base import DatabaseWrapper
from django.test import Client, TransactionTestCase, override_settings
from django.urls import clear_url_caches
from psycopg import sql

from apps.accounting import models as acc
from apps.purchasing import models as purch
from apps.projects.models import Project
from tests import test_s2_purch_atomic_payable as base
from tests.accounting_source_review_fixture import install
from tests.accounting_source_review_preflight import require_commissioned


@skipUnless(os.environ.get("ERP_ACCOUNTING_SOURCE_REVIEW_TEST_DB"), "Dedicated accounting source-review lab only")
class SourceNavigationTests(TransactionTestCase):
    original = base.AtomicInvoicePayableTests
    approval_fixture = original.approval_fixture
    fixture, fixtures = original.fixture, original.fixtures
    employee = staticmethod(original.employee)
    effect_counts = staticmethod(original.effect_counts)
    invoice, invoice_line = original.invoice, original.invoice_line
    purchase, receipt, net = original.purchase, original.receipt, original.net
    approve, build = original.approve, original.build

    def setUp(self):
        self.original.setUp(self)

    def test_preflight_rejects_uncommissioned_identity_without_table_or_role_writes(self):
        scope = settings.ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE
        db = connection.settings_dict
        def witness():
            with connection.cursor() as cursor:
                cursor.execute("""SELECT to_regprocedure('public.synthetic_accounting_source_review(integer,uuid)'),
                    (SELECT count(*) FROM pg_catalog.pg_roles), (SELECT count(*) FROM django_migrations)""")
                return cursor.fetchone()
        before = witness()
        with self.assertRaises(ImproperlyConfigured):
            require_commissioned(db, (scope[0], scope[1] + 1, *scope[2:]))
        with self.assertRaises(ImproperlyConfigured):
            require_commissioned(db | {"NAME": "postgres"}, scope)
        self.assertEqual(witness(), before)

    def test_staff_register_list_and_exact_detail(self):
        from apps.accounting import urls as accounting_urls
        from config import urls as ordinary_urls

        viewer = self.operator
        viewer.user_permissions.add(self.case.permission("acc_view"), self.case.permission("acc_prepare"))
        self.viewer.user_permissions.add(self.case.permission("acc_view"))
        line, fingerprint, _ = self.build(enroll=False)
        self.assertTrue(self.approve(line, fingerprint)["approved"])
        approval = purch.SupplierInvoiceApproval.objects.get(invoice=line.invoice)
        client = Client(HTTP_HOST="staff-progress.localhost")
        client.force_login(viewer)
        outsider = Client(HTTP_HOST="staff-progress.localhost")
        outsider.force_login(self.viewer)
        register = "/employees/accounting/"
        listed = register + "approved-sources/"
        detail = listed + f"{approval.pk}/"
        url_gate = {"ALLOWED_HOSTS": ["staff-progress.localhost"]}

        def remount():
            reload(accounting_urls)
            reload(ordinary_urls)
            clear_url_caches()

        with override_settings(**url_gate):
            self.assertNotContains(client.get(register, secure=True), listed)
            self.assertEqual(client.get(listed, secure=True).status_code, 404)
        reader_name, password = "acct_nav_" + uuid4().hex[:10], uuid4().hex
        require_commissioned(connection.settings_dict, settings.ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE)
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(reader_name), sql.Literal(password)))
        alias = "synthetic_accounting_source_reader"
        reader = DatabaseWrapper(connection.settings_dict | {"USER": reader_name, "PASSWORD": password}, alias="default")

        def effects():
            return [list(m.objects.order_by("pk").values()) for m in
                    (purch.MatchAllocation, purch.MatchDecision, purch.SupplierInvoiceApproval,
                     acc.JournalDraft, acc.LedgerPosting, acc.SupplierMovement, acc.PostingReceipt)]

        try:
            with override_settings(ERP_ACCOUNTING_SOURCE_REVIEW_TEST_INSTALL=True,
                                   ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE=settings.ERP_ACCOUNTING_SOURCE_REVIEW_TEST_SCOPE):
                install(connection, reader=reader_name, project=self.project.pk)
            with reader.cursor() as cursor:
                cursor.execute("""SELECT has_table_privilege(session_user,'public.purchasing_supplierinvoiceapproval','SELECT'),
                    has_table_privilege(session_user,'public.accounting_ledgerposting','SELECT,INSERT'),
                    has_function_privilege(session_user,'public.purch_invoice_readiness(uuid,integer,text)','EXECUTE')""")
                self.assertEqual(cursor.fetchone(), (False, False, False))
            with override_settings(**url_gate, ERP_ACCOUNTING_SOURCE_REVIEW=True,
                                   ERP_ACCOUNTING_SOURCE_REVIEW_PROJECT=self.project.pk):
                remount()
                with patch("apps.accounting.source_review.connections", {alias: reader}):
                    snapshot = effects()
                    self.assertContains(client.get(register, secure=True), listed)
                    page = client.get(listed, secure=True)
                    self.assertContains(page, detail)
                    self.assertContains(page, 'تُعرض حتى 100 فاتورة فقط؛ القائمة ليست حصرًا كاملًا.')
                    self.assertEqual(page["Cache-Control"], "max-age=0, no-cache, no-store, must-revalidate, private")
                    page = client.get(detail, secure=True)
                    for text in (self.case.vendor.name, line.invoice.supplier_reference,
                                 approval.evidence.reference, "1000.00 EGP", "غير موثق"):
                        self.assertContains(page, text)
                    self.assertNotContains(page, "<form")
                    self.assertEqual(client.post(detail, secure=True).status_code, 405)
                    self.assertEqual(client.get(detail + "?amount=20", secure=True).status_code, 404)
                    self.assertNotContains(outsider.get(register, secure=True), listed)
                    self.assertEqual(outsider.get(listed, secure=True).status_code, 404)
                    self.assertEqual(outsider.get(detail, secure=True).status_code, 404)
                    self.assertEqual(effects(), snapshot)
                    self.project.status = Project.Status.ARCHIVED
                    self.project.save(update_fields=["status"])
                    self.assertNotContains(client.get(register, secure=True), listed)
                    self.assertEqual(client.get(listed, secure=True).status_code, 404)
                    self.assertEqual(client.get(detail, secure=True).status_code, 404)
                    self.project.status = Project.Status.ACTIVE
                    self.project.save(update_fields=["status"])
                    self.assertContains(client.get(listed, secure=True), detail)
                    self.net(line.invoice, amount="1000.00", revision=2)
                    self.assertEqual(client.get(detail, secure=True).status_code, 404)
                    self.assertNotContains(client.get(listed, secure=True), detail)
                    viewer.user_permissions.remove(self.case.permission("acc_prepare"))
                    self.assertEqual(client.get(listed, secure=True).status_code, 404)
                    self.assertEqual(effects(), snapshot)
        finally:
            remount()
            reader.close()
            with connection.cursor() as cursor:
                cursor.execute("DROP FUNCTION IF EXISTS public.synthetic_accounting_source_review(integer,uuid)")
                cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(reader_name)))

"""BANK-GL-CUT-01 fallback: bound the signed statement preview lifetime."""

from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.core import signing
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import include, path
from django.utils import timezone

from apps.access_control.policies import EMPLOYEE_GROUP
from apps.accounting.models import LedgerLine, LedgerPosting, SupplierMovement
from apps.statement_preview.fixtures import PROJECT


urlpatterns = [
    path("employees/statement-preview/", include("apps.statement_preview.urls")),
]


def loopback_server_address(execute, sql, params, many, context):
    # The native HTTPS acceptance exercises the real loopback connection.
    # Here only the server-address observation is independent of Docker routing.
    if "FROM pg_database d WHERE d.datname=current_database()" in sql:
        sql = sql.replace("host(inet_server_addr())", "'127.0.0.1'::text")
    return execute(sql, params, many, context)


@override_settings(
    ROOT_URLCONF=__name__,
    ERP_INTERNAL_HOSTS=("staff-progress.localhost",),
    ALLOWED_HOSTS=["staff-progress.localhost"],
    ERP_STAGING_STATEMENT_PREVIEW=True,
    ERP_STAGING_STATEMENT_PREVIEW_PROJECT=PROJECT,
)
class StatementPreviewExpiryTests(TestCase):
    def test_signed_preview_expires_while_the_same_employee_session_is_active(self):
        self.assertEqual(connection.pg_version // 10000, 18)
        accountant = get_user_model().objects.create_user(username="synthetic-statement-accountant")
        employees, _ = Group.objects.get_or_create(name=EMPLOYEE_GROUP)
        accountant.groups.add(employees)
        client = Client()
        client.force_login(accountant)
        session_key = client.cookies[settings.SESSION_COOKIE_NAME].value
        session = Session.objects.get(pk=session_key)
        self.assertGreater(session.expire_date, timezone.now())
        self.assertEqual(session.get_decoded()[SESSION_KEY], str(accountant.pk))
        with connection.cursor() as cursor:
            cursor.execute("SELECT oid FROM pg_database WHERE datname = current_database()")
            oid = cursor.fetchone()[0]
        db = settings.DATABASES["default"]
        salt = "erp.statement-preview.synthetic"
        manifest = {
            "name": db["NAME"], "role": db["USER"], "oid": oid,
            "accountant_id": accountant.pk, "project_id": str(PROJECT),
        }
        models = (LedgerPosting, LedgerLine, SupplierMovement)
        before = tuple(list(model.objects.order_by("pk").values()) for model in models)
        clock = SimpleNamespace(time=lambda: 1_800_000_000)
        url = "/employees/statement-preview/SYN-STMT-OK/"
        request = {"secure": True, "HTTP_HOST": "staff-progress.localhost", "REMOTE_ADDR": "127.0.0.1"}
        with patch.object(signing, "time", clock), connection.execute_wrapper(loopback_server_address):
            token = signing.dumps(manifest, key=settings.SECRET_KEY, salt=salt)
            with self.settings(ERP_STAGING_STATEMENT_PREVIEW_TOKEN=token,
                               ERP_STAGING_STATEMENT_PREVIEW_ACCOUNTANT=accountant.pk,
                               ERP_STAGING_STATEMENT_PREVIEW_OID=oid):
                clock.time = lambda: 1_800_003_599
                self.assertContains(client.get(url, **request), "1029.95")
                clock.time = lambda: 1_800_003_601
                expired = client.get(url, **request)
                self.assertEqual(expired.status_code, 404)
                self.assertIn("no-store", expired["Cache-Control"])
                self.assertEqual(expired.content.decode(), "هذه المعاينة غير متاحة.")
                self.assertTrue(expired.wsgi_request.user.is_authenticated)
                self.assertEqual(expired.wsgi_request.user.pk, accountant.pk)
                self.assertEqual(expired.wsgi_request.session.session_key, session_key)

        self.assertEqual(client.cookies[settings.SESSION_COOKIE_NAME].value, session_key)
        stored_session = Session.objects.get(pk=session_key)
        self.assertEqual(stored_session.session_data, session.session_data)
        self.assertEqual(stored_session.expire_date, session.expire_date)
        self.assertEqual(tuple(list(model.objects.order_by("pk").values()) for model in models), before)

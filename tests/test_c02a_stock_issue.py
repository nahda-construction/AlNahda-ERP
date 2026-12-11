from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class OrdinaryConfigurationTests(TestCase):
    def test_no_lab_route_or_store(self):
        base = f"/employees/projects/{uuid4()}/stock-issues/"
        for suffix in ("", "new/", f"{uuid4()}/"):
            with self.assertRaises(Resolver404):
                resolve(base + suffix)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT to_regclass('public.su_scope'), to_regclass('public.su_request'),
                       to_regproc('public.su_draft'), to_regproc('public.su_fence')
            """)
            self.assertEqual(cursor.fetchone(), (None,) * 4)

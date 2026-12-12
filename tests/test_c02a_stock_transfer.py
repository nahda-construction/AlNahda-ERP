from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class OrdinaryTransferIsolation(TestCase):
    def test_no_normal_or_owner_routes(self):
        root = f"/employees/projects/{uuid4()}/stock-transfers/"
        for profile in ("config.urls", "config.owner_urls"):
            for suffix in ("", "new/", f"{uuid4()}/"):
                with self.assertRaises(Resolver404):
                    resolve(root + suffix, urlconf=profile)

    def test_no_store_or_functions_installed_by_migrations(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('st')")
            self.assertEqual(cursor.fetchone(), (None,))

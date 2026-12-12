from uuid import uuid4

from django.test import SimpleTestCase, TestCase
from django.urls import resolve, Resolver404
from django.db import connection

from apps.purchasing.durable_invoice.invoice import amounts


class DisplayTests(SimpleTestCase):
    def test_exact_decimal_product(self):
        row = dict(line="a", price="0.0001", available="0.0001")
        self.assertEqual(amounts([row], [])["entered_total"], "0.00000001")

    def test_normal_urls_have_no_durable_endpoints(self):
        for suffix in ("invoice", "source"):
            with self.assertRaises(Resolver404):
                resolve(f"/employees/projects/{uuid4()}/evidence/{uuid4()}/{suffix}/", urlconf="config.urls")


class NoOrdinarySchema(TestCase):
    def test_no_install_from_migrations(self):
        with connection.cursor() as cur:
            cur.execute("SELECT to_regnamespace('d')")
            self.assertIsNone(cur.fetchone()[0])

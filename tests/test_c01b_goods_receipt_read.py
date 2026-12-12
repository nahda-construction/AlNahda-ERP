from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class OrdinaryProfileTests(TestCase):
    def test_no_ordinary_or_owner_routes(self):
        project, line, receipt = uuid4(), uuid4(), uuid4()
        base = f"/employees/preinvoice-goods/{project}/{line}/"
        for urls in ("config.urls", "config.owner_urls"):
            for path in ("/employees/preinvoice-goods/", base, base + f"receipt/{receipt}/1/example/"):
                with self.assertRaises(Resolver404):
                    resolve(path, urlconf=urls)

    def test_migrations_do_not_install_reader(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('gr')")
            self.assertEqual(cursor.fetchone(), (None,))

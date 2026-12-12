from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class FormalIsolationTests(TestCase):
    def test_no_ordinary_owner_or_reader_route(self):
        menu = "/employees/formal-orders/"
        root = menu + str(uuid4()) + "/"
        for profile in ("config.urls", "config.owner_urls", "config.c01b_goods_receipt_lab_urls"):
            for path in (menu, root, root+"submit/", root+"decision/", root+"inspect/"):
                with self.assertRaises(Resolver404):
                    resolve(path, urlconf=profile)

    def test_no_writer_from_migrations(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('fo'),to_regnamespace('gr')")
            self.assertEqual(cursor.fetchone(), (None, None))

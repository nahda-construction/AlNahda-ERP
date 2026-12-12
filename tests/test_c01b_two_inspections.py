from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class TwoInspectionIsolationTests(TestCase):
    def test_routes_exclusive_to_new_lab(self):
        menu = "/employees/two-inspections/"
        project = menu + str(uuid4()) + "/"
        detail = project + str(uuid4()) + "/"
        paths = [menu, project+"inspect/", detail]
        paths.extend(detail+"file/"+kind+"/"+64*"0"+"/" for kind in ("invoice", "receipt", "second"))
        for profile in ("config.urls", "config.owner_urls", "config.c01b_goods_receipt_lab_urls",
                        "config.c01b_formal_order_inspection_lab_urls", "config.c01b_formal_goods_invoice_lab_urls"):
            for path in paths:
                with self.subTest(profile=profile, path=path), self.assertRaises(Resolver404):
                    resolve(path, urlconf=profile)

    def test_no_default_lab_schema(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('ti')")
            self.assertEqual(cursor.fetchone(), (None,))

from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class DirectGoodsIsolationTests(TestCase):
    def test_routes_exclusive_to_direct_goods_profile(self):
        menu = "/employees/direct-goods/"
        project = menu + str(uuid4()) + "/"
        detail = project + str(uuid4()) + "/"
        paths = [menu, project+"record/", project+"inspect/", detail]
        paths.extend(detail+"file/"+kind+"/"+64*"0"+"/" for kind in ("invoice", "receipt", "purchase"))
        for profile in ("config.urls", "config.owner_urls", "config.c01b_goods_receipt_lab_urls",
                        "config.c01b_formal_order_inspection_lab_urls", "config.c01b_formal_goods_invoice_lab_urls",
                        "config.c01b_two_inspections_lab_urls"):
            for path in paths:
                with self.subTest(profile=profile, path=path), self.assertRaises(Resolver404):
                    resolve(path, urlconf=profile)

    def test_no_default_direct_schema(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('dg')")
            self.assertEqual(cursor.fetchone(), (None,))

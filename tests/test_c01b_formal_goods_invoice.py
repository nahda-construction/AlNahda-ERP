from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class GoodsInvoiceIsolation(TestCase):
    def test_no_default_or_other_lab_routes(self):
        menu = "/employees/formal-goods-invoices/"
        detail = f"{menu}{uuid4()}/{uuid4()}/"
        for urls in ("config.urls", "config.owner_urls", "config.c01b_goods_receipt_lab_urls",
                     "config.c01b_formal_order_inspection_lab_urls"):
            for url in (menu, detail, detail+"file/invoice/"+64*"0"+"/", detail+"file/receipt/"+64*"0"+"/"):
                with self.assertRaises(Resolver404):
                    resolve(url, urlconf=urls)

    def test_no_migration_installs_invoice_lab(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('gi')")
            self.assertEqual(cursor.fetchone(), (None,))

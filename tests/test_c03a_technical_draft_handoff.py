from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class IsolationTests(TestCase):
    def test_ordinary_routes_do_not_include_the_lab(self):
        base = "/employees/technical-drafts/"
        draft = f"{base}{uuid4()}/{uuid4()}/"
        for urls in ("config.urls", "config.owner_urls", "config.technical_history_urls"):
            for url in (base, draft, f"{draft}source/{uuid4()}/1/"):
                with self.assertRaises(Resolver404):
                    resolve(url, urlconf=urls)

    def test_no_normal_installation(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('td')")
            self.assertEqual(cursor.fetchone(), (None,))

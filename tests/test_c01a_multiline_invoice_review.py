from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.urls import Resolver404, resolve


class DefaultIsolation(TestCase):
    def test_no_ordinary_route_or_store(self):
        path = f"/employees/projects/{uuid4()}/service-review/{uuid4()}/"
        for urls in ("config.urls", "config.owner_urls"):
            for suffix in ("", "file/original/ticket/"):
                with self.assertRaises(Resolver404):
                    resolve(path + suffix, urlconf=urls)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT to_regclass('public.ml_scope'), to_regclass('public.ml_event'),
                              to_regclass('public.ml_file'), to_regproc('public.ml_review')""")
            self.assertEqual(cursor.fetchone(), (None,) * 4)

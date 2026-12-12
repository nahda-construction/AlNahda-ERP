"""Ordinary settings stay closed. The actual transaction proof runs in Chromium."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.http import Http404
from django.test import SimpleTestCase
from django.urls import Resolver404, resolve

from apps.purchasing.synthetic_staging_invoice.source import Asset


class OrdinaryBoundary(SimpleTestCase):
    def test_not_mounted_in_regular_application(self):
        with self.assertRaises(Resolver404):
            resolve(f"/employees/projects/{uuid4()}/invoice-review/{uuid4()}/", urlconf="config.urls")

    def test_another_private_slot_cannot_supply_the_document(self):
        from hashlib import sha256
        data = b"%PDF-1.7 synthetic"
        file = Asset(uuid4(), sha256(data).hexdigest(), "test")
        with TemporaryDirectory() as root, self.settings(ERP_PRIVATE_ROOT=root):
            first, second = str(uuid4()), str(uuid4())
            folder = Path(root)/first
            folder.mkdir()
            (folder/(str(file.id)+".pdf")).write_bytes(data)
            assert file.load({"nonce": first}) == data
            with self.assertRaises(Http404):
                file.load({"nonce": second})

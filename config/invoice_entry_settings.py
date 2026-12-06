"""Opt-in internal routes for the isolated invoice-entry test only."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_invoice_entry_[a-z0-9_]+", database["NAME"])
    and re.fullmatch(r"erp_entry_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Invoice entry requires the dedicated synthetic runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_INVOICE_ENTRY_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-invoice-entry",
        max_age=3600, fallback_keys=[],
    )
    ERP_INVOICE_ENTRY_PROJECT = UUID(scope["project"])
    ERP_INVOICE_ENTRY_DB_OID = int(scope["oid"])
    if (scope["database"], scope["role"], scope["port"]) != (database["NAME"], database["USER"], database["PORT"]):
        raise ValueError("Unexpected synthetic runtime scope.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the isolated browser test provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.invoice_entry_urls"
LOGIN_URL = "invoice_entry_login"
LOGIN_REDIRECT_URL = "invoice_entry_landing"

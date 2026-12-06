"""Opt-in settings for a dedicated synthetic invoice pilot database only."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

if not re.fullmatch(r"erp_invoice_pilot_[a-z0-9_]+", DATABASES["default"]["NAME"]):
    raise ImproperlyConfigured("The invoice pilot requires a dedicated synthetic database.")

if DATABASES["default"]["HOST"] != "127.0.0.1":
    raise ImproperlyConfigured("The invoice pilot requires a literal loopback PostgreSQL host.")

try:
    manifest = signing.loads(os.environ["ERP_INVOICE_PILOT_MANIFEST"], key=SECRET_KEY,
                             salt="erp.synthetic-invoice-provisioner", max_age=3600, fallback_keys=[])
    ERP_INVOICE_PILOT_PROJECT = UUID(manifest["project"])
    ERP_INVOICE_PILOT_INVOICE = UUID(manifest["invoice"])
    ERP_INVOICE_PILOT_DB_OID = int(manifest["db_oid"])
    if (
        manifest["database"] != DATABASES["default"]["NAME"]
        or manifest["user"] != DATABASES["default"]["USER"]
        or manifest["port"] != str(DATABASES["default"]["PORT"])
        or not re.fullmatch(r"erp_pilot_[a-f0-9]{10}", manifest["user"])
        or not manifest["enrolled"]
    ):
        raise ValueError("Invalid fixture scope")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Launch through the isolated synthetic fixture provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)

ROOT_URLCONF = "config.invoice_pilot_urls"

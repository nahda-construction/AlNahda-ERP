"""Opt-in settings for a dedicated synthetic invoice pilot database only."""
import os
import re
from uuid import UUID

from django.core.exceptions import ImproperlyConfigured

from .settings import *

if not re.fullmatch(r"erp_invoice_pilot_[a-z0-9_]+", DATABASES["default"]["NAME"]):
    raise ImproperlyConfigured("The invoice pilot requires a dedicated synthetic database.")

try:
    ERP_INVOICE_PILOT_PROJECT = UUID(os.environ["ERP_INVOICE_PILOT_PROJECT"])
    ERP_INVOICE_PILOT_INVOICE = UUID(os.environ["ERP_INVOICE_PILOT_INVOICE"])
except (KeyError, ValueError) as exc:
    raise ImproperlyConfigured("The invoice pilot requires server-selected fixture identifiers.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)

ROOT_URLCONF = "config.invoice_pilot_urls"

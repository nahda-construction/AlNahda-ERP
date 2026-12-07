"""Opt-in synthetic service evidence browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_service_receipt_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_receipt_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Service acceptance requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_SERVICE_ACCEPTANCE_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-service-acceptance",
        max_age=3600, fallback_keys=[],
    )
    ERP_SERVICE_ACCEPTANCE_PROJECT = UUID(scope["project"])
    ERP_SERVICE_ACCEPTANCE_OID = int(scope["oid"])
    ERP_SERVICE_ACCEPTANCE_ENTITLEMENT = int(scope["entitlement"])
    if ERP_SERVICE_ACCEPTANCE_ENTITLEMENT < 1 or (scope["database"], scope["role"], scope["port"]) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic service acceptance entitlement does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic service-evidence provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.service_acceptance_urls"
LOGIN_URL = "synthetic_service_acceptance_login"
LOGIN_REDIRECT_URL = "synthetic_service_acceptance"

"""Opt-in synthetic technical measurement browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_technical_measure_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_measure_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Technical measurement requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_TECHNICAL_MEASURE_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-technical-measure",
        max_age=3600, fallback_keys=[],
    )
    ERP_TECHNICAL_MEASURE_PROJECT = UUID(scope["project"])
    ERP_TECHNICAL_MEASURE_OID = int(scope["oid"])
    ERP_TECHNICAL_MEASURE_ENTITLEMENT = int(scope["entitlement"])
    if ERP_TECHNICAL_MEASURE_ENTITLEMENT < 1 or (scope["database"], scope["role"], scope["port"]) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic technical measurement assignment does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic technical-measure provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.technical_measure_urls"
LOGIN_URL = "synthetic_technical_measure_login"
LOGIN_REDIRECT_URL = "synthetic_technical_measure"

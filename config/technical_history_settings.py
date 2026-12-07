"""Opt-in synthetic technical history browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_technical_history_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_history_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Technical history requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_TECHNICAL_HISTORY_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-technical-history",
        max_age=3600, fallback_keys=[],
    )
    ERP_TECHNICAL_HISTORY_PROJECT = UUID(scope["project"])
    ERP_TECHNICAL_HISTORY_OID = int(scope["oid"])
    ERP_TECHNICAL_HISTORY_ENTITLEMENT = int(scope["entitlement"])
    if ERP_TECHNICAL_HISTORY_ENTITLEMENT < 1 or (scope["database"], scope["role"], scope["port"]) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic technical history assignment does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic technical-history provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.technical_history_urls"
LOGIN_URL = "synthetic_technical_history_login"
LOGIN_REDIRECT_URL = "synthetic_technical_history"

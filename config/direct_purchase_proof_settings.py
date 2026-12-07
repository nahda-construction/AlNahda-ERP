"""Opt-in synthetic direct purchase proof browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_direct_purchase_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_direct_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Direct purchase proof requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_DIRECT_PURCHASE_PROOF_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-direct-purchase-proof",
        max_age=3600, fallback_keys=[],
    )
    ERP_DIRECT_PURCHASE_PROOF_PROJECT = UUID(scope["project"])
    ERP_DIRECT_PURCHASE_PROOF_OID = int(scope["oid"])
    ERP_DIRECT_PURCHASE_PROOF_ENTITLEMENT = int(scope["entitlement"])
    if ERP_DIRECT_PURCHASE_PROOF_ENTITLEMENT < 1 or (scope["database"], scope["role"], scope["port"]) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic direct purchase proof entitlement does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic direct-purchase-proof provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.direct_purchase_proof_urls"
LOGIN_URL = "synthetic_direct_purchase_proof_login"
LOGIN_REDIRECT_URL = "synthetic_direct_purchase_proof"

"""Opt-in synthetic milestone reference browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_milestone_ref_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_milestone_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Milestone reference requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_MILESTONE_REFERENCE_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-milestone-reference",
        max_age=3600, fallback_keys=[],
    )
    ERP_MILESTONE_REFERENCE_PROJECT = UUID(scope["project"])
    ERP_MILESTONE_REFERENCE_OID = int(scope["oid"])
    ERP_MILESTONE_REFERENCE_ENTITLEMENT = int(scope["entitlement"])
    if ERP_MILESTONE_REFERENCE_ENTITLEMENT < 1 or (scope["database"], scope["role"], scope["port"]) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic milestone reference assignment does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic milestone-reference provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.milestone_reference_urls"
LOGIN_URL = "synthetic_milestone_reference_login"
LOGIN_REDIRECT_URL = "synthetic_milestone_reference"

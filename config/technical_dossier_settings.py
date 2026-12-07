"""Opt-in synthetic technical dossier browser, never included in normal settings."""
import os
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .settings import *

database = DATABASES["default"]
if not (
    re.fullmatch(r"erp_technical_dossier_[a-f0-9]{12}", database["NAME"])
    and re.fullmatch(r"erp_dossier_[a-f0-9]{10}", database["USER"])
    and database["HOST"] == "127.0.0.1"
):
    raise ImproperlyConfigured("Technical dossier requires a dedicated synthetic database and runtime.")
try:
    scope = signing.loads(
        os.environ["ERP_TECHNICAL_DOSSIER_SCOPE"], key=SECRET_KEY, salt="erp.synthetic-technical-dossier",
        max_age=3600, fallback_keys=[],
    )
    ERP_TECHNICAL_DOSSIER_PROJECT = UUID(scope["project"])
    ERP_TECHNICAL_DOSSIER_OID = int(scope["oid"])
    ERP_TECHNICAL_DOSSIER_QUANTITY = int(scope["quantity_assignment"])
    ERP_TECHNICAL_DOSSIER_MILESTONE = int(scope["milestone_assignment"])
    ERP_TECHNICAL_DOSSIER_EMPLOYEE = int(scope["employee"])
    if min(ERP_TECHNICAL_DOSSIER_QUANTITY,ERP_TECHNICAL_DOSSIER_MILESTONE,ERP_TECHNICAL_DOSSIER_EMPLOYEE) < 1 or (
        scope["database"],scope["role"],scope["port"],
    ) != (
        database["NAME"], database["USER"], database["PORT"],
    ):
        raise ValueError("Synthetic technical dossier assignment does not match this runtime.")
except (KeyError, ValueError, TypeError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use the local synthetic technical-dossier provisioner.") from exc

ERP_INTERNAL_HOSTS = ("localhost", "127.0.0.1")
ERP_OWNER_HOSTS = ()
ALLOWED_HOSTS = list(ERP_INTERNAL_HOSTS)
ROOT_URLCONF = "config.technical_dossier_urls"
LOGIN_URL = "synthetic_technical_dossier_login"
LOGIN_REDIRECT_URL = "synthetic_technical_dossier"

"""Explicit, local-only review profile for #115."""
import re

from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c01a_multiline_lab_urls"
_db = DATABASES["default"]
try:
    ML_SCOPE = signing.loads(os.environ["ML_COMMISSION"], key=SECRET_KEY, salt="ml-115",
                             max_age=3600, fallback_keys=[])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and _db["HOST"] == "127.0.0.1" and _db["USER"] == "ml_web"
        and re.fullmatch(r"erp_ml_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == ML_SCOPE["database"]
    ):
        raise ValueError
except (KeyError, ValueError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Isolated multiline fixture required") from exc

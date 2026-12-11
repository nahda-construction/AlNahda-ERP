"""Opt-in test process, never imported by normal settings."""
import re

from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c02a_su_lab_urls"
_db = DATABASES["default"]
try:
    SU_SCOPE = signing.loads(os.environ["SU_COMMISSION"], key=SECRET_KEY, salt="su-lab",
                             max_age=3600, fallback_keys=[])
    SU_WRITER_PASSWORD = os.environ["SU_WRITER_PASSWORD"]
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and _db["HOST"] == "127.0.0.1" and _db["USER"] == "su_review"
        and re.fullmatch(r"erp_su_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == SU_SCOPE["database"] and SU_WRITER_PASSWORD
    ):
        raise ValueError
except (KeyError, ValueError, signing.BadSignature) as exc:
    raise ImproperlyConfigured("Isolated SU lab required") from exc

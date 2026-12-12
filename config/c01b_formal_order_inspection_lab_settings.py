"""Local HTTPS only. No ordinary URLConf or reader settings import this profile."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from apps.purchasing.synthetic_formal_order_inspection.runtime import checked_connection
from .staging_settings import *

ROOT_URLCONF = "config.c01b_formal_order_inspection_lab_urls"
LOGIN_URL = "fo-login"
LOGIN_REDIRECT_URL = "fo-menu"
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware"),
                  "apps.purchasing.synthetic_formal_order_inspection.views.InspectionUpload")

_db = DATABASES["default"]
try:
    FO_SCOPE = signing.loads(os.environ["FO_COMMISSION"], key=SECRET_KEY, salt="fo-lab",
                             max_age=3600, fallback_keys=[])
    FO_APPROVE_PASSWORD = os.environ["FO_APPROVE_PASSWORD"]
    FO_INSPECT_PASSWORD = os.environ["FO_INSPECT_PASSWORD"]
    _actors = [FO_SCOPE[k] for k in ("proposer", "manager", "inspector", "accountant")]
    _ids = [FO_SCOPE[k] for k in ("project", "company", "supplier", "formal", "direct", "receipt", "nonce")]
    _lines = FO_SCOPE["comparison"]["lines"]
    _ids.extend(row[k] for row in _lines for k in ("node", "material", "line", "row"))
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == "fo_web" and re.fullmatch(r"erp_gr_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == FO_SCOPE["database"] and FO_APPROVE_PASSWORD and FO_INSPECT_PASSWORD
        and FO_SCOPE["roles"] == ["fo_web", "fo_approve", "fo_inspect", "gr_web"]
        and len(_lines) == 2 and all(str(UUID(v)) == v for v in _ids) and len(set(_ids)) == len(_ids)
        and len(set(_actors)) == 4 and all(type(v) is int and v > 0 for v in [*_actors, FO_SCOPE["oid"]])
        and all(re.fullmatch("[a-f0-9]{64}", FO_SCOPE[k]) for k in ("fingerprint", "pdf_digest", "amounts_digest"))
        and ERP_PRIVATE_ROOT
    ):
        raise ValueError
    for _role, _password in (("fo_web", _db["PASSWORD"]), ("fo_approve", FO_APPROVE_PASSWORD),
                             ("fo_inspect", FO_INSPECT_PASSWORD)):
        with checked_connection(_db, FO_SCOPE, _role, _password):
            pass
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated formal order lab required") from exc

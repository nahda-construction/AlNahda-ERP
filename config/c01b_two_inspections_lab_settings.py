"""Opt-in local HTTPS profile. The ordinary application never imports it."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from apps.purchasing.synthetic_two_inspections.runtime import verify
from .staging_settings import *

ROOT_URLCONF = "config.c01b_two_inspections_lab_urls"
LOGIN_URL = "ti-login"
LOGIN_REDIRECT_URL = "ti-menu"
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware"),
                  "apps.purchasing.synthetic_two_inspections.views.InspectionUpload")
_db = DATABASES["default"]
try:
    TI_SCOPE = signing.loads(os.environ["TI_COMMISSION"], key=SECRET_KEY, salt="ti-lab",
                             max_age=3600, fallback_keys=[])
    _source = TI_SCOPE["source"]
    _second = TI_SCOPE["second"]
    _actors = [_source[k] for k in ("inspector", "manager", "accountant", "proposer")]
    _digests = [TI_SCOPE["digest"], _second["digest"], _source["pdf_digest"]]
    _ids = [TI_SCOPE[k] for k in ("invoice", "nonce", "project")]
    _ids.extend(item["line"] for item in TI_SCOPE["original"])
    _ids.extend([_second["receipt"], _second["row"], _source["receipt"]])
    _ids.extend(line["row"] for line in _source["comparison"]["lines"])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == TI_SCOPE["role"] == "ti_web"
        and re.fullmatch(r"erp_gr_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == TI_SCOPE["database"]
        and all(TI_SCOPE[k] == _source[k] for k in ("database", "oid", "project", "accountant", "manager"))
        and len(set(_actors)) == 4 and all(type(v) is int and v > 0 for v in [*_actors, TI_SCOPE["oid"]])
        and _second["inspector"] == _source["inspector"] and _second["allowed"] == TI_SCOPE["accountant"]
        and _second["reference"].strip() and _second["reference"] != _source["receipt_ref"]
        and _second["coverage"].strip() and TI_SCOPE["number"].strip() and ERP_PRIVATE_ROOT
        and len(_ids) == len(set(_ids)) == 10 and all(str(UUID(v)) == v for v in _ids)
        and len(set(_digests)) == 3 and all(re.fullmatch(r"[a-f0-9]{64}", v) for v in _digests)
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn, _conn.cursor() as _cursor:
        verify(_cursor, TI_SCOPE)
except (KeyError, ValueError, TypeError, AttributeError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated two-inspection lab required") from exc

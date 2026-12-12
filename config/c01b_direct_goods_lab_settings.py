"""Opt-in local HTTPS profile. The ordinary application never imports it."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from apps.purchasing.synthetic_direct_goods_invoice.runtime import verify
from .staging_settings import *

ROOT_URLCONF = "config.c01b_direct_goods_lab_urls"
LOGIN_URL = "dg-login"
LOGIN_REDIRECT_URL = "dg-menu"
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware"),
                  "apps.purchasing.synthetic_direct_goods_invoice.views.DocumentUpload")
_db = DATABASES["default"]
try:
    DG_SCOPE = signing.loads(os.environ["DG_COMMISSION"], key=SECRET_KEY, salt="dg-lab",
                             max_age=3600, fallback_keys=[])
    _actors = [DG_SCOPE[k] for k in ("inspector", "manager", "accountant", "buyer")]
    _digests = [DG_SCOPE[k] for k in ("digest", "receipt_digest", "purchase_digest", "permit_digest")]
    _ids = [DG_SCOPE[k] for k in ("invoice", "nonce", "project", "supplier", "purchase", "receipt")]
    _ids.extend(item["line"] for item in DG_SCOPE["original"])
    _ids.extend(line[k] for line in DG_SCOPE["lines"] for k in ("line", "row", "material", "node"))
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == DG_SCOPE["role"] == "dg_web"
        and re.fullmatch(r"erp_dg_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == DG_SCOPE["database"]
        and len(set(_actors)) == 4 and all(type(v) is int and v > 0 for v in [*_actors, DG_SCOPE["oid"]])
        and all(DG_SCOPE[k].strip() for k in ("number", "receipt_ref", "purchase_ref", "permit_ref", "reason"))
        and DG_SCOPE["permit_ref"] != DG_SCOPE["reason"] and ERP_PRIVATE_ROOT
        and len(DG_SCOPE["lines"]) == len(DG_SCOPE["original"]) == 2
        and len(set(_ids)) == len(_ids) and all(str(UUID(v)) == v for v in _ids)
        and len(set(_digests)) == 4 and all(re.fullmatch(r"[a-f0-9]{64}", v) for v in _digests)
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn, _conn.cursor() as _cursor:
        verify(_cursor, DG_SCOPE)
except (KeyError, ValueError, TypeError, AttributeError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated direct goods lab required") from exc

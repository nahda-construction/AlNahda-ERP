"""Opt-in local HTTPS profile. The ordinary application never imports it."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from apps.purchasing.synthetic_formal_goods_invoice.runtime import verify
from .staging_settings import *

ROOT_URLCONF = "config.c01b_formal_goods_invoice_lab_urls"
LOGIN_URL = "gi-login"
LOGIN_REDIRECT_URL = "gi-menu"
_db = DATABASES["default"]
try:
    GI_SCOPE = signing.loads(os.environ["GI_COMMISSION"], key=SECRET_KEY, salt="gi-lab",
                             max_age=3600, fallback_keys=[])
    _source = GI_SCOPE["source"]
    _ids = [GI_SCOPE[k] for k in ("invoice", "nonce", "project")]
    _ids.extend(item["line"] for item in GI_SCOPE["original"])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == GI_SCOPE["role"] == "gi_web"
        and re.fullmatch(r"erp_gr_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == GI_SCOPE["database"]
        and all(GI_SCOPE[k] == _source[k] for k in ("database", "oid", "project", "accountant", "manager"))
        and GI_SCOPE["accountant"] != GI_SCOPE["manager"]
        and all(type(GI_SCOPE[k]) is int and GI_SCOPE[k] > 0 for k in ("oid", "accountant", "manager"))
        and len(_ids) == len(set(_ids)) == 5 and all(str(UUID(v)) == v for v in _ids)
        and GI_SCOPE["number"].strip() and re.fullmatch(r"[a-f0-9]{64}", GI_SCOPE["digest"])
        and GI_SCOPE["digest"] != _source["pdf_digest"]
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn, _conn.cursor() as _cursor:
        verify(_cursor, GI_SCOPE)
except (KeyError, ValueError, TypeError, AttributeError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated goods invoice lab required") from exc

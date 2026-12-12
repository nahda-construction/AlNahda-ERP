"""Opt-in local Staging only. Authenticate the connection before dispatch."""
import json
import os
import re
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connection
from django.http import HttpResponseNotFound

PREFIX = {"service": "service_receipt", "multi": "ml", "formal": "gr", "direct": "dg"}


def validate(cfg):
    try:
        db = cfg["DATABASES"]["default"]
        s = signing.loads(os.environ["ERP_C01_BINDING"], key=cfg["SECRET_KEY"], fallback_keys=[],
                          salt="c01.disposable.v1", max_age=3600)
        if not (
            os.environ.get("DJANGO_SETTINGS_MODULE") == "config.staging_settings"
            and cfg["ERP_INTERNAL_HOSTS"] == ("staff-progress.localhost",)
            and cfg["ERP_OWNER_HOSTS"] == ("owner-progress.localhost",)
            and cfg["ROOT_URLCONF"] == "config.urls"
            and db["HOST"] == "127.0.0.1" and int(db["PORT"]) == 5432
            and db["USER"] == s["role"] == "ci_web"
            and db["NAME"] == s["database"]
            and re.fullmatch("erp_"+PREFIX[s["profile"]]+"_[a-f0-9]{12}", db["NAME"])
            and int(s["oid"]) > 0 and cfg["ERP_PRIVATE_ROOT"]
            and all(str(UUID(s[k])) == s[k] for k in ("nonce", "project", "invoice", "original"))
        ):
            raise ValueError
        return s
    except (KeyError, TypeError, ValueError, AttributeError, signing.BadSignature):
        raise ImproperlyConfigured("Requires the isolated C01 commissioning.") from None


class Admission:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            s = validate({
                k: getattr(settings, k) for k in ("DATABASES", "SECRET_KEY", "ERP_INTERNAL_HOSTS",
                                                 "ERP_OWNER_HOSTS", "ROOT_URLCONF", "ERP_PRIVATE_ROOT")})
            with connection.cursor() as cur:
                cur.execute("SELECT ci.ready(%s::jsonb)", [json.dumps(s)])
                if cur.fetchone() != (True,):
                    return HttpResponseNotFound()
            request.ci_scope = s
        except (ImproperlyConfigured, DatabaseError):
            return HttpResponseNotFound()
        return self.get_response(request)

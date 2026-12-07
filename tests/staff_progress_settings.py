"""Never installed in ordinary ERP settings; local disposable staff-draft probe."""
import os
from pathlib import Path
import re

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

ROOT_URLCONF = "tests.staff_progress_urls"
ALLOWED_HOSTS = ["127.0.0.1"]
DEBUG = False
SECRET_KEY = os.environ.get("ERP_STAFF_DRAFT_TEST_KEY", "")
if len(SECRET_KEY)<48:
    raise ImproperlyConfigured("Use only the signed synthetic staff draft runner.")
try:
    fixture=signing.loads(os.environ["ERP_STAFF_DRAFT_SCOPE"],key=SECRET_KEY,
        salt="erp.staff-draft.synthetic",max_age=3600,fallback_keys=[])
    if not (re.fullmatch(r"erp_staff_draft_[a-f0-9]{12}",fixture["name"])
        and re.fullmatch(r"erp_stdraft_[a-f0-9]{10}",fixture["role"])
        and type(fixture["oid"]) is int and fixture["oid"]>0):
        raise ValueError
    STAFF_DRAFT_CONNECT={"host":"127.0.0.1","port":5432,"dbname":fixture["name"],"user":fixture["role"],
                         "password":os.environ["ERP_STAFF_DRAFT_PASSWORD"],"connect_timeout":3}
    STAFF_DRAFT_OID=fixture["oid"]
except (KeyError,TypeError,ValueError,signing.BadSignature) as exc:
    raise ImproperlyConfigured("Use only dedicated synthetic staff draft settings.") from exc
INSTALLED_APPS = []
MIDDLEWARE=["django.contrib.sessions.middleware.SessionMiddleware","django.middleware.csrf.CsrfViewMiddleware"]
SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME="synthetic_staff_progress"
SESSION_COOKIE_HTTPONLY=True
SESSION_COOKIE_SAMESITE="Strict"
TEMPLATES=[{"BACKEND":"django.template.backends.django.DjangoTemplates",
            "DIRS":[Path(__file__).with_name("staff_progress_templates")]}]
LANGUAGE_CODE="ar"
USE_TZ=True

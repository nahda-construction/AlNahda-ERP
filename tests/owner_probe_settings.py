"""Django settings only for the disposable synthetic owner report probe."""
import os
from pathlib import Path
import re

from django.core.exceptions import ImproperlyConfigured

ROOT_URLCONF = "tests.owner_probe_urls"
ALLOWED_HOSTS = ["127.0.0.1"]
DEBUG = False
SECRET_KEY = os.environ.get("ERP_OWNER_PROBE_KEY", "")
RAW_PATH = os.environ.get("ERP_OWNER_PROBE_FIXTURE", "")
if (len(SECRET_KEY) < 48 or re.fullmatch(r"/tmp/erp-owner-probe-synthetic-[a-f0-9]{12}/reader.sqlite3", RAW_PATH) is None
    or not Path(RAW_PATH).is_file() or Path(RAW_PATH).resolve() != Path(RAW_PATH)):
    raise ImproperlyConfigured("Use only the local signed synthetic owner report probe.")
OWNER_PROBE_FIXTURE = RAW_PATH
INSTALLED_APPS = []
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.csrf.CsrfViewMiddleware"]
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "synthetic_owner_probe"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates",
              "DIRS": [Path(__file__).with_name("owner_probe_templates")]}]
LANGUAGE_CODE = "ar"
USE_TZ = True

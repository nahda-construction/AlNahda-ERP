"""Reuse only the attested temporary loopback database and browser settings."""
import os
from pathlib import Path

if os.environ.get("CLAIMS_LAB") != "1":
    raise RuntimeError("Run tests/run_c07_02.sh")

from tests.c03_03.settings import *  # noqa: E402,F403

INSTALLED_APPS = [*INSTALLED_APPS, "apps.projects", "apps.access_control", "apps.contracts"]
TIME_ZONE = "UTC"
USE_TZ = True
ROOT_URLCONF = "tests.c07_02.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent])]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

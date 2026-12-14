"""Only the attested disposable PG18 cluster, never product settings."""
import os
from pathlib import Path

if os.environ.get("CORRECTION_LAB") != "1":
    raise RuntimeError("Use tests/run_c05_03.sh")

from tests.c03_03.settings import *  # noqa: E402,F403
from config.settings import INSTALLED_APPS, DEFAULT_AUTO_FIELD

ROOT_URLCONF = "tests.c05_03.web"
TEMPLATES = [dict(TEMPLATES[0], APP_DIRS=True, DIRS=[Path(__file__).resolve().parent])]
TIME_ZONE = "Africa/Cairo"
USE_TZ = True

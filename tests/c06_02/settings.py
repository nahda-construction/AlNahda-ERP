"""Only the attested disposable PG18 cluster, never product settings."""
import os
from pathlib import Path

if os.environ.get("EXPENSE_CONTROL_LAB") != "1":
    raise RuntimeError("Use tests/run_c06_02.sh")

from tests.c03_03.settings import *  # noqa: E402,F403

ROOT_URLCONF = "tests.c06_02.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent])]
TIME_ZONE = "UTC"
USE_TZ = True

"""Reuse the attested #221 loopback cluster and its identity/session setup only."""
import os
from pathlib import Path

if os.environ.get("APPROVAL_LAB") != "1":
    raise RuntimeError("Use the disposable C03-04 runner")

from tests.c03_03.settings import *  # noqa: F403,E402

ROOT_URLCONF = "tests.c03_04.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent, *TEMPLATES[0]["DIRS"]])]

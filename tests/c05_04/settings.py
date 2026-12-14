import os
from pathlib import Path

if os.environ.get("DASH_LAB") != "1":
    raise RuntimeError("Disposable dashboard only")
from tests.c07_03.settings import *  # noqa: F403,E402

ROOT_URLCONF = "tests.c05_04.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent])]  # noqa: F405

from pathlib import Path
import os

if os.environ.get("FIN9_LAB") != "1":
    raise RuntimeError("Use the disposable runner")
from tests.c07_02.settings import *  # noqa: F403,E402

ROOT_URLCONF = "tests.c07_03.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent])]  # noqa: F405

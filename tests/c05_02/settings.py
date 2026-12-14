from pathlib import Path
from tests.c05_03.settings import *  # noqa: F403
from tests.c05_03.settings import TEMPLATES

ROOT_URLCONF = "tests.c05_02.web"
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).parent])]

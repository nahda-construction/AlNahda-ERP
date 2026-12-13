"""Explicit test process only. Keep the signed C06 connection and HTTPS checks."""
from pathlib import Path
from config.c06_opening_contract_lab_settings import *

ROOT_URLCONF = "tests.c11_web"
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).resolve().parent])]
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]
FILE_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 1

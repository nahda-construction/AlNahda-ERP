"""Only the native browser harness can select this byte-delivery test barrier."""
import os
from pathlib import Path
from time import monotonic, sleep

from config.wsgi import application  # noqa: F401
from django.conf import settings
from apps.progress_reports import owner_views

assert settings.ERP_STAGING_PROGRESS_REPORTS and settings.ERP_STAGING_PROGRESS_OWNER_PROJECTION
root = Path(os.environ["FLOW_OWNER_LIFECYCLE_BARRIER"])
real_builder = owner_views.build_owner_workbook


def gated_workbook(*args, **kwargs):
    raw = real_builder(*args, **kwargs)
    if (root/"xlsx-pause").is_file():
        (root/"xlsx-complete").touch()
        deadline = monotonic()+8
        while not (root/"xlsx-permit").is_file():
            if monotonic()>deadline:
                raise RuntimeError("Synthetic workbook barrier expired")
            sleep(.015)
    return raw


owner_views.build_owner_workbook = gated_workbook

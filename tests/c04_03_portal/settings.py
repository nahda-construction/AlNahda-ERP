"""Explicit opt-in on top of the signed, loopback-only progress fixture."""
from pathlib import Path

from config.staging_settings import *

if not (ERP_STAGING_PROGRESS_OWNER_PROJECTION and ERP_STAGING_PROGRESS_REPORTS
        and ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE and SECURE_SSL_REDIRECT):
    raise ImproperlyConfigured("Signed local owner projection required")

TEMPLATES = [dict(TEMPLATES[0], DIRS=[Path(__file__).parent / "templates"])]
MIDDLEWARE = [*MIDDLEWARE, "tests.c04_03_portal.routes.OwnerLab"]

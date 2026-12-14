from config.staging_settings import *

ROOT_URLCONF = "tests.c01_13.urls"

from django.core import signing

LAB_BINDING = signing.loads(
    os.environ["ERP_DURABLE_SCOPE"], salt="durable.c01.v1", max_age=3600
)
if not (
    os.environ.get("B2_ISOLATED") == "1"
    and DATABASES["default"]["HOST"] == "127.0.0.1"
    and DATABASES["default"]["USER"] == "d_web"
    and LAB_BINDING["database"] == DATABASES["default"]["NAME"]
    and ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
):
    raise ImproperlyConfigured("Isolated B2 only")

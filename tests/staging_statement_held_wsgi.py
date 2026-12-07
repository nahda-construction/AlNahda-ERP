"""Test-only Gunicorn entry point: inject invalid data, not new permissions."""
from types import MappingProxyType

from config.wsgi import application  # noqa: F401
from django.conf import settings

from apps.statement_preview import views


assert settings.ERP_STAGING_STATEMENT_PREVIEW
assert settings.DATABASES["default"]["NAME"].startswith("erp_stmt_stage_")
original = views.SAMPLES["SYN-STMT-OK"]
invalid = original.replace("SYN-ROW-01", "SYN-ROW-02", 1)
assert invalid != original
views.SAMPLES = MappingProxyType({**views.SAMPLES, "SYN-STMT-OK": invalid})

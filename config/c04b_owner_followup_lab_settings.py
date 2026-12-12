"""Follow-up witness. Require #175 isolation and a second item-bound commission."""
import json
from uuid import UUID

import psycopg
from django.core import signing

from .c04a_owner_two_origins_lab_settings import *


ROOT_URLCONF = "config.c04b_owner_followup_lab_urls"
_db = DATABASES["default"]
try:
    C04B_SCOPE = signing.loads(os.environ["C04B_SCOPE"], key=SECRET_KEY, salt="c04b-lab",
                               max_age=3600, fallback_keys=[])
    if C04B_SCOPE != C04_SCOPE | {"item": str(UUID(C04B_SCOPE["item"]))}:
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn:
        if not _conn.execute("SELECT public.c04b_bound(%s::jsonb)", [json.dumps(C04B_SCOPE)]).fetchone()[0]:
            raise ValueError
        if _conn.execute("SELECT has_schema_privilege('cf','USAGE')").fetchone() != (False,):
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Dedicated C04-B loopback fixture required") from exc

MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE[MIDDLEWARE.index("apps.progress_reports.c04a_lab_views.LabScope")] = (
    "apps.progress_reports.c04b_lab_views.FollowupScope"
)

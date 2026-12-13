"""Explicit #175 lab with a previously verified, pinned R2 certificate."""
from .c04a_owner_two_origins_lab_settings import *

ROOT_URLCONF = "config.c04a_source_evidence_lab_urls"
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE[MIDDLEWARE.index("apps.progress_reports.c04a_lab_views.LabScope")] = (
    "apps.progress_reports.c04a_source_evidence_lab_views.Scope"
)
_db = DATABASES["default"]
EVIDENCE = os.environ.get("R2_HASH", "")
with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                     password=_db["PASSWORD"], connect_timeout=3) as _conn:
    if _conn.execute("""SELECT public.ev_bound(%s),has_schema_privilege('ev','USAGE'),
        has_function_privilege('public.progress_save_draft(integer,bigint,date,date,text,text)','EXECUTE'),
        has_function_privilege('public.progress_save_replacement(integer,uuid,text,text)','EXECUTE')
        """, [EVIDENCE]).fetchone() != (True, False, False, False):
        raise ImproperlyConfigured("Bound R2 evidence required")

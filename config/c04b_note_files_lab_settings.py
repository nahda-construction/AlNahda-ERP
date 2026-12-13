"""Receipt-specific files require the original signed #175 and #177 scopes."""
from .c04b_owner_followup_lab_settings import *

ROOT_URLCONF = "config.c04b_note_files_lab_urls"
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE[MIDDLEWARE.index("apps.progress_reports.c04b_lab_views.FollowupScope")] = (
    "apps.progress_reports.c04b_note_files_lab_views.FollowupScope"
)
_db = DATABASES["default"]
with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                     password=_db["PASSWORD"], connect_timeout=3) as _conn:
    if _conn.execute("""
        SELECT has_function_privilege('public.nf_download(integer,uuid,uuid,uuid)','EXECUTE'),
               has_function_privilege('public.progress_owner_attachment_bytes(integer,uuid,uuid)','EXECUTE'),
               has_function_privilege('public.progress_owner_attachment_list(integer,uuid)','EXECUTE'),
               has_function_privilege('public.c04b_visible(integer,uuid)','EXECUTE'),
               has_function_privilege('public.c04b_act(integer,uuid,uuid,text,text)','EXECUTE')
    """).fetchone() != (True, False, False, False, False):
        raise ImproperlyConfigured("Dedicated note file fixture required")

"""Two independent report origins in a signed, disposable progress lab only."""
import json
from uuid import UUID

import psycopg
from django.core import signing

from .staging_settings import *


ROOT_URLCONF = "config.c04a_owner_two_origins_lab_urls"
_db = DATABASES["default"]
try:
    C04_SCOPE = signing.loads(os.environ["C04_SCOPE"], key=SECRET_KEY, salt="c04-lab",
                              max_age=3600, fallback_keys=[])
    if not (
        ERP_STAGING_PROGRESS_REPORTS and ERP_STAGING_PROGRESS_OWNER_PROJECTION
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and type(C04_SCOPE["oid"]) is int and C04_SCOPE["oid"] == ERP_STAGING_PROGRESS_OID
        and (C04_SCOPE["name"], C04_SCOPE["role"]) == (_db["NAME"], _db["USER"])
        and str(UUID(C04_SCOPE["project"])) == C04_SCOPE["project"]
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn:
        if _conn.execute("""
            SELECT d.oid,current_database(),session_user,current_user,host(inet_server_addr()),
                   current_setting('server_version_num')::int/10000,inet_server_port()
            FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
            WHERE d.datname=current_database() AND d.datdba<>r.oid AND NOT r.rolsuper AND NOT r.rolinherit
              AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
              AND NOT has_database_privilege(current_database(),'CREATE')
              AND NOT has_schema_privilege('public','CREATE')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p','v')
                    AND t.relnamespace='public'::regnamespace
                    AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                    AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                         OR (t.relname ~ '^(progress_|c04_)' AND has_any_column_privilege(t.oid,'SELECT')))
              )
              AND has_function_privilege('public.c04_release(integer,uuid,text,text)','EXECUTE')
              AND has_function_privilege('public.c04_receipt(integer,uuid,boolean)','EXECUTE')
        """).fetchone() != (C04_SCOPE["oid"], _db["NAME"], _db["USER"], _db["USER"], "127.0.0.1", 18, 5432):
            raise ValueError
        if not _conn.execute("SELECT public.c04_bound(%s::jsonb)", [json.dumps(C04_SCOPE)]).fetchone()[0]:
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Dedicated C04-A loopback fixture required") from exc

MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index("config.host_routing.HostURLConfMiddleware") + 1,
                  "apps.progress_reports.c04a_lab_views.LabScope")

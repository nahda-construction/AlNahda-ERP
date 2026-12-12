"""Disposable HTTPS-only profile. Never imported by ordinary Staging."""
import json
import re

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c03a_technical_draft_lab_urls"
LOGIN_URL = "td-login"
LOGIN_REDIRECT_URL = "td-menu"
_db = DATABASES["default"]
try:
    TD_SCOPE = signing.loads(os.environ["TD_COMMISSION"], key=SECRET_KEY, salt="c03a-draft",
                             max_age=3600, fallback_keys=[])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == "td_web" and re.fullmatch(r"erp_technical_history_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == TD_SCOPE["database"] and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn:
        if _conn.execute("""
            SELECT d.oid,current_database(),session_user,current_user,host(inet_server_addr()),
                   current_setting('server_version_num')::int/10000,inet_server_port()
            FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
            WHERE d.datname=current_database() AND d.datdba<>r.oid AND NOT r.rolsuper
              AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
              AND NOT has_database_privilege(current_database(),'CREATE')
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('td','CREATE')
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p')
                  AND t.relnamespace IN ('public'::regnamespace,'td'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE'))
              )
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.pronamespace='public'::regnamespace
                  AND f.prorettype<>'trigger'::regtype AND (f.proname ~ '^contracts_'
                      OR (f.provolatile='v' AND f.proname ~ '^(purch_|acc_|inventory_|cost_)'))
                  AND has_function_privilege(f.oid,'EXECUTE')
              )
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind='r' AND t.relname ~ '^contracts_'
                  AND has_any_column_privilege(t.oid,'SELECT')
              )
              AND NOT has_table_privilege('td.anchor','SELECT')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND has_function_privilege('td.read_draft(jsonb,integer)','EXECUTE')
        """).fetchone() != (TD_SCOPE["oid"], _db["NAME"], "td_web", "td_web", "127.0.0.1", 18, 5432):
            raise ValueError
        if not _conn.execute("SELECT td.bound(%s::jsonb)", [json.dumps(TD_SCOPE)]).fetchone()[0]:
            raise ValueError
except (KeyError, TypeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Dedicated C03-A loopback fixture required") from exc

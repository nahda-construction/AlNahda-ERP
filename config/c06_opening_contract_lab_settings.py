"""Only the explicitly commissioned local PostgreSQL 18 lab may load these URLs."""
import re

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c06_opening_contract_lab_urls"
LOGIN_URL = "oc-login"
LOGIN_REDIRECT_URL = "oc-home"
_db = DATABASES["default"]
try:
    OC_SCOPE = signing.loads(os.environ["OC_SCOPE"], key=SECRET_KEY, salt="oc.lab",
                             max_age=2700, fallback_keys=[])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == "oc_web" and _db["NAME"] == OC_SCOPE["database"]
        and re.fullmatch(r"erp_oc_[a-f0-9]{12}", _db["NAME"])
    ):
        raise ValueError
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"],
                         user="oc_web", password=_db["PASSWORD"], connect_timeout=3) as _dbconn:
        if _dbconn.execute("""
            SELECT d.oid FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
            WHERE d.datname=current_database() AND current_user=session_user AND session_user='oc_web'
              AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
              AND current_setting('server_version_num')::int/10000=18
              AND current_setting('cluster_name')='nahda-oc-'||right(d.datname,12)
              AND d.datdba<>r.oid AND NOT (r.rolsuper OR r.rolinherit OR r.rolcreaterole OR r.rolcreatedb
                   OR r.rolbypassrls OR r.rolreplication)
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('oc','CREATE')
              AND NOT EXISTS (SELECT FROM pg_class t WHERE t.relkind IN ('r','v','p','m')
                  AND t.relnamespace IN ('public'::regnamespace,'oc'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE')
                       OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                       OR (t.relname NOT IN ('auth_group','auth_user_groups')
                           AND has_any_column_privilege(t.oid,'SELECT'))))
              AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
                  AND prosecdef AND has_function_privilege(oid,'EXECUTE'))
              AND EXISTS (SELECT FROM pg_proc p JOIN pg_roles b ON b.oid=p.proowner
                  WHERE p.oid='oc.opening(jsonb,integer,text,text)'::regprocedure
                  AND b.rolname='oc_bridge' AND NOT b.rolcanlogin AND NOT b.rolsuper AND p.prosecdef
                  AND has_function_privilege(p.oid,'EXECUTE'))
        """).fetchone() != (OC_SCOPE["oid"],):
            raise ValueError
except (KeyError, ValueError, TypeError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated opening lab required") from exc

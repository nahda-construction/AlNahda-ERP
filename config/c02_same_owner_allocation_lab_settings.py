"""Explicit, disposable HTTPS process. No registration in ordinary settings."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c02_same_owner_allocation_lab_urls"
LOGIN_URL = "a07-login"
LOGIN_REDIRECT_URL = "a07-projects"

_db = DATABASES["default"]
try:
    A07_SCOPE = signing.loads(os.environ["A07_COMMISSION"], key=SECRET_KEY, salt="a07-lab",
                              max_age=3600, fallback_keys=[])
    _ids = ("nonce", "project", "general_pool", "project_pool", "owner", "material",
            "src", "dst", "warehouse_a", "warehouse_b")
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == A07_SCOPE["role"] == "a07_web"
        and re.fullmatch(r"erp_su_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == A07_SCOPE["database"]
        and all(str(UUID(A07_SCOPE[k])) == A07_SCOPE[k] for k in _ids)
        and A07_SCOPE["src"] != A07_SCOPE["dst"] and A07_SCOPE["warehouse_a"] != A07_SCOPE["warehouse_b"]
        and A07_SCOPE["general_pool"] != A07_SCOPE["project_pool"]
        and A07_SCOPE["currency"] == "EGP" and A07_SCOPE["unit"].strip()
        and A07_SCOPE["state"] == "AVAILABLE" and A07_SCOPE["sender"] != A07_SCOPE["receiver"]
        and all(type(A07_SCOPE[k]) is int and A07_SCOPE[k] > 0 for k in ("sender", "receiver", "oid"))
    ):
        raise ValueError
    # Check actual web privileges. The private anchor is checked inside every
    # SQL operation, never by reading it as the web user or assuming an actor.
    with psycopg.connect(host=_db["HOST"], port=5432, dbname=_db["NAME"], user=_db["USER"],
                         password=_db["PASSWORD"], connect_timeout=3) as _conn:
        if _conn.execute("""
            SELECT d.oid,current_database(),session_user,current_user,host(inet_server_addr()),
                   current_setting('server_version_num')::int/10000,inet_server_port()
            FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
            WHERE d.datname=current_database()
              AND current_setting('cluster_name')='nahda-c02a-'||right(d.datname,12)
              AND d.datdba<>r.oid AND NOT r.rolsuper AND NOT r.rolinherit
              AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
              AND NOT has_database_privilege(current_database(),'CREATE')
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('a07','CREATE')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p','v','m')
                  AND t.relnamespace IN ('public'::regnamespace,'a07'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                    OR ((t.relnamespace='a07'::regnamespace OR t.relname ~ '^(inventory_|su_)')
                        AND has_any_column_privilege(t.oid,'SELECT')))
              )
              AND NOT has_function_privilege('public.su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE')
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.pronamespace='a07'::regnamespace
                  AND f.oid NOT IN ('a07.read_scope(jsonb,integer)'::regprocedure,
                      'a07.send(jsonb,integer,uuid,numeric)'::regprocedure,
                      'a07.confirm(jsonb,integer,uuid,uuid,uuid,numeric)'::regprocedure)
                  AND has_function_privilege(f.oid,'EXECUTE'))
              AND has_function_privilege('a07.read_scope(jsonb,integer)','EXECUTE')
              AND has_function_privilege('a07.send(jsonb,integer,uuid,numeric)','EXECUTE')
              AND has_function_privilege('a07.confirm(jsonb,integer,uuid,uuid,uuid,numeric)','EXECUTE')
        """).fetchone() != (A07_SCOPE["oid"], _db["NAME"], "a07_web", "a07_web", "127.0.0.1", 18, 5432):
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated A07 lab required") from exc

"""Explicit, disposable HTTPS process. No registration in ordinary settings."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c02_specific_allocation_lab_urls"
LOGIN_URL = "sp-login"
LOGIN_REDIRECT_URL = "sp-projects"

_db = DATABASES["default"]
try:
    SP_SCOPE = signing.loads(os.environ["SP_COMMISSION"], key=SECRET_KEY, salt="sp-lab",
                              max_age=3600, fallback_keys=[])
    _ids = ("nonce", "piece", "project", "general_pool", "project_pool", "owner", "material",
            "src", "dst", "warehouse_a", "warehouse_b")
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == SP_SCOPE["role"] == "sp_web"
        and re.fullmatch(r"erp_sp_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == SP_SCOPE["database"]
        and all(str(UUID(SP_SCOPE[k])) == SP_SCOPE[k] for k in _ids)
        and SP_SCOPE["src"] != SP_SCOPE["dst"] and SP_SCOPE["warehouse_a"] != SP_SCOPE["warehouse_b"]
        and SP_SCOPE["general_pool"] != SP_SCOPE["project_pool"]
        and SP_SCOPE["currency"] == "EGP" and SP_SCOPE["unit"].strip()
        and SP_SCOPE["state"] == "AVAILABLE" and SP_SCOPE["sender"] != SP_SCOPE["receiver"]
        and all(type(SP_SCOPE[k]) is int and SP_SCOPE[k] > 0 for k in ("sender", "receiver", "oid"))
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
              AND current_setting('cluster_name')='nahda-sp-'||right(d.datname,12)
              AND d.datdba<>r.oid AND NOT r.rolsuper AND NOT r.rolinherit
              AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
              AND NOT has_database_privilege(current_database(),'CREATE')
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('sp','CREATE')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p','v','m')
                  AND t.relnamespace IN ('public'::regnamespace,'sp'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                    OR ((t.relnamespace='sp'::regnamespace OR t.relname ~ '^(inventory_|su_)')
                        AND has_any_column_privilege(t.oid,'SELECT')))
              )
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.pronamespace='sp'::regnamespace
                  AND f.oid NOT IN ('sp.read_scope(jsonb,integer)'::regprocedure,
                      'sp.send(jsonb,integer,uuid,uuid)'::regprocedure,
                      'sp.confirm(jsonb,integer,uuid,uuid,uuid,uuid)'::regprocedure)
                  AND has_function_privilege(f.oid,'EXECUTE'))
              AND has_function_privilege('sp.read_scope(jsonb,integer)','EXECUTE')
              AND has_function_privilege('sp.send(jsonb,integer,uuid,uuid)','EXECUTE')
              AND has_function_privilege('sp.confirm(jsonb,integer,uuid,uuid,uuid,uuid)','EXECUTE')
        """).fetchone() != (SP_SCOPE["oid"], _db["NAME"], "sp_web", "sp_web", "127.0.0.1", 18, 5432):
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated SP lab required") from exc

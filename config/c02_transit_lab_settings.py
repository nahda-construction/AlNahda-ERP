"""Explicit, disposable HTTPS process. No registration in ordinary settings."""
import re
from uuid import UUID

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c02_transit_lab_urls"
LOGIN_URL = "tr-login"
LOGIN_REDIRECT_URL = "tr-projects"

_db = DATABASES["default"]
try:
    TR_SCOPE = signing.loads(os.environ["TR_COMMISSION"], key=SECRET_KEY, salt="tr-lab",
                              max_age=3600, fallback_keys=[])
    _ids = ("nonce", "project", "pool", "owner", "material",
            "src", "dst", "warehouse_a", "warehouse_b")
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == TR_SCOPE["role"] == "tr_web"
        and re.fullmatch(r"erp_su_[a-f0-9]{12}", _db["NAME"]) and _db["NAME"] == TR_SCOPE["database"]
        and all(str(UUID(TR_SCOPE[k])) == TR_SCOPE[k] for k in _ids)
        and TR_SCOPE["src"] != TR_SCOPE["dst"] and TR_SCOPE["warehouse_a"] != TR_SCOPE["warehouse_b"]
        and TR_SCOPE["currency"] == "EGP" and TR_SCOPE["unit"] == "EA"
        and TR_SCOPE["state"] == "AVAILABLE" and TR_SCOPE["sender"] != TR_SCOPE["receiver"]
        and all(type(TR_SCOPE[k]) is int and TR_SCOPE[k] > 0 for k in ("sender", "receiver", "oid"))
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
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('tr','CREATE')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p','v','m')
                  AND t.relnamespace IN ('public'::regnamespace,'tr'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                    OR ((t.relnamespace='tr'::regnamespace OR t.relname ~ '^(inventory_|su_)')
                        AND has_any_column_privilege(t.oid,'SELECT')))
              )
              AND NOT has_function_privilege('public.su_draft(uuid,jsonb,integer,uuid,uuid,uuid,uuid[],numeric[])','EXECUTE')
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.pronamespace='tr'::regnamespace
                  AND f.oid NOT IN ('tr.read_scope(jsonb,integer)'::regprocedure,
                      'tr.act(jsonb,integer,uuid,text,uuid,integer,uuid,numeric,text)'::regprocedure)
                  AND has_function_privilege(f.oid,'EXECUTE'))
              AND (SELECT count(*) FROM pg_proc f JOIN pg_roles b ON b.oid=f.proowner
                   WHERE f.oid IN ('tr.read_scope(jsonb,integer)'::regprocedure,
                       'tr.act(jsonb,integer,uuid,text,uuid,integer,uuid,numeric,text)'::regprocedure)
                   AND b.rolname='tr_bridge' AND NOT b.rolcanlogin AND NOT b.rolsuper
                   AND f.prosecdef AND has_function_privilege(f.oid,'EXECUTE'))=2
        """).fetchone() != (TR_SCOPE["oid"], _db["NAME"], "tr_web", "tr_web", "127.0.0.1", 18, 5432):
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Isolated TR lab required") from exc

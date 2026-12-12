"""Dedicated two-item commissioning. Separate signature from the single-item lab."""
import json
import re
from uuid import UUID

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c03c_technical_two_item_lab_urls"
LOGIN_URL = "tw-login"
LOGIN_REDIRECT_URL = "tw-menu"
_db = DATABASES["default"]
try:
    TW_SCOPE = signing.loads(os.environ["TW_COMMISSION"], key=SECRET_KEY, salt="c03c-draft",
                             max_age=3600, fallback_keys=[])
    _actors = [TW_SCOPE[k] for k in ("issuer", "recorder", "checker", "preparer", "reviewer")]
    _items = TW_SCOPE["items"]
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == TW_SCOPE["role"] == "tw_web"
        and re.fullmatch(r"erp_technical_history_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == TW_SCOPE["database"] and SECURE_SSL_REDIRECT
        and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE
        and all(type(v) is int and v > 0 for v in [*_actors, TW_SCOPE["oid"]])
        and len(set(_actors)) == len(_actors) and TW_SCOPE["mode"] == "two"
        and "item" not in TW_SCOPE and "unit" not in TW_SCOPE
        and isinstance(_items, list) and len(_items) == 2
        and [row["unit"] for row in _items] == ["m²", "م ط"]
        and all(str(UUID(row["item"])) == row["item"] for row in _items)
        and _items[0]["item"] != _items[1]["item"]
        and all(str(UUID(TW_SCOPE[k])) == TW_SCOPE[k] for k in ("nonce", "project", "party", "authority"))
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
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('tw','CREATE')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p','v')
                  AND t.relnamespace IN ('public'::regnamespace,'tw'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                       OR ((t.relnamespace='tw'::regnamespace OR t.relname ~ '^contracts_')
                            AND has_any_column_privilege(t.oid,'SELECT')))
              )
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.prorettype<>'trigger'::regtype
                    AND has_function_privilege(f.oid,'EXECUTE')
                    AND ((f.pronamespace='public'::regnamespace AND (f.proname ~ '^contracts_'
                       OR (f.provolatile='v' AND f.proname ~ '^(purch_|acc_|inventory_|cost_)')))
                       OR (f.pronamespace='tw'::regnamespace AND f.proname NOT IN ('bound','read_scope','act')))
              )
              AND has_function_privilege('tw.bound(jsonb)','EXECUTE')
              AND has_function_privilege('tw.read_scope(jsonb,integer)','EXECUTE')
              AND has_function_privilege('tw.act(jsonb,integer,uuid,text,uuid,uuid,text,text)','EXECUTE')
        """).fetchone() != (TW_SCOPE["oid"], _db["NAME"], "tw_web", "tw_web", "127.0.0.1", 18, 5432):
            raise ValueError
        if not _conn.execute("SELECT tw.bound(%s::jsonb)", [json.dumps(TW_SCOPE)]).fetchone()[0]:
            raise ValueError
except (KeyError, TypeError, AttributeError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Dedicated C03-C loopback fixture required") from exc

TW_TWO_ITEMS = True

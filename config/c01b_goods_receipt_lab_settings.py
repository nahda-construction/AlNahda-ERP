"""Disposable HTTPS-only profile. Never imported by ordinary Staging."""
import re

import psycopg
from django.core import signing

from .staging_settings import *

ROOT_URLCONF = "config.c01b_goods_receipt_lab_urls"
LOGIN_URL = "gr-login"
LOGIN_REDIRECT_URL = "gr-menu"
_db = DATABASES["default"]
try:
    GR_SCOPE = signing.loads(os.environ["GR_COMMISSION"], key=SECRET_KEY, salt="c01b-goods",
                             max_age=3600, fallback_keys=[])
    if not (
        ERP_INTERNAL_HOSTS == ("staff-progress.localhost",)
        and ERP_OWNER_HOSTS == ("owner-progress.localhost",)
        and _db["HOST"] == "127.0.0.1" and str(_db["PORT"]) == "5432"
        and _db["USER"] == "gr_web" and re.fullmatch(r"erp_gr_[a-f0-9]{12}", _db["NAME"])
        and _db["NAME"] == GR_SCOPE["database"] and SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE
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
              AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('gr','CREATE')
              AND NOT EXISTS (
                  SELECT FROM pg_class t WHERE t.relkind IN ('r','p')
                  AND t.relnamespace IN ('public'::regnamespace,'gr'::regnamespace)
                  AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
                  AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE'))
              )
              AND NOT EXISTS (
                  SELECT FROM pg_proc f WHERE f.pronamespace='public'::regnamespace AND f.provolatile='v'
                  AND f.prorettype<>'trigger'::regtype AND f.proname ~ '^(purch_|acc_|inventory_|cost_)'
                  AND has_function_privilege(f.oid,'EXECUTE')
              )
              AND NOT has_table_privilege('public.purchasing_receiptline','SELECT')
              AND NOT has_table_privilege('gr.revision','SELECT')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
              AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
              AND has_function_privilege('gr.read_receipts(jsonb,integer,uuid,uuid,uuid,integer,text)','EXECUTE')
        """).fetchone() != (GR_SCOPE["oid"], _db["NAME"], "gr_web", "gr_web", "127.0.0.1", 18, 5432):
            raise ValueError
except (KeyError, ValueError, signing.BadSignature, psycopg.Error) as exc:
    raise ImproperlyConfigured("Dedicated C01-B loopback fixture required") from exc

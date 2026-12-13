"""Settings solely for the disposable C10-01 runner on loopback."""
import re

import psycopg

from .settings import *


C10_SETUP = os.environ.get("C10_SETUP") == "1"
_db = dict(DATABASES["default"], PORT=os.environ["POSTGRES_PORT"])
DATABASES = {"default": _db}
if not (
    _db["HOST"] == "127.0.0.1" and re.fullmatch(r"erp_c10_[a-f0-9]{12}", _db["NAME"])
    and _db["PORT"].isdigit() and 1024 <= int(_db["PORT"]) <= 65535
    and _db["USER"] == ("erp_synthetic" if C10_SETUP else "c10_web")
):
    raise ImproperlyConfigured("Expected a disposable C10-01 cluster")

with psycopg.connect(host=_db["HOST"], port=_db["PORT"], dbname=_db["NAME"],
                     user=_db["USER"], password=_db["PASSWORD"], connect_timeout=3) as _conn:
    if not _conn.execute("""
        SELECT current_database()=%s AND current_user=session_user AND session_user=%s
           AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=%s
           AND current_setting('server_version_num')::int/10000=18
           AND current_setting('cluster_name')='nahda-c10-'||right(current_database(),12)
    """, (_db["NAME"], _db["USER"], int(_db["PORT"]))).fetchone()[0]:
        raise ImproperlyConfigured("Unexpected C10-01 server")
    if not C10_SETUP and _conn.execute("""
        SELECT FROM pg_roles r JOIN pg_database d ON d.datname=current_database()
        WHERE r.rolname=current_user AND d.datdba<>r.oid
          AND NOT (r.rolsuper OR r.rolinherit OR r.rolcreaterole OR r.rolcreatedb
                   OR r.rolbypassrls OR r.rolreplication)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
          AND NOT has_database_privilege(d.oid, 'CREATE,TEMP')
          AND NOT has_schema_privilege('public','CREATE')
          AND NOT has_schema_privilege('c10','CREATE')
          AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
                          AND prosecdef AND has_function_privilege(oid,'EXECUTE'))
          AND NOT EXISTS (
              SELECT FROM pg_class t JOIN pg_attribute a ON a.attrelid=t.oid
              WHERE t.relnamespace='public'::regnamespace AND t.relkind IN ('r','v','p','m')
                AND a.attnum>0 AND NOT a.attisdropped AND t.relname<>'django_session'
                AND (has_table_privilege(t.oid,'DELETE,TRUNCATE')
                     OR (has_column_privilege(t.oid,a.attnum,'INSERT') AND t.relname NOT IN
                         ('test_transactions_testtransaction','test_transactions_testtransactionline',
                          'test_transactions_auditevent','test_transactions_idempotencyrecord'))
                     OR (has_column_privilege(t.oid,a.attnum,'UPDATE')
                         AND NOT (t.relname='test_transactions_testtransaction' AND a.attname='approved_at')
                         AND NOT (t.relname='test_transactions_idempotencyrecord'
                                  AND a.attname IN ('test_transaction_id','status','response_body','response_status'))))
          )
    """).fetchone() is None:
        raise ImproperlyConfigured("Expected a restricted C10-01 login")

ALLOWED_HOSTS = ["127.0.0.1"]
ERP_PRIVATE_ROOT = None
ERP_OWNER_HOSTS = ()
ROOT_URLCONF = "config.c10_01_permissions_lab_urls"
LOGIN_URL = "c10-login"
LOGIN_REDIRECT_URL = "c10-home"
LOGOUT_REDIRECT_URL = LOGIN_URL

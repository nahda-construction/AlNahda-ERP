"""The three logins are confined to their own functions in a new local database."""
from contextlib import contextmanager

import psycopg
from django.core.exceptions import ImproperlyConfigured


ROUTINES = {
    "fo_web": ["read_scope", "submit"],
    "fo_approve": ["decide"],
    "fo_inspect": ["inspect"],
}


def verify(cursor, scope, role):
    cursor.execute("""
        SELECT d.oid,current_database(),session_user,current_user,host(inet_server_addr()),
               current_setting('server_version_num')::int/10000,inet_server_port(),
               ARRAY(SELECT p.proname::text FROM pg_proc p WHERE p.pronamespace='fo'::regnamespace
                     AND has_function_privilege(p.oid,'EXECUTE') ORDER BY p.proname)
        FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
        WHERE d.datname=current_database() AND d.datdba<>r.oid AND NOT r.rolsuper
          AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
          AND NOT has_database_privilege(current_database(),'CREATE')
          AND NOT has_schema_privilege('public','CREATE')
          AND NOT has_schema_privilege('fo','CREATE')
          AND NOT has_schema_privilege('gr','CREATE,USAGE')
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
          AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
          AND NOT EXISTS (
              SELECT FROM pg_class t WHERE t.relkind IN ('r','p')
              AND t.relnamespace IN ('public'::regnamespace,'fo'::regnamespace,'gr'::regnamespace)
              AND NOT (r.rolname='fo_web' AND t.oid IN ('public.auth_user'::regclass,'public.django_session'::regclass))
              AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                OR ((t.relnamespace IN ('fo'::regnamespace,'gr'::regnamespace) OR t.relname ~ '^purchasing_')
                    AND has_any_column_privilege(t.oid,'SELECT')))
          )
          AND NOT EXISTS (
              SELECT FROM pg_proc f WHERE has_function_privilege(f.oid,'EXECUTE')
              AND (f.pronamespace='gr'::regnamespace OR
                   (f.pronamespace='public'::regnamespace AND f.prorettype<>'trigger'::regtype
                    AND f.provolatile='v' AND f.proname ~ '^(purch_|acc_|inventory_|cost_)'))
          )
    """)
    if cursor.fetchone() != (scope["oid"], scope["database"], role, role, "127.0.0.1", 18, 5432, ROUTINES[role]):
        raise ImproperlyConfigured("Isolated formal order login required")


@contextmanager
def checked_connection(db, scope, role, password):
    with psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"], user=role,
                         password=password, connect_timeout=3) as conn:
        with conn.cursor() as cursor:
            verify(cursor, scope, role)
            yield cursor

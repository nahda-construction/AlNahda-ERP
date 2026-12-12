"""Check the effective connection at startup and on each lab request."""
from django.core.exceptions import ImproperlyConfigured


def verify(cursor, scope):
    cursor.execute("""
        SELECT current_database(),d.oid,current_user,session_user,host(inet_server_addr()),
               inet_server_port(),current_setting('server_version_num')::int/10000,
               ARRAY(SELECT p.proname::text FROM pg_proc p WHERE p.pronamespace='ti'::regnamespace
                     AND has_function_privilege(p.oid,'EXECUTE') ORDER BY p.proname)
        FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
        WHERE d.datname=current_database() AND d.datdba<>r.oid AND NOT r.rolsuper
          AND NOT (r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR r.rolreplication)
          AND NOT has_database_privilege(current_database(),'CREATE')
          AND NOT has_schema_privilege('public','CREATE')
          AND NOT has_schema_privilege('ti','CREATE')
          AND NOT has_schema_privilege('fo','CREATE,USAGE')
          AND NOT has_schema_privilege('gr','CREATE,USAGE')
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
          AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
          AND NOT EXISTS (
              SELECT FROM pg_class t WHERE t.relkind IN ('r','p')
              AND t.relnamespace IN ('public'::regnamespace,'fo'::regnamespace,
                                     'gr'::regnamespace,'ti'::regnamespace)
              AND t.oid NOT IN ('public.auth_user'::regclass,'public.django_session'::regclass)
              AND (has_any_column_privilege(t.oid,'INSERT,UPDATE') OR has_table_privilege(t.oid,'DELETE,TRUNCATE')
                OR ((t.relnamespace<>'public'::regnamespace OR t.relname ~ '^purchasing_')
                    AND has_any_column_privilege(t.oid,'SELECT')))
          )
          AND NOT EXISTS (
              SELECT FROM pg_proc f WHERE has_function_privilege(f.oid,'EXECUTE')
              AND (f.pronamespace IN ('fo'::regnamespace,'gr'::regnamespace) OR
                   (f.pronamespace='public'::regnamespace AND f.prorettype<>'trigger'::regtype
                    AND f.provolatile='v' AND f.proname ~ '^(purch_|acc_|inventory_|cost_)'))
          )
    """)
    if cursor.fetchone() != (scope["database"], scope["oid"], "ti_web", "ti_web", "127.0.0.1", 5432, 18,
                             ["act", "inspect", "pdf", "read_scope"]):
        raise ImproperlyConfigured("Isolated two-inspection login required")

\set ON_ERROR_STOP on

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);

DO $permissions_matrix$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    runtime_role pg_roles%ROWTYPE;
    command regprocedure;
    relation regclass;
BEGIN
    SELECT * INTO STRICT runtime_role FROM pg_roles WHERE rolname = runtime_name;
    IF runtime_name = current_user OR NOT runtime_role.rolcanlogin OR runtime_role.rolsuper
        OR runtime_role.rolcreaterole OR runtime_role.rolcreatedb OR runtime_role.rolreplication
        OR runtime_role.rolbypassrls OR EXISTS (SELECT FROM pg_auth_members WHERE member = runtime_role.oid)
        OR has_database_privilege(runtime_name, current_database(), 'CREATE')
        OR has_schema_privilege(runtime_name, 'public', 'CREATE')
    THEN
        RAISE EXCEPTION 'Matrix runtime must be an independent restricted login';
    END IF;

    FOREACH relation IN ARRAY ARRAY[
        'public.auth_user_user_permissions'::regclass,
        'public.auth_group_permissions'::regclass,
        'public.auth_user_groups'::regclass,
        'public.access_control_permissionmatrixaudit'::regclass
    ] LOOP
        IF has_table_privilege(runtime_name, relation, 'INSERT, UPDATE, DELETE, TRUNCATE')
            OR has_any_column_privilege(runtime_name, relation, 'INSERT, UPDATE')
        THEN
            RAISE EXCEPTION 'Matrix runtime must not write directly to %', relation;
        END IF;
    END LOOP;

    FOREACH command IN ARRAY ARRAY[
        'public.perm_matrix_list(integer)'::regprocedure,
        'public.perm_matrix_preview(integer,integer,text,text)'::regprocedure,
        'public.perm_matrix_apply(integer,integer,text,text,text,text)'::regprocedure
    ] LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %I', command, runtime_name);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', command, runtime_name);
    END LOOP;
END
$permissions_matrix$;
COMMIT;

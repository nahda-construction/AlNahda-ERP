\set ON_ERROR_STOP on

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);

DO $atomic_payable_grants$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    role_row pg_roles%ROWTYPE;
    relation regclass;
    privilege text;
BEGIN
    -- Apply after the restricted-runtime checks for #34, #35 and #36.
    SELECT * INTO STRICT role_row FROM pg_roles WHERE rolname = runtime_name;
    IF runtime_name = current_user OR NOT role_row.rolcanlogin OR role_row.rolsuper
        OR role_row.rolcreaterole OR role_row.rolcreatedb OR role_row.rolreplication OR role_row.rolbypassrls
        OR EXISTS (SELECT FROM pg_auth_members WHERE member = role_row.oid)
        OR has_database_privilege(runtime_name, current_database(), 'CREATE')
        OR has_schema_privilege(runtime_name, 'public', 'CREATE')
        OR has_function_privilege(runtime_name, 'public.acc_post_service_accrual(uuid,text,text)', 'EXECUTE')
        OR NOT has_function_privilege(runtime_name, 'public.purch_approve_invoice(uuid,integer,text)', 'EXECUTE')
        OR has_function_privilege(runtime_name, 'public.purch_approve_invoice(uuid,integer,text)', 'EXECUTE WITH GRANT OPTION')
    THEN
        RAISE EXCEPTION 'Invoice approval requires the restricted purchasing runtime';
    END IF;
    FOREACH relation IN ARRAY ARRAY[
        'public.purchasing_atomicinvoicerule'::regclass, 'public.purchasing_atomicinvoiceposting'::regclass
    ] LOOP
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %I', relation, runtime_name);
        FOREACH privilege IN ARRAY ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE',
                                         'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN']
        LOOP
            IF has_table_privilege(runtime_name, relation, privilege) OR (
                privilege IN ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES')
                AND has_any_column_privilege(runtime_name, relation, privilege)
            ) THEN
                RAISE EXCEPTION 'Unexpected effective % on %', privilege, relation;
            END IF;
        END LOOP;
    END LOOP;
    EXECUTE format('REVOKE ALL ON FUNCTION public.purch_prepare_atomic_payable(uuid,integer) FROM %I', runtime_name);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.purch_prepare_atomic_payable(uuid,integer) TO %I', runtime_name);
END
$atomic_payable_grants$;
COMMIT;

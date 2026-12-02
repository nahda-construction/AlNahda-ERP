\set ON_ERROR_STOP on
\if :{?revoke_budget_runtime}
\else
\set revoke_budget_runtime off
\endif

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);
SELECT set_config('erp.revoke_budget_runtime', :'revoke_budget_runtime', true);

DO $budget_grants$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    revoke_budget boolean := coalesce(nullif(current_setting('erp.revoke_budget_runtime', true), ''), 'off')::boolean;
    runtime_role pg_roles%ROWTYPE;
    relation regclass;
    routine regprocedure;
    privileges constant text[] := ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE',
                                         'REFERENCES', 'TRIGGER', 'MAINTAIN'];
    callable constant regprocedure[] := ARRAY[
        'public.budget_scope_write_lock(uuid,boolean)'::regprocedure,
        'public.budget_scope_read_lock(uuid)'::regprocedure,
        'public.budget_write(uuid,bigint,text,text,text,jsonb)'::regprocedure,
        'public.budget_reference_write(bigint,text,jsonb)'::regprocedure
    ];
    column_list text;
    column_name text;
    privilege text;
    allowed boolean;
BEGIN
    SELECT * INTO STRICT runtime_role FROM pg_roles WHERE rolname = runtime_name;
    IF runtime_name = current_user OR NOT runtime_role.rolcanlogin OR runtime_role.rolsuper
        OR runtime_role.rolcreaterole OR runtime_role.rolcreatedb OR runtime_role.rolreplication
        OR runtime_role.rolbypassrls
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = runtime_role.oid)
        OR has_database_privilege(runtime_name, current_database(), 'CREATE')
        OR has_schema_privilege(runtime_name, 'public', 'CREATE')
    THEN
        RAISE EXCEPTION 'The ERP runtime role must be an independent, restricted login';
    END IF;

    FOREACH relation IN ARRAY ARRAY[
        'public.budgets_budgetscope'::regclass, 'public.budgets_budgetversion'::regclass,
        'public.budgets_costelement'::regclass, 'public.budgets_budgetunit'::regclass,
        'public.budgets_budgetline'::regclass, 'public.budgets_budgetresource'::regclass,
        'public.budgets_budgetcoverage'::regclass, 'public.budgets_budgetreview'::regclass,
        'public.budgets_budgetapproval'::regclass, 'public.budgets_budgetcancellation'::regclass,
        'public.budgets_budgetauditevent'::regclass, 'public.budgets_budgetrequest'::regclass
    ] LOOP
        SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO column_list
        FROM pg_attribute WHERE attrelid = relation AND attnum > 0 AND NOT attisdropped;
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %I', relation, runtime_name);
        EXECUTE format('REVOKE ALL (%s) ON TABLE %s FROM %I', column_list, relation, runtime_name);

        IF NOT revoke_budget AND relation <> 'public.budgets_budgetrequest'::regclass THEN
            EXECUTE format('GRANT SELECT ON TABLE %s TO %I', relation, runtime_name);
        END IF;
        FOREACH privilege IN ARRAY privileges LOOP
            allowed := NOT revoke_budget AND privilege = 'SELECT'
                AND relation <> 'public.budgets_budgetrequest'::regclass;
            IF has_table_privilege(runtime_name, relation, privilege) <> allowed
                OR has_table_privilege(runtime_name, relation, privilege || ' WITH GRANT OPTION') THEN
                RAISE EXCEPTION 'Unexpected effective % privilege on %', privilege, relation;
            END IF;
        END LOOP;
        FOR column_name IN
            SELECT attname FROM pg_attribute WHERE attrelid = relation AND attnum > 0 AND NOT attisdropped
        LOOP
            FOREACH privilege IN ARRAY ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES'] LOOP
                allowed := NOT revoke_budget AND privilege = 'SELECT'
                    AND relation <> 'public.budgets_budgetrequest'::regclass;
                IF has_column_privilege(runtime_name, relation, column_name, privilege) <> allowed
                    OR has_column_privilege(runtime_name, relation, column_name, privilege || ' WITH GRANT OPTION') THEN
                    RAISE EXCEPTION 'Unexpected effective % privilege on %.%', privilege, relation, column_name;
                END IF;
            END LOOP;
        END LOOP;
    END LOOP;

    FOR routine IN
        SELECT proc.oid::regprocedure FROM pg_proc proc JOIN pg_namespace ns ON ns.oid = proc.pronamespace
        WHERE ns.nspname = 'public' AND left(proc.proname, 7) = 'budget_'
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %I', routine, runtime_name);
        allowed := NOT revoke_budget AND routine = ANY(callable);
        IF allowed THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', routine, runtime_name);
        END IF;
        IF has_function_privilege(runtime_name, routine, 'EXECUTE') <> allowed
            OR has_function_privilege(runtime_name, routine, 'EXECUTE WITH GRANT OPTION') THEN
            RAISE EXCEPTION 'Unexpected effective EXECUTE privilege on %', routine;
        END IF;
    END LOOP;
END;
$budget_grants$;
COMMIT;

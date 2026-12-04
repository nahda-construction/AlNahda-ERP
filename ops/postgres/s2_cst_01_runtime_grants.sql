\set ON_ERROR_STOP on

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);

DO $costing_grants$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    runtime_role pg_roles%ROWTYPE;
    relation regclass;
    signature regprocedure;
    allowed boolean;
    privilege text;
BEGIN
    SELECT * INTO STRICT runtime_role FROM pg_roles WHERE rolname = runtime_name;
    IF runtime_name = current_user OR NOT runtime_role.rolcanlogin OR runtime_role.rolsuper
        OR runtime_role.rolcreaterole OR runtime_role.rolcreatedb OR runtime_role.rolreplication
        OR runtime_role.rolbypassrls OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = runtime_role.oid)
        OR has_database_privilege(runtime_name, current_database(), 'CREATE')
        OR has_schema_privilege(runtime_name, 'public', 'CREATE')
    THEN
        RAISE EXCEPTION 'The ERP runtime role must be an independent, restricted login';
    END IF;

    FOREACH relation IN ARRAY ARRAY[
        'public.costing_servicescope'::regclass, 'public.costing_costrequest'::regclass,
        'public.costing_costeffect'::regclass, 'public.costing_costmovement'::regclass,
        'public.costing_costreceipt'::regclass, 'public.costing_costaudit'::regclass,
        'public.costing_analysiswindow'::regclass, 'public.costing_periodauthorization'::regclass,
        'public.costing_reportsnapshot'::regclass, 'public.costing_reportmembership'::regclass
    ] LOOP
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %I', relation, runtime_name);
        EXECUTE format('GRANT SELECT ON TABLE %s TO %I', relation, runtime_name);
        FOREACH privilege IN ARRAY ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN']
        LOOP
            IF has_table_privilege(runtime_name, relation, privilege) OR (
                privilege IN ('INSERT', 'UPDATE', 'REFERENCES')
                AND has_any_column_privilege(runtime_name, relation, privilege)
            ) THEN
                RAISE EXCEPTION 'Unexpected effective % on %', privilege, relation;
            END IF;
        END LOOP;
        IF has_table_privilege(runtime_name, relation, 'SELECT WITH GRANT OPTION') THEN
            RAISE EXCEPTION 'Runtime may not grant read access to %', relation;
        END IF;
    END LOOP;

    FOR signature, allowed IN SELECT * FROM (VALUES
        ('public.cst_lock_project(uuid,integer,text[])'::regprocedure, true),
        ('public.cst_lock_scope(uuid,integer,text[])'::regprocedure, true),
        ('public.cst_lock_windows(uuid)'::regprocedure, false),
        ('public.cst_lock_request_windows(uuid,integer)'::regprocedure, true),
        ('public.cst_approval_permission(text)'::regprocedure, false),
        ('public.cst_create_scope(uuid,uuid,integer,text,text,text,numeric,boolean)'::regprocedure, true),
        ('public.cst_save_request(uuid,uuid,integer,text,integer,jsonb)'::regprocedure, true),
        ('public.cst_transition(uuid,integer,integer,text,text,uuid,text)'::regprocedure, true),
        ('public.cst_grant_period(uuid,integer,integer,uuid,text)'::regprocedure, true),
        ('public.cst_post(uuid,integer,integer,uuid,text,jsonb)'::regprocedure, true),
        ('public.cst_balances(uuid)'::regprocedure, false),
        ('public.cst_validate_allocation(uuid,uuid,jsonb,jsonb,numeric)'::regprocedure, false),
        ('public.cst_validate_correction(uuid,jsonb,numeric,numeric,numeric)'::regprocedure, false),
        ('public.cst_exact_numeric(text,integer)'::regprocedure, false),
        ('public.cst_authorize(uuid,integer,text[],text)'::regprocedure, false),
        ('public.cst_audit(uuid,uuid,integer,text,integer,text)'::regprocedure, false),
        ('public.cst_cut_window(uuid,uuid,boolean)'::regprocedure, false)
    ) AS rules(signature, allowed)
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %I', signature, runtime_name);
        IF allowed THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', signature, runtime_name);
        END IF;
        IF has_function_privilege(runtime_name, signature, 'EXECUTE') <> allowed
           OR has_function_privilege(runtime_name, signature, 'EXECUTE WITH GRANT OPTION')
        THEN
            RAISE EXCEPTION 'Unexpected effective EXECUTE on %', signature;
        END IF;
    END LOOP;
END
$costing_grants$;
COMMIT;

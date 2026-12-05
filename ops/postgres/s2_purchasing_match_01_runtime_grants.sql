\set ON_ERROR_STOP on

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);

DO $purchasing_grants$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    runtime_role pg_roles%ROWTYPE;
    relation regclass;
    privilege text;
BEGIN
    SELECT * INTO STRICT runtime_role FROM pg_roles WHERE rolname = runtime_name;
    IF runtime_name = current_user OR NOT runtime_role.rolcanlogin OR runtime_role.rolsuper
        OR runtime_role.rolcreaterole OR runtime_role.rolcreatedb OR runtime_role.rolreplication
        OR runtime_role.rolbypassrls OR EXISTS (SELECT FROM pg_auth_members WHERE member = runtime_role.oid)
        OR has_database_privilege(runtime_name, current_database(), 'CREATE')
        OR has_schema_privilege(runtime_name, 'public', 'CREATE')
    THEN
        RAISE EXCEPTION 'The purchasing runtime role must be an independent, restricted login';
    END IF;

    FOR relation IN SELECT unnest(ARRAY[
        'public.purchasing_purchaseevidence'::regclass, 'public.purchasing_purchaseline'::regclass,
        'public.purchasing_receiptevidence'::regclass, 'public.purchasing_receiptline'::regclass,
        'public.purchasing_supplierinvoice'::regclass, 'public.purchasing_invoiceline'::regclass,
        'public.purchasing_matchdecision'::regclass, 'public.purchasing_matchallocation'::regclass
    ])
    LOOP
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

    EXECUTE format('REVOKE ALL ON FUNCTION public.purch_match_invoice(uuid,integer) FROM %I', runtime_name);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.purch_match_invoice(uuid,integer) TO %I', runtime_name);
END
$purchasing_grants$;
COMMIT;

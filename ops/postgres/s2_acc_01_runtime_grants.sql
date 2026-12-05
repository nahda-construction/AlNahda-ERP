\set ON_ERROR_STOP on

BEGIN;
SELECT set_config('erp.runtime_role', :'runtime_role', true);

DO $accounting_grants$
DECLARE
    runtime_name text := current_setting('erp.runtime_role');
    runtime_role pg_roles%ROWTYPE;
    relation regclass;
    table_readable boolean;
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

    FOR relation, table_readable IN SELECT * FROM (VALUES
        ('public.accounting_account'::regclass, true),
        ('public.accounting_costcenter'::regclass, true),
        ('public.accounting_supplierenrollment'::regclass, true),
        ('public.accounting_journaldraft'::regclass, true),
        ('public.accounting_journalrevision'::regclass, true),
        ('public.accounting_journalline'::regclass, true),
        ('public.accounting_journalaudit'::regclass, true),
        ('public.accounting_analysiswindow'::regclass, false),
        ('public.accounting_ledgerposting'::regclass, true),
        ('public.accounting_ledgerline'::regclass, true),
        ('public.accounting_suppliermovement'::regclass, true),
        ('public.accounting_postingreceipt'::regclass, true),
        ('public.accounting_reversalintent'::regclass, true),
        ('public.accounting_analysiscutoff'::regclass, true),
        ('public.accounting_cutoffposting'::regclass, true),
        ('public.accounting_cutoffpayable'::regclass, true),
        ('public.accounting_postingdependency'::regclass, false),
        ('public.accounting_directory_guard'::regclass, false),
        ('public.access_control_authorization_anchor'::regclass, false)
    ) AS rules(relation, table_readable)
    LOOP
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %I', relation, runtime_name);
        IF table_readable THEN
            EXECUTE format('GRANT SELECT ON TABLE %s TO %I', relation, runtime_name);
        END IF;
        FOREACH privilege IN ARRAY ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN']
        LOOP
            IF has_table_privilege(runtime_name, relation, privilege) OR (
                privilege IN ('INSERT', 'UPDATE', 'REFERENCES')
                AND has_any_column_privilege(runtime_name, relation, privilege)
            ) THEN
                RAISE EXCEPTION 'Unexpected effective % on %', privilege, relation;
            END IF;
        END LOOP;
        IF has_any_column_privilege(runtime_name, relation, 'SELECT') <> table_readable
           OR has_any_column_privilege(runtime_name, relation, 'SELECT WITH GRANT OPTION')
        THEN
            RAISE EXCEPTION 'Unexpected effective SELECT on %', relation;
        END IF;
    END LOOP;

    FOR signature, allowed IN SELECT * FROM (VALUES
        ('public.acc_prepare(uuid,uuid,uuid,integer,integer,text,jsonb,jsonb)'::regprocedure, true),
        ('public.acc_submit(uuid,integer,integer)'::regprocedure, true),
        ('public.acc_review(uuid,integer,integer,boolean,text)'::regprocedure, true),
        ('public.acc_withdraw(uuid,integer,integer,text)'::regprocedure, true),
        ('public.acc_post(uuid,integer,integer,uuid)'::regprocedure, true),
        ('public.acc_approve_and_post(uuid,integer,integer,uuid)'::regprocedure, true),
        ('public.acc_receipt(uuid,integer)'::regprocedure, true),
        ('public.acc_prepare_reversal(uuid,integer,date,text,text)'::regprocedure, true),
        ('public.acc_lock_report_access(integer)'::regprocedure, true),
        ('public.erp_lock_authorization()'::regprocedure, false),
        ('public.erp_serialize_authorization_change()'::regprocedure, false),
        ('public.acc_lock_company_calendar(uuid)'::regprocedure, false),
        ('public.acc_lock_company_windows(uuid)'::regprocedure, false),
        ('public.acc_guard_analysis_window()'::regprocedure, false),
        ('public.acc_create_cutoff(uuid)'::regprocedure, false),
        ('public.acc_close_company_window(uuid)'::regprocedure, false),
        ('public.acc_register_posting_dependency(uuid,text,text)'::regprocedure, false),
        ('public.acc_block_fixed_report_change()'::regprocedure, false),
        ('public.acc_guard_cutoff_creation()'::regprocedure, false),
        ('public.acc_verify_cutoff_complete()'::regprocedure, false),
        ('public.acc_guard_cutoff_member()'::regprocedure, false),
        ('public.acc_seal_cutoff()'::regprocedure, false),
        ('public.acc_guard_posting_dependency()'::regprocedure, false),
        ('public.acc_open_posting_window(uuid,date)'::regprocedure, false),
        ('public.acc_check_reversal(uuid,date)'::regprocedure, false),
        ('public.acc_validate_base_revision(uuid)'::regprocedure, false),
        ('public.acc_verify_posting_trigger()'::regprocedure, false),
        ('public.acc_verify_posted_journal_trigger()'::regprocedure, false),
        ('public.acc_assert_posting_complete(uuid)'::regprocedure, false),
        ('public.acc_immutable_posted_row()'::regprocedure, false),
        ('public.acc_guard_ledger_append()'::regprocedure, false),
        ('public.acc_protect_posted_source()'::regprocedure, false),
        ('public.acc_keep_reversal_revision()'::regprocedure, false),
        ('public.acc_post_locked(uuid,integer,integer,uuid,boolean)'::regprocedure, false),
        ('public.acc_directory_immutable_identity()'::regprocedure, false),
        ('public.acc_directory_account_hierarchy()'::regprocedure, false),
        ('public.acc_has_permission(integer,text)'::regprocedure, false),
        ('public.acc_lock_review_permission(integer,text)'::regprocedure, false),
        ('public.acc_capture_approval_evidence()'::regprocedure, false),
        ('public.acc_mark_approval_witnessed()'::regprocedure, false),
        ('public.acc_authorize_preposting(integer,uuid,uuid,text,text)'::regprocedure, false),
        ('public.acc_sample_amount(text)'::regprocedure, false),
        ('public.acc_require_supplier(uuid,uuid)'::regprocedure, false),
        ('public.acc_validate_sample_line(uuid,uuid,uuid,text,jsonb)'::regprocedure, false),
        ('public.acc_revision_fingerprint(uuid)'::regprocedure, false),
        ('public.acc_validate_frozen_revision(uuid)'::regprocedure, false),
        ('public.acc_record_draft_event(uuid,uuid,integer,text,text)'::regprocedure, false),
        ('public.acc_lock_current_draft(uuid,integer,integer,text,text)'::regprocedure, false)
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
$accounting_grants$;
COMMIT;

-- The dedicated synthetic project is reserved for this sample. Company-only
-- entries for its registered supplier are also ambiguous and held.
CREATE FUNCTION public.acc_protect_service_sample()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Synthetic accrual reservations are permanent' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF (to_jsonb(NEW) - 'active') IS DISTINCT FROM (to_jsonb(OLD) - 'active') THEN
            RAISE EXCEPTION 'Only the service permission can change' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    -- Setup is performed before opening this isolated database to clients.
    PERFORM public.acc_lock_company_windows(NEW.company_id);
    IF btrim(NEW.payable_reference) = '' OR NEW.expense_id = NEW.payable_id
       OR NOT EXISTS (
            SELECT 1 FROM public.costing_serviceaccrualcandidate AS candidate
            JOIN public.costing_costeffect AS effect ON effect.id = candidate.effect_id
            JOIN public.costing_servicescope AS scope ON scope.id = effect.scope_id
            JOIN public.accounting_analysiswindow AS period ON period.id = NEW.window_id
            JOIN public.projects_worknode AS node ON node.id = NEW.work_node_id
            JOIN public.accounting_supplierenrollment AS vendor
              ON vendor.company_id = NEW.company_id AND vendor.party_id = NEW.supplier_id AND vendor.active
            JOIN public.accounting_account AS debit ON debit.id = NEW.expense_id AND debit.company_id = NEW.company_id
            JOIN public.accounting_account AS credit ON credit.id = NEW.payable_id AND credit.company_id = NEW.company_id
            WHERE candidate.effect_id = NEW.candidate_id AND scope.project_id = NEW.project_id
              AND effect.amount = 1000.00 AND period.company_id = NEW.company_id
              AND period.starts_on <= effect.performance_date AND effect.performance_date < period.ends_on
              AND node.project_id = NEW.project_id AND node.node_type <> 'SCOPE'
              AND debit.code = 'T-510' AND credit.code = 'T-210'
       ) OR EXISTS (
            SELECT 1 FROM public.accounting_suppliermovement AS movement
            WHERE movement.company_id = NEW.company_id
              AND (movement.project_id = NEW.project_id
                   OR (movement.project_id IS NULL AND movement.supplier_id = NEW.supplier_id))
       ) THEN
        RAISE EXCEPTION 'Synthetic accrual sample is unproven or overlaps existing history' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_protect_service_sample
BEFORE INSERT OR UPDATE OR DELETE ON public.accounting_serviceaccrualsample
FOR EACH ROW EXECUTE FUNCTION public.acc_protect_service_sample();

CREATE TRIGGER acc_fixed_service_witness
BEFORE UPDATE OR DELETE ON public.accounting_serviceaccrualwitness
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();

CREATE TRIGGER acc_fixed_service_claim
BEFORE UPDATE OR DELETE ON public.accounting_serviceaccrualclaim
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();

CREATE FUNCTION public.acc_assert_service_witness(target_sample uuid, target_revision uuid)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM public.accounting_serviceaccrualsample AS sample
        JOIN public.costing_costeffect AS effect ON effect.id = sample.candidate_id
        JOIN public.accounting_journalrevision AS version ON version.id = target_revision
        JOIN public.accounting_journaldraft AS journal ON journal.id = version.journal_id
        JOIN public.accounting_journalaudit AS audit ON audit.revision_id = version.id AND audit.journal_id = journal.id
        WHERE sample.candidate_id = target_sample AND journal.company_id = sample.company_id
          AND journal.project_id = sample.project_id AND journal.revision = version.number
          AND journal.status IN ('APPROVED', 'POSTED') AND journal.approved_fingerprint = version.fingerprint
          AND audit.event = 'APPROVED' AND audit.approval_witnessed AND audit.actor_id = journal.approved_by_id
          AND version.supplier_id = sample.supplier_id AND version.payable_reference = sample.payable_reference
          AND version.service_date = effect.performance_date
          AND EXISTS (
              SELECT FROM public.accounting_analysiswindow AS period WHERE period.id = sample.window_id
                AND period.starts_on <= version.entry_date AND version.entry_date < period.ends_on
          )
          AND version.rule_version = 'S2-CST-ACC-01/v1'
          AND version.fingerprint = public.acc_revision_fingerprint(version.id)
          AND NOT EXISTS (SELECT FROM public.accounting_reversalintent WHERE journal_id = journal.id)
          AND (SELECT count(*) FROM public.accounting_journalline WHERE revision_id = version.id) = 2
          AND EXISTS (
              SELECT FROM public.accounting_journalline AS line
              WHERE line.revision_id = version.id AND line.side = 'DEBIT' AND line.currency = 'EGP'
                AND line.amount = effect.amount AND line.account_id = sample.expense_id
                AND line.project_id = sample.project_id AND line.work_node_id = sample.work_node_id
                AND line.cost_element = 'SERVICE'
          ) AND EXISTS (
              SELECT FROM public.accounting_journalline AS line
              WHERE line.revision_id = version.id AND line.side = 'CREDIT' AND line.currency = 'EGP'
                AND line.amount = effect.amount AND line.account_id = sample.payable_id
                AND line.project_id = sample.project_id AND line.vendor_id = sample.supplier_id
                AND line.payable_reference = sample.payable_reference
          )
    ) THEN
        RAISE EXCEPTION 'Approved journal does not match the service recognition evidence' USING ERRCODE = '22023';
    END IF;
END
$$;

CREATE FUNCTION public.acc_bind_service_witness(
    target_sample uuid, source_hash text, target_journal uuid, actor_id integer, expected_revision integer
)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    journal public.accounting_journaldraft%ROWTYPE;
    version public.accounting_journalrevision%ROWTYPE;
BEGIN
    -- This is an explicit new attestation by the human approver.
    PERFORM public.erp_lock_authorization();
    journal := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_review', 'MANAGER');
    SELECT * INTO STRICT version FROM public.accounting_journalrevision
    WHERE journal_id = target_journal AND number = expected_revision;
    IF journal.status <> 'APPROVED' OR journal.approved_by_id IS DISTINCT FROM actor_id
       OR NOT EXISTS (
           SELECT FROM public.costing_serviceaccrualcandidate AS source
           WHERE source.effect_id = target_sample AND source.source_fingerprint = source_hash
       ) THEN
        RAISE EXCEPTION 'Service recognition requires the authorised approver and exact source' USING ERRCODE = '42501';
    END IF;
    PERFORM public.acc_assert_service_witness(target_sample, version.id);
    INSERT INTO public.accounting_serviceaccrualwitness
        (sample_id, revision_id, approver_id, source_fingerprint, journal_fingerprint, witnessed_at)
    VALUES (target_sample, version.id, actor_id, source_hash, version.fingerprint, clock_timestamp())
    ON CONFLICT (sample_id) DO NOTHING;
    IF NOT EXISTS (
        SELECT FROM public.accounting_serviceaccrualwitness AS witness
        WHERE witness.sample_id = target_sample AND witness.revision_id = version.id
          AND witness.approver_id = actor_id AND witness.source_fingerprint = source_hash
          AND witness.journal_fingerprint = version.fingerprint
    ) THEN
        RAISE EXCEPTION 'The sample is already bound to different approved content' USING ERRCODE = '23505';
    END IF;
    RETURN version.id;
END
$$;

CREATE FUNCTION public.acc_claim_service_accrual()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    selected public.accounting_serviceaccrualsample%ROWTYPE;
    binding public.accounting_serviceaccrualwitness%ROWTYPE;
BEGIN
    -- Existing posting and reversal append paths already hold the company
    -- calendar. Read the sample after that lock, in the same transaction.
    SELECT sample.* INTO selected
    FROM public.accounting_journaldraft AS journal
    JOIN public.accounting_journalrevision AS version ON version.id = NEW.revision_id
    JOIN public.accounting_serviceaccrualsample AS sample
      ON sample.company_id = journal.company_id
     AND (sample.project_id = journal.project_id
          OR (journal.project_id IS NULL AND sample.supplier_id = version.supplier_id))
    WHERE journal.id = NEW.journal_id
    ORDER BY sample.candidate_id LIMIT 1 FOR SHARE OF sample;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    SELECT * INTO binding FROM public.accounting_serviceaccrualwitness WHERE sample_id = selected.candidate_id;
    IF NOT FOUND OR binding.revision_id IS DISTINCT FROM NEW.revision_id
       OR NEW.window_id IS DISTINCT FROM selected.window_id OR NEW.reversal_of_id IS NOT NULL THEN
        RAISE EXCEPTION 'Synthetic service sample is held without its exact recognition binding'
            USING ERRCODE = '23514';
    END IF;
    PERFORM public.acc_assert_service_witness(selected.candidate_id, NEW.revision_id);
    INSERT INTO public.accounting_serviceaccrualclaim (sample_id, posting_id)
    VALUES (selected.candidate_id, NEW.id);
    RETURN NULL;
END
$$;

CREATE TRIGGER acc_claim_service_accrual
AFTER INSERT ON public.accounting_ledgerposting
FOR EACH ROW EXECUTE FUNCTION public.acc_claim_service_accrual();

CREATE FUNCTION public.acc_post_service_accrual(target_sample uuid, source_hash text, journal_hash text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    sample public.accounting_serviceaccrualsample%ROWTYPE;
    binding public.accounting_serviceaccrualwitness%ROWTYPE;
    journal public.accounting_journaldraft%ROWTYPE;
    version public.accounting_journalrevision%ROWTYPE;
    previous_receipt uuid;
    period uuid;
BEGIN
    -- This login is distinct from every ordinary Django actor and cannot
    -- choose either the audit user or the organisation dimensions.
    IF NOT EXISTS (
        SELECT FROM public.accounting_serviceaccrualsample AS registered
        WHERE registered.candidate_id = target_sample AND registered.login_name = session_user
    ) THEN
        RAISE EXCEPTION 'Service login is not enrolled for this sample' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO binding FROM public.accounting_serviceaccrualwitness WHERE sample_id = target_sample;
    IF NOT FOUND OR source_hash IS DISTINCT FROM binding.source_fingerprint
       OR journal_hash IS DISTINCT FROM binding.journal_fingerprint THEN
        RAISE EXCEPTION 'Exact service recognition witness required' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO STRICT version FROM public.accounting_journalrevision WHERE id = binding.revision_id;
    SELECT * INTO STRICT journal FROM public.accounting_journaldraft WHERE id = version.journal_id FOR UPDATE;
    PERFORM 1 FROM public.projects_party
    WHERE id = journal.company_id AND active AND identity_kind = 'COMPANY' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Service company unavailable' USING ERRCODE = '42501';
    END IF;
    PERFORM 1 FROM public.projects_project WHERE id = journal.project_id AND status = 'ACTIVE' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Service project unavailable' USING ERRCODE = '42501';
    END IF;
    PERFORM public.acc_lock_company_windows(journal.company_id);
    SELECT * INTO STRICT sample FROM public.accounting_serviceaccrualsample
    WHERE candidate_id = target_sample FOR SHARE;
    IF NOT sample.active OR NOT EXISTS (
        SELECT FROM pg_roles AS role
        WHERE role.oid = sample.login_oid AND role.rolname = session_user
          AND role.rolcanlogin AND NOT (role.rolsuper OR role.rolcreaterole OR role.rolcreatedb
                                     OR role.rolreplication OR role.rolbypassrls OR role.rolinherit)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = role.oid)
          AND NOT has_function_privilege(role.oid, 'public.acc_post(uuid,integer,integer,uuid)', 'EXECUTE')
          AND NOT has_function_privilege(role.oid, 'public.acc_review(uuid,integer,integer,boolean,text)', 'EXECUTE')
          AND NOT has_function_privilege(role.oid, 'public.acc_bind_service_witness(uuid,text,uuid,integer,integer)', 'EXECUTE')
          AND NOT has_function_privilege(role.oid, 'public.cst_post(uuid,integer,integer,uuid,text,jsonb)', 'EXECUTE')
          AND NOT has_schema_privilege(role.oid, 'public', 'CREATE')
          AND NOT has_database_privilege(role.oid, current_database(), 'CREATE')
    ) THEN
        RAISE EXCEPTION 'Service permission is absent or revoked' USING ERRCODE = '42501';
    END IF;
    PERFORM 1 FROM public.auth_user AS actor
    WHERE actor.id = sample.service_actor_id AND NOT (actor.is_active OR actor.is_staff OR actor.is_superuser)
      AND actor.password LIKE '!%' FOR SHARE;
    IF NOT FOUND OR sample.service_actor_id IN (journal.created_by_id, journal.approved_by_id) THEN
        RAISE EXCEPTION 'Service audit identity is not a dedicated disabled user' USING ERRCODE = '42501';
    END IF;
    PERFORM public.acc_assert_service_witness(target_sample, version.id);
    SELECT receipt.id INTO previous_receipt
    FROM public.accounting_serviceaccrualclaim AS claim
    JOIN public.accounting_postingreceipt AS receipt ON receipt.posting_id = claim.posting_id
    WHERE claim.sample_id = target_sample;
    IF FOUND THEN
        RETURN previous_receipt;
    END IF;
    PERFORM public.acc_validate_frozen_revision(version.id);
    period := public.acc_open_posting_window(sample.company_id, version.entry_date);
    IF period IS DISTINCT FROM sample.window_id THEN
        RAISE EXCEPTION 'Witnessed accounting period unavailable' USING ERRCODE = '22023';
    END IF;
    RETURN public.acc_commit_posting_bundle(journal, version, sample.service_actor_id, target_sample, false, NULL, period);
END
$$;

REVOKE ALL ON FUNCTION
    public.acc_protect_service_sample(),
    public.acc_assert_service_witness(uuid, uuid),
    public.acc_bind_service_witness(uuid, text, uuid, integer, integer),
    public.acc_claim_service_accrual(),
    public.acc_post_service_accrual(uuid, text, text)
FROM PUBLIC;
REVOKE ALL ON TABLE public.accounting_serviceaccrualsample, public.accounting_serviceaccrualwitness,
    public.accounting_serviceaccrualclaim FROM PUBLIC;

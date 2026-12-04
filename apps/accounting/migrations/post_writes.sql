CREATE FUNCTION public.acc_open_posting_window(company uuid, effective_day date)
RETURNS uuid
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    selected uuid;
BEGIN
    PERFORM public.acc_lock_company_windows(company);
    SELECT period.id INTO selected
    FROM public.accounting_analysiswindow AS period
    WHERE period.company_id = company AND period.starts_on <= effective_day AND effective_day < period.ends_on
      AND NOT period.closed
      AND (SELECT count(*) FROM public.accounting_analysiswindow AS overlapping
           WHERE overlapping.company_id = company
             AND overlapping.starts_on <= effective_day AND effective_day < overlapping.ends_on) = 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Entry date does not match a unique open sample window' USING ERRCODE = '22023';
    END IF;
    RETURN selected;
END
$$;

CREATE FUNCTION public.acc_check_reversal(original_posting uuid, effective_day date)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    original public.accounting_ledgerposting%ROWTYPE;
BEGIN
    SELECT * INTO original FROM public.accounting_ledgerposting
    WHERE id = original_posting FOR NO KEY UPDATE;
    IF NOT FOUND OR original.reversal_of_id IS NOT NULL
       OR NOT coalesce(effective_day BETWEEN original.entry_date AND DATE '9999-12-31', false)
       OR EXISTS (SELECT 1 FROM public.accounting_ledgerposting WHERE reversal_of_id = original_posting)
       OR EXISTS (SELECT 1 FROM public.accounting_postingdependency WHERE posting_id = original_posting)
    THEN
        RAISE EXCEPTION 'Original posting is not available for full reversal' USING ERRCODE = '22023';
    END IF;
    PERFORM account.id
    FROM public.accounting_account AS account
    JOIN public.accounting_ledgerline AS line ON line.account_id = account.id
    WHERE line.posting_id = original_posting
    ORDER BY account.id FOR SHARE OF account;
    IF EXISTS (
        SELECT 1 FROM public.accounting_ledgerline AS line
        JOIN public.accounting_account AS account ON account.id = line.account_id
        WHERE line.posting_id = original_posting AND NOT (account.active AND account.posting)
    ) THEN
        RAISE EXCEPTION 'A historical account is unavailable for reversal' USING ERRCODE = '22023';
    END IF;
END
$$;

ALTER FUNCTION public.acc_validate_frozen_revision(uuid) RENAME TO acc_validate_base_revision;

CREATE FUNCTION public.acc_validate_frozen_revision(target_revision uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    version public.accounting_journalrevision%ROWTYPE;
    draft public.accounting_journaldraft%ROWTYPE;
    original public.accounting_ledgerposting%ROWTYPE;
BEGIN
    SELECT * INTO STRICT version FROM public.accounting_journalrevision WHERE id = target_revision;
    SELECT * INTO STRICT draft FROM public.accounting_journaldraft WHERE id = version.journal_id;
    SELECT prior.* INTO original
    FROM public.accounting_reversalintent AS intent
    JOIN public.accounting_ledgerposting AS prior ON prior.id = intent.original_id
    WHERE intent.journal_id = draft.id;

    IF NOT FOUND THEN
        PERFORM public.acc_lock_company_windows(draft.company_id);
        PERFORM public.acc_validate_base_revision(target_revision);
        RETURN;
    END IF;

    PERFORM public.acc_check_reversal(original.id, version.entry_date);
    PERFORM public.acc_open_posting_window(draft.company_id, version.entry_date);
    IF public.acc_revision_fingerprint(target_revision) IS DISTINCT FROM version.fingerprint
       OR EXISTS (
            (SELECT to_jsonb(line.*) - ARRAY['id', 'revision_id']
             FROM public.accounting_journalline AS line WHERE line.revision_id = original.revision_id
             EXCEPT ALL
             SELECT to_jsonb(line.*) - ARRAY['id', 'revision_id']
             FROM public.accounting_journalline AS line WHERE line.revision_id = target_revision)
            UNION ALL
            (SELECT to_jsonb(line.*) - ARRAY['id', 'revision_id']
             FROM public.accounting_journalline AS line WHERE line.revision_id = target_revision
             EXCEPT ALL
             SELECT to_jsonb(line.*) - ARRAY['id', 'revision_id']
             FROM public.accounting_journalline AS line WHERE line.revision_id = original.revision_id)
       )
    THEN
        RAISE EXCEPTION 'Reversal must preserve the original amounts and dimensions' USING ERRCODE = '22023';
    END IF;
END
$$;

CREATE FUNCTION public.acc_prepare_reversal(
    original_post uuid, actor_id integer, entry_day date, reason text, voucher text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    original public.accounting_ledgerposting%ROWTYPE;
    original_journal public.accounting_journaldraft%ROWTYPE;
    new_journal uuid := gen_random_uuid();
    new_revision uuid := gen_random_uuid();
BEGIN
    PERFORM public.erp_lock_authorization();
    SELECT * INTO original FROM public.accounting_ledgerposting WHERE id = original_post;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Posting unavailable' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO STRICT original_journal FROM public.accounting_journaldraft WHERE id = original.journal_id;
    PERFORM public.acc_authorize_preposting(
        actor_id, original_journal.company_id, original_journal.project_id, 'acc_prepare', 'OPERATOR'
    );
    IF coalesce(length(btrim(reason)), 0) NOT BETWEEN 1 AND 500
       OR coalesce(length(btrim(voucher)), 0) NOT BETWEEN 1 AND 160
    THEN
        RAISE EXCEPTION 'A distinct reversal voucher and reason are required' USING ERRCODE = '22023';
    END IF;
    PERFORM public.acc_check_reversal(original.id, entry_day);
    PERFORM public.acc_open_posting_window(original_journal.company_id, entry_day);

    INSERT INTO public.accounting_journaldraft (
        id, company_id, project_id, created_by_id, kind, voucher_reference, status,
        revision, approved_by_id, approved_fingerprint, created_at
    ) VALUES (
        new_journal, original_journal.company_id, original_journal.project_id, actor_id,
        'SUPPLIER_ACCRUAL', btrim(voucher), 'DRAFT', 1, NULL, '', clock_timestamp()
    );
    INSERT INTO public.accounting_journalrevision (
        id, journal_id, number, document_date, entry_date, service_date, accepted_on, evidence_reference,
        supplier_id, payable_reference, recognition_reason, rule_version, fingerprint
    )
    SELECT new_revision, new_journal, 1, entry_day, entry_day, version.service_date, version.accepted_on,
           version.evidence_reference, version.supplier_id, version.payable_reference,
           btrim(reason), version.rule_version, repeat('0', 64)
    FROM public.accounting_journalrevision AS version WHERE version.id = original.revision_id;
    INSERT INTO public.accounting_journalline (
        id, revision_id, position, account_id, side, currency, amount, project_id, center_id, work_node_id,
        vendor_id, cost_element, payable_reference, account_code, account_name, center_code, center_name,
        work_node_code, work_node_name, vendor_code, vendor_name
    )
    SELECT gen_random_uuid(), new_revision, position, account_id, side, currency, amount, project_id, center_id,
           work_node_id, vendor_id, cost_element, payable_reference, account_code, account_name,
           center_code, center_name, work_node_code, work_node_name, vendor_code, vendor_name
    FROM public.accounting_journalline WHERE revision_id = original.revision_id;

    INSERT INTO public.accounting_reversalintent (id, journal_id, original_id, reason)
    VALUES (gen_random_uuid(), new_journal, original.id, btrim(reason));
    UPDATE public.accounting_journalrevision
    SET fingerprint = public.acc_revision_fingerprint(new_revision) WHERE id = new_revision;
    PERFORM public.acc_record_draft_event(new_journal, new_revision, actor_id, 'PREPARED', btrim(reason));
    RETURN new_journal;
END
$$;

CREATE FUNCTION public.acc_post_locked(
    target_journal uuid, actor_id integer, expected_revision integer, request_key uuid, approve_together boolean
)
RETURNS uuid
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
    version public.accounting_journalrevision%ROWTYPE;
    prior_receipt public.accounting_postingreceipt%ROWTYPE;
    original uuid;
    period uuid;
    new_posting uuid := gen_random_uuid();
    new_receipt uuid := gen_random_uuid();
BEGIN
    PERFORM public.erp_lock_authorization();
    draft := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_post', 'MANAGER');
    IF draft.created_by_id = actor_id THEN
        RAISE EXCEPTION 'The maker cannot post their draft' USING ERRCODE = '42501';
    END IF;
    IF approve_together THEN
        PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_review', 'MANAGER');
    END IF;
    IF request_key IS NULL OR approve_together IS NULL THEN
        RAISE EXCEPTION 'Posting requires a request key and defined mode' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO STRICT version FROM public.accounting_journalrevision
    WHERE journal_id = draft.id AND number = expected_revision;

    SELECT * INTO prior_receipt FROM public.accounting_postingreceipt AS receipt
    WHERE receipt.actor_id = acc_post_locked.actor_id AND receipt.key = request_key;
    IF FOUND THEN
        IF prior_receipt.fingerprint = version.fingerprint AND prior_receipt.combined = approve_together
           AND EXISTS (SELECT 1 FROM public.accounting_ledgerposting AS effect
                       WHERE effect.id = prior_receipt.posting_id AND effect.journal_id = draft.id) THEN
            RETURN prior_receipt.id;
        END IF;
        RAISE EXCEPTION 'Posting key belongs to different content or mode' USING ERRCODE = '23505';
    END IF;

    IF approve_together THEN
        IF draft.status <> 'SUBMITTED' THEN
            RAISE EXCEPTION 'Combined posting requires a submitted revision' USING ERRCODE = '40001';
        END IF;
        PERFORM public.acc_review(draft.id, actor_id, expected_revision, true, '');
        SELECT * INTO STRICT draft FROM public.accounting_journaldraft WHERE id = target_journal;
    ELSIF draft.status <> 'APPROVED' OR draft.approved_by_id = actor_id THEN
        IF draft.status = 'APPROVED' AND draft.approved_by_id = actor_id THEN
            RAISE EXCEPTION 'Split posting requires a distinct publisher' USING ERRCODE = '42501';
        END IF;
        RAISE EXCEPTION 'Split posting requires an approved revision' USING ERRCODE = '40001';
    END IF;
    IF draft.approved_fingerprint IS DISTINCT FROM version.fingerprint OR NOT EXISTS (
        SELECT 1 FROM public.accounting_journalaudit AS audit
        WHERE audit.journal_id = draft.id AND audit.revision_id = version.id
          AND audit.actor_id = draft.approved_by_id AND audit.event = 'APPROVED' AND audit.approval_witnessed
    ) THEN
        RAISE EXCEPTION 'Approved revision has no matching recorded authority evidence' USING ERRCODE = '22023';
    END IF;

    PERFORM public.acc_validate_frozen_revision(version.id);
    SELECT original_id INTO original FROM public.accounting_reversalintent WHERE journal_id = draft.id;
    period := public.acc_open_posting_window(draft.company_id, version.entry_date);
    INSERT INTO public.accounting_ledgerposting (
        id, journal_id, revision_id, window_id, posted_by_id, entry_date, posted_at, reversal_of_id
    ) VALUES (
        new_posting, draft.id, version.id, period, actor_id, version.entry_date, clock_timestamp(), original
    );
    INSERT INTO public.accounting_ledgerline (
        id, posting_id, source_line_id, position, account_id, currency, side, amount
    )
    SELECT gen_random_uuid(), new_posting, source.id, source.position, source.account_id, source.currency,
           CASE WHEN original IS NULL THEN source.side
                WHEN source.side = 'DEBIT' THEN 'CREDIT' ELSE 'DEBIT' END, source.amount
    FROM public.accounting_journalline AS source WHERE source.revision_id = version.id;

    INSERT INTO public.accounting_suppliermovement (
        id, ledger_line_id, company_id, project_id, supplier_id, account_id, currency, signed_amount, payable_reference
    )
    SELECT gen_random_uuid(), line.id, draft.company_id, source.project_id, source.vendor_id, line.account_id,
           line.currency, CASE WHEN line.side = 'CREDIT' THEN line.amount ELSE -line.amount END,
           source.payable_reference
    FROM public.accounting_ledgerline AS line
    JOIN public.accounting_journalline AS source ON source.id = line.source_line_id
    WHERE line.posting_id = new_posting AND source.account_code = 'T-210';

    INSERT INTO public.accounting_postingreceipt (id, posting_id, actor_id, key, fingerprint, combined)
    VALUES (new_receipt, new_posting, actor_id, request_key, version.fingerprint, approve_together);
    PERFORM public.acc_record_draft_event(draft.id, version.id, actor_id, 'POSTED', '');
    UPDATE public.accounting_journaldraft SET status = 'POSTED' WHERE id = draft.id;
    RETURN new_receipt;
END
$$;

CREATE FUNCTION public.acc_post(target_journal uuid, actor_id integer, expected_revision integer, request_key uuid)
RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT public.acc_post_locked(target_journal, actor_id, expected_revision, request_key, false)
$$;

CREATE FUNCTION public.acc_approve_and_post(
    target_journal uuid, actor_id integer, expected_revision integer, request_key uuid
)
RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
    SELECT public.acc_post_locked(target_journal, actor_id, expected_revision, request_key, true)
$$;

CREATE FUNCTION public.acc_receipt(target_receipt uuid, actor_id integer)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
BEGIN
    PERFORM public.erp_lock_authorization();
    SELECT journal.* INTO draft
    FROM public.accounting_postingreceipt AS receipt
    JOIN public.accounting_ledgerposting AS effect ON effect.id = receipt.posting_id
    JOIN public.accounting_journaldraft AS journal ON journal.id = effect.journal_id
    WHERE receipt.id = target_receipt;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Posting receipt unavailable' USING ERRCODE = '42501';
    END IF;
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_post', 'MANAGER');
    RETURN target_receipt;
END
$$;

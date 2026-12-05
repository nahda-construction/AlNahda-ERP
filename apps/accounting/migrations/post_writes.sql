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
    PERFORM public.acc_lock_company_windows((
        SELECT journal.company_id FROM public.accounting_journaldraft AS journal WHERE journal.id = original.journal_id
    ));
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
        PERFORM account.id FROM public.accounting_account AS account
        JOIN public.accounting_journalline AS line ON line.account_id = account.id
        WHERE line.revision_id = target_revision ORDER BY account.id FOR SHARE OF account;
        PERFORM center.id FROM public.accounting_costcenter AS center
        JOIN public.accounting_journalline AS line ON line.center_id = center.id
        WHERE line.revision_id = target_revision ORDER BY center.id FOR SHARE OF center;
        PERFORM node.id FROM public.projects_worknode AS node
        JOIN public.accounting_journalline AS line ON line.work_node_id = node.id
        WHERE line.revision_id = target_revision ORDER BY node.id FOR SHARE OF node;
        PERFORM enrollment.id FROM public.accounting_supplierenrollment AS enrollment
        JOIN public.projects_party AS supplier ON supplier.id = enrollment.party_id
        WHERE enrollment.company_id = draft.company_id AND enrollment.party_id = version.supplier_id
        FOR SHARE OF enrollment, supplier;
        PERFORM public.acc_validate_base_revision(target_revision);
        RETURN;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM public.accounting_journaldraft AS source_journal
        WHERE source_journal.id = original.journal_id AND source_journal.company_id = draft.company_id
          AND source_journal.project_id IS NOT DISTINCT FROM draft.project_id
    ) THEN
        RAISE EXCEPTION 'Reversal source is outside the journal scope' USING ERRCODE = '23514';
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
    actor_role text;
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
    IF draft.project_id IS NOT NULL THEN
        SELECT membership.role INTO actor_role
        FROM public.access_control_projectaccess AS membership
        WHERE membership.user_id = actor_id AND membership.project_id = draft.project_id AND membership.active
        ORDER BY membership.id LIMIT 1;
    END IF;
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_view', actor_role);
    RETURN target_receipt;
END
$$;

CREATE FUNCTION public.acc_assert_posting_complete(posting_id uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    effect public.accounting_ledgerposting%ROWTYPE;
    journal public.accounting_journaldraft%ROWTYPE;
    version public.accounting_journalrevision%ROWTYPE;
    line_count bigint;
    total_debits numeric;
    total_credits numeric;
BEGIN
    SELECT * INTO STRICT effect FROM public.accounting_ledgerposting WHERE id = posting_id;
    SELECT * INTO STRICT journal FROM public.accounting_journaldraft WHERE id = effect.journal_id;
    SELECT * INTO STRICT version FROM public.accounting_journalrevision WHERE id = effect.revision_id;

    IF journal.status <> 'POSTED' OR version.journal_id <> journal.id OR version.number <> journal.revision
       OR effect.entry_date <> version.entry_date OR effect.posted_by_id = journal.created_by_id
       OR public.acc_revision_fingerprint(version.id) IS DISTINCT FROM version.fingerprint
       OR journal.approved_fingerprint IS DISTINCT FROM version.fingerprint
       OR NOT EXISTS (
           SELECT 1 FROM public.accounting_journalaudit AS audit
           WHERE audit.journal_id = journal.id AND audit.revision_id = version.id
             AND audit.event = 'APPROVED' AND audit.actor_id = journal.approved_by_id AND audit.approval_witnessed
       )
       OR (
           SELECT count(*) FROM public.accounting_journalaudit AS audit
           WHERE audit.journal_id = journal.id AND audit.revision_id = version.id
             AND audit.event = 'POSTED' AND audit.actor_id = effect.posted_by_id
       ) <> 1
       OR NOT EXISTS (
           SELECT 1 FROM public.accounting_postingreceipt AS receipt
           WHERE receipt.posting_id = effect.id AND receipt.actor_id = effect.posted_by_id
             AND receipt.fingerprint = version.fingerprint
             AND receipt.combined = (journal.approved_by_id = effect.posted_by_id)
       )
       OR NOT EXISTS (
           SELECT 1 FROM public.accounting_analysiswindow AS period
           WHERE period.id = effect.window_id AND period.company_id = journal.company_id
             AND period.starts_on <= effect.entry_date AND effect.entry_date < period.ends_on
       )
       OR effect.reversal_of_id IS DISTINCT FROM (
           SELECT intent.original_id FROM public.accounting_reversalintent AS intent
           WHERE intent.journal_id = journal.id
       )
    THEN
        RAISE EXCEPTION 'Posted journal, authorization, audit, period or receipt is incomplete'
            USING ERRCODE = '23514', CONSTRAINT = 'acc_posting_complete';
    END IF;

    SELECT count(*), sum(line.amount) FILTER (WHERE line.side = 'DEBIT'),
           sum(line.amount) FILTER (WHERE line.side = 'CREDIT')
    INTO line_count, total_debits, total_credits
    FROM public.accounting_ledgerline AS line WHERE line.posting_id = effect.id;
    IF line_count NOT BETWEEN 2 AND 1000 OR total_debits IS NULL OR total_credits IS NULL
       OR total_debits <> total_credits OR total_debits > 100000000000000
       OR line_count <> (SELECT count(*) FROM public.accounting_journalline WHERE revision_id = version.id)
       OR EXISTS (
           SELECT 1 FROM public.accounting_ledgerline AS line
           JOIN public.accounting_journalline AS source ON source.id = line.source_line_id
           LEFT JOIN public.accounting_suppliermovement AS movement ON movement.ledger_line_id = line.id
           WHERE line.posting_id = effect.id AND (
               source.revision_id <> version.id OR source.project_id IS DISTINCT FROM journal.project_id
               OR line.position <> source.position OR line.account_id <> source.account_id
               OR line.currency <> source.currency OR line.amount <> source.amount
               OR line.side <> CASE WHEN effect.reversal_of_id IS NULL THEN source.side
                                    WHEN source.side = 'DEBIT' THEN 'CREDIT' ELSE 'DEBIT' END
               OR (source.account_code <> 'T-210' AND movement.id IS NOT NULL)
               OR (source.account_code = 'T-210' AND (
                   movement.id IS NULL OR movement.company_id <> journal.company_id
                   OR movement.project_id IS DISTINCT FROM source.project_id
                   OR movement.supplier_id IS DISTINCT FROM source.vendor_id
                   OR source.vendor_id IS DISTINCT FROM version.supplier_id
                   OR source.payable_reference <> version.payable_reference
                   OR movement.account_id <> line.account_id OR movement.currency <> line.currency
                   OR movement.payable_reference <> source.payable_reference
                   OR movement.signed_amount <> CASE WHEN line.side = 'CREDIT' THEN line.amount ELSE -line.amount END
               ))
           )
       )
    THEN
        RAISE EXCEPTION 'Posted ledger must be balanced and match its frozen lines and supplier movement'
            USING ERRCODE = '23514', CONSTRAINT = 'acc_posting_complete';
    END IF;
END
$$;

CREATE FUNCTION public.acc_verify_posting_trigger()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.acc_assert_posting_complete(NEW.id);
    RETURN NULL;
END
$$;

CREATE FUNCTION public.acc_verify_posted_journal_trigger()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    effect_id uuid;
BEGIN
    SELECT id INTO effect_id FROM public.accounting_ledgerposting WHERE journal_id = NEW.id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Posted journal has no committed ledger bundle'
            USING ERRCODE = '23514', CONSTRAINT = 'acc_posted_journal_complete';
    END IF;
    RETURN NULL;
END
$$;

CREATE CONSTRAINT TRIGGER acc_posting_complete
AFTER INSERT ON public.accounting_ledgerposting
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.acc_verify_posting_trigger();

CREATE CONSTRAINT TRIGGER acc_posted_journal_complete
AFTER INSERT OR UPDATE ON public.accounting_journaldraft
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (NEW.status = 'POSTED')
EXECUTE FUNCTION public.acc_verify_posted_journal_trigger();

CREATE FUNCTION public.acc_immutable_posted_row()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Posted accounting records are immutable' USING ERRCODE = '23514';
END
$$;

CREATE TRIGGER acc_immutable_posting
BEFORE UPDATE OR DELETE ON public.accounting_ledgerposting
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();
CREATE TRIGGER acc_immutable_ledger_line
BEFORE UPDATE OR DELETE ON public.accounting_ledgerline
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();
CREATE TRIGGER acc_immutable_supplier_movement
BEFORE UPDATE OR DELETE ON public.accounting_suppliermovement
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();
CREATE TRIGGER acc_immutable_posting_receipt
BEFORE UPDATE OR DELETE ON public.accounting_postingreceipt
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();
CREATE TRIGGER acc_immutable_reversal_intent
BEFORE UPDATE OR DELETE ON public.accounting_reversalintent
FOR EACH ROW EXECUTE FUNCTION public.acc_immutable_posted_row();
CREATE TRIGGER acc_immutable_posted_journal
BEFORE UPDATE OR DELETE ON public.accounting_journaldraft
FOR EACH ROW WHEN (OLD.status = 'POSTED')
EXECUTE FUNCTION public.acc_immutable_posted_row();

CREATE FUNCTION public.acc_guard_ledger_append()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    closed_bundle boolean;
BEGIN
    IF TG_TABLE_NAME IN ('accounting_ledgerline', 'accounting_postingreceipt') THEN
        SELECT journal.status = 'POSTED' INTO closed_bundle
        FROM public.accounting_ledgerposting AS posting
        JOIN public.accounting_journaldraft AS journal ON journal.id = posting.journal_id
        WHERE posting.id = NEW.posting_id;
    ELSE
        SELECT journal.status = 'POSTED' INTO closed_bundle
        FROM public.accounting_ledgerline AS line
        JOIN public.accounting_ledgerposting AS posting ON posting.id = line.posting_id
        JOIN public.accounting_journaldraft AS journal ON journal.id = posting.journal_id
        WHERE line.id = NEW.ledger_line_id;
    END IF;
    IF closed_bundle IS NOT FALSE THEN
        RAISE EXCEPTION 'Ledger bundle already closed or unavailable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_no_extra_ledger_line BEFORE INSERT ON public.accounting_ledgerline
FOR EACH ROW EXECUTE FUNCTION public.acc_guard_ledger_append();
CREATE TRIGGER acc_no_extra_supplier_movement BEFORE INSERT ON public.accounting_suppliermovement
FOR EACH ROW EXECUTE FUNCTION public.acc_guard_ledger_append();
CREATE TRIGGER acc_no_extra_posting_receipt BEFORE INSERT ON public.accounting_postingreceipt
FOR EACH ROW EXECUTE FUNCTION public.acc_guard_ledger_append();

CREATE FUNCTION public.acc_protect_posted_source()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    old_revision uuid;
    new_revision uuid;
    old_journal uuid;
    new_journal uuid;
BEGIN
    IF TG_TABLE_NAME IN ('accounting_journalrevision', 'accounting_journalaudit') THEN
        IF TG_OP <> 'INSERT' THEN old_journal := OLD.journal_id; END IF;
        IF TG_OP <> 'DELETE' THEN new_journal := NEW.journal_id; END IF;
    END IF;
    IF TG_TABLE_NAME = 'accounting_journalrevision' THEN
        IF TG_OP <> 'INSERT' THEN old_revision := OLD.id; END IF;
        IF TG_OP <> 'DELETE' THEN new_revision := NEW.id; END IF;
    ELSE
        IF TG_OP <> 'INSERT' THEN old_revision := OLD.revision_id; END IF;
        IF TG_OP <> 'DELETE' THEN new_revision := NEW.revision_id; END IF;
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.accounting_ledgerposting AS posting
        JOIN public.accounting_journaldraft AS journal ON journal.id = posting.journal_id
        WHERE journal.status = 'POSTED' AND posting.revision_id IN (old_revision, new_revision)
    ) OR EXISTS (
        SELECT 1 FROM public.accounting_journaldraft AS journal
        WHERE journal.status = 'POSTED' AND journal.id IN (old_journal, new_journal)
    ) THEN
        RAISE EXCEPTION 'The source of a posted entry is immutable' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_protect_posted_revision BEFORE INSERT OR UPDATE OR DELETE ON public.accounting_journalrevision
FOR EACH ROW EXECUTE FUNCTION public.acc_protect_posted_source();
CREATE TRIGGER acc_protect_posted_source_line BEFORE INSERT OR UPDATE OR DELETE ON public.accounting_journalline
FOR EACH ROW EXECUTE FUNCTION public.acc_protect_posted_source();
CREATE TRIGGER acc_protect_posted_audit BEFORE INSERT OR UPDATE OR DELETE ON public.accounting_journalaudit
FOR EACH ROW EXECUTE FUNCTION public.acc_protect_posted_source();

CREATE FUNCTION public.acc_keep_reversal_revision()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.accounting_reversalintent AS intent WHERE intent.journal_id = NEW.journal_id)
    THEN
        RAISE EXCEPTION 'A full reversal cannot be edited into a different entry' USING ERRCODE = '22023';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_keep_reversal_revision BEFORE INSERT ON public.accounting_journalrevision
FOR EACH ROW EXECUTE FUNCTION public.acc_keep_reversal_revision();

REVOKE ALL ON FUNCTION public.acc_open_posting_window(uuid,date),
    public.acc_check_reversal(uuid,date), public.acc_validate_frozen_revision(uuid),
    public.acc_prepare_reversal(uuid,integer,date,text,text),
    public.acc_post_locked(uuid,integer,integer,uuid,boolean), public.acc_post(uuid,integer,integer,uuid),
    public.acc_approve_and_post(uuid,integer,integer,uuid), public.acc_receipt(uuid,integer),
    public.acc_assert_posting_complete(uuid), public.acc_verify_posting_trigger(),
    public.acc_verify_posted_journal_trigger(), public.acc_immutable_posted_row(),
    public.acc_guard_ledger_append(), public.acc_protect_posted_source(), public.acc_keep_reversal_revision()
FROM PUBLIC;

CREATE FUNCTION public.purch_lock_atomic_rule()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM FROM public.projects_project WHERE id = NEW.project_id FOR NO KEY UPDATE;
    PERFORM public.acc_lock_company_calendar(NEW.company_id);
    IF NOT EXISTS (
        SELECT FROM public.purchasing_supplierinvoice AS invoice WHERE invoice.id = NEW.invoice_id
          AND invoice.project_id = NEW.project_id AND invoice.supplier_id = NEW.supplier_id
    ) OR NOT EXISTS (
        SELECT FROM public.projects_party WHERE id = NEW.company_id AND identity_kind = 'COMPANY'
    ) THEN
        RAISE EXCEPTION 'Synthetic reservation does not match invoice scope' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER purch_lock_atomic_rule BEFORE INSERT ON public.purchasing_atomicinvoicerule
FOR EACH ROW EXECUTE FUNCTION public.purch_lock_atomic_rule();
CREATE TRIGGER purch_freeze_atomic_rule BEFORE UPDATE OR DELETE ON public.purchasing_atomicinvoicerule
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_atomic_posting BEFORE UPDATE OR DELETE ON public.purchasing_atomicinvoiceposting
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_fence_atomic_ledger()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    scope public.purchasing_atomicinvoicerule%ROWTYPE;
BEGIN
    SELECT rule.* INTO scope
    FROM public.accounting_journaldraft AS journal
    JOIN public.accounting_journalrevision AS version ON version.id = NEW.revision_id
    JOIN public.purchasing_atomicinvoicerule AS rule ON rule.company_id = journal.company_id
      AND rule.supplier_id = version.supplier_id
      AND (rule.project_id = journal.project_id OR journal.project_id IS NULL)
    WHERE journal.id = NEW.journal_id;
    IF FOUND AND NOT EXISTS (
        SELECT FROM public.purchasing_atomicinvoiceposting AS bridge
        JOIN public.purchasing_supplierinvoiceapproval AS approval ON approval.id = bridge.approval_id
        JOIN public.accounting_journaldraft AS journal ON journal.id = bridge.journal_id
        WHERE bridge.rule_id = scope.invoice_id AND bridge.journal_id = NEW.journal_id
          AND approval.invoice_id = scope.invoice_id AND journal.created_by_id = scope.maker_id
          AND journal.approved_by_id = approval.approver_id AND NEW.posted_by_id = scope.publisher_id
          AND NEW.window_id = scope.window_id AND NEW.reversal_of_id IS NULL
    ) THEN
        RAISE EXCEPTION 'Synthetic invoice scope requires atomic automatic posting' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER purch_fence_atomic_ledger AFTER INSERT ON public.accounting_ledgerposting
FOR EACH ROW EXECUTE FUNCTION public.purch_fence_atomic_ledger();

CREATE FUNCTION public.purch_atomic_receipt(invoice_id uuid, approval_id uuid)
RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT receipt.id
    FROM public.purchasing_atomicinvoiceposting AS bridge
    JOIN public.accounting_ledgerposting AS posting ON posting.journal_id = bridge.journal_id
    JOIN public.accounting_postingreceipt AS receipt ON receipt.posting_id = posting.id
    WHERE bridge.rule_id = $1 AND bridge.approval_id = $2;
$$;

CREATE FUNCTION public.purch_atomic_blocker(target_invoice uuid, fingerprint text, pending uuid DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    scope public.purchasing_atomicinvoicerule%ROWTYPE;
    snapshot jsonb;
BEGIN
    SELECT * INTO scope FROM public.purchasing_atomicinvoicerule WHERE invoice_id = target_invoice;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF EXISTS (SELECT FROM public.purchasing_supplierinvoiceapproval WHERE invoice_id = target_invoice AND id IS DISTINCT FROM pending)
       OR EXISTS (
           SELECT FROM public.accounting_suppliermovement AS movement WHERE movement.company_id = scope.company_id
             AND movement.supplier_id = scope.supplier_id
             AND (movement.project_id = scope.project_id OR movement.project_id IS NULL)
       ) OR EXISTS (
           SELECT FROM public.accounting_journaldraft WHERE company_id = scope.company_id
             AND kind = 'SUPPLIER_ACCRUAL' AND voucher_reference = 'PIP:' || target_invoice::text
       ) OR EXISTS (SELECT FROM public.accounting_serviceaccrualsample
                    WHERE company_id = scope.company_id AND project_id = scope.project_id
                      AND supplier_id = scope.supplier_id) THEN
        RETURN 'EXISTING_OR_AMBIGUOUS_PAYABLE';
    END IF;
    snapshot := public.purch_readiness_snapshot(target_invoice);
    IF NOT (snapshot->>'ready')::boolean THEN RETURN 'INVOICE_EVIDENCE_HELD'; END IF;
    IF scope.readiness_fingerprint IS DISTINCT FROM fingerprint
       OR fingerprint IS DISTINCT FROM snapshot->>'fingerprint' THEN RETURN 'RULE_EVIDENCE_CHANGED'; END IF;

    PERFORM FROM public.accounting_account
    WHERE id IN (scope.expense_id, scope.payable_id) ORDER BY id FOR SHARE;
    PERFORM FROM public.accounting_costcenter WHERE id = scope.center_id FOR SHARE;
    PERFORM FROM public.accounting_supplierenrollment
    WHERE company_id = scope.company_id AND party_id = scope.supplier_id FOR SHARE;
    PERFORM FROM public.projects_worknode
    WHERE id IN (SELECT source.work_node_id FROM public.purchasing_invoiceline AS line
                 JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
                 WHERE line.invoice_id = target_invoice) ORDER BY id FOR SHARE;

    IF NOT EXISTS (SELECT FROM public.accounting_analysiswindow WHERE id = scope.window_id AND NOT closed
                   AND company_id = scope.company_id AND starts_on <= scope.entry_date AND scope.entry_date < ends_on)
       OR (SELECT count(*) FROM public.accounting_analysiswindow WHERE company_id = scope.company_id
           AND starts_on <= scope.entry_date AND scope.entry_date < ends_on) <> 1 THEN
        RETURN 'POSTING_PERIOD_UNAVAILABLE';
    END IF;
    IF scope.service_date > scope.accepted_on OR scope.accepted_on > scope.entry_date
       OR scope.document_date > scope.entry_date
       OR scope.entry_date < (clock_timestamp() AT TIME ZONE 'Africa/Cairo')::date
       OR jsonb_array_length(snapshot->'lines') <> 1
       OR NOT EXISTS (
            SELECT FROM public.purchasing_invoiceline AS line
            JOIN public.purchasing_supplierinvoice AS invoice ON invoice.id = line.invoice_id
            JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
            JOIN public.projects_worknode AS node ON node.id = source.work_node_id
            JOIN public.purchasing_invoicenetevidence AS net ON net.invoice_id = invoice.id
            JOIN public.accounting_account AS debit ON debit.id = scope.expense_id
            JOIN public.accounting_account AS credit ON credit.id = scope.payable_id
            JOIN public.accounting_costcenter AS center ON center.id = scope.center_id
            WHERE invoice.id = target_invoice AND invoice.currency = 'EGP' AND source.kind = 'SERVICE'
              AND node.project_id = scope.project_id AND node.status = 'ACTIVE' AND node.node_type <> 'SCOPE'
              AND NOT EXISTS (SELECT FROM public.projects_worknode AS child WHERE child.parent_id = node.id)
              AND net.revision = (snapshot->>'net_revision')::integer AND net.prepared_by_id IS NOT NULL
              AND net.shape = 'LINE_NET_ONLY' AND net.documented_net::numeric > 0 AND net.documented_net::numeric <= 1000000000000
              AND debit.company_id = scope.company_id AND debit.code = 'T-510' AND debit.kind = 'EXPENSE'
              AND debit.nature = 'DEBIT' AND debit.control_kind = '' AND debit.active AND debit.posting
              AND credit.company_id = scope.company_id AND credit.code = 'T-210' AND credit.kind = 'LIABILITY'
              AND credit.nature = 'CREDIT' AND credit.control_kind = 'SUPPLIER' AND credit.active AND credit.posting
              AND center.company_id = scope.company_id AND center.project_id = scope.project_id
              AND center.kind = 'PROJECT' AND center.active
              AND EXISTS (SELECT FROM public.accounting_supplierenrollment WHERE company_id = scope.company_id
                          AND party_id = scope.supplier_id AND active)
        ) THEN RETURN 'PAYABLE_RULE_OR_SOURCE_INVALID'; END IF;

    PERFORM FROM public.auth_user WHERE id IN (scope.maker_id, scope.publisher_id) ORDER BY id FOR SHARE;
    IF NOT EXISTS (SELECT FROM public.projects_party WHERE id = scope.company_id AND active AND identity_kind = 'COMPANY')
       OR (SELECT count(*) FROM public.auth_user WHERE id IN (scope.maker_id, scope.publisher_id)
           AND NOT (is_active OR is_staff OR is_superuser) AND password LIKE '!%') <> 2
       OR EXISTS (SELECT FROM public.accounting_serviceaccrualsample
                  WHERE service_actor_id IN (scope.maker_id, scope.publisher_id)) THEN
        RETURN 'PAYABLE_AUTHORITY_UNAVAILABLE';
    END IF;
    RETURN NULL;
END
$$;

CREATE FUNCTION public.purch_write_atomic_payable()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    scope public.purchasing_atomicinvoicerule%ROWTYPE;
    invoice public.purchasing_supplierinvoice%ROWTYPE;
    net public.purchasing_invoicenetevidence%ROWTYPE;
    journal public.accounting_journaldraft%ROWTYPE;
    version public.accounting_journalrevision%ROWTYPE;
    journal_id uuid := gen_random_uuid();
    version_id uuid := gen_random_uuid();
BEGIN
    SELECT * INTO scope FROM public.purchasing_atomicinvoicerule WHERE invoice_id = NEW.invoice_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO STRICT invoice FROM public.purchasing_supplierinvoice WHERE id = NEW.invoice_id;
    SELECT * INTO STRICT net FROM public.purchasing_invoicenetevidence WHERE id = NEW.evidence_id;
    -- The caller's authorized #36 command already fenced evidence and ran preflight.
    IF NEW.readiness_fingerprint IS DISTINCT FROM scope.readiness_fingerprint
       OR NEW.approver_id IN (scope.maker_id, scope.publisher_id)
       OR public.purch_atomic_blocker(NEW.invoice_id, NEW.readiness_fingerprint, NEW.id) IS NOT NULL THEN
        RAISE EXCEPTION 'Invoice approval does not match the protected rule' USING ERRCODE = '23514';
    END IF;
    INSERT INTO public.accounting_journaldraft
        (id, company_id, project_id, created_by_id, kind, voucher_reference, status, revision,
         approved_by_id, approved_fingerprint, created_at)
    VALUES (journal_id, scope.company_id, scope.project_id, scope.maker_id, 'SUPPLIER_ACCRUAL',
            'PIP:' || invoice.id::text, 'DRAFT', 1, NULL, '', clock_timestamp());

    INSERT INTO public.accounting_journalrevision
        (id, journal_id, number, document_date, entry_date, service_date, accepted_on, evidence_reference,
         supplier_id, payable_reference, recognition_reason, rule_version, fingerprint)
    VALUES (version_id, journal_id, 1, scope.document_date, scope.entry_date, scope.service_date, scope.accepted_on,
            net.reference, scope.supplier_id, invoice.supplier_reference, 'Protected synthetic invoice approval',
            scope.rule_version, repeat('0', 64));

    INSERT INTO public.accounting_journalline
        (id, revision_id, position, account_id, side, currency, amount, project_id, center_id, work_node_id,
         vendor_id, cost_element, payable_reference, account_code, account_name, center_code, center_name,
         work_node_code, work_node_name, vendor_code, vendor_name)
    SELECT gen_random_uuid(), version_id, 1, account.id, 'DEBIT', 'EGP', net.documented_net::numeric,
           scope.project_id, center.id, node.id, NULL, 'SERVICE', '', account.code, account.name,
           center.code, center.name, node.code, node.name, '', ''
    FROM public.purchasing_invoiceline AS line
    JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
    JOIN public.projects_worknode AS node ON node.id = source.work_node_id
    JOIN public.accounting_account AS account ON account.id = scope.expense_id
    JOIN public.accounting_costcenter AS center ON center.id = scope.center_id
    WHERE line.invoice_id = scope.invoice_id
    UNION ALL
    SELECT gen_random_uuid(), version_id, 2, account.id, 'CREDIT', 'EGP', net.documented_net::numeric,
           scope.project_id, NULL, NULL, vendor.id, '', invoice.supplier_reference,
           account.code, account.name, '', '', '', '', vendor.code, vendor.name
    FROM public.accounting_account AS account
    JOIN public.projects_party AS vendor ON vendor.id = scope.supplier_id
    WHERE account.id = scope.payable_id;
    UPDATE public.accounting_journalrevision AS revision
    SET fingerprint = public.acc_revision_fingerprint(version_id)
    WHERE revision.id = version_id RETURNING * INTO version;
    PERFORM public.acc_validate_frozen_revision(version_id);
    INSERT INTO public.purchasing_atomicinvoiceposting (rule_id, approval_id, journal_id)
    VALUES (scope.invoice_id, NEW.id, journal_id);
    UPDATE public.accounting_journaldraft AS draft
    SET status = 'APPROVED', approved_by_id = NEW.approver_id, approved_fingerprint = version.fingerprint
    WHERE draft.id = journal_id RETURNING * INTO journal;
    PERFORM public.acc_record_draft_event(journal.id, version.id, scope.maker_id, 'PREPARED', scope.rule_version);
    PERFORM public.acc_record_draft_event(journal.id, version.id, NEW.approver_id, 'APPROVED', 'Invoice approval ' || NEW.id);
    PERFORM public.acc_commit_posting_bundle(journal, version, scope.publisher_id, scope.invoice_id, false, NULL, scope.window_id);
    RETURN NULL;
END
$$;

CREATE TRIGGER purch_write_atomic_payable AFTER INSERT ON public.purchasing_supplierinvoiceapproval
FOR EACH ROW EXECUTE FUNCTION public.purch_write_atomic_payable();

REVOKE ALL ON FUNCTION public.purch_lock_atomic_rule(), public.purch_fence_atomic_ledger(),
    public.purch_atomic_receipt(uuid,uuid), public.purch_atomic_blocker(uuid,text,uuid),
    public.purch_write_atomic_payable() FROM PUBLIC;
REVOKE ALL ON TABLE public.purchasing_atomicinvoicerule, public.purchasing_atomicinvoiceposting FROM PUBLIC;

CREATE FUNCTION public.purch_prepare_atomic_payable(target_invoice uuid, actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    readiness jsonb;
    scope public.purchasing_atomicinvoicerule%ROWTYPE;
    blocker text;
BEGIN
    readiness := public.purch_invoice_readiness(target_invoice, actor, NULL);
    SELECT * INTO scope FROM public.purchasing_atomicinvoicerule WHERE invoice_id = target_invoice;
    IF NOT FOUND THEN RETURN readiness; END IF;
    -- Even an incomplete invoice must inspect the accounting scope safely.
    PERFORM public.acc_lock_company_calendar(scope.company_id);
    IF EXISTS (
        SELECT FROM public.purchasing_atomicinvoiceposting AS bridge
        WHERE bridge.rule_id = target_invoice AND public.purch_atomic_receipt(target_invoice, bridge.approval_id) IS NOT NULL
    ) THEN
        blocker := 'ALREADY_POSTED';
    ELSE
        blocker := public.purch_atomic_blocker(target_invoice, readiness->>'fingerprint');
    END IF;
    RETURN readiness || jsonb_build_object(
        'ready', (readiness->>'ready')::boolean AND blocker IS NULL,
        'payable_rule_version', scope.rule_version, 'payable_blocker', blocker
    );
END
$$;
REVOKE ALL ON FUNCTION public.purch_prepare_atomic_payable(uuid,integer) FROM PUBLIC;

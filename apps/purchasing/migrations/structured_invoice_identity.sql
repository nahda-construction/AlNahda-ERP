CREATE TRIGGER purch_freeze_manual_invoice_binding
BEFORE UPDATE OR DELETE ON public.purchasing_manualinvoicebinding
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE TRIGGER purch_freeze_manual_invoice_posting
BEFORE UPDATE OR DELETE ON public.purchasing_manualinvoiceposting
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_posted_invoice_identity(effect uuid, target_journal uuid)
RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT coalesce(
        (SELECT claim.invoice_id FROM public.purchasing_manualinvoiceposting AS claim
         JOIN public.accounting_ledgerposting AS ledger ON ledger.id = effect
         WHERE claim.posting_id = coalesce(ledger.reversal_of_id, ledger.id)),
        (SELECT rule_id FROM public.purchasing_atomicinvoiceposting WHERE journal_id = target_journal)
    )
$$;

CREATE FUNCTION public.purch_verify_manual_invoice(target_revision uuid, selected_approval uuid)
RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    approval public.purchasing_supplierinvoiceapproval%ROWTYPE;
    scope public.purchasing_atomicinvoicerule%ROWTYPE;
    snapshot jsonb;
BEGIN
    SELECT event.* INTO approval
    FROM public.purchasing_supplierinvoiceapproval AS event
    JOIN public.purchasing_supplierinvoice AS invoice ON invoice.id = event.invoice_id
    JOIN public.accounting_journalrevision AS version ON version.id = target_revision
    JOIN public.accounting_journaldraft AS draft ON draft.id = version.journal_id
    WHERE event.id = selected_approval AND version.supplier_id = invoice.supplier_id
      AND draft.project_id = invoice.project_id;
    -- Preserve the accounting label of the independently identified invoice.
    -- The label never selects the invoice or substitutes for its approval key.
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Purchase approval does not prove this journal scope' USING ERRCODE = '23514';
    END IF;
    SELECT rule.* INTO scope
    FROM public.purchasing_atomicinvoicerule AS rule
    JOIN public.accounting_journalrevision AS version ON version.id = target_revision
    JOIN public.accounting_journaldraft AS draft ON draft.id = version.journal_id
    WHERE rule.project_id = draft.project_id AND rule.supplier_id = version.supplier_id
      AND rule.company_id = draft.company_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Purchase approval is outside the registered synthetic accounting sample' USING ERRCODE = '23514';
    END IF;
    IF scope.invoice_id = approval.invoice_id THEN
        RAISE EXCEPTION 'Reserved invoice can only be recognized by atomic automatic posting' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (SELECT FROM public.purchasing_manualinvoiceposting WHERE invoice_id = approval.invoice_id) THEN
        RAISE EXCEPTION 'Invoice already has a first payable' USING ERRCODE = '23505';
    END IF;
    IF EXISTS (
        SELECT FROM public.accounting_suppliermovement AS movement
        JOIN public.accounting_ledgerline AS line ON line.id = movement.ledger_line_id
        JOIN public.accounting_ledgerposting AS posting ON posting.id = line.posting_id
        WHERE movement.company_id = scope.company_id AND movement.supplier_id = scope.supplier_id
          AND (movement.project_id = scope.project_id OR movement.project_id IS NULL)
          AND public.purch_posted_invoice_identity(posting.id, posting.journal_id) IS NULL
    ) THEN
        RAISE EXCEPTION 'Unidentified prior payable prevents manual invoice recognition' USING ERRCODE = '23514';
    END IF;
    snapshot := public.purch_readiness_snapshot(approval.invoice_id);
    IF NOT coalesce((snapshot->>'ready')::boolean, false)
       OR snapshot->>'fingerprint' IS DISTINCT FROM approval.readiness_fingerprint
       OR jsonb_array_length(snapshot->'lines') <> 1
       OR NOT EXISTS (
           SELECT FROM public.purchasing_invoiceline AS line
           JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
           JOIN public.purchasing_invoicenetevidence AS net ON net.id = approval.evidence_id
           JOIN public.purchasing_supplierinvoice AS invoice ON invoice.id = line.invoice_id
           JOIN public.accounting_journalrevision AS version ON version.id = target_revision
           WHERE line.invoice_id = approval.invoice_id AND source.kind = 'SERVICE'
             AND invoice.currency = 'EGP' AND net.invoice_id = invoice.id AND net.shape = 'LINE_NET_ONLY'
             AND version.payable_reference = invoice.supplier_reference
             AND NOT EXISTS (
                 SELECT FROM public.purchasing_invoiceline AS reserved
                 WHERE reserved.invoice_id = scope.invoice_id AND reserved.purchase_line_id = source.id
             )
             AND (SELECT count(*) FROM public.accounting_journalline WHERE revision_id = target_revision) = 2
             AND EXISTS (
                 SELECT FROM public.accounting_journalline AS debit
                 WHERE debit.revision_id = target_revision AND debit.side = 'DEBIT' AND debit.cost_element = 'SERVICE'
                   AND debit.work_node_id = source.work_node_id AND debit.amount = net.documented_net::numeric
             )
             AND EXISTS (
                 SELECT FROM public.accounting_journalline AS credit
                 WHERE credit.revision_id = target_revision AND credit.side = 'CREDIT' AND credit.vendor_id = scope.supplier_id
                   AND credit.amount = net.documented_net::numeric
             )
       ) THEN
        RAISE EXCEPTION 'Current purchase approval does not support this independent expense' USING ERRCODE = '23514';
    END IF;
    RETURN approval.invoice_id;
END
$$;

REVOKE ALL ON TABLE public.purchasing_manualinvoicebinding, public.purchasing_manualinvoiceposting FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purch_posted_invoice_identity(uuid,uuid), public.purch_verify_manual_invoice(uuid,uuid) FROM PUBLIC;

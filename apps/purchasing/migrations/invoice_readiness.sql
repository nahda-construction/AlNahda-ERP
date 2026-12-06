CREATE FUNCTION public.purch_invoice_content(target_invoice uuid)
RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(
        to_jsonb(invoice),
        (SELECT coalesce(jsonb_agg(to_jsonb(line) ORDER BY line.number), '[]'::jsonb)
         FROM public.purchasing_invoiceline AS line WHERE line.invoice_id = invoice.id)
    )::text, 'UTF8')), 'hex')
    FROM public.purchasing_supplierinvoice AS invoice WHERE invoice.id = target_invoice;
$$;

CREATE FUNCTION public.purch_bind_net_evidence()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    NEW.content_fingerprint := public.purch_invoice_content(NEW.invoice_id);
    RETURN NEW;
END
$$;

CREATE TRIGGER purch_bind_net_evidence BEFORE INSERT ON public.purchasing_invoicenetevidence
FOR EACH ROW EXECUTE FUNCTION public.purch_bind_net_evidence();
CREATE TRIGGER purch_freeze_net_evidence BEFORE UPDATE OR DELETE ON public.purchasing_invoicenetevidence
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

-- All final validation, explanations and fingerprint use one SQL snapshot.
CREATE FUNCTION public.purch_readiness_snapshot(target_invoice uuid)
RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
WITH invoice AS (
    SELECT source.*, public.purch_invoice_content(source.id) AS content,
           supplier.active AND supplier.identity_kind = 'EXTERNAL' AS supplier_available
    FROM public.purchasing_supplierinvoice AS source
    JOIN public.projects_party AS supplier ON supplier.id = source.supplier_id
    WHERE source.id = target_invoice
), net AS (
    SELECT * FROM public.purchasing_invoicenetevidence
    WHERE invoice_id = target_invoice ORDER BY revision DESC LIMIT 1
), line_check AS (
    SELECT line.id, line.number, line.quantity * line.unit_price AS amount,
           decision.reason AS match_reason,
           CASE
             WHEN source.id IS NULL THEN 'MISSING_PURCHASE'
             WHEN purchase.project_id <> invoice.project_id OR purchase.supplier_id <> invoice.supplier_id
                  OR (source.work_node_id IS NOT NULL AND NOT EXISTS (
                      SELECT FROM public.projects_worknode AS node
                      WHERE node.id = source.work_node_id AND node.project_id = invoice.project_id
                  )) THEN 'WRONG_SCOPE'
             WHEN source.item_code <> line.item_code THEN 'WRONG_ITEM'
             WHEN source.unit <> line.unit THEN 'WRONG_UNIT'
             WHEN purchase.currency <> invoice.currency THEN 'WRONG_CURRENCY'
             WHEN source.unit_price <> line.unit_price THEN 'PRICE_DIFFERENCE'
             WHEN EXISTS (
                  SELECT FROM public.accounting_ledgerposting AS posting
                  JOIN public.accounting_journalrevision AS version ON version.id = posting.revision_id
                  JOIN public.accounting_journaldraft AS journal ON journal.id = posting.journal_id
                  WHERE (journal.project_id = invoice.project_id OR journal.project_id IS NULL)
                    AND version.supplier_id = invoice.supplier_id
                    AND version.payable_reference = invoice.supplier_reference
                    AND posting.reversal_of_id IS NULL
             ) OR (source.kind = 'SERVICE' AND EXISTS (
                  SELECT FROM public.accounting_serviceaccrualsample AS sample
                  WHERE sample.project_id = invoice.project_id
             )) OR EXISTS (
                  SELECT FROM public.purchasing_receiptline AS proof
                  WHERE proof.purchase_line_id = source.id AND proof.service_effect_id IS NOT NULL
             ) THEN 'ACCRUAL_OVERLAP'
             WHEN decision.reason IS DISTINCT FROM 'MATCHED' THEN coalesce(decision.reason, 'NOT_MATCHED')
             WHEN reservations.allocated IS DISTINCT FROM line.quantity OR reservations.valid IS NOT TRUE
                  OR EXISTS (
                      SELECT FROM public.purchasing_matchallocation AS other
                      JOIN public.purchasing_receiptline AS receipt_line ON receipt_line.id = other.receipt_line_id
                      WHERE receipt_line.purchase_line_id = source.id
                      HAVING sum(other.quantity) > source.quantity
                  ) THEN 'INVALID_COVERAGE'
             ELSE 'MATCHED'
           END AS current_reason,
           jsonb_build_array(to_jsonb(source), to_jsonb(purchase), reservations.evidence) AS evidence
    FROM invoice
    JOIN public.purchasing_invoiceline AS line ON line.invoice_id = invoice.id
    LEFT JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
    LEFT JOIN public.purchasing_purchaseevidence AS purchase ON purchase.id = source.purchase_id
    LEFT JOIN public.purchasing_matchdecision AS decision ON decision.invoice_line_id = line.id
    LEFT JOIN LATERAL (
        SELECT sum(used.quantity) AS allocated,
               bool_and(proof.purchase_line_id = source.id AND proof.unit = line.unit
                        AND receipt.purchase_id = source.purchase_id AND consumption.used <= proof.accepted) AS valid,
               jsonb_agg(jsonb_build_array(to_jsonb(used), to_jsonb(proof), to_jsonb(receipt))
                         ORDER BY used.receipt_line_id) AS evidence
        FROM public.purchasing_matchallocation AS used
        JOIN public.purchasing_receiptline AS proof ON proof.id = used.receipt_line_id
        JOIN public.purchasing_receiptevidence AS receipt ON receipt.id = proof.receipt_id
        JOIN LATERAL (
            SELECT sum(actual.quantity) AS used FROM public.purchasing_matchallocation AS actual
            WHERE actual.receipt_line_id = proof.id
        ) AS consumption ON true
        WHERE used.decision_id = line.id
    ) AS reservations ON true
), totals AS (
    SELECT count(*) AS line_count, sum(amount) AS exact_total,
           coalesce(bool_or(amount <> trunc(amount, 2)), false) AS subcent,
           coalesce(bool_or(current_reason <> 'MATCHED'), false) AS has_hold,
           coalesce(jsonb_agg(to_jsonb(line_check) - 'evidence' ORDER BY number), '[]'::jsonb) AS lines,
           coalesce(jsonb_agg(evidence ORDER BY number), '[]'::jsonb) AS evidence
    FROM line_check
), result AS (
    SELECT invoice.content, net.revision, to_jsonb(net) AS net_evidence, totals.lines, totals.evidence,
           array_remove(ARRAY[
             CASE WHEN NOT invoice.supplier_available THEN 'SUPPLIER_UNAVAILABLE' END,
             CASE WHEN totals.line_count = 0 THEN 'EMPTY_INVOICE' END,
             CASE WHEN totals.has_hold THEN 'LINE_HOLD' END,
             CASE WHEN net.id IS NULL THEN 'MISSING_NET_EVIDENCE' END,
             CASE WHEN net.shape = 'UNCLASSIFIED' THEN 'UNCLASSIFIED_NET' END,
             CASE WHEN net.content_fingerprint <> invoice.content THEN 'STALE_NET_EVIDENCE' END,
             CASE WHEN totals.subcent THEN 'SUBCENT_LINE' END,
             CASE WHEN totals.exact_total <> net.documented_net::numeric THEN 'NET_DIFFERENCE' END
           ], NULL) AS reasons
    FROM invoice CROSS JOIN totals LEFT JOIN net ON true
)
SELECT jsonb_build_object(
    'ready', cardinality(result.reasons) = 0, 'reasons', result.reasons, 'lines', result.lines,
    'invoice_fingerprint', result.content, 'net_revision', result.revision,
    'fingerprint', encode(sha256(convert_to(jsonb_build_array(
        result.content, result.net_evidence, result.reasons, result.lines, result.evidence
    )::text, 'UTF8')), 'hex')
)
FROM result;
$$;

CREATE FUNCTION public.purch_invoice_readiness(target_invoice uuid, actor integer, expected_fingerprint text)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    invoice public.purchasing_supplierinvoice%ROWTYPE;
    result jsonb;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Purchase readiness requires READ COMMITTED' USING ERRCODE = '25000';
    END IF;
    -- Identical authority and lock order to protected matching, including for
    -- empty invoices (which the existing matcher rejects instead of reporting).
    PERFORM public.erp_lock_authorization();
    SELECT * INTO invoice FROM public.purchasing_supplierinvoice WHERE id = target_invoice;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.auth_user AS employee
        JOIN public.auth_user_groups AS membership ON membership.user_id = employee.id
        JOIN public.auth_group AS staff ON staff.id = membership.group_id
        JOIN public.access_control_projectaccess AS access
          ON access.user_id = employee.id AND access.project_id = invoice.project_id
        WHERE employee.id = actor AND employee.is_active AND staff.name = 'ERP_EMPLOYEE'
          AND access.active AND access.role IN ('OPERATOR', 'MANAGER')
    ) THEN
        RAISE EXCEPTION 'Invoice unavailable to procurement employee' USING ERRCODE = '42501';
    END IF;
    PERFORM FROM public.projects_project WHERE id = invoice.project_id AND status = 'ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Purchasing project unavailable' USING ERRCODE = '42501';
    END IF;
    PERFORM FROM public.projects_party
    WHERE id = invoice.supplier_id AND identity_kind = 'EXTERNAL' AND active FOR SHARE;
    IF FOUND AND EXISTS (SELECT FROM public.purchasing_invoiceline WHERE invoice_id = target_invoice) THEN
        -- Observe company-wide accruals and sample registrations in the same
        -- order as the accounting posting path (project before calendar).
        PERFORM public.acc_lock_company_calendar(company.id)
        FROM public.projects_party AS company WHERE company.identity_kind = 'COMPANY';
        IF expected_fingerprint IS NULL THEN
            PERFORM public.purch_match_invoice(target_invoice, actor);
        END IF;
    END IF;

    result := public.purch_readiness_snapshot(target_invoice);
    IF expected_fingerprint IS NOT NULL AND expected_fingerprint IS DISTINCT FROM (result->>'fingerprint') THEN
        result := result || jsonb_build_object(
            'ready', false, 'reasons', (result->'reasons') || '["STALE_SNAPSHOT"]'::jsonb
        );
    END IF;
    RETURN result;
END
$$;

REVOKE ALL ON FUNCTION public.purch_invoice_content(uuid), public.purch_bind_net_evidence(),
    public.purch_readiness_snapshot(uuid), public.purch_invoice_readiness(uuid,integer,text) FROM PUBLIC;
REVOKE ALL ON TABLE public.purchasing_invoicenetevidence FROM PUBLIC;

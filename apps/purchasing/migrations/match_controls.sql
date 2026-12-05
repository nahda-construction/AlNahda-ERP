CREATE FUNCTION public.purch_freeze_source()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Purchasing evidence and committed coverage are immutable' USING ERRCODE = '23514';
END
$$;

CREATE TRIGGER purch_freeze_purchase BEFORE UPDATE OR DELETE ON public.purchasing_purchaseevidence
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_purchase_line BEFORE UPDATE OR DELETE ON public.purchasing_purchaseline
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_receipt BEFORE UPDATE OR DELETE ON public.purchasing_receiptevidence
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_receipt_line BEFORE UPDATE OR DELETE ON public.purchasing_receiptline
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_supplier_invoice BEFORE UPDATE OR DELETE ON public.purchasing_supplierinvoice
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_supplier_invoice_line BEFORE UPDATE OR DELETE ON public.purchasing_invoiceline
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_match_result BEFORE UPDATE OR DELETE ON public.purchasing_matchdecision
FOR EACH ROW WHEN (OLD.reason = 'MATCHED') EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_allocation BEFORE UPDATE OR DELETE ON public.purchasing_matchallocation
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_check_receipt_line()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.purchasing_receiptevidence AS receipt
        JOIN public.purchasing_purchaseline AS source ON source.purchase_id = receipt.purchase_id
        WHERE receipt.id = NEW.receipt_id AND source.id = NEW.purchase_line_id
    ) THEN
        RAISE EXCEPTION 'Receipt line does not belong to its purchase document' USING ERRCODE = '23514';
    END IF;
    IF NEW.service_effect_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.costing_costeffect AS effect
        JOIN public.costing_servicescope AS scope ON scope.id = effect.scope_id
        JOIN public.purchasing_receiptevidence AS receipt ON receipt.id = NEW.receipt_id
        JOIN public.purchasing_purchaseevidence AS purchase ON purchase.id = receipt.purchase_id
        WHERE effect.id = NEW.service_effect_id AND scope.project_id = purchase.project_id
    ) THEN
        RAISE EXCEPTION 'Service coverage does not belong to the purchase project' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER purch_check_receipt_line BEFORE INSERT ON public.purchasing_receiptline
FOR EACH ROW EXECUTE FUNCTION public.purch_check_receipt_line();

CREATE FUNCTION public.purch_match_invoice(target_invoice uuid, actor integer)
RETURNS TABLE (matched_line uuid, decision_reason text, checked_by integer, decision_time timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    invoice public.purchasing_supplierinvoice%ROWTYPE;
    item public.purchasing_invoiceline%ROWTYPE;
    source public.purchasing_purchaseline%ROWTYPE;
    purchase public.purchasing_purchaseevidence%ROWTYPE;
    allocation record;
    reason_code text;
    outstanding numeric;
    taken numeric;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Purchase matching requires READ COMMITTED for cumulative coverage'
            USING ERRCODE = '25000';
    END IF;
    -- Existing ACL writers take this anchor before touching membership or grants.
    PERFORM public.erp_lock_authorization();
    SELECT * INTO invoice FROM public.purchasing_supplierinvoice WHERE id = target_invoice;
    IF NOT FOUND OR NOT EXISTS (
        SELECT 1 FROM public.auth_user AS employee
        JOIN public.auth_user_groups AS membership ON membership.user_id = employee.id
        JOIN public.auth_group AS employee_group ON employee_group.id = membership.group_id
        JOIN public.access_control_projectaccess AS access
          ON access.user_id = employee.id AND access.project_id = invoice.project_id
        WHERE employee.id = actor AND employee.is_active AND employee_group.name = 'ERP_EMPLOYEE'
          AND access.active AND access.role IN ('OPERATOR', 'MANAGER')
    ) THEN
        RAISE EXCEPTION 'Invoice unavailable to procurement matcher' USING ERRCODE = '42501';
    END IF;
    -- The project row is a shared scope with accounting and serializes consumption
    -- across different invoices. No approval or financial side effect is created.
    PERFORM id FROM public.projects_project WHERE id = invoice.project_id AND status = 'ACTIVE'
    FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Purchasing project unavailable' USING ERRCODE = '42501';
    END IF;
    PERFORM id FROM public.projects_party
    WHERE id = invoice.supplier_id AND identity_kind = 'EXTERNAL' AND active FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Supplier unavailable' USING ERRCODE = '22023';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM public.purchasing_invoiceline WHERE invoice_id = target_invoice) THEN
        RAISE EXCEPTION 'Supplier invoice has no lines' USING ERRCODE = '22023';
    END IF;
    FOR item IN SELECT * FROM public.purchasing_invoiceline WHERE invoice_id = target_invoice ORDER BY number LOOP
        IF EXISTS (
            SELECT 1 FROM public.purchasing_matchdecision AS prior
            WHERE prior.invoice_line_id = item.id AND prior.reason = 'MATCHED'
        ) THEN
            CONTINUE;
        END IF;
        SELECT * INTO source FROM public.purchasing_purchaseline WHERE id = item.purchase_line_id;
        SELECT * INTO purchase FROM public.purchasing_purchaseevidence WHERE id = source.purchase_id;

        reason_code := CASE
            WHEN source.id IS NULL THEN 'MISSING_PURCHASE'
            WHEN purchase.project_id <> invoice.project_id OR purchase.supplier_id <> invoice.supplier_id
                 OR (source.work_node_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM public.projects_worknode AS node
                        WHERE node.id = source.work_node_id AND node.project_id = invoice.project_id
                    )) THEN 'WRONG_SCOPE'
            WHEN item.item_code <> source.item_code THEN 'WRONG_ITEM'
            WHEN item.unit <> source.unit THEN 'WRONG_UNIT'
            WHEN invoice.currency <> purchase.currency THEN 'WRONG_CURRENCY'
            WHEN item.unit_price <> source.unit_price THEN 'PRICE_DIFFERENCE'
            -- An exact payable-reference overlap denies a second matching result
            -- even if the incoming document was classified under another route.
            WHEN EXISTS (
                SELECT 1 FROM public.accounting_ledgerposting AS effect
                JOIN public.accounting_journalrevision AS version ON version.id = effect.revision_id
                JOIN public.accounting_journaldraft AS journal ON journal.id = effect.journal_id
                WHERE (journal.project_id = invoice.project_id OR journal.project_id IS NULL)
                  AND version.supplier_id = invoice.supplier_id
                  AND version.payable_reference = invoice.supplier_reference
                  AND effect.reversal_of_id IS NULL
            ) THEN 'ACCRUAL_OVERLAP'
            WHEN (source.kind = 'SERVICE' AND
                EXISTS (
                    SELECT 1 FROM public.accounting_serviceaccrualsample AS sample
                    WHERE sample.project_id = invoice.project_id
                )) OR EXISTS (
                    SELECT 1 FROM public.purchasing_receiptline AS proof
                    WHERE proof.purchase_line_id = source.id AND proof.service_effect_id IS NOT NULL
                )
            THEN 'ACCRUAL_OVERLAP'
            WHEN item.quantity > source.quantity - coalesce((
                SELECT sum(used.quantity) FROM public.purchasing_matchallocation AS used
                JOIN public.purchasing_receiptline AS proof ON proof.id = used.receipt_line_id
                WHERE proof.purchase_line_id = source.id
            ), 0) THEN 'ORDER_QUANTITY'
            WHEN item.quantity > coalesce((
                SELECT sum(proof.accepted - coalesce((
                    SELECT sum(used.quantity) FROM public.purchasing_matchallocation AS used
                    WHERE used.receipt_line_id = proof.id
                ), 0))
                FROM public.purchasing_receiptline AS proof
                WHERE proof.purchase_line_id = source.id AND proof.unit = source.unit
            ), 0) THEN 'ACCEPTED_QUANTITY'
            ELSE 'MATCHED'
        END;

        INSERT INTO public.purchasing_matchdecision (invoice_line_id, reason, actor_id, checked_at)
        VALUES (item.id, reason_code, actor, clock_timestamp())
        ON CONFLICT (invoice_line_id) DO UPDATE
        SET reason = excluded.reason, actor_id = excluded.actor_id, checked_at = excluded.checked_at
        WHERE public.purchasing_matchdecision.reason IS DISTINCT FROM excluded.reason;
        IF reason_code <> 'MATCHED' THEN
            CONTINUE;
        END IF;

        outstanding := item.quantity;
        FOR allocation IN
            SELECT proof.id, proof.accepted - coalesce((
                SELECT sum(used.quantity) FROM public.purchasing_matchallocation AS used
                WHERE used.receipt_line_id = proof.id
            ), 0) AS available
            FROM public.purchasing_receiptline AS proof
            WHERE proof.purchase_line_id = source.id AND proof.unit = source.unit
            ORDER BY proof.coverage_reference, proof.id
        LOOP
            taken := least(outstanding, allocation.available);
            IF taken > 0 THEN
                INSERT INTO public.purchasing_matchallocation (id, decision_id, receipt_line_id, quantity)
                VALUES (gen_random_uuid(), item.id, allocation.id, taken);
                outstanding := outstanding - taken;
            END IF;
            EXIT WHEN outstanding = 0;
        END LOOP;
        IF outstanding <> 0 THEN
            RAISE EXCEPTION 'Accepted quantity could not be allocated atomically' USING ERRCODE = '23514';
        END IF;
    END LOOP;
    RETURN QUERY
    SELECT decision.invoice_line_id, decision.reason::text, decision.actor_id, decision.checked_at
    FROM public.purchasing_matchdecision AS decision
    JOIN public.purchasing_invoiceline AS line ON line.id = decision.invoice_line_id
    WHERE line.invoice_id = target_invoice ORDER BY line.number;
END
$$;

REVOKE ALL ON FUNCTION public.purch_freeze_source(), public.purch_check_receipt_line(),
    public.purch_match_invoice(uuid,integer) FROM PUBLIC;

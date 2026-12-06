-- Serialize append-only evidence writers against matching and approval.
CREATE FUNCTION public.purch_lock_approval_evidence()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    scope_id uuid;
BEGIN
    IF TG_TABLE_NAME = 'purchasing_receiptline' THEN
        SELECT purchase.project_id INTO STRICT scope_id
        FROM public.purchasing_receiptevidence AS receipt
        JOIN public.purchasing_purchaseevidence AS purchase ON purchase.id = receipt.purchase_id
        WHERE receipt.id = NEW.receipt_id;
    ELSE
        SELECT project_id INTO STRICT scope_id
        FROM public.purchasing_supplierinvoice WHERE id = NEW.invoice_id;
    END IF;

    PERFORM public.erp_lock_authorization();
    IF TG_TABLE_NAME = 'purchasing_invoicenetevidence' THEN
        IF NEW.prepared_by_id IS NOT NULL AND NOT EXISTS (
            SELECT FROM public.auth_user AS employee
            JOIN public.auth_user_groups AS groups ON groups.user_id = employee.id
            JOIN public.auth_group AS staff ON staff.id = groups.group_id
            JOIN public.access_control_projectaccess AS access
              ON access.user_id = employee.id AND access.project_id = scope_id
            WHERE employee.id = NEW.prepared_by_id AND employee.is_active AND staff.name = 'ERP_EMPLOYEE'
              AND access.active AND access.role IN ('OPERATOR', 'MANAGER')
        ) THEN
            RAISE EXCEPTION 'Invoice preparation authority is unproven' USING ERRCODE = '42501';
        END IF;
    END IF;
    PERFORM FROM public.projects_project WHERE id = scope_id FOR NO KEY UPDATE;
    RETURN NEW;
END
$$;

CREATE TRIGGER purch_approval_lock_line BEFORE INSERT ON public.purchasing_invoiceline
FOR EACH ROW EXECUTE FUNCTION public.purch_lock_approval_evidence();
-- Must precede purch_bind_net_evidence so its fingerprint is built after the wait.
CREATE TRIGGER purch_approval_lock_net BEFORE INSERT ON public.purchasing_invoicenetevidence
FOR EACH ROW EXECUTE FUNCTION public.purch_lock_approval_evidence();
CREATE TRIGGER purch_approval_lock_receipt BEFORE INSERT ON public.purchasing_receiptline
FOR EACH ROW EXECUTE FUNCTION public.purch_lock_approval_evidence();
CREATE TRIGGER purch_freeze_invoice_approval BEFORE UPDATE OR DELETE ON public.purchasing_supplierinvoiceapproval
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_approve_invoice(target_invoice uuid, actor integer, expected_fingerprint text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    invoice public.purchasing_supplierinvoice%ROWTYPE;
    evidence public.purchasing_invoicenetevidence%ROWTYPE;
    approval public.purchasing_supplierinvoiceapproval%ROWTYPE;
    readiness jsonb;
BEGIN
    IF expected_fingerprint IS NULL OR expected_fingerprint !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'An exact readiness fingerprint is required' USING ERRCODE = '22023';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Invoice approval requires READ COMMITTED' USING ERRCODE = '25000';
    END IF;

    PERFORM public.erp_lock_authorization();
    SELECT * INTO invoice FROM public.purchasing_supplierinvoice WHERE id = target_invoice;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.auth_user AS employee
        JOIN public.auth_user_groups AS groups ON groups.user_id = employee.id
        JOIN public.auth_group AS staff ON staff.id = groups.group_id
        JOIN public.access_control_projectaccess AS access
          ON access.user_id = employee.id AND access.project_id = invoice.project_id
        WHERE employee.id = actor AND employee.is_active AND staff.name = 'ERP_EMPLOYEE'
          AND access.active AND access.role = 'MANAGER'
    ) THEN
        RAISE EXCEPTION 'Current project manager approval authority is required' USING ERRCODE = '42501';
    END IF;
    PERFORM FROM public.projects_project WHERE id = invoice.project_id AND status = 'ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Purchasing project unavailable' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO approval FROM public.purchasing_supplierinvoiceapproval
    WHERE invoice_id = target_invoice AND readiness_fingerprint = expected_fingerprint;
    IF FOUND THEN
        RETURN jsonb_build_object('approved', true, 'replayed', true, 'approval', to_jsonb(approval));
    END IF;

    PERFORM FROM public.projects_party WHERE id = invoice.supplier_id FOR SHARE;
    PERFORM public.acc_lock_company_calendar(company.id)
    FROM public.projects_party AS company WHERE company.identity_kind = 'COMPANY' FOR SHARE;
    PERFORM node.id FROM public.purchasing_invoiceline AS line
    JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id
    JOIN public.projects_worknode AS node ON node.id = source.work_node_id
    WHERE line.invoice_id = target_invoice ORDER BY node.id FOR SHARE OF node;

    -- No call to the matching writer. Keep locks through the recorded decision.
    readiness := public.purch_readiness_snapshot(target_invoice);
    IF NOT (readiness->>'ready')::boolean OR expected_fingerprint IS DISTINCT FROM (readiness->>'fingerprint') THEN
        RETURN jsonb_build_object(
            'approved', false, 'reasons', (readiness->'reasons') ||
                CASE WHEN expected_fingerprint IS DISTINCT FROM (readiness->>'fingerprint')
                     THEN '["STALE_SNAPSHOT"]'::jsonb ELSE '[]'::jsonb END,
            'lines', readiness->'lines'
        );
    END IF;

    SELECT * INTO STRICT evidence FROM public.purchasing_invoicenetevidence
    WHERE invoice_id = target_invoice AND revision = (readiness->>'net_revision')::integer;
    -- The synthetic scenario with distinct known actors is independent of
    -- the undecided purchasing policy for same-actor or unproven preparation.
    IF evidence.prepared_by_id IS NULL OR evidence.prepared_by_id = actor THEN
        RETURN jsonb_build_object(
            'approved', false, 'reasons', '["PREPARER_POLICY_PENDING"]'::jsonb,
            'preparation_status', CASE WHEN evidence.prepared_by_id IS NULL THEN 'UNPROVEN' ELSE 'SAME_ACTOR' END
        );
    END IF;
    INSERT INTO public.purchasing_supplierinvoiceapproval
        (id, invoice_id, evidence_id, approver_id, readiness_fingerprint, approved_at)
    VALUES (gen_random_uuid(), target_invoice, evidence.id, actor, expected_fingerprint, clock_timestamp())
    RETURNING * INTO approval;
    RETURN jsonb_build_object('approved', true, 'replayed', false, 'approval', to_jsonb(approval));
END
$$;

REVOKE ALL ON FUNCTION public.purch_lock_approval_evidence(),
    public.purch_approve_invoice(uuid,integer,text) FROM PUBLIC;
REVOKE ALL ON TABLE public.purchasing_supplierinvoiceapproval FROM PUBLIC;

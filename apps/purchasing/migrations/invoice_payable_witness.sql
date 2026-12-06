CREATE TRIGGER purch_freeze_payable_witness BEFORE UPDATE OR DELETE ON public.purchasing_invoicepayablewitness
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_assess_invoice_payable(target_approval uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    witness public.purchasing_invoicepayablewitness%ROWTYPE;
    approval public.purchasing_supplierinvoiceapproval%ROWTYPE;
    invoice public.purchasing_supplierinvoice%ROWTYPE;
    readiness jsonb;
    reason text;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Payable assessment requires READ COMMITTED' USING ERRCODE = '25000';
    END IF;
    SELECT registered.* INTO witness
    FROM public.purchasing_invoicepayablewitness AS registered
    JOIN pg_roles AS principal ON principal.oid = registered.login_oid AND principal.rolname = registered.login_name
    WHERE registered.approval_id = target_approval AND principal.rolname = session_user
      AND principal.rolcanlogin AND NOT (principal.rolsuper OR principal.rolcreaterole OR principal.rolcreatedb
                                       OR principal.rolreplication OR principal.rolbypassrls OR principal.rolinherit)
      AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = principal.oid)
      AND NOT has_schema_privilege(principal.oid, 'public', 'CREATE')
      AND NOT has_database_privilege(principal.oid, current_database(), 'CREATE')
      AND NOT has_function_privilege(principal.oid, 'public.purch_approve_invoice(uuid,integer,text)', 'EXECUTE')
      AND NOT has_function_privilege(principal.oid, 'public.acc_post(uuid,integer,integer,uuid)', 'EXECUTE')
      AND NOT has_function_privilege(principal.oid, 'public.acc_approve_and_post(uuid,integer,integer,uuid)', 'EXECUTE')
      AND NOT has_function_privilege(principal.oid, 'public.acc_post_service_accrual(uuid,text,text)', 'EXECUTE');
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Independent synthetic assessment login is not enrolled' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO STRICT approval FROM public.purchasing_supplierinvoiceapproval WHERE id = target_approval;
    SELECT * INTO STRICT invoice FROM public.purchasing_supplierinvoice WHERE id = approval.invoice_id;
    -- Same project and company-calendar ordering as invoice approval and #32.
    PERFORM FROM public.projects_project WHERE id = invoice.project_id AND status = 'ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'HELD', 'reason', 'PROJECT_UNAVAILABLE');
    END IF;
    PERFORM FROM public.projects_party WHERE id = invoice.supplier_id FOR SHARE;
    PERFORM public.acc_lock_company_calendar(company.id)
    FROM public.projects_party AS company WHERE company.id = witness.company_id
      AND company.identity_kind = 'COMPANY' AND company.active FOR SHARE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'HELD', 'reason', 'COMPANY_UNAVAILABLE');
    END IF;
    readiness := public.purch_readiness_snapshot(invoice.id);

    IF NOT (readiness->>'ready')::boolean
       OR readiness->>'fingerprint' IS DISTINCT FROM approval.readiness_fingerprint THEN
        reason := CASE WHEN EXISTS (
            SELECT FROM jsonb_array_elements(readiness->'lines') AS line
            WHERE line->>'current_reason' = 'ACCRUAL_OVERLAP'
        ) THEN 'ACCRUAL_OVERLAP' ELSE 'APPROVAL_EVIDENCE_CHANGED' END;
    ELSIF NOT EXISTS (
        SELECT FROM public.accounting_analysiswindow AS period
        WHERE period.id = witness.window_id AND period.company_id = witness.company_id AND NOT period.closed
          AND period.starts_on <= witness.entry_date AND witness.entry_date < period.ends_on
    ) OR (SELECT count(*) FROM public.accounting_analysiswindow AS other
          WHERE other.company_id = witness.company_id
            AND other.starts_on <= witness.entry_date AND witness.entry_date < other.ends_on) <> 1 THEN
        reason := 'POSTING_PERIOD_UNAVAILABLE';
    ELSIF invoice.currency <> 'EGP' OR witness.entry_date < (approval.approved_at AT TIME ZONE 'Africa/Cairo')::date
       OR jsonb_array_length(readiness->'lines') <> 1
       OR NOT EXISTS (
           SELECT FROM public.purchasing_invoiceline AS line
           JOIN public.purchasing_purchaseline AS source ON source.id = line.purchase_line_id AND source.kind = 'SERVICE'
           JOIN public.projects_worknode AS node ON node.id = source.work_node_id
           JOIN public.purchasing_invoicenetevidence AS net ON net.id = approval.evidence_id
           JOIN public.accounting_account AS debit ON debit.id = witness.expense_id
           JOIN public.accounting_account AS credit ON credit.id = witness.payable_id
           JOIN public.accounting_costcenter AS center ON center.id = witness.center_id
           JOIN public.accounting_supplierenrollment AS enrollment
             ON enrollment.company_id = witness.company_id AND enrollment.party_id = invoice.supplier_id
           WHERE line.invoice_id = invoice.id AND node.project_id = invoice.project_id AND node.status = 'ACTIVE'
             AND node.node_type <> 'SCOPE' AND NOT EXISTS (
                 SELECT FROM public.projects_worknode AS child WHERE child.parent_id = node.id
             )
             AND net.invoice_id = invoice.id AND net.revision = (readiness->>'net_revision')::integer
             AND net.shape = 'LINE_NET_ONLY' AND net.documented_net::numeric > 0
             AND debit.company_id = witness.company_id AND debit.code = 'T-510' AND debit.kind = 'EXPENSE'
             AND debit.nature = 'DEBIT' AND debit.active AND debit.posting
             AND credit.company_id = witness.company_id AND credit.code = 'T-210' AND credit.kind = 'LIABILITY'
             AND credit.nature = 'CREDIT' AND credit.control_kind = 'SUPPLIER' AND credit.active AND credit.posting
             AND center.company_id = witness.company_id AND center.project_id = invoice.project_id
             AND center.kind = 'PROJECT' AND center.active AND enrollment.active
       ) THEN
        reason := 'OUTSIDE_SYNTHETIC_RULE';
    ELSE
        -- Neither absence of an exact reference nor ordering the calendar proves
        -- exclusivity against a later manual journal with an independent voucher.
        reason := 'SHARED_IDENTITY_UNPROVEN';
    END IF;
    RETURN jsonb_build_object(
        'status', 'HELD', 'reason', reason,
        'business_identity', jsonb_build_array(witness.company_id, invoice.id, 'FIRST_SUPPLIER_INVOICE_PAYABLE')
    );
END
$$;

REVOKE ALL ON FUNCTION public.purch_assess_invoice_payable(uuid) FROM PUBLIC;
REVOKE ALL ON TABLE public.purchasing_invoicepayablewitness FROM PUBLIC;

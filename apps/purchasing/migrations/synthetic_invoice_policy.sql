-- Additive test-only mode; not granted by any production role migration.
CREATE FUNCTION public.purch_workflow_policy(policy_key bigint, target_project uuid)
RETURNS public.purchasing_syntheticinvoiceworkflowpolicy
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE scope public.purchasing_syntheticinvoiceworkflowpolicy%ROWTYPE;
BEGIN
    IF current_database() !~ '^erp_invoice_entry_policy_[a-f0-9]{12}$'
       OR session_user !~ '^erp_entry_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Policy invoice workflow is isolated and test-only' USING ERRCODE='42501';
    END IF;
    SELECT policy.* INTO scope FROM public.purchasing_syntheticinvoiceworkflowpolicy policy
    JOIN public.projects_party company ON company.id=policy.company_id
    JOIN public.projects_project project ON project.id=policy.project_id
    JOIN public.accounting_account expense ON expense.id=policy.expense_id
    JOIN public.accounting_account payable ON payable.id=policy.payable_id
    JOIN public.accounting_costcenter center ON center.id=policy.center_id
    WHERE policy.id=policy_key AND policy.project_id=target_project AND policy.version='SYNTHETIC-INV-POLICY/v1'
      AND company.identity_kind='COMPANY' AND company.active AND project.status='ACTIVE'
      AND expense.company_id=company.id AND expense.code='T-510' AND expense.kind='EXPENSE'
      AND expense.nature='DEBIT' AND expense.control_kind='' AND expense.active AND expense.posting
      AND payable.company_id=company.id AND payable.code='T-210' AND payable.kind='LIABILITY'
      AND payable.nature='CREDIT' AND payable.control_kind='SUPPLIER' AND payable.active AND payable.posting
      AND center.company_id=company.id AND center.project_id=project.id AND center.kind='PROJECT' AND center.active;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Configured invoice policy unavailable' USING ERRCODE='42501';
    END IF;
    RETURN scope;
END
$$;

CREATE FUNCTION public.purch_workflow_evidence(policy_key bigint, target_project uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT receipt_line.id
    FROM public.purchasing_syntheticinvoiceworkflowpolicy policy
    JOIN public.purchasing_purchaseevidence buy ON buy.project_id=policy.project_id
    JOIN public.purchasing_purchaseline line ON line.purchase_id=buy.id
    JOIN public.purchasing_receiptline receipt_line ON receipt_line.purchase_line_id=line.id
    JOIN public.purchasing_receiptevidence receipt ON receipt.id=receipt_line.receipt_id AND receipt.purchase_id=buy.id
    JOIN public.accounting_supplierenrollment enrollment
        ON enrollment.company_id=policy.company_id AND enrollment.party_id=buy.supplier_id AND enrollment.active
    JOIN public.projects_worknode node ON node.id=line.work_node_id AND node.project_id=policy.project_id
    WHERE policy.id=policy_key AND policy.project_id=target_project AND buy.route='DIRECT' AND buy.currency='EGP'
      AND line.kind='SERVICE' AND node.status='ACTIVE' AND node.node_type<>'SCOPE'
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=node.id)
      AND receipt_line.accepted>0 AND receipt_line.unit=line.unit AND receipt_line.service_effect_id IS NULL
      AND 1=(SELECT count(*) FROM public.purchasing_receiptline other WHERE other.purchase_line_id=line.id AND other.accepted>0);
$$;

CREATE FUNCTION public.purch_workflow_sources(policy_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE allowed jsonb;
BEGIN
    PERFORM public.purch_workflow_policy(policy_key,target_project);
    allowed := public.purch_entry_sources(target_project,actor);
    RETURN coalesce((SELECT jsonb_agg(candidate ORDER BY candidate->>'id')
       FROM jsonb_array_elements(allowed) candidate
       WHERE (candidate->>'id')::uuid IN (SELECT public.purch_workflow_evidence(policy_key,target_project))), '[]'::jsonb);
END
$$;

CREATE FUNCTION public.purch_workflow_queue(policy_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.purch_workflow_policy(policy_key,target_project);
    RETURN coalesce((SELECT jsonb_agg(candidate ORDER BY candidate->>'reference')
        FROM jsonb_array_elements(public.purch_entry_queue(target_project,actor)) candidate
        JOIN public.purchasing_syntheticinvoiceworkflowdraft item
             ON item.invoice_id=(candidate->>'id')::uuid AND item.policy_id=policy_key), '[]'::jsonb);
END
$$;

CREATE FUNCTION public.purch_workflow_read(policy_key bigint,target_project uuid,actor integer,target_invoice uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.purch_workflow_policy(policy_key,target_project);
    IF NOT EXISTS (
        SELECT FROM public.purchasing_syntheticinvoiceworkflowdraft item
        WHERE item.invoice_id=target_invoice AND item.policy_id=policy_key
    ) THEN
        RAISE EXCEPTION 'Invoice unavailable in this workflow' USING ERRCODE='42501';
    END IF;
    RETURN public.purch_entry_read(target_project,actor,target_invoice);
END
$$;

CREATE FUNCTION public.purch_workflow_create(policy_key bigint,target_project uuid,actor integer,replay_key uuid,
    source_receipt uuid,supplier_ref text,quantity_text text,price_text text,net_text text,document_ref text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    created jsonb;
    created_invoice uuid;
BEGIN
    -- Take authorization and project locks in the same order as #42 before
    -- accepting source evidence. Existing entry checks and locks still apply.
    PERFORM public.purch_entry_authorize(target_project,actor,true);
    PERFORM public.purch_workflow_policy(policy_key,target_project);
    IF source_receipt IS NULL OR source_receipt NOT IN (
        SELECT public.purch_workflow_evidence(policy_key,target_project)
    ) THEN
        RAISE EXCEPTION 'Source is outside this synthetic invoice policy' USING ERRCODE='22023';
    END IF;
    created := public.purch_entry_create(target_project,actor,replay_key,source_receipt,
        supplier_ref,quantity_text,price_text,net_text,document_ref);
    created_invoice := (created->>'id')::uuid;
    IF NOT coalesce((created->>'replayed')::boolean,false) THEN
        INSERT INTO public.purchasing_syntheticinvoiceworkflowdraft(invoice_id,policy_id)
        VALUES (created_invoice,policy_key);
    ELSIF NOT EXISTS (
        SELECT FROM public.purchasing_syntheticinvoiceworkflowdraft item
        WHERE item.invoice_id=created_invoice AND item.policy_id=policy_key
    ) THEN
        RAISE EXCEPTION 'An existing draft outside the workflow cannot be adopted' USING ERRCODE='23505';
    END IF;
    RETURN created;
END
$$;

CREATE TRIGGER purch_workflow_policy_immutable BEFORE UPDATE OR DELETE ON public.purchasing_syntheticinvoiceworkflowpolicy
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_workflow_draft_immutable BEFORE UPDATE OR DELETE ON public.purchasing_syntheticinvoiceworkflowdraft
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

REVOKE ALL ON TABLE public.purchasing_syntheticinvoiceworkflowpolicy, public.purchasing_syntheticinvoiceworkflowdraft FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purch_workflow_policy(bigint,uuid), public.purch_workflow_evidence(bigint,uuid),
    public.purch_workflow_sources(bigint,uuid,integer), public.purch_workflow_queue(bigint,uuid,integer),
    public.purch_workflow_read(bigint,uuid,integer,uuid),
    public.purch_workflow_create(bigint,uuid,integer,uuid,uuid,text,text,text,text,text) FROM PUBLIC;

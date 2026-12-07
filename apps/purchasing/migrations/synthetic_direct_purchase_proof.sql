CREATE FUNCTION public.purch_direct_proof_scope(entitlement_key bigint,target_project uuid,actor integer)
RETURNS public.purchasing_syntheticdirectpurchaseentitlement
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE scope public.purchasing_syntheticdirectpurchaseentitlement%ROWTYPE;
BEGIN
    IF current_database() !~ '^erp_direct_purchase_[a-f0-9]{12}$'
       OR session_user !~ '^erp_direct_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Isolated synthetic purchase evidence only' USING ERRCODE='42501';
    END IF;
    SELECT e.* INTO scope
    FROM public.purchasing_syntheticdirectpurchaseentitlement e
    JOIN public.projects_project project ON project.id=e.project_id
    JOIN public.projects_party vendor ON vendor.id=e.supplier_id
    JOIN public.projects_party company ON company.id=e.company_id
    JOIN public.projects_worknode node ON node.id=e.work_node_id AND node.project_id=e.project_id
    JOIN public.auth_user employee ON employee.id=e.recorder_id
    JOIN public.auth_user_groups membership ON membership.user_id=employee.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=employee.id AND access.project_id=e.project_id
    WHERE e.id=entitlement_key AND e.project_id=target_project AND e.recorder_id=actor
      AND e.version='SYN-DIRECT-PROOF/v1' AND project.status='ACTIVE'
      AND company.active AND company.identity_kind='COMPANY' AND vendor.active AND vendor.identity_kind='EXTERNAL'
      AND node.node_type='ITEM' AND node.status='ACTIVE'
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=node.id AND child.status='ACTIVE')
      AND btrim(e.item_code) <> '' AND btrim(e.unit) <> ''
      AND employee.is_active AND staff.name='ERP_EMPLOYEE' AND access.active AND access.role='OPERATOR';
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable project purchase proof' USING ERRCODE='42501'; END IF;
    RETURN scope;
END
$$;

CREATE FUNCTION public.purch_direct_proof_read(entitlement_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.purchasing_syntheticdirectpurchaseentitlement%ROWTYPE;
    result jsonb;
BEGIN
    scope := public.purch_direct_proof_scope(entitlement_key,target_project,actor);
    SELECT jsonb_build_object('supplier',supplier.name,'item',scope.item_code,'unit',scope.unit,
        'proof', CASE WHEN saved.id IS NULL THEN NULL ELSE jsonb_build_object(
          'reference',purchase.document_reference,'quantity',line.quantity,'price',line.unit_price,
          'recorder',employee.username,'recorded_at',saved.recorded_at) END)
    INTO STRICT result FROM public.projects_party supplier
    LEFT JOIN public.purchasing_syntheticdirectpurchaserecord saved ON saved.entitlement_id=scope.id
    LEFT JOIN public.purchasing_purchaseline line ON line.id=saved.purchase_line_id
    LEFT JOIN public.purchasing_purchaseevidence purchase ON purchase.id=line.purchase_id
    LEFT JOIN public.auth_user employee ON employee.id=saved.recorded_by_id
    WHERE supplier.id=scope.supplier_id;
    RETURN result;
END
$$;

CREATE FUNCTION public.purch_direct_proof_record(entitlement_key bigint,target_project uuid,actor integer,
    replay_key uuid,reference_text text,quantity_text text,price_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.purchasing_syntheticdirectpurchaseentitlement%ROWTYPE;
    prior public.purchasing_syntheticdirectpurchaserecord%ROWTYPE;
    source_key uuid := gen_random_uuid();
    line_key uuid := gen_random_uuid();
    quantity_value numeric(20,4);
    price_value numeric(20,4);
    digest text;
    source_identity text;
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.purch_direct_proof_scope(entitlement_key,target_project,actor);
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable purchase project' USING ERRCODE='42501'; END IF;
    scope := public.purch_direct_proof_scope(entitlement_key,target_project,actor);
    PERFORM FROM public.projects_party WHERE id IN (scope.company_id,scope.supplier_id) ORDER BY id FOR SHARE;
    PERFORM FROM public.projects_worknode WHERE id=scope.work_node_id FOR SHARE;
    scope := public.purch_direct_proof_scope(entitlement_key,target_project,actor);
    IF replay_key IS NULL OR reference_text IS NULL OR quantity_text IS NULL OR price_text IS NULL
       OR reference_text !~ '^[^[:cntrl:]]{1,160}$' OR reference_text ~ '^[[:space:]]*$'
       OR quantity_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
       OR price_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        RAISE EXCEPTION 'Malformed purchase proof' USING ERRCODE='22023';
    END IF;
    reference_text := btrim(reference_text);
    quantity_value := quantity_text::numeric;
    price_value := price_text::numeric;
    IF quantity_value<=0 OR price_value<=0 THEN
        RAISE EXCEPTION 'Positive synthetic quantity and price required' USING ERRCODE='22023';
    END IF;
    source_identity := 'SYN-DIRECT-PROOF/v1:' || encode(sha256(convert_to(reference_text,'UTF8')),'hex');
    digest := encode(sha256(convert_to(jsonb_build_array(scope.id,scope.company_id,target_project,
        scope.supplier_id,scope.work_node_id,actor,source_identity,scope.item_code,scope.unit,
        quantity_value,price_value)::text,'UTF8')),'hex');
    SELECT * INTO prior FROM public.purchasing_syntheticdirectpurchaserecord WHERE entitlement_id=scope.id;
    IF FOUND AND (prior.request_key<>replay_key OR prior.request_digest<>digest) THEN
        RAISE EXCEPTION 'Existing purchase proof is immutable' USING ERRCODE='23505';
    END IF;
    IF EXISTS (
        SELECT FROM public.purchasing_purchaseevidence p
        WHERE p.project_id=target_project AND p.supplier_id=scope.supplier_id
          AND (p.identity=source_identity OR btrim(p.document_reference) COLLATE "C"=reference_text COLLATE "C")
          AND NOT EXISTS (SELECT FROM public.purchasing_purchaseline line
                          WHERE line.id=prior.purchase_line_id AND line.purchase_id=p.id)
    ) THEN RAISE EXCEPTION 'Existing purchase reference is not adopted' USING ERRCODE='23505'; END IF;
    IF prior.id IS NOT NULL THEN RETURN prior.purchase_line_id; END IF;
    INSERT INTO public.purchasing_purchaseevidence(id,project_id,supplier_id,identity,document_reference,route,currency)
      VALUES(source_key,target_project,scope.supplier_id,source_identity,reference_text,'DIRECT','EGP');
    INSERT INTO public.purchasing_purchaseline(id,purchase_id,number,item_code,kind,work_node_id,quantity,unit,unit_price)
      VALUES(line_key,source_key,1,scope.item_code,'SERVICE',scope.work_node_id,quantity_value,scope.unit,price_value);
    INSERT INTO public.purchasing_syntheticdirectpurchaserecord
      (entitlement_id,purchase_line_id,recorded_by_id,recorded_at,request_key,request_digest)
      VALUES(entitlement_key,line_key,actor,clock_timestamp(),replay_key,digest);
    RETURN line_key;
END
$$;

CREATE TRIGGER purch_freeze_direct_entitlement BEFORE UPDATE OR DELETE ON public.purchasing_syntheticdirectpurchaseentitlement
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_direct_provenance BEFORE UPDATE OR DELETE ON public.purchasing_syntheticdirectpurchaserecord
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON TABLE public.purchasing_syntheticdirectpurchaseentitlement,
    public.purchasing_syntheticdirectpurchaserecord FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purch_direct_proof_scope(bigint,uuid,integer),
    public.purch_direct_proof_read(bigint,uuid,integer),
    public.purch_direct_proof_record(bigint,uuid,integer,uuid,text,text,text) FROM PUBLIC;

CREATE FUNCTION public.purch_service_acceptance_scope(entitlement_key bigint,target_project uuid,actor integer)
RETURNS uuid LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    line_id uuid;
BEGIN
    IF current_database() !~ '^erp_service_receipt_[a-f0-9]{12}$'
       OR session_user !~ '^erp_receipt_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Service evidence recording is an isolated synthetic test only' USING ERRCODE='42501';
    END IF;
    SELECT line.id INTO line_id
    FROM public.purchasing_syntheticserviceacceptanceentitlement scope
    JOIN public.purchasing_purchaseline line ON line.id=scope.purchase_line_id
    JOIN public.purchasing_purchaseevidence purchase ON purchase.id=line.purchase_id
    JOIN public.projects_party supplier ON supplier.id=purchase.supplier_id
    JOIN public.projects_project project ON project.id=scope.project_id
    JOIN public.auth_user employee ON employee.id=scope.recorder_id
    JOIN public.auth_user_groups membership ON membership.user_id=employee.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=employee.id AND access.project_id=scope.project_id
    WHERE scope.id=entitlement_key AND scope.project_id=target_project AND scope.recorder_id=actor
      AND scope.version='SYN-SERVICE-ACCEPT/v1' AND purchase.project_id=target_project
      AND project.status='ACTIVE' AND employee.is_active AND staff.name='ERP_EMPLOYEE'
      AND access.active AND access.role='OPERATOR'
      AND supplier.identity_kind='EXTERNAL' AND supplier.active AND purchase.route='DIRECT' AND line.kind='SERVICE'
      AND (line.work_node_id IS NULL OR EXISTS (
          SELECT FROM public.projects_worknode node WHERE node.id=line.work_node_id AND node.project_id=scope.project_id
      ));
    IF line_id IS NULL THEN
        RAISE EXCEPTION 'Service acceptance evidence is not available to this employee' USING ERRCODE='42501';
    END IF;
    RETURN line_id;
END
$$;

CREATE FUNCTION public.purch_service_acceptance_read(entitlement_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    target_line_key uuid;
    result jsonb;
BEGIN
    target_line_key := public.purch_service_acceptance_scope(entitlement_key,target_project,actor);
    SELECT jsonb_build_object(
        'item',line.item_code,'unit',line.unit,'purchased',line.quantity,'purchase',buy.document_reference,
        'has_other_receipt', EXISTS (
            SELECT FROM public.purchasing_receiptline existing
            WHERE existing.purchase_line_id=line.id AND existing.id IS DISTINCT FROM receipt_line.id
        ),
        'proof', CASE WHEN saved.id IS NULL THEN NULL ELSE jsonb_build_object(
            'ref',receipt.document_reference,'received',receipt_line.received,'accepted',receipt_line.accepted,
            'rejected',receipt_line.rejected,'pending',receipt_line.received-receipt_line.accepted-receipt_line.rejected,
            'not_received',line.quantity-receipt_line.received,'reason',saved.rejection_reason,
            'recorder',employee.username,'recorded_at',saved.recorded_at) END
    ) INTO STRICT result
    FROM public.purchasing_purchaseline line
    JOIN public.purchasing_purchaseevidence buy ON buy.id=line.purchase_id
    LEFT JOIN public.purchasing_syntheticserviceacceptancerecord saved ON saved.entitlement_id=entitlement_key
    LEFT JOIN public.purchasing_receiptline receipt_line ON receipt_line.id=saved.receipt_line_id
    LEFT JOIN public.purchasing_receiptevidence receipt ON receipt.id=receipt_line.receipt_id
    LEFT JOIN public.auth_user employee ON employee.id=saved.recorded_by_id
    WHERE line.id=target_line_key;
    RETURN result;
END
$$;

CREATE FUNCTION public.purch_service_acceptance_record(entitlement_key bigint,target_project uuid,actor integer,
    replay_key uuid,reference_text text,received_text text,accepted_text text,rejected_text text,reason_text text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    line_id uuid;
    line public.purchasing_purchaseline%ROWTYPE;
    prior record;
    digest text;
    received_qty numeric(20,4);
    accepted_qty numeric(20,4);
    rejected_qty numeric(20,4);
    receipt_key uuid := gen_random_uuid();
    receipt_line_key uuid := gen_random_uuid();
BEGIN
    -- Same authorization and project serialization as the existing #34
    -- evidence writer trigger. Recheck project/entitlement before using it.
    PERFORM public.erp_lock_authorization();
    PERFORM public.purch_service_acceptance_scope(entitlement_key,target_project,actor);
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unavailable evidence project' USING ERRCODE='42501';
    END IF;
    line_id := public.purch_service_acceptance_scope(entitlement_key,target_project,actor);
    SELECT * INTO STRICT line FROM public.purchasing_purchaseline WHERE id=line_id;
    IF replay_key IS NULL OR reference_text IS NULL OR reason_text IS NULL
       OR received_text IS NULL OR accepted_text IS NULL OR rejected_text IS NULL
       OR reference_text !~ '^[^[:cntrl:]]{1,160}$' OR reference_text ~ '^\s*$'
       OR reason_text !~ '^[^[:cntrl:]]{0,240}$'
       OR received_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
       OR accepted_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
       OR rejected_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        RAISE EXCEPTION 'The evidence reference, quantities or rejection reason is malformed' USING ERRCODE='22023';
    END IF;
    reference_text := btrim(reference_text);
    reason_text := btrim(reason_text);
    received_qty := received_text::numeric;
    accepted_qty := accepted_text::numeric;
    rejected_qty := rejected_text::numeric;
    IF NOT (0<received_qty AND received_qty<=line.quantity
            AND accepted_qty+rejected_qty<=received_qty
            AND ((rejected_qty>0)=(reason_text<>''))) THEN
        RAISE EXCEPTION 'Receipt quantities or rejection reason do not satisfy the isolated evidence contract'
            USING ERRCODE='22023';
    END IF;
    digest := encode(sha256(convert_to(jsonb_build_array(entitlement_key,target_project,actor,line_id,
        reference_text,received_qty,accepted_qty,rejected_qty,reason_text)::text,'UTF8')),'hex');
    SELECT previous.receipt_line_id, previous.request_key, previous.request_digest
      INTO prior FROM public.purchasing_syntheticserviceacceptancerecord previous
      WHERE previous.entitlement_id=entitlement_key;
    IF FOUND THEN
        IF prior.request_key=replay_key AND prior.request_digest=digest THEN
            RETURN jsonb_build_object('id',prior.receipt_line_id,'replayed',true);
        END IF;
        RAISE EXCEPTION 'The first partial evidence is already recorded; another document or changed retry is unsupported'
            USING ERRCODE='23505';
    END IF;
    IF EXISTS (SELECT FROM public.purchasing_receiptline r WHERE r.purchase_line_id=line_id) THEN
        RAISE EXCEPTION 'Existing evidence cannot be adopted or added to by this single-receipt pilot' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.purchasing_receiptevidence(id,purchase_id,document_reference)
      VALUES (receipt_key,line.purchase_id,reference_text);
    INSERT INTO public.purchasing_receiptline(id,receipt_id,purchase_line_id,coverage_reference,received,accepted,rejected,unit,service_effect_id)
      VALUES (receipt_line_key,receipt_key,line_id,'SYN-SVC-ACCEPT:'||receipt_key::text,
              received_qty,accepted_qty,rejected_qty,line.unit,NULL);
    INSERT INTO public.purchasing_syntheticserviceacceptancerecord
        (entitlement_id,receipt_line_id,request_key,request_digest,recorded_by_id,recorded_at,rejection_reason)
      VALUES (entitlement_key,receipt_line_key,replay_key,digest,actor,clock_timestamp(),reason_text);
    RETURN jsonb_build_object('id',receipt_line_key,'replayed',false);
END
$$;

CREATE TRIGGER purch_freeze_svc_accept_entitlement BEFORE UPDATE OR DELETE ON public.purchasing_syntheticserviceacceptanceentitlement
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER purch_freeze_svc_accept_provenance BEFORE UPDATE OR DELETE ON public.purchasing_syntheticserviceacceptancerecord
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON TABLE public.purchasing_syntheticserviceacceptanceentitlement,
                    public.purchasing_syntheticserviceacceptancerecord FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purch_service_acceptance_scope(bigint,uuid,integer),
    public.purch_service_acceptance_read(bigint,uuid,integer),
    public.purch_service_acceptance_record(bigint,uuid,integer,uuid,text,text,text,text,text) FROM PUBLIC;

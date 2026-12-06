-- No deployment grants. Only the disposable test database's restricted role can
-- receive entry EXECUTE via the separate test bootstrap.
CREATE FUNCTION public.purch_entry_authorize(target_project uuid, actor integer, writing boolean)
RETURNS text LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $$
DECLARE
    project_role text;
BEGIN
    IF current_database() !~ '^erp_invoice_entry_[a-z0-9_]+$'
       OR session_user !~ '^erp_entry_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Invoice entry is restricted to the isolated test runtime' USING ERRCODE='42501';
    END IF;
    IF writing THEN
        PERFORM public.erp_lock_authorization();
    END IF;
    SELECT access.role INTO project_role
    FROM public.auth_user employee
    JOIN public.auth_user_groups membership ON membership.user_id=employee.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=employee.id AND access.project_id=target_project
    JOIN public.projects_project project ON project.id=access.project_id
    WHERE employee.id=actor AND employee.is_active AND staff.name='ERP_EMPLOYEE'
      AND access.active AND project.status='ACTIVE'
      AND access.role IN ('OPERATOR','MANAGER');
    IF project_role IS NULL OR (writing AND project_role <> 'OPERATOR') THEN
        RAISE EXCEPTION 'Invoice entry unavailable' USING ERRCODE='42501';
    END IF;
    IF writing THEN
        PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Invoice entry unavailable' USING ERRCODE='42501';
        END IF;
    END IF;
    RETURN project_role;
END;
$$;

CREATE FUNCTION public.purch_entry_sources(target_project uuid, actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF public.purch_entry_authorize(target_project,actor,false) <> 'OPERATOR' THEN
        RAISE EXCEPTION 'Invoice entry unavailable' USING ERRCODE='42501';
    END IF;
    RETURN coalesce((
        SELECT jsonb_agg(jsonb_build_object('id', accepted.id, 'item', purch_line.item_code,
                   'unit', purch_line.unit, 'purchase', purchase.document_reference,
                   'receipt', receipt.document_reference) ORDER BY accepted.id)
        FROM public.purchasing_receiptline accepted
        JOIN public.purchasing_receiptevidence receipt ON receipt.id=accepted.receipt_id
        JOIN public.purchasing_purchaseline purch_line ON purch_line.id=accepted.purchase_line_id
        JOIN public.purchasing_purchaseevidence purchase ON purchase.id=purch_line.purchase_id
        JOIN public.projects_party supplier ON supplier.id=purchase.supplier_id
        WHERE purchase.project_id=target_project AND purchase.route='DIRECT' AND purchase.currency='EGP'
          AND purch_line.kind='SERVICE' AND accepted.accepted>0 AND receipt.purchase_id=purchase.id
          AND accepted.unit=purch_line.unit AND supplier.active AND supplier.identity_kind='EXTERNAL'
          AND (purch_line.work_node_id IS NULL OR EXISTS (
              SELECT FROM public.projects_worknode node WHERE node.id=purch_line.work_node_id AND node.project_id=target_project
          ))
          AND 1=(SELECT count(*) FROM public.purchasing_receiptline other
                 WHERE other.purchase_line_id=purch_line.id AND other.accepted>0)
    ), '[]'::jsonb);
END;
$$;

CREATE FUNCTION public.purch_entry_read(target_project uuid, actor integer, target_invoice uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    role_name text;
    result jsonb;
BEGIN
    role_name := public.purch_entry_authorize(target_project,actor,false);
    SELECT jsonb_build_object('id', invoice.id, 'reference', invoice.supplier_reference,
        'currency', invoice.currency, 'quantity', item.quantity, 'price', item.unit_price,
        'net', proof.documented_net, 'document', proof.reference, 'preparer', author.username,
        'purchase', purchase.document_reference, 'receipt', receipt.document_reference,
        'ready', snapshot.value->'ready', 'reasons', snapshot.value->'reasons', 'lines', snapshot.value->'lines')
      INTO result
    FROM public.purchasing_syntheticinvoiceentry intake
    JOIN public.purchasing_supplierinvoice invoice ON invoice.id=intake.invoice_id
    JOIN public.auth_user author ON author.id=intake.preparer_id
    JOIN public.purchasing_invoiceline item ON item.invoice_id=invoice.id AND item.number=1
    JOIN public.purchasing_invoicenetevidence proof ON proof.invoice_id=invoice.id AND proof.revision=1
    JOIN public.purchasing_receiptline accepted ON accepted.id=intake.receipt_line_id
    JOIN public.purchasing_receiptevidence receipt ON receipt.id=accepted.receipt_id
    JOIN public.purchasing_purchaseevidence purchase ON purchase.id=receipt.purchase_id
    CROSS JOIN LATERAL (SELECT public.purch_readiness_snapshot(invoice.id) value) snapshot
    WHERE intake.invoice_id=target_invoice AND invoice.project_id=target_project
      AND (intake.preparer_id=actor OR role_name='MANAGER');
    IF result IS NULL THEN
        RAISE EXCEPTION 'Invoice entry unavailable' USING ERRCODE='42501';
    END IF;
    RETURN result;
END;
$$;

CREATE FUNCTION public.purch_entry_create(target_project uuid, actor integer, replay_key uuid,
    source_receipt uuid, supplier_ref text, quantity_text text, price_text text, net_text text, doc_ref text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    source record;
    digest text;
    prior record;
    invoice_id_value uuid;
    qty numeric;
    price numeric;
BEGIN
    PERFORM public.purch_entry_authorize(target_project,actor,true);
    IF replay_key IS NULL OR source_receipt IS NULL OR supplier_ref IS NULL OR doc_ref IS NULL
       OR quantity_text IS NULL OR price_text IS NULL OR net_text IS NULL
       OR supplier_ref !~ '^[^[:cntrl:]]{1,160}$' OR supplier_ref ~ '^\s*$'
       OR doc_ref !~ '^[^[:cntrl:]]{1,160}$' OR doc_ref ~ '^\s*$'
       OR quantity_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
       OR price_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
       OR net_text !~ '^[0-9]{1,18}\.[0-9]{2}$' THEN
        RAISE EXCEPTION 'Invalid synthetic invoice input' USING ERRCODE='22023';
    END IF;
    qty := quantity_text::numeric(20,4);
    price := price_text::numeric(20,4);
    supplier_ref := btrim(supplier_ref);
    doc_ref := btrim(doc_ref);
    IF qty <= 0 OR qty * price <> net_text::numeric THEN
        RAISE EXCEPTION 'Documented net must equal exact extended line price' USING ERRCODE='22023';
    END IF;
    digest := encode(sha256(convert_to(jsonb_build_array(
        target_project, source_receipt, supplier_ref, qty, price, net_text::numeric(20,2), doc_ref
    )::text,'UTF8')),'hex');
    SELECT item.invoice_id, item.request_digest INTO prior
      FROM public.purchasing_syntheticinvoiceentry item
     WHERE item.preparer_id=actor AND item.request_key=replay_key;
    IF FOUND THEN
        IF prior.request_digest IS DISTINCT FROM digest THEN
            RAISE EXCEPTION 'Invoice retry does not match the saved draft' USING ERRCODE='23505';
        END IF;
        RETURN jsonb_build_object('id',prior.invoice_id,'replayed',true);
    END IF;
    SELECT accepted.id AS acceptance_id, purch_line.id AS purchase_line_id, purch_line.item_code,
           purch_line.unit, purchase.supplier_id
      INTO source
    FROM public.purchasing_receiptline accepted
    JOIN public.purchasing_receiptevidence receipt ON receipt.id=accepted.receipt_id
    JOIN public.purchasing_purchaseline purch_line ON purch_line.id=accepted.purchase_line_id
    JOIN public.purchasing_purchaseevidence purchase ON purchase.id=purch_line.purchase_id
    WHERE accepted.id=source_receipt AND purchase.project_id=target_project
      AND receipt.purchase_id=purchase.id AND purchase.route='DIRECT' AND purchase.currency='EGP'
      AND purch_line.kind='SERVICE' AND accepted.unit=purch_line.unit AND accepted.accepted>0
      AND (purch_line.work_node_id IS NULL OR EXISTS (
          SELECT FROM public.projects_worknode node WHERE node.id=purch_line.work_node_id AND node.project_id=target_project
      ))
      AND 1=(SELECT count(*) FROM public.purchasing_receiptline other
             WHERE other.purchase_line_id=purch_line.id AND other.accepted>0);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Direct purchase and acceptance do not satisfy the test scope' USING ERRCODE='22023';
    END IF;
    PERFORM FROM public.projects_party
    WHERE id=source.supplier_id AND active AND identity_kind='EXTERNAL' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Supplier unavailable' USING ERRCODE='22023';
    END IF;
    INSERT INTO public.purchasing_supplierinvoice(id,project_id,supplier_id,supplier_reference,currency)
    VALUES (gen_random_uuid(),target_project,source.supplier_id,supplier_ref,'EGP')
    RETURNING id INTO invoice_id_value;
    INSERT INTO public.purchasing_invoiceline(id,invoice_id,number,purchase_line_id,item_code,quantity,unit,unit_price)
    VALUES (gen_random_uuid(),invoice_id_value,1,source.purchase_line_id,source.item_code,qty,source.unit,price);
    INSERT INTO public.purchasing_invoicenetevidence(invoice_id,revision,reference,shape,documented_net,prepared_by_id)
    VALUES (invoice_id_value,1,doc_ref,'LINE_NET_ONLY',net_text,actor);
    INSERT INTO public.purchasing_syntheticinvoiceentry
        (invoice_id,receipt_line_id,preparer_id,request_key,request_digest)
    VALUES (invoice_id_value,source_receipt,actor,replay_key,digest);
    -- This can reserve accepted quantities but cannot approve or write finance.
    PERFORM public.purch_invoice_readiness(invoice_id_value,actor,NULL);
    -- Keep the selected acceptance and the matching result inseparable, even
    -- if privileged fixture administration appended evidence after selection.
    IF EXISTS (
        SELECT FROM public.purchasing_matchallocation allocation
        JOIN public.purchasing_invoiceline line ON line.id=allocation.decision_id
        WHERE line.invoice_id=invoice_id_value AND allocation.receipt_line_id<>source_receipt
    ) THEN
        RAISE EXCEPTION 'Matching selected different acceptance evidence' USING ERRCODE='22023';
    END IF;
    RETURN jsonb_build_object('id',invoice_id_value,'replayed',false);
END;
$$;

CREATE TRIGGER purch_freeze_entry BEFORE UPDATE OR DELETE ON public.purchasing_syntheticinvoiceentry
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON TABLE public.purchasing_syntheticinvoiceentry FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purch_entry_authorize(uuid,integer,boolean),
    public.purch_entry_sources(uuid,integer), public.purch_entry_read(uuid,integer,uuid),
    public.purch_entry_create(uuid,integer,uuid,uuid,text,text,text,text,text) FROM PUBLIC;

CREATE FUNCTION public.purch_entry_queue(target_project uuid, actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF public.purch_entry_authorize(target_project,actor,false) <> 'MANAGER' THEN
        RAISE EXCEPTION 'Invoice review queue unavailable' USING ERRCODE='42501';
    END IF;
    RETURN coalesce((
        SELECT jsonb_agg(jsonb_build_object('id', shortlist.invoice_id, 'reference', shortlist.supplier_reference,
            'ready', public.purch_readiness_snapshot(shortlist.invoice_id)->'ready') ORDER BY shortlist.invoice_id)
        FROM (
            SELECT intake.invoice_id, invoice.supplier_reference
            FROM public.purchasing_syntheticinvoiceentry intake
            JOIN public.purchasing_supplierinvoice invoice ON invoice.id=intake.invoice_id
            WHERE invoice.project_id=target_project
            ORDER BY intake.invoice_id
            LIMIT 100
        ) shortlist
    ), '[]'::jsonb);
END;
$$;
REVOKE ALL ON FUNCTION public.purch_entry_queue(uuid,integer) FROM PUBLIC;

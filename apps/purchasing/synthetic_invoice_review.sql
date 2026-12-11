-- Installed only by the isolated browser fixture. Never part of Django migrations.
DO $$
BEGIN
    IF current_database() !~ '^erp_invoice_entry_policy_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::integer / 10000 <> 18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'Dedicated synthetic PostgreSQL 18 lab required' USING ERRCODE='42501';
    END IF;
END $$;

CREATE TABLE public.synthetic_invoice_review_scope (
    policy_id bigint PRIMARY KEY REFERENCES public.purchasing_syntheticinvoiceworkflowpolicy(id),
    runtime name NOT NULL,
    database_oid oid NOT NULL,
    preparer integer NOT NULL REFERENCES public.auth_user(id),
    manager integer NOT NULL REFERENCES public.auth_user(id),
    CHECK (preparer <> manager)
);
-- A pre-commissioned, existing lab attachment belongs to one receipt and policy.
CREATE TABLE public.synthetic_invoice_review_attachment (
    policy_id bigint NOT NULL REFERENCES public.synthetic_invoice_review_scope(policy_id),
    receipt_line_id uuid NOT NULL REFERENCES public.purchasing_receiptline(id),
    reference text NOT NULL CHECK (reference ~ '^[A-Z0-9-]{1,80}$'),
    payload bytea NOT NULL CHECK (octet_length(payload) BETWEEN 8 AND 1048576
        AND substring(payload FROM 1 FOR 5)=decode('255044462d','hex')),
    PRIMARY KEY (policy_id,receipt_line_id)
);
CREATE TRIGGER synthetic_invoice_review_attachment_immutable BEFORE UPDATE OR DELETE
ON public.synthetic_invoice_review_attachment FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON public.synthetic_invoice_review_attachment FROM PUBLIC;

CREATE TABLE public.synthetic_invoice_review_event (
    invoice uuid NOT NULL,
    sequence integer NOT NULL CHECK (sequence > 0),
    policy_id bigint NOT NULL REFERENCES public.synthetic_invoice_review_scope(policy_id),
    actor integer NOT NULL REFERENCES public.auth_user(id),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    state text NOT NULL CHECK (state IN ('SUBMITTED','RETURNED','REVIEWED','PREPARED','POSTED')),
    source_id uuid NOT NULL REFERENCES public.purchasing_receiptline(id),
    supplier_reference text NOT NULL,
    snapshot jsonb NOT NULL,
    source jsonb NOT NULL,
    note text NOT NULL,
    review_fingerprint text CHECK (review_fingerprint ~ '^[0-9a-f]{64}$'),
    contract_invoice_id uuid REFERENCES public.purchasing_supplierinvoice(id),
    evidence_id bigint REFERENCES public.purchasing_invoicenetevidence(id),
    readiness_fingerprint text CHECK (readiness_fingerprint ~ '^[0-9a-f]{64}$'),
    posting_receipt_id uuid UNIQUE REFERENCES public.accounting_postingreceipt(id),
    CHECK ((state='POSTED') = (posting_receipt_id IS NOT NULL)),
    CHECK ((state IN ('PREPARED','POSTED')) = (review_fingerprint IS NOT NULL)),
    CHECK (
        (state='POSTED' AND contract_invoice_id IS NOT NULL
            AND evidence_id IS NOT NULL AND readiness_fingerprint IS NOT NULL)
        OR (state<>'POSTED' AND contract_invoice_id IS NULL
            AND evidence_id IS NULL AND readiness_fingerprint IS NULL)
    ),
    PRIMARY KEY (invoice, sequence)
);
CREATE UNIQUE INDEX synthetic_invoice_review_one_number
ON public.synthetic_invoice_review_event (policy_id, (source->>'supplier_id'), supplier_reference)
WHERE sequence=1;
CREATE TRIGGER synthetic_invoice_review_event_immutable BEFORE UPDATE OR DELETE
ON public.synthetic_invoice_review_event FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER synthetic_invoice_review_scope_immutable BEFORE UPDATE OR DELETE
ON public.synthetic_invoice_review_scope FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON public.synthetic_invoice_review_scope, public.synthetic_invoice_review_event FROM PUBLIC;

-- Project locking in the caller serializes this read with the purchasing allocator.
CREATE FUNCTION public.synthetic_invoice_review_quote(policy_key bigint, project uuid, receipt_line uuid)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('purchase',p.document_reference,'receipt',r.document_reference,
        'coverage',a.coverage_reference,'supplier_id',p.supplier_id,'supplier',supplier.name,
        'item',l.item_code,'unit',l.unit,'accepted',a.accepted::text,'ordered',l.quantity::text,
        'available',available.qty::text,'price',l.unit_price::text,'currency',p.currency,
        'attachment_reference',attachment.reference,
        'attachment_sha256',encode(sha256(attachment.payload),'hex'),
        'expected_net',CASE WHEN extended.net=trunc(extended.net,2) AND extended.net<1e18
                            THEN extended.net::numeric(20,2)::text END)
    FROM public.purchasing_receiptline a
    JOIN public.purchasing_receiptevidence r ON r.id=a.receipt_id
    JOIN public.purchasing_purchaseline l ON l.id=a.purchase_line_id
    JOIN public.purchasing_purchaseevidence p ON p.id=l.purchase_id
    JOIN public.projects_party supplier ON supplier.id=p.supplier_id
    LEFT JOIN public.synthetic_invoice_review_attachment attachment
      ON attachment.policy_id=policy_key AND attachment.receipt_line_id=a.id
    CROSS JOIN LATERAL (
        SELECT greatest(0,least(a.accepted-coalesce(sum(m.quantity) FILTER (WHERE m.receipt_line_id=a.id),0),
                                l.quantity-coalesce(sum(m.quantity),0)))::numeric(20,4) AS qty
        FROM public.purchasing_matchallocation m
        JOIN public.purchasing_receiptline covered ON covered.id=m.receipt_line_id
        WHERE covered.purchase_line_id=l.id
    ) available
    CROSS JOIN LATERAL (SELECT available.qty*l.unit_price AS net) extended
    WHERE a.id=receipt_line AND supplier.active AND supplier.identity_kind='EXTERNAL'
      AND available.qty>0 AND a.id IN (SELECT public.purch_workflow_evidence(policy_key,project));
$$;
REVOKE ALL ON FUNCTION public.synthetic_invoice_review_quote(bigint,uuid,uuid) FROM PUBLIC;

CREATE FUNCTION public.synthetic_invoice_review(
    policy_key bigint, project uuid, employee integer, command text,
    target uuid, expected integer, input jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    commissioned public.synthetic_invoice_review_scope%ROWTYPE;
    latest public.synthetic_invoice_review_event%ROWTYPE;
    project_role text;
    source_id uuid;
    source jsonb;
    new_snapshot jsonb;
    invoice_ref text;
    note text := '';
    next_state text;
    qty numeric;
    price numeric;
    net numeric;
    qty_text text;
    price_text text;
    net_text text;
    confirmed boolean;
    contract_invoice uuid;
    pinned_evidence bigint;
    pinned_fingerprint text;
    reviewed_fingerprint text;
    readiness jsonb;
    decision jsonb;
    posting_receipt uuid;
    attachment_payload bytea;
BEGIN
    IF current_database() !~ '^erp_invoice_entry_policy_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::integer / 10000 <> 18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;
    PERFORM public.purch_workflow_policy(policy_key, project);
    SELECT * INTO commissioned FROM public.synthetic_invoice_review_scope scope
    WHERE scope.policy_id=policy_key AND scope.runtime=session_user
      AND scope.database_oid=(SELECT oid FROM pg_database WHERE datname=current_database());
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;
    IF command IN ('submit','correct','return','review','prepare','approve') THEN
        PERFORM public.erp_lock_authorization();
    END IF;
    project_role := public.purch_entry_authorize(project, employee, false);
    IF NOT coalesce((employee=commissioned.preparer AND project_role='OPERATOR'
                        AND public.acc_has_permission(employee,'acc_view')
                        AND public.acc_has_permission(employee,'acc_prepare'))
                 OR (employee=commissioned.manager AND project_role='MANAGER'),false) THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;

    IF command='scope' THEN
        RETURN to_jsonb(project_role);
    END IF;
    IF command='quote' AND project_role='OPERATOR' THEN
        RETURN public.synthetic_invoice_review_quote(policy_key,project,target);
    END IF;
    IF command='source_attachment' AND project_role='OPERATOR'
       AND public.synthetic_invoice_review_quote(policy_key,project,target) IS NOT NULL THEN
        SELECT a.payload INTO attachment_payload FROM public.synthetic_invoice_review_attachment a
        WHERE a.policy_id=policy_key AND a.receipt_line_id=target;
        RETURN to_jsonb(encode(attachment_payload,'hex'));
    END IF;
    IF command='list' THEN
        RETURN coalesce((SELECT jsonb_agg(to_jsonb(entries) ORDER BY entries.supplier_reference)
          FROM (SELECT DISTINCT ON (e.invoice) e.invoice,e.supplier_reference,e.state
                FROM public.synthetic_invoice_review_event e
                WHERE e.policy_id=policy_key ORDER BY e.invoice,e.sequence DESC) entries), '[]');
    END IF;
    IF target IS NULL THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;
    IF command='read' THEN
        IF NOT EXISTS (SELECT FROM public.synthetic_invoice_review_event e
                       WHERE e.invoice=target AND e.policy_id=policy_key) THEN
            RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
        END IF;
        RETURN (SELECT jsonb_agg(to_jsonb(e) ORDER BY e.sequence)
                FROM public.synthetic_invoice_review_event e WHERE e.invoice=target AND e.policy_id=policy_key);
    END IF;
    IF command='attachment' THEN
        SELECT a.payload INTO attachment_payload
        FROM public.synthetic_invoice_review_event e
        JOIN public.synthetic_invoice_review_attachment a
          ON a.policy_id=e.policy_id AND a.receipt_line_id=e.source_id
         AND encode(sha256(a.payload),'hex')=e.source->>'attachment_sha256'
        WHERE e.invoice=target AND e.policy_id=policy_key ORDER BY e.sequence DESC LIMIT 1;
        RETURN to_jsonb(encode(attachment_payload,'hex'));
    END IF;
    IF command='approval_offer' AND employee=commissioned.manager THEN
        SELECT * INTO latest FROM public.synthetic_invoice_review_event e
        WHERE e.invoice=target AND e.policy_id=policy_key ORDER BY e.sequence DESC LIMIT 1;
        IF latest.state IS DISTINCT FROM 'PREPARED' OR latest.sequence IS DISTINCT FROM expected THEN
            RETURN NULL;
        END IF;
        IF latest.source IS DISTINCT FROM public.synthetic_invoice_review_quote(policy_key,project,latest.source_id)
           OR NOT (public.acc_has_permission(employee,'acc_view') AND public.acc_has_permission(employee,'acc_review')
                   AND public.acc_has_permission(employee,'acc_post')) THEN
            RETURN NULL;
        END IF;
        RETURN jsonb_build_object('review_fingerprint',latest.review_fingerprint,
            'attachment_sha256',latest.source->>'attachment_sha256',
            'day',timezone('Africa/Cairo',statement_timestamp())::date);
    END IF;
    IF NOT coalesce((command IN ('submit','correct','prepare') AND employee=commissioned.preparer)
                 OR (command IN ('return','review','approve') AND employee=commissioned.manager),false) THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;
    PERFORM FROM public.projects_project p WHERE p.id=project AND p.status='ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review unavailable' USING ERRCODE='42501';
    END IF;

    -- Serialize decisions and corrections for one invoice, then read committed history.
    PERFORM pg_advisory_xact_lock(hashtextextended('synthetic-invoice-review:' || target::text, 0));
    SELECT * INTO latest FROM public.synthetic_invoice_review_event e
    WHERE e.invoice=target AND e.policy_id=policy_key ORDER BY e.sequence DESC LIMIT 1;
    IF command='approve' AND NOT coalesce(public.acc_has_permission(employee,'acc_view'),false) THEN
        RAISE EXCEPTION 'Manager unavailable' USING ERRCODE='42501';
    END IF;
    IF command='approve' AND NOT EXISTS (
        SELECT FROM public.synthetic_invoice_review_attachment a
        WHERE a.policy_id=policy_key AND a.receipt_line_id=latest.source_id
          AND a.reference=latest.source->>'attachment_reference'
          AND encode(sha256(a.payload),'hex')=latest.source->>'attachment_sha256'
    ) THEN
        RAISE EXCEPTION 'Displayed attachment is unavailable' USING ERRCODE='40001';
    END IF;
    IF command='approve' AND latest.state='POSTED' AND latest.sequence=expected+1 THEN
        IF input - 'day' IS DISTINCT FROM jsonb_build_object('review_fingerprint',latest.review_fingerprint,
            'attachment_sha256',latest.source->>'attachment_sha256') THEN
            RAISE EXCEPTION 'Approval display changed' USING ERRCODE='40001';
        END IF;
        decision := public.purch_workflow_post(policy_key,project,employee,latest.contract_invoice_id,
            target,latest.readiness_fingerprint,(input->>'day')::date);
        IF (decision->>'receipt')::uuid IS DISTINCT FROM latest.posting_receipt_id
           OR NOT coalesce((decision->>'replayed')::boolean,false) THEN
            RAISE EXCEPTION 'Approval replay did not match' USING ERRCODE='40001';
        END IF;
        RETURN jsonb_build_object('invoice',target,'receipt',latest.posting_receipt_id);
    END IF;
    IF coalesce(latest.sequence,0) IS DISTINCT FROM expected
       OR (command='submit' AND latest.sequence IS NOT NULL)
       OR (command='correct' AND latest.state IS DISTINCT FROM 'RETURNED')
       OR (command='return' AND (latest.state IS NULL OR latest.state NOT IN ('SUBMITTED','REVIEWED','PREPARED')))
       OR (command='review' AND latest.state IS DISTINCT FROM 'SUBMITTED')
       OR (command='prepare' AND latest.state IS DISTINCT FROM 'REVIEWED')
       OR (command='approve' AND latest.state IS DISTINCT FROM 'PREPARED') THEN
        RAISE EXCEPTION 'Review state changed' USING ERRCODE='40001';
    END IF;

    IF command IN ('submit','correct') THEN
        IF command='submit' THEN
            source_id := (input->>'acceptance')::uuid;
            invoice_ref := btrim(input->>'supplier_reference');
            IF NOT coalesce(invoice_ref ~ '^[^[:cntrl:]]{1,160}$',false) THEN
                RAISE EXCEPTION 'Invalid supplier reference' USING ERRCODE='22023';
            END IF;
        ELSE
            source_id := latest.source_id;
            invoice_ref := latest.supplier_reference;
        END IF;
        source := public.synthetic_invoice_review_quote(policy_key,project,source_id);
        IF source IS NULL OR source IS DISTINCT FROM input->'quote' THEN
            RAISE EXCEPTION 'Source changed or unavailable' USING ERRCODE='40001';
        END IF;
        confirmed := input->'confirm_source'='true'::jsonb;
        qty_text := coalesce(nullif(input->>'quantity',''), CASE WHEN confirmed THEN source->>'available' END);
        price_text := coalesce(nullif(input->>'price',''), CASE WHEN confirmed THEN source->>'price' END);
        net_text := coalesce(nullif(input->>'net',''), CASE WHEN confirmed THEN source->>'expected_net' END);
        IF NOT coalesce(qty_text ~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
           AND price_text ~ '^[0-9]{1,16}(\.[0-9]{1,4})?$'
           AND net_text ~ '^[0-9]{1,18}\.[0-9]{2}$'
           AND btrim(input->>'document') ~ '^[^[:cntrl:]]{1,160}$',false) THEN
            RAISE EXCEPTION 'Invalid or unconfirmed invoice evidence' USING ERRCODE='22023';
        END IF;
        IF command='correct' THEN
            note := coalesce(btrim(input->>'correction_reason'),'');
            IF btrim(input->>'document') IS DISTINCT FROM latest.snapshot->>'document'
               AND char_length(note) NOT BETWEEN 1 AND 500 THEN
                RAISE EXCEPTION 'A changed document reference requires a reason' USING ERRCODE='22023';
            END IF;
        END IF;
        qty := qty_text::numeric(20,4);
        price := price_text::numeric(20,4);
        net := net_text::numeric(20,2);
        IF qty<=0 THEN
            RAISE EXCEPTION 'Invalid invoice quantity' USING ERRCODE='22023';
        END IF;
        new_snapshot := jsonb_build_object('document',btrim(input->>'document'),'quantity',qty::text,
            'price',price::text,'net',net::text,
            'entry_mode',CASE WHEN nullif(input->>'quantity','') IS NULL AND nullif(input->>'price','') IS NULL
                                   AND nullif(input->>'net','') IS NULL THEN 'SOURCE_CONFIRMED'
                              ELSE 'MANUAL_VALUES' END,
            'quantity_difference',(qty-(source->>'available')::numeric)::text,
            'price_difference',(price-(source->>'price')::numeric)::text,
            'net_difference',(net-qty*price)::text,
            'matched',qty<=(source->>'available')::numeric
                      AND price=(source->>'price')::numeric AND net=qty*price);
        next_state := 'SUBMITTED';
    ELSE
        source_id := latest.source_id;
        source := latest.source;
        invoice_ref := latest.supplier_reference;
        new_snapshot := latest.snapshot;
        IF command='return' THEN
            note := btrim(input->>'note');
            IF NOT coalesce(char_length(note) BETWEEN 1 AND 500,false) THEN
                RAISE EXCEPTION 'A return note is required' USING ERRCODE='22023';
            END IF;
            next_state := 'RETURNED';
        ELSIF command='review' THEN
            IF NOT (latest.snapshot->>'matched')::boolean OR source->>'attachment_sha256' IS NULL THEN
                RAISE EXCEPTION 'Review differences and missing attachment first' USING ERRCODE='22023';
            END IF;
            IF source IS DISTINCT FROM public.synthetic_invoice_review_quote(policy_key,project,source_id) THEN
                RAISE EXCEPTION 'Source changed or unavailable' USING ERRCODE='40001';
            END IF;
            next_state := 'REVIEWED';
        ELSIF command='prepare' THEN
            -- Freeze only the review submission. No purchasing invoice or allocation exists yet.
            IF source IS DISTINCT FROM public.synthetic_invoice_review_quote(policy_key,project,source_id) THEN
                RAISE EXCEPTION 'Source changed or unavailable' USING ERRCODE='40001';
            END IF;
            reviewed_fingerprint := encode(sha256(convert_to(jsonb_build_array(
                policy_key,project,target,expected+1,employee,source_id,invoice_ref,new_snapshot,source
            )::text,'UTF8')),'hex');
            next_state := 'PREPARED';
        ELSE
            reviewed_fingerprint := latest.review_fingerprint;
            IF input - 'day' IS DISTINCT FROM jsonb_build_object('review_fingerprint',reviewed_fingerprint,
                'attachment_sha256',source->>'attachment_sha256')
               OR source IS DISTINCT FROM public.synthetic_invoice_review_quote(policy_key,project,source_id) THEN
                RAISE EXCEPTION 'Approval display or source changed' USING ERRCODE='40001';
            END IF;
            -- Materialize the original preparer's authorisation for these exact immutable values.
            -- Any failed readiness or #44 result raises and rolls back this intake and allocation.
            IF latest.actor IS DISTINCT FROM commissioned.preparer
               OR NOT coalesce(public.acc_has_permission(latest.actor,'acc_view')
                               AND public.acc_has_permission(latest.actor,'acc_prepare'),false) THEN
                RAISE EXCEPTION 'Original preparer unavailable' USING ERRCODE='42501';
            END IF;
            decision := public.purch_workflow_create(policy_key,project,latest.actor,target,source_id,invoice_ref,
                new_snapshot->>'quantity',new_snapshot->>'price',new_snapshot->>'net',new_snapshot->>'document');
            IF coalesce((decision->>'replayed')::boolean,false) THEN
                RAISE EXCEPTION 'Unexpected existing intake' USING ERRCODE='40001';
            END IF;
            contract_invoice := (decision->>'id')::uuid;
            readiness := public.purch_readiness_snapshot(contract_invoice);
            IF NOT coalesce((readiness->>'ready')::boolean,false) THEN
                RAISE EXCEPTION 'No ready purchasing evidence for this submission' USING ERRCODE='40001';
            END IF;
            SELECT n.id INTO STRICT pinned_evidence FROM public.purchasing_invoicenetevidence n
            JOIN public.purchasing_supplierinvoice invoice ON invoice.id=n.invoice_id
            JOIN public.purchasing_syntheticinvoiceentry intake ON intake.invoice_id=invoice.id
            JOIN public.purchasing_invoiceline line ON line.invoice_id=invoice.id AND line.number=1
            WHERE invoice.id=contract_invoice AND invoice.project_id=project
              AND invoice.supplier_id=(source->>'supplier_id')::uuid AND invoice.supplier_reference=invoice_ref
              AND invoice.currency=source->>'currency' AND intake.receipt_line_id=source_id
              AND line.quantity=(new_snapshot->>'quantity')::numeric AND line.unit_price=(new_snapshot->>'price')::numeric
              AND n.revision=(readiness->>'net_revision')::integer AND n.prepared_by_id=latest.actor
              AND n.reference=new_snapshot->>'document' AND n.documented_net=new_snapshot->>'net';
            pinned_fingerprint := readiness->>'fingerprint';
            decision := public.purch_workflow_post(policy_key,project,employee,contract_invoice,
                target,pinned_fingerprint,(input->>'day')::date);
            IF decision->>'receipt' IS NULL THEN
                RAISE EXCEPTION 'Atomic payable was refused' USING ERRCODE='40001';
            END IF;
            SELECT link.receipt_id INTO STRICT posting_receipt
            FROM public.purchasing_workflow_first_payable link
            JOIN public.purchasing_supplierinvoiceapproval approval ON approval.id=link.approval_id
            WHERE link.invoice_id=contract_invoice AND link.receipt_id=(decision->>'receipt')::uuid
              AND approval.evidence_id=pinned_evidence AND approval.readiness_fingerprint=pinned_fingerprint
              AND approval.approver_id=employee;
            next_state := 'POSTED';
        END IF;
    END IF;

    INSERT INTO public.synthetic_invoice_review_event
        (invoice,sequence,policy_id,actor,state,source_id,supplier_reference,snapshot,source,note,
         review_fingerprint,contract_invoice_id,evidence_id,readiness_fingerprint,posting_receipt_id)
    VALUES (target,expected+1,policy_key,employee,next_state,source_id,invoice_ref,new_snapshot,source,note,
            reviewed_fingerprint,contract_invoice,pinned_evidence,pinned_fingerprint,posting_receipt);
    RETURN jsonb_build_object('invoice',target);
END $$;
REVOKE ALL ON FUNCTION public.synthetic_invoice_review(bigint,uuid,integer,text,uuid,integer,jsonb) FROM PUBLIC;

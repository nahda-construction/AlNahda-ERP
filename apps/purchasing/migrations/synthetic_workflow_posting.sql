-- Private relations enforce SQL invariants and receive no writable grants.
-- The paired Django state includes them so isolated test flush can clean safely.
CREATE TABLE public.purchasing_workflow_post_intent (
    invoice_id uuid PRIMARY KEY REFERENCES public.purchasing_syntheticinvoiceworkflowdraft(invoice_id),
    company_id uuid NOT NULL REFERENCES public.projects_party(id),
    journal_id uuid UNIQUE NOT NULL,
    actor_id integer NOT NULL REFERENCES public.auth_user(id),
    request_key uuid NOT NULL,
    fingerprint varchar(64) NOT NULL CONSTRAINT purch_workflow_intent_fingerprint CHECK (fingerprint ~ '^[a-f0-9]{64}$'),
    transaction_id bigint NOT NULL,
    login_role varchar(63) NOT NULL
);

CREATE TABLE public.purchasing_workflow_first_payable (
    invoice_id uuid UNIQUE NOT NULL REFERENCES public.purchasing_syntheticinvoiceworkflowdraft(invoice_id),
    company_id uuid NOT NULL REFERENCES public.projects_party(id),
    approval_id uuid UNIQUE NOT NULL REFERENCES public.purchasing_supplierinvoiceapproval(id),
    journal_id uuid UNIQUE NOT NULL REFERENCES public.accounting_journaldraft(id),
    posting_id uuid UNIQUE NOT NULL REFERENCES public.accounting_ledgerposting(id),
    receipt_id uuid UNIQUE NOT NULL REFERENCES public.accounting_postingreceipt(id),
    PRIMARY KEY (company_id, invoice_id)
);

REVOKE ALL ON TABLE public.purchasing_workflow_post_intent, public.purchasing_workflow_first_payable FROM PUBLIC;

CREATE FUNCTION public.purch_workflow_intent_completed()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM public.purchasing_workflow_post_intent item WHERE item.invoice_id=NEW.invoice_id)
       OR NOT EXISTS (SELECT FROM public.purchasing_workflow_first_payable item WHERE item.invoice_id=NEW.invoice_id)
    THEN
        RAISE EXCEPTION 'Workflow intent must finish with a genuine first payable' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER purch_workflow_intent_completed AFTER INSERT ON public.purchasing_workflow_post_intent
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.purch_workflow_intent_completed();

CREATE FUNCTION public.purch_guard_workflow_approval()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    -- #36 remains unmodified. Only a draft authored in this new cohort is
    -- subject to the transaction-only authorization below.
    IF EXISTS (SELECT FROM public.purchasing_syntheticinvoiceworkflowdraft item WHERE item.invoice_id=NEW.invoice_id)
       AND NOT EXISTS (
        SELECT FROM public.purchasing_workflow_post_intent item
        WHERE item.invoice_id=NEW.invoice_id AND item.actor_id=NEW.approver_id
          AND item.fingerprint=NEW.readiness_fingerprint AND item.transaction_id=txid_current()
          AND item.login_role=session_user::text
    ) THEN
        RAISE EXCEPTION 'Workflow invoice cannot be approved outside its atomic payable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER purch_guard_workflow_approval BEFORE INSERT ON public.purchasing_supplierinvoiceapproval
FOR EACH ROW EXECUTE FUNCTION public.purch_guard_workflow_approval();

CREATE FUNCTION public.purch_guard_workflow_ledger()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE identity_candidate record;
BEGIN
    IF NEW.reversal_of_id IS NOT NULL THEN
        -- #31 owns the reversal policy. The first-payable claim is never released.
        RETURN NEW;
    END IF;
    SELECT invoice.id, policy.company_id INTO identity_candidate
      FROM public.accounting_journaldraft draft
      JOIN public.accounting_journalrevision revision ON revision.id=NEW.revision_id AND revision.journal_id=draft.id
      JOIN public.purchasing_supplierinvoice invoice ON invoice.supplier_id=revision.supplier_id
           AND invoice.supplier_reference=revision.payable_reference
      JOIN public.purchasing_syntheticinvoiceworkflowdraft item ON item.invoice_id=invoice.id
      JOIN public.purchasing_syntheticinvoiceworkflowpolicy policy ON policy.id=item.policy_id
      -- Supplier invoice reference is unique per supplier. Reassigning its
      -- project cannot make an exact company/supplier/document a second payable.
      WHERE draft.id=NEW.journal_id AND draft.company_id=policy.company_id;
    IF FOUND THEN
        IF EXISTS (
            SELECT FROM public.purchasing_workflow_post_intent item
            WHERE item.invoice_id=identity_candidate.id AND item.company_id=identity_candidate.company_id
              AND item.journal_id=NEW.journal_id AND item.actor_id=NEW.posted_by_id
              AND item.transaction_id=txid_current() AND item.login_role=session_user::text
        ) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'Workflow invoice may have only the policy-controlled first payable' USING ERRCODE='23514';
    END IF;

    -- A different text reference is not positive evidence of independence.
    -- Preserve earlier verified compatibility routes and their structured
    -- identities; exact same-document conflicts were already rejected above.
    IF EXISTS (
        SELECT FROM public.purchasing_manualinvoicebinding prior WHERE prior.revision_id=NEW.revision_id
    ) OR EXISTS (
        SELECT FROM public.purchasing_atomicinvoiceposting prior WHERE prior.journal_id=NEW.journal_id
    ) THEN RETURN NEW; END IF;
    IF EXISTS (
        SELECT FROM public.accounting_journaldraft draft
        JOIN public.accounting_journalrevision revision ON revision.id=NEW.revision_id AND revision.journal_id=draft.id
        JOIN public.purchasing_supplierinvoice invoice ON invoice.supplier_id=revision.supplier_id
        JOIN public.purchasing_syntheticinvoiceworkflowdraft item ON item.invoice_id=invoice.id
        JOIN public.purchasing_syntheticinvoiceworkflowpolicy policy ON policy.id=item.policy_id
            AND policy.company_id=draft.company_id
        JOIN public.purchasing_invoiceline line ON line.invoice_id=invoice.id AND line.number=1
        JOIN public.purchasing_purchaseline source ON source.id=line.purchase_line_id AND source.kind='SERVICE'
        JOIN public.accounting_journalline debit ON debit.revision_id=revision.id AND debit.side='DEBIT'
            AND debit.work_node_id=source.work_node_id AND debit.cost_element='SERVICE'
        LEFT JOIN public.purchasing_workflow_first_payable existing ON existing.invoice_id=invoice.id
        WHERE draft.id=NEW.journal_id AND (draft.project_id=invoice.project_id OR draft.project_id IS NULL)
          AND debit.amount=coalesce(
              (SELECT posted_line.amount FROM public.accounting_ledgerline posted_line
               WHERE posted_line.posting_id=existing.posting_id AND posted_line.position=1 AND posted_line.side='DEBIT'),
              (SELECT net.documented_net::numeric FROM public.purchasing_invoicenetevidence net
               WHERE net.invoice_id=invoice.id AND net.shape='LINE_NET_ONLY' ORDER BY net.revision DESC LIMIT 1)
          )
    ) THEN
        RAISE EXCEPTION 'Unidentified payable overlaps synthetic invoice evidence' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER purch_guard_workflow_ledger BEFORE INSERT ON public.accounting_ledgerposting
FOR EACH ROW EXECUTE FUNCTION public.purch_guard_workflow_ledger();

CREATE FUNCTION public.purch_guard_workflow_link()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.purchasing_workflow_post_intent intent
        JOIN public.purchasing_supplierinvoiceapproval approval ON approval.id=NEW.approval_id
            AND approval.invoice_id=intent.invoice_id AND approval.approver_id=intent.actor_id
            AND approval.readiness_fingerprint=intent.fingerprint
        JOIN public.accounting_journaldraft draft ON draft.id=intent.journal_id
            AND draft.company_id=intent.company_id AND draft.status='POSTED' AND draft.approved_by_id=intent.actor_id
        JOIN public.accounting_ledgerposting entry ON entry.id=NEW.posting_id AND entry.journal_id=draft.id
            AND entry.posted_by_id=intent.actor_id AND entry.reversal_of_id IS NULL
        JOIN public.purchasing_supplierinvoice invoice ON invoice.id=intent.invoice_id AND invoice.project_id=draft.project_id
        JOIN public.accounting_journalrevision revision ON revision.id=entry.revision_id AND revision.journal_id=draft.id
            AND revision.supplier_id=invoice.supplier_id AND revision.payable_reference=invoice.supplier_reference
        JOIN public.accounting_postingreceipt receipt ON receipt.id=NEW.receipt_id AND receipt.posting_id=entry.id
            AND receipt.actor_id=intent.actor_id AND receipt.key=intent.request_key AND receipt.combined
        WHERE intent.invoice_id=NEW.invoice_id AND intent.company_id=NEW.company_id
          AND intent.journal_id=NEW.journal_id AND intent.transaction_id=txid_current()
          AND intent.login_role=session_user::text
    ) THEN
        RAISE EXCEPTION 'First payable link cannot prove an approved genuine journal and receipt' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER purch_guard_workflow_link BEFORE INSERT ON public.purchasing_workflow_first_payable
FOR EACH ROW EXECUTE FUNCTION public.purch_guard_workflow_link();
CREATE TRIGGER purch_freeze_workflow_first_payable BEFORE UPDATE OR DELETE ON public.purchasing_workflow_first_payable
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION public.purch_workflow_postable(policy_key bigint,target_project uuid,target_invoice uuid,effective_day date)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    scope public.purchasing_syntheticinvoiceworkflowpolicy%ROWTYPE;
    proof record;
    snapshot jsonb;
BEGIN
    scope := public.purch_workflow_policy(policy_key,target_project);
    SELECT invoice.supplier_id, invoice.supplier_reference, marker.receipt_line_id, marker.preparer_id,
           line.id AS line_id, source.work_node_id
    INTO proof
    FROM public.purchasing_supplierinvoice invoice
    JOIN public.purchasing_syntheticinvoiceworkflowdraft item ON item.invoice_id=invoice.id
    JOIN public.purchasing_syntheticinvoiceentry marker ON marker.invoice_id=invoice.id
    JOIN public.purchasing_invoiceline line ON line.invoice_id=invoice.id AND line.number=1
    JOIN public.purchasing_purchaseline source ON source.id=line.purchase_line_id
    WHERE invoice.id=target_invoice AND item.policy_id=policy_key AND invoice.project_id=target_project
      AND invoice.currency='EGP' AND marker.receipt_line_id IN (
          SELECT public.purch_workflow_evidence(policy_key,target_project)
      );
    IF NOT FOUND THEN
        RETURN jsonb_build_object('reason','OUTSIDE_SCOPE');
    END IF;
    IF EXISTS (
        SELECT FROM public.purchasing_atomicinvoicerule old
        WHERE old.company_id=scope.company_id AND old.project_id=target_project AND old.supplier_id=proof.supplier_id
    ) THEN RETURN jsonb_build_object('reason','LEGACY_SAMPLE_OVERLAP'); END IF;
    IF effective_day IS DISTINCT FROM timezone('Africa/Cairo',statement_timestamp())::date
       OR NOT EXISTS (
            SELECT FROM public.accounting_analysiswindow period
            WHERE period.company_id=scope.company_id AND period.starts_on<=effective_day
              AND effective_day<period.ends_on AND NOT period.closed
       ) OR 1<>(
            SELECT count(*) FROM public.accounting_analysiswindow other
            WHERE other.company_id=scope.company_id AND other.starts_on<=effective_day AND effective_day<other.ends_on
       ) THEN RETURN jsonb_build_object('reason','PERIOD_UNAVAILABLE'); END IF;
    snapshot := public.purch_readiness_snapshot(target_invoice);
    IF NOT coalesce((snapshot->>'ready')::boolean,false) OR jsonb_array_length(snapshot->'lines')<>1
       OR NOT EXISTS (
           SELECT FROM public.purchasing_matchallocation match
           WHERE match.decision_id=proof.line_id AND match.receipt_line_id=proof.receipt_line_id
       )
       OR EXISTS (
           SELECT FROM public.purchasing_matchallocation match
           WHERE match.decision_id=proof.line_id AND match.receipt_line_id<>proof.receipt_line_id
       )
    THEN RETURN jsonb_build_object('reason','EVIDENCE_HELD'); END IF;
    -- Exact old reference, or a legacy unbound expense with matching project
    -- node AND amount, is ambiguous. Never adopt or rewrite it. Unrelated
    -- suppliers/references/amounts are not globally fenced.
    IF EXISTS (
        SELECT FROM public.accounting_suppliermovement movement
        JOIN public.accounting_ledgerline line ON line.id=movement.ledger_line_id
        JOIN public.accounting_ledgerposting entry ON entry.id=line.posting_id
        WHERE movement.company_id=scope.company_id AND movement.supplier_id=proof.supplier_id
          AND (movement.payable_reference=proof.supplier_reference OR (
               (movement.project_id=target_project OR movement.project_id IS NULL)
               AND public.purch_posted_invoice_identity(entry.id,entry.journal_id) IS NULL
               AND NOT EXISTS (SELECT FROM public.purchasing_workflow_first_payable verified WHERE verified.posting_id IN (entry.id,entry.reversal_of_id))
               AND EXISTS (
                   SELECT FROM public.accounting_journalline source
                   WHERE source.revision_id=entry.revision_id AND source.side='DEBIT'
                     AND source.work_node_id=proof.work_node_id
                     AND source.amount=(snapshot->'lines'->0->>'amount')::numeric
               )
          ))
    ) THEN RETURN jsonb_build_object('reason','PRIOR_PAYABLE_AMBIGUOUS'); END IF;
    RETURN jsonb_build_object('fingerprint',snapshot->>'fingerprint','day',effective_day,
                              'preparer_id',proof.preparer_id,'supplier_id',proof.supplier_id,
                              'supplier_reference',proof.supplier_reference,'node_id',proof.work_node_id,
                              'net_revision',snapshot->>'net_revision');
END
$$;

CREATE FUNCTION public.purch_workflow_offer(policy_key bigint,target_project uuid,actor integer,target_invoice uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.purchasing_syntheticinvoiceworkflowpolicy%ROWTYPE;
    existing uuid;
    candidate jsonb;
BEGIN
    IF public.purch_entry_authorize(target_project,actor,false)<>'MANAGER' THEN
        RAISE EXCEPTION 'Manager-only operation' USING ERRCODE='42501';
    END IF;
    scope := public.purch_workflow_policy(policy_key,target_project);
    -- Read-only GET: use existing authorization predicates without taking locks.
    IF NOT public.acc_has_permission(actor,'acc_view') OR NOT public.acc_has_permission(actor,'acc_review')
       OR NOT public.acc_has_permission(actor,'acc_post') THEN
        RETURN jsonb_build_object('reason','ACCOUNTING_PERMISSION');
    END IF;
    SELECT linked.receipt_id INTO existing
    FROM public.purchasing_workflow_first_payable linked
    JOIN public.purchasing_syntheticinvoiceworkflowdraft item ON item.invoice_id=linked.invoice_id
    WHERE linked.invoice_id=target_invoice AND linked.company_id=scope.company_id AND item.policy_id=policy_key;
    IF FOUND THEN RETURN jsonb_build_object('receipt',existing); END IF;
    candidate := public.purch_workflow_postable(policy_key,target_project,target_invoice,
            timezone('Africa/Cairo',statement_timestamp())::date);
    RETURN candidate - ARRAY['preparer_id','supplier_id','supplier_reference','node_id','net_revision'];
END
$$;

CREATE FUNCTION public.purch_workflow_post(policy_key bigint,target_project uuid,actor integer,target_invoice uuid,
    replay_key uuid, displayed_fingerprint text, effective_day date)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.purchasing_syntheticinvoiceworkflowpolicy%ROWTYPE;
    prior record;
    candidate jsonb;
    authorized jsonb;
    journal_key uuid := gen_random_uuid();
    receipt_key uuid;
    posting_key uuid;
    approval_key uuid;
    preparer integer;
    net public.purchasing_invoicenetevidence%ROWTYPE;
    header jsonb;
    lines jsonb;
BEGIN
    IF replay_key IS NULL OR displayed_fingerprint IS NULL OR displayed_fingerprint !~ '^[a-f0-9]{64}$'
       OR effective_day IS NULL THEN
        RAISE EXCEPTION 'Exact displayed posting witness required' USING ERRCODE='22023';
    END IF;
    PERFORM public.erp_lock_authorization();
    IF public.purch_entry_authorize(target_project,actor,false)<>'MANAGER' THEN
        RAISE EXCEPTION 'Manager-only operation' USING ERRCODE='42501';
    END IF;
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Workflow project unavailable' USING ERRCODE='42501'; END IF;
    scope := public.purch_workflow_policy(policy_key,target_project);
    PERFORM public.acc_lock_company_calendar(scope.company_id);
    PERFORM public.acc_authorize_preposting(actor,scope.company_id,target_project,'acc_review','MANAGER');
    PERFORM public.acc_authorize_preposting(actor,scope.company_id,target_project,'acc_post','MANAGER');
    SELECT linked.receipt_id, receipt.key, receipt.actor_id, approval.readiness_fingerprint,
           entry.entry_date
    INTO prior FROM public.purchasing_workflow_first_payable linked
    JOIN public.accounting_postingreceipt receipt ON receipt.id=linked.receipt_id
    JOIN public.accounting_ledgerposting entry ON entry.id=linked.posting_id
    JOIN public.purchasing_supplierinvoiceapproval approval ON approval.id=linked.approval_id
    JOIN public.purchasing_syntheticinvoiceworkflowdraft item ON item.invoice_id=linked.invoice_id
    WHERE linked.invoice_id=target_invoice AND linked.company_id=scope.company_id AND item.policy_id=policy_key;
    IF FOUND THEN
        IF (prior.key,prior.actor_id,prior.readiness_fingerprint,prior.entry_date)
             IS NOT DISTINCT FROM (replay_key,actor,displayed_fingerprint,effective_day) THEN
            RETURN jsonb_build_object('receipt',prior.receipt_id,'replayed',true);
        END IF;
        RETURN jsonb_build_object('reason','ALREADY_POSTED');
    END IF;
    candidate := public.purch_workflow_postable(policy_key,target_project,target_invoice,effective_day);
    IF candidate ? 'reason' THEN RETURN candidate; END IF;
    IF (candidate->>'fingerprint') IS DISTINCT FROM displayed_fingerprint THEN
        RETURN jsonb_build_object('reason','STALE_EVIDENCE');
    END IF;
    IF EXISTS (SELECT FROM public.purchasing_supplierinvoiceapproval old WHERE old.invoice_id=target_invoice) THEN
        RETURN jsonb_build_object('reason','PRIOR_APPROVAL');
    END IF;
    preparer := (candidate->>'preparer_id')::integer;
    SELECT * INTO STRICT net FROM public.purchasing_invoicenetevidence
        WHERE invoice_id=target_invoice AND revision=(candidate->>'net_revision')::integer
        AND shape='LINE_NET_ONLY' AND prepared_by_id=preparer;
    IF preparer IS NULL OR preparer=actor OR net.documented_net::numeric<=0 OR net.documented_net::numeric>1000000000000 THEN
        RETURN jsonb_build_object('reason','EVIDENCE_HELD');
    END IF;
    PERFORM public.acc_authorize_preposting(preparer,scope.company_id,target_project,'acc_prepare','OPERATOR');
    INSERT INTO public.purchasing_workflow_post_intent
        (invoice_id,company_id,journal_id,actor_id,request_key,fingerprint,transaction_id,login_role)
    VALUES (target_invoice,scope.company_id,journal_key,actor,replay_key,displayed_fingerprint,txid_current(),session_user);
    authorized := public.purch_approve_invoice(target_invoice,actor,displayed_fingerprint);
    IF NOT coalesce((authorized->>'approved')::boolean,false) THEN
        -- Post-intent failures must abort the whole statement/transaction.
        RAISE EXCEPTION 'Current purchasing approval could not be recorded' USING ERRCODE='23514';
    END IF;
    approval_key := (authorized->'approval'->>'id')::uuid;
    header := jsonb_build_object('document_date',effective_day,'entry_date',effective_day,
        'service_date',effective_day,'accepted_on',effective_day,'supplier_id',candidate->>'supplier_id',
        'payable_reference',candidate->>'supplier_reference','evidence_reference',net.reference,
        'recognition_reason','Policy-derived synthetic direct service from the recorded operator evidence',
        'rule_version',scope.version);
    lines := jsonb_build_array(
        jsonb_build_object('account_id',scope.expense_id,'side','DEBIT','currency','EGP',
            'amount',net.documented_net,'project_id',target_project,'center_id',scope.center_id,
            'work_node_id',candidate->>'node_id','vendor_id',null,'cost_element','SERVICE','payable_reference',''),
        jsonb_build_object('account_id',scope.payable_id,'side','CREDIT','currency','EGP',
            'amount',net.documented_net,'project_id',target_project,'center_id',null,'work_node_id',null,
            'vendor_id',candidate->>'supplier_id','cost_element','','payable_reference',candidate->>'supplier_reference')
    );
    -- Do not call the unrelated #37-bound manual linkage. The immutable policy
    -- identity below is an explicit new accounting contract for this cohort.
    PERFORM public.acc_prepare(journal_key,scope.company_id,target_project,preparer,0,
            'WORKFLOW:'||target_invoice::text,header,lines);
    PERFORM public.acc_submit(journal_key,preparer,1);
    receipt_key := public.acc_approve_and_post(journal_key,actor,1,replay_key);
    SELECT posting_id INTO STRICT posting_key FROM public.accounting_postingreceipt WHERE id=receipt_key;
    IF approval_key IS NULL OR receipt_key IS NULL THEN
        RAISE EXCEPTION 'Atomic workflow is missing its approval or posting receipt' USING ERRCODE='23514';
    END IF;
    INSERT INTO public.purchasing_workflow_first_payable(invoice_id,company_id,approval_id,journal_id,posting_id,receipt_id)
        VALUES (target_invoice,scope.company_id,approval_key,journal_key,posting_key,receipt_key);
    DELETE FROM public.purchasing_workflow_post_intent WHERE invoice_id=target_invoice;
    RETURN jsonb_build_object('receipt',receipt_key,'replayed',false);
END
$$;

REVOKE ALL ON FUNCTION public.purch_workflow_intent_completed(), public.purch_guard_workflow_approval(),
    public.purch_guard_workflow_ledger(), public.purch_guard_workflow_link(),
    public.purch_workflow_postable(bigint,uuid,uuid,date),
    public.purch_workflow_offer(bigint,uuid,integer,uuid),
    public.purch_workflow_post(bigint,uuid,integer,uuid,uuid,text,date) FROM PUBLIC;

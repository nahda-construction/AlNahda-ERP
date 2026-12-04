CREATE FUNCTION public.acc_has_permission(actor_id integer, permission_code text)
RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.auth_permission AS perm
        JOIN public.django_content_type AS ct ON ct.id = perm.content_type_id
        WHERE ct.app_label = 'access_control' AND ct.model = 'projectaccess'
          AND perm.codename = permission_code
          AND (
              EXISTS (
                  SELECT 1 FROM public.auth_user_user_permissions AS direct
                  WHERE direct.user_id = actor_id AND direct.permission_id = perm.id
              ) OR EXISTS (
                  SELECT 1
                  FROM public.auth_user_groups AS membership
                  JOIN public.auth_group_permissions AS inherited ON inherited.group_id = membership.group_id
                  WHERE membership.user_id = actor_id AND inherited.permission_id = perm.id
              )
          )
    )
$$;

CREATE FUNCTION public.acc_authorize_preposting(
    actor_id integer, company_id uuid, project_id uuid, permission_code text, required_role text
)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    -- Current authorization for pre-posting only. This lock does not make
    -- direct or inherited permission changes share a posting anchor.
    PERFORM account.id
    FROM public.auth_user AS account
    WHERE account.id = actor_id
    FOR NO KEY UPDATE;
    IF NOT EXISTS (
        SELECT 1 FROM public.auth_user AS account
        JOIN public.auth_user_groups AS employee ON employee.user_id = account.id
        JOIN public.auth_group AS team ON team.id = employee.group_id
        WHERE account.id = actor_id AND account.is_active AND team.name = 'ERP_EMPLOYEE'
    ) OR NOT EXISTS (
        SELECT 1 FROM public.projects_party AS company
        WHERE company.id = acc_authorize_preposting.company_id
          AND company.identity_kind = 'COMPANY' AND company.active
    ) THEN
        RAISE EXCEPTION 'Accounting employee or company scope unavailable' USING ERRCODE = '42501';
    END IF;

    IF project_id IS NOT NULL THEN
        PERFORM candidate.id
        FROM public.access_control_projectaccess AS candidate
        WHERE candidate.user_id = actor_id AND candidate.project_id = acc_authorize_preposting.project_id
        ORDER BY candidate.id
        FOR UPDATE;
        IF NOT EXISTS (
            SELECT 1 FROM public.access_control_projectaccess AS candidate
            JOIN public.projects_project AS project ON project.id = candidate.project_id
            WHERE candidate.user_id = actor_id AND candidate.project_id = acc_authorize_preposting.project_id
              AND candidate.active AND candidate.role = required_role AND project.status = 'ACTIVE'
        ) THEN
            RAISE EXCEPTION 'Accounting project access denied' USING ERRCODE = '42501';
        END IF;
    ELSIF NOT public.acc_has_permission(actor_id, 'acc_company') THEN
        RAISE EXCEPTION 'Accounting company scope denied' USING ERRCODE = '42501';
    END IF;

    IF NOT public.acc_has_permission(actor_id, 'acc_view')
       OR NOT public.acc_has_permission(actor_id, permission_code) THEN
        RAISE EXCEPTION 'Accounting action denied' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE FUNCTION public.acc_sample_amount(raw text)
RETURNS numeric
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog
AS $$
DECLARE
    number numeric;
BEGIN
    IF raw IS NULL OR raw !~ '^[0-9]{1,13}([.][0-9]{1,2})?$' THEN
        RAISE EXCEPTION 'Accounting amount must have at most two decimal places' USING ERRCODE = '22023';
    END IF;
    number := raw::numeric;
    IF number < 0.01 OR number > 1000000000000 THEN
        RAISE EXCEPTION 'Accounting amount outside sample capacity' USING ERRCODE = '22023';
    END IF;
    RETURN number;
END
$$;

CREATE FUNCTION public.acc_require_supplier(target_company uuid, target_supplier uuid)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM public.accounting_supplierenrollment AS enrollment
        JOIN public.projects_party AS supplier ON supplier.id = enrollment.party_id
        WHERE enrollment.company_id = target_company AND enrollment.party_id = target_supplier
          AND enrollment.active AND supplier.active AND supplier.identity_kind = 'EXTERNAL'
    ) THEN
        RAISE EXCEPTION 'Supplier not enrolled for this sample company' USING ERRCODE = '22023';
    END IF;
END
$$;

CREATE FUNCTION public.acc_validate_sample_line(
    target_company uuid, target_project uuid, target_supplier uuid, target_payable text, input jsonb
)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    acct public.accounting_account%ROWTYPE;
    selected_project uuid := nullif(input->>'project_id', '')::uuid;
    selected_center uuid := nullif(input->>'center_id', '')::uuid;
    selected_node uuid := nullif(input->>'work_node_id', '')::uuid;
    selected_vendor uuid := nullif(input->>'vendor_id', '')::uuid;
    element text := coalesce(input->>'cost_element', '');
    liability_ref text := coalesce(input->>'payable_reference', '');
    entry_side text := input->>'side';
BEGIN
    PERFORM public.acc_sample_amount(input->>'amount');
    IF jsonb_typeof(input) IS DISTINCT FROM 'object'
       OR entry_side IS NULL OR entry_side NOT IN ('DEBIT', 'CREDIT')
       OR selected_project IS DISTINCT FROM target_project
       OR coalesce(input->>'currency', 'EGP') <> 'EGP'
    THEN
        RAISE EXCEPTION 'Line currency, side or project scope is invalid' USING ERRCODE = '22023';
    END IF;
    SELECT account.* INTO acct
    FROM public.accounting_account AS account
    WHERE account.id = (input->>'account_id')::uuid AND account.company_id = target_company
      AND account.active AND account.posting;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Accounting account is not an active posting account' USING ERRCODE = '22023';
    END IF;

    CASE acct.code
        WHEN 'T-210' THEN
            IF acct.kind <> 'LIABILITY' OR acct.control_kind <> 'SUPPLIER' OR entry_side <> 'CREDIT'
               OR selected_vendor IS DISTINCT FROM target_supplier OR liability_ref IS DISTINCT FROM target_payable
               OR selected_center IS NOT NULL OR selected_node IS NOT NULL OR element <> ''
            THEN
                RAISE EXCEPTION 'Control line does not match the documented supplier and reference'
                    USING ERRCODE = '22023';
            END IF;
        WHEN 'T-510' THEN
            IF acct.kind <> 'EXPENSE' OR acct.control_kind <> '' OR entry_side <> 'DEBIT'
               OR target_project IS NULL OR selected_vendor IS NOT NULL OR liability_ref <> '' OR element <> 'SERVICE'
               OR NOT EXISTS (
                   SELECT 1 FROM public.accounting_costcenter AS center
                   WHERE center.id = selected_center AND center.company_id = target_company
                     AND center.project_id = target_project AND center.kind = 'PROJECT' AND center.active
               )
               OR NOT EXISTS (
                   SELECT 1 FROM public.projects_worknode AS node
                   WHERE node.id = selected_node AND node.project_id = target_project
                     AND node.status = 'ACTIVE' AND node.node_type = 'ITEM'
               )
            THEN
                RAISE EXCEPTION 'Direct expense requires the project center, eligible item and service element'
                    USING ERRCODE = '22023';
            END IF;
        WHEN 'T-520', 'T-530' THEN
            IF acct.kind <> 'EXPENSE' OR acct.control_kind <> '' OR entry_side <> 'DEBIT'
               OR target_project IS NOT NULL OR selected_vendor IS NOT NULL OR liability_ref <> ''
               OR selected_node IS NOT NULL OR element <> ''
               OR NOT EXISTS (
                   SELECT 1 FROM public.accounting_costcenter AS center
                   WHERE center.id = selected_center AND center.company_id = target_company
                     AND center.project_id IS NULL AND center.active
                     AND center.kind = CASE acct.code WHEN 'T-520' THEN 'DEPARTMENT' ELSE 'SHARED' END
               )
            THEN
                RAISE EXCEPTION 'Administrative or shared expense requires its own company center'
                    USING ERRCODE = '22023';
            END IF;
        ELSE
            RAISE EXCEPTION 'Account not eligible for this synthetic voucher type' USING ERRCODE = '22023';
    END CASE;
END
$$;

CREATE FUNCTION public.acc_revision_fingerprint(target_revision uuid)
RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT encode(sha256(convert_to(jsonb_build_object(
        'journal', to_jsonb(draft.*) - ARRAY['status', 'revision', 'approved_by_id', 'approved_fingerprint', 'created_at'],
        'revision', to_jsonb(revision_row.*) - 'fingerprint',
        'lines', (
            SELECT coalesce(jsonb_agg(to_jsonb(line.*) - 'id' ORDER BY line.position), '[]'::jsonb)
            FROM public.accounting_journalline AS line WHERE line.revision_id = revision_row.id
        )
    )::text, 'UTF8')), 'hex')
    FROM public.accounting_journalrevision AS revision_row
    JOIN public.accounting_journaldraft AS draft ON draft.id = revision_row.journal_id
    WHERE revision_row.id = target_revision
$$;

CREATE FUNCTION public.acc_validate_frozen_revision(target_revision uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    revision_row public.accounting_journalrevision%ROWTYPE;
    draft public.accounting_journaldraft%ROWTYPE;
    line public.accounting_journalline%ROWTYPE;
    candidate_windows integer;
    open_windows integer;
    item_count integer;
    debit_total numeric;
    credit_total numeric;
BEGIN
    SELECT * INTO STRICT revision_row FROM public.accounting_journalrevision WHERE id = target_revision;
    SELECT * INTO STRICT draft FROM public.accounting_journaldraft WHERE id = revision_row.journal_id;
    IF public.acc_revision_fingerprint(target_revision) IS DISTINCT FROM revision_row.fingerprint
       OR revision_row.service_date > revision_row.accepted_on
       OR revision_row.accepted_on > revision_row.entry_date
       OR btrim(revision_row.evidence_reference) = '' OR btrim(revision_row.recognition_reason) = ''
    THEN
        RAISE EXCEPTION 'Revision evidence or recognition invalid' USING ERRCODE = '22023';
    END IF;

    PERFORM reference.id
    FROM public.accounting_analysiswindow AS reference
    WHERE reference.company_id = draft.company_id
    ORDER BY reference.id
    FOR NO KEY UPDATE;
    SELECT count(*), count(*) FILTER (WHERE NOT period.closed)
    INTO candidate_windows, open_windows
    FROM public.accounting_analysiswindow AS period
    WHERE period.company_id = draft.company_id
      AND period.starts_on <= revision_row.entry_date AND revision_row.entry_date < period.ends_on;
    IF candidate_windows <> 1 OR open_windows <> 1 THEN
        RAISE EXCEPTION 'Entry date does not match a unique open sample window' USING ERRCODE = '22023';
    END IF;

    PERFORM public.acc_require_supplier(draft.company_id, revision_row.supplier_id);
    SELECT count(*), coalesce(sum(amount) FILTER (WHERE side = 'DEBIT'), 0),
           coalesce(sum(amount) FILTER (WHERE side = 'CREDIT'), 0)
    INTO item_count, debit_total, credit_total
    FROM public.accounting_journalline WHERE revision_id = target_revision;
    IF item_count NOT BETWEEN 2 AND 1000 OR debit_total <= 0 OR debit_total <> credit_total
       OR debit_total > 100000000000000 OR credit_total > 100000000000000
    THEN
        RAISE EXCEPTION 'Journal is not balanced within sample capacity' USING ERRCODE = '22023';
    END IF;
    FOR line IN SELECT * FROM public.accounting_journalline WHERE revision_id = target_revision LOOP
        PERFORM public.acc_validate_sample_line(
            draft.company_id, draft.project_id, revision_row.supplier_id, revision_row.payable_reference,
            to_jsonb(line)
        );
    END LOOP;
END
$$;

CREATE FUNCTION public.acc_record_draft_event(
    target_journal uuid, target_revision uuid, event_actor integer, event_name text, event_reason text
)
RETURNS void
LANGUAGE sql SET search_path = pg_catalog
AS $$
    INSERT INTO public.accounting_journalaudit
        (id, journal_id, revision_id, actor_id, event, reason, occurred_at)
    VALUES (gen_random_uuid(), target_journal, target_revision, event_actor, event_name,
            coalesce(event_reason, ''), clock_timestamp())
$$;

CREATE FUNCTION public.acc_prepare(
    target_journal uuid, target_company uuid, target_project uuid,
    actor_id integer, expected_revision integer, voucher text, header jsonb, lines jsonb
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
    input jsonb;
    supplier_id uuid := nullif(header->>'supplier_id', '')::uuid;
    payable text := btrim(header->>'payable_reference');
    evidence text := btrim(header->>'evidence_reference');
    recognition text := btrim(header->>'recognition_reason');
    version text := btrim(header->>'rule_version');
    document_day date;
    entry_day date;
    service_day date;
    acceptance_day date;
    next_revision uuid := gen_random_uuid();
    next_number integer;
BEGIN
    PERFORM public.acc_authorize_preposting(actor_id, target_company, target_project, 'acc_prepare', 'OPERATOR');
    IF expected_revision IS NULL OR expected_revision < 0
       OR target_journal IS NULL OR jsonb_typeof(header) IS DISTINCT FROM 'object'
       OR EXISTS (
           SELECT 1
           FROM unnest(ARRAY[
               header->>'document_date', header->>'entry_date', header->>'service_date', header->>'accepted_on'
           ]) AS day_input(civil_date)
           WHERE civil_date IS NULL OR civil_date !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
       )
       OR coalesce(length(btrim(voucher)), 0) NOT BETWEEN 1 AND 160
       OR coalesce(length(payable), 0) NOT BETWEEN 1 AND 160
       OR coalesce(length(evidence), 0) NOT BETWEEN 1 AND 160
       OR coalesce(length(recognition), 0) NOT BETWEEN 1 AND 500
       OR coalesce(length(version), 0) NOT BETWEEN 1 AND 40
       OR jsonb_typeof(lines) IS DISTINCT FROM 'array'
    THEN
        RAISE EXCEPTION 'Incomplete accounting sample draft' USING ERRCODE = '22023';
    END IF;
    document_day := (header->>'document_date')::date;
    entry_day := (header->>'entry_date')::date;
    service_day := (header->>'service_date')::date;
    acceptance_day := (header->>'accepted_on')::date;
    IF jsonb_array_length(lines) NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'Draft exceeds line capacity' USING ERRCODE = '22023';
    END IF;
    PERFORM public.acc_require_supplier(target_company, supplier_id);

    IF expected_revision = 0 THEN
        INSERT INTO public.accounting_journaldraft(
            id, company_id, project_id, created_by_id, kind, voucher_reference, status,
            revision, approved_by_id, approved_fingerprint, created_at
        )
        VALUES (target_journal, target_company, target_project, actor_id, 'SUPPLIER_ACCRUAL', btrim(voucher),
                'DRAFT', 1, NULL, '', clock_timestamp());
        next_number := 1;
    ELSE
        SELECT * INTO draft FROM public.accounting_journaldraft WHERE id = target_journal FOR UPDATE;
        IF NOT FOUND OR draft.company_id IS DISTINCT FROM target_company
           OR draft.project_id IS DISTINCT FROM target_project OR draft.created_by_id IS DISTINCT FROM actor_id
        THEN
            RAISE EXCEPTION 'Draft scope unavailable to actor' USING ERRCODE = '42501';
        END IF;
        IF draft.revision IS DISTINCT FROM expected_revision
           OR draft.status NOT IN ('DRAFT', 'WITHDRAWN', 'REJECTED') OR draft.voucher_reference <> btrim(voucher)
        THEN
            RAISE EXCEPTION 'Stale or ineligible draft revision' USING ERRCODE = '40001';
        END IF;
        next_number := draft.revision + 1;
        UPDATE public.accounting_journaldraft SET revision = next_number, status = 'DRAFT' WHERE id = target_journal;
    END IF;

    FOR input IN SELECT value FROM jsonb_array_elements(lines) LOOP
        PERFORM public.acc_validate_sample_line(target_company, target_project, supplier_id, payable, input);
    END LOOP;
    INSERT INTO public.accounting_journalrevision(
        id, journal_id, number, document_date, entry_date, service_date, accepted_on, evidence_reference,
        supplier_id, payable_reference, recognition_reason, rule_version, fingerprint
    )
    VALUES (next_revision, target_journal, next_number, document_day, entry_day, service_day, acceptance_day,
            evidence, supplier_id, payable, recognition, version, repeat('0', 64));

    INSERT INTO public.accounting_journalline(
        id, revision_id, position, account_id, side, currency, amount, project_id, center_id, work_node_id,
        vendor_id, cost_element, payable_reference, account_code, account_name, center_code, center_name,
        work_node_code, work_node_name, vendor_code, vendor_name
    )
    SELECT gen_random_uuid(), next_revision, item.position, account.id, item.value->>'side',
           'EGP', public.acc_sample_amount(item.value->>'amount'), target_project, center.id, node.id, vendor.id,
           coalesce(item.value->>'cost_element', ''), coalesce(item.value->>'payable_reference', ''),
           account.code, account.name, coalesce(center.code, ''), coalesce(center.name, ''),
           coalesce(node.code, ''), coalesce(node.name, ''), coalesce(vendor.code, ''), coalesce(vendor.name, '')
    FROM jsonb_array_elements(lines) WITH ORDINALITY AS item(value, position)
    JOIN public.accounting_account AS account ON account.id = (item.value->>'account_id')::uuid
    LEFT JOIN public.accounting_costcenter AS center ON center.id = nullif(item.value->>'center_id', '')::uuid
    LEFT JOIN public.projects_worknode AS node ON node.id = nullif(item.value->>'work_node_id', '')::uuid
    LEFT JOIN public.projects_party AS vendor ON vendor.id = nullif(item.value->>'vendor_id', '')::uuid;
    UPDATE public.accounting_journalrevision
    SET fingerprint = public.acc_revision_fingerprint(next_revision) WHERE id = next_revision;

    PERFORM public.acc_authorize_preposting(actor_id, target_company, target_project, 'acc_prepare', 'OPERATOR');
    PERFORM public.acc_record_draft_event(
        target_journal, next_revision, actor_id, CASE WHEN next_number = 1 THEN 'PREPARED' ELSE 'REVISED' END, ''
    );
    RETURN target_journal;
END
$$;

CREATE FUNCTION public.acc_lock_current_draft(
    target_journal uuid, actor_id integer, expected_revision integer,
    permission_code text, required_role text
)
RETURNS public.accounting_journaldraft
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
BEGIN
    SELECT * INTO draft FROM public.accounting_journaldraft WHERE id = target_journal;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Draft unavailable to actor' USING ERRCODE = '42501';
    END IF;
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, permission_code, required_role);
    SELECT * INTO STRICT draft FROM public.accounting_journaldraft WHERE id = target_journal FOR UPDATE;
    IF draft.revision IS DISTINCT FROM expected_revision THEN
        RAISE EXCEPTION 'Stale accounting draft revision' USING ERRCODE = '40001';
    END IF;
    RETURN draft;
END
$$;

CREATE FUNCTION public.acc_submit(target_journal uuid, actor_id integer, expected_revision integer)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
    target_revision uuid;
BEGIN
    draft := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_prepare', 'OPERATOR');
    IF draft.created_by_id IS DISTINCT FROM actor_id THEN
        RAISE EXCEPTION 'Only the preparer may submit this draft' USING ERRCODE = '42501';
    END IF;
    IF draft.status <> 'DRAFT' THEN
        RAISE EXCEPTION 'Only a draft can be submitted' USING ERRCODE = '40001';
    END IF;
    SELECT id INTO STRICT target_revision FROM public.accounting_journalrevision
    WHERE journal_id = target_journal AND number = expected_revision;
    PERFORM public.acc_validate_frozen_revision(target_revision);
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_prepare', 'OPERATOR');
    UPDATE public.accounting_journaldraft SET status = 'SUBMITTED' WHERE id = target_journal;
    PERFORM public.acc_record_draft_event(target_journal, target_revision, actor_id, 'SUBMITTED', '');
    RETURN target_journal;
END
$$;

CREATE FUNCTION public.acc_review(
    target_journal uuid, actor_id integer, expected_revision integer, approve boolean, decision_reason text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
    selected public.accounting_journalrevision%ROWTYPE;
    decision text := CASE WHEN approve THEN 'APPROVED' ELSE 'REJECTED' END;
BEGIN
    draft := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_review', 'MANAGER');
    IF draft.created_by_id IS NOT DISTINCT FROM actor_id THEN
        RAISE EXCEPTION 'Self-review is not allowed' USING ERRCODE = '42501';
    END IF;
    IF draft.status <> 'SUBMITTED' THEN
        RAISE EXCEPTION 'Only submitted revisions can be reviewed' USING ERRCODE = '40001';
    END IF;
    IF approve IS NULL OR length(coalesce(btrim(decision_reason), '')) > 500
       OR (NOT approve AND coalesce(btrim(decision_reason), '') = '')
    THEN
        RAISE EXCEPTION 'Review decision or reason invalid' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO STRICT selected FROM public.accounting_journalrevision
    WHERE journal_id = target_journal AND number = expected_revision;
    IF approve THEN
        PERFORM public.acc_validate_frozen_revision(selected.id);
    END IF;
    -- A permission change may have committed while review waited for a window.
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_review', 'MANAGER');
    UPDATE public.accounting_journaldraft
    SET status = decision, approved_by_id = CASE WHEN approve THEN actor_id ELSE NULL END,
        approved_fingerprint = CASE WHEN approve THEN selected.fingerprint ELSE '' END
    WHERE id = target_journal;
    PERFORM public.acc_record_draft_event(target_journal, selected.id, actor_id, decision, btrim(decision_reason));
    RETURN target_journal;
END
$$;

CREATE FUNCTION public.acc_withdraw(
    target_journal uuid, actor_id integer, expected_revision integer, decision_reason text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    draft public.accounting_journaldraft%ROWTYPE;
    target_revision uuid;
BEGIN
    draft := public.acc_lock_current_draft(target_journal, actor_id, expected_revision, 'acc_prepare', 'OPERATOR');
    IF draft.created_by_id IS DISTINCT FROM actor_id THEN
        RAISE EXCEPTION 'Only the preparer may withdraw this revision' USING ERRCODE = '42501';
    END IF;
    IF draft.status NOT IN ('DRAFT', 'SUBMITTED', 'APPROVED') THEN
        RAISE EXCEPTION 'Revision not eligible for withdrawal' USING ERRCODE = '40001';
    END IF;
    IF coalesce(length(btrim(decision_reason)), 0) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'Withdrawal requires a reason' USING ERRCODE = '22023';
    END IF;
    SELECT id INTO STRICT target_revision FROM public.accounting_journalrevision
    WHERE journal_id = target_journal AND number = expected_revision;
    PERFORM public.acc_authorize_preposting(actor_id, draft.company_id, draft.project_id, 'acc_prepare', 'OPERATOR');
    UPDATE public.accounting_journaldraft
    SET status = 'WITHDRAWN', approved_by_id = NULL, approved_fingerprint = '' WHERE id = target_journal;
    PERFORM public.acc_record_draft_event(target_journal, target_revision, actor_id, 'WITHDRAWN', btrim(decision_reason));
    RETURN target_journal;
END
$$;

REVOKE ALL ON FUNCTION public.acc_has_permission(integer,text),
    public.acc_authorize_preposting(integer,uuid,uuid,text,text), public.acc_sample_amount(text),
    public.acc_require_supplier(uuid,uuid), public.acc_validate_sample_line(uuid,uuid,uuid,text,jsonb),
    public.acc_revision_fingerprint(uuid), public.acc_validate_frozen_revision(uuid),
    public.acc_record_draft_event(uuid,uuid,integer,text,text),
    public.acc_lock_current_draft(uuid,integer,integer,text,text),
    public.acc_prepare(uuid,uuid,uuid,integer,integer,text,jsonb,jsonb), public.acc_submit(uuid,integer,integer),
    public.acc_review(uuid,integer,integer,boolean,text), public.acc_withdraw(uuid,integer,integer,text)
FROM PUBLIC;

CREATE FUNCTION public.budget_write(
    p_project uuid, p_actor bigint, p_operation text, p_key text, p_fingerprint text, p_data jsonb
)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    scope_key uuid;
    version_key uuid;
    source_key uuid;
    effective_key uuid;
    review_key bigint;
    recorded public.budgets_budgetrequest%ROWTYPE;
    request_digest text;
    current_version public.budgets_budgetversion%ROWTYPE;
    context_snapshot jsonb;
    command_time timestamptz;
    effective_time timestamptz;
    effective_day date;
    pending_future boolean;
    content_digest text;
    entry jsonb;
    response jsonb;
    audit_details jsonb := '{}'::jsonb;
    reason text := coalesce(btrim(p_data->>'reason'), '');
    transfer_source uuid;
    transfer_targets uuid[];
    transfer_from numeric;
    transfer_to numeric;
    previous_destinations numeric;
    source_bucket text;
    preserved jsonb;
BEGIN
    IF p_actor IS NULL OR p_operation IS NULL OR p_operation NOT IN (
        'CREATE', 'EDIT', 'SUBMIT', 'REVIEW', 'RETURN', 'APPROVE',
        'CANCEL_DRAFT', 'CANCEL_FUTURE', 'REBASE', 'TRANSFER'
    ) OR jsonb_typeof(p_data) IS DISTINCT FROM 'object' OR
        p_key IS NULL OR btrim(p_key) = '' OR length(p_key) > 128 OR
        p_fingerprint IS NULL OR p_fingerprint !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'BUDGET_COMMAND_INVALID';
    END IF;

    request_digest := encode(sha256(convert_to((p_data - 'permission_context')::text, 'UTF8')), 'hex');
    scope_key := public.budget_scope_write_lock(p_project, p_operation = 'CREATE');
    IF scope_key IS NULL THEN
        IF p_operation <> 'CREATE' THEN
            RAISE EXCEPTION 'BUDGET_SCOPE_NOT_FOUND';
        END IF;
        INSERT INTO public.budgets_budgetscope (id, project_id, budget_type, next_version_number)
        VALUES (gen_random_uuid(), p_project, 'INTERNAL_COST', 1)
        RETURNING id INTO scope_key;
    END IF;

    SELECT * INTO recorded FROM public.budgets_budgetrequest
    WHERE scope_id = scope_key AND actor_id = p_actor AND operation = p_operation AND request_key = p_key;
    IF FOUND THEN
        IF recorded.fingerprint <> request_digest THEN
            RAISE EXCEPTION 'BUDGET_IDEMPOTENCY_CONFLICT';
        END IF;
        RETURN recorded.result;
    END IF;

    IF p_operation IN ('RETURN', 'CANCEL_DRAFT', 'CANCEL_FUTURE', 'REBASE', 'TRANSFER') AND reason = '' THEN
        RAISE EXCEPTION 'BUDGET_REASON_REQUIRED';
    END IF;

    IF p_operation = 'CREATE' THEN
        source_key := (p_data->>'cloned_from_version_id')::uuid;
        IF source_key IS NOT NULL THEN
            IF reason = '' THEN
                RAISE EXCEPTION 'BUDGET_REASON_REQUIRED';
            END IF;
            PERFORM id FROM public.budgets_budgetversion WHERE id = source_key AND scope_id = scope_key;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'BUDGET_VERSION_NOT_FOUND';
            END IF;
        END IF;
        command_time := clock_timestamp();
        effective_key := public.budget_effective_version(scope_key, command_time);
        IF p_data ? 'expected_basis' AND (p_data->>'expected_basis')::uuid IS DISTINCT FROM effective_key THEN
            RAISE EXCEPTION 'BUDGET_BASIS_CONFLICT';
        END IF;
        INSERT INTO public.budgets_budgetversion (
            id, scope_id, project_id, number, status, revision, fingerprint, reference_snapshot,
            cloned_from_version_id, based_on_effective_version_id, reason, created_by_id, created_at
        )
        SELECT gen_random_uuid(), scope.id, p_project, scope.next_version_number, 'DRAFT', 0, '', '{}'::jsonb,
            source_key, effective_key, reason, p_actor, command_time
        FROM public.budgets_budgetscope scope WHERE scope.id = scope_key
        RETURNING id INTO version_key;
        UPDATE public.budgets_budgetscope SET next_version_number = next_version_number + 1 WHERE id = scope_key;
        IF source_key IS NOT NULL THEN
            FOR entry IN SELECT * FROM jsonb_array_elements(public.budget_content(source_key)) LOOP
                PERFORM public.budget_insert_line(version_key, p_project, entry, true);
            END LOOP;
            audit_details := jsonb_build_object('cloned_from_version_id', source_key);
        END IF;
    ELSE
        version_key := (p_data->>'version_id')::uuid;
        SELECT * INTO current_version FROM public.budgets_budgetversion
        WHERE id = version_key AND scope_id = scope_key FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'BUDGET_VERSION_NOT_FOUND';
        END IF;
        IF jsonb_typeof(p_data->'expected_revision') IS DISTINCT FROM 'number'
            OR (p_data->>'expected_revision')::integer IS DISTINCT FROM current_version.revision THEN
            RAISE EXCEPTION 'BUDGET_REVISION_CONFLICT';
        END IF;
        IF (p_operation IN ('EDIT', 'SUBMIT', 'REBASE', 'TRANSFER') AND current_version.status <> 'DRAFT')
            OR (p_operation IN ('REVIEW', 'RETURN', 'APPROVE') AND current_version.status <> 'IN_REVIEW')
            OR (p_operation = 'CANCEL_DRAFT' AND current_version.status NOT IN ('DRAFT', 'IN_REVIEW'))
            OR (p_operation = 'CANCEL_FUTURE' AND current_version.status <> 'APPROVED') THEN
            RAISE EXCEPTION 'BUDGET_STATUS_CONFLICT';
        END IF;

        IF p_operation IN ('SUBMIT', 'REVIEW', 'APPROVE') THEN
            PERFORM public.budget_validate_content(version_key, true);
            context_snapshot := public.budget_reference_snapshot(version_key);
            content_digest := encode(sha256(convert_to(jsonb_build_object(
                'content', public.budget_content(version_key), 'references', context_snapshot,
                'basis', current_version.based_on_effective_version_id, 'revision', current_version.revision
            )::text, 'UTF8')), 'hex');
        END IF;
        command_time := clock_timestamp();
        IF p_operation IN ('SUBMIT', 'APPROVE', 'REBASE') THEN
            effective_key := public.budget_effective_version(scope_key, command_time);
            IF p_operation <> 'REBASE' AND current_version.based_on_effective_version_id IS DISTINCT FROM effective_key THEN
                RAISE EXCEPTION 'BUDGET_BASIS_CONFLICT';
            END IF;
        END IF;

        CASE p_operation
        WHEN 'EDIT' THEN
            IF num_nonnulls(p_data->'lines', p_data->'line', p_data->'remove_line_id') <> 1 THEN
                RAISE EXCEPTION 'BUDGET_EDIT_INVALID';
            END IF;
            IF p_data ? 'lines' THEN
                IF jsonb_typeof(p_data->'lines') IS DISTINCT FROM 'array'
                    OR jsonb_array_length(p_data->'lines') > 2000 THEN
                    RAISE EXCEPTION 'BUDGET_VERSION_LIMIT';
                END IF;
                PERFORM public.budget_delete_draft_lines(version_key, NULL);
                FOR entry IN SELECT * FROM jsonb_array_elements(p_data->'lines') LOOP
                    PERFORM public.budget_insert_line(version_key, p_project, entry, false);
                END LOOP;
            ELSIF p_data ? 'line' THEN
                entry := p_data->'line';
                IF entry->>'id' IS NOT NULL THEN
                    PERFORM public.budget_delete_draft_lines(version_key, (entry->>'id')::uuid);
                END IF;
                PERFORM public.budget_insert_line(version_key, p_project, entry, false);
            ELSE
                transfer_source := (p_data->>'remove_line_id')::uuid;
                IF transfer_source IS NULL OR NOT EXISTS (
                    SELECT 1 FROM public.budgets_budgetline WHERE version_id = version_key AND id = transfer_source
                ) THEN
                    RAISE EXCEPTION 'BUDGET_NOT_FOUND';
                END IF;
                PERFORM public.budget_delete_draft_lines(version_key, transfer_source);
            END IF;
            PERFORM public.budget_validate_content(version_key, false);
            UPDATE public.budgets_budgetversion SET revision = revision + 1 WHERE id = version_key;
        WHEN 'SUBMIT' THEN
            UPDATE public.budgets_budgetversion
            SET status = 'IN_REVIEW', reference_snapshot = context_snapshot, fingerprint = content_digest
            WHERE id = version_key;
        WHEN 'REVIEW' THEN
            IF content_digest IS DISTINCT FROM current_version.fingerprint
                OR p_data->>'review_fingerprint' IS DISTINCT FROM content_digest THEN
                RAISE EXCEPTION 'BUDGET_REVIEW_CONFLICT';
            END IF;
            IF jsonb_typeof(p_data->'permission_context') IS DISTINCT FROM 'object' THEN
                RAISE EXCEPTION 'BUDGET_REVIEW_PERMISSION_REQUIRED';
            END IF;
            INSERT INTO public.budgets_budgetreview
                (version_id, actor_id, revision, fingerprint, decision_at, permission_context)
            VALUES (version_key, p_actor, current_version.revision, content_digest, command_time, p_data->'permission_context');
            audit_details := jsonb_build_object('permission_context', p_data->'permission_context');
        WHEN 'RETURN' THEN
            UPDATE public.budgets_budgetversion
            SET status = 'DRAFT', revision = revision + 1, fingerprint = '', reference_snapshot = '{}'::jsonb
            WHERE id = version_key;
        WHEN 'APPROVE' THEN
            IF content_digest IS DISTINCT FROM current_version.fingerprint
                OR p_data->>'review_fingerprint' IS DISTINCT FROM content_digest THEN
                RAISE EXCEPTION 'BUDGET_REVIEW_CONFLICT';
            END IF;
            SELECT id INTO review_key FROM public.budgets_budgetreview
            WHERE version_id = version_key AND revision = current_version.revision AND fingerprint = content_digest;
            IF review_key IS NULL THEN
                RAISE EXCEPTION 'BUDGET_REVIEW_REQUIRED';
            END IF;
            SELECT EXISTS (
                SELECT 1 FROM public.budgets_budgetapproval approval
                WHERE approval.scope_id = scope_key AND approval.effective_at > command_time
                AND NOT EXISTS (
                    SELECT 1 FROM public.budgets_budgetcancellation cancellation WHERE cancellation.version_id = approval.version_id
                )
            ) INTO pending_future;
            IF pending_future THEN
                RAISE EXCEPTION 'BUDGET_FUTURE_CONFLICT';
            END IF;
            effective_day := (p_data->>'effective_date')::date;
            effective_time := command_time;
            IF effective_day IS NOT NULL THEN
                effective_time := public.budget_cairo_start(effective_day);
                IF effective_time IS NULL OR effective_time <= command_time THEN
                    RAISE EXCEPTION 'BUDGET_EFFECTIVE_DATE_INVALID';
                END IF;
            END IF;
            INSERT INTO public.budgets_budgetapproval (
                version_id, scope_id, actor_id, review_id, revision, fingerprint, decision_at,
                effective_at, local_effective_date, effective_zone, policy_version
            ) VALUES (
                version_key, scope_key, p_actor, review_key, current_version.revision, content_digest, command_time,
                effective_time, effective_day, 'Africa/Cairo', 'ECM-2'
            );
            UPDATE public.budgets_budgetversion SET status = 'APPROVED' WHERE id = version_key;
            UPDATE public.budgets_budgetscope SET original_version_id = version_key
            WHERE id = scope_key AND original_version_id IS NULL;
            audit_details := jsonb_build_object('effective_at', effective_time);
        WHEN 'CANCEL_DRAFT', 'CANCEL_FUTURE' THEN
            IF p_operation = 'CANCEL_FUTURE' AND NOT EXISTS (
                SELECT 1 FROM public.budgets_budgetapproval WHERE version_id = version_key AND effective_at > command_time
            ) THEN
                RAISE EXCEPTION 'BUDGET_STATUS_CONFLICT';
            END IF;
            INSERT INTO public.budgets_budgetcancellation (version_id, actor_id, decision_at, reason)
            VALUES (version_key, p_actor, command_time, reason);
            UPDATE public.budgets_budgetversion SET status = 'CANCELLED' WHERE id = version_key;
        WHEN 'REBASE' THEN
            IF NOT p_data ? 'expected_basis'
                OR (p_data->>'expected_basis')::uuid IS DISTINCT FROM effective_key
                OR (p_data ? 'previous_basis' AND (p_data->>'previous_basis')::uuid
                    IS DISTINCT FROM current_version.based_on_effective_version_id)
                OR current_version.based_on_effective_version_id IS NOT DISTINCT FROM effective_key THEN
                RAISE EXCEPTION 'BUDGET_BASIS_CONFLICT';
            END IF;
            PERFORM public.budget_validate_content(version_key, false);
            UPDATE public.budgets_budgetversion
            SET based_on_effective_version_id = effective_key, revision = revision + 1
            WHERE id = version_key;
            audit_details := jsonb_build_object('previous_basis', current_version.based_on_effective_version_id,
                                               'expected_basis', effective_key);
        WHEN 'TRANSFER' THEN
            transfer_source := (p_data->>'source_line_id')::uuid;
            IF jsonb_typeof(p_data->'lines') IS DISTINCT FROM 'array'
                OR jsonb_typeof(p_data->'destination_line_ids') IS DISTINCT FROM 'array'
                OR jsonb_array_length(p_data->'lines') > 2000 THEN
                RAISE EXCEPTION 'BUDGET_TRANSFER_INVALID';
            END IF;
            transfer_targets := ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(p_data->'destination_line_ids'));
            IF cardinality(transfer_targets) < 1 OR cardinality(transfer_targets) > 2000
                OR transfer_source = ANY(transfer_targets) OR transfer_source IS NULL
                OR array_position(transfer_targets, NULL) IS NOT NULL
                OR cardinality(transfer_targets) <> (SELECT count(DISTINCT target) FROM unnest(transfer_targets) AS target) THEN
                RAISE EXCEPTION 'BUDGET_TRANSFER_INVALID';
            END IF;
            SELECT amount, bucket_kind INTO transfer_from, source_bucket FROM public.budgets_budgetline
            WHERE id = transfer_source AND version_id = version_key AND bucket_kind IN ('SHARED', 'CONTINGENCY');
            IF NOT FOUND THEN
                RAISE EXCEPTION 'BUDGET_TRANSFER_INVALID';
            END IF;
            SELECT coalesce(sum(amount), 0) INTO previous_destinations FROM public.budgets_budgetline
            WHERE version_id = version_key AND id = ANY(transfer_targets);
            preserved := coalesce((SELECT jsonb_agg(value ORDER BY value->>'id')
                FROM jsonb_array_elements(public.budget_content(version_key))
                WHERE (value->>'id')::uuid <> transfer_source AND NOT (value->>'id')::uuid = ANY(transfer_targets)
            ), '[]'::jsonb);
            PERFORM public.budget_delete_draft_lines(version_key, transfer_source);
            FOR entry IN SELECT to_jsonb(target) FROM unnest(transfer_targets) AS target LOOP
                PERFORM public.budget_delete_draft_lines(version_key, (entry#>>'{}')::uuid);
            END LOOP;
            FOR entry IN SELECT * FROM jsonb_array_elements(p_data->'lines') LOOP
                IF (entry->>'id')::uuid = transfer_source OR (entry->>'id')::uuid = ANY(transfer_targets) THEN
                    PERFORM public.budget_insert_line(version_key, p_project, entry, false);
                END IF;
            END LOOP;
            IF preserved IS DISTINCT FROM coalesce((SELECT jsonb_agg(value ORDER BY value->>'id')
                FROM jsonb_array_elements(public.budget_content(version_key))
                WHERE (value->>'id')::uuid <> transfer_source AND NOT (value->>'id')::uuid = ANY(transfer_targets)
            ), '[]'::jsonb) OR NOT EXISTS (
                SELECT 1 FROM public.budgets_budgetline WHERE id = transfer_source AND version_id = version_key
                AND bucket_kind = source_bucket AND amount < transfer_from
            ) OR (
                SELECT count(*) FROM public.budgets_budgetline WHERE version_id = version_key
                AND id = ANY(transfer_targets) AND bucket_kind = 'DISTRIBUTED'
            ) <> cardinality(transfer_targets) THEN
                RAISE EXCEPTION 'BUDGET_TRANSFER_INVALID';
            END IF;
            SELECT sum(amount) INTO transfer_to FROM public.budgets_budgetline
            WHERE version_id = version_key AND (id = transfer_source OR id = ANY(transfer_targets));
            IF transfer_to IS DISTINCT FROM transfer_from + previous_destinations THEN
                RAISE EXCEPTION 'BUDGET_TRANSFER_UNBALANCED';
            END IF;
            PERFORM public.budget_validate_content(version_key, false);
            UPDATE public.budgets_budgetversion SET revision = revision + 1 WHERE id = version_key;
            audit_details := jsonb_build_object('source_line_id', transfer_source, 'destination_line_ids', transfer_targets);
        END CASE;
    END IF;

    SELECT * INTO STRICT current_version FROM public.budgets_budgetversion WHERE id = version_key;
    response := jsonb_build_object('id', version_key, 'number', current_version.number,
        'status', current_version.status, 'revision', current_version.revision, 'fingerprint', current_version.fingerprint,
        'cloned_from_version_id', current_version.cloned_from_version_id,
        'based_on_effective_version_id', current_version.based_on_effective_version_id);
    IF effective_time IS NOT NULL THEN
        response := response || jsonb_build_object('effective_at', effective_time);
    END IF;
    INSERT INTO public.budgets_budgetauditevent (
        scope_id, version_id, actor_id, operation, request_key, revision, fingerprint, reason, decision_at, details
    ) VALUES (
        scope_key, version_key, p_actor, p_operation, p_key, current_version.revision,
        current_version.fingerprint, reason, command_time, audit_details
    );
    INSERT INTO public.budgets_budgetrequest
        (scope_id, actor_id, operation, request_key, fingerprint, result, decision_at)
    VALUES (scope_key, p_actor, p_operation, p_key, request_digest, response, command_time);
    RETURN response;
END;
$$;

CREATE FUNCTION public.budget_reference_write(p_actor bigint, p_kind text, p_data jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    relation regclass;
    reference_key uuid := (p_data->>'id')::uuid;
    reference_code text := p_data->>'code';
    reference_meaning text := p_data->>'meaning';
    explanation text := coalesce(btrim(p_data->>'reason'), '');
    before_row jsonb;
    after_row jsonb;
    target_fractional boolean;
BEGIN
    IF p_kind = 'UNIT' THEN
        relation := 'public.budgets_budgetunit'::regclass;
        IF p_data ? 'fractional' AND jsonb_typeof(p_data->'fractional') NOT IN ('boolean', 'null') THEN
            RAISE EXCEPTION 'BUDGET_REFERENCE_INVALID';
        END IF;
        target_fractional := (p_data->>'fractional')::boolean;
    ELSIF p_kind = 'COST_ELEMENT' AND NOT p_data ? 'fractional' THEN
        relation := 'public.budgets_costelement'::regclass;
    ELSE
        RAISE EXCEPTION 'BUDGET_REFERENCE_INVALID';
    END IF;
    IF jsonb_typeof(p_data) IS DISTINCT FROM 'object' OR explanation = ''
        OR reference_code IS NULL OR reference_code !~ '^[A-Z][A-Z0-9_]{0,23}$'
        OR coalesce(btrim(reference_meaning), '') = ''
        OR (p_data ? 'active' AND jsonb_typeof(p_data->'active') <> 'boolean') THEN
        RAISE EXCEPTION 'BUDGET_REFERENCE_INVALID';
    END IF;
    IF reference_key IS NULL THEN
        reference_key := gen_random_uuid();
        IF p_kind = 'UNIT' THEN
            INSERT INTO public.budgets_budgetunit
                (id, code, meaning, description, reference_version, active, fractional)
            VALUES (reference_key, reference_code, reference_meaning, coalesce(p_data->>'description', ''),
                    1, coalesce((p_data->>'active')::boolean, true), target_fractional)
            RETURNING to_jsonb(budgets_budgetunit) INTO after_row;
        ELSE
            INSERT INTO public.budgets_costelement
                (id, code, meaning, description, reference_version, active)
            VALUES (reference_key, reference_code, reference_meaning, coalesce(p_data->>'description', ''),
                    1, coalesce((p_data->>'active')::boolean, true))
            RETURNING to_jsonb(budgets_costelement) INTO after_row;
        END IF;
    ELSE
        EXECUTE format('SELECT to_jsonb(item) FROM %s item WHERE item.id = $1 FOR UPDATE', relation)
            INTO before_row USING reference_key;
        IF before_row IS NULL THEN
            RAISE EXCEPTION 'BUDGET_NOT_FOUND';
        END IF;
        IF before_row->>'code' IS DISTINCT FROM reference_code OR before_row->>'meaning' IS DISTINCT FROM reference_meaning
            OR (p_kind = 'UNIT' AND p_data ? 'fractional' AND
                (before_row->>'fractional')::boolean IS DISTINCT FROM target_fractional) THEN
            RAISE EXCEPTION 'BUDGET_REFERENCE_MEANING_CONFLICT';
        END IF;
        EXECUTE format('UPDATE %s item SET description = COALESCE($2, description), active = COALESCE($3, active),
                       reference_version = reference_version + 1 WHERE id = $1 RETURNING to_jsonb(item)', relation)
            INTO after_row USING reference_key, p_data->>'description', (p_data->>'active')::boolean;
    END IF;
    INSERT INTO public.budgets_budgetauditevent
        (actor_id, operation, request_key, fingerprint, reason, decision_at, details)
    VALUES (p_actor, 'REFERENCE', '', '', explanation, clock_timestamp(),
        jsonb_build_object('kind', p_kind, 'before', before_row, 'after', after_row));
    RETURN after_row;
END;
$$;

REVOKE ALL ON FUNCTION public.budget_scope_write_lock(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_scope_read_lock(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_decimal(text, integer, numeric) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_check_unit(uuid, numeric, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_check_unit_rule(numeric, jsonb, text, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_check_dimensions(jsonb, boolean, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_estimate_amount(jsonb, text, boolean, boolean, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_effective_version(uuid, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_cairo_start(date) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_content(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_reference_snapshot(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_check_attachment_overlap(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_validate_content(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_insert_line(uuid, uuid, jsonb, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_delete_draft_lines(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_write(uuid, bigint, text, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_reference_write(bigint, text, jsonb) FROM PUBLIC;

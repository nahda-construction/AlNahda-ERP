CREATE FUNCTION public.cst_exact_numeric(raw text, places integer)
RETURNS numeric
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog
AS $$
DECLARE
    value numeric;
BEGIN
    IF length(raw) > 22 OR raw !~ '^-?[0-9]+([.][0-9]+)?$' THEN
        RAISE EXCEPTION 'Invalid cost number' USING ERRCODE = '22023';
    END IF;
    value := raw::numeric;
    IF scale(value) > places OR abs(value) >= (10::numeric ^ (20 - places)) THEN
        RAISE EXCEPTION 'Cost number exceeds precision or capacity' USING ERRCODE = '22023';
    END IF;
    RETURN value;
END
$$;

CREATE FUNCTION public.cst_authorize(
    target_project uuid, actor integer, roles text[], permission_code text
)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    -- Use the same rows updated by project-membership revocation. Lock every
    -- eligible membership before deciding, including for receipt replay.
    PERFORM membership.id
    FROM public.access_control_projectaccess AS membership
    WHERE membership.user_id = actor AND membership.project_id = target_project
    ORDER BY membership.id
    FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (
        SELECT 1
        FROM public.access_control_projectaccess AS membership
        JOIN public.projects_project AS project ON project.id = membership.project_id
        JOIN public.auth_user AS account ON account.id = membership.user_id
        JOIN public.auth_user_groups AS group_link ON group_link.user_id = account.id
        JOIN public.auth_group AS team ON team.id = group_link.group_id
        WHERE membership.user_id = actor AND membership.project_id = target_project
          AND membership.role = ANY(roles) AND membership.active
          AND project.status = 'ACTIVE' AND account.is_active AND team.name = 'ERP_EMPLOYEE'
    ) OR (
        permission_code IS NOT NULL AND NOT EXISTS (
            SELECT 1
            FROM public.auth_permission AS permission
            JOIN public.django_content_type AS content ON content.id = permission.content_type_id
            WHERE content.app_label = 'access_control' AND content.model = 'projectaccess'
              AND permission.codename = permission_code
              AND (
                EXISTS (
                    SELECT 1 FROM public.auth_user_user_permissions AS direct
                    WHERE direct.user_id = actor AND direct.permission_id = permission.id
                ) OR EXISTS (
                    SELECT 1 FROM public.auth_user_groups AS membership
                    JOIN public.auth_group_permissions AS inherited ON inherited.group_id = membership.group_id
                    WHERE membership.user_id = actor AND inherited.permission_id = permission.id
                )
              )
        )
    ) THEN
        RAISE EXCEPTION 'Cost project access denied' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE FUNCTION public.cst_lock_project(target_project uuid, actor integer, roles text[])
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.cst_authorize(target_project, actor, roles, NULL);
END
$$;

CREATE FUNCTION public.cst_lock_scope(target_scope uuid, actor integer, roles text[])
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    target_project uuid;
BEGIN
    SELECT project_id INTO STRICT target_project FROM public.costing_servicescope WHERE id = target_scope;
    PERFORM public.cst_authorize(target_project, actor, roles, NULL);
    PERFORM id FROM public.costing_servicescope WHERE id = target_scope FOR UPDATE;
    RETURN target_project;
END
$$;

CREATE FUNCTION public.cst_lock_windows(target_project uuid)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM id FROM public.projects_project WHERE id = target_project FOR UPDATE;
    PERFORM id
    FROM public.costing_analysiswindow
    WHERE project_id = target_project
    ORDER BY id
    FOR UPDATE;
END
$$;

CREATE FUNCTION public.cst_approval_permission(request_kind text)
RETURNS text
LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog
AS $$
    SELECT CASE request_kind
        WHEN 'PROOF' THEN 'cost_approve_prove'
        WHEN 'INVOICE' THEN 'cost_approve_settle'
        WHEN 'ALLOCATE' THEN 'cost_approve_allocate'
        WHEN 'CORRECT' THEN 'cost_approve_correct'
        WHEN 'REVERSE' THEN 'cost_approve_reverse'
    END
$$;

CREATE FUNCTION public.cst_lock_request_windows(target_request uuid, actor integer)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    request public.costing_costrequest%ROWTYPE;
    target_project uuid;
BEGIN
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request;
    target_project := public.cst_lock_scope(request.scope_id, actor, ARRAY['MANAGER']);
    PERFORM public.cst_authorize(
        target_project, actor, ARRAY['MANAGER'], public.cst_approval_permission(request.kind)
    );
    PERFORM public.cst_lock_windows(target_project);
END
$$;

CREATE FUNCTION public.cst_cut_window(target_window uuid, report_id uuid, close_only boolean)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    target_project uuid;
BEGIN
    SELECT project_id INTO STRICT target_project FROM public.costing_analysiswindow WHERE id = target_window;
    PERFORM public.cst_lock_windows(target_project);
    IF close_only THEN
        UPDATE public.costing_analysiswindow SET closed = true WHERE id = target_window;
        RETURN;
    END IF;
    INSERT INTO public.costing_reportsnapshot (id, window_id, cut_at)
    VALUES (report_id, target_window, clock_timestamp());
    INSERT INTO public.costing_reportmembership (id, snapshot_id, effect_id)
    SELECT gen_random_uuid(), report_id, effect.id
    FROM public.costing_costeffect AS effect WHERE effect.window_id = target_window;
END
$$;

CREATE FUNCTION public.cst_audit(
    target_request uuid, target_scope uuid, actor integer, audit_event text,
    audit_revision integer, audit_reason text
)
RETURNS void
LANGUAGE sql SET search_path = pg_catalog
AS $$
    INSERT INTO public.costing_costaudit
        (id, request_id, scope_id, actor_id, event, revision, reason, occurred_at, snapshot)
    SELECT gen_random_uuid(), target_request, target_scope, actor, audit_event, audit_revision, audit_reason,
           clock_timestamp(), jsonb_build_object('kind', request.kind, 'content', request.payload)
    FROM public.costing_costrequest AS request WHERE request.id = target_request
$$;

CREATE FUNCTION public.cst_create_scope(
    scope_id uuid, target_project uuid, actor integer, agreement_ref text,
    evidence text, historical_unit text, performance_ceiling numeric, indivisible boolean
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.cst_authorize(target_project, actor, ARRAY['MANAGER'], 'cost_scope');
    IF length(btrim(agreement_ref)) = 0 OR length(btrim(evidence)) = 0
        OR length(btrim(historical_unit)) = 0
        OR public.cst_exact_numeric(performance_ceiling::text, 4) <= 0
        OR (indivisible AND performance_ceiling <> 1)
    THEN
        RAISE EXCEPTION 'Invalid service scope' USING ERRCODE = '22023';
    END IF;
    INSERT INTO public.costing_servicescope
        (id, project_id, created_by_id, reference, agreement_evidence, unit, ceiling, indivisible)
    VALUES (
        scope_id, target_project, actor, btrim(agreement_ref), btrim(evidence), btrim(historical_unit),
        performance_ceiling, indivisible
    );
    RETURN scope_id;
END
$$;

CREATE FUNCTION public.cst_save_request(
    target_request uuid, target_scope uuid, actor integer, request_kind text, expected_revision integer, body jsonb
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    target_project uuid;
    new_revision integer;
    event text;
    frozen_body jsonb;
    basis_id uuid;
BEGIN
    target_project := public.cst_lock_scope(target_scope, actor, ARRAY['OPERATOR', 'MANAGER']);
    PERFORM public.cst_authorize(target_project, actor, ARRAY['OPERATOR', 'MANAGER'], 'cost_prepare');
    IF jsonb_typeof(body) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'Invalid cost request body' USING ERRCODE = '22023';
    END IF;
    -- A submitted request can depend on an existing proof revision only
    -- when that revision was resolved in this scope while holding its lock.
    frozen_body := body - 'basis_effect';
    IF request_kind <> 'PROOF' AND body->>'part_id' IS NOT NULL THEN
        SELECT effect.id INTO basis_id FROM public.costing_costeffect AS effect
        WHERE effect.scope_id = target_scope
          AND (effect.id = (body->>'part_id')::uuid OR effect.proof_id = (body->>'part_id')::uuid)
        ORDER BY effect.sequence DESC LIMIT 1;
    END IF;
    IF basis_id IS NOT NULL THEN
        frozen_body := frozen_body || jsonb_build_object('basis_effect', basis_id);
    END IF;
    IF expected_revision = 0 THEN
        INSERT INTO public.costing_costrequest
            (id, scope_id, created_by_id, kind, status, revision, payload, reason)
        VALUES (target_request, target_scope, actor, request_kind, 'DRAFT', 1, frozen_body, '');
        new_revision := 1;
        event := 'CREATED';
    ELSE
        UPDATE public.costing_costrequest SET payload = frozen_body, revision = revision + 1
        WHERE id = target_request AND scope_id = target_scope AND created_by_id = actor
          AND kind = request_kind AND status = 'DRAFT' AND revision = expected_revision
        RETURNING revision INTO STRICT new_revision;
        event := 'EDITED';
    END IF;
    PERFORM public.cst_audit(target_request, target_scope, actor, event, new_revision, '');
    RETURN target_request;
END
$$;

CREATE FUNCTION public.cst_transition(
    target_request uuid, actor integer, expected_revision integer, next_status text,
    transition_reason text, transport_key uuid, payload_fingerprint text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    request public.costing_costrequest%ROWTYPE;
    existing public.costing_costreceipt%ROWTYPE;
    target_project uuid;
    roles text[];
    permission_code text;
BEGIN
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request;
    IF next_status IN ('DRAFT', 'SUBMITTED') THEN
        roles := ARRAY['OPERATOR', 'MANAGER'];
        permission_code := 'cost_prepare';
    ELSE
        roles := ARRAY['MANAGER'];
        permission_code := CASE WHEN next_status <> 'HELD' THEN 'cost_reject'
            ELSE public.cst_approval_permission(request.kind)
        END;
    END IF;
    target_project := public.cst_lock_scope(request.scope_id, actor, roles);
    PERFORM public.cst_authorize(target_project, actor, roles, permission_code);
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request FOR UPDATE;
    IF (
        (next_status IN ('DRAFT', 'SUBMITTED') AND request.created_by_id <> actor)
        OR (next_status NOT IN ('DRAFT', 'SUBMITTED') AND request.created_by_id = actor)
    ) THEN
        RAISE EXCEPTION 'Another employee owns this draft' USING ERRCODE = '42501';
    END IF;
    IF transport_key IS NOT NULL THEN
        PERFORM public.cst_authorize(
            target_project, actor, ARRAY['OPERATOR', 'MANAGER', 'VIEWER'], 'cost_view'
        );
        IF payload_fingerprint IS NULL OR payload_fingerprint !~ '^[0-9a-f]{64}$' THEN
            RAISE EXCEPTION 'Invalid cost request fingerprint' USING ERRCODE = '22023';
        END IF;
        SELECT * INTO existing FROM public.costing_costreceipt
        WHERE scope_id = request.scope_id AND actor_id = actor AND key = transport_key;
        IF FOUND THEN
            IF existing.request_id = target_request AND existing.operation = next_status
               AND existing.fingerprint = payload_fingerprint THEN
                RETURN target_request;
            END IF;
            RAISE EXCEPTION 'Cost idempotency key conflict' USING ERRCODE = '23505';
        END IF;
    END IF;

    IF request.revision IS DISTINCT FROM expected_revision OR NOT (
        (request.status = 'DRAFT' AND next_status = 'SUBMITTED')
        OR (request.status = 'SUBMITTED' AND next_status = 'DRAFT')
        OR (request.status = 'SUBMITTED' AND next_status IN ('HELD', 'REJECTED', 'CANCELLED'))
        OR (request.status = 'HELD' AND next_status IN ('HELD', 'REJECTED', 'CANCELLED'))
    ) OR (next_status IN ('HELD', 'REJECTED', 'CANCELLED') AND coalesce(btrim(transition_reason), '') = '') THEN
        RAISE EXCEPTION 'Invalid cost request transition' USING ERRCODE = '22023';
    END IF;
    UPDATE public.costing_costrequest
    SET status = next_status, reason = coalesce(transition_reason, ''),
        revision = revision + CASE WHEN next_status = 'DRAFT' THEN 1 ELSE 0 END
    WHERE id = target_request RETURNING * INTO request;
    IF transport_key IS NOT NULL THEN
        INSERT INTO public.costing_costreceipt
            (id, scope_id, actor_id, request_id, key, operation, fingerprint)
        VALUES (
            gen_random_uuid(), request.scope_id, actor, target_request,
            transport_key, next_status, payload_fingerprint
        );
    END IF;
    PERFORM public.cst_audit(
        target_request, request.scope_id, actor, next_status, request.revision, request.reason
    );
    RETURN target_request;
END
$$;

CREATE FUNCTION public.cst_grant_period(target_request uuid, actor integer, expected_revision integer, target_window uuid, reason text)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    request public.costing_costrequest%ROWTYPE;
    target_project uuid;
BEGIN
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request;
    target_project := public.cst_lock_scope(request.scope_id, actor, ARRAY['OPERATOR', 'MANAGER']);
    PERFORM public.cst_authorize(
        target_project, actor, ARRAY['OPERATOR', 'MANAGER'], 'cost_period'
    );
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request FOR UPDATE;
    PERFORM public.cst_lock_windows(target_project);
    IF request.status NOT IN ('SUBMITTED', 'HELD') OR request.revision IS DISTINCT FROM expected_revision
       OR coalesce(btrim(reason), '') = ''
       OR NOT EXISTS (
           SELECT 1
           FROM public.costing_analysiswindow AS alternate
           WHERE alternate.id = target_window AND alternate.project_id = target_project AND NOT alternate.closed
             AND NOT EXISTS (SELECT 1 FROM public.costing_reportsnapshot WHERE window_id = alternate.id)
       )
    THEN
        RAISE EXCEPTION 'Invalid alternate cost period' USING ERRCODE = '22023';
    END IF;
    INSERT INTO public.costing_periodauthorization (id, request_id, revision, window_id, actor_id, reason)
    VALUES (gen_random_uuid(), target_request, request.revision, target_window, actor, reason);
    PERFORM public.cst_audit(target_request, request.scope_id, actor, 'PERIOD_AUTHORIZED', request.revision, reason);
    RETURN target_request;
END
$$;

CREATE FUNCTION public.cst_balances(target_proof uuid)
RETURNS TABLE(destination text, cents numeric)
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT coalesce(move.destination_id::text, 'unallocated'), trunc(sum(move.amount) * 100)
    FROM public.costing_costmovement AS move
    JOIN public.costing_costeffect AS effect ON effect.id = move.effect_id
    WHERE effect.id = target_proof OR effect.proof_id = target_proof
    GROUP BY move.destination_id
$$;

CREATE FUNCTION public.cst_validate_allocation(
    target_proof uuid, target_project uuid, body jsonb, frozen jsonb, current_total numeric
)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    assignable numeric := public.cst_exact_numeric(frozen->>'amount', 2) * 100;
BEGIN
    IF assignable IS NULL OR assignable < 0 OR assignable > current_total * 100
       OR jsonb_typeof(frozen->'weights') IS DISTINCT FROM 'object'
       OR (assignable > 0 AND frozen->'weights' = '{}'::jsonb)
       OR EXISTS (
           SELECT 1 FROM jsonb_each_text(frozen->'weights') AS weight
           WHERE public.cst_exact_numeric(weight.value, 4) <= 0 OR weight.value IS NULL
              OR NOT EXISTS (
                  SELECT 1 FROM public.projects_worknode AS node
                  WHERE node.id::text = weight.key AND node.project_id = target_project
                    AND node.node_type IN ('ITEM', 'ACTIVITY_1', 'ACTIVITY_2')
                    AND node.status = 'ACTIVE'
                    AND NOT EXISTS (
                        SELECT 1 FROM public.projects_worknode AS child WHERE child.parent_id = node.id
                    )
              )
       ) THEN
        RAISE EXCEPTION 'Invalid protected allocation basis' USING ERRCODE = '22023';
    END IF;
    IF EXISTS (
        WITH weights AS (
            SELECT key, public.cst_exact_numeric(value, 4) * 10000 AS weight
            FROM jsonb_each_text(frozen->'weights')
        ), total AS (
            SELECT sum(weight) AS total FROM weights
        ), floors AS (
            SELECT key, div(assignable * weight, total) AS floor, mod(assignable * weight, total) AS remainder
            FROM weights CROSS JOIN total
        ), target AS (
            SELECT key, floor + CASE WHEN row_number() OVER(ORDER BY remainder DESC, key COLLATE "C")
                                     <= assignable - sum(floor) OVER () THEN 1 ELSE 0 END AS cents
            FROM floors
            UNION ALL
            SELECT 'unallocated', current_total * 100 - assignable
        ), baseline AS (
            SELECT * FROM public.cst_balances(target_proof)
        ), required AS (
            SELECT coalesce(target.key, baseline.destination) AS destination,
                   coalesce(target.cents, 0) - coalesce(baseline.cents, 0) AS cents
            FROM target FULL JOIN baseline ON target.key = baseline.destination
        ), supplied AS (
            SELECT coalesce(movement->>'destination', 'unallocated') AS destination,
                   public.cst_exact_numeric(movement->>'amount', 2) * 100 AS cents
            FROM jsonb_array_elements(body->'movements') AS movement
        )
        (SELECT * FROM required WHERE cents <> 0 EXCEPT SELECT * FROM supplied)
        UNION ALL
        (SELECT * FROM supplied EXCEPT SELECT * FROM required WHERE cents <> 0)
    ) THEN
        RAISE EXCEPTION 'Allocation movements differ from protected weight distribution' USING ERRCODE = '22023';
    END IF;
END
$$;

CREATE FUNCTION public.cst_validate_correction(
    target_proof uuid, body jsonb, corrected_cents numeric,
    previous_quantity numeric, original_total numeric
)
RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    history jsonb;
    prior_correction_sequence bigint;
    prior_snapshot jsonb;
    prior_allocation uuid;
    destination record;
    total_selected numeric := 0;
    total_original numeric := 0;
    selected_numerator numeric;
    selected_weight numeric;
    selected_key text;
    first_unselected_numerator numeric;
    first_unselected_weight numeric;
    first_unselected_key text;
    mark numeric;
BEGIN
    SELECT effect.sequence, effect.snapshot INTO prior_correction_sequence, prior_snapshot
    FROM public.costing_costeffect AS effect
    JOIN public.costing_costrequest AS request ON request.id = effect.request_id
    WHERE effect.proof_id = target_proof AND request.kind = 'CORRECT'
    ORDER BY effect.sequence LIMIT 1;

    IF FOUND THEN
        history := prior_snapshot->'historical_balances';
        prior_allocation := (prior_snapshot->>'historical_allocation_id')::uuid;
        IF EXISTS (
            SELECT 1 FROM public.costing_costeffect AS effect
            JOIN public.costing_costrequest AS request ON request.id = effect.request_id
            WHERE effect.proof_id = target_proof AND request.kind = 'ALLOCATE'
              AND effect.sequence > prior_correction_sequence
              AND EXISTS (SELECT 1 FROM public.costing_costmovement WHERE effect_id = effect.id)
        ) THEN
            RAISE EXCEPTION 'Historical correction allocation has changed' USING ERRCODE = '22023';
        END IF;
    ELSE
        SELECT coalesce(jsonb_object_agg(balance.destination, balance.cents), '{}'::jsonb) INTO history
        FROM public.cst_balances(target_proof) AS balance;
        SELECT effect.id INTO prior_allocation FROM public.costing_costeffect AS effect
        JOIN public.costing_costrequest AS request ON request.id = effect.request_id
        WHERE effect.proof_id = target_proof AND request.kind = 'ALLOCATE'
        ORDER BY effect.sequence DESC LIMIT 1;
    END IF;

    -- The chosen sequence must be a prefix of the ordered historical marks.
    -- Validate just the last chosen and first unchosen: one pass over the
    -- destinations and exact cross multiplication, independent of the cents.
    FOR destination IN
        WITH initial AS (
            SELECT key, value::numeric AS cents FROM jsonb_each_text(history)
        ), changes AS (
            SELECT coalesce(movement->>'destination', 'unallocated') AS key,
                   public.cst_exact_numeric(movement->>'amount', 2) * 100 AS cents
            FROM jsonb_array_elements(body->'movements') AS movement
        ), keys AS (
            SELECT key FROM initial
            UNION
            SELECT balance.destination FROM public.cst_balances(target_proof) AS balance
            UNION
            SELECT key FROM changes
        )
        SELECT keys.key, coalesce(initial.cents, 0) AS capacity,
               coalesce(initial.cents, 0) - coalesce(prior.cents, 0) - coalesce(changes.cents, 0) AS selected
        FROM keys
        LEFT JOIN initial USING (key)
        LEFT JOIN public.cst_balances(target_proof) AS prior ON prior.destination = keys.key
        LEFT JOIN changes ON changes.key = keys.key
    LOOP
        IF destination.selected < 0 OR destination.selected > destination.capacity THEN
            RAISE EXCEPTION 'Correction would overdraw historical allocation' USING ERRCODE = '22023';
        END IF;
        total_original := total_original + destination.capacity;
        total_selected := total_selected + destination.selected;
        IF destination.selected > 0 THEN
            mark := 2 * destination.selected - 1;
            IF selected_numerator IS NULL
               OR mark * selected_weight > selected_numerator * destination.capacity
               OR (mark * selected_weight = selected_numerator * destination.capacity
                   AND destination.key COLLATE "C" > selected_key COLLATE "C") THEN
                selected_numerator := mark;
                selected_weight := destination.capacity;
                selected_key := destination.key;
            END IF;
        END IF;
        IF destination.selected < destination.capacity THEN
            mark := 2 * destination.selected + 1;
            IF first_unselected_numerator IS NULL
               OR mark * first_unselected_weight < first_unselected_numerator * destination.capacity
               OR (mark * first_unselected_weight = first_unselected_numerator * destination.capacity
                   AND destination.key COLLATE "C" < first_unselected_key COLLATE "C") THEN
                first_unselected_numerator := mark;
                first_unselected_weight := destination.capacity;
                first_unselected_key := destination.key;
            END IF;
        END IF;
    END LOOP;
    IF total_original <> original_total * 100 OR total_selected <> corrected_cents
       OR selected_numerator * first_unselected_weight > first_unselected_numerator * selected_weight
       OR (
           selected_numerator * first_unselected_weight = first_unselected_numerator * selected_weight
           AND selected_key COLLATE "C" >= first_unselected_key COLLATE "C"
       ) THEN
        RAISE EXCEPTION 'Correction does not match the cumulative historical allocation' USING ERRCODE = '22023';
    END IF;
    RETURN jsonb_build_object(
        'historical_balances', history, 'historical_value', original_total::text,
        'historical_quantity', previous_quantity::text, 'historical_allocation_id', prior_allocation
    );
END
$$;

CREATE FUNCTION public.cst_post(
    target_request uuid, actor integer, expected_revision integer,
    transport_key uuid, payload_fingerprint text, body jsonb
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
#variable_conflict use_variable
DECLARE
    request public.costing_costrequest%ROWTYPE;
    scope public.costing_servicescope%ROWTYPE;
    existing public.costing_costreceipt%ROWTYPE;
    original public.costing_costeffect%ROWTYPE;
    proof public.costing_costeffect%ROWTYPE;
    chosen_window public.costing_analysiswindow%ROWTYPE;
    target_project uuid;
    target_window uuid;
    proof_id uuid;
    original_id uuid;
    origin_window uuid;
    window_count integer;
    transaction_effect uuid := gen_random_uuid();
    performance_date date;
    classification text;
    approval_permission text;
    invoice_series text := coalesce(body->>'invoice_series', '');
    invoice_revision text := coalesce(body->>'invoice_revision', '');
    coverage_start numeric := public.cst_exact_numeric(body->>'coverage_start', 4);
    coverage_end numeric := public.cst_exact_numeric(body->>'coverage_end', 4);
    quantity numeric := public.cst_exact_numeric(body->>'quantity', 4);
    amount numeric := public.cst_exact_numeric(body->>'amount', 2);
    prior_amount numeric;
    original_net numeric;
    current_corrected_quantity numeric;
    current_total numeric;
    prior_invoice_id uuid;
    prior_invoice_sequence bigint;
    prior_invoice_supplement numeric := 0;
    protected_basis_id uuid;
    next_sequence bigint;
    evidence_snapshot jsonb;
    movement_total numeric;
BEGIN
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request;
    target_project := public.cst_lock_scope(request.scope_id, actor, ARRAY['MANAGER']);
    SELECT * INTO STRICT request FROM public.costing_costrequest WHERE id = target_request FOR UPDATE;
    approval_permission := public.cst_approval_permission(request.kind);
    PERFORM public.cst_authorize(target_project, actor, ARRAY['MANAGER'], approval_permission);
    PERFORM public.cst_authorize(
        target_project, actor, ARRAY['OPERATOR', 'MANAGER', 'VIEWER'], 'cost_view'
    );
    IF request.created_by_id = actor THEN
        RAISE EXCEPTION 'Cost request cannot be self approved' USING ERRCODE = '42501';
    END IF;
    IF transport_key IS NULL OR payload_fingerprint IS NULL OR payload_fingerprint !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Approval requires an idempotency key and fingerprint' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO existing FROM public.costing_costreceipt
    WHERE scope_id = request.scope_id AND actor_id = actor AND key = transport_key;
    IF FOUND THEN
        IF existing.request_id = target_request AND existing.fingerprint = payload_fingerprint
           AND existing.operation = 'APPROVED' THEN
            RETURN target_request;
        END IF;
        RAISE EXCEPTION 'Cost idempotency key conflict' USING ERRCODE = '23505';
    END IF;

    IF request.status NOT IN ('SUBMITTED', 'HELD') OR request.revision IS DISTINCT FROM expected_revision OR amount IS NULL OR quantity IS NULL
       OR jsonb_typeof(body->'snapshot') IS DISTINCT FROM 'object'
       OR jsonb_typeof(body->'movements') IS DISTINCT FROM 'array'
    THEN
        RAISE EXCEPTION 'Cost request has no eligible immutable submission' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO STRICT scope FROM public.costing_servicescope WHERE id = request.scope_id;
    original_id := (body->>'original')::uuid;
    target_window := (body->>'window')::uuid;
    performance_date := (body->>'performance_date')::date;

    evidence_snapshot := jsonb_build_object(
        'unit', scope.unit, 'agreement_evidence', scope.agreement_evidence,
        'scope_reference', scope.reference, 'submitted_content', request.payload
    );
    IF request.kind = 'PROOF' THEN
        IF original_id IS NOT NULL OR invoice_series <> '' OR invoice_revision <> ''
            OR coverage_start IS NULL OR coverage_end IS NULL
            OR coverage_start < 0 OR coverage_start >= coverage_end OR coverage_end > scope.ceiling
            OR (scope.indivisible AND (coverage_start <> 0 OR coverage_end <> 1))
            OR quantity <> coverage_end - coverage_start
            OR amount < 0 OR performance_date IS NULL
            OR request.payload->'accepted' IS DISTINCT FROM 'true'::jsonb
            OR request.payload->'non_stock' IS DISTINCT FROM 'true'::jsonb
            OR coalesce(btrim(request.payload->>'part_reference'), '') = ''
            OR coalesce(btrim(request.payload->>'evidence_reference'), '') = ''
            OR coalesce(btrim(request.payload->>'evidence_revision'), '') = ''
            OR coalesce(btrim(request.payload->>'net_evidence_reference'), '') = ''
            OR public.cst_exact_numeric(request.payload->>'begin', 4) IS DISTINCT FROM coverage_start
            OR public.cst_exact_numeric(request.payload->>'end', 4) IS DISTINCT FROM coverage_end
            OR public.cst_exact_numeric(request.payload->>'net', 2) IS DISTINCT FROM amount
            OR (request.payload->>'performance_date')::date IS DISTINCT FROM performance_date
            OR EXISTS (
                SELECT 1
                FROM public.costing_costeffect AS effect
                JOIN public.costing_costrequest AS accepted ON accepted.id = effect.request_id
                WHERE effect.scope_id = request.scope_id AND effect.original_id IS NULL
                  AND (
                      (effect.coverage_start < coverage_end AND coverage_start < effect.coverage_end)
                      OR accepted.payload->>'part_reference' = request.payload->>'part_reference'
                  )
            )
            OR EXISTS (
                SELECT 1 FROM jsonb_array_elements(body->'movements') AS movement
                WHERE movement->>'destination' IS NOT NULL
            )
        THEN
            RAISE EXCEPTION 'Service proof conflicts with accepted coverage or lacks valid evidence'
                USING ERRCODE = '22023';
        END IF;
    ELSE
        -- The report cut holds the window lock and its membership FK may take
        -- KEY SHARE on these effects. Neither writer changes effect keys.
        SELECT effect.* INTO STRICT original
        FROM public.costing_costeffect AS effect
        WHERE effect.id = original_id AND effect.scope_id = request.scope_id
        FOR NO KEY UPDATE;
        proof_id := (request.payload->>'part_id')::uuid;
        SELECT effect.* INTO STRICT proof
        FROM public.costing_costeffect AS effect
        WHERE effect.id = proof_id AND effect.scope_id = request.scope_id AND effect.original_id IS NULL
        FOR NO KEY UPDATE;
        IF performance_date IS DISTINCT FROM proof.performance_date
            OR (request.kind IN ('ALLOCATE', 'CORRECT') AND original_id IS DISTINCT FROM proof_id)
            OR (request.kind <> 'INVOICE' AND (invoice_series <> '' OR invoice_revision <> ''))
            OR coverage_start IS NOT NULL OR coverage_end IS NOT NULL
        THEN
            RAISE EXCEPTION 'Cost adjustment cannot change the coverage or performance date'
                USING ERRCODE = '22023';
        END IF;
        SELECT coalesce(sum(effect.amount), 0) INTO current_total
        FROM public.costing_costeffect AS effect
        WHERE effect.id = proof_id OR effect.proof_id = proof_id;
        SELECT -coalesce(sum(effect.quantity), 0) INTO current_corrected_quantity
        FROM public.costing_costeffect AS effect
        WHERE effect.proof_id = proof_id;

        SELECT effect.id INTO protected_basis_id FROM public.costing_costeffect AS effect
        WHERE effect.id = proof_id OR effect.proof_id = proof_id ORDER BY effect.sequence DESC LIMIT 1;
        evidence_snapshot := evidence_snapshot || jsonb_build_object(
            'part_id', proof_id, 'basis_effect', protected_basis_id
        );
        IF request.kind = 'INVOICE' THEN
            original_net := public.cst_exact_numeric(request.payload->>'net', 2);
            SELECT coalesce(sum(effect.amount), 0) INTO prior_amount
            FROM public.costing_costeffect AS effect
            WHERE effect.proof_id = proof_id AND effect.invoice_series = invoice_series;
            SELECT effect.id, effect.sequence, public.cst_exact_numeric(effect.snapshot->>'unallocated_supplement', 2)
            INTO prior_invoice_id, prior_invoice_sequence, prior_invoice_supplement
            FROM public.costing_costeffect AS effect
            WHERE effect.proof_id = proof_id AND effect.invoice_series = invoice_series
            ORDER BY effect.sequence DESC LIMIT 1;
            IF prior_invoice_id IS NOT NULL THEN
                SELECT greatest(0, prior_invoice_supplement + coalesce(sum(move.amount), 0))
                INTO prior_invoice_supplement
                FROM public.costing_costmovement AS move
                JOIN public.costing_costeffect AS effect ON effect.id = move.effect_id
                WHERE effect.proof_id = proof_id AND effect.sequence > prior_invoice_sequence
                  AND move.destination_id IS NULL AND move.amount < 0;
            END IF;
            evidence_snapshot := evidence_snapshot || jsonb_build_object(
                'invoice_net', original_net::text,
                'unallocated_supplement', greatest(0, coalesce(prior_invoice_supplement, 0) + amount)::text
            );
            IF quantity <> 0 OR EXISTS (
                SELECT 1 FROM public.costing_costeffect AS prior
                JOIN public.costing_costrequest AS accepted ON accepted.id = prior.request_id
                WHERE prior.proof_id = proof_id AND accepted.kind = 'CORRECT'
            )
               OR original_net IS NULL OR original_net < 0
               OR coalesce(btrim(invoice_series), '') = '' OR coalesce(btrim(invoice_revision), '') = ''
               OR invoice_series IS DISTINCT FROM request.payload->>'invoice_line_reference'
               OR invoice_revision IS DISTINCT FROM request.payload->>'invoice_revision'
               OR prior_invoice_id IS DISTINCT FROM (request.payload->>'previous_invoice_id')::uuid
               OR original_id IS DISTINCT FROM coalesce(prior_invoice_id, proof_id)
               OR coalesce(btrim(request.payload->>'coverage_evidence_reference'), '') = ''
               OR amount IS DISTINCT FROM (original_net - proof.amount - prior_amount)
               OR EXISTS (
                   SELECT 1 FROM public.costing_costeffect AS effect
                   WHERE effect.proof_id = proof_id AND effect.invoice_series NOT IN ('', invoice_series)
               )
               OR (amount < 0 AND (
                   coalesce(btrim(request.payload->>'negative_evidence_reference'), '') = ''
                   OR jsonb_typeof(request.payload->'negative_assignments') IS DISTINCT FROM 'object'
                   OR EXISTS (
                       SELECT 1 FROM jsonb_each_text(request.payload->'negative_assignments') AS assignment
                       WHERE public.cst_exact_numeric(assignment.value, 2) <= 0 OR NOT EXISTS (
                           SELECT 1 FROM jsonb_array_elements(body->'movements') AS movement
                           WHERE coalesce(movement->>'destination', 'unallocated') = assignment.key
                       )
                   )
               ))
               OR (amount >= 0 AND request.payload->'negative_assignments' <> '{}'::jsonb)
               OR (amount < 0 AND prior_invoice_id IS NOT NULL AND prior_amount > 0 AND (
                   -amount > prior_invoice_supplement
                   OR EXISTS (
                       SELECT 1 FROM jsonb_array_elements(body->'movements') AS movement
                       WHERE movement->>'destination' IS NOT NULL
                   )
               ))
               OR EXISTS (
                   SELECT 1 FROM public.costing_costrequest AS blocking
                   WHERE blocking.scope_id = request.scope_id AND blocking.status = 'HELD'
                     AND blocking.kind IN ('CORRECT', 'REVERSE')
                     AND blocking.payload->>'part_id' = proof_id::text
                     AND blocking.payload->>'basis_effect' = protected_basis_id::text
               )
               OR EXISTS (
                   SELECT 1
                   FROM jsonb_array_elements(body->'movements') AS movement
                   WHERE (amount > 0 AND movement->>'destination' IS NOT NULL)
                      OR (amount < 0 AND (
                         public.cst_exact_numeric(movement->>'amount', 2) >= 0
                         OR public.cst_exact_numeric(
                             (request.payload->'negative_assignments')->>coalesce(
                                 movement->>'destination', 'unallocated'
                             ), 2
                         ) IS DISTINCT FROM -public.cst_exact_numeric(movement->>'amount', 2)
                      ))
                      OR (amount = 0 AND public.cst_exact_numeric(movement->>'amount', 2) <> 0)
               )
            THEN
                RAISE EXCEPTION 'Invoice does not match eligible proven coverage' USING ERRCODE = '22023';
            END IF;
        ELSIF request.kind = 'ALLOCATE' THEN
            IF quantity <> 0 OR amount <> 0 OR current_corrected_quantity <> 0
               OR coalesce(btrim(request.payload->>'distribution_reference'), '') = ''
            THEN
                RAISE EXCEPTION 'Allocation conflicts with protected coverage' USING ERRCODE = '22023';
            END IF;
            PERFORM public.cst_validate_allocation(proof_id, target_project, body, request.payload, current_total);
        ELSIF request.kind = 'CORRECT' THEN
            IF scope.indivisible OR quantity >= 0 OR current_corrected_quantity - quantity > proof.quantity
               OR quantity IS DISTINCT FROM -public.cst_exact_numeric(request.payload->>'quantity', 4)
               OR coalesce(btrim(request.payload->>'correction_evidence_reference'), '') = ''
               OR amount IS DISTINCT FROM (
                   div(200 * proof.amount * current_corrected_quantity + proof.quantity, 2 * proof.quantity) / 100
                   - div(200 * proof.amount * (current_corrected_quantity - quantity) + proof.quantity,
                         2 * proof.quantity) / 100
               )
               OR EXISTS (
                   SELECT 1 FROM public.costing_costeffect AS effect
                   WHERE effect.proof_id = proof_id AND effect.invoice_series <> ''
               )
               OR EXISTS (
                   SELECT 1 FROM public.costing_costrequest AS blocking
                   WHERE blocking.scope_id = request.scope_id AND blocking.status = 'HELD'
                     AND blocking.kind IN ('INVOICE', 'ALLOCATE')
                     AND blocking.payload->>'part_id' = proof_id::text
                     AND blocking.payload->>'basis_effect' = protected_basis_id::text
               )
               OR EXISTS (
                   SELECT 1 FROM jsonb_array_elements(body->'movements') AS movement
                   WHERE public.cst_exact_numeric(movement->>'amount', 2) > 0
               )
            THEN
                RAISE EXCEPTION 'Correction is not covered by the historical proof' USING ERRCODE = '22023';
            END IF;
            evidence_snapshot := evidence_snapshot || public.cst_validate_correction(
                proof_id, body,
                div(200 * proof.amount * (current_corrected_quantity - quantity) + proof.quantity,
                    2 * proof.quantity),
                proof.quantity, proof.amount
            );
        ELSE
            IF original.original_id IS DISTINCT FROM proof_id OR original.quantity >= 0
               OR original_id IS DISTINCT FROM (request.payload->>'movement_id')::uuid
               OR coalesce(btrim(request.payload->>'reversal_evidence_reference'), '') = ''
               OR quantity <> -original.quantity OR amount <> -original.amount
               OR EXISTS (
                   SELECT 1 FROM public.costing_costeffect AS reversal WHERE reversal.original_id = original_id
               )
               OR EXISTS (
                   SELECT 1 FROM public.costing_costeffect AS later
                   WHERE later.proof_id = proof_id AND later.sequence > original.sequence AND later.original_id = proof_id
                   AND NOT EXISTS (
                       SELECT 1 FROM public.costing_costeffect AS reversal WHERE reversal.original_id = later.id
                   )
               )
               OR EXISTS (
                   SELECT 1 FROM public.costing_costrequest AS later
                   WHERE later.id <> target_request AND later.scope_id = request.scope_id
                     AND later.status IN ('SUBMITTED', 'HELD') AND later.kind IN ('INVOICE', 'ALLOCATE', 'CORRECT')
                     AND later.payload->>'part_id' = proof_id::text
                     AND later.payload->>'basis_effect' = protected_basis_id::text
               )
               OR EXISTS (
                   (SELECT recorded.destination_id, -recorded.amount
                       FROM public.costing_costmovement AS recorded WHERE recorded.effect_id = original_id
                    EXCEPT
                    SELECT (movement->>'destination')::uuid, public.cst_exact_numeric(movement->>'amount', 2)
                       FROM jsonb_array_elements(body->'movements') AS movement)
                   UNION ALL
                   (SELECT (movement->>'destination')::uuid, public.cst_exact_numeric(movement->>'amount', 2)
                       FROM jsonb_array_elements(body->'movements') AS movement
                    EXCEPT
                    SELECT recorded.destination_id, -recorded.amount
                       FROM public.costing_costmovement AS recorded WHERE recorded.effect_id = original_id)
               )
            THEN
                RAISE EXCEPTION 'Reversal conflicts with protected history' USING ERRCODE = '22023';
            END IF;
        END IF;
        IF current_total + amount < 0 OR current_total + amount >= (10::numeric ^ 18) THEN
            RAISE EXCEPTION 'Proof balance would be outside capacity' USING ERRCODE = '22023';
        END IF;
    END IF;

    -- Source writers already hold the scope; both cut and write lock period
    -- references in the same order. A cut never waits for a source scope.
    PERFORM public.cst_lock_windows(target_project);
    SELECT count(*), (array_agg(id))[1] INTO window_count, origin_window
    FROM public.costing_analysiswindow
    WHERE project_id = target_project AND starts_on <= performance_date AND performance_date < ends_on;
    IF window_count <> 1 THEN
        RAISE EXCEPTION 'Performance date has no unique analysis window' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO STRICT chosen_window FROM public.costing_analysiswindow
    WHERE id = target_window AND project_id = target_project;
    IF chosen_window.closed OR EXISTS (SELECT 1 FROM public.costing_reportsnapshot WHERE window_id = target_window) THEN
        RAISE EXCEPTION 'Chosen cost analysis window is sealed' USING ERRCODE = '22023';
    END IF;
    IF request.status = 'HELD' AND origin_window = target_window THEN
        RAISE EXCEPTION 'Held request requires explicit alternate window authorization' USING ERRCODE = '22023';
    END IF;
    IF origin_window <> target_window THEN
        IF NOT (
            EXISTS (SELECT 1 FROM public.costing_analysiswindow WHERE id = origin_window AND closed)
            OR EXISTS (SELECT 1 FROM public.costing_reportsnapshot WHERE window_id = origin_window)
        ) OR NOT EXISTS (
            SELECT 1 FROM public.costing_periodauthorization AS permit
            WHERE permit.request_id = target_request AND permit.revision = expected_revision
              AND permit.window_id = target_window
        ) THEN
            RAISE EXCEPTION 'Alternate analysis window not authorized' USING ERRCODE = '22023';
        END IF;
    END IF;
    classification := CASE WHEN request.kind <> 'PROOF' THEN 'SETTLEMENT'
                           WHEN origin_window = target_window THEN 'ORIGINAL'
                           ELSE 'LATE' END;

    SELECT coalesce(sum(public.cst_exact_numeric(movement->>'amount', 2)), 0) INTO movement_total
    FROM jsonb_array_elements(body->'movements') AS movement;
    IF movement_total <> amount OR EXISTS (
        SELECT 1
        FROM jsonb_array_elements(body->'movements') AS movement
        WHERE public.cst_exact_numeric(movement->>'amount', 2) IS NULL
           OR (
                movement->>'destination' IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM public.projects_worknode AS node
                    WHERE node.id = (movement->>'destination')::uuid AND node.project_id = target_project
                      AND (
                          request.kind IN ('REVERSE', 'CORRECT', 'INVOICE')
                          OR public.cst_exact_numeric(movement->>'amount', 2) < 0
                          OR (
                              node.node_type <> 'SCOPE' AND node.status = 'ACTIVE'
                              AND NOT EXISTS (
                                  SELECT 1 FROM public.projects_worknode AS child
                                  WHERE child.parent_id = node.id
                              )
                          )
                      )
                )
           )
           OR (
                request.kind <> 'PROOF' AND public.cst_exact_numeric(movement->>'amount', 2) + coalesce((
                    SELECT sum(prior.amount)
                    FROM public.costing_costmovement AS prior
                    JOIN public.costing_costeffect AS previous ON previous.id = prior.effect_id
                    WHERE prior.destination_id IS NOT DISTINCT FROM (movement->>'destination')::uuid
                      AND (previous.id = proof_id OR previous.proof_id = proof_id)
                ), 0) < 0
           )
    ) THEN
        RAISE EXCEPTION 'Cost destinations do not reconcile' USING ERRCODE = '22023';
    END IF;

    SELECT coalesce(max(effect.sequence), 0) + 1 INTO next_sequence
    FROM public.costing_costeffect AS effect WHERE effect.scope_id = request.scope_id;
    INSERT INTO public.costing_costeffect (
        id, request_id, scope_id, window_id, original_id, proof_id, sequence, invoice_series, invoice_revision,
        coverage_start, coverage_end, quantity, amount, performance_date, approved_at,
        classification, snapshot
    ) VALUES (
        transaction_effect, target_request, request.scope_id, target_window, original_id, proof_id, next_sequence, invoice_series,
        invoice_revision, coverage_start, coverage_end, quantity, amount, performance_date,
        clock_timestamp(), classification, evidence_snapshot
    );
    INSERT INTO public.costing_costmovement (id, effect_id, destination_id, amount)
    SELECT gen_random_uuid(), transaction_effect, (movement->>'destination')::uuid,
           public.cst_exact_numeric(movement->>'amount', 2)
    FROM jsonb_array_elements(body->'movements') AS movement;
    UPDATE public.costing_costrequest SET status = 'APPROVED', reason = '' WHERE id = target_request;
    INSERT INTO public.costing_costreceipt
        (id, scope_id, actor_id, request_id, key, operation, fingerprint)
    VALUES (gen_random_uuid(), request.scope_id, actor, target_request, transport_key, 'APPROVED', payload_fingerprint);
    PERFORM public.cst_audit(target_request, request.scope_id, actor, 'APPROVED', request.revision, '');
    RETURN target_request;
END
$$;

REVOKE ALL ON FUNCTION public.cst_exact_numeric(text, integer),
    public.cst_authorize(uuid, integer, text[], text),
    public.cst_lock_project(uuid, integer, text[]),
    public.cst_lock_scope(uuid, integer, text[]),
    public.cst_lock_windows(uuid),
    public.cst_lock_request_windows(uuid, integer),
    public.cst_approval_permission(text),
    public.cst_cut_window(uuid, uuid, boolean),
    public.cst_audit(uuid, uuid, integer, text, integer, text),
    public.cst_create_scope(uuid, uuid, integer, text, text, text, numeric, boolean),
    public.cst_save_request(uuid, uuid, integer, text, integer, jsonb),
    public.cst_transition(uuid, integer, integer, text, text, uuid, text),
    public.cst_grant_period(uuid, integer, integer, uuid, text),
    public.cst_balances(uuid),
    public.cst_validate_allocation(uuid, uuid, jsonb, jsonb, numeric),
    public.cst_validate_correction(uuid, jsonb, numeric, numeric, numeric),
    public.cst_post(uuid, integer, integer, uuid, text, jsonb)
FROM PUBLIC;

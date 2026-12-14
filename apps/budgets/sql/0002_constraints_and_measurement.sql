ALTER TABLE public.budgets_budgetversion
    ADD CONSTRAINT budget_version_scoped_project
        FOREIGN KEY (scope_id, project_id) REFERENCES public.budgets_budgetscope (id, project_id),
    ADD CONSTRAINT budget_version_clone_same_scope
        FOREIGN KEY (cloned_from_version_id, scope_id) REFERENCES public.budgets_budgetversion (id, scope_id),
    ADD CONSTRAINT budget_version_basis_same_scope
        FOREIGN KEY (based_on_effective_version_id, scope_id) REFERENCES public.budgets_budgetversion (id, scope_id);

ALTER TABLE public.budgets_budgetscope
    ADD CONSTRAINT budget_original_same_scope
        FOREIGN KEY (original_version_id, id) REFERENCES public.budgets_budgetversion (id, scope_id);

ALTER TABLE public.budgets_budgetline
    ADD CONSTRAINT budget_line_version_same_project
        FOREIGN KEY (version_id, project_id) REFERENCES public.budgets_budgetversion (id, project_id),
    ADD CONSTRAINT budget_line_node_same_project
        FOREIGN KEY (work_node_id, project_id) REFERENCES public.projects_worknode (id, project_id);

ALTER TABLE public.budgets_budgetcoverage
    ADD CONSTRAINT budget_coverage_resource_same_line
        FOREIGN KEY (resource_id, line_id) REFERENCES public.budgets_budgetresource (id, line_id);

ALTER TABLE public.budgets_budgetapproval
    ADD CONSTRAINT budget_approval_same_scope
        FOREIGN KEY (version_id, scope_id) REFERENCES public.budgets_budgetversion (id, scope_id);

CREATE FUNCTION public.budget_scope_write_lock(p_project uuid, p_initial boolean)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    scope_key uuid;
BEGIN
    PERFORM set_config('lock_timeout', '2000ms', true);
    SELECT id INTO scope_key FROM public.budgets_budgetscope
    WHERE project_id = p_project FOR UPDATE;
    IF scope_key IS NULL AND p_initial THEN
        PERFORM id FROM public.projects_project WHERE id = p_project FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'BUDGET_PROJECT_NOT_FOUND';
        END IF;
        SELECT id INTO scope_key FROM public.budgets_budgetscope
        WHERE project_id = p_project FOR UPDATE;
    END IF;
    RETURN scope_key;
END;
$$;

CREATE FUNCTION public.budget_scope_read_lock(p_scope uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM id FROM public.budgets_budgetscope WHERE id = p_scope FOR SHARE;
    RETURN FOUND;
END;
$$;

CREATE FUNCTION public.budget_decimal(p_value text, p_scale integer, p_max numeric)
RETURNS numeric
LANGUAGE plpgsql IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
    parsed numeric;
BEGIN
    IF p_value IS NULL OR length(p_value) > 32 OR p_value !~ '^[0-9]+(\.[0-9]+)?$' THEN
        RAISE EXCEPTION 'BUDGET_INVALID_DECIMAL';
    END IF;
    parsed := p_value::numeric;
    IF scale(parsed) > p_scale OR parsed > p_max THEN
        RAISE EXCEPTION 'BUDGET_DECIMAL_BOUND';
    END IF;
    RETURN parsed;
END;
$$;

CREATE FUNCTION public.budget_check_unit_rule(p_quantity numeric, p_fractional jsonb,
                                              p_spec_ref text, p_registered_fractional boolean)
RETURNS void
LANGUAGE plpgsql IMMUTABLE
SET search_path = pg_catalog
AS $$
BEGIN
    IF p_fractional IS NOT NULL AND jsonb_typeof(p_fractional) <> 'boolean' THEN
        RAISE EXCEPTION 'BUDGET_UNIT_RULE_INVALID';
    END IF;
    IF p_registered_fractional IS NULL AND
        (p_fractional IS NULL OR coalesce(btrim(p_spec_ref), '') = '') THEN
        RAISE EXCEPTION 'BUDGET_UNIT_RULE_REQUIRED';
    END IF;
    IF p_quantity <> trunc(p_quantity) AND
        (p_registered_fractional IS FALSE OR coalesce(p_fractional = 'false'::jsonb, false)) THEN
        RAISE EXCEPTION 'BUDGET_UNIT_INDIVISIBLE';
    END IF;
END;
$$;

CREATE FUNCTION public.budget_check_unit(p_unit uuid, p_quantity numeric, p_fractional jsonb, p_spec_ref text)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    rule boolean;
BEGIN
    SELECT fractional INTO rule FROM public.budgets_budgetunit WHERE id = p_unit AND active FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'BUDGET_UNIT_NOT_AVAILABLE';
    END IF;
    PERFORM public.budget_check_unit_rule(p_quantity, p_fractional, p_spec_ref, rule);
END;
$$;

CREATE FUNCTION public.budget_check_dimensions(p_dimensions jsonb, p_final boolean, p_supply_required boolean)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    entry record;
    state text;
BEGIN
    IF jsonb_typeof(p_dimensions) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'BUDGET_DIMENSIONS_INVALID';
    END IF;
    FOR entry IN SELECT key, value FROM jsonb_each(p_dimensions) LOOP
        IF entry.key NOT IN ('ownership', 'funding', 'payment', 'supply') OR
            jsonb_typeof(entry.value) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'BUDGET_DIMENSIONS_INVALID';
        END IF;
        state := entry.value->>'status';
        IF state = 'KNOWN' THEN
            IF coalesce(btrim(entry.value->>'evidence_ref'), '') = '' OR NOT EXISTS (
                SELECT 1 FROM public.projects_party
                WHERE id = (entry.value->>'party_id')::uuid AND active
                FOR SHARE
            ) THEN
                RAISE EXCEPTION 'BUDGET_PARTY_EVIDENCE_REQUIRED';
            END IF;
        ELSIF state IN ('UNKNOWN', 'NOT_APPLICABLE') THEN
            IF entry.value ? 'party_id' OR
                (state = 'NOT_APPLICABLE' AND coalesce(btrim(entry.value->>'reason'), '') = '') OR
                (p_final AND state = 'UNKNOWN' AND entry.value->'material' = 'true'::jsonb) THEN
                RAISE EXCEPTION 'BUDGET_DIMENSION_INCOMPLETE';
            END IF;
        ELSE
            RAISE EXCEPTION 'BUDGET_DIMENSIONS_INVALID';
        END IF;
    END LOOP;
    IF p_supply_required AND (p_dimensions->'supply'->>'status') IS DISTINCT FROM 'KNOWN' THEN
        RAISE EXCEPTION 'BUDGET_SUPPLIER_REQUIRED';
    END IF;
END;
$$;

CREATE FUNCTION public.budget_estimate_amount(
    p_estimate jsonb, p_method text, p_final boolean,
    p_locked_unit_available boolean DEFAULT NULL, p_locked_unit_fractional boolean DEFAULT NULL
)
RETURNS numeric
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    mode text := p_estimate->>'mode';
    origin text := p_estimate->>'origin';
    base_amount numeric;
    quantity numeric;
    unit_price numeric;
    outcome numeric;
    entry record;
    state text;
    amount numeric;
    included numeric;
BEGIN
    IF jsonb_typeof(p_estimate) IS DISTINCT FROM 'object'
        OR mode IS NULL OR mode NOT IN ('DOCUMENTED_NET', 'ADJUSTED_SOURCE')
        OR origin IS NULL OR origin NOT IN ('DIRECT', 'COMPUTED')
        OR coalesce(btrim(p_estimate->>'source_ref'), '') = ''
        OR coalesce(btrim(p_estimate->>'source_scope'), '') = ''
        OR coalesce(btrim(p_estimate->>'source_date'), '') = '' THEN
        RAISE EXCEPTION 'BUDGET_ESTIMATE_EVIDENCE_REQUIRED';
    END IF;
    PERFORM (p_estimate->>'source_date')::date;
    IF p_estimate ? 'policy_version' AND p_estimate->>'policy_version' IS DISTINCT FROM 'ECM-2' THEN
        RAISE EXCEPTION 'BUDGET_MEASUREMENT_VERSION_INVALID';
    END IF;
    IF p_method = 'COMPUTED' AND origin <> 'COMPUTED' THEN
        RAISE EXCEPTION 'BUDGET_ESTIMATE_METHOD_INVALID';
    END IF;
    IF origin = 'COMPUTED' THEN
        quantity := public.budget_decimal(p_estimate->>'quantity', 4, 1000000);
        unit_price := public.budget_decimal(p_estimate->>'unit_price', 4, 1000000);
        IF p_locked_unit_available IS NULL THEN
            PERFORM public.budget_check_unit(
                (p_estimate->>'unit_id')::uuid, quantity,
                p_estimate->'resource_fractional', p_estimate->>'unit_spec_ref'
            );
        ELSIF NOT p_locked_unit_available THEN
            RAISE EXCEPTION 'BUDGET_UNIT_NOT_AVAILABLE';
        ELSE
            PERFORM public.budget_check_unit_rule(quantity, p_estimate->'resource_fractional',
                                                  p_estimate->>'unit_spec_ref', p_locked_unit_fractional);
        END IF;
        IF p_estimate->>'source_amount' IS NOT NULL THEN
            PERFORM public.budget_decimal(p_estimate->>'source_amount', 2, 99999999999999.99);
        END IF;
        base_amount := quantity * unit_price;
    ELSE
        IF p_estimate->>'quantity' IS NOT NULL OR p_estimate->>'unit_price' IS NOT NULL
            OR p_estimate->>'unit_id' IS NOT NULL THEN
            RAISE EXCEPTION 'BUDGET_DIRECT_ESTIMATE_HAS_UNIT';
        END IF;
        base_amount := public.budget_decimal(p_estimate->>'source_amount', 2, 10000000.00);
    END IF;
    IF p_estimate->>'purchase_unit_id' IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.budgets_budgetunit
        WHERE id = (p_estimate->>'purchase_unit_id')::uuid AND active
        FOR SHARE
    ) THEN
        RAISE EXCEPTION 'BUDGET_UNIT_NOT_AVAILABLE';
    END IF;
    IF p_estimate ? 'dimensions' AND p_estimate->'dimensions' <> '{}'::jsonb THEN
        PERFORM public.budget_check_dimensions(p_estimate->'dimensions', p_final, false);
    END IF;
    IF p_estimate ? 'adjustments' AND jsonb_typeof(p_estimate->'adjustments') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'BUDGET_ADJUSTMENTS_INVALID';
    END IF;

    outcome := base_amount;
    IF p_estimate ? 'adjustments' AND p_estimate->'adjustments' <> '{}'::jsonb THEN
        FOR entry IN SELECT key, value FROM jsonb_each(p_estimate->'adjustments') LOOP
            IF entry.key NOT IN ('discount', 'recoverable_tax', 'nonrecoverable_tax', 'accessories')
                OR jsonb_typeof(entry.value) IS DISTINCT FROM 'object' THEN
                RAISE EXCEPTION 'BUDGET_ADJUSTMENTS_INVALID';
            END IF;
            state := entry.value->>'status';
            IF state IN ('UNKNOWN', 'NOT_APPLICABLE') THEN
                IF entry.value ? 'amount' OR entry.value ? 'included_amount'
                    OR (p_final AND state = 'UNKNOWN' AND entry.value->'material' = 'true'::jsonb) THEN
                    RAISE EXCEPTION 'BUDGET_ADJUSTMENT_UNRESOLVED';
                END IF;
                CONTINUE;
            END IF;
            IF state IS DISTINCT FROM 'KNOWN' OR coalesce(btrim(entry.value->>'source_ref'), '') = ''
                OR (entry.key IN ('recoverable_tax', 'nonrecoverable_tax') AND
                    coalesce(btrim(entry.value->>'classification_ref'), '') = '') THEN
                RAISE EXCEPTION 'BUDGET_ADJUSTMENT_EVIDENCE_REQUIRED';
            END IF;
            amount := public.budget_decimal(entry.value->>'amount', 2, 99999999999999.99);
            included := public.budget_decimal(entry.value->>'included_amount', 2, 99999999999999.99);
            IF included > amount THEN
                RAISE EXCEPTION 'BUDGET_ADJUSTMENT_INVALID';
            END IF;
            IF entry.key = 'discount' AND entry.value->'conditional' = 'true'::jsonb THEN
                CONTINUE;
            END IF;
            IF mode = 'DOCUMENTED_NET' THEN
                -- Documented-net amounts retain adjustment evidence without adding it again.
                CONTINUE;
            END IF;
            outcome := outcome + CASE entry.key
                WHEN 'discount' THEN included - amount
                WHEN 'recoverable_tax' THEN -included
                ELSE amount - included
            END;
        END LOOP;
    END IF;
    IF outcome < 0 THEN
        RAISE EXCEPTION 'BUDGET_ESTIMATE_NEGATIVE';
    END IF;
    outcome := round(outcome, 2);
    IF outcome > 10000000.00 THEN
        RAISE EXCEPTION 'BUDGET_COMPONENT_LIMIT';
    END IF;
    IF p_estimate->>'expected_amount' IS NOT NULL AND
        public.budget_decimal(p_estimate->>'expected_amount', 2, 10000000.00) <> outcome THEN
        RAISE EXCEPTION 'BUDGET_AMOUNT_MISMATCH';
    END IF;
    RETURN outcome;
END;
$$;

CREATE FUNCTION public.budget_effective_version(p_scope uuid, p_clock timestamptz)
RETURNS uuid
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT approval.version_id
    FROM public.budgets_budgetapproval approval
    LEFT JOIN public.budgets_budgetcancellation cancellation ON cancellation.version_id = approval.version_id
    WHERE approval.scope_id = p_scope AND approval.effective_at <= p_clock
        AND (cancellation.id IS NULL OR cancellation.decision_at > p_clock)
    ORDER BY approval.effective_at DESC
    LIMIT 1
$$;

CREATE FUNCTION public.budget_cairo_start(p_day date)
RETURNS timestamptz
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT instant
    FROM (
        SELECT p_day::timestamp AT TIME ZONE 'UTC'
               - (probe AT TIME ZONE 'Africa/Cairo' - probe AT TIME ZONE 'UTC') AS instant
        FROM unnest(ARRAY[
            (p_day - 1)::timestamp AT TIME ZONE 'UTC',
            (p_day + 1)::timestamp AT TIME ZONE 'UTC'
        ]) AS probe
    ) candidates
    WHERE (instant AT TIME ZONE 'Africa/Cairo')::date = p_day
    ORDER BY instant AT TIME ZONE 'Africa/Cairo', instant
    LIMIT 1
$$;

CREATE FUNCTION public.budget_content(p_version uuid)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'id', line.id, 'work_node_id', line.work_node_id, 'cost_element_id', line.cost_element_id,
        'bucket_kind', line.bucket_kind, 'method', line.method, 'estimate', line.estimate,
        'amount', line.amount::text, 'component_key', line.component_key,
        'resources', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                'id', resource.id, 'position', resource.position, 'description', resource.description,
                'method', resource.method, 'estimate', resource.estimate, 'amount', resource.amount::text
            ) ORDER BY resource.position)
            FROM public.budgets_budgetresource resource WHERE resource.line_id = line.id
        ), '[]'::jsonb),
        'coverage', coalesce((
            SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                'component_key', coverage.component_key, 'share_key', coverage.share_key,
                'resource_position', resource.position, 'category', coverage.category,
                'contribution', coverage.contribution, 'plan_ref', coverage.plan_ref,
                'material_key', coverage.material_key, 'unit_id', coverage.unit_id,
                'required_quantity', coverage.required_quantity::text, 'quantity', coverage.quantity::text,
                'dimensions', coverage.dimensions,
                'resource_fractional', coverage.snapshot->'resource_fractional',
                'unit_spec_ref', coverage.snapshot->>'unit_spec_ref'
            )) ORDER BY coverage.component_key, coverage.share_key)
            FROM public.budgets_budgetcoverage coverage
            LEFT JOIN public.budgets_budgetresource resource ON resource.id = coverage.resource_id
            WHERE coverage.line_id = line.id
        ), '[]'::jsonb)
    ) ORDER BY line.id), '[]'::jsonb)
    FROM public.budgets_budgetline line WHERE line.version_id = p_version
$$;

CREATE FUNCTION public.budget_reference_snapshot(p_version uuid)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    WITH RECURSIVE nodes AS (
        SELECT work.id, work.parent_id, work.node_type, work.code, work.name, work.status, work.unit
        FROM public.projects_worknode work
        JOIN public.budgets_budgetline line ON line.work_node_id = work.id
        WHERE line.version_id = p_version
        UNION
        SELECT parent.id, parent.parent_id, parent.node_type, parent.code, parent.name, parent.status, parent.unit
        FROM public.projects_worknode parent JOIN nodes ON nodes.parent_id = parent.id
    ), units AS (
        SELECT unit_id AS id FROM public.budgets_budgetline WHERE version_id = p_version
        UNION SELECT purchase_unit_id FROM public.budgets_budgetline WHERE version_id = p_version
        UNION SELECT resource.unit_id FROM public.budgets_budgetresource resource
            JOIN public.budgets_budgetline line ON line.id = resource.line_id WHERE line.version_id = p_version
        UNION SELECT resource.purchase_unit_id FROM public.budgets_budgetresource resource
            JOIN public.budgets_budgetline line ON line.id = resource.line_id WHERE line.version_id = p_version
        UNION SELECT coverage.unit_id FROM public.budgets_budgetcoverage coverage
            JOIN public.budgets_budgetline line ON line.id = coverage.line_id WHERE line.version_id = p_version
    ), entities AS (
        SELECT DISTINCT element.id, element.code, element.meaning, element.description,
                        element.reference_version, element.active
        FROM public.budgets_costelement element
        JOIN public.budgets_budgetline line ON line.cost_element_id = element.id
        WHERE line.version_id = p_version
    ), party_dimensions(dimensions) AS (
        SELECT line.estimate->'dimensions'
        FROM public.budgets_budgetline line WHERE line.version_id = p_version
        UNION
        SELECT resource.estimate->'dimensions'
        FROM public.budgets_budgetresource resource JOIN public.budgets_budgetline line ON line.id = resource.line_id
        WHERE line.version_id = p_version
        UNION
        SELECT coverage.dimensions
        FROM public.budgets_budgetcoverage coverage JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        WHERE line.version_id = p_version
    ), parties AS (
        SELECT DISTINCT p.id, p.code, p.name, p.identity_kind, p.active
        FROM party_dimensions source
        CROSS JOIN LATERAL jsonb_each(source.dimensions) AS dimension
        JOIN public.projects_party p ON p.id = (dimension.value->>'party_id')::uuid
        WHERE dimension.value->>'status' = 'KNOWN'
    )
    SELECT jsonb_build_object(
        'policy_version', 'ECM-2',
        'nodes', coalesce((SELECT jsonb_object_agg(nodes.id::text, to_jsonb(nodes)) FROM nodes), '{}'::jsonb),
        'elements', coalesce((SELECT jsonb_object_agg(entities.id::text, to_jsonb(entities)) FROM entities), '{}'::jsonb),
        'parties', coalesce((SELECT jsonb_object_agg(parties.id::text, to_jsonb(parties)) FROM parties), '{}'::jsonb),
        'units', coalesce((
            SELECT jsonb_object_agg(reference.id::text, to_jsonb(reference))
            FROM units JOIN public.budgets_budgetunit reference ON reference.id = units.id
        ), '{}'::jsonb)
    )
$$;

CREATE FUNCTION public.budget_check_attachment_overlap(p_version uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF EXISTS (
        WITH estimates AS (
            SELECT line.id AS line_id, line.id AS estimate_id, false AS is_resource,
                   line.work_node_id, line.project_id, line.component_key,
                   element.code AS cost_code, line.estimate, line.amount
            FROM public.budgets_budgetline line
            JOIN public.budgets_costelement element ON element.id = line.cost_element_id
            WHERE line.version_id = p_version AND line.method = 'DIRECT'
            UNION ALL
            SELECT line.id, resource.id, true, line.work_node_id, line.project_id, line.component_key,
                   element.code, resource.estimate, resource.amount
            FROM public.budgets_budgetline line
            JOIN public.budgets_budgetresource resource ON resource.line_id = line.id
            JOIN public.budgets_costelement element ON element.id = line.cost_element_id
            WHERE line.version_id = p_version
        )
        SELECT 1 FROM estimates adjusted
        JOIN estimates independent ON independent.project_id = adjusted.project_id
           AND independent.work_node_id IS NOT DISTINCT FROM adjusted.work_node_id
           AND (independent.is_resource, independent.estimate_id) <> (adjusted.is_resource, adjusted.estimate_id)
        WHERE independent.cost_code = 'LOG' AND independent.amount > 0
          AND adjusted.estimate#>>'{adjustments,accessories,status}' = 'KNOWN'
          AND (adjusted.estimate#>>'{adjustments,accessories,amount}')::numeric > 0
          AND (
              adjusted.estimate#>>'{adjustments,accessories,source_ref}' = independent.estimate->>'source_ref'
              OR (adjusted.line_id <> independent.line_id AND adjusted.component_key <> ''
                  AND adjusted.component_key = independent.component_key)
          )
    ) THEN
        RAISE EXCEPTION 'BUDGET_ACCESSORY_COUNTED_TWICE';
    END IF;
END;
$$;

CREATE FUNCTION public.budget_validate_content(p_version uuid, p_final boolean)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    line_count bigint;
    resource_count bigint;
    total numeric;
    entry record;
BEGIN
    SELECT count(*), coalesce(sum(amount), 0) INTO line_count, total
    FROM public.budgets_budgetline WHERE version_id = p_version;
    IF line_count > 2000 OR total > 500000000.00 THEN
        RAISE EXCEPTION 'BUDGET_VERSION_LIMIT';
    END IF;
    IF p_final AND line_count = 0 THEN
        RAISE EXCEPTION 'BUDGET_EMPTY_VERSION';
    END IF;
    SELECT count(*) INTO resource_count
    FROM public.budgets_budgetline line
    JOIN public.budgets_budgetresource resource ON resource.line_id = line.id
    WHERE line.version_id = p_version;
    IF resource_count > 20000 THEN
        RAISE EXCEPTION 'BUDGET_RESOURCE_COUNT_LIMIT';
    END IF;
    IF NOT p_final THEN
        RETURN;
    END IF;

    -- Stabilize the referenced rows before snapshotting and comparing.
    PERFORM element.id FROM public.budgets_costelement element
    WHERE id IN (SELECT cost_element_id FROM public.budgets_budgetline WHERE version_id = p_version)
    ORDER BY element.id FOR SHARE;
    PERFORM work.id FROM public.projects_worknode work
    WHERE id IN (
        WITH RECURSIVE nodes(id, parent_id) AS (
            SELECT target.id, target.parent_id FROM public.projects_worknode target
            JOIN public.budgets_budgetline line ON line.work_node_id = target.id
            WHERE line.version_id = p_version
            UNION
            SELECT ancestor.id, ancestor.parent_id FROM public.projects_worknode ancestor
            JOIN nodes ON nodes.parent_id = ancestor.id
        )
        SELECT id FROM nodes
    )
    ORDER BY work.id FOR SHARE;

    IF EXISTS (
        WITH RECURSIVE children(child_id, ancestor_id) AS (
            SELECT line.work_node_id, target.parent_id
            FROM public.budgets_budgetline line
            JOIN public.projects_worknode target ON target.id = line.work_node_id
            WHERE line.version_id = p_version
            UNION
            SELECT children.child_id, ancestor.parent_id FROM children
            JOIN public.projects_worknode ancestor ON ancestor.id = children.ancestor_id
        )
        SELECT 1 FROM children
        JOIN public.budgets_budgetline descendant ON descendant.work_node_id = children.child_id
        JOIN public.budgets_budgetline ancestor ON ancestor.work_node_id = children.ancestor_id
            AND ancestor.cost_element_id = descendant.cost_element_id
        WHERE descendant.version_id = p_version AND ancestor.version_id = p_version
    ) THEN
        RAISE EXCEPTION 'BUDGET_HIERARCHY_OVERLAP';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetline line
        JOIN public.budgets_costelement element ON element.id = line.cost_element_id
        LEFT JOIN public.projects_worknode work ON work.id = line.work_node_id
        WHERE line.version_id = p_version
          AND (NOT element.active OR work.status = 'ARCHIVED' OR work.node_type = 'SCOPE')
    ) THEN
        RAISE EXCEPTION 'BUDGET_REFERENCE_NOT_AVAILABLE';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetline line
        WHERE line.version_id = p_version AND line.method = 'RESOURCE'
          AND NOT EXISTS (SELECT 1 FROM public.budgets_budgetresource WHERE line_id = line.id)
    ) THEN
        RAISE EXCEPTION 'BUDGET_RESOURCE_REQUIRED';
    END IF;
    -- A full transition may recalculate 20,000 resources against the same
    -- small set of units. Lock the distinct references in a stable order, then
    -- read the active flag and divisibility rule from the same locked rows.
    PERFORM unit.id
    FROM public.budgets_budgetunit unit
    WHERE unit.id IN (
        SELECT line.unit_id FROM public.budgets_budgetline line WHERE line.version_id = p_version
        UNION
        SELECT resource.unit_id FROM public.budgets_budgetresource resource
        JOIN public.budgets_budgetline line ON line.id = resource.line_id
        WHERE line.version_id = p_version
    )
    ORDER BY unit.id FOR SHARE;

    FOR entry IN
        SELECT entry_source.*, coalesce(unit.active, false) AS unit_available, unit.fractional
        FROM (
            SELECT line.estimate, line.amount, line.method, line.unit_id
            FROM public.budgets_budgetline line
            WHERE line.version_id = p_version AND line.method = 'DIRECT'
            UNION ALL
            SELECT resource.estimate, resource.amount, resource.method, resource.unit_id
            FROM public.budgets_budgetresource resource
            JOIN public.budgets_budgetline line ON line.id = resource.line_id
            WHERE line.version_id = p_version
        ) entry_source
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = entry_source.unit_id
    LOOP
        IF (entry.estimate->>'unit_id')::uuid IS DISTINCT FROM entry.unit_id THEN
            RAISE EXCEPTION 'BUDGET_UNIT_MISMATCH';
        END IF;
        IF public.budget_estimate_amount(
            entry.estimate, entry.method, true, entry.unit_available, entry.fractional
        ) <> entry.amount THEN
            RAISE EXCEPTION 'BUDGET_AMOUNT_MISMATCH';
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        JOIN public.budgets_costelement element ON element.id = line.cost_element_id
        WHERE line.version_id = p_version
        AND (line.bucket_kind <> 'DISTRIBUTED'
             OR (coverage.contribution = 'CONTRACTOR_INCLUDED') <> (element.code = 'SUB')
             OR (coverage.category = 'MATERIAL' AND coverage.contribution <> 'CONTRACTOR_INCLUDED'
                 AND element.code <> 'MAT')
             OR (coverage.category = 'MATERIAL' AND coverage.contribution = 'OWNER_SEPARATE'
                 AND (coverage.dimensions#>>'{ownership,status}') IS DISTINCT FROM 'KNOWN'))
    ) THEN
        RAISE EXCEPTION 'BUDGET_COVERAGE_INVALID';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        LEFT JOIN public.budgets_budgetresource resource ON resource.id = coverage.resource_id
        CROSS JOIN LATERAL jsonb_each(coverage.dimensions) AS dimension(key, value)
        WHERE line.version_id = p_version
          AND (coalesce(resource.estimate, line.estimate)->'dimensions') ? dimension.key
          AND ((coalesce(resource.estimate, line.estimate)->'dimensions'->dimension.key)
               - 'evidence_ref' - 'reason') IS DISTINCT FROM (dimension.value - 'evidence_ref' - 'reason')
    ) THEN
        RAISE EXCEPTION 'BUDGET_DIMENSION_CONFLICT';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        WHERE line.version_id = p_version
        GROUP BY line.work_node_id, coverage.component_key
        HAVING count(DISTINCT coverage.share_key) <> count(*)
            OR count(DISTINCT coverage.category) <> 1
            OR (
                min(coverage.category) = 'MATERIAL' AND
                (count(DISTINCT coverage.material_key) <> 1 OR min(coverage.material_key) = ''
                  OR count(DISTINCT coverage.unit_id) <> 1 OR count(DISTINCT coverage.required_quantity) <> 1
                  OR sum(coverage.quantity) <> min(coverage.required_quantity))
            )
    ) THEN
        RAISE EXCEPTION 'BUDGET_COVERAGE_UNBALANCED';
    END IF;
    FOR entry IN
        SELECT coverage.dimensions, coverage.unit_id
        FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        WHERE line.version_id = p_version
    LOOP
        PERFORM public.budget_check_dimensions(entry.dimensions, true, true);
        IF entry.unit_id IS NOT NULL THEN
            PERFORM id FROM public.budgets_budgetunit WHERE id = entry.unit_id AND active FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'BUDGET_UNIT_NOT_AVAILABLE';
            END IF;
        END IF;
    END LOOP;
    PERFORM public.budget_check_attachment_overlap(p_version);
END;
$$;

CREATE FUNCTION public.budget_insert_line(p_version uuid, p_project uuid, p_line jsonb, p_cloning boolean)
RETURNS uuid
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    inserted_line_id uuid := CASE WHEN p_cloning THEN gen_random_uuid()
                         ELSE coalesce((p_line->>'id')::uuid, gen_random_uuid()) END;
    node_key uuid := (p_line->>'work_node_id')::uuid;
    element_key uuid := (p_line->>'cost_element_id')::uuid;
    method text := p_line->>'method';
    bucket text := p_line->>'bucket_kind';
    estimate jsonb := p_line->'estimate';
    resources jsonb := coalesce(p_line->'resources', '[]'::jsonb);
    coverage jsonb := coalesce(p_line->'coverage', '[]'::jsonb);
    entry jsonb;
    resource_id uuid;
    resource_pos integer;
    total numeric := 0;
    amount numeric;
    required_units numeric;
    supplied_units numeric;
    unit_key uuid;
BEGIN
    IF jsonb_typeof(p_line) IS DISTINCT FROM 'object' OR jsonb_typeof(resources) IS DISTINCT FROM 'array'
        OR jsonb_typeof(coverage) IS DISTINCT FROM 'array' OR jsonb_array_length(resources) > 100
        OR (p_line ? 'component_key' AND length(p_line->>'component_key') > 120) THEN
        RAISE EXCEPTION 'BUDGET_LINE_INVALID';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.budgets_costelement WHERE id = element_key AND active FOR SHARE) THEN
        RAISE EXCEPTION 'BUDGET_REFERENCE_NOT_AVAILABLE';
    END IF;
    IF node_key IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.projects_worknode WHERE id = node_key AND project_id = p_project
          AND status = 'ACTIVE' AND node_type IN ('ITEM', 'ACTIVITY_1', 'ACTIVITY_2') FOR SHARE
    ) THEN
        RAISE EXCEPTION 'BUDGET_NODE_NOT_AVAILABLE';
    END IF;
    IF method = 'DIRECT' THEN
        IF jsonb_array_length(resources) <> 0 THEN
            RAISE EXCEPTION 'BUDGET_LINE_METHOD_INVALID';
        END IF;
        total := public.budget_estimate_amount(estimate, method, false);
    ELSIF method = 'RESOURCE' THEN
        IF estimate IS NOT NULL AND estimate <> 'null'::jsonb THEN
            RAISE EXCEPTION 'BUDGET_LINE_METHOD_INVALID';
        END IF;
        estimate := NULL;
    ELSE
        RAISE EXCEPTION 'BUDGET_LINE_METHOD_INVALID';
    END IF;
    INSERT INTO public.budgets_budgetline
        (id, version_id, project_id, work_node_id, cost_element_id, bucket_kind, method,
         amount, unit_id, purchase_unit_id, estimate, component_key, snapshot)
    VALUES
        (inserted_line_id, p_version, p_project, node_key, element_key, bucket, method,
         total, (estimate->>'unit_id')::uuid, (estimate->>'purchase_unit_id')::uuid,
         estimate, coalesce(p_line->>'component_key', ''), '{}'::jsonb);

    FOR entry IN SELECT * FROM jsonb_array_elements(resources) LOOP
        IF coalesce(btrim(entry->>'description'), '') = '' OR
            (entry->>'method') IS NULL OR (entry->>'method') NOT IN ('DIRECT', 'COMPUTED') THEN
            RAISE EXCEPTION 'BUDGET_RESOURCE_INVALID';
        END IF;
        resource_id := CASE WHEN p_cloning THEN gen_random_uuid()
                           ELSE coalesce((entry->>'id')::uuid, gen_random_uuid()) END;
        resource_pos := (entry->>'position')::integer;
        estimate := entry->'estimate';
        amount := public.budget_estimate_amount(estimate, entry->>'method', false);
        INSERT INTO public.budgets_budgetresource
            (id, line_id, position, description, method, amount, unit_id, purchase_unit_id, estimate, snapshot)
        VALUES
            (resource_id, inserted_line_id, resource_pos, entry->>'description', entry->>'method', amount,
             (estimate->>'unit_id')::uuid, (estimate->>'purchase_unit_id')::uuid, estimate, '{}'::jsonb);
        total := total + amount;
    END LOOP;
    IF total > 50000000.00 THEN
        RAISE EXCEPTION 'BUDGET_LINE_LIMIT';
    END IF;
    IF method = 'RESOURCE' THEN
        UPDATE public.budgets_budgetline SET amount = total WHERE id = inserted_line_id;
    END IF;
    IF NOT p_cloning AND p_line->>'amount' IS NOT NULL AND
        public.budget_decimal(p_line->>'amount', 2, 50000000.00) <> total THEN
        RAISE EXCEPTION 'BUDGET_AMOUNT_MISMATCH';
    END IF;

    FOR entry IN SELECT * FROM jsonb_array_elements(coverage) LOOP
        IF coalesce(btrim(entry->>'component_key'), '') = '' OR
            coalesce(btrim(entry->>'share_key'), '') = '' OR coalesce(btrim(entry->>'plan_ref'), '') = '' THEN
            RAISE EXCEPTION 'BUDGET_COVERAGE_EVIDENCE_REQUIRED';
        END IF;
        resource_id := CASE WHEN p_cloning THEN NULL ELSE (entry->>'resource_id')::uuid END;
        IF entry->>'resource_position' IS NOT NULL THEN
            SELECT resource.id INTO STRICT resource_id FROM public.budgets_budgetresource AS resource
                WHERE resource.line_id = inserted_line_id
                  AND resource.position = (entry->>'resource_position')::integer
                  AND (resource_id IS NULL OR resource.id = resource_id);
        END IF;
        IF ((method = 'RESOURCE') <> (resource_id IS NOT NULL)) THEN
            RAISE EXCEPTION 'BUDGET_COVERAGE_COMPONENT_REQUIRED';
        END IF;
        unit_key := (entry->>'unit_id')::uuid;
        required_units := NULL;
        supplied_units := NULL;
        IF entry->>'category' = 'MATERIAL' THEN
            required_units := public.budget_decimal(entry->>'required_quantity', 4, 1000000.0000);
            supplied_units := public.budget_decimal(entry->>'quantity', 4, 1000000.0000);
            PERFORM public.budget_check_unit(unit_key, required_units,
                entry->'resource_fractional', entry->>'unit_spec_ref');
            PERFORM public.budget_check_unit(unit_key, supplied_units,
                entry->'resource_fractional', entry->>'unit_spec_ref');
        END IF;
        PERFORM public.budget_check_dimensions(coalesce(entry->'dimensions', '{}'::jsonb), false, false);
        INSERT INTO public.budgets_budgetcoverage
            (id, line_id, resource_id, component_key, share_key, category, contribution, plan_ref, material_key,
             unit_id, required_quantity, quantity, dimensions, snapshot)
        VALUES
            (gen_random_uuid(), inserted_line_id, resource_id, entry->>'component_key', entry->>'share_key',
             entry->>'category', entry->>'contribution', entry->>'plan_ref',
             coalesce(entry->>'material_key', ''), unit_key, required_units, supplied_units,
             coalesce(entry->'dimensions', '{}'::jsonb),
             jsonb_strip_nulls(jsonb_build_object('resource_fractional', entry->'resource_fractional',
                                                'unit_spec_ref', entry->'unit_spec_ref')));
    END LOOP;
    RETURN inserted_line_id;
END;
$$;

CREATE FUNCTION public.budget_delete_draft_lines(p_version uuid, p_line uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    DELETE FROM public.budgets_budgetcoverage coverage
    USING public.budgets_budgetline line
    WHERE coverage.line_id = line.id AND line.version_id = p_version AND (p_line IS NULL OR line.id = p_line);
    DELETE FROM public.budgets_budgetresource resource
    USING public.budgets_budgetline line
    WHERE resource.line_id = line.id AND line.version_id = p_version AND (p_line IS NULL OR line.id = p_line);
    DELETE FROM public.budgets_budgetline line
    WHERE line.version_id = p_version AND (p_line IS NULL OR line.id = p_line);
END;
$$;

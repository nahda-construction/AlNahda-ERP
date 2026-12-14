CREATE OR REPLACE FUNCTION public.budget_validate_content(p_version uuid, p_final boolean)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    line_count bigint;
    resource_count bigint;
    total numeric;
    entry record;
    line_ids uuid[];
    estimate_key text;
    last_key text;
    last_method text;
    last_available boolean;
    last_fractional boolean;
    calculated numeric;
BEGIN
    SELECT count(*), coalesce(sum(amount), 0), coalesce(array_agg(id), ARRAY[]::uuid[])
    INTO line_count, total, line_ids
    FROM public.budgets_budgetline WHERE version_id = p_version;
    IF line_count > 2000 OR total > 500000000.00 THEN
        RAISE EXCEPTION 'BUDGET_VERSION_LIMIT';
    END IF;
    IF p_final AND line_count = 0 THEN
        RAISE EXCEPTION 'BUDGET_EMPTY_VERSION';
    END IF;
    SELECT count(*) INTO resource_count
    FROM public.budgets_budgetresource resource
    WHERE resource.line_id = ANY (line_ids);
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
        -- Carry the descendant's cost element up the tree. Intersection
        -- avoids repeatedly scanning the same version for each ancestor.
        -- Exclude NULL nodes explicitly (shared and contingency buckets).
        WITH RECURSIVE scoped AS MATERIALIZED (
            SELECT work_node_id, cost_element_id
            FROM public.budgets_budgetline
            WHERE version_id = p_version AND work_node_id IS NOT NULL
        ), ancestors(node_id, element_id) AS (
            SELECT target.parent_id, line.cost_element_id
            FROM scoped line
            JOIN public.projects_worknode target ON target.id = line.work_node_id
            UNION
            SELECT ancestor.parent_id, ancestors.element_id
            FROM ancestors
            JOIN public.projects_worknode ancestor ON ancestor.id = ancestors.node_id
        )
        SELECT node_id, element_id FROM ancestors
        INTERSECT
        SELECT work_node_id, cost_element_id FROM scoped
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
        WHERE resource.line_id = ANY (line_ids)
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
            WHERE resource.line_id = ANY (line_ids)
        ) entry_source
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = entry_source.unit_id
    LOOP
        IF (entry.estimate->>'unit_id')::uuid IS DISTINCT FROM entry.unit_id THEN
            RAISE EXCEPTION 'BUDGET_UNIT_MISMATCH';
        END IF;
        -- Reuse only the preceding successful, lookup-free calculation in
        -- this call. The top-level source_ref is checked for presence here
        -- exactly as in budget_estimate_amount. Overlap and digest still see
        -- the original reference. Text equality preserves numeric scale.
        estimate_key := NULL;
        IF jsonb_typeof(entry.estimate) = 'object'
           AND entry.estimate->>'mode' = 'DOCUMENTED_NET'
           AND NOT (entry.estimate ?| ARRAY['purchase_unit_id', 'dimensions', 'adjustments'])
           AND coalesce(btrim(entry.estimate->>'source_ref'), '') <> '' THEN
            estimate_key := (entry.estimate - 'source_ref')::text;
        END IF;
        IF estimate_key IS NULL OR last_key IS DISTINCT FROM estimate_key COLLATE "C"
           OR last_method IS DISTINCT FROM entry.method COLLATE "C"
           OR last_available IS DISTINCT FROM entry.unit_available
           OR last_fractional IS DISTINCT FROM entry.fractional THEN
            calculated := public.budget_estimate_amount(
                entry.estimate, entry.method, true, entry.unit_available, entry.fractional
            );
            last_key := estimate_key;
            last_method := entry.method;
            last_available := entry.unit_available;
            last_fractional := entry.fractional;
        END IF;
        IF calculated <> entry.amount THEN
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
        WITH scoped AS MATERIALIZED (
            SELECT id, work_node_id FROM public.budgets_budgetline WHERE version_id = p_version
        )
        SELECT 1 FROM public.budgets_budgetcoverage coverage
        JOIN scoped line ON line.id = coverage.line_id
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

CREATE OR REPLACE FUNCTION public.budget_content_digest(p_version uuid, p_references jsonb, p_basis uuid, p_revision integer)
RETURNS text
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    -- Preserve the existing PostgreSQL JSONB text, including its key order,
    -- escaping and separators. The envelope puts the UUID (or null) before
    -- content, so the first content marker always identifies our placeholder.
    -- Serializing one line at a time avoids materializing the whole JSONB tree.
    WITH canonical AS (
        SELECT jsonb_build_object('basis', p_basis, 'content', null,
                                  'revision', p_revision, 'references', p_references)::text AS envelope
    ), split AS (
        SELECT envelope, strpos(envelope, '"content": null') + length('"content": ') AS offset
        FROM canonical
    )
    SELECT encode(sha256(convert_to(
        left(split.envelope, split.offset - 1) || '[' ||
        -- PostgreSQL JSONB orders these fixed keys by byte length then
        -- byte value. Keep native escaping, nulls and numeric text. Avoid
        -- rebuilding the entire resource tree as JSONB just to stringify it.
        coalesce((SELECT string_agg(format(
            '{"id": %s, "amount": %s, "method": %s, "coverage": %s, "estimate": %s, "resources": [%s], "bucket_kind": %s, "work_node_id": %s, "component_key": %s, "cost_element_id": %s}',
            to_jsonb(line.id), to_jsonb(line.amount::text), to_jsonb(line.method),
            coalesce((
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
            ), '[]'::jsonb),
            coalesce(line.estimate, 'null'::jsonb),
            (SELECT string_agg(format(
                '{"id": %s, "amount": %s, "method": %s, "estimate": %s, "position": %s, "description": %s}',
                to_jsonb(r.id), to_jsonb(r.amount::text), to_jsonb(r.method),
                r.estimate, r.position, to_jsonb(r.description)
            ), ', ' ORDER BY r.position)
            FROM public.budgets_budgetresource r WHERE r.line_id = line.id),
            to_jsonb(line.bucket_kind), coalesce(to_jsonb(line.work_node_id), 'null'::jsonb),
            to_jsonb(line.component_key), to_jsonb(line.cost_element_id)
        ), ', ' ORDER BY line.id)
        FROM public.budgets_budgetline line WHERE line.version_id = p_version), '') ||
        ']' || substr(split.envelope, split.offset + 4),
        'UTF8')), 'hex')
    FROM split
$$;

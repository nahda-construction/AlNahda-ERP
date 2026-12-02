CREATE OR REPLACE FUNCTION public.budget_clone_content(p_source uuid, p_target uuid, p_project uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    entry record;
    source_line_ids uuid[];
BEGIN
    SELECT ARRAY(SELECT line.id FROM public.budgets_budgetline line WHERE line.version_id = p_source)
    INTO source_line_ids;
    -- The scope lock stabilizes the source. Lock each mutable reference once
    -- before applying the ordinary live checks to the copied draft.
    PERFORM element.id FROM public.budgets_costelement element
    WHERE element.id IN (
        SELECT line.cost_element_id FROM public.budgets_budgetline line WHERE line.version_id = p_source
    )
    ORDER BY element.id FOR SHARE;
    PERFORM node.id FROM public.projects_worknode node
    WHERE node.id IN (
        SELECT line.work_node_id FROM public.budgets_budgetline line WHERE line.version_id = p_source
    )
    ORDER BY node.id FOR SHARE;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetline line
        JOIN public.budgets_costelement element ON element.id = line.cost_element_id
        WHERE line.version_id = p_source AND NOT element.active
    ) THEN
        RAISE EXCEPTION 'BUDGET_REFERENCE_NOT_AVAILABLE';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.budgets_budgetline line
        JOIN public.projects_worknode node ON node.id = line.work_node_id
        WHERE line.version_id = p_source
          AND (node.project_id <> p_project OR node.status <> 'ACTIVE' OR node.node_type = 'SCOPE')
    ) THEN
        RAISE EXCEPTION 'BUDGET_NODE_NOT_AVAILABLE';
    END IF;

    PERFORM unit.id FROM public.budgets_budgetunit unit
    WHERE unit.id IN (
        SELECT line.unit_id FROM public.budgets_budgetline line WHERE line.version_id = p_source
        UNION
        SELECT resource.unit_id FROM public.budgets_budgetresource resource
        WHERE resource.line_id = ANY (source_line_ids)
        UNION
        SELECT coverage.unit_id FROM public.budgets_budgetcoverage coverage
        WHERE coverage.line_id = ANY (source_line_ids)
    )
    ORDER BY unit.id FOR SHARE;

    FOR entry IN
        SELECT coverage.*, unit.active, unit.fractional
        FROM public.budgets_budgetcoverage coverage
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = coverage.unit_id
        WHERE coverage.line_id = ANY (source_line_ids)
    LOOP
        IF entry.category = 'MATERIAL' THEN
            IF entry.active IS DISTINCT FROM true THEN
                RAISE EXCEPTION 'BUDGET_UNIT_NOT_AVAILABLE';
            END IF;
            PERFORM public.budget_check_unit_rule(entry.required_quantity, entry.snapshot->'resource_fractional',
                                                  entry.snapshot->>'unit_spec_ref', entry.fractional);
            PERFORM public.budget_check_unit_rule(entry.quantity, entry.snapshot->'resource_fractional',
                                                  entry.snapshot->>'unit_spec_ref', entry.fractional);
        END IF;
        PERFORM public.budget_check_dimensions(jsonb_strip_nulls(entry.dimensions), false, false);
    END LOOP;

    -- Generate each target UUID once and use the mapped resources for the totals
    -- and coverage links. RETURNING connects each child to its new parent.
    WITH source_lines AS MATERIALIZED (
        SELECT line.id, line.work_node_id, line.cost_element_id, line.bucket_kind, line.method,
               line.unit_id, line.purchase_unit_id, line.estimate, line.component_key,
               gen_random_uuid() AS target_id
        FROM public.budgets_budgetline line WHERE line.version_id = p_source
    ), resources AS MATERIALIZED (
        SELECT resource.id, resource.line_id, resource.position, resource.description, resource.method,
            resource.unit_id, resource.purchase_unit_id, resource.estimate,
            line.target_id AS target_line, gen_random_uuid() AS target_id,
            public.budget_estimate_amount(resource.estimate, resource.method, false,
                                           coalesce(unit.active, false), unit.fractional) AS calculated
        FROM source_lines line
        JOIN public.budgets_budgetresource resource ON resource.line_id = line.id
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = resource.unit_id
        -- Bound access to the source's resource pages even as historical versions grow.
        WHERE resource.line_id = ANY (source_line_ids)
    ), totals AS (
        SELECT target_line, sum(calculated) AS amount FROM resources GROUP BY target_line
    ), new_lines AS (
        INSERT INTO public.budgets_budgetline
            (id, version_id, project_id, work_node_id, cost_element_id, bucket_kind, method,
             amount, unit_id, purchase_unit_id, estimate, component_key, snapshot)
        SELECT line.target_id, p_target, p_project, line.work_node_id, line.cost_element_id, line.bucket_kind,
               line.method, CASE WHEN line.method = 'DIRECT' THEN
                   public.budget_estimate_amount(line.estimate, line.method, false,
                                                 coalesce(unit.active, false), unit.fractional)
                   ELSE coalesce(totals.amount, 0) END,
               line.unit_id, line.purchase_unit_id, line.estimate, line.component_key, '{}'::jsonb
        FROM source_lines line
        LEFT JOIN totals ON totals.target_line = line.target_id
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = line.unit_id
        ORDER BY line.target_id
        RETURNING id
    ), new_resources AS (
        INSERT INTO public.budgets_budgetresource
            (id, line_id, position, description, method, amount, unit_id, purchase_unit_id, estimate, snapshot)
        SELECT resource.target_id, resource.target_line, resource.position, resource.description, resource.method,
               resource.calculated, resource.unit_id, resource.purchase_unit_id, resource.estimate, '{}'::jsonb
        FROM resources resource JOIN new_lines ON new_lines.id = resource.target_line
        -- Visit UUID index pages in key order during a full clone.
        ORDER BY resource.target_id
        RETURNING id
    )
    INSERT INTO public.budgets_budgetcoverage
        (id, line_id, resource_id, component_key, share_key, category, contribution, plan_ref, material_key,
         unit_id, required_quantity, quantity, dimensions, snapshot)
    SELECT gen_random_uuid(), new_lines.id, new_resources.id, coverage.component_key, coverage.share_key,
           coverage.category, coverage.contribution, coverage.plan_ref, coverage.material_key, coverage.unit_id,
           coverage.required_quantity, coverage.quantity, jsonb_strip_nulls(coverage.dimensions),
           jsonb_strip_nulls(jsonb_build_object('resource_fractional', coverage.snapshot->'resource_fractional',
                                               'unit_spec_ref', coverage.snapshot->>'unit_spec_ref'))
    FROM source_lines line
    JOIN new_lines ON new_lines.id = line.target_id
    JOIN public.budgets_budgetcoverage coverage ON coverage.line_id = line.id
    LEFT JOIN resources resource ON resource.id = coverage.resource_id AND resource.line_id = line.id
    LEFT JOIN new_resources ON new_resources.id = resource.target_id
    WHERE coverage.line_id = ANY (source_line_ids);
END;
$$;

CREATE OR REPLACE FUNCTION public.budget_reference_snapshot(p_version uuid)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    WITH RECURSIVE lines AS MATERIALIZED (
        SELECT id, work_node_id, cost_element_id, unit_id, purchase_unit_id, estimate->'dimensions' AS dimensions
        FROM public.budgets_budgetline WHERE version_id = p_version
    ), resources AS MATERIALIZED (
        SELECT resource.unit_id, resource.purchase_unit_id, resource.estimate->'dimensions' AS dimensions
        FROM public.budgets_budgetresource resource
        WHERE resource.line_id = ANY (ARRAY(SELECT id FROM lines))
    ), shares AS MATERIALIZED (
        SELECT coverage.unit_id, coverage.dimensions
        FROM public.budgets_budgetcoverage coverage
        WHERE coverage.line_id = ANY (ARRAY(SELECT id FROM lines))
    ), nodes AS (
        SELECT work.id, work.parent_id, work.node_type, work.code, work.name, work.status, work.unit
        FROM public.projects_worknode work
        JOIN lines line ON line.work_node_id = work.id
        UNION
        SELECT parent.id, parent.parent_id, parent.node_type, parent.code, parent.name, parent.status, parent.unit
        FROM public.projects_worknode parent JOIN nodes ON nodes.parent_id = parent.id
    ), units AS (
        SELECT unit_id AS id FROM lines
        UNION SELECT purchase_unit_id FROM lines
        UNION SELECT unit_id FROM resources
        UNION SELECT purchase_unit_id FROM resources
        UNION SELECT unit_id FROM shares
    ), entities AS (
        SELECT DISTINCT element.id, element.code, element.meaning, element.description,
                        element.reference_version, element.active
        FROM public.budgets_costelement element
        JOIN lines line ON line.cost_element_id = element.id
    ), party_dimensions(dimensions) AS (
        SELECT dimensions FROM lines
        UNION
        SELECT dimensions FROM resources
        UNION
        SELECT dimensions FROM shares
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

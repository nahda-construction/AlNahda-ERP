CREATE FUNCTION public.budget_clone_content(p_source uuid, p_target uuid, p_project uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    entry record;
BEGIN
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
        JOIN public.budgets_budgetline line ON line.id = resource.line_id WHERE line.version_id = p_source
        UNION
        SELECT coverage.unit_id FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id WHERE line.version_id = p_source
    )
    ORDER BY unit.id FOR SHARE;

    FOR entry IN
        SELECT coverage.*, unit.active, unit.fractional
        FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = coverage.unit_id
        WHERE line.version_id = p_source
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
        SELECT line.*, gen_random_uuid() AS target_id
        FROM public.budgets_budgetline line WHERE line.version_id = p_source
    ), resources AS MATERIALIZED (
        SELECT resource.*, line.target_id AS target_line, gen_random_uuid() AS target_id,
            public.budget_estimate_amount(resource.estimate, resource.method, false,
                                           coalesce(unit.active, false), unit.fractional) AS calculated
        FROM source_lines line
        JOIN public.budgets_budgetresource resource ON resource.line_id = line.id
        LEFT JOIN public.budgets_budgetunit unit ON unit.id = resource.unit_id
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
        RETURNING id
    ), new_resources AS (
        INSERT INTO public.budgets_budgetresource
            (id, line_id, position, description, method, amount, unit_id, purchase_unit_id, estimate, snapshot)
        SELECT resource.target_id, resource.target_line, resource.position, resource.description, resource.method,
               resource.calculated, resource.unit_id, resource.purchase_unit_id, resource.estimate, '{}'::jsonb
        FROM resources resource JOIN new_lines ON new_lines.id = resource.target_line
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
    LEFT JOIN new_resources ON new_resources.id = resource.target_id;
END;
$$;

REVOKE ALL ON FUNCTION public.budget_clone_content(uuid, uuid, uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.budget_check_attachment_overlap(p_version uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    -- No positive logistics entry means there is no independent charge to compare.
    IF NOT EXISTS (
        SELECT 1 FROM public.budgets_budgetline line
        JOIN public.budgets_costelement element ON element.id = line.cost_element_id
        WHERE line.version_id = p_version AND element.code = 'LOG'
          AND (line.method = 'DIRECT' AND line.amount > 0 OR EXISTS (
              SELECT 1 FROM public.budgets_budgetresource resource
              WHERE resource.line_id = line.id AND resource.amount > 0
          ))
    ) THEN
        RETURN;
    END IF;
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

CREATE OR REPLACE FUNCTION public.budget_reference_snapshot(p_version uuid)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    WITH RECURSIVE lines AS MATERIALIZED (
        SELECT work_node_id, cost_element_id, unit_id, purchase_unit_id, estimate->'dimensions' AS dimensions
        FROM public.budgets_budgetline WHERE version_id = p_version
    ), resources AS MATERIALIZED (
        SELECT resource.unit_id, resource.purchase_unit_id, resource.estimate->'dimensions' AS dimensions
        FROM public.budgets_budgetresource resource
        JOIN public.budgets_budgetline line ON line.id = resource.line_id WHERE line.version_id = p_version
    ), shares AS MATERIALIZED (
        SELECT coverage.unit_id, coverage.dimensions
        FROM public.budgets_budgetcoverage coverage
        JOIN public.budgets_budgetline line ON line.id = coverage.line_id WHERE line.version_id = p_version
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

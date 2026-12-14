CREATE FUNCTION public.budget_content_rows(p_version uuid)
RETURNS TABLE(line_id uuid, payload jsonb)
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT line.id, jsonb_build_object(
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
    )
    FROM public.budgets_budgetline line WHERE line.version_id = p_version
$$;

CREATE OR REPLACE FUNCTION public.budget_content(p_version uuid)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT coalesce(jsonb_agg(row.payload ORDER BY row.line_id), '[]'::jsonb)
    FROM public.budget_content_rows(p_version) row
$$;

CREATE FUNCTION public.budget_content_digest(p_version uuid, p_references jsonb, p_basis uuid, p_revision integer)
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
        coalesce((SELECT string_agg(row.payload::text, ', ' ORDER BY row.line_id)
                  FROM public.budget_content_rows(p_version) row), '') ||
        ']' || substr(split.envelope, split.offset + 4),
        'UTF8')), 'hex')
    FROM split
$$;

REVOKE ALL ON FUNCTION public.budget_content_rows(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.budget_content_digest(uuid, jsonb, uuid, integer) FROM PUBLIC;

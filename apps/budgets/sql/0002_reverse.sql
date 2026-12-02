DO $rollback_guard$
BEGIN
    IF EXISTS (SELECT 1 FROM public.budgets_budgetscope)
       OR EXISTS (SELECT 1 FROM public.budgets_budgetauditevent) THEN
        RAISE EXCEPTION 'Budget history exists. Disable writes and use a forward correction or verified restoration.';
    END IF;
END;
$rollback_guard$;
DELETE FROM public.budgets_budgetunit WHERE id = md5('erp:budget-unit:v1:' || code)::uuid;
DELETE FROM public.budgets_costelement WHERE id = md5('erp:cost-element:v1:' || code)::uuid;

DROP FUNCTION public.budget_reference_write(bigint, text, jsonb);
DROP FUNCTION public.budget_write(uuid, bigint, text, text, text, jsonb);
DROP FUNCTION public.budget_delete_draft_lines(uuid, uuid);
DROP FUNCTION public.budget_insert_line(uuid, uuid, jsonb, boolean);
DROP FUNCTION public.budget_validate_content(uuid, boolean);
DROP FUNCTION public.budget_check_attachment_overlap(uuid);
DROP FUNCTION public.budget_reference_snapshot(uuid);
DROP FUNCTION public.budget_content(uuid);
DROP FUNCTION public.budget_cairo_start(date);
DROP FUNCTION public.budget_effective_version(uuid, timestamptz);
DROP FUNCTION public.budget_estimate_amount(jsonb, text, boolean, boolean, boolean);
DROP FUNCTION public.budget_check_dimensions(jsonb, boolean, boolean);
DROP FUNCTION public.budget_check_unit(uuid, numeric, jsonb, text);
DROP FUNCTION public.budget_check_unit_rule(numeric, jsonb, text, boolean);
DROP FUNCTION public.budget_decimal(text, integer, numeric);
DROP FUNCTION public.budget_scope_read_lock(uuid);
DROP FUNCTION public.budget_scope_write_lock(uuid, boolean);

ALTER TABLE public.budgets_budgetapproval DROP CONSTRAINT budget_approval_same_scope;
ALTER TABLE public.budgets_budgetcoverage DROP CONSTRAINT budget_coverage_resource_same_line;
ALTER TABLE public.budgets_budgetline DROP CONSTRAINT budget_line_node_same_project, DROP CONSTRAINT budget_line_version_same_project;
ALTER TABLE public.budgets_budgetscope DROP CONSTRAINT budget_original_same_scope;
ALTER TABLE public.budgets_budgetversion DROP CONSTRAINT budget_version_basis_same_scope,
    DROP CONSTRAINT budget_version_clone_same_scope, DROP CONSTRAINT budget_version_scoped_project;

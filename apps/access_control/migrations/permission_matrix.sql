CREATE FUNCTION public.perm_matrix_codes()
RETURNS TABLE (code text, editable boolean)
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $$
    VALUES ('acc_view', true), ('acc_prepare', true), ('acc_review', true),
           ('acc_post', false), ('acc_company', false), ('perm_matrix_manage', false)
$$;

CREATE FUNCTION public.perm_matrix_employee(account_id integer)
RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.auth_user AS employee
        JOIN public.auth_user_groups AS membership ON membership.user_id = employee.id
        JOIN public.auth_group AS team ON team.id = membership.group_id
        WHERE employee.id = account_id AND employee.is_active AND team.name = 'ERP_EMPLOYEE'
    )
$$;

CREATE FUNCTION public.perm_matrix_snapshot(account_id integer)
RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT jsonb_build_object(
        'account', jsonb_build_array(employee.id, employee.username, employee.is_active, employee.xmin::text),
        'employee', public.perm_matrix_employee(account_id),
        'company_available', EXISTS (
            SELECT 1 FROM public.projects_party AS company
            WHERE company.identity_kind = 'COMPANY' AND company.active
        ),
        'company_version', (
            SELECT jsonb_build_array(company.id, company.xmin::text)
            FROM public.projects_party AS company WHERE company.identity_kind = 'COMPANY'
        ),
        'assignments', coalesce((
            SELECT jsonb_agg(to_jsonb(membership) || jsonb_build_object(
                                'project_status', project.status, 'project_version', project.xmin::text
                             )
                             ORDER BY membership.id)
            FROM public.access_control_projectaccess AS membership
            JOIN public.projects_project AS project ON project.id = membership.project_id
            WHERE membership.user_id = account_id
        ), '[]'::jsonb),
        'permissions', (
            SELECT jsonb_object_agg(matrix_code.code, jsonb_build_object(
                'direct', direct.id, 'groups', coalesce((
                    SELECT jsonb_agg(
                        jsonb_build_object('name', team.name, 'grant', inherited.id, 'membership', member.id)
                        ORDER BY team.name, team.id
                    )
                    FROM public.auth_group_permissions AS inherited
                    JOIN public.auth_group AS team ON team.id = inherited.group_id
                    JOIN public.auth_user_groups AS member ON member.group_id = team.id
                    WHERE member.user_id = account_id AND inherited.permission_id = permission.id
                ), '[]'::jsonb)
            ))
            FROM public.perm_matrix_codes() AS matrix_code
            LEFT JOIN (
                SELECT perm.id, perm.codename FROM public.auth_permission AS perm
                JOIN public.django_content_type AS content ON content.id = perm.content_type_id
                WHERE content.app_label = 'access_control' AND content.model = 'projectaccess'
            ) AS permission ON permission.codename = matrix_code.code
            LEFT JOIN public.auth_user_user_permissions AS direct
              ON direct.permission_id = permission.id AND direct.user_id = account_id
        )
    )
    FROM public.auth_user AS employee WHERE employee.id = account_id
$$;

CREATE FUNCTION public.perm_matrix_scope(account_id integer, manager_only boolean)
RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT jsonb_build_object(
        'company', public.perm_matrix_employee(account_id)
          AND (NOT manager_only OR (source->>'company_available')::boolean)
          AND (source->'permissions'->'acc_company'->>'direct' IS NOT NULL
               OR jsonb_array_length(source->'permissions'->'acc_company'->'groups') > 0),
        'projects', coalesce((
            SELECT jsonb_agg(DISTINCT membership.project_id ORDER BY membership.project_id)
            FROM public.access_control_projectaccess AS membership
            JOIN public.projects_project AS project ON project.id = membership.project_id
            WHERE membership.user_id = account_id AND membership.active
              AND (NOT manager_only OR (membership.role = 'MANAGER' AND project.status = 'ACTIVE'))
        ), '[]'::jsonb)
    )
    FROM (SELECT public.perm_matrix_snapshot(account_id) AS source) AS state
$$;

CREATE FUNCTION public.perm_matrix_manager(actor_id integer)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    source jsonb := public.perm_matrix_snapshot(actor_id);
    scope jsonb := public.perm_matrix_scope(actor_id, true);
BEGIN
    IF NOT coalesce(public.perm_matrix_employee(actor_id), false)
       OR NOT (source->'permissions'->'perm_matrix_manage'->>'direct' IS NOT NULL
               OR jsonb_array_length(source->'permissions'->'perm_matrix_manage'->'groups') > 0)
       OR NOT ((scope->>'company')::boolean OR jsonb_array_length(scope->'projects') > 0) THEN
        RAISE EXCEPTION 'Matrix management is not authorized' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE FUNCTION public.perm_matrix_cover(actor_id integer, subject_id integer)
RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT actor_id <> subject_id AND public.perm_matrix_employee(subject_id)
        AND (jsonb_array_length(subject_scope->'projects') > 0 OR (subject_scope->>'company')::boolean)
        AND (actor_scope->'projects') @> (subject_scope->'projects')
        AND (NOT (subject_scope->>'company')::boolean OR (actor_scope->>'company')::boolean)
    FROM (
        SELECT public.perm_matrix_scope(actor_id, true) AS actor_scope,
               public.perm_matrix_scope(subject_id, false) AS subject_scope
    ) AS scopes
$$;

CREATE FUNCTION public.perm_matrix_effect(account_id integer, action_code text, scope_ref text, force_view boolean)
RETURNS boolean
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    current_state jsonb := public.perm_matrix_snapshot(account_id);
    action_source jsonb := current_state->'permissions'->action_code;
    view_source jsonb := current_state->'permissions'->'acc_view';
    company_source jsonb := current_state->'permissions'->'acc_company';
BEGIN
    IF current_state IS NULL OR NOT public.perm_matrix_employee(account_id)
        OR (action_code <> 'perm_matrix_manage' AND NOT (current_state->>'company_available')::boolean)
        OR NOT (action_source->>'direct' IS NOT NULL OR jsonb_array_length(action_source->'groups') > 0) THEN
        RETURN false;
    END IF;
    IF action_code IN ('acc_prepare', 'acc_review', 'acc_post')
        AND NOT coalesce(force_view, view_source->>'direct' IS NOT NULL OR jsonb_array_length(view_source->'groups') > 0) THEN
        RETURN false;
    END IF;
    IF scope_ref = 'company' THEN
        RETURN (current_state->>'company_available')::boolean
           AND (company_source->>'direct' IS NOT NULL OR jsonb_array_length(company_source->'groups') > 0);
    END IF;
    RETURN action_code <> 'acc_company' AND EXISTS (
        SELECT 1 FROM public.access_control_projectaccess AS membership
        JOIN public.projects_project AS project ON project.id = membership.project_id
        WHERE membership.user_id = account_id AND membership.project_id = scope_ref::uuid AND membership.active
          AND (action_code = 'acc_view' OR project.status = 'ACTIVE')
          AND CASE action_code
                WHEN 'acc_prepare' THEN membership.role = 'OPERATOR'
                WHEN 'acc_review' THEN membership.role = 'MANAGER'
                WHEN 'acc_post' THEN membership.role = 'MANAGER'
                WHEN 'perm_matrix_manage' THEN membership.role = 'MANAGER'
                ELSE true
              END
    );
END
$$;

CREATE FUNCTION public.perm_matrix_row(actor_id integer, subject_id integer, action_code text, direct_override boolean)
RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    data jsonb := public.perm_matrix_snapshot(subject_id);
    sources jsonb := data->'permissions'->action_code;
    view_sources jsonb := data->'permissions'->'acc_view';
    actor_scope jsonb := public.perm_matrix_scope(actor_id, true);
    subject_scope jsonb := public.perm_matrix_scope(subject_id, false);
    direct_flag boolean := coalesce(direct_override, sources->>'direct' IS NOT NULL);
    source_flag boolean := direct_flag OR jsonb_array_length(sources->'groups') > 0;
    view_flag boolean := view_sources->>'direct' IS NOT NULL OR jsonb_array_length(view_sources->'groups') > 0;
    shown_projects jsonb := '[]'::jsonb;
    company_flag boolean := false;
BEGIN
    IF source_flag AND (action_code = 'perm_matrix_manage' OR (data->>'company_available')::boolean)
        AND (action_code NOT IN ('acc_prepare', 'acc_review', 'acc_post') OR view_flag) THEN
        company_flag := (actor_scope->>'company')::boolean AND (subject_scope->>'company')::boolean
                        AND (data->>'company_available')::boolean;
        IF action_code <> 'acc_company' THEN
            SELECT coalesce(jsonb_agg(eligible.code ORDER BY eligible.code), '[]'::jsonb) INTO shown_projects
            FROM (
                SELECT DISTINCT project.code
                FROM public.access_control_projectaccess AS membership
                JOIN public.projects_project AS project ON project.id = membership.project_id
                WHERE membership.user_id = subject_id AND membership.active
                  AND (actor_scope->'projects') ? project.id::text
                  AND (action_code = 'acc_view' OR project.status = 'ACTIVE')
                  AND CASE action_code
                        WHEN 'acc_prepare' THEN membership.role = 'OPERATOR'
                        WHEN 'acc_review' THEN membership.role = 'MANAGER'
                        WHEN 'acc_post' THEN membership.role = 'MANAGER'
                        WHEN 'perm_matrix_manage' THEN membership.role = 'MANAGER'
                        ELSE true
                      END
            ) AS eligible;
        END IF;
    END IF;
    RETURN jsonb_build_object(
        'username', data->'account'->>1, 'subject_id', subject_id, 'action', action_code,
        'direct', direct_flag, 'groups', coalesce((
            SELECT jsonb_agg(entry->>'name' ORDER BY entry->>'name')
            FROM jsonb_array_elements(sources->'groups') AS entry
        ), '[]'::jsonb),
        'company', company_flag, 'projects', shown_projects,
        'effective', company_flag OR jsonb_array_length(shown_projects) > 0,
        'editable', (SELECT editable FROM public.perm_matrix_codes() WHERE code = action_code)
                    AND (data->>'company_available')::boolean
                    AND public.perm_matrix_cover(actor_id, subject_id)
    );
END
$$;

CREATE FUNCTION public.perm_matrix_list(actor_id integer)
RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    scope jsonb;
    result jsonb;
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.perm_matrix_manager(actor_id);
    scope := public.perm_matrix_scope(actor_id, true);
    SELECT coalesce(jsonb_agg(shown.row_data ORDER BY employee.username, matrix_code.code), '[]'::jsonb)
    INTO result
    FROM public.auth_user AS employee
    CROSS JOIN public.perm_matrix_codes() AS matrix_code
    CROSS JOIN LATERAL (
        SELECT public.perm_matrix_row(actor_id, employee.id, matrix_code.code, NULL) AS row_data
    ) AS shown
    WHERE public.perm_matrix_employee(employee.id)
      AND (matrix_code.code <> 'acc_company' OR (scope->>'company')::boolean)
      AND (EXISTS (
          SELECT 1 FROM public.access_control_projectaccess AS membership
          WHERE membership.user_id = employee.id AND membership.active
            AND (scope->'projects') ? membership.project_id::text
      ) OR ((scope->>'company')::boolean AND
            (public.perm_matrix_scope(employee.id, false)->>'company')::boolean))
      AND (employee.id = actor_id OR public.perm_matrix_cover(actor_id, employee.id)
           OR (shown.row_data->>'effective')::boolean);
    RETURN result;
END
$$;

CREATE FUNCTION public.perm_matrix_manager_guard(subject_id integer, action_code text, desired boolean)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    subject_scope jsonb := public.perm_matrix_scope(subject_id, false);
    state jsonb := public.perm_matrix_snapshot(subject_id);
    sources jsonb := state->'permissions'->action_code;
    scoped record;
BEGIN
    FOR scoped IN
        SELECT value AS identifier FROM jsonb_array_elements_text(subject_scope->'projects')
        UNION ALL SELECT 'company' WHERE (subject_scope->>'company')::boolean
    LOOP
        -- Effective approval requires view. Do not remove the only effective approver.
        IF NOT desired AND action_code IN ('acc_review', 'acc_view') AND jsonb_array_length(sources->'groups') = 0
             AND public.perm_matrix_effect(subject_id, 'acc_review', scoped.identifier, NULL)
             AND NOT EXISTS (
                 SELECT 1 FROM public.auth_user AS replacement
                 WHERE replacement.id <> subject_id
                   AND public.perm_matrix_effect(replacement.id, 'acc_review', scoped.identifier, NULL)
             ) THEN
            RAISE EXCEPTION 'The last effective accounting manager must remain' USING ERRCODE = '23001';
        END IF;
        -- View is required for posting and must not activate a dormant posting grant.
        IF desired AND (
             (action_code = 'acc_view'
                AND NOT public.perm_matrix_effect(subject_id, 'acc_post', scoped.identifier, NULL)
                AND public.perm_matrix_effect(subject_id, 'acc_post', scoped.identifier, true))
             OR (action_code = 'acc_review'
                AND NOT public.perm_matrix_effect(subject_id, 'acc_review', scoped.identifier, NULL)
                AND public.perm_matrix_effect(subject_id, 'acc_post', scoped.identifier, NULL))
        ) THEN
            RAISE EXCEPTION 'This change would also enable protected posting' USING ERRCODE = '22023';
        END IF;
    END LOOP;
END
$$;

CREATE FUNCTION public.perm_matrix_lock_scopes(actor_id integer, subject_id integer)
RETURNS void
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog
AS $$
BEGIN
    -- The authorization anchor is already held. Scope status changes are
    -- outside its writer triggers, so also pin the current project and company rows.
    PERFORM company.id FROM public.projects_party AS company
    WHERE company.identity_kind = 'COMPANY' ORDER BY company.id FOR SHARE;
    PERFORM project.id FROM public.projects_project AS project
    WHERE EXISTS (
        SELECT 1 FROM public.access_control_projectaccess AS membership
        WHERE membership.project_id = project.id AND membership.user_id IN (actor_id, subject_id)
    )
    ORDER BY project.id FOR SHARE;
END
$$;

CREATE FUNCTION public.perm_matrix_digest(
    actor_id integer, subject_id integer, action_code text, operation_code text
)
RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(
        (SELECT xmin::text FROM public.access_control_authorization_anchor WHERE singleton),
        actor_id, subject_id, action_code, operation_code,
        public.perm_matrix_snapshot(actor_id), public.perm_matrix_snapshot(subject_id)
    )::text, 'UTF8')), 'hex')
$$;

CREATE FUNCTION public.perm_matrix_plan(actor_id integer, subject_id integer, action_code text, operation_code text)
RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = pg_catalog
AS $$
DECLARE
    before_row jsonb;
    desired boolean;
BEGIN
    PERFORM public.perm_matrix_manager(actor_id);
    IF NOT coalesce(public.perm_matrix_cover(actor_id, subject_id), false) THEN
        RAISE EXCEPTION 'Cannot change this employee or their complete scope' USING ERRCODE = '42501';
    END IF;
    IF NOT (public.perm_matrix_snapshot(subject_id)->>'company_available')::boolean THEN
        RAISE EXCEPTION 'The accounting company is inactive' USING ERRCODE = '22023';
    END IF;
    IF action_code IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.perm_matrix_codes() WHERE code = action_code AND editable
    ) OR operation_code IS NULL OR operation_code NOT IN ('grant', 'revoke') THEN
        RAISE EXCEPTION 'The matrix action is outside this slice' USING ERRCODE = '22023';
    END IF;
    desired := operation_code = 'grant';
    before_row := public.perm_matrix_row(actor_id, subject_id, action_code, NULL);
    IF (before_row->>'direct')::boolean = desired THEN
        RAISE EXCEPTION 'The direct assignment is already in the requested state' USING ERRCODE = '22023';
    END IF;
    PERFORM public.perm_matrix_manager_guard(subject_id, action_code, desired);
    RETURN jsonb_build_object(
        'before', before_row,
        'after', public.perm_matrix_row(actor_id, subject_id, action_code, desired),
        'digest', public.perm_matrix_digest(actor_id, subject_id, action_code, operation_code)
    );
END
$$;

CREATE FUNCTION public.perm_matrix_preview(actor_id integer, subject_id integer, action_code text, operation_code text)
RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.perm_matrix_manager(actor_id);
    PERFORM public.perm_matrix_lock_scopes(actor_id, subject_id);
    RETURN public.perm_matrix_plan(actor_id, subject_id, action_code, operation_code);
END
$$;

CREATE FUNCTION public.perm_matrix_apply(
    actor_id integer, subject_id integer, action_code text, operation_code text, reason_text text, expected_digest text
)
RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    plan jsonb;
    action_id integer;
    stored public.access_control_permissionmatrixaudit%ROWTYPE;
BEGIN
    PERFORM public.perm_matrix_manager(actor_id);
    PERFORM singleton FROM public.access_control_authorization_anchor WHERE singleton FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Authorization anchor is unavailable' USING ERRCODE = '55000';
    END IF;
    PERFORM public.perm_matrix_manager(actor_id);
    PERFORM public.perm_matrix_lock_scopes(actor_id, subject_id);
    IF expected_digest IS NULL OR expected_digest IS DISTINCT FROM
        public.perm_matrix_digest(actor_id, subject_id, action_code, operation_code) THEN
        RAISE EXCEPTION 'The preview is no longer current' USING ERRCODE = '40001';
    END IF;
    plan := public.perm_matrix_plan(actor_id, subject_id, action_code, operation_code);
    IF reason_text IS NULL OR length(btrim(reason_text)) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'A change needs a reason' USING ERRCODE = '22023';
    END IF;
    SELECT permission.id INTO STRICT action_id
    FROM public.auth_permission AS permission
    JOIN public.django_content_type AS content ON permission.content_type_id = content.id
    WHERE content.app_label = 'access_control' AND content.model = 'projectaccess' AND permission.codename = action_code;
    IF operation_code = 'grant' THEN
        INSERT INTO public.auth_user_user_permissions(user_id, permission_id) VALUES (subject_id, action_id);
    ELSE
        DELETE FROM public.auth_user_user_permissions AS direct
        WHERE direct.user_id = subject_id AND direct.permission_id = action_id;
    END IF;
    INSERT INTO public.access_control_permissionmatrixaudit
        (actor_id, subject_id, action, operation, reason, before, after, occurred_at)
    VALUES (
        actor_id, subject_id, action_code, operation_code, btrim(reason_text),
        plan->'before', public.perm_matrix_row(actor_id, subject_id, action_code, NULL), clock_timestamp()
    )
    RETURNING * INTO STRICT stored;
    RETURN to_jsonb(stored);
END
$$;

CREATE FUNCTION public.perm_matrix_audit_guard()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'The permissions matrix audit is append-only' USING ERRCODE = '23514';
END
$$;

CREATE TRIGGER perm_matrix_audit_append_only
BEFORE UPDATE OR DELETE ON public.access_control_permissionmatrixaudit
FOR EACH STATEMENT EXECUTE FUNCTION public.perm_matrix_audit_guard();

REVOKE ALL ON TABLE public.access_control_permissionmatrixaudit FROM PUBLIC;

REVOKE ALL ON FUNCTION public.perm_matrix_codes(), public.perm_matrix_employee(integer),
    public.perm_matrix_snapshot(integer), public.perm_matrix_scope(integer, boolean),
    public.perm_matrix_manager(integer), public.perm_matrix_cover(integer, integer),
    public.perm_matrix_effect(integer, text, text, boolean), public.perm_matrix_row(integer, integer, text, boolean),
    public.perm_matrix_list(integer), public.perm_matrix_manager_guard(integer, text, boolean),
    public.perm_matrix_lock_scopes(integer, integer), public.perm_matrix_digest(integer, integer, text, text),
    public.perm_matrix_plan(integer, integer, text, text), public.perm_matrix_preview(integer, integer, text, text),
    public.perm_matrix_apply(integer, integer, text, text, text, text), public.perm_matrix_audit_guard()
FROM PUBLIC;

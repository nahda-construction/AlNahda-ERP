CREATE FUNCTION public.progress_fixture_runtime() RETURNS void LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
BEGIN
    IF current_database() !~ '^erp_progress_stage_[a-f0-9]{12}$'
       OR session_user !~ '^erp_progress_[a-f0-9]{10}$'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Only isolated progress staging is supported' USING ERRCODE='42501';
    END IF;
END
$$;

CREATE FUNCTION public.progress_scope_rows(actor integer)
RETURNS TABLE(id bigint,project_label text,item_label text)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT g.id,p.code||' — '||p.name,n.code||' — '||n.name
    FROM public.progress_reports_syntheticassignment g
    JOIN public.auth_user u ON u.id=g.employee_id
    JOIN public.projects_project p ON p.id=g.project_id
    JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
    WHERE g.active AND u.id=actor AND u.is_active AND p.status='ACTIVE' AND n.status='ACTIVE' AND n.node_type='ITEM'
      AND NOT EXISTS (SELECT FROM public.projects_worknode ch WHERE ch.parent_id=n.id)
      AND EXISTS (SELECT FROM public.auth_group staff JOIN public.auth_user_groups m ON staff.id=m.group_id
                  WHERE m.user_id=u.id AND staff.name='ERP_EMPLOYEE')
$$;

CREATE FUNCTION public.progress_choices(actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE data jsonb;
BEGIN
    PERFORM public.progress_fixture_runtime();
    SELECT jsonb_agg(jsonb_build_object('id',s.id,'project',s.project_label,'item',s.item_label) ORDER BY s.id)
      INTO data FROM public.progress_scope_rows(actor) s;
    IF data IS NULL THEN RAISE EXCEPTION 'Unavailable progress scope' USING ERRCODE='42501'; END IF;
    RETURN data;
END
$$;

CREATE FUNCTION public.progress_my_drafts(actor integer,draft_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE data jsonb;
BEGIN
    PERFORM public.progress_fixture_runtime();
    IF NOT EXISTS (SELECT FROM public.progress_scope_rows(actor)) THEN
      RAISE EXCEPTION 'Unavailable progress scope' USING ERRCODE='42501';
    END IF;
    IF draft_key IS NULL THEN
      SELECT coalesce(jsonb_agg(jsonb_build_object('id',d.id,'title',d.title,'project',d.project_reference,
          'item',d.item_reference,'first',d.first_date,'last',d.last_date) ORDER BY d.created_at DESC,d.id),'[]'::jsonb)
      INTO data FROM public.progress_reports_syntheticdraft d
      JOIN public.progress_scope_rows(actor) s ON s.id=d.assignment_id;
    ELSE
      SELECT jsonb_build_object('id',d.id,'title',d.title,'note',d.note,'project',d.project_reference,
            'item',d.item_reference,'first',d.first_date,'last',d.last_date,'status',d.status)
      INTO data FROM public.progress_reports_syntheticdraft d
      JOIN public.progress_scope_rows(actor) s ON s.id=d.assignment_id
      WHERE d.id=draft_key;
      IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable progress draft' USING ERRCODE='42501'; END IF;
    END IF;
    RETURN data;
END
$$;

CREATE FUNCTION public.progress_save_draft(actor integer,scope_key bigint,first_day date,last_day date,title_text text,note_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE labels record; draft_key uuid := gen_random_uuid();
BEGIN
    PERFORM public.progress_fixture_runtime();
    PERFORM public.erp_lock_authorization();
    PERFORM FROM public.progress_reports_syntheticassignment g
       JOIN public.projects_project p ON p.id=g.project_id
       JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
       WHERE g.id=scope_key AND g.employee_id=actor AND g.active FOR SHARE OF g,p,n;
    SELECT s.project_label,s.item_label INTO labels FROM public.progress_scope_rows(actor) s WHERE s.id=scope_key;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable progress assignment' USING ERRCODE='42501'; END IF;
    IF first_day IS NULL OR last_day IS NULL OR first_day>last_day
       OR title_text IS NULL OR note_text IS NULL
       OR char_length(title_text)>120 OR char_length(note_text)>2000
       OR title_text ~ '^[[:space:]]*$' OR note_text ~ '^[[:space:]]*$' THEN
         RAISE EXCEPTION 'Invalid draft scope data' USING ERRCODE='22023';
    END IF;
    INSERT INTO public.progress_reports_syntheticdraft
      (id,assignment_id,project_reference,item_reference,first_date,last_date,title,note,created_at,status)
      VALUES(draft_key,scope_key,labels.project_label,labels.item_label,first_day,last_day,title_text,note_text,
             clock_timestamp(),'DRAFT');
    RETURN draft_key;
END
$$;
REVOKE ALL ON TABLE public.progress_reports_syntheticassignment,public.progress_reports_syntheticdraft FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_fixture_runtime(),public.progress_scope_rows(integer),public.progress_choices(integer),
    public.progress_my_drafts(integer,uuid),public.progress_save_draft(integer,bigint,date,date,text,text) FROM PUBLIC;

CREATE FUNCTION public.progress_freeze_draft() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'Synthetic progress draft is immutable' USING ERRCODE='23514';
END
$$;
CREATE TRIGGER progress_preserve_saved_draft BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticdraft
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON FUNCTION public.progress_freeze_draft() FROM PUBLIC;

CREATE FUNCTION public.progress_freeze_assignment_identity() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF (NEW.id,NEW.employee_id,NEW.project_id,NEW.item_id)
          IS DISTINCT FROM (OLD.id,OLD.employee_id,OLD.project_id,OLD.item_id) THEN
        RAISE EXCEPTION 'Synthetic progress assignment identity is immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER progress_preserve_assignment_scope BEFORE UPDATE ON public.progress_reports_syntheticassignment
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_assignment_identity();
REVOKE ALL ON FUNCTION public.progress_freeze_assignment_identity() FROM PUBLIC;

CREATE FUNCTION public.progress_replacement_for(actor integer,original uuid)
RETURNS uuid LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE child uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 SELECT r.replacement_id INTO child
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_scope_rows(actor) s ON s.id=d.assignment_id
 JOIN public.progress_reports_syntheticreviewevent e ON e.draft_id=d.id AND e.kind='CHANGES_REQUESTED'
 LEFT JOIN public.progress_reports_syntheticdraftreplacement r ON r.requested_change_id=e.id
 WHERE d.id=original;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable returned draft' USING ERRCODE='42501'; END IF;
 RETURN child;
END
$$;

CREATE FUNCTION public.progress_save_replacement(actor integer,original uuid,title_text text,note_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src public.progress_reports_syntheticdraft%ROWTYPE; change_id bigint; prior record; child uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.* INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=original AND g.employee_id=actor
 FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND OR NOT EXISTS (SELECT FROM public.progress_scope_rows(actor) s WHERE s.id=src.assignment_id)
 THEN RAISE EXCEPTION 'Unavailable returned draft assignment' USING ERRCODE='42501'; END IF;
 SELECT id INTO change_id FROM public.progress_reports_syntheticreviewevent
 WHERE draft_id=original AND kind='CHANGES_REQUESTED' FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'No requested change for draft' USING ERRCODE='42501'; END IF;
 IF title_text IS NULL OR note_text IS NULL OR char_length(title_text)>120 OR char_length(note_text)>2000
  OR title_text ~ '^[[:space:]]*$' OR note_text ~ '^[[:space:]]*$'
  THEN RAISE EXCEPTION 'Invalid replacement text' USING ERRCODE='22023'; END IF;
 SELECT d.id,d.title,d.note INTO prior
 FROM public.progress_reports_syntheticdraftreplacement r
 JOIN public.progress_reports_syntheticdraft d ON d.id=r.replacement_id WHERE r.requested_change_id=change_id;
 IF FOUND THEN
  IF (prior.title,prior.note)=(title_text,note_text) THEN RETURN prior.id; END IF;
  RAISE EXCEPTION 'A different direct replacement already exists' USING ERRCODE='22023';
 END IF;
 child:=gen_random_uuid();
 INSERT INTO public.progress_reports_syntheticdraft
  (id,assignment_id,project_reference,item_reference,first_date,last_date,title,note,created_at,status)
 VALUES(child,src.assignment_id,src.project_reference,src.item_reference,src.first_date,src.last_date,title_text,note_text,
  clock_timestamp(),'DRAFT');
 INSERT INTO public.progress_reports_syntheticdraftreplacement(requested_change_id,replacement_id)
 VALUES(change_id,child);
 RETURN child;
END
$$;
CREATE TRIGGER progress_preserve_replacement BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticdraftreplacement
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_syntheticdraftreplacement FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_replacement_for(integer,uuid),public.progress_save_replacement(integer,uuid,text,text) FROM PUBLIC;

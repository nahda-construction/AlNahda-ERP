CREATE FUNCTION public.progress_can_review(actor integer, source_scope bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
  SELECT FROM public.progress_reports_syntheticassignment src
  JOIN public.progress_reports_syntheticassignment own ON
   (own.project_id,own.item_id)=(src.project_id,src.item_id) AND own.employee_id<>src.employee_id
  JOIN public.progress_scope_rows(actor) s ON s.id=own.id
  JOIN public.progress_reports_syntheticreviewer r ON r.assignment_id=own.id AND r.active
  JOIN public.progress_scope_rows(src.employee_id) a ON a.id=src.id
  WHERE src.id=source_scope)
$$;

CREATE FUNCTION public.progress_review_read(actor integer,draft_key uuid,reviewer_view boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT EXISTS (SELECT FROM public.progress_scope_rows(actor) s WHERE NOT reviewer_view OR EXISTS
  (SELECT FROM public.progress_reports_syntheticreviewer r WHERE r.assignment_id=s.id AND r.active))
 THEN RAISE EXCEPTION 'Unavailable progress scope' USING ERRCODE='42501'; END IF;
 WITH visible AS (
  SELECT d.id,d.title,d.project_reference AS project,d.item_reference AS item,d.first_date AS first,d.last_date AS last,
   CASE WHEN draft_key IS NOT NULL THEN d.note END AS note,
   CASE WHEN c.id IS NOT NULL THEN 'CHANGES_REQUESTED' WHEN a.id IS NOT NULL THEN 'SUBMITTED' ELSE 'DRAFT' END AS status,
   CASE WHEN draft_key IS NOT NULL THEN c.reason END AS reason,d.created_at
  FROM public.progress_reports_syntheticdraft d
  LEFT JOIN public.progress_reports_syntheticreviewevent a ON a.draft_id=d.id AND a.kind='SUBMITTED'
  LEFT JOIN public.progress_reports_syntheticreviewevent c ON c.draft_id=d.id AND c.kind='CHANGES_REQUESTED'
  WHERE (draft_key IS NULL OR d.id=draft_key)
   AND CASE WHEN reviewer_view THEN a.id IS NOT NULL AND public.progress_can_review(actor,d.assignment_id)
            ELSE EXISTS (SELECT FROM public.progress_scope_rows(actor) s WHERE s.id=d.assignment_id) END
 )
 SELECT CASE WHEN draft_key IS NULL THEN coalesce(jsonb_agg(to_jsonb(visible)-'created_at' ORDER BY created_at DESC,id),'[]'::jsonb)
             ELSE jsonb_agg(to_jsonb(visible)-'created_at')->0 END INTO result FROM visible;
 IF result IS NULL THEN RAISE EXCEPTION 'Unavailable progress draft' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

CREATE FUNCTION public.progress_review_write(actor integer,draft_key uuid,event_kind text,reason_text text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; prior record; new_id bigint;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.assignment_id,g.project_id,g.item_id INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable progress draft' USING ERRCODE='42501'; END IF;
 IF event_kind='SUBMITTED' THEN
  IF reason_text IS DISTINCT FROM '' OR NOT EXISTS (SELECT FROM public.progress_scope_rows(actor) s WHERE s.id=src.assignment_id)
   THEN RAISE EXCEPTION 'Unavailable progress submission' USING ERRCODE='42501'; END IF;
  IF EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED')
   THEN RAISE EXCEPTION 'Progress state has advanced' USING ERRCODE='22023'; END IF;
 ELSIF event_kind='CHANGES_REQUESTED' THEN
  PERFORM FROM public.progress_reports_syntheticassignment g
   JOIN public.progress_reports_syntheticreviewer r ON r.assignment_id=g.id
   WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id)
   FOR SHARE OF g,r;
  IF NOT public.progress_can_review(actor,src.assignment_id) OR NOT EXISTS (
     SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='SUBMITTED'
  ) THEN RAISE EXCEPTION 'Unavailable progress review' USING ERRCODE='42501'; END IF;
  IF reason_text IS NULL OR char_length(reason_text)>240 OR reason_text ~ '^[[:space:]]*$'
   THEN RAISE EXCEPTION 'Invalid progress review reason' USING ERRCODE='22023'; END IF;
 ELSE RAISE EXCEPTION 'Unknown progress action' USING ERRCODE='22023';
 END IF;
 SELECT id,actor_id,reason INTO prior FROM public.progress_reports_syntheticreviewevent
  WHERE draft_id=draft_key AND kind=event_kind;
 IF FOUND THEN
  IF prior.actor_id=actor AND prior.reason=reason_text THEN RETURN prior.id; END IF;
  RAISE EXCEPTION 'Another progress event already exists' USING ERRCODE='22023';
 END IF;
 INSERT INTO public.progress_reports_syntheticreviewevent(draft_id,actor_id,kind,reason,created_at)
 VALUES(draft_key,actor,event_kind,reason_text,clock_timestamp()) RETURNING id INTO new_id;
 RETURN new_id;
END
$$;
CREATE TRIGGER progress_preserve_review_event BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticreviewevent
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();

CREATE FUNCTION public.progress_freeze_reviewer_scope() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF (NEW.id,NEW.assignment_id) IS DISTINCT FROM (OLD.id,OLD.assignment_id)
  THEN RAISE EXCEPTION 'Synthetic review scope is immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER progress_preserve_reviewer_scope BEFORE UPDATE ON public.progress_reports_syntheticreviewer
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_reviewer_scope();
REVOKE ALL ON TABLE public.progress_reports_syntheticreviewevent,public.progress_reports_syntheticreviewer FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_can_review(integer,bigint),public.progress_review_read(integer,uuid,boolean),
 public.progress_review_write(integer,uuid,text,text),public.progress_freeze_reviewer_scope() FROM PUBLIC;

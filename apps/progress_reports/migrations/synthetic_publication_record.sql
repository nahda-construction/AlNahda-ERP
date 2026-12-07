CREATE FUNCTION public.progress_can_register_publication(actor integer,author_scope bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
  SELECT FROM public.progress_reports_syntheticassignment src
  JOIN public.progress_scope_rows(src.employee_id) a ON a.id=src.id
  JOIN public.progress_reports_syntheticassignment own ON (own.project_id,own.item_id)=(src.project_id,src.item_id)
  JOIN public.progress_scope_rows(actor) p ON p.id=own.id
  JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=p.id AND e.active
  WHERE src.id=author_scope
 )
$$;

CREATE FUNCTION public.progress_publication_read(actor integer,draft_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE data jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT EXISTS (
  SELECT FROM public.progress_scope_rows(actor) s
  JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=s.id AND e.active
 ) THEN RAISE EXCEPTION 'Unavailable internal publication entitlement' USING ERRCODE='42501'; END IF;
 WITH visible AS (
  SELECT d.id,coalesce(rec.snapshot_title,d.title) AS title,
   CASE WHEN draft_key IS NOT NULL THEN coalesce(rec.snapshot_note,d.note) END AS note,
   rec.id AS record_id,rec.recorded_at,
   returned.id IS NOT NULL AS returned,
   coalesce(rec.attachment_manifest,'[]'::jsonb) AS attachment_manifest,d.created_at
  FROM public.progress_reports_syntheticdraft d
  JOIN public.progress_reports_syntheticreviewevent sent ON sent.draft_id=d.id AND sent.kind='SUBMITTED'
  JOIN public.progress_reports_synthetictechnicalreview tech ON tech.draft_id=d.id
  JOIN public.progress_reports_syntheticinternalapproval approval ON approval.review_id=tech.id
  LEFT JOIN public.progress_reports_syntheticreviewevent returned ON returned.draft_id=d.id AND returned.kind='CHANGES_REQUESTED'
  LEFT JOIN public.progress_reports_syntheticpublicationrecord rec ON rec.approval_id=approval.id
  WHERE (draft_key IS NULL OR d.id=draft_key) AND (returned.id IS NULL OR rec.id IS NOT NULL)
    AND public.progress_can_register_publication(actor,d.assignment_id)
 )
 SELECT CASE WHEN draft_key IS NULL THEN coalesce(jsonb_agg(to_jsonb(visible)-'created_at'-'note' ORDER BY created_at DESC,id),'[]'::jsonb)
             ELSE jsonb_agg(to_jsonb(visible)-'created_at')->0 END INTO data FROM visible;
 IF data IS NULL THEN RAISE EXCEPTION 'Unavailable internal publication snapshot' USING ERRCODE='42501'; END IF;
 RETURN data;
END
$$;

CREATE FUNCTION public.progress_register_publication(actor integer,draft_key uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; approval_key bigint; prior record; new_id bigint;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.assignment_id,g.project_id,g.item_id,d.title,d.note INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable internal publication draft' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id) FOR SHARE OF g,e;
 IF NOT public.progress_can_register_publication(actor,src.assignment_id) THEN
  RAISE EXCEPTION 'Unavailable internal publication entitlement' USING ERRCODE='42501'; END IF;
 SELECT a.id INTO approval_key FROM public.progress_reports_synthetictechnicalreview tech
 JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=tech.id
 WHERE tech.draft_id=draft_key FOR SHARE OF a,tech;
 IF NOT FOUND OR NOT EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='SUBMITTED')
  THEN RAISE EXCEPTION 'Exact version is not internally approved' USING ERRCODE='42501'; END IF;
 IF EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED')
  THEN RAISE EXCEPTION 'Returned version cannot be registered' USING ERRCODE='22023'; END IF;
 SELECT id,publisher_id INTO prior FROM public.progress_reports_syntheticpublicationrecord WHERE approval_id=approval_key;
 IF FOUND THEN
  IF prior.publisher_id=actor THEN RETURN prior.id; END IF;
  RAISE EXCEPTION 'Internal publication record already exists' USING ERRCODE='22023';
 END IF;
 INSERT INTO public.progress_reports_syntheticpublicationrecord
  (approval_id,publisher_id,snapshot_title,snapshot_note,attachment_manifest,recorded_at)
 VALUES(approval_key,actor,src.title,src.note,'[]'::jsonb,clock_timestamp()) RETURNING id INTO new_id;
 RETURN new_id;
END
$$;

CREATE TRIGGER progress_preserve_publication_record BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticpublicationrecord
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER progress_preserve_publication_scope BEFORE UPDATE ON public.progress_reports_syntheticpublicationentitlement
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_reviewer_scope();
REVOKE ALL ON TABLE public.progress_reports_syntheticpublicationentitlement,public.progress_reports_syntheticpublicationrecord FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_can_register_publication(integer,bigint),
 public.progress_publication_read(integer,uuid),public.progress_register_publication(integer,uuid) FROM PUBLIC;

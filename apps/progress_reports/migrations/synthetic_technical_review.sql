CREATE FUNCTION public.progress_technical_review_read(actor integer,draft_key uuid,reviewer_view boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE visible jsonb; stamp timestamptz;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF draft_key IS NULL OR reviewer_view IS NULL THEN
  RAISE EXCEPTION 'Unavailable technical review detail' USING ERRCODE='42501';
 END IF;
 visible:=public.progress_review_read(actor,draft_key,reviewer_view);
 SELECT completed_at INTO stamp FROM public.progress_reports_synthetictechnicalreview WHERE draft_id=draft_key;
 RETURN visible||jsonb_build_object('technical_review_recorded',stamp IS NOT NULL,'technical_review_recorded_at',stamp);
END
$$;

CREATE FUNCTION public.progress_complete_technical_review(actor integer,draft_key uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; evidence_row record; new_id bigint;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.assignment_id,g.project_id,g.item_id INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable technical review detail' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticreviewer r ON r.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id)
 FOR SHARE OF g,r;
 IF NOT public.progress_can_review(actor,src.assignment_id) OR NOT EXISTS (
   SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='SUBMITTED'
 ) THEN RAISE EXCEPTION 'Unavailable technical review authorization' USING ERRCODE='42501'; END IF;
 IF EXISTS (
   SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED'
 ) THEN RAISE EXCEPTION 'Returned draft is not eligible for technical review evidence' USING ERRCODE='22023'; END IF;
 SELECT id,reviewer_id INTO evidence_row FROM public.progress_reports_synthetictechnicalreview WHERE draft_id=draft_key;
 IF FOUND THEN
  IF evidence_row.reviewer_id=actor THEN RETURN evidence_row.id; END IF;
  RAISE EXCEPTION 'Technical review evidence already recorded' USING ERRCODE='22023';
 END IF;
 INSERT INTO public.progress_reports_synthetictechnicalreview(draft_id,reviewer_id,completed_at)
 VALUES(draft_key,actor,clock_timestamp()) RETURNING id INTO new_id;
 RETURN new_id;
END
$$;

CREATE TRIGGER progress_preserve_technical_review BEFORE UPDATE OR DELETE ON public.progress_reports_synthetictechnicalreview
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_synthetictechnicalreview FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_technical_review_read(integer,uuid,boolean),
 public.progress_complete_technical_review(integer,uuid) FROM PUBLIC;

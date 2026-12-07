CREATE FUNCTION public.progress_can_approve(actor integer,author_scope bigint,reviewer integer)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
  SELECT FROM public.progress_reports_syntheticassignment src
  JOIN public.progress_scope_rows(src.employee_id) a ON a.id=src.id
  JOIN public.progress_reports_syntheticassignment own ON
   (own.project_id,own.item_id)=(src.project_id,src.item_id) AND own.employee_id<>src.employee_id
  JOIN public.progress_scope_rows(actor) m ON m.id=own.id
  JOIN public.progress_reports_syntheticapprovalentitlement e ON e.assignment_id=m.id AND e.active
  WHERE src.id=author_scope AND actor<>reviewer
 )
$$;

CREATE FUNCTION public.progress_internal_approval_read(actor integer,draft_key uuid,manager_view boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE rowset jsonb; present timestamptz;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF manager_view IS NULL THEN RAISE EXCEPTION 'Unavailable approval role' USING ERRCODE='42501'; END IF;
 IF NOT manager_view THEN
  IF draft_key IS NULL THEN RAISE EXCEPTION 'Unavailable approval detail' USING ERRCODE='42501'; END IF;
  rowset:=public.progress_technical_review_read(actor,draft_key,FALSE);
  SELECT a.approved_at INTO present FROM public.progress_reports_synthetictechnicalreview t
   JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id WHERE t.draft_id=draft_key;
  RETURN rowset||jsonb_build_object('internal_approval_recorded',present IS NOT NULL,'internal_approved_at',present);
 END IF;
 IF NOT EXISTS (SELECT FROM public.progress_scope_rows(actor) own
  JOIN public.progress_reports_syntheticapprovalentitlement grant_row ON grant_row.assignment_id=own.id AND grant_row.active)
 THEN RAISE EXCEPTION 'Unavailable approval assignment' USING ERRCODE='42501'; END IF;
 WITH visible AS (
  SELECT d.id,d.title,d.project_reference AS project,d.item_reference AS item,
   d.first_date AS first,d.last_date AS last,
   CASE WHEN draft_key IS NOT NULL THEN d.note END AS note,
   CASE WHEN returned.id IS NOT NULL THEN 'CHANGES_REQUESTED' ELSE 'SUBMITTED' END AS status,
   CASE WHEN draft_key IS NOT NULL THEN returned.reason END AS reason,
   true AS technical_review_recorded,t.completed_at AS technical_review_recorded_at,
   a.id IS NOT NULL AS internal_approval_recorded,a.approved_at AS internal_approved_at,d.created_at
  FROM public.progress_reports_syntheticdraft d
  JOIN public.progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
  JOIN public.progress_reports_syntheticreviewevent s ON s.draft_id=d.id AND s.kind='SUBMITTED'
  LEFT JOIN public.progress_reports_syntheticreviewevent returned ON returned.draft_id=d.id AND returned.kind='CHANGES_REQUESTED'
  LEFT JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id
  WHERE (draft_key IS NULL OR d.id=draft_key) AND (returned.id IS NULL OR a.id IS NOT NULL)
   AND public.progress_can_approve(actor,d.assignment_id,t.reviewer_id)
 )
 SELECT CASE WHEN draft_key IS NULL THEN coalesce(jsonb_agg(to_jsonb(visible)-'created_at' ORDER BY created_at DESC,id),'[]'::jsonb)
  ELSE jsonb_agg(to_jsonb(visible)-'created_at')->0 END INTO rowset FROM visible;
 IF rowset IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic manager detail' USING ERRCODE='42501'; END IF;
 RETURN rowset;
END
$$;

CREATE FUNCTION public.progress_record_internal_approval(actor integer,draft_key uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; proof record; prior record; new_id bigint;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.assignment_id,g.project_id,g.item_id INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic approval draft' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticapprovalentitlement e ON e.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id) FOR SHARE OF g,e;
 SELECT id,reviewer_id INTO proof FROM public.progress_reports_synthetictechnicalreview
 WHERE draft_id=draft_key FOR SHARE;
 IF NOT FOUND OR NOT public.progress_can_approve(actor,src.assignment_id,proof.reviewer_id)
    OR NOT EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='SUBMITTED')
 THEN RAISE EXCEPTION 'Unavailable synthetic internal approval' USING ERRCODE='42501'; END IF;
 IF EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED')
 THEN RAISE EXCEPTION 'Returned version is not eligible for internal approval' USING ERRCODE='22023'; END IF;
 SELECT id,manager_id INTO prior FROM public.progress_reports_syntheticinternalapproval WHERE review_id=proof.id;
 IF FOUND THEN
  IF prior.manager_id=actor THEN RETURN prior.id; END IF;
  RAISE EXCEPTION 'Internal approval already recorded' USING ERRCODE='22023';
 END IF;
 INSERT INTO public.progress_reports_syntheticinternalapproval(review_id,manager_id,approved_at)
 VALUES(proof.id,actor,clock_timestamp()) RETURNING id INTO new_id;
 RETURN new_id;
END
$$;

CREATE TRIGGER progress_preserve_internal_approval BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticinternalapproval
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER progress_preserve_approval_scope BEFORE UPDATE ON public.progress_reports_syntheticapprovalentitlement
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_reviewer_scope();
REVOKE ALL ON TABLE public.progress_reports_syntheticapprovalentitlement,public.progress_reports_syntheticinternalapproval FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_can_approve(integer,bigint,integer),
 public.progress_internal_approval_read(integer,uuid,boolean),public.progress_record_internal_approval(integer,uuid) FROM PUBLIC;

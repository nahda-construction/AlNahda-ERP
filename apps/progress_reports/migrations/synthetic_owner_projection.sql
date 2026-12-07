CREATE FUNCTION public.progress_owner_allowed(actor integer,project_key uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
  SELECT FROM public.progress_reports_syntheticownerprojectgrant g
  JOIN public.auth_user u ON u.id=g.owner_id AND u.is_active
  JOIN public.projects_project p ON p.id=g.project_id AND p.status='ACTIVE'
  WHERE g.active AND u.id=actor AND (project_key IS NULL OR p.id=project_key)
  AND NOT EXISTS (SELECT FROM public.auth_user_groups m JOIN public.auth_group staff ON staff.id=m.group_id
                  WHERE m.user_id=u.id AND staff.name='ERP_EMPLOYEE')
 )
$$;
CREATE FUNCTION public.progress_owner_read(actor integer,projection_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT public.progress_owner_allowed(actor,NULL::uuid) THEN
  RAISE EXCEPTION 'Unavailable synthetic owner account' USING ERRCODE='42501'; END IF;
 WITH positive_fields AS (
  SELECT pub.id,pub.safe_title AS title,
    CASE WHEN projection_key IS NOT NULL THEN pub.safe_summary END AS summary
  FROM public.progress_reports_syntheticownertextprojection pub
  JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=pub.publication_record_id
  JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
  JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
  JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
  JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
  WHERE (projection_key IS NULL OR pub.id=projection_key)
    AND pub.fixture_project_id=g.project_id
    AND public.progress_owner_allowed(actor,g.project_id)
    -- The limited fixture does not exercise the owner lifecycle after a return.
    AND NOT EXISTS(SELECT FROM public.progress_reports_syntheticreviewevent e
      WHERE e.draft_id=d.id AND e.kind='CHANGES_REQUESTED')
 )
 SELECT CASE WHEN projection_key IS NULL
  THEN coalesce(jsonb_agg(to_jsonb(positive_fields)-'summary' ORDER BY id),'[]'::jsonb)
  ELSE jsonb_agg(to_jsonb(positive_fields))->0 END INTO result FROM positive_fields;
 IF result IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic owner projection' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

CREATE FUNCTION public.progress_release_owner_projection(actor integer,draft_key uuid,title_text text,summary_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; internal_record record; prior record; projection_key uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT d.assignment_id,g.project_id,g.item_id INTO src
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d,p FOR SHARE OF g,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic release draft' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id) FOR SHARE OF g,e;
 IF NOT public.progress_can_register_publication(actor,src.assignment_id) THEN
  RAISE EXCEPTION 'Unavailable synthetic release entitlement' USING ERRCODE='42501'; END IF;
 SELECT r.id,r.snapshot_title,r.snapshot_note INTO internal_record FROM public.progress_reports_synthetictechnicalreview t
 JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.approval_id=a.id
 WHERE t.draft_id=draft_key AND r.attachment_manifest='[]'::jsonb FOR SHARE OF r,a,t;
 IF NOT FOUND OR NOT EXISTS (
   SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='SUBMITTED'
 ) OR EXISTS (
   SELECT FROM public.progress_reports_syntheticreviewevent WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED'
 ) OR EXISTS (
   SELECT FROM public.progress_reports_syntheticdraftreplacement WHERE replacement_id=draft_key
 ) THEN RAISE EXCEPTION 'Unavailable version in the synthetic release fixture' USING ERRCODE='42501'; END IF;
 IF title_text IS NULL OR summary_text IS NULL OR char_length(title_text)>120 OR char_length(summary_text)>800
   OR title_text ~ '^[[:space:]]*$' OR summary_text ~ '^[[:space:]]*$'
   OR title_text IN (internal_record.snapshot_title,internal_record.snapshot_note)
   OR summary_text IN (internal_record.snapshot_title,internal_record.snapshot_note)
 THEN RAISE EXCEPTION 'Explicit separately selected owner text is required' USING ERRCODE='22023'; END IF;
 SELECT id,safe_title,safe_summary,released_by_id INTO prior FROM public.progress_reports_syntheticownertextprojection
 WHERE publication_record_id=internal_record.id;
 IF FOUND THEN
  IF (prior.released_by_id,prior.safe_title,prior.safe_summary)=(actor,title_text,summary_text) THEN RETURN prior.id; END IF;
  RAISE EXCEPTION 'Another synthetic owner projection already exists' USING ERRCODE='22023';
 END IF;
 IF EXISTS (SELECT FROM public.progress_reports_syntheticownertextprojection WHERE fixture_project_id=src.project_id)
 THEN RAISE EXCEPTION 'This limited fixture can release only one original version per project' USING ERRCODE='22023'; END IF;
 projection_key:=gen_random_uuid();
 INSERT INTO public.progress_reports_syntheticownertextprojection(id,publication_record_id,fixture_project_id,released_by_id,safe_title,safe_summary,released_at)
 VALUES(projection_key,internal_record.id,src.project_id,actor,title_text,summary_text,clock_timestamp());
 RETURN projection_key;
END
$$;

CREATE TRIGGER progress_preserve_owner_projection BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticownertextprojection
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE FUNCTION public.progress_freeze_owner_grant_scope() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF (NEW.id,NEW.owner_id,NEW.project_id) IS DISTINCT FROM (OLD.id,OLD.owner_id,OLD.project_id)
 THEN RAISE EXCEPTION 'Synthetic owner grant scope is immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER progress_preserve_owner_grant_scope BEFORE UPDATE ON public.progress_reports_syntheticownerprojectgrant
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_owner_grant_scope();
REVOKE ALL ON TABLE public.progress_reports_syntheticownerprojectgrant,public.progress_reports_syntheticownertextprojection FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_owner_allowed(integer,uuid),public.progress_owner_read(integer,uuid),
 public.progress_release_owner_projection(integer,uuid,text,text),public.progress_freeze_owner_grant_scope() FROM PUBLIC;

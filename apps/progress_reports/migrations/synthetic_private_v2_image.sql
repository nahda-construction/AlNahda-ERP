ALTER TABLE public.progress_reports_syntheticprivatev2image
 ADD CONSTRAINT progress_syn_private_v2_fixture_sha CHECK (encode(sha256(payload),'hex')='cd7a01c833c3e98d169d9c1e7e63d0e25a9245096505f6a3e4cd44f30c8f61f5');

CREATE FUNCTION public.progress_unreleased_v2_record(actor integer,draft_key uuid)
RETURNS bigint LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT r.id FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticdraftreplacement lineage ON lineage.replacement_id=d.id
 JOIN public.progress_reports_syntheticreviewevent original_return ON original_return.id=lineage.requested_change_id
  AND original_return.kind='CHANGES_REQUESTED' AND original_return.draft_id<>d.id
 JOIN public.progress_reports_syntheticreviewevent sent ON sent.draft_id=d.id AND sent.kind='SUBMITTED'
 JOIN public.progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
 JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.approval_id=a.id
 WHERE d.id=draft_key AND r.attachment_manifest='[]'::jsonb
  AND public.progress_can_register_publication(actor,d.assignment_id)
  AND NOT EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent returned
    WHERE returned.draft_id=d.id AND returned.kind='CHANGES_REQUESTED')
  AND NOT EXISTS (SELECT FROM public.progress_reports_syntheticownertextprojection p WHERE p.publication_record_id=r.id)
$$;

CREATE FUNCTION public.progress_record_private_v2_image(actor integer,draft_key uuid)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; seal bigint; pinned uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT g.project_id,g.item_id INTO src FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON n.id=g.item_id AND n.project_id=p.id
 WHERE d.id=draft_key FOR UPDATE OF d FOR SHARE OF g,p,n;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable internal V2 fixture' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id) FOR SHARE OF g,e;
 seal:=public.progress_unreleased_v2_record(actor,draft_key);
 IF seal IS NULL THEN RAISE EXCEPTION 'Unavailable internal V2 fixture' USING ERRCODE='42501'; END IF;
 SELECT id INTO pinned FROM public.progress_reports_syntheticprivatev2image WHERE publication_record_id=seal;
 IF FOUND THEN RETURN pinned; END IF;
 pinned:=gen_random_uuid();
 INSERT INTO public.progress_reports_syntheticprivatev2image(id,publication_record_id,recorded_by_id,payload,recorded_at)
 VALUES(pinned,seal,actor,decode('89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c49444154789c63b83d5f1d0003fa01a28da3cbba0000000049454e44ae426082','hex'),clock_timestamp());
 RETURN pinned;
END
$$;

CREATE FUNCTION public.progress_read_private_v2_image(actor integer,draft_key uuid,image_key uuid)
RETURNS bytea LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE image bytea;
BEGIN
 PERFORM public.progress_fixture_runtime();
 SELECT payload INTO image FROM public.progress_reports_syntheticprivatev2image
 WHERE id=image_key AND publication_record_id=public.progress_unreleased_v2_record(actor,draft_key);
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable internal V2 fixture' USING ERRCODE='42501'; END IF;
 RETURN image;
END
$$;

CREATE TRIGGER progress_preserve_private_v2_image BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticprivatev2image
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_syntheticprivatev2image FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_unreleased_v2_record(integer,uuid),public.progress_record_private_v2_image(integer,uuid),
 public.progress_read_private_v2_image(integer,uuid,uuid) FROM PUBLIC;

CREATE FUNCTION public.progress_record_owner_note(actor integer, projection_key uuid, request_id uuid, note_text text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE current_scope record; saved record;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 IF projection_key IS NULL OR request_id IS NULL THEN
  RAISE EXCEPTION 'Unavailable synthetic owner note' USING ERRCODE='42501'; END IF;
 -- Same authorization/draft lock order as the existing workflow. The owner
 -- grant itself is row-locked too, so revocation and intake are ordered.
 SELECT d.id AS draft_id, pub.fixture_project_id AS project_id INTO current_scope
 FROM public.progress_reports_syntheticownertextprojection pub
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=pub.publication_record_id
 JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
 JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
 JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
 JOIN public.progress_reports_syntheticownerprojectgrant g ON g.project_id=pub.fixture_project_id
   AND g.owner_id=actor AND g.active
 JOIN public.projects_project p ON p.id=g.project_id
 WHERE pub.id=projection_key
 FOR UPDATE OF d FOR SHARE OF g,p;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic owner note' USING ERRCODE='42501'; END IF;
 PERFORM public.progress_owner_read(actor,projection_key);
 IF note_text IS NULL OR char_length(note_text)>800 OR note_text ~ '^[[:space:]]*$' THEN
  RAISE EXCEPTION 'Invalid synthetic owner note' USING ERRCODE='22023'; END IF;
 SELECT id,note,received_at INTO saved
 FROM public.progress_reports_syntheticownernotereceipt
 WHERE projection_id=projection_key AND owner_id=actor AND request_key=request_id;
 IF FOUND THEN
  IF saved.note IS DISTINCT FROM note_text THEN
   RAISE EXCEPTION 'Mismatched synthetic owner replay' USING ERRCODE='22023'; END IF;
 ELSE
  INSERT INTO public.progress_reports_syntheticownernotereceipt
   (id,projection_id,owner_id,request_key,note,received_at)
  VALUES (gen_random_uuid(),projection_key,actor,request_id,note_text,clock_timestamp())
  RETURNING id,note,received_at INTO saved;
 END IF;
 RETURN jsonb_build_object('id',saved.id,'projection_id',projection_key,'received_at',saved.received_at);
END
$$;
CREATE TRIGGER progress_preserve_owner_note BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticownernotereceipt
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_syntheticownernotereceipt FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_record_owner_note(integer,uuid,uuid,text) FROM PUBLIC;

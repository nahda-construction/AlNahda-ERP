ALTER TABLE public.progress_reports_syntheticfixtureimage
 ADD CONSTRAINT progress_syn_fixture_png_header CHECK (
  octet_length(payload) BETWEEN 8 AND 4096 AND substring(payload FROM 1 FOR 8)=decode('89504e470d0a1a0a','hex')
  AND encode(sha256(payload),'hex')=CASE fixture_code
   WHEN 'A-01' THEN '8150348a35cbc35efd2c225146764ad6d4a2dfbd6321134b934f7ed0c66753b4'
   WHEN 'A-02' THEN '4723c8f22490012d5a4ea7a5599738d06d6dbb9931a6b910794dd32dc7bfd841'
   WHEN 'B-01' THEN 'f17597cb91fc72aed1f81e2eecf4557612c91efb9c910612ce1c55d2635f7e0c'
  END
 );
CREATE FUNCTION public.progress_owner_attachment_choices(actor integer,draft_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE candidate jsonb; choices jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF draft_key IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic candidate' USING ERRCODE='42501'; END IF;
 candidate:=public.progress_publication_read(actor,draft_key);
 IF NOT (candidate->>'record_id' IS NOT NULL AND NOT (candidate->>'returned')::boolean)
 THEN RAISE EXCEPTION 'Unavailable synthetic candidate' USING ERRCODE='42501'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',i.id,'code',i.fixture_code) ORDER BY i.fixture_code),'[]'::jsonb)
 INTO choices FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.progress_reports_syntheticfixtureimage i ON i.project_id=g.project_id
 WHERE d.id=draft_key;
 RETURN choices;
END
$$;

CREATE FUNCTION public.progress_release_owner_projection_images(
 actor integer,draft_key uuid,title_text text,summary_text text,image_keys uuid[]
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE previous uuid; result uuid; chosen uuid[]; project_key uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 IF image_keys IS NULL OR cardinality(image_keys)>3 OR array_position(image_keys,NULL::uuid) IS NOT NULL
 THEN RAISE EXCEPTION 'Unavailable synthetic PNG selection' USING ERRCODE='22023'; END IF;
 SELECT coalesce(array_agg(k ORDER BY k),'{}'::uuid[]) INTO chosen FROM (SELECT DISTINCT unnest(image_keys) AS k) v;
 IF cardinality(chosen)<>cardinality(image_keys)
 THEN RAISE EXCEPTION 'Unavailable synthetic PNG selection' USING ERRCODE='22023'; END IF;
 SELECT g.project_id INTO project_key FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 WHERE d.id=draft_key FOR UPDATE OF d;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic projection' USING ERRCODE='42501'; END IF;
 SELECT pub.id INTO previous FROM public.progress_reports_synthetictechnicalreview t
 JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.approval_id=a.id
 JOIN public.progress_reports_syntheticownertextprojection pub ON pub.publication_record_id=r.id
 WHERE t.draft_id=draft_key;
 result:=public.progress_release_owner_projection(actor,draft_key,title_text,summary_text);
 -- This call is the transaction boundary. If validation fails, the newly inserted
 -- text projection, if any, also rolls back.
 IF (
  SELECT count(*) FROM public.progress_reports_syntheticfixtureimage
  WHERE id=ANY(chosen) AND project_id=project_key
 )<>cardinality(chosen) THEN RAISE EXCEPTION 'Unavailable synthetic PNG selection' USING ERRCODE='42501'; END IF;
 IF previous IS NOT NULL THEN
  IF chosen IS DISTINCT FROM (
   SELECT coalesce(array_agg(image_id ORDER BY image_id),'{}'::uuid[])
   FROM public.progress_reports_syntheticownerattachment WHERE projection_id=result
  ) THEN RAISE EXCEPTION 'The saved projection is immutable' USING ERRCODE='22023'; END IF;
 ELSE
  INSERT INTO public.progress_reports_syntheticownerattachment(projection_id,image_id)
  SELECT result,unnest(chosen);
 END IF;
 RETURN result;
END
$$;

CREATE FUNCTION public.progress_owner_attachment_list(actor integer,projection_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE items jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF projection_key IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic projection' USING ERRCODE='42501'; END IF;
 PERFORM public.progress_owner_read(actor,projection_key);
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',i.id) ORDER BY i.fixture_code),'[]'::jsonb)
 INTO items
 FROM public.progress_reports_syntheticownertextprojection p
 JOIN public.progress_reports_syntheticownerattachment a ON a.projection_id=p.id
 JOIN public.progress_reports_syntheticfixtureimage i ON i.id=a.image_id AND i.project_id=p.fixture_project_id
 WHERE p.id=projection_key;
 RETURN items;
END
$$;

CREATE FUNCTION public.progress_owner_attachment_bytes(actor integer,projection_key uuid,image_key uuid)
RETURNS bytea LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result bytea;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF projection_key IS NULL OR image_key IS NULL THEN
  RAISE EXCEPTION 'Unavailable synthetic attachment' USING ERRCODE='42501'; END IF;
 PERFORM public.progress_owner_read(actor,projection_key);
 SELECT i.payload INTO result
 FROM public.progress_reports_syntheticownertextprojection p
 JOIN public.progress_reports_syntheticownerattachment a ON a.projection_id=p.id
 JOIN public.progress_reports_syntheticfixtureimage i ON i.id=a.image_id AND i.project_id=p.fixture_project_id
 WHERE p.id=projection_key AND i.id=image_key;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic attachment' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

CREATE TRIGGER progress_preserve_fixture_image BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticfixtureimage
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER progress_preserve_owner_attachment BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticownerattachment
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_syntheticfixtureimage,public.progress_reports_syntheticownerattachment FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_owner_attachment_choices(integer,uuid),
 public.progress_release_owner_projection_images(integer,uuid,text,text,uuid[]),
 public.progress_owner_attachment_list(integer,uuid),public.progress_owner_attachment_bytes(integer,uuid,uuid) FROM PUBLIC;

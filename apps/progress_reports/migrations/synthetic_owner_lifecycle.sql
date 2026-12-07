-- Only a direct correction of the V1 in this bounded fixture. The original
-- publication path still rejects replacements and multiple originals per project.
CREATE FUNCTION public.progress_owner_v2_scope(draft_key uuid)
RETURNS TABLE(draft_id uuid,parent_draft_id uuid,author_scope bigint,project_id uuid,item_id uuid,
 seal_id bigint,prior_id uuid,series_id uuid,current_id uuid,existing_id uuid,original_title text,original_note text)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT d.id,old_d.id,g.id,g.project_id,g.item_id,r.id,old_pub.id,series.id,series.current_projection_id,
        existing.id,r.snapshot_title,r.snapshot_note
 FROM public.progress_reports_syntheticdraft d
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 JOIN public.progress_reports_syntheticdraftreplacement rel ON rel.replacement_id=d.id
 JOIN public.progress_reports_syntheticreviewevent changed ON changed.id=rel.requested_change_id AND changed.kind='CHANGES_REQUESTED'
 JOIN public.progress_reports_syntheticdraft old_d ON old_d.id=changed.draft_id
 JOIN public.progress_reports_syntheticassignment old_g ON old_g.id=old_d.assignment_id
  AND (old_g.project_id,old_g.item_id)=(g.project_id,g.item_id)
 JOIN public.progress_reports_synthetictechnicalreview old_t ON old_t.draft_id=old_d.id
 JOIN public.progress_reports_syntheticinternalapproval old_a ON old_a.review_id=old_t.id
 JOIN public.progress_reports_syntheticpublicationrecord old_r ON old_r.approval_id=old_a.id
 JOIN public.progress_reports_syntheticownertextprojection old_pub ON old_pub.publication_record_id=old_r.id AND old_pub.fixture_project_id=g.project_id
 JOIN public.progress_owner_series_version m ON m.projection_id=old_pub.id AND m.parent_projection_id IS NULL
 JOIN public.progress_owner_series series ON (series.id,series.project_id)=(m.series_id,g.project_id)
 JOIN public.progress_reports_syntheticreviewevent sent ON sent.draft_id=d.id AND sent.kind='SUBMITTED'
 JOIN public.progress_reports_synthetictechnicalreview t ON t.draft_id=d.id
 JOIN public.progress_reports_syntheticinternalapproval a ON a.review_id=t.id
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.approval_id=a.id AND r.attachment_manifest='[]'::jsonb
 LEFT JOIN public.progress_reports_syntheticownertextprojection existing ON existing.publication_record_id=r.id
 WHERE d.id=draft_key
 AND NOT EXISTS (SELECT FROM public.progress_reports_syntheticreviewevent returned
                 WHERE returned.draft_id=d.id AND returned.kind='CHANGES_REQUESTED')
$$;

CREATE OR REPLACE FUNCTION public.progress_owner_anchor_original()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE source_draft uuid; expected record;
BEGIN
 SELECT d.id INTO source_draft
 FROM public.progress_reports_syntheticpublicationrecord r
 JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
 JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
 JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
 JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
 WHERE r.id=NEW.publication_record_id AND g.project_id=NEW.fixture_project_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic projection source' USING ERRCODE='23514'; END IF;
 IF EXISTS (SELECT FROM public.progress_reports_syntheticdraftreplacement WHERE replacement_id=source_draft) THEN
  SELECT * INTO expected FROM public.progress_owner_v2_scope(source_draft);
  IF NOT FOUND OR expected.current_id IS DISTINCT FROM expected.prior_id OR expected.seal_id IS DISTINCT FROM NEW.publication_record_id
  THEN RAISE EXCEPTION 'Unavailable synthetic replacement parent' USING ERRCODE='23514'; END IF;
  INSERT INTO public.progress_owner_series_version(projection_id,series_id,project_id,parent_projection_id)
  VALUES(NEW.id,expected.series_id,expected.project_id,expected.prior_id);
 ELSE
  INSERT INTO public.progress_owner_series(id,project_id) VALUES(NEW.id,NEW.fixture_project_id);
  INSERT INTO public.progress_owner_series_version(projection_id,series_id,project_id)
  VALUES(NEW.id,NEW.id,NEW.fixture_project_id);
  UPDATE public.progress_owner_series SET current_projection_id=NEW.id WHERE id=NEW.id;
 END IF;
 RETURN NEW;
END
$$;

CREATE FUNCTION public.progress_owner_v2_choices(actor integer,draft_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record;
BEGIN
 PERFORM public.progress_fixture_runtime();
 SELECT * INTO src FROM public.progress_owner_v2_scope(draft_key);
 IF NOT FOUND OR src.current_id IS NULL OR src.current_id NOT IN (src.prior_id,coalesce(src.existing_id,src.prior_id))
    OR NOT public.progress_can_register_publication(actor,src.author_scope)
 THEN RAISE EXCEPTION 'Unavailable synthetic replacement' USING ERRCODE='42501'; END IF;
 RETURN coalesce((SELECT jsonb_agg(jsonb_build_object('id',id,'code','V2'))
  FROM public.progress_reports_syntheticprivatev2image WHERE publication_record_id=src.seal_id),'[]'::jsonb);
END
$$;

CREATE FUNCTION public.progress_release_owner_v2(actor integer,draft_key uuid,title_text text,summary_text text,image_key uuid)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; result uuid; old record;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT * INTO src FROM public.progress_owner_v2_scope(draft_key);
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic replacement' USING ERRCODE='42501'; END IF;
 -- The note path locks its draft before the same series. Old and new draft rows
 -- are locked in key order; current is checked again only after the series lock.
 PERFORM FROM public.progress_reports_syntheticdraft d
 WHERE d.id IN (src.draft_id,src.parent_draft_id) ORDER BY d.id FOR UPDATE;
 PERFORM FROM public.projects_project p JOIN public.projects_worknode n ON n.project_id=p.id
 WHERE (p.id,n.id)=(src.project_id,src.item_id) FOR SHARE OF p,n;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticpublicationentitlement e ON e.assignment_id=g.id
 WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(src.project_id,src.item_id) FOR SHARE OF g,e;
 PERFORM FROM public.progress_owner_series series WHERE series.id=src.series_id FOR UPDATE;
 SELECT * INTO src FROM public.progress_owner_v2_scope(draft_key);
 IF NOT FOUND OR src.current_id IS NULL OR src.current_id NOT IN (src.prior_id,coalesce(src.existing_id,src.prior_id))
    OR NOT public.progress_can_register_publication(actor,src.author_scope)
 THEN RAISE EXCEPTION 'Unavailable synthetic replacement' USING ERRCODE='42501'; END IF;
 IF title_text IS NULL OR summary_text IS NULL OR char_length(title_text)>120 OR char_length(summary_text)>800
   OR title_text ~ '^[[:space:]]*$' OR summary_text ~ '^[[:space:]]*$'
   OR title_text IN (src.original_title,src.original_note) OR summary_text IN (src.original_title,src.original_note)
 THEN RAISE EXCEPTION 'Explicit synthetic owner text required' USING ERRCODE='22023'; END IF;
 IF image_key IS NOT NULL AND NOT EXISTS (
  SELECT FROM public.progress_reports_syntheticprivatev2image
  WHERE id=image_key AND publication_record_id=src.seal_id
 ) THEN RAISE EXCEPTION 'Unavailable synthetic replacement image' USING ERRCODE='42501'; END IF;
 IF src.existing_id IS NOT NULL THEN
  SELECT p.released_by_id,p.safe_title,p.safe_summary,i.image_id INTO old
  FROM public.progress_reports_syntheticownertextprojection p
  LEFT JOIN public.progress_reports_syntheticownerreplacementimage i ON i.projection_id=p.id
  WHERE p.id=src.existing_id;
  IF src.current_id=src.existing_id AND (old.released_by_id,old.safe_title,old.safe_summary,old.image_id)
                                        IS NOT DISTINCT FROM (actor,title_text,summary_text,image_key)
  THEN RETURN src.existing_id; END IF;
  RAISE EXCEPTION 'Existing synthetic publication is immutable' USING ERRCODE='22023';
 END IF;
 IF src.current_id IS DISTINCT FROM src.prior_id THEN
  RAISE EXCEPTION 'Unavailable current parent' USING ERRCODE='42501'; END IF;
 result:=gen_random_uuid();
 INSERT INTO public.progress_reports_syntheticownertextprojection
  (id,publication_record_id,fixture_project_id,released_by_id,safe_title,safe_summary,released_at)
 VALUES(result,src.seal_id,src.project_id,actor,title_text,summary_text,clock_timestamp());
 IF image_key IS NOT NULL THEN
  INSERT INTO public.progress_reports_syntheticownerreplacementimage(projection_id,image_id) VALUES(result,image_key);
 END IF;
 UPDATE public.progress_owner_series SET current_projection_id=result WHERE id=src.series_id;
 RETURN result;
END
$$;

CREATE FUNCTION public.progress_owner_withdraw_scope(actor integer,projection_key uuid)
RETURNS TABLE(series_id uuid,draft_id uuid,scope_id bigint,current_id uuid,receipt_id uuid)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT series.id,d.id,g.id,series.current_projection_id,w.id
 FROM public.progress_reports_syntheticownertextprojection pub
 JOIN public.progress_owner_series_version m ON m.projection_id=pub.id
 JOIN public.progress_owner_series series ON (series.id,series.project_id)=(m.series_id,m.project_id)
 JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=pub.publication_record_id
 JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
 JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
 JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
 JOIN public.progress_reports_syntheticassignment src ON src.id=d.assignment_id AND src.project_id=m.project_id
 JOIN public.progress_reports_syntheticassignment g ON (g.project_id,g.item_id)=(src.project_id,src.item_id)
 JOIN public.progress_scope_rows(actor) entitled ON entitled.id=g.id
 JOIN public.progress_reports_syntheticownerwithdrawalentitlement e ON e.assignment_id=g.id AND e.active
 LEFT JOIN public.progress_reports_syntheticownerwithdrawal w ON w.series_id=series.id AND w.projection_id=pub.id AND w.actor_id=actor
 WHERE pub.id=projection_key
 AND (series.current_projection_id=pub.id OR (series.current_projection_id IS NULL AND w.id IS NOT NULL))
$$;

CREATE FUNCTION public.progress_owner_withdraw_list(actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT EXISTS (SELECT FROM public.progress_scope_rows(actor) s
   JOIN public.progress_reports_syntheticownerwithdrawalentitlement e ON e.assignment_id=s.id AND e.active)
 THEN RAISE EXCEPTION 'Unavailable synthetic withdrawal' USING ERRCODE='42501'; END IF;
 RETURN coalesce((
  SELECT jsonb_agg(jsonb_build_object('id',p.id,'title',p.safe_title) ORDER BY p.id)
  FROM public.progress_owner_series s
  JOIN public.progress_reports_syntheticownertextprojection p ON p.id=s.current_projection_id
  WHERE EXISTS (SELECT FROM public.progress_owner_withdraw_scope(actor,p.id))
 ),'[]'::jsonb);
END
$$;

CREATE FUNCTION public.progress_owner_withdraw_view(actor integer,projection_key uuid)
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT EXISTS (SELECT FROM public.progress_owner_withdraw_scope(actor,projection_key)) THEN
  RAISE EXCEPTION 'Unavailable synthetic withdrawal' USING ERRCODE='42501'; END IF;
 RETURN true;
END
$$;

CREATE FUNCTION public.progress_owner_withdraw(actor integer,projection_key uuid,reason_text text)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; result uuid;
BEGIN
 PERFORM public.progress_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT * INTO src FROM public.progress_owner_withdraw_scope(actor,projection_key);
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic withdrawal' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_reports_syntheticdraft WHERE id=src.draft_id FOR UPDATE;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.projects_project p ON p.id=g.project_id
 JOIN public.projects_worknode n ON (n.project_id,n.id)=(g.project_id,g.item_id)
 WHERE g.id=src.scope_id FOR SHARE OF p,n;
 PERFORM FROM public.progress_reports_syntheticassignment g
 JOIN public.progress_reports_syntheticownerwithdrawalentitlement e ON e.assignment_id=g.id
 WHERE g.id=src.scope_id AND g.employee_id=actor AND e.active FOR SHARE OF g,e;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic withdrawal' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.progress_owner_series WHERE id=src.series_id FOR UPDATE;
 SELECT * INTO src FROM public.progress_owner_withdraw_scope(actor,projection_key);
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic withdrawal' USING ERRCODE='42501'; END IF;
 IF reason_text IS NULL OR char_length(reason_text)>400 OR reason_text ~ '^[[:space:]]*$' THEN
  RAISE EXCEPTION 'Give a synthetic withdrawal reason' USING ERRCODE='22023'; END IF;
 IF src.receipt_id IS NOT NULL THEN
  IF EXISTS(SELECT FROM public.progress_reports_syntheticownerwithdrawal WHERE id=src.receipt_id AND reason=reason_text)
  THEN RETURN src.receipt_id; END IF;
  RAISE EXCEPTION 'Existing withdrawal reason is immutable' USING ERRCODE='22023';
 END IF;
 result:=gen_random_uuid();
 INSERT INTO public.progress_reports_syntheticownerwithdrawal(id,series_id,projection_id,actor_id,reason,withdrawn_at)
 VALUES(result,src.series_id,projection_key,actor,reason_text,clock_timestamp());
 UPDATE public.progress_owner_series SET current_projection_id=NULL WHERE id=src.series_id;
 RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION public.progress_owner_attachment_list(actor integer,projection_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF projection_key IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic projection' USING ERRCODE='42501'; END IF;
 PERFORM public.progress_owner_read(actor,projection_key);
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',chosen.id) ORDER BY chosen.code),'[]'::jsonb)
 INTO result FROM (
  SELECT i.id,i.fixture_code AS code FROM public.progress_reports_syntheticownertextprojection p
  JOIN public.progress_reports_syntheticownerattachment a ON a.projection_id=p.id
  JOIN public.progress_reports_syntheticfixtureimage i ON i.id=a.image_id AND i.project_id=p.fixture_project_id
  WHERE p.id=projection_key
  UNION ALL
  SELECT i.id,'V2' FROM public.progress_reports_syntheticownertextprojection p
  JOIN public.progress_reports_syntheticownerreplacementimage a ON a.projection_id=p.id
  JOIN public.progress_reports_syntheticprivatev2image i ON i.id=a.image_id AND i.publication_record_id=p.publication_record_id
  WHERE p.id=projection_key
 ) chosen;
 RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION public.progress_owner_attachment_bytes(actor integer,projection_key uuid,image_key uuid)
RETURNS bytea LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result bytea;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF projection_key IS NULL OR image_key IS NULL THEN
  RAISE EXCEPTION 'Unavailable synthetic attachment' USING ERRCODE='42501'; END IF;
 PERFORM public.progress_owner_read(actor,projection_key);
 SELECT chosen.payload INTO result FROM (
  SELECT i.payload FROM public.progress_reports_syntheticownertextprojection p
  JOIN public.progress_reports_syntheticownerattachment a ON a.projection_id=p.id
  JOIN public.progress_reports_syntheticfixtureimage i ON i.id=a.image_id AND i.project_id=p.fixture_project_id
  WHERE p.id=projection_key AND i.id=image_key
  UNION ALL
  SELECT i.payload FROM public.progress_reports_syntheticownertextprojection p
  JOIN public.progress_reports_syntheticownerreplacementimage a ON a.projection_id=p.id
  JOIN public.progress_reports_syntheticprivatev2image i ON i.id=a.image_id AND i.publication_record_id=p.publication_record_id
  WHERE p.id=projection_key AND i.id=image_key
 ) chosen;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic attachment' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

ALTER TABLE public.progress_owner_series_version
 ADD CONSTRAINT progress_owner_version_series_pair UNIQUE(projection_id,series_id);
ALTER TABLE public.progress_reports_syntheticownerwithdrawal ADD CONSTRAINT progress_owner_withdraw_exact_series
 FOREIGN KEY(projection_id,series_id) REFERENCES public.progress_owner_series_version(projection_id,series_id) ON DELETE RESTRICT;
CREATE TRIGGER progress_preserve_replacement_image BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticownerreplacementimage
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER progress_preserve_withdrawal BEFORE UPDATE OR DELETE ON public.progress_reports_syntheticownerwithdrawal
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON TABLE public.progress_reports_syntheticownerreplacementimage,
 public.progress_reports_syntheticownerwithdrawal,public.progress_reports_syntheticownerwithdrawalentitlement FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_owner_v2_scope(uuid),public.progress_owner_v2_choices(integer,uuid),
 public.progress_release_owner_v2(integer,uuid,text,text,uuid),public.progress_owner_withdraw_scope(integer,uuid),
 public.progress_owner_withdraw_view(integer,uuid),public.progress_owner_withdraw_list(integer),
 public.progress_owner_withdraw(integer,uuid,text) FROM PUBLIC;

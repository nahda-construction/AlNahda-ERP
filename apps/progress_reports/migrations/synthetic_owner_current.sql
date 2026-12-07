-- Sidecars only: never rewrite or remove the immutable projection, seal or draft.
LOCK TABLE public.progress_reports_syntheticownertextprojection IN SHARE ROW EXCLUSIVE MODE;

ALTER TABLE public.progress_reports_syntheticownertextprojection
 ADD CONSTRAINT progress_owner_projection_project_pair UNIQUE (id,fixture_project_id);

CREATE TABLE public.progress_owner_series (
 id uuid PRIMARY KEY,
 project_id uuid NOT NULL REFERENCES public.projects_project(id) ON DELETE RESTRICT,
 current_projection_id uuid,
 UNIQUE(id,project_id),
 FOREIGN KEY(id,project_id)
  REFERENCES public.progress_reports_syntheticownertextprojection(id,fixture_project_id) ON DELETE RESTRICT
);
CREATE TABLE public.progress_owner_series_version (
 projection_id uuid PRIMARY KEY,
 series_id uuid NOT NULL,
 project_id uuid NOT NULL,
 parent_projection_id uuid,
 UNIQUE(projection_id,series_id,project_id),
 FOREIGN KEY(projection_id,project_id)
  REFERENCES public.progress_reports_syntheticownertextprojection(id,fixture_project_id) ON DELETE RESTRICT,
 FOREIGN KEY(series_id,project_id) REFERENCES public.progress_owner_series(id,project_id) ON DELETE RESTRICT,
 FOREIGN KEY(parent_projection_id,series_id,project_id)
  REFERENCES public.progress_owner_series_version(projection_id,series_id,project_id) ON DELETE RESTRICT,
 CHECK ((projection_id=series_id AND parent_projection_id IS NULL)
        OR (projection_id<>series_id AND parent_projection_id IS NOT NULL AND parent_projection_id<>projection_id))
);
ALTER TABLE public.progress_owner_series ADD CONSTRAINT progress_owner_current_exact_series
 FOREIGN KEY(current_projection_id,id,project_id)
 REFERENCES public.progress_owner_series_version(projection_id,series_id,project_id) ON DELETE RESTRICT;

DO $check$
BEGIN
 -- The old release contract allowed initial (non-replacement) V1 only. Refuse
 -- ambiguous old rows rather than guessing their ancestry or losing evidence.
 IF EXISTS (
  SELECT FROM public.progress_reports_syntheticownertextprojection pub
  LEFT JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=pub.publication_record_id
  LEFT JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
  LEFT JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
  LEFT JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
  LEFT JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
  WHERE pub.fixture_project_id IS DISTINCT FROM g.project_id
     OR EXISTS (SELECT FROM public.progress_reports_syntheticdraftreplacement v WHERE v.replacement_id=d.id)
 ) THEN RAISE EXCEPTION 'Cannot infer a unique original synthetic publication' USING ERRCODE='23514'; END IF;
END
$check$;
INSERT INTO public.progress_owner_series(id,project_id)
 SELECT id,fixture_project_id FROM public.progress_reports_syntheticownertextprojection;
INSERT INTO public.progress_owner_series_version(projection_id,series_id,project_id)
 SELECT id,id,fixture_project_id FROM public.progress_reports_syntheticownertextprojection;
UPDATE public.progress_owner_series SET current_projection_id=id;

-- Only the existing V1 insertion still calls into this trigger. No public
-- pointer setter, promotion, deletion or withdrawal is introduced here.
CREATE FUNCTION public.progress_owner_anchor_original()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NOT EXISTS (
  SELECT FROM public.progress_reports_syntheticpublicationrecord r
  JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
  JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
  JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
  JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
  WHERE r.id=NEW.publication_record_id AND g.project_id=NEW.fixture_project_id
  AND NOT EXISTS (SELECT FROM public.progress_reports_syntheticdraftreplacement v WHERE v.replacement_id=d.id)
 ) THEN RAISE EXCEPTION 'Unavailable synthetic original projection' USING ERRCODE='23514'; END IF;
 INSERT INTO public.progress_owner_series(id,project_id) VALUES(NEW.id,NEW.fixture_project_id);
 INSERT INTO public.progress_owner_series_version(projection_id,series_id,project_id)
 VALUES(NEW.id,NEW.id,NEW.fixture_project_id);
 UPDATE public.progress_owner_series SET current_projection_id=NEW.id WHERE id=NEW.id;
 RETURN NEW;
END
$$;
CREATE TRIGGER progress_owner_anchor_original AFTER INSERT ON public.progress_reports_syntheticownertextprojection
 FOR EACH ROW EXECUTE FUNCTION public.progress_owner_anchor_original();

CREATE TRIGGER progress_owner_preserve_series_version BEFORE UPDATE OR DELETE ON public.progress_owner_series_version
 FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE FUNCTION public.progress_owner_preserve_series_identity()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  RAISE EXCEPTION 'Synthetic publication series cannot be deleted' USING ERRCODE='23514';
 END IF;
 IF (NEW.id,NEW.project_id) IS DISTINCT FROM (OLD.id,OLD.project_id) THEN
  RAISE EXCEPTION 'Synthetic publication series identity is immutable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER progress_owner_preserve_series BEFORE UPDATE OR DELETE ON public.progress_owner_series
 FOR EACH ROW EXECUTE FUNCTION public.progress_owner_preserve_series_identity();
REVOKE ALL ON TABLE public.progress_owner_series,public.progress_owner_series_version FROM PUBLIC;
REVOKE ALL ON FUNCTION public.progress_owner_anchor_original(),public.progress_owner_preserve_series_identity() FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.progress_owner_read(actor integer,projection_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.progress_fixture_runtime();
 IF NOT public.progress_owner_allowed(actor,NULL::uuid) THEN
  RAISE EXCEPTION 'Unavailable synthetic owner account' USING ERRCODE='42501'; END IF;
 WITH positive_fields AS (
  SELECT pub.id,pub.safe_title AS title,
    CASE WHEN projection_key IS NOT NULL THEN pub.safe_summary END AS summary
  FROM public.progress_owner_series series
  JOIN public.progress_owner_series_version member ON
   (member.projection_id,member.series_id,member.project_id)=(series.current_projection_id,series.id,series.project_id)
  JOIN public.progress_reports_syntheticownertextprojection pub ON
   (pub.id,pub.fixture_project_id)=(member.projection_id,member.project_id)
  WHERE (projection_key IS NULL OR pub.id=projection_key)
    AND public.progress_owner_allowed(actor,series.project_id)
 )
 SELECT CASE WHEN projection_key IS NULL
  THEN coalesce(jsonb_agg(to_jsonb(positive_fields)-'summary' ORDER BY id),'[]'::jsonb)
  ELSE jsonb_agg(to_jsonb(positive_fields))->0 END INTO result FROM positive_fields;
 IF result IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic owner projection' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

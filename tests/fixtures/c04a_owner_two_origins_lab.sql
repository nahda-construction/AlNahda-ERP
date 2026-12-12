-- Disposable, empty C04 lab only. No change to the existing projection writers.
DO $$
BEGIN
    IF current_database() !~ '^erp_progress_stage_[a-f0-9]{12}$'
       OR current_setting('cluster_name')<>'c04a-'||right(current_database(),12)
       OR current_setting('server_version_num')::integer/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.progress_reports_syntheticdraft)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE TABLE public.c04_scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, project uuid NOT NULL REFERENCES public.projects_project,
    issued timestamptz NOT NULL DEFAULT clock_timestamp(), expires timestamptz NOT NULL,
    CHECK(project=(binding->>'project')::uuid AND expires>issued AND expires-issued<=interval '1 hour')
);
CREATE TABLE public.c04_received (
    owner_id integer NOT NULL REFERENCES public.auth_user,
    projection_id uuid NOT NULL REFERENCES public.progress_reports_syntheticownertextprojection,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(owner_id,projection_id)
);
CREATE TRIGGER c04_fixed BEFORE UPDATE OR DELETE ON public.c04_received
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER c04_pinned BEFORE UPDATE OR DELETE ON public.c04_scope
FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
REVOKE ALL ON public.c04_scope,public.c04_received FROM PUBLIC;

CREATE FUNCTION public.c04_bound(scope_data jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.progress_fixture_runtime();
    RETURN EXISTS(SELECT FROM public.c04_scope c JOIN pg_database d ON d.datname=current_database()
        WHERE c.binding=scope_data AND d.oid=(c.binding->>'oid')::oid AND d.datname=c.binding->>'name'
          AND session_user=c.binding->>'role' AND current_setting('cluster_name')='c04a-'||right(d.datname,12)
          AND inet_server_port()=5432 AND current_setting('server_version_num')::integer/10000=18
          AND clock_timestamp()>=c.issued AND clock_timestamp()<c.expires);
END $$;

CREATE FUNCTION public.c04_release(actor integer,draft_key uuid,title_text text,summary_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    source_row record; sealed jsonb; prior record; projection uuid;
BEGIN
    PERFORM public.progress_fixture_runtime();
    PERFORM public.erp_lock_authorization();
    SELECT g.project_id,g.item_id,c.binding INTO source_row
      FROM public.progress_reports_syntheticdraft d
      JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id
      JOIN public.c04_scope c ON c.project=g.project_id
      WHERE d.id=draft_key FOR UPDATE OF d;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM public.projects_project p JOIN public.projects_worknode n ON n.project_id=p.id
      WHERE (p.id,n.id)=(source_row.project_id,source_row.item_id) FOR SHARE OF p,n;
    PERFORM FROM public.progress_reports_syntheticassignment g
      WHERE (g.project_id,g.item_id)=(source_row.project_id,source_row.item_id) ORDER BY g.id FOR SHARE OF g;
    PERFORM FROM public.progress_reports_syntheticpublicationentitlement e
      JOIN public.progress_reports_syntheticassignment g ON e.assignment_id=g.id
      WHERE g.employee_id=actor AND (g.project_id,g.item_id)=(source_row.project_id,source_row.item_id)
      FOR SHARE OF e;
    IF NOT public.c04_bound(source_row.binding) OR EXISTS(
        SELECT FROM public.progress_reports_syntheticdraftreplacement WHERE replacement_id=draft_key)
    THEN RAISE insufficient_privilege; END IF;

    -- The existing reader invokes progress_can_register_publication for this
    -- exact assignment and joins submission, technical review, approval and seal.
    sealed := public.progress_publication_read(actor,draft_key);
    IF sealed->>'record_id' IS NULL OR sealed->'attachment_manifest' IS DISTINCT FROM '[]'::jsonb
    THEN RAISE insufficient_privilege; END IF;
    -- Only the embedded text predicate is repeated (synthetic_owner_projection.sql).
    IF title_text IS NULL OR summary_text IS NULL OR char_length(title_text)>120 OR char_length(summary_text)>800
       OR title_text ~ '^[[:space:]]*$' OR summary_text ~ '^[[:space:]]*$'
       OR title_text IN (sealed->>'title',sealed->>'note') OR summary_text IN (sealed->>'title',sealed->>'note')
    THEN RAISE invalid_parameter_value; END IF;
    SELECT id,released_by_id,safe_title,safe_summary INTO prior
      FROM public.progress_reports_syntheticownertextprojection
      WHERE publication_record_id=(sealed->>'record_id')::bigint;
    IF FOUND THEN
        IF (prior.released_by_id,prior.safe_title,prior.safe_summary)=(actor,title_text,summary_text)
        THEN RETURN prior.id; END IF;
        RAISE invalid_parameter_value;
    END IF;
    IF (sealed->>'returned')::boolean THEN RAISE insufficient_privilege; END IF;
    -- The original trigger anchors the new series and sets its pointer.
    INSERT INTO public.progress_reports_syntheticownertextprojection
        (id,publication_record_id,fixture_project_id,released_by_id,safe_title,safe_summary,released_at)
        VALUES(gen_random_uuid(),(sealed->>'record_id')::bigint,source_row.project_id,actor,
               title_text,summary_text,clock_timestamp()) RETURNING id INTO projection;
    RETURN projection;
END $$;

CREATE FUNCTION public.c04_receipt(actor integer,projection_key uuid,mark boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE target record;
BEGIN
    PERFORM public.progress_fixture_runtime();
    IF projection_key IS NULL OR mark IS NULL THEN RAISE insufficient_privilege; END IF;
    PERFORM public.erp_lock_authorization();
    SELECT v.series_id,v.project_id,g.item_id,c.binding INTO target
      FROM public.progress_owner_series_version v
      JOIN public.c04_scope c ON c.project=v.project_id
      JOIN public.progress_reports_syntheticownertextprojection p ON p.id=v.projection_id
      JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=p.publication_record_id
      JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
      JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
      JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
      JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id AND g.project_id=v.project_id
      WHERE v.projection_id=projection_key FOR UPDATE OF d;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM public.projects_project p JOIN public.projects_worknode n ON n.project_id=p.id
      JOIN public.progress_reports_syntheticownerprojectgrant g ON g.project_id=p.id
      WHERE (p.id,n.id)=(target.project_id,target.item_id) AND g.owner_id=actor FOR SHARE OF p,n,g;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM public.progress_owner_series WHERE id=target.series_id FOR UPDATE;
    IF NOT public.c04_bound(target.binding) THEN RAISE insufficient_privilege; END IF;
    -- #82 is the sole current/authorized test, including on replay after a wait.
    PERFORM public.progress_owner_read(actor,projection_key);
    IF mark THEN
        INSERT INTO public.c04_received(owner_id,projection_id) VALUES(actor,projection_key)
        ON CONFLICT (owner_id,projection_id) DO NOTHING;
    END IF;
    RETURN EXISTS(SELECT FROM public.c04_received WHERE owner_id=actor AND projection_id=projection_key);
END $$;
REVOKE ALL ON FUNCTION public.c04_bound(jsonb),public.c04_release(integer,uuid,text,text),
    public.c04_receipt(integer,uuid,boolean) FROM PUBLIC;

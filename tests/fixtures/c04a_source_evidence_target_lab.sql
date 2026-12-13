-- Owner bootstrap on the empty #175 fixture only. The offline verifier imports
-- an already authenticated certificate, never its private key.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.c04_scope c JOIN pg_database d ON d.datname=current_database()
        WHERE current_database() ~ '^erp_progress_stage_[a-f0-9]{12}$'
          AND c.binding->>'name'=d.datname AND (c.binding->>'oid')::oid=d.oid
          AND session_user=pg_get_userbyid(d.datdba) AND c.expires>clock_timestamp()
          AND current_setting('cluster_name')='c04a-'||right(d.datname,12)
          AND current_setting('server_version_num')::int/10000=18
          AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432)
        OR EXISTS(SELECT FROM public.progress_reports_syntheticdraft)
    THEN RAISE insufficient_privilege; END IF;
END $$;
CREATE SCHEMA ev;
REVOKE ALL ON SCHEMA ev FROM PUBLIC;
CREATE TABLE ev.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    target jsonb NOT NULL, raw bytea NOT NULL, signature bytea NOT NULL CHECK(length(signature)=64),
    key_hash text NOT NULL, fingerprint text NOT NULL CHECK(fingerprint=encode(sha256(raw),'hex')),
    round_key text NOT NULL,
    admitted timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE ev.mapping (
    assignment bigint PRIMARY KEY REFERENCES public.progress_reports_syntheticassignment,
    project uuid NOT NULL REFERENCES public.projects_project, item uuid UNIQUE NOT NULL REFERENCES public.projects_worknode,
    logical text UNIQUE NOT NULL CHECK(logical IN ('A','B')),
    line_id uuid UNIQUE NOT NULL, author integer NOT NULL REFERENCES public.auth_user
);
CREATE TABLE ev.link (
    draft uuid PRIMARY KEY REFERENCES public.progress_reports_syntheticdraft,
    parent uuid UNIQUE REFERENCES ev.link,
    assignment bigint NOT NULL REFERENCES ev.mapping,
    line_id uuid NOT NULL REFERENCES ev.mapping(line_id),
    fingerprint text NOT NULL, bound_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX first_use ON ev.link(assignment) WHERE parent IS NULL;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['anchor','mapping','link'] LOOP
        EXECUTE format('CREATE TRIGGER fixed BEFORE UPDATE OR DELETE ON ev.%I
            FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft()',t);
    END LOOP;
END $$;

-- Disposable negative control. Only the fixture owner can suspend a binding.
CREATE TABLE ev.hold(assignment bigint PRIMARY KEY REFERENCES ev.mapping);
CREATE VIEW ev.valid AS
SELECT m.*,a.fingerprint,c->>'revision' AS revision,row_data,
       (c#>>'{period,0}')::date AS first_day,(c#>>'{period,1}')::date AS last_day
FROM ev.anchor a CROSS JOIN LATERAL (SELECT convert_from(a.raw,'UTF8')::jsonb AS c) cert
CROSS JOIN LATERAL jsonb_array_elements(c->'lines') row_data
JOIN ev.mapping m ON m.line_id=(row_data->>'id')::uuid AND m.logical=row_data->>'key'
JOIN public.progress_reports_syntheticassignment g ON g.id=m.assignment AND g.active
    AND (m.project,m.item,m.author)=(g.project_id,g.item_id,g.employee_id)
JOIN public.projects_project p ON p.id=m.project AND p.status='ACTIVE'
JOIN public.projects_worknode w ON w.id=m.item AND w.project_id=m.project AND w.status='ACTIVE'
    AND w.node_type='ITEM' AND w.code='SYN-REPORT-'||m.logical
    AND (w.unit='' OR w.unit=row_data->>'unit')
JOIN LATERAL public.progress_scope_rows(m.author) access ON access.id=g.id
WHERE NOT EXISTS(SELECT FROM ev.hold WHERE assignment=m.assignment)
  AND public.c04_bound(a.target) AND a.target->>'project'=p.id::text AND p.code=c->>'project_key'
  AND c->>'round'=a.round_key AND c->>'number'='2' AND c->>'status'='decide'
  AND row_data->>'verification' IS NOT NULL AND row_data->>'measurement' IS NOT NULL
  AND row_data->>'unit'=CASE m.logical WHEN 'A' THEN 'm²' ELSE 'م ط' END
  AND to_timestamp((c->>'issued')::float8)<=a.admitted
  AND clock_timestamp()<to_timestamp((c->>'expires')::float8);

CREATE FUNCTION public.ev_bound(hash text) RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS(SELECT FROM ev.anchor a WHERE a.fingerprint=hash AND public.c04_bound(a.target)
        AND clock_timestamp()<to_timestamp((convert_from(a.raw,'UTF8')::jsonb->>'expires')::float8))
$$;

-- Use #68 for the actual draft and #83's predecessor for the real change.
-- Only this wrapper may invoke those two save functions in the lab.
CREATE FUNCTION public.ev_save(who integer,scope_id bigint,first_on date,last_on date,title_text text,
    note_text text,original uuid,hash text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src ev.valid; saved uuid; prior public.progress_reports_syntheticdraft;
BEGIN
    PERFORM public.erp_lock_authorization();
    IF original IS NOT NULL THEN
        SELECT d.assignment_id,d.first_date,d.last_date INTO scope_id,first_on,last_on
        FROM ev.link l JOIN public.progress_reports_syntheticdraft d ON d.id=l.draft
        WHERE l.draft=original AND l.fingerprint=hash AND l.parent IS NULL FOR UPDATE OF d;
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    END IF;
    PERFORM FROM public.progress_reports_syntheticassignment g
      JOIN public.projects_project p ON p.id=g.project_id
      JOIN public.projects_worknode w ON w.id=g.item_id AND w.project_id=p.id
      WHERE g.id=scope_id FOR SHARE OF p,w,g;
    SELECT * INTO src FROM ev.valid WHERE assignment=scope_id AND author=who AND fingerprint=hash
        AND first_day=first_on AND last_day=last_on;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    IF original IS NULL THEN
        SELECT d.* INTO prior FROM ev.link e JOIN public.progress_reports_syntheticdraft d ON d.id=e.draft
          WHERE e.assignment=scope_id AND e.parent IS NULL AND e.line_id=src.line_id;
        IF FOUND THEN
            IF (prior.title,prior.note) IS DISTINCT FROM (title_text,note_text) THEN RAISE invalid_parameter_value; END IF;
            RETURN prior.id;
        END IF;
        saved:=public.progress_save_draft(who,scope_id,first_on,last_on,title_text,note_text);
    ELSE
        saved:=public.progress_save_replacement(who,original,title_text,note_text);
    END IF;
    IF NOT EXISTS(SELECT FROM ev.valid WHERE assignment=scope_id AND line_id=src.line_id)
    THEN RAISE insufficient_privilege; END IF;
    INSERT INTO ev.link(draft,parent,assignment,line_id,fingerprint)
      VALUES(saved,original,scope_id,src.line_id,hash) ON CONFLICT(draft) DO NOTHING;
    IF NOT EXISTS(SELECT FROM ev.link WHERE draft=saved AND parent IS NOT DISTINCT FROM original
                  AND assignment=scope_id AND line_id=src.line_id AND fingerprint=hash)
    THEN RAISE insufficient_privilege; END IF;
    RETURN saved;
END $$;

CREATE VIEW ev.bound AS
SELECT d.id,v.* FROM public.progress_reports_syntheticdraft d JOIN ev.link l ON l.draft=d.id
JOIN ev.valid v ON v.assignment=l.assignment AND v.assignment=d.assignment_id
    AND v.line_id=l.line_id AND v.fingerprint=l.fingerprint
    AND (v.first_day,v.last_day)=(d.first_date,d.last_date);

CREATE FUNCTION public.ev_info(who integer,k uuid,mode text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
    CASE mode
        WHEN 'detail' THEN PERFORM public.progress_internal_approval_read(who,k,false);
        WHEN 'review_detail' THEN PERFORM public.progress_technical_review_read(who,k,true);
        WHEN 'approval_detail' THEN PERFORM public.progress_internal_approval_read(who,k,true);
        WHEN 'publication_detail' THEN PERFORM public.progress_publication_read(who,k);
        ELSE RAISE insufficient_privilege;
    END CASE;
    SELECT jsonb_build_object('revision',revision,'line',line_id,'quantity',row_data->>'quantity',
        'unit',row_data->>'unit','reference',row_data->>'reference','digest',row_data->>'digest') INTO result
    FROM ev.bound WHERE id=k;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    RETURN result;
END $$;

-- Defense across the existing submit/review/approval/seal/release entry points.
CREATE FUNCTION ev.guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE k uuid;
BEGIN
    CASE TG_TABLE_NAME
        WHEN 'progress_reports_syntheticinternalapproval' THEN
            SELECT draft_id INTO k FROM public.progress_reports_synthetictechnicalreview WHERE id=NEW.review_id;
        WHEN 'progress_reports_syntheticpublicationrecord' THEN
            SELECT t.draft_id INTO k FROM public.progress_reports_syntheticinternalapproval a
            JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id WHERE a.id=NEW.approval_id;
        WHEN 'progress_reports_syntheticownertextprojection' THEN
            SELECT t.draft_id INTO k FROM public.progress_reports_syntheticpublicationrecord r
            JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
            JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id WHERE r.id=NEW.publication_record_id;
        ELSE k:=NEW.draft_id;
    END CASE;
    IF NOT EXISTS(SELECT FROM ev.bound WHERE id=k) THEN RAISE insufficient_privilege; END IF;
    IF TG_TABLE_NAME='progress_reports_syntheticownertextprojection' THEN
        -- Only the pre-reviewed #175 sample captions, including on replacement.
        IF NOT EXISTS(SELECT FROM ev.bound b JOIN ev.link l ON b.id=l.draft WHERE b.id=k
            AND NEW.safe_title='تقرير '||b.logical||CASE WHEN l.parent IS NULL THEN '1' ELSE '2' END
            AND NEW.safe_summary='نص آمن '||b.logical||CASE WHEN l.parent IS NULL THEN '1' ELSE '2' END)
        THEN RAISE invalid_parameter_value; END IF;
    END IF;
    RETURN NEW;
END $$;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['reviewevent','technicalreview','internalapproval','publicationrecord','ownertextprojection']
    LOOP EXECUTE format('CREATE TRIGGER evidence BEFORE INSERT ON public.progress_reports_synthetic%s
        FOR EACH ROW EXECUTE FUNCTION ev.guard()',t); END LOOP;
END $$;
REVOKE ALL ON FUNCTION public.ev_bound,public.ev_info,public.ev_save,ev.guard FROM PUBLIC;

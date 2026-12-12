-- Installed only by the isolated C04-B runner after the original #175 setup.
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

CREATE SCHEMA cf;
REVOKE ALL ON SCHEMA cf FROM PUBLIC;
CREATE TABLE cf.duty (
    task text PRIMARY KEY CHECK(task IN ('assign','reply','publish','change')),
    assignment bigint UNIQUE NOT NULL REFERENCES public.progress_reports_syntheticassignment,
    active boolean NOT NULL DEFAULT true
);
CREATE TRIGGER serialize BEFORE UPDATE OR INSERT OR DELETE ON cf.duty
    FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TABLE cf.followup (
    note uuid PRIMARY KEY REFERENCES public.progress_reports_syntheticownernotereceipt,
    owner_id integer NOT NULL REFERENCES public.auth_user,
    projection uuid NOT NULL, project uuid NOT NULL,
    draft uuid NOT NULL REFERENCES public.progress_reports_syntheticdraft,
    responsible bigint NOT NULL REFERENCES public.progress_reports_syntheticassignment,
    FOREIGN KEY(projection,project) REFERENCES public.progress_reports_syntheticownertextprojection(id,fixture_project_id)
);
CREATE TABLE cf.event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), note uuid NOT NULL REFERENCES cf.followup,
    action text NOT NULL CHECK(action IN ('assign','reply','close','publish','change')),
    actor integer NOT NULL REFERENCES public.auth_user,
    at_time timestamptz NOT NULL DEFAULT clock_timestamp(), body text NOT NULL,
    change_id bigint UNIQUE REFERENCES public.progress_reports_syntheticreviewevent,
    UNIQUE(note,action), CHECK((action='change')=(change_id IS NOT NULL)),
    CHECK(CASE WHEN action IN ('assign','close') THEN body=''
        WHEN action='publish' THEN body='تمت مراجعة الملاحظة وسيصحح وصف البند.'
        ELSE length(body)<=240 AND body !~ '^[[:space:]]*$' END)
);
CREATE TRIGGER immutable_row BEFORE UPDATE OR DELETE ON cf.followup
    FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();
CREATE TRIGGER immutable_row BEFORE UPDATE OR DELETE ON cf.event
    FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft();

CREATE FUNCTION public.c04b_bound(b jsonb) RETURNS boolean LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog AS $$
    SELECT public.c04_bound(b-'item') AND EXISTS (
        SELECT FROM cf.duty r JOIN public.progress_reports_syntheticassignment g ON g.id=r.assignment
        WHERE r.task='reply' AND g.project_id=(b->>'project')::uuid AND g.item_id=(b->>'item')::uuid)
$$;

-- Narrow to the single commissioned item and the actual #80 -> seal -> draft chain.
CREATE VIEW cf.source AS
SELECT n.id AS note,n.owner_id,n.projection_id AS projection,n.note AS content,n.received_at,
       v.series_id,v.project_id AS project,d.id AS draft,g.item_id AS item,g.id AS author,
       c.binding,r.id AS seal
FROM public.progress_reports_syntheticownernotereceipt n
JOIN public.progress_owner_series_version v ON v.projection_id=n.projection_id AND v.parent_projection_id IS NULL
JOIN public.c04_scope c ON c.project=v.project_id
JOIN public.progress_reports_syntheticownertextprojection p ON p.id=n.projection_id
JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=p.publication_record_id
JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id AND g.project_id=v.project_id
JOIN cf.duty responsible ON responsible.assignment=g.id AND responsible.task='reply';

CREATE VIEW cf.rights AS
SELECT x.task,g.employee_id AS actor,g.id AS assignment,g.project_id,g.item_id,u.username
FROM cf.duty x JOIN public.progress_reports_syntheticassignment g ON g.id=x.assignment
JOIN public.auth_user u ON u.id=g.employee_id
JOIN LATERAL public.progress_scope_rows(g.employee_id) allowed ON allowed.id=g.id WHERE x.active;

CREATE FUNCTION cf.role_for(who integer,s cf.source) RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT r.task FROM cf.rights r WHERE r.actor=who AND (r.project_id,r.item_id)=(s.project,s.item)
       AND CASE r.task WHEN 'assign' THEN public.progress_can_register_publication(who,s.author)
          WHEN 'change' THEN public.progress_can_review(who,s.author)
          WHEN 'reply' THEN r.assignment=s.author ELSE true END
$$;

CREATE FUNCTION public.c04b_inbox(who integer) RETURNS jsonb LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object('draft',s.draft,'note',s.note) ORDER BY s.received_at),'[]')
    FROM cf.source s JOIN cf.followup f ON f.note=s.note
    WHERE public.c04_bound(s.binding) AND cf.role_for(who,s) IS NOT NULL
$$;

CREATE FUNCTION public.c04b_staff(who integer,draft_key uuid,note_key uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s cf.source; duty text; detail jsonb; worker text; history jsonb; done text[]; choices text[]:='{}';
BEGIN
    SELECT * INTO s FROM cf.source WHERE draft=draft_key AND note=note_key;
    IF NOT FOUND OR NOT public.c04_bound(s.binding) THEN RAISE insufficient_privilege; END IF;
    duty:=cf.role_for(who,s);
    IF duty IS NULL THEN RAISE insufficient_privilege; END IF;
    IF duty='assign' THEN
        -- Pick the exact record exposed by #93. No posted owner, text or timestamp.
        SELECT x INTO detail FROM jsonb_array_elements(
            public.progress_publication_read(who,draft_key)->'owner_notes') x
            WHERE (x->>'id')::uuid=note_key;
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    ELSE
        IF NOT EXISTS(SELECT FROM cf.followup WHERE note=s.note AND responsible=s.author)
        THEN RAISE insufficient_privilege; END IF;
        detail:=jsonb_build_object('id',s.note,'text',s.content,'received_at',s.received_at);
    END IF;
    SELECT u.username INTO worker FROM public.progress_reports_syntheticassignment g
        JOIN public.auth_user u ON u.id=g.employee_id WHERE g.id=s.author;
    SELECT coalesce(jsonb_agg(jsonb_build_object('action',e.action,'actor',u.username,'at',e.at_time,
        'body',e.body) ORDER BY e.at_time),'[]'),coalesce(array_agg(e.action),'{}')
    INTO history,done FROM cf.event e JOIN public.auth_user u ON u.id=e.actor WHERE e.note=note_key;
    IF duty='assign' AND NOT ('assign'=ANY(done)) THEN choices:=ARRAY['assign'];
    ELSIF duty='assign' AND 'reply'=ANY(done) AND NOT ('close'=ANY(done)) THEN choices:=ARRAY['close'];
    ELSIF duty='reply' AND NOT ('reply'=ANY(done)) THEN choices:=ARRAY['reply'];
    ELSIF duty IN ('publish','change') AND 'close'=ANY(done) AND NOT (duty=ANY(done)) THEN choices:=ARRAY[duty];
    END IF;
    RETURN jsonb_build_object('note',detail,'responsible',worker,'events',history,'actions',choices);
END $$;

-- Follow #83's lock order. Never infer currency from the historical receipt.
CREATE FUNCTION cf.fence(p uuid,who integer) RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE src record;
BEGIN
    PERFORM public.erp_lock_authorization();
    SELECT d.id,g.project_id,g.item_id,v.series_id,c.binding INTO src
      FROM public.progress_owner_series_version v JOIN public.c04_scope c ON c.project=v.project_id
      JOIN public.progress_reports_syntheticownertextprojection pub ON pub.id=v.projection_id
      JOIN public.progress_reports_syntheticpublicationrecord r ON r.id=pub.publication_record_id
      JOIN public.progress_reports_syntheticinternalapproval a ON a.id=r.approval_id
      JOIN public.progress_reports_synthetictechnicalreview t ON t.id=a.review_id
      JOIN public.progress_reports_syntheticdraft d ON d.id=t.draft_id
      JOIN public.progress_reports_syntheticassignment g ON g.id=d.assignment_id AND g.project_id=v.project_id
      WHERE pub.id=p FOR UPDATE OF d;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM public.projects_project pr JOIN public.projects_worknode n ON n.project_id=pr.id
       WHERE (pr.id,n.id)=(src.project_id,src.item_id) FOR SHARE OF pr,n;
    PERFORM FROM public.progress_reports_syntheticownerprojectgrant g
       WHERE g.owner_id=who AND g.project_id=src.project_id FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM public.progress_reports_syntheticassignment g
       WHERE (g.project_id,g.item_id)=(src.project_id,src.item_id) ORDER BY g.id FOR SHARE;
    PERFORM FROM public.progress_reports_syntheticpublicationentitlement e
       JOIN cf.duty x ON x.assignment=e.assignment_id FOR SHARE OF e;
    PERFORM FROM public.progress_owner_series WHERE id=src.series_id FOR UPDATE;
    PERFORM FROM cf.followup WHERE projection=p ORDER BY note FOR UPDATE;
    IF NOT public.c04_bound(src.binding) THEN RAISE insufficient_privilege; END IF;
    PERFORM public.progress_owner_read(who,p);
END $$;

CREATE FUNCTION public.c04b_visible(who integer,p uuid) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
BEGIN
    PERFORM cf.fence(p,who);
    RETURN (SELECT e.body FROM cf.followup f JOIN cf.event e ON e.note=f.note AND e.action='publish'
      JOIN cf.source s ON s.note=f.note AND s.owner_id=f.owner_id AND s.projection=f.projection
      WHERE f.projection=p AND f.owner_id=who ORDER BY e.at_time DESC LIMIT 1);
END $$;

CREATE FUNCTION public.c04b_act(who integer,draft_key uuid,note_key uuid,op text,value_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s cf.source; ctx jsonb; prior cf.event; change_key bigint; result uuid;
BEGIN
    SELECT * INTO s FROM cf.source WHERE note=note_key AND draft=draft_key;
    IF NOT FOUND OR cf.role_for(who,s) IS DISTINCT FROM
       (CASE WHEN op='close' THEN 'assign' ELSE op END) OR op IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM cf.fence(s.projection,s.owner_id);
    ctx:=public.c04b_staff(who,draft_key,note_key);
    SELECT * INTO prior FROM cf.event WHERE note=note_key AND action=op;
    IF FOUND THEN
        IF prior.actor=who AND prior.body=value_text THEN RETURN prior.id; END IF;
        RAISE serialization_failure;
    END IF;
    IF NOT (ctx->'actions' ? op) THEN RAISE serialization_failure; END IF;
    IF value_text IS NULL OR (op IN ('assign','close') AND value_text<>'')
       OR (op IN ('reply','change') AND (length(value_text)>240 OR value_text ~ '^[[:space:]]*$'))
       OR (op='publish' AND value_text<>'تمت مراجعة الملاحظة وسيصحح وصف البند.')
    THEN RAISE invalid_parameter_value; END IF;
    IF op='assign' THEN
        IF NOT EXISTS(SELECT FROM cf.rights WHERE assignment=s.author AND task='reply')
        THEN RAISE insufficient_privilege; END IF;
        INSERT INTO cf.followup VALUES(s.note,s.owner_id,s.projection,s.project,s.draft,s.author);
    ELSIF op='change' THEN
        IF EXISTS(SELECT FROM public.progress_reports_syntheticreviewevent
                  WHERE draft_id=draft_key AND kind='CHANGES_REQUESTED') THEN RAISE serialization_failure; END IF;
        change_key:=public.progress_review_write(who,draft_key,'CHANGES_REQUESTED',value_text);
    END IF;
    INSERT INTO cf.event(note,action,actor,body,change_id)
        VALUES(note_key,op,who,value_text,change_key) RETURNING id INTO result;
    RETURN result;
END $$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA cf FROM PUBLIC;
REVOKE ALL ON FUNCTION public.c04b_bound(jsonb),public.c04b_inbox(integer),
    public.c04b_staff(integer,uuid,uuid),public.c04b_visible(integer,uuid),
    public.c04b_act(integer,uuid,uuid,text,text) FROM PUBLIC;

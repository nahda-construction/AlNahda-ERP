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

-- Only after #177 has commissioned the named staff and owner in this empty lab.
CREATE TABLE cf.file_scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    owner_id integer NOT NULL REFERENCES public.auth_user,
    image uuid UNIQUE NOT NULL REFERENCES public.progress_reports_syntheticfixtureimage,
    digest text NOT NULL
);
-- First original #80 receipt by the commissioned author on A1. This only
-- restricts file selection. It is not a follow-up or a publication.
CREATE TABLE cf.candidate (
    image uuid PRIMARY KEY REFERENCES cf.file_scope(image),
    note uuid UNIQUE NOT NULL REFERENCES public.progress_reports_syntheticownernotereceipt
);
CREATE FUNCTION cf.pin_candidate() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO cf.candidate(image,note)
        SELECT f.image,s.note FROM cf.source s JOIN cf.file_scope f ON f.owner_id=s.owner_id
        JOIN public.progress_reports_syntheticfixtureimage i ON i.id=f.image AND i.project_id=s.project
        WHERE s.note=NEW.id AND public.c04_bound(s.binding)
        ON CONFLICT(image) DO NOTHING;
    RETURN NULL;
END $$;
CREATE TRIGGER note_candidate AFTER INSERT ON public.progress_reports_syntheticownernotereceipt
FOR EACH ROW EXECUTE FUNCTION cf.pin_candidate();

CREATE TABLE cf.disclosure (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    note uuid NOT NULL UNIQUE REFERENCES cf.followup,
    reply uuid NOT NULL UNIQUE REFERENCES cf.event,
    projection uuid NOT NULL, project uuid NOT NULL, series uuid NOT NULL REFERENCES public.progress_owner_series,
    owner_id integer NOT NULL REFERENCES public.auth_user,
    manager integer NOT NULL REFERENCES public.auth_user,
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    excerpt text NOT NULL CHECK(excerpt IN ('سيُصحّح وصف البند في إصدار مستقل.', 'تمت مراجعة ترتيب مراحل التنفيذ.')),
    image uuid UNIQUE REFERENCES cf.candidate(image),
    digest text, CHECK((image IS NULL)=(digest IS NULL)),
    FOREIGN KEY(projection,project) REFERENCES public.progress_reports_syntheticownertextprojection(id,fixture_project_id)
);
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['file_scope','candidate','disclosure'] LOOP
        EXECUTE format('CREATE TRIGGER fixed BEFORE UPDATE OR DELETE ON cf.%I
            FOR EACH ROW EXECUTE FUNCTION public.progress_freeze_draft()',t);
    END LOOP;
END $$;

-- Never allow the reserved source to enter the general #82 selection.
CREATE FUNCTION cf.private_only() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM cf.file_scope WHERE image=NEW.image_id) THEN RAISE check_violation; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER reserved BEFORE INSERT OR UPDATE ON public.progress_reports_syntheticownerattachment
FOR EACH ROW EXECUTE FUNCTION cf.private_only();

CREATE VIEW cf.available_file AS
SELECT c.note,f.owner_id,f.image,f.digest,i.project_id,i.payload
FROM cf.candidate c JOIN cf.file_scope f USING(image)
JOIN public.progress_reports_syntheticfixtureimage i ON i.id=f.image
WHERE encode(sha256(i.payload),'hex')=f.digest AND i.fixture_code='A-01'
  AND NOT EXISTS(SELECT FROM public.progress_reports_syntheticownerattachment WHERE image_id=i.id);

-- Preserve #177's internal event path. Its single fixed publication endpoint
-- and latest-reply reader are not executable by this lab's web connection.
CREATE FUNCTION public.nf_internal(who integer,d uuid,n uuid,op text,body text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF op NOT IN ('assign','reply','close','change') THEN RAISE insufficient_privilege; END IF;
    RETURN public.c04b_act(who,d,n,op,body);
END $$;

CREATE FUNCTION public.nf_case(who integer,d uuid,n uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ctx jsonb; s cf.source; published cf.disclosure;
BEGIN
    ctx:=public.c04b_staff(who,d,n);
    SELECT * INTO STRICT s FROM cf.source WHERE note=n AND draft=d;
    IF ctx->'actions' ? 'publish' AND NOT EXISTS(SELECT FROM cf.disclosure WHERE note=n) THEN
        PERFORM cf.fence(s.projection,s.owner_id);
        ctx:=public.c04b_staff(who,d,n);
    END IF;
    SELECT * INTO published FROM cf.disclosure WHERE note=n;
    IF FOUND THEN
        RETURN ctx || jsonb_build_object('actions',(ctx->'actions')-'publish','published',to_jsonb(published));
    END IF;
    IF ctx->'actions' ? 'publish' THEN
        RETURN ctx || jsonb_build_object('projection',s.projection,
            'reply',(SELECT id FROM cf.event WHERE note=n AND action='reply'),
            'image',(SELECT image FROM cf.available_file WHERE note=n AND owner_id=s.owner_id AND project_id=s.project));
    END IF;
    RETURN ctx;
END $$;

CREATE FUNCTION public.nf_publish(who integer,d uuid,n uuid,p uuid,r uuid,body text,picture uuid)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s cf.source; prior cf.disclosure; result uuid; fingerprint text;
BEGIN
    SELECT * INTO s FROM cf.source WHERE note=n AND draft=d AND projection=p;
    IF NOT FOUND OR cf.role_for(who,s) IS DISTINCT FROM 'publish' THEN RAISE insufficient_privilege; END IF;
    PERFORM cf.fence(p,s.owner_id);
    IF NOT (public.c04b_staff(who,d,n)->'actions' ? 'publish')
        OR NOT EXISTS(SELECT FROM cf.event WHERE note=n AND id=r AND action='reply')
    THEN RAISE insufficient_privilege; END IF;
    IF picture IS NOT NULL THEN
        SELECT digest INTO fingerprint FROM cf.available_file
            WHERE note=n AND image=picture AND owner_id=s.owner_id AND project_id=s.project;
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    END IF;
    SELECT * INTO prior FROM cf.disclosure WHERE note=n;
    IF FOUND THEN
        IF (prior.manager,prior.reply,prior.excerpt,prior.image,prior.digest)
            IS DISTINCT FROM (who,r,body,picture,fingerprint) THEN RAISE serialization_failure; END IF;
        RETURN prior.id;
    END IF;
    INSERT INTO cf.disclosure(note,reply,projection,project,series,owner_id,manager,excerpt,image,digest)
        VALUES(n,r,p,s.project,s.series_id,s.owner_id,who,body,picture,fingerprint) RETURNING id INTO result;
    RETURN result;
END $$;

CREATE VIEW cf.linked AS
SELECT d.note,d.projection,d.owner_id,d.excerpt,f.image,f.payload
FROM cf.disclosure d JOIN cf.source s ON (s.note,s.projection,s.owner_id,s.series_id,s.project)
    =(d.note,d.projection,d.owner_id,d.series,d.project)
JOIN cf.event e ON e.id=d.reply AND e.note=d.note AND e.action='reply'
LEFT JOIN cf.available_file f ON (f.note,f.image,f.owner_id,f.project_id,f.digest)
    =(d.note,d.image,d.owner_id,d.project,d.digest);

CREATE FUNCTION public.nf_replies(who integer,p uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM cf.fence(p,who);
    RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('note',note,'text',excerpt,'image',image)
        ORDER BY note),'[]') FROM cf.linked WHERE owner_id=who AND projection=p);
END $$;

CREATE FUNCTION public.nf_download(who integer,p uuid,n uuid,picture uuid) RETURNS bytea
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE content bytea;
BEGIN
    PERFORM cf.fence(p,who);
    SELECT payload INTO content FROM cf.linked WHERE owner_id=who AND projection=p AND note=n AND image=picture;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    RETURN content;
END $$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA cf FROM PUBLIC;
REVOKE ALL ON FUNCTION public.nf_case,public.nf_internal,public.nf_publish,public.nf_replies,public.nf_download FROM PUBLIC;

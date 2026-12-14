CREATE TABLE cb_archive(body bytea NOT NULL, stamp text PRIMARY KEY CHECK(encode(sha256(body),'hex')=stamp));
CREATE TABLE cb_basis(rev int PRIMARY KEY,body bytea NOT NULL,stamp text UNIQUE NOT NULL,
                      enabled boolean NOT NULL DEFAULT true);
CREATE TABLE cb_event(
 rev int REFERENCES cb_basis, phase text CHECK(phase IN ('prepare','approve')),
 actor int NOT NULL REFERENCES auth_user, body bytea NOT NULL,
 stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
 receipt uuid UNIQUE NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(rev,phase));
CREATE TABLE cb_request(token uuid PRIMARY KEY, signature text NOT NULL, receipt uuid NOT NULL REFERENCES cb_event(receipt));

CREATE FUNCTION cb_lock() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.erp_lock_authorization();
 PERFORM pg_advisory_xact_lock(502,1);
 PERFORM rev FROM public.cb_basis ORDER BY rev FOR SHARE;
END $$;
CREATE FUNCTION cb_record(r int,step text,who int,raw bytea,ref uuid,k uuid,sig text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src jsonb; x jsonb:=convert_from(raw,'UTF8')::jsonb; base text;
BEGIN
 PERFORM public.cb_lock();
 SELECT convert_from(body,'UTF8')::jsonb,stamp INTO STRICT src,base FROM public.cb_basis WHERE rev=r AND enabled;
 IF step='approve' THEN
    PERFORM public.cst_authorize((src->>'project')::uuid,who,ARRAY['MANAGER'],'cost_approve_allocate');
    IF NOT EXISTS(SELECT FROM public.cb_event e WHERE e.rev=r AND e.phase='prepare'
         AND e.actor<>who AND e.stamp=x->>'prior'
         AND (convert_from(e.body,'UTF8')::jsonb)->'report'=x->'report')
    THEN RAISE EXCEPTION 'review mismatch'; END IF;
 ELSIF step='prepare' THEN
    PERFORM public.cst_authorize((src->>'project')::uuid,who,ARRAY['OPERATOR'],'cost_prepare');
 ELSE RAISE EXCEPTION 'phase'; END IF;
 IF x->>'source' IS DISTINCT FROM base OR x->>'receipt' IS DISTINCT FROM ref::text
    OR x->>'actor' IS DISTINCT FROM who::text OR x->>'phase' IS DISTINCT FROM step
    OR src->>(CASE WHEN step='approve' THEN 'manager' ELSE 'maker' END) IS DISTINCT FROM who::text
    OR coalesce(length(btrim(x->>'reason')),0) NOT BETWEEN 1 AND 200
 THEN RAISE EXCEPTION 'invalid witness'; END IF;
 IF NOT EXISTS(SELECT FROM public.cb_event WHERE receipt=ref AND rev=r AND phase=step AND body=raw) THEN
    IF r<>1+coalesce((SELECT max(rev) FROM public.cb_event WHERE phase='approve'),0)
    THEN RAISE EXCEPTION 'stale'; END IF;
    INSERT INTO public.cb_event(rev,phase,actor,body,receipt) VALUES(r,step,who,raw,ref);
 END IF;
 INSERT INTO public.cb_request VALUES(k,sig,ref);
END $$;
REVOKE ALL ON FUNCTION cb_lock(),cb_record(int,text,int,bytea,uuid,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cb_lock(),cb_record(int,text,int,bytea,uuid,uuid,text) TO valuation_web;
GRANT SELECT ON cb_archive,cb_event,cb_request,cb_basis TO valuation_web;

-- Independent source universes. No insert/update privileges for the browser.
CREATE TABLE cb_fact (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 project uuid NOT NULL REFERENCES projects_project,
 origin text UNIQUE NOT NULL,
 body bytea NOT NULL, stamp text UNIQUE NOT NULL CHECK(encode(sha256(body),'hex')=stamp)
);
GRANT SELECT ON cb_fact TO valuation_web;

-- Only in the throwaway cluster. The publisher alone issues source packets.
CREATE TABLE cr_source(code text primary key, packet jsonb NOT NULL, seal text NOT NULL,
    active bool NOT NULL DEFAULT true);
CREATE TABLE cr_history(code text REFERENCES cr_source, step text, actor int REFERENCES auth_user,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(), receipt uuid UNIQUE NOT NULL,
    request_key uuid UNIQUE NOT NULL, signature text NOT NULL, report bytea NOT NULL,
    digest text GENERATED ALWAYS AS (encode(sha256(report),'hex')) STORED,
    PRIMARY KEY(code,step));
CREATE FUNCTION cr_lock() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM pg_advisory_xact_lock(503,1);
    PERFORM code FROM public.cr_source ORDER BY code FOR SHARE;
END $$;
CREATE FUNCTION cr_record(c text, s text, who int, ref uuid, token uuid, sig text, b bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src jsonb; x jsonb := convert_from(b,'UTF8')::jsonb; perm text; p text;
BEGIN
    PERFORM public.cr_lock();
    SELECT packet INTO STRICT src FROM public.cr_source WHERE code=c AND active;
    SELECT CASE s WHEN 'prepare' THEN 'cost_prepare' WHEN 'permit' THEN 'cost_period'
        WHEN 'approve' THEN src->>'permission' END INTO perm;
    IF perm IS NULL OR x->'origin' IS DISTINCT FROM src OR x->>'reason' IS NULL
        OR x->>'phase' IS DISTINCT FROM s OR x->>'actor' IS DISTINCT FROM who::text
        OR x->>'receipt' IS DISTINCT FROM ref::text THEN RAISE EXCEPTION 'invalid report'; END IF;
    FOR p IN SELECT jsonb_array_elements_text(src->'projects') LOOP
        PERFORM public.cst_authorize(p::uuid,who,
            CASE WHEN s='approve' THEN ARRAY['MANAGER'] ELSE ARRAY['OPERATOR'] END,perm);
    END LOOP;
    IF s='permit' AND c<>'CLOSED' OR s<>'prepare' AND NOT EXISTS(
        SELECT FROM public.cr_history WHERE code=c AND step='prepare' AND actor<>who
    ) OR c='CLOSED' AND s='approve' AND NOT EXISTS(
        SELECT FROM public.cr_history WHERE code=c AND step='permit' AND actor<>who
    ) THEN RAISE EXCEPTION 'missing independent decision'; END IF;
    IF c='COMPANY' AND (x->'before' IS DISTINCT FROM src->'before' OR x->'after' IS DISTINCT FROM src->'target'
        OR x->>'value' IS DISTINCT FROM '0'
        OR (x->>'net')::bigint IS DISTINCT FROM (SELECT sum(value::bigint) FROM jsonb_each_text(src->'before'))
        OR (x->>'net')::bigint IS DISTINCT FROM (SELECT sum(value::bigint) FROM jsonb_each_text(src->'target'))) THEN
        RAISE EXCEPTION 'unauthorized company allocation';
    END IF;
    IF s='approve' AND c<>'COMPANY' AND NOT EXISTS(
        SELECT FROM public.costing_costreceipt r JOIN public.costing_costeffect e ON e.request_id=r.request_id
        WHERE r.id=ref AND r.actor_id=who AND r.key=token AND e.proof_id=(src->>'proof')::uuid
          AND e.id=(x->>'effect')::uuid
    ) THEN RAISE EXCEPTION 'missing source approval'; END IF;
    INSERT INTO public.cr_history(code,step,actor,receipt,request_key,signature,report)
        VALUES(c,s,who,ref,token,sig,b);
END $$;
REVOKE EXECUTE ON FUNCTION cr_lock(),cr_record(text,text,int,uuid,uuid,text,bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cr_lock(),cr_record(text,text,int,uuid,uuid,text,bytea) TO valuation_web;
GRANT SELECT ON cr_source,cr_history TO valuation_web;
CREATE TABLE cr_archive(code text primary key, report bytea not null, stamp text not null,
    CHECK (encode(sha256(report),'hex')=stamp));
GRANT SELECT ON cr_archive TO valuation_web;
CREATE FUNCTION cr_windows(scope uuid, projects uuid[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE p uuid;
BEGIN
    PERFORM id FROM public.costing_servicescope WHERE id=scope FOR UPDATE;
    FOREACH p IN ARRAY projects LOOP
        PERFORM public.cst_lock_windows(p);
    END LOOP;
END $$;
REVOKE EXECUTE ON FUNCTION cr_windows(uuid,uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cr_windows(uuid,uuid[]) TO valuation_web;

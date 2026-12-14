-- Installed exclusively by the disposable cluster owner. A pack is a sealed
-- exercise population. No web DML, no arbitrary window or cutoff parameters.
CREATE TABLE cl_source(id bool PRIMARY KEY CHECK(id), company uuid NOT NULL, project uuid NOT NULL,
    evidence jsonb NOT NULL, digest text NOT NULL);
CREATE TABLE cl_duty(actor int PRIMARY KEY, duty text UNIQUE NOT NULL);
CREATE TABLE cl_certificate(period int PRIMARY KEY, population text NOT NULL, report jsonb NOT NULL);
CREATE TABLE cl_event(
    period int NOT NULL, step text NOT NULL, actor int NOT NULL, occurred timestamptz DEFAULT clock_timestamp(),
    receipt uuid UNIQUE DEFAULT gen_random_uuid(), cutoff uuid REFERENCES accounting_analysiscutoff,
    reason text NOT NULL, report jsonb NOT NULL, prior uuid REFERENCES cl_event(receipt),
    PRIMARY KEY(period,step)
);
CREATE VIEW cl_calendar AS SELECT w.* FROM accounting_analysiswindow w JOIN cl_source s ON w.company_id=s.company;
CREATE FUNCTION cl_guard(who int) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s public.cl_source; d text;
BEGIN
    PERFORM public.erp_lock_authorization();
    SELECT * INTO STRICT s FROM public.cl_source;
    PERFORM public.acc_lock_company_windows(s.company);
    PERFORM id FROM public.cl_source FOR SHARE;
    SELECT duty INTO d FROM public.cl_duty WHERE actor=who FOR SHARE;
    IF d IS NULL THEN RAISE insufficient_privilege; END IF;
    PERFORM public.acc_authorize_preposting(who,s.company,s.project,
        CASE d WHEN 'review' THEN 'acc_prepare' WHEN 'close' THEN 'acc_review' ELSE 'acc_view' END,
        CASE d WHEN 'close' THEN 'MANAGER' ELSE 'OPERATOR' END);
    IF d <> 'limited' AND NOT public.acc_has_permission(who,'acc_company') THEN
        RAISE insufficient_privilege;
    END IF;
    IF d <> 'limited' THEN
        PERFORM public.acc_authorize_preposting(who,s.company,
            (SELECT id FROM public.projects_project WHERE code='DEMO-B'),
            'acc_view',CASE d WHEN 'close' THEN 'MANAGER' ELSE 'OPERATOR' END);
    END IF;
    RETURN d;
END $$;

-- Recheck both membership sets, including prior activity, after lock waits.
CREATE FUNCTION cl_population(m int) RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(s.evidence,s.digest,
      (SELECT jsonb_agg(jsonb_build_array(w.id,w.starts_on,w.ends_on) ORDER BY w.starts_on) FROM public.cl_calendar w),
      (SELECT jsonb_agg(p.id ORDER BY p.id) FROM public.accounting_ledgerposting p
       JOIN public.cl_calendar w ON w.id=p.window_id WHERE p.entry_date < b),
      (SELECT jsonb_agg(v.id ORDER BY v.id) FROM public.accounting_suppliermovement v
       JOIN public.accounting_ledgerline l ON l.id=v.ledger_line_id
       JOIN public.accounting_ledgerposting p ON p.id=l.posting_id
       WHERE v.company_id=s.company AND p.entry_date < b)
    )::text,'UTF8')),'hex') FROM public.cl_source s,
        (SELECT (make_date(2026,least(m,12),1)+interval '1 month')::date b) bounds
$$;
CREATE FUNCTION cl_decide(who int,m int,op text,body jsonb,why text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE w public.cl_calendar; r uuid; cut uuid; prev uuid; c public.cl_certificate;
BEGIN
    IF public.cl_guard(who) IS DISTINCT FROM op OR op NOT IN ('review','close') THEN
        RAISE insufficient_privilege;
    END IF;
    IF m NOT BETWEEN 1 AND 13 OR length(btrim(coalesce(why,''))) NOT BETWEEN 1 AND 180 THEN
        RAISE EXCEPTION 'decision context';
    END IF;
    SELECT * INTO STRICT c FROM public.cl_certificate WHERE period=m FOR SHARE;
    IF body IS DISTINCT FROM c.report OR c.population <> public.cl_population(m) THEN
        RAISE EXCEPTION 'stale evidence';
    END IF;
    SELECT receipt INTO r FROM public.cl_event WHERE period=m AND step=op AND actor=who
        AND reason=why AND report=body;
    IF FOUND THEN RETURN r; END IF;
    IF (SELECT count(*) FROM public.cl_event WHERE step='close' AND period<m) <> m-1 THEN
        RAISE EXCEPTION 'prior month missing';
    END IF;
    IF m<=12 THEN
        SELECT * INTO STRICT w FROM public.cl_calendar WHERE starts_on=make_date(2026,m,1)
            AND ends_on=starts_on+interval '1 month' AND NOT closed;
    ELSIF (SELECT count(*) FROM public.cl_calendar WHERE closed AND starts_on>='2026-01-01'
            AND ends_on<='2027-01-01')<>12 THEN
        RAISE EXCEPTION 'incomplete fiscal year';
    END IF;
    IF op='close' THEN
        SELECT receipt INTO STRICT prev FROM public.cl_event
            WHERE period=m AND step='review' AND actor<>who AND report=body;
        IF m<=12 THEN
            PERFORM public.acc_close_company_window(w.id);
            cut:=public.acc_create_cutoff(w.id);
        END IF;
    END IF;
    INSERT INTO public.cl_event(period,step,actor,reason,report,cutoff,prior)
        VALUES(m,op,who,why,body,cut,prev) RETURNING receipt INTO r;
    RETURN r;
END $$;
REVOKE EXECUTE ON FUNCTION cl_guard(int),cl_population(int),cl_decide(int,int,text,jsonb,text) FROM PUBLIC;
GRANT SELECT ON cl_calendar,cl_source,cl_event TO valuation_web;
GRANT EXECUTE ON FUNCTION cl_guard(int),cl_decide(int,int,text,jsonb,text) TO valuation_web;

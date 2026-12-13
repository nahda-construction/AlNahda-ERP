-- Disposable cluster. Each row seals one homogeneous source pool and its correction document.
CREATE TABLE inv_case (
    code text PRIMARY KEY,
    source jsonb NOT NULL,
    maker text NOT NULL REFERENCES auth_user(username),
    revision integer NOT NULL CHECK (revision > 0),
    closed boolean NOT NULL,
    pool text GENERATED ALWAYS AS (source->>'pool') STORED NOT NULL UNIQUE,
    evidence text GENERATED ALWAYS AS (source->>'evidence') STORED NOT NULL UNIQUE
);
CREATE TABLE inv_access (
    actor text REFERENCES auth_user(username), code text REFERENCES inv_case,
    enabled boolean NOT NULL DEFAULT true, PRIMARY KEY(actor,code)
);
CREATE TABLE inv_result (
    code text PRIMARY KEY REFERENCES inv_case,
    receipt uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    state text NOT NULL CHECK (state IN ('DRAFT','EFFECTIVE')),
    actor text NOT NULL REFERENCES auth_user(username),
    source jsonb NOT NULL, result jsonb NOT NULL,
    fingerprint text NOT NULL, maker text NOT NULL, closed boolean NOT NULL,
    base integer NOT NULL, applied integer,
    decided timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (actor<>maker AND closed=(state='DRAFT')),
    CHECK (CASE WHEN state='DRAFT' THEN applied IS NULL
                ELSE applied IS NOT NULL AND applied=base+1 END)
);
CREATE UNIQUE INDEX inv_business ON inv_result ((source->>'evidence'));
CREATE TABLE inv_key (
    actor text NOT NULL, token uuid NOT NULL, code text NOT NULL REFERENCES inv_result,
    PRIMARY KEY(actor,token)
);
CREATE TABLE inv_audit (
    code text PRIMARY KEY REFERENCES inv_result, receipt uuid NOT NULL UNIQUE REFERENCES inv_result(receipt),
    actor text NOT NULL, reason text NOT NULL, state text NOT NULL, fingerprint text NOT NULL,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A fresh lock and authorization read is required even for an existing receipt.
CREATE FUNCTION inv_lock(p_actor text,p_code text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
BEGIN
    PERFORM FROM inv_case WHERE code=p_code FOR UPDATE;
    PERFORM FROM auth_user WHERE username=p_actor AND is_active FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM FROM inv_access a JOIN inv_case c USING(code)
      WHERE a.code=p_code AND a.actor=p_actor AND a.enabled AND c.maker<>p_actor
      FOR SHARE OF a;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE FUNCTION inv_save(p_actor text,p_code text,p_token uuid,p_print text,p_result jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE
    c inv_case;
    r inv_result;
BEGIN
    PERFORM inv_lock(p_actor,p_code);
    SELECT * INTO STRICT c FROM inv_case WHERE code=p_code;
    SELECT * INTO r FROM inv_result WHERE code=p_code;
    IF FOUND THEN
        IF r.fingerprint<>p_print OR r.source<>c.source OR r.base<>c.revision
           OR r.result<>p_result OR (r.state='DRAFT')<>c.closed THEN
            RAISE EXCEPTION 'conflicting evidence' USING ERRCODE='23505';
        END IF;
    ELSE
        INSERT INTO inv_result(code,state,actor,source,result,fingerprint,maker,closed,base,applied)
        VALUES (p_code,CASE WHEN c.closed THEN 'DRAFT' ELSE 'EFFECTIVE' END,
                p_actor,c.source,p_result,p_print,c.maker,c.closed,c.revision,
                CASE WHEN NOT c.closed THEN c.revision+1 END)
        RETURNING * INTO r;
        INSERT INTO inv_audit(code,receipt,actor,reason,state,fingerprint)
        VALUES (p_code,r.receipt,p_actor,c.source->>'reason',r.state,p_print);
    END IF;
    INSERT INTO inv_key VALUES (p_actor,p_token,p_code) ON CONFLICT DO NOTHING;
    IF NOT EXISTS (SELECT FROM inv_key WHERE actor=p_actor AND token=p_token AND code=p_code)
        THEN RAISE EXCEPTION 'different request' USING ERRCODE='23505'; END IF;
    RETURN r.receipt;
END $$;
REVOKE ALL ON FUNCTION inv_lock(text,text), inv_save(text,text,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION inv_lock(text,text), inv_save(text,text,uuid,text,jsonb) TO inv_web;
GRANT SELECT ON auth_user,inv_access,inv_case,inv_result TO inv_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO inv_web;

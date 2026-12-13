-- The former writer no longer logs in. Only the new reader starts the HTTP process.
CREATE TABLE claim_gate (
    project uuid PRIMARY KEY REFERENCES register, pin text NOT NULL, marker boolean
);
CREATE TABLE claim_access (
    project uuid REFERENCES claim_gate, actor text REFERENCES auth_user(username),
    duty text NOT NULL, generation uuid NOT NULL, marker boolean, PRIMARY KEY(project,actor)
);
CREATE TABLE exposure (
    project uuid PRIMARY KEY REFERENCES claim_gate, packet jsonb NOT NULL, seal text NOT NULL,
    valid boolean NOT NULL DEFAULT true
);
CREATE TABLE decision (
    project uuid REFERENCES claim_gate, slot text, phase text, actor text NOT NULL,
    receipt text UNIQUE NOT NULL, logged timestamptz NOT NULL DEFAULT clock_timestamp(),
    details jsonb NOT NULL, seal text NOT NULL, PRIMARY KEY(project,slot,phase)
);
CREATE TABLE allocation (
    project uuid, slot text, phase text NOT NULL DEFAULT 'approve' CHECK(phase='approve'),
    origin text, amount numeric(16,2) NOT NULL CHECK(amount<>0),
    PRIMARY KEY(project,slot,origin),
    FOREIGN KEY(project,slot,phase) REFERENCES decision,
    FOREIGN KEY(project,origin) REFERENCES entitlement
);
CREATE TABLE replay (
    actor text, key text, request text NOT NULL, receipt text REFERENCES decision(receipt) NOT NULL,
    PRIMARY KEY(actor,key)
);
GRANT SELECT,UPDATE(last_login) ON auth_user TO valuation_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO valuation_web;
GRANT SELECT,UPDATE(marker) ON claim_gate,claim_access TO valuation_web;
GRANT SELECT ON envelope,register,entitlement,certification,exposure,projects_project,projects_party,
    projects_worknode,contracts_ownercontract,contracts_contractrevision TO valuation_web;
GRANT SELECT,INSERT ON decision,allocation,replay TO valuation_web;

CREATE FUNCTION lock_claim_input(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM public.envelope WHERE project=target FOR SHARE;
    PERFORM public.lock_rights_sources(target);
    PERFORM 1 FROM public.register WHERE project=target FOR SHARE;
    PERFORM 1 FROM public.entitlement WHERE project=target ORDER BY origin FOR SHARE;
    PERFORM 1 FROM public.exposure WHERE project=target FOR SHARE;
END;
$$;
REVOKE ALL ON FUNCTION lock_claim_input(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_claim_input(uuid) TO valuation_web;

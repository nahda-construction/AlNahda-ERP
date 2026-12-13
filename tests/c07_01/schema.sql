CREATE TABLE mandate (
    actor text REFERENCES auth_user(username), project uuid REFERENCES projects_project,
    duty text NOT NULL CHECK(duty IN ('read','freeze')), marker boolean,
    PRIMARY KEY(actor,project)
);
CREATE TABLE envelope (
    project uuid PRIMARY KEY REFERENCES projects_project,
    witness jsonb NOT NULL, seal text NOT NULL UNIQUE, valid boolean NOT NULL DEFAULT true,
    marker boolean
);
CREATE TABLE certification (
    project uuid REFERENCES envelope, signer text, capacity text NOT NULL,
    first_day date NOT NULL, last_day date NOT NULL, PRIMARY KEY(project,signer)
);
CREATE TABLE register (
    project uuid PRIMARY KEY REFERENCES envelope, receipt text NOT NULL UNIQUE,
    actor text NOT NULL REFERENCES auth_user(username), seal text NOT NULL REFERENCES envelope(seal),
    cut date NOT NULL, logged timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE entitlement (
    project uuid REFERENCES register, origin text, component text NOT NULL,
    details jsonb NOT NULL, PRIMARY KEY(project,origin)
);
CREATE TABLE transport (
    actor text REFERENCES auth_user(username), key text, payload text NOT NULL,
    receipt text NOT NULL REFERENCES register(receipt), PRIMARY KEY(actor,key)
);
GRANT SELECT,UPDATE(last_login) ON auth_user TO valuation_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO valuation_web;
GRANT SELECT,UPDATE(marker) ON mandate,envelope TO valuation_web;
GRANT SELECT ON certification,projects_project,projects_party,projects_worknode,
    contracts_ownercontract,contracts_contractrevision TO valuation_web;
GRANT SELECT,INSERT ON register,entitlement,transport TO valuation_web;

-- Serialize with the existing contract approval path without granting web UPDATE.
CREATE FUNCTION lock_rights_sources(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM 1 FROM public.projects_project WHERE id=target FOR SHARE;
    PERFORM 1 FROM public.projects_party
        WHERE id=(SELECT owner_party_id FROM public.projects_project WHERE id=target) FOR SHARE;
    PERFORM 1 FROM public.contracts_ownercontract WHERE project_id=target FOR SHARE;
    PERFORM 1 FROM public.contracts_contractrevision
        WHERE contract_id=(SELECT id FROM public.contracts_ownercontract WHERE project_id=target)
        ORDER BY revision_no FOR SHARE;
    PERFORM 1 FROM public.projects_worknode WHERE project_id=target ORDER BY id FOR SHARE;
    PERFORM 1 FROM public.certification WHERE project=target ORDER BY signer FOR SHARE;
END;
$$;
REVOKE ALL ON FUNCTION lock_rights_sources(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_rights_sources(uuid) TO valuation_web;

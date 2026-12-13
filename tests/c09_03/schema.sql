CREATE TABLE duty (
    project uuid REFERENCES projects_project, actor text REFERENCES auth_user(username),
    role text NOT NULL, marker boolean, PRIMARY KEY(project,actor)
);
CREATE TABLE dossier (
    project uuid PRIMARY KEY REFERENCES projects_project,
    annex jsonb NOT NULL, seal text NOT NULL,
    b_ready boolean NOT NULL DEFAULT false, latest int NOT NULL DEFAULT 1 CHECK(latest IN (1,2)),
    marker boolean
);
CREATE TABLE asset (
    code text PRIMARY KEY, payload bytea NOT NULL
);
CREATE TABLE certified_cut (
    seq int PRIMARY KEY, report jsonb NOT NULL, seal text NOT NULL UNIQUE
);
CREATE TABLE milestone (
    project uuid REFERENCES dossier, seq int NOT NULL,
    action text NOT NULL, actor text NOT NULL REFERENCES auth_user(username),
    receipt text UNIQUE NOT NULL, payload text UNIQUE NOT NULL, details jsonb NOT NULL,
    logged timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project,seq), UNIQUE(project,action)
);
CREATE TABLE dispatch (
    actor text REFERENCES auth_user(username), request text, payload text NOT NULL,
    receipt text NOT NULL REFERENCES milestone(receipt), PRIMARY KEY(actor,request)
);
GRANT SELECT,UPDATE(last_login) ON auth_user TO valuation_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO valuation_web;
GRANT SELECT,UPDATE(marker) ON duty,dossier TO valuation_web;
GRANT SELECT ON certified_cut,asset,projects_project,projects_party,projects_worknode,
    contracts_ownercontract,contracts_contractrevision TO valuation_web;
GRANT SELECT,INSERT ON milestone,dispatch TO valuation_web;

-- Only the closed fixture's rows. The web role must not acquire UPDATE on
-- projects, revisions or nodes just to wait for a concurrent status change.
CREATE FUNCTION lock_handover_sources() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE target uuid;
BEGIN
    SELECT project INTO STRICT target FROM public.dossier;
    PERFORM 1 FROM public.projects_project WHERE id=target FOR SHARE;
    PERFORM 1 FROM public.projects_party
        WHERE id=(SELECT owner_party_id FROM public.projects_project WHERE id=target) FOR SHARE;
    -- Contract before revisions, consistent with approve_revision.
    PERFORM 1 FROM public.contracts_ownercontract WHERE project_id=target FOR SHARE;
    PERFORM 1 FROM public.contracts_contractrevision
        WHERE contract_id=(SELECT id FROM public.contracts_ownercontract WHERE project_id=target)
        ORDER BY revision_no FOR SHARE;
    PERFORM 1 FROM public.projects_worknode WHERE project_id=target ORDER BY id FOR SHARE;
END;
$$;
REVOKE ALL ON FUNCTION lock_handover_sources() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_handover_sources() TO valuation_web;

-- Installed only by the isolated cluster owner. No changes to public objects.
CREATE SCHEMA c10;
REVOKE ALL ON SCHEMA c10 FROM PUBLIC;
CREATE TABLE c10.site(
    code text PRIMARY KEY, project_id uuid NOT NULL REFERENCES public.projects_project,
    active boolean NOT NULL DEFAULT true, UNIQUE(project_id,code)
);
CREATE TABLE c10.task(
    code text PRIMARY KEY, site text NOT NULL REFERENCES c10.site,
    node_id uuid NOT NULL REFERENCES public.projects_worknode
);
CREATE TABLE c10.team(
    code text PRIMARY KEY, site text NOT NULL REFERENCES c10.site, UNIQUE(site,code)
);
CREATE TABLE c10.mandate(
    actor integer PRIMARY KEY REFERENCES public.auth_user,
    project_id uuid NOT NULL REFERENCES public.projects_project,
    site text, kind text NOT NULL CHECK(kind IN ('limited','manager')),
    CHECK ((site IS NULL) = (kind='manager')),
    FOREIGN KEY(project_id,site) REFERENCES c10.site(project_id,code)
);
CREATE TABLE c10.membership(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, team text NOT NULL REFERENCES c10.team,
    recipient integer NOT NULL REFERENCES public.auth_user, revoked boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX one_member ON c10.membership(team,recipient) WHERE NOT revoked;
CREATE TABLE c10.grant_source(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    issuer integer NOT NULL REFERENCES public.auth_user,
    recipient integer REFERENCES public.auth_user, team text,
    project_id uuid NOT NULL REFERENCES public.projects_project, site text,
    FOREIGN KEY(project_id,site) REFERENCES c10.site(project_id,code),
    FOREIGN KEY(site,team) REFERENCES c10.team(site,code),
    CHECK ((team IS NULL) <> (recipient IS NULL)), CHECK(team IS NULL OR site IS NOT NULL),
    revoked boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX one_source ON c10.grant_source(project_id,site,recipient,team)
    NULLS NOT DISTINCT WHERE NOT revoked;
CREATE TABLE c10.delegation(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    issuer integer NOT NULL REFERENCES public.auth_user,
    recipient integer NOT NULL REFERENCES public.auth_user CHECK (recipient<>issuer),
    site text NOT NULL REFERENCES c10.site,
    backing bigint NOT NULL REFERENCES c10.grant_source, versions text NOT NULL,
    starts timestamptz NOT NULL DEFAULT clock_timestamp(), ends timestamptz NOT NULL,
    CHECK (starts<ends), revoked boolean NOT NULL DEFAULT false
);
CREATE TABLE c10.result(
    task text PRIMARY KEY REFERENCES c10.task, draft uuid UNIQUE NOT NULL REFERENCES public.test_transactions_testtransaction,
    actor integer NOT NULL REFERENCES public.auth_user, request uuid NOT NULL, qty numeric(14,4) NOT NULL CHECK(qty>0),
    UNIQUE(actor,request)
);
CREATE TABLE c10.audit(
    login_role name NOT NULL DEFAULT session_user CHECK(login_role='c10_web'),
    db_role name NOT NULL DEFAULT current_user CHECK(db_role='c10_web'),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor integer NOT NULL REFERENCES public.auth_user, site text REFERENCES c10.site,
    op text NOT NULL, reason text NOT NULL CHECK (btrim(reason)<>''),
    prior jsonb NOT NULL, subsequent jsonb NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- Fixed scope locking only. A dedicated lab, small ordered work set, no session locks.
CREATE FUNCTION c10.pin(p uuid, item text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=p FOR SHARE;
    PERFORM code FROM c10.site WHERE project_id=p ORDER BY code FOR UPDATE;
    IF item IS NOT NULL THEN
        PERFORM t.code FROM c10.task t JOIN c10.site s ON s.code=t.site
        JOIN public.projects_worknode n ON n.id=t.node_id AND n.project_id=s.project_id
        WHERE t.code=item AND s.project_id=p FOR UPDATE OF t FOR SHARE OF n;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid task'; END IF;
    END IF;
END $$;
REVOKE ALL ON FUNCTION c10.pin(uuid,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA c10 TO c10_web;
GRANT EXECUTE ON FUNCTION c10.pin(uuid,text) TO c10_web;
GRANT SELECT ON ALL TABLES IN SCHEMA c10 TO c10_web;
GRANT INSERT ON c10.membership,c10.grant_source,c10.delegation,c10.result TO c10_web;
GRANT UPDATE(revoked) ON c10.membership,c10.grant_source,c10.delegation TO c10_web;
GRANT INSERT(actor,site,op,reason,prior,subsequent) ON c10.audit TO c10_web;

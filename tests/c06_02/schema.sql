-- The web login cannot issue or replace evidence. Dedicated temporary database only.
CREATE TABLE ce_window (
    code text PRIMARY KEY, opened boolean NOT NULL, revision integer NOT NULL
);
CREATE TABLE ce_access (
    actor text PRIMARY KEY REFERENCES auth_user(username), duty text NOT NULL,
    scopes text[] NOT NULL, parties text[] NOT NULL, revision integer NOT NULL
);
CREATE TABLE ce_fund (
    id text PRIMARY KEY, packet jsonb NOT NULL, seal text NOT NULL
);
CREATE TABLE ce_source (
    id text PRIMARY KEY, packet jsonb NOT NULL, seal text NOT NULL,
    fund text REFERENCES ce_fund, eligible boolean NOT NULL DEFAULT true
);
CREATE TABLE ce_file (
    source text REFERENCES ce_source, part text, bytes bytea NOT NULL, PRIMARY KEY(source,part)
);
CREATE TABLE ce_event (
    source text REFERENCES ce_source, phase text CHECK (phase IN ('prepare','review','approve')),
    actor text NOT NULL REFERENCES auth_user(username), recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt text UNIQUE NOT NULL, payload jsonb NOT NULL, seal text NOT NULL,
    PRIMARY KEY(source,phase), UNIQUE(source,actor)
);
CREATE TABLE ce_effect (
    company text, origin text, part text, family text, source text NOT NULL,
    line text NOT NULL, phase text NOT NULL DEFAULT 'approve' CHECK(phase='approve'),
    amount numeric(16,2) NOT NULL CHECK(amount>0), fund text REFERENCES ce_fund,
    PRIMARY KEY(company,origin,part,family), UNIQUE(source,line),
    FOREIGN KEY(source,phase) REFERENCES ce_event,
    FOREIGN KEY(source,line) REFERENCES ce_file
);
CREATE TABLE ce_share (
    source text, line text, destination text,
    amount numeric(16,2) NOT NULL CHECK(amount>0),
    PRIMARY KEY(source,line,destination),
    FOREIGN KEY(source,line) REFERENCES ce_effect(source,line)
);
CREATE TABLE ce_request (
    actor text REFERENCES auth_user(username), token text, signature text NOT NULL,
    receipt text NOT NULL REFERENCES ce_event(receipt), PRIMARY KEY(actor,token)
);
-- Serialize commands in this small lab. Eligibility/admin updates take the same
-- guard BEFORE touching rows. READ COMMITTED reads following the wait see them.
CREATE FUNCTION ce_lock_input() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(602, 1);
    RETURN NULL;
END
$$;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ce_window','ce_access','ce_fund','ce_source','ce_file'] LOOP
        EXECUTE format('CREATE TRIGGER guard BEFORE INSERT OR UPDATE OR DELETE ON %I
                        FOR EACH STATEMENT EXECUTE FUNCTION ce_lock_input()', t);
    END LOOP;
END
$$;
GRANT SELECT,UPDATE(last_login) ON auth_user TO valuation_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO valuation_web;
GRANT SELECT ON ce_window,ce_access,ce_source,ce_file,ce_fund TO valuation_web;
GRANT SELECT,INSERT ON ce_event,ce_effect,ce_share,ce_request TO valuation_web;
CREATE TABLE ce_origin (
    origin text, part text, witness jsonb NOT NULL, seal text NOT NULL,
    PRIMARY KEY(origin,part)
);
CREATE TRIGGER guard BEFORE INSERT OR UPDATE OR DELETE ON ce_origin
    FOR EACH STATEMENT EXECUTE FUNCTION ce_lock_input();
GRANT SELECT ON ce_origin TO valuation_web;

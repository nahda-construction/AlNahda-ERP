CREATE TABLE ep_source(project text PRIMARY KEY REFERENCES source, body bytea NOT NULL,
 stamp text NOT NULL CHECK(encode(sha256(body),'hex')=stamp), enabled boolean NOT NULL DEFAULT true);
CREATE TABLE ep_right(project text REFERENCES ep_source,actor text REFERENCES auth_user(username),
 duty text NOT NULL,active boolean NOT NULL DEFAULT true,PRIMARY KEY(project,actor),UNIQUE(project,duty));
CREATE TABLE ep_entry(project text REFERENCES ep_source, stage text, actor text NOT NULL,
 token uuid NOT NULL UNIQUE, signature text NOT NULL, receipt uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
 body bytea NOT NULL, stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
 created timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(project,stage),
 FOREIGN KEY(project,actor) REFERENCES ep_right(project,actor));
GRANT SELECT ON auth_user,ep_source,ep_right,ep_entry,journal,source TO ep_web;
GRANT UPDATE(last_login) ON auth_user TO ep_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO ep_web;
GRANT INSERT ON ep_entry TO ep_web;
ALTER TABLE ep_source ADD COLUMN guard boolean;
ALTER TABLE ep_right ADD COLUMN guard boolean;
GRANT UPDATE(guard) ON ep_source,ep_right TO ep_web;
-- Lock the schedule root in the same order as its original journal writer.
-- The progress reader receives no write privilege on the scheduling tables.
CREATE FUNCTION ep_plan() RETURNS TABLE(edition integer,data jsonb)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT s.edition,s.data FROM public.source s WHERE s.project='P' FOR SHARE
$$;
REVOKE ALL ON FUNCTION ep_plan() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ep_plan() TO ep_web;
CREATE TABLE ep_key(token uuid PRIMARY KEY, receipt uuid NOT NULL REFERENCES ep_entry(receipt));
GRANT SELECT, INSERT ON ep_key TO ep_web;

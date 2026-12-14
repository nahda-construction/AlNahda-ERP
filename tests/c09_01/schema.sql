CREATE TABLE crm_profile(id int PRIMARY KEY CHECK(id=1), payload jsonb NOT NULL);
CREATE TABLE crm_grant(actor int PRIMARY KEY REFERENCES auth_user, active boolean NOT NULL DEFAULT true);
CREATE TABLE crm_event(
 seq int PRIMARY KEY, action text UNIQUE NOT NULL, actor int NOT NULL REFERENCES crm_grant,
 body bytea NOT NULL, stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
 receipt uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(), recorded timestamptz NOT NULL DEFAULT clock_timestamp());
GRANT SELECT ON crm_profile,crm_event TO crm_web,co_issuer;
GRANT SELECT ON auth_user TO crm_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO crm_web;
GRANT INSERT(seq,action,actor,body) ON crm_event TO crm_web;
CREATE FUNCTION crm_lock(who int) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(901,1);
 PERFORM 1 FROM public.crm_grant g JOIN public.auth_user u ON u.id=g.actor
 WHERE g.actor=who AND g.active AND u.is_active FOR SHARE OF g,u;
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION crm_lock(int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION crm_lock(int) TO crm_web;

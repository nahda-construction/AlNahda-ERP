CREATE TABLE co_offer(
  code text PRIMARY KEY, body bytea NOT NULL,
  seal text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
  issuer name NOT NULL DEFAULT session_user CHECK(issuer='co_issuer'),
  issued timestamptz NOT NULL DEFAULT clock_timestamp());
GRANT INSERT(code,body) ON co_offer TO co_issuer;
GRANT SELECT(id,code) ON projects_party TO co_issuer;
CREATE TABLE co_right(code text REFERENCES co_offer, actor int REFERENCES auth_user,
 duty text NOT NULL, active boolean DEFAULT true NOT NULL, guard boolean, PRIMARY KEY(code,actor));
CREATE TABLE co_event(
 code text REFERENCES co_offer, action text CHECK(action IN ('convert','except','activate','amend')),
 actor int NOT NULL, signature text NOT NULL, body bytea NOT NULL,
 stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
 receipt uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(), recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(code,action), FOREIGN KEY(code,actor) REFERENCES co_right);
CREATE TABLE co_retry(token uuid PRIMARY KEY,receipt uuid NOT NULL REFERENCES co_event(receipt));
CREATE TABLE co_bill(project uuid REFERENCES projects_project, revision uuid PRIMARY KEY REFERENCES contracts_contractrevision,
 body bytea NOT NULL, stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED);
CREATE VIEW tm_source AS SELECT b.project,b.body,b.stamp FROM co_bill b
 JOIN contracts_contractrevision r ON b.revision=r.id WHERE r.status='APPROVED';

GRANT SELECT ON co_offer,co_right,tm_source,projects_party,auth_user TO co_web;
GRANT SELECT,INSERT ON co_event,co_retry,co_bill,projects_project,projects_worknode,
 contracts_ownercontract,contracts_contractrevision,contracts_contractcomponent TO co_web;
GRANT UPDATE(status,approved_at,approved_by_id) ON contracts_contractrevision TO co_web;
GRANT UPDATE(status) ON contracts_ownercontract TO co_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO co_web;
CREATE FUNCTION co_guard(k text, who int) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
 SET search_path=pg_catalog,public AS $$
BEGIN
 PERFORM public.erp_lock_authorization();
 PERFORM 1 FROM co_offer WHERE code=k FOR UPDATE;
 PERFORM 1 FROM co_right WHERE code=k AND actor=who FOR SHARE;
 PERFORM 1 FROM auth_user WHERE id=who FOR SHARE;
 PERFORM 1 FROM projects_party WHERE code='OWNER-'||k FOR SHARE;
END $$;
REVOKE ALL ON FUNCTION co_guard(text,int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION co_guard(text,int) TO co_web;

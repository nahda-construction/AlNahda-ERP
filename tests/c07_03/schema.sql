REVOKE INSERT ON decision,allocation,replay FROM valuation_web;
REVOKE UPDATE(marker) ON claim_gate,claim_access FROM valuation_web;
CREATE TABLE evidence(project text, ref text, doc jsonb NOT NULL, stamp text NOT NULL,active boolean DEFAULT true, PRIMARY KEY(project,ref));
CREATE TABLE window9(month text PRIMARY KEY,opened boolean NOT NULL,version integer NOT NULL);
CREATE TABLE scope9(project text,actor text REFERENCES auth_user(username),can_decide boolean NOT NULL,version integer NOT NULL,PRIMARY KEY(project,actor));
CREATE TABLE effect(project text,ref text,identity_key text UNIQUE NOT NULL,receipt text UNIQUE NOT NULL,
    data jsonb NOT NULL,stamp text NOT NULL, recorded timestamptz DEFAULT clock_timestamp(),
    PRIMARY KEY(project,ref), FOREIGN KEY(project,ref) REFERENCES evidence);
CREATE TABLE request9(actor text,id text,receipt text NOT NULL REFERENCES effect(receipt),PRIMARY KEY(actor,id));
GRANT SELECT ON evidence,window9,scope9 TO valuation_web;
GRANT SELECT,INSERT ON effect,request9 TO valuation_web;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ct_input','ct_gate','ct_period','scope9','evidence','window9','claim_gate','decision','allocation'] LOOP
        EXECUTE format('CREATE TRIGGER ct_lock BEFORE INSERT OR UPDATE OR DELETE ON %I
                        FOR EACH STATEMENT EXECUTE FUNCTION ct_guard()',t);
    END LOOP;
END
$$;

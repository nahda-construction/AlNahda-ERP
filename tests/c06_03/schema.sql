-- Disposable tables only. Opaque upstream identities are never treasury inputs from HTTP.
REVOKE INSERT ON ce_event,ce_effect,ce_share,ce_request FROM valuation_web;
GRANT SELECT ON decision,pair,supplier_item,sample TO valuation_web;
CREATE TABLE ct_input(
    kind text, id text, data jsonb NOT NULL, digest text NOT NULL,
    active boolean NOT NULL DEFAULT true, PRIMARY KEY(kind,id)
);
CREATE TABLE ct_gate(
    actor text PRIMARY KEY REFERENCES auth_user(username), duty text NOT NULL,
    project text NOT NULL, parties text[] NOT NULL, accounts text[] NOT NULL,
    ceiling numeric(16,2) NOT NULL, until_day date NOT NULL, version int NOT NULL DEFAULT 1,
    starts date NOT NULL DEFAULT '2026-12-01', history_p1 boolean NOT NULL DEFAULT false
);
CREATE TABLE ct_period(code text PRIMARY KEY, opened boolean NOT NULL, cutoff date NOT NULL, revision int NOT NULL, authorization_day date NOT NULL DEFAULT '2026-12-15');
CREATE TABLE ct_event(
    code text, stage text, actor text NOT NULL REFERENCES ct_gate, receipt text UNIQUE NOT NULL,
    snapshot jsonb NOT NULL, digest text NOT NULL, recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(code,stage)
);
CREATE TABLE ct_request(
    actor text REFERENCES ct_gate, token text, signature text NOT NULL, receipt text NOT NULL REFERENCES ct_event(receipt),
    PRIMARY KEY(actor,token)
);
CREATE TABLE ct_execution(
    proof text PRIMARY KEY, code text NOT NULL UNIQUE, receipt text NOT NULL UNIQUE REFERENCES ct_event(receipt),
    residue numeric(16,2) NOT NULL CHECK(residue>=0), reference text UNIQUE NOT NULL
);
CREATE TABLE ct_allocation(
    proof text REFERENCES ct_execution, origin text, amount numeric(16,2) NOT NULL CHECK(amount>0),
    PRIMARY KEY(proof,origin)
);
-- Each leg is itself the immutable handoff. There is no second cash table.
CREATE TABLE ct_movement(
    id text PRIMARY KEY, proof text NOT NULL REFERENCES ct_execution,
    reference text UNIQUE NOT NULL, account text NOT NULL, day date NOT NULL,
    direction text CHECK(direction IN ('IN','OUT')) NOT NULL,
    amount numeric(16,2) CHECK(amount>0) NOT NULL, instrument text UNIQUE,
    UNIQUE(proof,account)
);
CREATE VIEW c604_movement AS SELECT id,reference,account,to_char(day,'YYYY-MM') AS period_code,
    day,direction,amount,instrument FROM ct_movement;
CREATE TABLE c604_match(
    movement text PRIMARY KEY REFERENCES ct_movement, evidence text UNIQUE NOT NULL,
    receipt text NOT NULL REFERENCES ct_event(receipt)
);
CREATE FUNCTION ct_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(603,1);
    RETURN NULL;
END
$$;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ct_input','ct_gate','ct_period','decision','pair','supplier_item','sample',
                              'ce_event','ce_fund','ce_effect','ce_source'] LOOP
        EXECUTE format('CREATE TRIGGER ct_lock BEFORE INSERT OR UPDATE OR DELETE ON %I
                        FOR EACH STATEMENT EXECUTE FUNCTION ct_guard()',t);
    END LOOP;
END
$$;
GRANT SELECT ON ct_gate,ct_period,ct_input,c604_movement TO valuation_web;
GRANT SELECT,INSERT ON ct_event,ct_request,ct_execution,ct_allocation,ct_movement,c604_match TO valuation_web;
CREATE VIEW ct_pending AS
    SELECT code,snapshot->'order' AS doc,snapshot->'allocation' AS shares
    FROM ct_event e WHERE stage='issue' AND NOT EXISTS
    (SELECT FROM ct_event f WHERE f.code=e.code AND f.stage='resolve');
GRANT SELECT ON ct_pending TO valuation_web;

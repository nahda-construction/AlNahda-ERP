REVOKE INSERT ON financial_review,approval,entitlement_event,action_log,replay FROM valuation_web;
REVOKE INSERT(work,decision) ON claim FROM valuation_web;

-- One immutable packet from the issuer and a mutable eligibility gate per statement.
CREATE TABLE evidence_set (
    scope text PRIMARY KEY, source jsonb NOT NULL, seal text NOT NULL,
    voucher jsonb NOT NULL, proof text NOT NULL
);
CREATE UNIQUE INDEX voucher_identity ON evidence_set ((voucher->>'id'));
CREATE TABLE gate (
    scope text PRIMARY KEY REFERENCES evidence_set, open_day boolean NOT NULL DEFAULT true,
    valid boolean NOT NULL DEFAULT true, marker boolean
);
CREATE TABLE step (
    receipt text PRIMARY KEY, scope text NOT NULL REFERENCES gate,
    parent text NOT NULL, action text NOT NULL CHECK(action IN ('draft','review','approve')),
    actor text NOT NULL REFERENCES auth_user(username), stamp text NOT NULL,
    details jsonb NOT NULL, logged timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(scope,parent,stamp,action)
);
CREATE TABLE revision (
    scope text REFERENCES gate, version int CHECK(version>0), parent text NOT NULL,
    receipt text UNIQUE NOT NULL REFERENCES step, evidence text UNIQUE NOT NULL,
    PRIMARY KEY(scope,version), UNIQUE(scope,parent)
);
CREATE TABLE transport (
    actor text REFERENCES auth_user(username), key text, payload text NOT NULL,
    receipt text NOT NULL REFERENCES step, PRIMARY KEY(actor,key)
);
GRANT SELECT ON evidence_set,gate TO valuation_web;
GRANT UPDATE(marker) ON gate TO valuation_web;
GRANT SELECT,INSERT ON step,revision,transport TO valuation_web;

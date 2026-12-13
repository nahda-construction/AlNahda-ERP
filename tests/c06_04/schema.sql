-- Installed only by the disposable C06-04 administrator.
CREATE TABLE c604_access (actor text PRIMARY KEY, enabled boolean NOT NULL DEFAULT true);
CREATE TABLE c604_account (
    code text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('BANK', 'CASH')),
    owner text NOT NULL, project text NOT NULL, currency text NOT NULL,
    first_day date NOT NULL, end_day date NOT NULL CHECK (end_day > first_day)
);
CREATE TABLE c604_movement (
    id text PRIMARY KEY, reference text NOT NULL, account text NOT NULL REFERENCES c604_account,
    period_code text NOT NULL, day date NOT NULL, direction text NOT NULL CHECK (direction IN ('IN', 'OUT')),
    amount numeric(16,2) NOT NULL CHECK (amount > 0), instrument text
);
CREATE TABLE c604_instrument (
    code text PRIMARY KEY, direction text NOT NULL CHECK (direction IN ('IN', 'OUT')),
    account text NOT NULL REFERENCES c604_account, amount numeric(16,2) NOT NULL CHECK (amount > 0),
    first_day date NOT NULL, due date NOT NULL, outcome text NOT NULL CHECK (outcome IN ('CLEARED','RETURNED')),
    outcome_day date NOT NULL CHECK (outcome_day >= due AND due >= first_day)
);
CREATE TABLE c604_manifest (
    digest text PRIMARY KEY, batch text NOT NULL, version int NOT NULL CHECK (version > 0),
    format text NOT NULL CHECK (format IN ('xlsx', 'csv')), account text NOT NULL REFERENCES c604_account
);
CREATE TABLE c604_revision (
    batch text NOT NULL, version int NOT NULL CHECK (version > 0),
    fingerprint text NOT NULL, reason text NOT NULL, actor text NOT NULL,
    created timestamptz NOT NULL DEFAULT clock_timestamp(), results jsonb NOT NULL,
    PRIMARY KEY (batch, version)
);
CREATE TABLE c604_archive (
    digest text PRIMARY KEY REFERENCES c604_manifest, batch text NOT NULL,
    version int NOT NULL, name text NOT NULL, data bytea NOT NULL, locations jsonb NOT NULL,
    FOREIGN KEY (batch, version) REFERENCES c604_revision (batch, version)
);
CREATE TABLE c604_match (
    movement text PRIMARY KEY REFERENCES c604_movement,
    batch text NOT NULL, version int NOT NULL, row_id text NOT NULL,
    UNIQUE (batch, row_id), FOREIGN KEY (batch, version) REFERENCES c604_revision (batch, version)
);
CREATE TABLE c604_event (
    code text NOT NULL REFERENCES c604_instrument, position int NOT NULL CHECK (position BETWEEN 1 AND 3),
    state text NOT NULL, day date NOT NULL, source text NOT NULL, movement text REFERENCES c604_movement,
    batch text, evidence_version int, evidence_row text,
    actor text NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (code, position), UNIQUE (movement),
    FOREIGN KEY (batch, evidence_version) REFERENCES c604_revision (batch, version) MATCH FULL,
    CHECK ((state = 'CLEARED' AND movement IS NOT NULL AND batch IS NOT NULL AND evidence_row IS NOT NULL)
        OR (state <> 'CLEARED' AND movement IS NULL AND batch IS NULL AND evidence_row IS NULL))
);

GRANT SELECT ON c604_access, c604_account, c604_movement, c604_instrument, c604_manifest,
    c604_revision, c604_archive, c604_match, c604_event TO c604_web;
GRANT INSERT ON c604_revision, c604_archive, c604_match, c604_event TO c604_web;
GRANT DELETE ON c604_match TO c604_web;

CREATE TABLE source (
 project text PRIMARY KEY, edition integer NOT NULL, data jsonb NOT NULL
);
CREATE TABLE access_right (
 project text REFERENCES source, actor text NOT NULL, duty text NOT NULL,
 PRIMARY KEY(project,actor)
);
CREATE TABLE journal (
 project text REFERENCES source, seq integer CHECK(seq > 0),
 actor text NOT NULL, action text NOT NULL, receipt text NOT NULL UNIQUE,
 payload jsonb NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(project,seq)
);
GRANT SELECT ON source,access_right,journal TO cpm_web;
GRANT INSERT ON journal TO cpm_web;
-- Column privilege for SELECT FOR SHARE; reference changes stay with the fixture owner.
ALTER TABLE source ADD COLUMN lock_token boolean;
ALTER TABLE access_right ADD COLUMN lock_token boolean;
GRANT UPDATE(lock_token) ON source,access_right TO cpm_web;

-- Disposable data only. The two paths are fixed by setup, not by a form flag.
CREATE TABLE quality_lot (
    lot text PRIMARY KEY, external_required boolean NOT NULL, latch boolean,
    external_due date, CHECK (external_required = (external_due IS NOT NULL))
);
INSERT INTO quality_lot(lot, external_required, external_due)
VALUES ('L1',true,current_date+14), ('L2',false,NULL), ('R',false,NULL);
CREATE TABLE quality_access (
    lot text REFERENCES quality_lot, actor text REFERENCES auth_user(username),
    enabled boolean NOT NULL DEFAULT true, latch boolean, PRIMARY KEY(lot,actor)
);
INSERT INTO quality_access(lot,actor)
SELECT lot,username FROM quality_lot CROSS JOIN auth_user
WHERE username <> 'outsider' AND (username <> 'consultant' OR external_required);
CREATE TABLE quality_drawing (
    kind text PRIMARY KEY CHECK(kind IN ('dwg','pdf')), content bytea NOT NULL
);
CREATE TABLE quality_event (
    lot text NOT NULL, version integer NOT NULL CHECK(version>0), actor text NOT NULL,
    action text NOT NULL, receipt uuid UNIQUE NOT NULL, token uuid NOT NULL,
    fingerprint text NOT NULL, data jsonb NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(lot,actor) REFERENCES quality_access, PRIMARY KEY(lot,version),
    UNIQUE(lot,action), UNIQUE(lot,actor,token)
);
CREATE TABLE quality_file (
    lot text, version integer NOT NULL, kind text CHECK(kind IN ('sample','lab','safety','certificate')),
    name text NOT NULL, content bytea NOT NULL, sha text NOT NULL CHECK(sha=encode(sha256(content),'hex')),
    PRIMARY KEY(lot,kind), FOREIGN KEY(lot,version) REFERENCES quality_event
);
GRANT SELECT ON quality_lot,quality_access,quality_event,quality_file,quality_drawing TO quality_web;
GRANT UPDATE(latch) ON quality_lot,quality_access TO quality_web;
GRANT INSERT ON quality_event,quality_file TO quality_web;

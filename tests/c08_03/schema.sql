-- Isolated lab. No app roles, public storage or mutable history.
CREATE TABLE draw_project(code text PRIMARY KEY);
INSERT INTO draw_project VALUES ('P'), ('Q'), ('R');
CREATE TABLE draw_access(
    project text REFERENCES draw_project, actor text REFERENCES auth_user(username),
    enabled boolean NOT NULL DEFAULT true, PRIMARY KEY(project,actor)
);
INSERT INTO draw_access(project,actor)
SELECT code, username FROM draw_project CROSS JOIN auth_user
WHERE (code='Q')=(username='outsider');
CREATE TABLE draw_event(
    project text NOT NULL, version integer NOT NULL CHECK(version>0),
    actor text NOT NULL, doc text NOT NULL CHECK(doc IN ('drawing','shop','method','rfi')),
    rev text NOT NULL CHECK(rev IN ('A','B')), action text NOT NULL,
    token uuid NOT NULL, fingerprint text NOT NULL, receipt uuid UNIQUE NOT NULL,
    data jsonb NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(project,actor) REFERENCES draw_access,
    PRIMARY KEY(project,version), UNIQUE(project,actor,token),
    UNIQUE(project,rev,doc,action)
);
CREATE TABLE draw_file(
    project text, rev text, fmt text CHECK(fmt IN ('dwg','pdf')),
    doc text GENERATED ALWAYS AS ('drawing') STORED,
    action text GENERATED ALWAYS AS ('upload') STORED,
    sha text NOT NULL, content bytea NOT NULL CHECK(octet_length(content) BETWEEN 1 AND 4096),
    PRIMARY KEY(project,rev,fmt),
    FOREIGN KEY(project,rev,doc,action) REFERENCES draw_event(project,rev,doc,action),
    CHECK(sha=encode(sha256(content),'hex'))
);
GRANT SELECT ON draw_access, draw_project, draw_file, draw_event TO draw_web;
GRANT INSERT ON draw_file, draw_event TO draw_web;
-- Lock privilege only, on a non-business column.
ALTER TABLE draw_project ADD COLUMN latch boolean;
ALTER TABLE draw_access ADD COLUMN latch boolean;
GRANT UPDATE(latch) ON draw_access, draw_project TO draw_web;

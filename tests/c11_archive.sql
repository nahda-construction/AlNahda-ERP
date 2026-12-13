-- Only installed after prepare() proves this disposable, empty PG18 cluster.
-- The C06 preview still works, but even its bridge cannot save an opening.
REVOKE INSERT ON oc.batch,oc.link FROM oc_bridge;
CREATE SCHEMA trial;
REVOKE ALL ON SCHEMA trial FROM PUBLIC;
GRANT USAGE ON SCHEMA trial TO oc_web,oc_bridge;

CREATE VIEW trial.item AS SELECT w.project_id FROM public.projects_worknode w
JOIN public.projects_project p ON w.project_id=p.id AND p.code='DEMO-A' AND p.status='ACTIVE'
WHERE w.code='A-ITEM' AND w.node_type='ITEM' AND w.status='ACTIVE';

-- Sealed catalogue of commissioned laboratory files. Not a general upload service.
CREATE TABLE trial.source (
    name text PRIMARY KEY,
    raw bytea NOT NULL,
    sha text UNIQUE GENERATED ALWAYS AS (encode(sha256(raw),'hex')) STORED,
    revision integer NOT NULL CHECK(revision IN (1,2)),
    logical text NOT NULL,
    report jsonb NOT NULL,
    alternate boolean NOT NULL
);
CREATE TABLE trial.minutes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    origin uuid NOT NULL REFERENCES oc.origin,
    revision integer NOT NULL,
    prior uuid REFERENCES trial.minutes,
    source_sha text NOT NULL REFERENCES trial.source(sha),
    logical text NOT NULL,
    report jsonb NOT NULL,
    actor integer NOT NULL REFERENCES oc.access,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(origin,revision),
    CHECK((revision=1 AND prior IS NULL) OR (revision=2 AND prior IS NOT NULL))
);
CREATE TABLE trial.archive (
    sha text PRIMARY KEY REFERENCES trial.source(sha),
    raw bytea NOT NULL CHECK(encode(sha256(raw),'hex')=sha),
    receipt uuid NOT NULL REFERENCES trial.minutes,
    conflict boolean NOT NULL,
    actor integer NOT NULL REFERENCES oc.access,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp()
);
GRANT SELECT ON ALL TABLES IN SCHEMA trial TO oc_bridge;
GRANT INSERT ON trial.minutes,trial.archive TO oc_bridge;

-- C06 holds its gate through commit. Recheck eligibility even for direct calls.
CREATE FUNCTION trial.access(scope jsonb, who integer, operation text,
    key text DEFAULT NULL, bytes bytea DEFAULT NULL, normalized text DEFAULT NULL,
    result jsonb DEFAULT NULL) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp SET timezone='UTC' AS $$
DECLARE
    evidence jsonb;
    src trial.source;
    old trial.minutes;
    entry trial.minutes;
    root uuid;
    mismatch boolean;
BEGIN
    evidence := oc.opening(scope,who,'preview',NULL);
    IF evidence->>'digest' IS NULL OR evidence->>'digest' IS DISTINCT FROM scope->>'digest'
    THEN RAISE insufficient_privilege; END IF;
    root := (scope->>'origin')::uuid;
    IF NOT EXISTS (SELECT FROM trial.item WHERE project_id::text=scope->>'project')
    THEN RAISE insufficient_privilege; END IF;
    IF operation='list' THEN
        RETURN jsonb_build_object(
            'files',(SELECT jsonb_agg(name ORDER BY name) FROM trial.source),
            'minutes',(SELECT jsonb_agg(to_jsonb(m)||jsonb_build_object('filename',s.name) ORDER BY m.revision DESC)
                FROM trial.minutes m JOIN trial.source s ON m.source_sha=s.sha WHERE origin=root),
            'archive',(SELECT jsonb_agg((to_jsonb(a)-'raw')||jsonb_build_object('name',s.name)
                ORDER BY a.recorded) FROM trial.archive a JOIN trial.source s USING(sha)
                JOIN trial.minutes m ON m.id=a.receipt WHERE m.origin=root));
    ELSIF operation='file' THEN
        RETURN (SELECT to_jsonb(encode(raw,'base64')) FROM trial.source WHERE name=key);
    ELSIF operation='archive' THEN
        RETURN (SELECT jsonb_build_object('bytes',encode(a.raw,'base64'),'name',s.name)
            FROM trial.archive a JOIN trial.source s USING(sha)
            JOIN trial.minutes m ON m.id=a.receipt WHERE m.origin=root AND a.sha=key);
    ELSIF operation='save' THEN
        SELECT * INTO STRICT src FROM trial.source WHERE name=key AND raw=bytes
            AND logical=normalized AND report=result;
        SELECT * INTO entry FROM trial.minutes WHERE origin=root AND revision=src.revision;
        IF entry.id IS NULL THEN
            IF src.alternate THEN RETURN '"ORDER"'; END IF;
            IF src.revision=2 THEN
                SELECT * INTO old FROM trial.minutes WHERE origin=root AND revision=1;
                IF old.id IS NULL THEN RETURN '"ORDER"'; END IF;
            END IF;
            INSERT INTO trial.minutes(origin,revision,prior,source_sha,logical,report,actor)
                VALUES(root,src.revision,old.id,src.sha,normalized,result,who) RETURNING * INTO entry;
        END IF;
        mismatch := entry.logical<>normalized;
        INSERT INTO trial.archive(sha,raw,receipt,conflict,actor)
            VALUES(src.sha,bytes,entry.id,mismatch,who) ON CONFLICT(sha) DO NOTHING;
        RETURN jsonb_build_object('id',entry.id,'conflict',mismatch);
    END IF;
    RAISE insufficient_privilege;
END $$;
REVOKE ALL ON FUNCTION trial.access FROM PUBLIC;
ALTER FUNCTION trial.access OWNER TO oc_bridge;
GRANT EXECUTE ON FUNCTION trial.access TO oc_web;

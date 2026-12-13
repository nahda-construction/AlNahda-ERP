-- Installed by the isolated seed connection only.
CREATE TABLE c03_identity (
    username text PRIMARY KEY REFERENCES auth_user(username),
    kind text NOT NULL CHECK (kind IN ('manager','sensitive','ordinary','owner')),
    mfa boolean NOT NULL,
    epoch bigint NOT NULL DEFAULT 1
);
INSERT INTO c03_identity(username,kind,mfa) VALUES
 ('manager','manager',false), ('sensitive','sensitive',false), ('ordinary','ordinary',false),
 ('owner','owner',false), ('choice','owner',true), ('viewer','owner',false), ('other','owner',false);

-- Invalidate an existing session even if an account was restored between requests.
CREATE FUNCTION c03_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='auth_user' THEN
        UPDATE c03_identity SET epoch=epoch+1 WHERE username=NEW.username;
    ELSE
        NEW.epoch := OLD.epoch+1;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER account_change AFTER UPDATE OF is_active,password ON auth_user
 FOR EACH ROW EXECUTE FUNCTION c03_change();
CREATE TRIGGER identity_change BEFORE UPDATE ON c03_identity
 FOR EACH ROW EXECUTE FUNCTION c03_change();

CREATE TABLE c03_grant (
    username text REFERENCES c03_identity, project text,
    active boolean NOT NULL DEFAULT true, download boolean NOT NULL DEFAULT true,
    PRIMARY KEY(username,project)
);
INSERT INTO c03_grant(username,project,download)
 SELECT username,'A',username<>'viewer' FROM c03_identity WHERE username<>'other';
INSERT INTO c03_grant(username,project) VALUES ('other','B'),('ordinary','B');

CREATE TABLE c03_file (
    id integer PRIMARY KEY, project text NOT NULL, revision integer NOT NULL,
    published boolean NOT NULL, digest text NOT NULL, verdict text,
    checked_project text NOT NULL, checked_revision integer NOT NULL, checked_digest text NOT NULL
);
CREATE UNIQUE INDEX current_release ON c03_file(project) WHERE published;
CREATE TABLE c03_used (
    username text PRIMARY KEY REFERENCES c03_identity, tick bigint NOT NULL
);
CREATE TABLE c03_audit (
    at timestamptz NOT NULL DEFAULT clock_timestamp(), actor text, action text NOT NULL,
    resource integer, revision integer, allowed boolean NOT NULL, reason text NOT NULL
);
GRANT SELECT ON auth_user,c03_identity,c03_grant,c03_file TO c03_web;
GRANT INSERT ON c03_audit TO c03_web;
GRANT SELECT, INSERT, UPDATE(tick) ON c03_used TO c03_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO c03_web;

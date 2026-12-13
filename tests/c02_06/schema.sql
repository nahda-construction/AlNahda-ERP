-- A book is the sole locked source envelope for one isolated valuation group.
CREATE TABLE entitlement (
    project text, owner_id text, site text, actor text REFERENCES auth_user(username),
    duty text NOT NULL CHECK(duty IN ('prepare','approve')),
    marker boolean, PRIMARY KEY(project,owner_id,site,actor)
);
CREATE TABLE period (
    project text, code text, starts date NOT NULL, ends date NOT NULL,
    closed boolean NOT NULL, marker boolean, PRIMARY KEY(project,code), CHECK(starts<=ends)
);
CREATE TABLE book (
    project text, lot text, owner_id text NOT NULL, site text NOT NULL,
    material text NOT NULL, period_code text NOT NULL, cutoff timestamptz NOT NULL,
    revision int NOT NULL CHECK(revision>0), evidence jsonb NOT NULL, marker boolean,
    PRIMARY KEY(project,lot), UNIQUE(project,owner_id,material),
    FOREIGN KEY(project,period_code) REFERENCES period
);
CREATE TABLE report (
    receipt text PRIMARY KEY, project text NOT NULL, lot text NOT NULL, document text NOT NULL,
    event_id text NOT NULL, kind text NOT NULL, actor text NOT NULL REFERENCES auth_user(username),
    reason text NOT NULL CHECK(btrim(reason)<>''), follower text NOT NULL CHECK(btrim(follower)<>''),
    witness jsonb NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
    reserved int NOT NULL CHECK(reserved>=0), UNIQUE(project,lot,document),
    CHECK((kind='damage')=(reserved>0)),
    UNIQUE(receipt,event_id), FOREIGN KEY(project,lot) REFERENCES book
);
CREATE UNIQUE INDEX one_reservation ON report(event_id) WHERE reserved>0;
-- A count and a loss can have different reports but can never consume the same incident.
CREATE TABLE decision (
    receipt text PRIMARY KEY, report_id text NOT NULL UNIQUE,
    event_id text NOT NULL UNIQUE, actor text NOT NULL REFERENCES auth_user(username),
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(report_id,event_id) REFERENCES report(receipt,event_id)
);
CREATE TABLE effect (
    decision_id text PRIMARY KEY REFERENCES decision, qty int NOT NULL,
    amount numeric(18,2) NOT NULL, item_delta numeric(18,2) NOT NULL,
    release_qty int NOT NULL CHECK(release_qty>=0),
    outbound text UNIQUE REFERENCES decision, credit numeric(18,2), variance numeric(18,2),
    CHECK((outbound IS NULL AND credit IS NULL AND variance IS NULL AND qty<>0)
       OR (outbound IS NOT NULL AND credit IS NOT NULL AND variance IS NOT NULL
           AND qty=0 AND amount=0 AND item_delta=0 AND release_qty=0))
);
GRANT SELECT ON entitlement,period,book,report,decision,effect TO returns_web;
GRANT INSERT ON report,decision,effect TO returns_web;
GRANT UPDATE(marker) ON entitlement,period,book TO returns_web;
CREATE TABLE transmission (
    project text, lot text, actor text REFERENCES auth_user(username),
    transport text, payload text NOT NULL,
    PRIMARY KEY(project,lot,actor,transport),
    FOREIGN KEY(project,lot) REFERENCES book
);
GRANT SELECT, INSERT ON transmission TO returns_web;

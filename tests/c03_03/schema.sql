-- Each synthetic contract has one envelope for all its cuts and balances.
CREATE TABLE packet (
    project text, code text, party text NOT NULL, seal text NOT NULL, evidence jsonb NOT NULL,
    closed boolean NOT NULL DEFAULT false, marker boolean,
    PRIMARY KEY(project,code)
);
CREATE TABLE access_right (
    project text, party text, actor text REFERENCES auth_user(username),
    duty text NOT NULL CHECK(duty IN ('value','read')), marker boolean,
    PRIMARY KEY(project,party,actor)
);
CREATE TABLE valuation (
    project text, code text, cut int CHECK(cut>0),
    actor text NOT NULL REFERENCES auth_user(username), receipt text NOT NULL UNIQUE,
    witness jsonb NOT NULL, result jsonb NOT NULL, created timestamptz DEFAULT clock_timestamp(),
    PRIMARY KEY(project,code,cut), FOREIGN KEY(project,code) REFERENCES packet
);
CREATE TABLE covered (
    project text, code text, work text, cut int NOT NULL,
    PRIMARY KEY(project,code,work),
    FOREIGN KEY(project,code,cut) REFERENCES valuation
);
CREATE TABLE delivery (
    project text, code text, actor text, request text, fingerprint text NOT NULL,
    receipt text NOT NULL REFERENCES valuation(receipt),
    PRIMARY KEY(project,code,actor,request)
);
GRANT SELECT ON packet,access_right,valuation,covered,delivery TO valuation_web;
GRANT UPDATE(marker) ON packet,access_right TO valuation_web;
GRANT INSERT ON valuation,covered,delivery TO valuation_web;

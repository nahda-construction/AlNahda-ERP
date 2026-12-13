-- Each fixture is a separate training fleet and period, including its two projects.
CREATE TABLE fleet (
    batch text PRIMARY KEY, dossier jsonb NOT NULL, latch boolean DEFAULT false
);
CREATE TABLE mandate (
    actor text PRIMARY KEY REFERENCES auth_user(username), duty text NOT NULL,
    scope text[] NOT NULL, enabled boolean DEFAULT true NOT NULL, latch boolean DEFAULT false
);
CREATE TABLE event (
    batch text REFERENCES fleet, action text, evidence text UNIQUE NOT NULL,
    actor text NOT NULL REFERENCES mandate, proof text NOT NULL,
    at_time timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt uuid UNIQUE DEFAULT gen_random_uuid() NOT NULL, PRIMARY KEY(batch,action)
);
CREATE TABLE logbook (
    batch text REFERENCES fleet, code text, receipt uuid NOT NULL REFERENCES event(receipt),
    asset text NOT NULL, kind text NOT NULL, project text NOT NULL, item text NOT NULL,
    span tsrange NOT NULL CHECK (NOT isempty(span)), PRIMARY KEY(batch,code)
);
CREATE TABLE charge (
    batch text, code text, receipt uuid NOT NULL REFERENCES event(receipt),
    amount numeric(14,2) NOT NULL CHECK (amount>0), PRIMARY KEY(batch,code),
    FOREIGN KEY(batch,code) REFERENCES logbook
);
CREATE TABLE component (
    batch text REFERENCES fleet, receipt uuid NOT NULL REFERENCES event(receipt),
    source text, asset text NOT NULL, kind text NOT NULL, included boolean NOT NULL,
    amount numeric(14,2) NOT NULL CHECK (amount>=0), PRIMARY KEY(batch,source)
);
CREATE TABLE comparison (
    batch text, code text, receipt uuid NOT NULL REFERENCES event(receipt),
    measure text NOT NULL, metrics jsonb NOT NULL,
    PRIMARY KEY(batch,code), UNIQUE(batch,measure), FOREIGN KEY(batch,code) REFERENCES charge
);
CREATE TABLE tools (
    batch text REFERENCES fleet, receipt uuid NOT NULL REFERENCES event(receipt),
    tool text, movement text, holder text NOT NULL, quantity int NOT NULL CHECK (quantity>0),
    value numeric(14,2) NOT NULL CHECK (value>0), PRIMARY KEY(batch,tool,movement)
);
GRANT SELECT ON fleet,mandate,event,logbook,charge,component,comparison,tools TO fleet_web;
GRANT UPDATE(latch) ON fleet,mandate TO fleet_web;
GRANT INSERT ON event,logbook,charge,component,comparison,tools TO fleet_web;

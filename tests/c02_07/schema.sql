-- One sealed dossier owns two disjoint groups and a fixed set of delivery proofs.
CREATE TABLE transfer (
    lot text PRIMARY KEY, dossier jsonb NOT NULL, latch boolean DEFAULT false
);
CREATE TABLE mandate (
    actor text PRIMARY KEY REFERENCES auth_user(username),
    scope text NOT NULL, duty text NOT NULL,
    enabled boolean NOT NULL DEFAULT true, latch boolean DEFAULT false
);
CREATE TABLE movement (
    lot text NOT NULL REFERENCES transfer, step smallint NOT NULL,
    action text NOT NULL CHECK (action IN ('dispatch','accept','later','return','correct')),
    evidence text UNIQUE NOT NULL, fingerprint text NOT NULL,
    actor text NOT NULL REFERENCES mandate, happened timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    UNIQUE (lot,step), UNIQUE (lot,action)
);
-- Each line is one unit. Slots in a pool are coverage markers, not serial numbers.
CREATE TABLE allocation (
    receipt uuid REFERENCES movement, piece text NOT NULL,
    carrying numeric(14,2) NOT NULL CHECK (carrying>0),
    consideration numeric(14,2), acquisition numeric(14,2),
    PRIMARY KEY (receipt,piece)
);
CREATE TABLE local_difference (
    origin text PRIMARY KEY, receipt uuid UNIQUE NOT NULL REFERENCES movement,
    delta numeric(14,2) NOT NULL
);
GRANT SELECT ON transfer, mandate, movement, allocation, local_difference TO move_web;
GRANT UPDATE(latch) ON transfer, mandate TO move_web;
GRANT INSERT ON movement, allocation, local_difference TO move_web;

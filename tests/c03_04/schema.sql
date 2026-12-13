-- After the original producer has finished, remove its insert rights.
REVOKE INSERT ON valuation, covered, delivery FROM valuation_web;
CREATE TABLE mandate (
    actor text REFERENCES auth_user(username), project text, party text,
    duty text NOT NULL CHECK(duty IN ('review','manager','purchase','invoice')),
    marker boolean, PRIMARY KEY(actor,project,party)
);
CREATE TABLE financial_review (
    origin text PRIMARY KEY REFERENCES valuation(receipt),
    stamp text NOT NULL, reviewer text NOT NULL REFERENCES auth_user(username),
    reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt text NOT NULL UNIQUE,
    UNIQUE(origin,stamp)
);
CREATE TABLE approval (
    origin text PRIMARY KEY, stamp text NOT NULL,
    manager text NOT NULL REFERENCES auth_user(username),
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt text UNIQUE NOT NULL,
    FOREIGN KEY(origin,stamp) REFERENCES financial_review(origin,stamp)
);
CREATE TABLE entitlement_event (
    decision text PRIMARY KEY REFERENCES approval(receipt),
    gross numeric NOT NULL, net numeric NOT NULL CHECK(net>=0 AND net<=gross),
    currency text NOT NULL CHECK(currency='EGP'),
    event_day date NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- A claim represents coverage only. Invoice witnesses never post an amount.
CREATE TABLE claim (
    work text PRIMARY KEY,
    decision text REFERENCES approval(receipt), invoice text,
    CHECK ((decision IS NULL) <> (invoice IS NULL))
);
CREATE TABLE action_log (
    receipt text PRIMARY KEY, origin text NOT NULL REFERENCES valuation(receipt),
    action text NOT NULL CHECK(action IN ('review','manager')),
    actor text NOT NULL REFERENCES auth_user(username), stamp text NOT NULL,
    logged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(origin,action)
);
CREATE TABLE replay (
    actor text REFERENCES auth_user(username), request text, payload text NOT NULL,
    receipt text REFERENCES action_log(receipt) NOT NULL, PRIMARY KEY(actor,request)
);
GRANT SELECT, UPDATE(marker) ON mandate TO valuation_web;
GRANT SELECT, INSERT ON financial_review,approval,entitlement_event,action_log,replay TO valuation_web;
GRANT SELECT, INSERT(work,decision) ON claim TO valuation_web;
GRANT SELECT, UPDATE(marker) ON packet,mandate TO invoice_probe;
GRANT SELECT(username,is_active), UPDATE(last_login) ON auth_user TO invoice_probe;
GRANT SELECT, INSERT(work,invoice) ON claim TO invoice_probe;

-- Each lot is a separate synthetic order with its own receipt and invoice identities.
CREATE TABLE sample (
    lot text PRIMARY KEY, evidence jsonb NOT NULL, latch boolean NOT NULL DEFAULT false
);
CREATE TABLE gate (
    project text, actor text REFERENCES auth_user(username),
    duty text NOT NULL CHECK (duty IN ('prepare','post')), latch boolean DEFAULT false, enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (project,actor)
);
CREATE TABLE window_grni (
    period text PRIMARY KEY, opened boolean NOT NULL, latch boolean DEFAULT false
);
CREATE TABLE decision (
    receipt uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    lot text NOT NULL REFERENCES sample, document text NOT NULL,
    phase text NOT NULL CHECK (phase IN ('prepare','post')),
    digest text NOT NULL, actor text NOT NULL REFERENCES auth_user(username),
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (lot, document, phase)
);
CREATE TABLE pair (
    receipt uuid NOT NULL REFERENCES decision,
    company text NOT NULL, supplier text NOT NULL, origin text NOT NULL,
    part text NOT NULL, source text NOT NULL,
    effect text NOT NULL CHECK (effect IN ('receipt','invoice')),
    quantity numeric(12,4) NOT NULL CHECK (quantity>0),
    amount numeric(14,2) NOT NULL CHECK (amount>0),
    debit text NOT NULL, credit text NOT NULL,
    CHECK ((effect='receipt' AND debit IN ('inventory','recovery') AND credit='GRNI')
        OR (effect='invoice' AND debit='GRNI' AND credit='AP')),
    PRIMARY KEY (company, effect, origin, part)
);
CREATE TABLE supplier_item (
    company text, effect text, origin text, part text, supplier text NOT NULL,
    amount numeric(14,2) NOT NULL CHECK (amount>0),
    PRIMARY KEY (company,effect,origin,part),
    FOREIGN KEY (company,effect,origin,part) REFERENCES pair,
    CHECK (effect='invoice')
);
GRANT SELECT ON sample,gate,window_grni,decision,pair,supplier_item TO grni_web;
GRANT UPDATE(latch) ON sample TO grni_web;
GRANT UPDATE(latch) ON gate TO grni_web;
GRANT UPDATE(latch) ON window_grni TO grni_web;
GRANT INSERT ON decision,pair,supplier_item TO grni_web;

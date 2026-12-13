CREATE TABLE cycle (
    batch text PRIMARY KEY, evidence jsonb NOT NULL, latch boolean DEFAULT false
);
CREATE TABLE right_lab (
    actor text PRIMARY KEY REFERENCES auth_user(username), duty text NOT NULL,
    scope text[] NOT NULL, enabled boolean NOT NULL DEFAULT true, latch boolean DEFAULT false
);
CREATE TABLE step (
    batch text REFERENCES cycle, action text NOT NULL, proof text NOT NULL,
    actor text NOT NULL REFERENCES right_lab, at_time timestamptz DEFAULT clock_timestamp(),
    receipt uuid PRIMARY KEY DEFAULT gen_random_uuid(), UNIQUE (batch,action)
);
CREATE TABLE attendance (
    receipt uuid NOT NULL REFERENCES step, batch text REFERENCES cycle,
    person text, work_day date, shift text, evidence jsonb NOT NULL,
    PRIMARY KEY(batch,person,work_day,shift)
);
CREATE TABLE advance (
    receipt uuid NOT NULL REFERENCES step, batch text REFERENCES cycle,
    person text, kind text, amount numeric(14,2) NOT NULL,
    PRIMARY KEY(batch,person,kind),
    CHECK ((kind='issue' AND amount>0) OR (kind IN ('offset','refund') AND amount<0))
);
CREATE TABLE wage (
    receipt uuid NOT NULL REFERENCES step, batch text REFERENCES cycle, person text,
    basis text NOT NULL, rate_version text NOT NULL, gross numeric(14,2) NOT NULL,
    deduction numeric(14,2) NOT NULL, recovered numeric(14,2) NOT NULL,
    net numeric(14,2) GENERATED ALWAYS AS (gross-deduction-recovered) STORED,
    PRIMARY KEY(batch,person), CHECK (net>=0 AND deduction>=0 AND recovered>=0)
);
CREATE TABLE distribution (
    batch text, person text, target text, weight numeric(12,4) NOT NULL CHECK (weight>0),
    amount numeric(14,2) NOT NULL CHECK (amount>=0),
    PRIMARY KEY(batch,person,target), FOREIGN KEY(batch,person) REFERENCES wage
);
CREATE TABLE referral (
    receipt uuid PRIMARY KEY REFERENCES step, approval uuid UNIQUE NOT NULL REFERENCES step,
    batch text UNIQUE NOT NULL REFERENCES cycle, statement jsonb NOT NULL
);
GRANT SELECT ON cycle,right_lab,step,attendance,advance,wage,distribution,referral TO wage_web;
GRANT UPDATE(latch) ON cycle,right_lab TO wage_web;
GRANT INSERT ON step,attendance,advance,wage,distribution,referral TO wage_web;

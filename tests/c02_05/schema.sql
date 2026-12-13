-- Every group in this fixture has exactly one location and one physical count window.
CREATE TABLE permission (
    project text, owner_id text, actor text REFERENCES auth_user(username),
    duty text NOT NULL CHECK (duty IN ('count','approve')),
    PRIMARY KEY (project,owner_id,actor)
);
CREATE TABLE period (
    project text, code text, first_day date NOT NULL, last_day date NOT NULL,
    closed boolean NOT NULL, PRIMARY KEY(project,code), CHECK (first_day <= last_day)
);
CREATE TABLE book (
    project text, lot text, owner_id text NOT NULL, location text NOT NULL,
    material text NOT NULL, unit text NOT NULL, holder text NOT NULL,
    method text NOT NULL CHECK(method IN ('MWA','ID')),
    cutoff timestamptz NOT NULL, period_code text NOT NULL, revision int NOT NULL,
    PRIMARY KEY (project,lot), UNIQUE(project,owner_id,material),
    FOREIGN KEY (project,period_code) REFERENCES period
);
-- Receipts are the only quantity source before the count, never supplied by the browser.
CREATE TABLE origin (
    project text, lot text, ref text, effective timestamptz NOT NULL,
    qty integer NOT NULL CHECK(qty>0), amount numeric(18,2) CHECK(amount>=0),
    piece text, PRIMARY KEY(project,lot,ref), UNIQUE(project,lot,piece),
    FOREIGN KEY(project,lot) REFERENCES book, CHECK(piece IS NULL OR qty=1)
);
CREATE TABLE report (
    receipt text PRIMARY KEY, project text NOT NULL, lot text NOT NULL,
    cutoff timestamptz NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor text NOT NULL REFERENCES auth_user(username),
    reason text NOT NULL CHECK(btrim(reason)<>''), follower text NOT NULL CHECK(btrim(follower)<>''),
    liability text NOT NULL DEFAULT 'PENDING' CHECK(liability='PENDING'),
    witness jsonb NOT NULL, observed int NOT NULL CHECK(observed>=0), missing text,
    delta int NOT NULL, value_delta numeric(18,2), hold text NOT NULL,
    FOREIGN KEY(project,lot) REFERENCES book, UNIQUE(project,lot),
    CHECK(delta=observed-(witness->>'qty')::int),
    CHECK(hold<>'' OR (delta<0 AND value_delta IS NOT NULL AND value_delta<=0))
);
CREATE TABLE decision (
    receipt text PRIMARY KEY, report_id text NOT NULL UNIQUE REFERENCES report,
    actor text NOT NULL REFERENCES auth_user(username),
    created timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE adjustment (
    decision_id text PRIMARY KEY REFERENCES decision, report_id text NOT NULL UNIQUE REFERENCES report,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    qty integer NOT NULL CHECK(qty<0), amount numeric(18,2) NOT NULL CHECK(amount<=0)
);
-- No independent balance writer. An approval inserts its own leg or the transaction fails.
CREATE FUNCTION apply_count() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    INSERT INTO public.adjustment(decision_id,report_id,qty,amount)
    SELECT NEW.receipt,r.receipt,r.delta,r.value_delta FROM public.report r
    JOIN public.book b USING(project,lot)
    JOIN public.period p ON p.project=b.project AND p.code=b.period_code
    JOIN public.permission g ON g.project=b.project AND g.owner_id=b.owner_id
    JOIN public.auth_user u ON u.username=g.actor
    WHERE r.receipt=NEW.report_id AND r.hold='' AND r.actor<>NEW.actor
      AND g.actor=NEW.actor AND g.duty='approve' AND u.is_active AND NOT p.closed
      AND r.cutoff=b.cutoff AND b.revision=(r.witness->>'revision')::int;
    IF NOT FOUND THEN RAISE EXCEPTION 'ineligible count'; END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION apply_count() FROM PUBLIC;
CREATE TRIGGER settle AFTER INSERT ON decision FOR EACH ROW EXECUTE FUNCTION apply_count();

GRANT SELECT ON permission,period,book,origin,report,decision,adjustment TO stocktake_web;
GRANT INSERT ON report,decision TO stocktake_web;
-- Only the non-business marker is granted to enable locking on these reference rows.
ALTER TABLE permission ADD COLUMN marker boolean;
ALTER TABLE period ADD COLUMN marker boolean;
ALTER TABLE book ADD COLUMN marker boolean;
ALTER TABLE origin ADD COLUMN marker boolean;
GRANT UPDATE(marker) ON permission, period, book, origin TO stocktake_web;

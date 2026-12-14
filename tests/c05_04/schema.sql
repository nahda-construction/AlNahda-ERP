REVOKE INSERT ON effect,request9,ct_event,ct_request,ct_execution,ct_allocation,ct_movement,c604_match FROM valuation_web;
CREATE TABLE scope54(actor text REFERENCES auth_user(username),project text,finance boolean NOT NULL,
 detail boolean NOT NULL,download boolean NOT NULL,archive boolean NOT NULL,PRIMARY KEY(actor,project));
CREATE TABLE signed54(project text,version int,body jsonb NOT NULL,stamp text NOT NULL,enabled boolean NOT NULL DEFAULT true,
 PRIMARY KEY(project,version));
CREATE TABLE archive54(id text PRIMARY KEY,actor text REFERENCES auth_user(username),body jsonb NOT NULL,created timestamptz DEFAULT clock_timestamp());
CREATE TRIGGER scope54_guard BEFORE INSERT OR UPDATE OR DELETE ON scope54 FOR EACH STATEMENT EXECUTE FUNCTION ct_guard();
CREATE TRIGGER signed54_guard BEFORE INSERT OR UPDATE OR DELETE ON signed54 FOR EACH STATEMENT EXECUTE FUNCTION ct_guard();
GRANT SELECT ON scope54,signed54 TO valuation_web;
GRANT SELECT,INSERT ON archive54 TO valuation_web;
CREATE TABLE reviewer54(actor text REFERENCES auth_user(username),maker text REFERENCES auth_user(username),PRIMARY KEY(actor,maker),CHECK(actor<>maker));
INSERT INTO reviewer54 VALUES ('checker','manager');
CREATE TRIGGER guard54 BEFORE INSERT OR UPDATE OR DELETE ON reviewer54 FOR EACH STATEMENT EXECUTE FUNCTION ct_guard();
CREATE TABLE review54(report text REFERENCES archive54,cycle text CHECK(cycle IN ('week','month')),actor text NOT NULL,period text NOT NULL,
 recorded timestamptz DEFAULT clock_timestamp(),PRIMARY KEY(report,cycle));
GRANT SELECT ON reviewer54 TO valuation_web;
GRANT SELECT,INSERT ON review54 TO valuation_web;

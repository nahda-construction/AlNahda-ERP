-- Installed by the disposable cluster owner only, after the native source writers.
DO $$
BEGIN
 IF current_database() !~ '^erp_durable_[a-f0-9]{12}$' OR inet_server_port()<>5432
    OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
    OR NOT EXISTS (SELECT FROM d.anchor WHERE binding->>'database'=current_database()
        AND expires>clock_timestamp()) THEN RAISE insufficient_privilege; END IF;
END $$;
CREATE SCHEMA b2 AUTHORIZATION d_owner;
GRANT USAGE ON SCHEMA b2 TO d_web;
GRANT SELECT ON public.purchasing_syntheticserviceacceptancerecord TO d_owner;
SET LOCAL ROLE d_owner;

CREATE TABLE b2.rule (
 task uuid PRIMARY KEY REFERENCES d.task, project uuid NOT NULL, supplier uuid NOT NULL,
 company text NOT NULL CHECK(company='SYN-N'), currency text NOT NULL CHECK(currency='EGP'),
 basis jsonb NOT NULL, scenario text NOT NULL CHECK(scenario IN ('OWN','S1','S1U','S2','S3','S4','SERVICE')),
 terms jsonb NOT NULL CHECK ((terms->>'approved'='SYN-FIN5-6/v1'
    AND terms->>'reference'='SYN-DEC02-'||task::text
    AND terms->>'owner'=CASE WHEN scenario IN ('OWN','SERVICE') THEN 'N' ELSE 'owner' END
    AND terms->>'obligor'=CASE WHEN scenario IN ('S2','S3') THEN 'owner' ELSE 'N' END
    AND terms->>'payer'=CASE WHEN scenario IN ('S2','S4') THEN 'owner' ELSE 'N' END
    AND (terms->>'recovery')::boolean=(scenario='S1')
    AND (terms->>'controlled')::boolean=(scenario='OWN')
    AND (terms->>'agent')::boolean=(scenario='S3')
    AND (terms->>'owner_payment')::boolean=(scenario='S4')) IS TRUE), version uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
 booked date NOT NULL, due date NOT NULL CHECK(due>=booked)
);
CREATE TABLE b2.gate (
 task uuid REFERENCES b2.rule, actor int, enabled boolean NOT NULL DEFAULT true, PRIMARY KEY(task,actor)
);
CREATE TABLE b2.period (
 company text, month date, opened boolean NOT NULL, PRIMARY KEY(company,month)
);
CREATE TABLE b2.grni (
 row_id uuid PRIMARY KEY, task uuid REFERENCES b2.rule, origin uuid NOT NULL REFERENCES d.receipt_version,
 qty numeric NOT NULL CHECK(qty>0), amount numeric NOT NULL CHECK(amount>0),
 debit text NOT NULL CHECK(debit IN ('inventory','recovery')), credit text NOT NULL CHECK(credit='GRNI')
);
CREATE TABLE b2.witness (
 invoice uuid PRIMARY KEY REFERENCES d.draft, event uuid NOT NULL REFERENCES d.event,
 maker int, net numeric NOT NULL CHECK(net>0), tax text NOT NULL,
 proof text NOT NULL CHECK(length(proof)>0), rule uuid NOT NULL REFERENCES b2.rule(version)
);
CREATE TABLE b2.notice (
 task uuid PRIMARY KEY REFERENCES b2.rule, reason text NOT NULL
);
CREATE FUNCTION b2.serialize_notice() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 PERFORM d.fence(NEW.task);
 RETURN NEW;
END $$;
CREATE TRIGGER coordinate BEFORE INSERT ON b2.notice FOR EACH ROW EXECUTE FUNCTION b2.serialize_notice();
CREATE TABLE b2.approval (
 invoice uuid PRIMARY KEY REFERENCES d.draft, event uuid UNIQUE NOT NULL REFERENCES d.event,
 seal text NOT NULL, actor int NOT NULL, maker int NOT NULL,
 same_person boolean GENERATED ALWAYS AS (actor=maker) STORED,
 evidence jsonb NOT NULL, recorded timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE b2.allocation (
 invoice uuid REFERENCES b2.approval, row_id uuid, origin uuid NOT NULL REFERENCES d.receipt_version,
 qty numeric NOT NULL CHECK(qty>0), amount numeric NOT NULL CHECK(amount>0), PRIMARY KEY(invoice,row_id)
);
CREATE TABLE b2.posting (
 invoice uuid PRIMARY KEY REFERENCES b2.approval, debit text NOT NULL CHECK(debit IN ('GRNI','expense')),
 credit text NOT NULL CHECK(credit='AP'), amount numeric NOT NULL CHECK(amount>0)
);
CREATE TABLE b2.supplier_item (
 invoice uuid PRIMARY KEY REFERENCES b2.posting, supplier uuid NOT NULL, amount numeric NOT NULL CHECK(amount>0)
);
CREATE TABLE b2.receipt (
 invoice uuid PRIMARY KEY REFERENCES b2.approval, token uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()
);
CREATE TABLE b2.request (
 k uuid PRIMARY KEY, invoice uuid NOT NULL REFERENCES b2.receipt, actor int NOT NULL
);
DO $$
DECLARE n text;
BEGIN
 FOREACH n IN ARRAY ARRAY['rule','grni','witness','approval','allocation','posting','supplier_item','receipt','request','notice']
 LOOP
   EXECUTE format('CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON b2.%I
        FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()',n);
 END LOOP;
END $$;

-- A single amount represents both legs. Cross-check all three independent projections at commit.
CREATE FUNCTION b2.balance() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NOT EXISTS (SELECT FROM b2.receipt r JOIN b2.posting p USING(invoice)
      JOIN b2.supplier_item s USING(invoice) JOIN d.draft i ON i.id=s.invoice
      JOIN b2.witness w ON w.invoice=i.id
      WHERE r.invoice=NEW.invoice AND s.supplier=i.supplier AND p.amount=s.amount AND w.net=p.amount
        AND p.amount=(SELECT sum(amount) FROM b2.allocation WHERE invoice=NEW.invoice))
 THEN RAISE check_violation; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER balanced AFTER INSERT ON b2.approval DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION b2.balance();

CREATE FUNCTION b2.convert(t uuid,u int,inv uuid,expected text,k uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 r b2.rule; w b2.witness; a b2.approval; e d.event; v d.revision;
 state jsonb; proof jsonb; sig text; reason text; item record; token_id uuid;
 total numeric:=0; used numeric; opened_now boolean; service boolean;
BEGIN
 IF NOT d.live() OR (expected IS NULL)<>(k IS NULL) THEN RAISE insufficient_privilege; END IF;
 PERFORM d.fence(t);
 PERFORM FROM b2.gate WHERE task=t AND actor=u AND enabled FOR SHARE;
 IF NOT FOUND OR NOT d.allowed(t,u,'read') OR NOT d.allowed(t,u,'original')
    OR NOT EXISTS(SELECT FROM public.access_control_projectaccess m JOIN d.task h ON h.project=m.project_id
        WHERE h.id=t AND m.user_id=u AND m.active AND m.role='MANAGER')
 THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO STRICT r FROM b2.rule WHERE task=t;
 IF NOT EXISTS(SELECT FROM d.draft i JOIN d.task h ON h.id=i.task WHERE i.id=inv AND i.task=t
       AND h.project=r.project AND i.supplier=r.supplier AND i.currency=r.currency)
 THEN RAISE insufficient_privilege; END IF;
 IF EXISTS(SELECT FROM b2.request x WHERE x.k=$5 AND (x.invoice<>inv OR x.actor<>u))
 THEN RAISE unique_violation; END IF;
 SELECT * INTO a FROM b2.approval WHERE invoice=inv;
 IF FOUND THEN
    IF expected IS NOT NULL AND expected<>a.seal THEN RAISE check_violation; END IF;
    IF k IS NOT NULL THEN
       INSERT INTO b2.request VALUES(k,inv,u) ON CONFLICT DO NOTHING;
       IF NOT EXISTS(SELECT FROM b2.request x WHERE x.k=$5 AND x.invoice=inv AND x.actor=u)
       THEN RAISE unique_violation; END IF;
    END IF;
    RETURN a.evidence || jsonb_build_object('seal',a.seal,'receipt',
        (SELECT token FROM b2.receipt WHERE invoice=inv),'same',a.same_person);
 END IF;
 SELECT opened INTO opened_now FROM b2.period
    WHERE company=r.company AND month=date_trunc('month',r.booked)::date FOR SHARE;
 state:=d.invoice(t,u,inv);
 SELECT * INTO e FROM d.event WHERE id=(state->>'version')::uuid AND invoice=inv;
 SELECT * INTO v FROM d.revision WHERE id=e.revision AND invoice=inv;
 SELECT * INTO w FROM b2.witness WHERE invoice=inv;
 service:=r.scenario='SERVICE';
 IF e.status IS DISTINCT FROM 'REVIEWED' OR e.actor=v.preparer OR e.facts IS DISTINCT FROM v.facts
    OR (state->>'eligible')::boolean IS NOT TRUE OR d.facts(t) IS DISTINCT FROM r.basis
    OR v.authority IS DISTINCT FROM (r.basis->>'authority')::uuid
    OR jsonb_array_length(r.basis->'rows')<>1
    OR service IS DISTINCT FROM (r.basis->>'kind'='SERVICE')
 THEN reason:='SOURCE_OR_REVIEW';
 ELSIF w.maker IS DISTINCT FROM v.preparer OR w.event IS DISTINCT FROM e.id THEN reason:='PREPARER_UNPROVEN';
 ELSIF w.rule<>r.version OR w.tax NOT IN ('ZERO','NA') THEN reason:='RULE_OR_TAX';
 ELSIF opened_now IS NOT TRUE THEN reason:='PERIOD';
 ELSIF EXISTS(SELECT FROM b2.notice WHERE task=t) THEN reason:='PRIOR_COVERAGE';
 ELSIF r.scenario IN ('S1U','S2','S3','S4') THEN
    reason:=CASE r.scenario WHEN 'S1U' THEN 'RECOVERY_UNKNOWN' WHEN 'S2' THEN 'OWNER_ONLY'
       WHEN 'S3' THEN 'AGENCY_ONLY' ELSE 'PST-026' END;
 END IF;
 IF reason IS NOT NULL THEN
    RETURN jsonb_build_object('hold',reason,'reference',state->>'reference','invoice',inv,
        'known',CASE WHEN reason IN ('PST-026','RECOVERY_UNKNOWN') THEN w.net END);
 END IF;
 FOR item IN
   SELECT i.*,s.receipt_version,s.receipt_row AS rid,l.accepted,l.service_effect_id,
      b.unit AS native_unit,b.unit_price,b.quantity AS ordered,g.amount AS grni,g.qty,g.debit
   FROM d.item i JOIN d.item_source s USING(revision,position)
   JOIN public.purchasing_receiptline l ON l.id=s.receipt_row AND l.purchase_line_id=i.line
   JOIN public.purchasing_purchaseline b ON b.id=i.line
   LEFT JOIN b2.grni g ON g.row_id=l.id AND g.task=t AND g.origin=s.receipt_version
   WHERE i.revision=v.id ORDER BY s.receipt_row
 LOOP
    IF NOT item.valid OR item.price<>item.unit_price OR item.price<=0
       OR (NOT service AND (item.receipt_row IS DISTINCT FROM item.rid OR item.unit<>item.native_unit))
       OR item.quantity*item.price<>round(item.quantity*item.price,2)
    THEN RETURN jsonb_build_object('hold','ROW'); END IF;
    IF service THEN
       IF item.service_effect_id IS NOT NULL OR NOT EXISTS(
          SELECT FROM public.purchasing_syntheticserviceacceptancerecord WHERE receipt_line_id=item.rid)
       THEN RETURN jsonb_build_object('hold','SERVICE_SOURCE'); END IF;
    ELSIF item.grni IS DISTINCT FROM item.accepted*item.price OR item.qty<>item.accepted
       OR item.debit<>(CASE WHEN r.scenario='S1' THEN 'recovery' ELSE 'inventory' END)
    THEN RETURN jsonb_build_object('hold','PST-004'); END IF;
    SELECT coalesce(sum(qty),0) INTO used FROM b2.allocation WHERE row_id=item.rid;
    IF used+item.quantity>least(item.accepted,item.available)
       OR (SELECT sum(z.quantity) FROM d.item z WHERE z.revision=v.id AND z.line=item.line)
           +(SELECT coalesce(sum(x.qty),0) FROM b2.allocation x
           JOIN public.purchasing_receiptline y ON y.id=x.row_id WHERE y.purchase_line_id=item.line)
           >(r.basis->'rows'->0->>'available')::numeric
    THEN RETURN jsonb_build_object('hold','COVERED'); END IF;
    total:=total+item.quantity*item.price;
 END LOOP;
 IF total<>w.net OR (SELECT count(*) FROM d.item_source WHERE revision=v.id)
     <> (SELECT count(*) FROM d.item WHERE revision=v.id)
 THEN RETURN jsonb_build_object('hold','NET'); END IF;
 proof:=jsonb_build_object('invoice',inv,'review',e.id,'revision',v.id,'original',state->>'digest',
      'reference',state->>'reference','rule',to_jsonb(r),'witness',to_jsonb(w),'amount',total,
      'reviewer',e.actor,'lines',state->'history'->-1->'items','actor',u);
 sig:=encode(sha256(convert_to(proof::text,'UTF8')),'hex');
 IF k IS NULL THEN RETURN proof || jsonb_build_object('seal',sig); END IF;
 IF expected<>sig THEN RAISE check_violation; END IF;
 INSERT INTO b2.approval(invoice,event,seal,actor,maker,evidence) VALUES(inv,e.id,sig,u,v.preparer,proof);
 INSERT INTO b2.allocation SELECT inv,s.receipt_row,s.receipt_version,i.quantity,i.quantity*i.price
    FROM d.item i JOIN d.item_source s USING(revision,position) WHERE i.revision=v.id;
 INSERT INTO b2.posting VALUES(inv,CASE WHEN service THEN 'expense' ELSE 'GRNI' END,'AP',total);
 INSERT INTO b2.supplier_item VALUES(inv,r.supplier,total);
 INSERT INTO b2.receipt(invoice) VALUES(inv) RETURNING token INTO token_id;
 INSERT INTO b2.request VALUES(k,inv,u);
 RETURN proof || jsonb_build_object('seal',sig,'receipt',token_id,'same',u=v.preparer);
END $$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA b2 FROM PUBLIC;
GRANT EXECUTE ON FUNCTION b2.convert TO d_web;
RESET ROLE;

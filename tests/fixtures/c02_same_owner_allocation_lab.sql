-- Explicit owner installation before any business operation, in the SU fixture transaction.
DO $$
BEGIN
    IF current_database() !~ '^erp_su_[a-f0-9]{12}$'
       OR current_setting('cluster_name')<>'nahda-c02a-'||right(current_database(),12)
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR current_setting('server_version_num')::int/10000<>18
       OR NOT EXISTS(SELECT FROM pg_database b JOIN public.su_scope s ON s.db_oid=b.oid
           WHERE b.datname=current_database() AND session_user=pg_get_userbyid(b.datdba)
             AND s.expires>clock_timestamp())
       OR EXISTS(SELECT FROM public.inventory_stockmovement)
       OR EXISTS(SELECT FROM public.inventory_stockissue)
       OR EXISTS(SELECT FROM public.inventory_stocklocationbalance WHERE quantity<>0)
       OR to_regnamespace('v03') IS NOT NULL OR to_regnamespace('v04') IS NOT NULL
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE a07_bridge NOLOGIN NOINHERIT;
CREATE SCHEMA a07;
REVOKE ALL ON SCHEMA a07 FROM PUBLIC;
GRANT USAGE ON SCHEMA a07 TO a07_bridge,a07_web;
CREATE TABLE a07.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    sender_active boolean NOT NULL DEFAULT true, receiver_active boolean NOT NULL DEFAULT true
);
CREATE TRIGGER pinned BEFORE UPDATE OF binding,expires OR DELETE ON a07.anchor
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE TABLE a07.document (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), version uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
    request_key uuid UNIQUE NOT NULL, binding jsonb NOT NULL, sender integer NOT NULL REFERENCES public.auth_user,
    quantity numeric(14,4) NOT NULL CHECK(quantity>0 AND quantity<1e10),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(id,version,quantity)
);
CREATE TABLE a07.confirmation (
    document_id uuid PRIMARY KEY, version uuid NOT NULL, quantity numeric(14,4) NOT NULL,
    request_key uuid UNIQUE NOT NULL, receiver integer NOT NULL REFERENCES public.auth_user,
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(document_id,version,quantity) REFERENCES a07.document(id,version,quantity)
);
CREATE TABLE a07.leg (
    document_id uuid NOT NULL REFERENCES a07.confirmation,
    balance_id uuid NOT NULL REFERENCES public.inventory_stocklocationbalance,
    direction text NOT NULL, delta numeric(14,4) NOT NULL, amount numeric(30,2) NOT NULL,
    PRIMARY KEY(document_id,direction), UNIQUE(document_id,balance_id),
    CHECK((direction='OUT' AND delta<0 AND amount<=0) OR (direction='IN' AND delta>0 AND amount>=0))
);
CREATE TABLE a07.envelope (
    issue uuid PRIMARY KEY REFERENCES public.inventory_stockissue,
    line uuid UNIQUE NOT NULL REFERENCES public.inventory_stockissueline,
    fingerprint bytea NOT NULL
);
-- Receipts of value only; quantities come from native movements and the two allocation legs.
CREATE TABLE a07.cost (
    movement uuid PRIMARY KEY REFERENCES public.inventory_stockmovement,
    opening uuid UNIQUE, issue uuid UNIQUE REFERENCES a07.envelope,
    amount numeric(30,2) NOT NULL, basis_qty numeric(14,4), basis_value numeric(30,2),
    CHECK((opening IS NOT NULL AND issue IS NULL AND amount>0 AND basis_qty IS NULL AND basis_value IS NULL)
       OR (opening IS NULL AND issue IS NOT NULL AND amount<=0 AND basis_qty IS NOT NULL
           AND basis_value IS NOT NULL AND basis_qty>0 AND basis_value>=0))
);
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['document','confirmation','leg','envelope','cost'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON a07.%I
            FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()',tab);
    END LOOP;
END $$;

-- Fixed views expose only the commissioned pair and SU witness to the non-login bridge.
CREATE VIEW a07.route AS
SELECT s, a.sender_active,a.receiver_active,p.name AS project_name,m.name AS material_name,
       wa.name AS source_name,wb.name AS destination_name,su.employee,su.manager,su.node
FROM a07.anchor a CROSS JOIN LATERAL (SELECT a.binding AS s) pin
JOIN pg_database db ON db.datname=current_database()
JOIN public.su_scope su ON su.db_oid=db.oid AND su.nonce=(s->>'nonce')::uuid
JOIN public.projects_project p ON p.id=su.project AND p.status='ACTIVE'
JOIN public.projects_party o ON o.id=p.owner_party_id AND o.active AND o.identity_kind='COMPANY'
JOIN public.inventory_material m ON m.id=(s->>'material')::uuid AND m.active
    AND m.base_unit=s->>'unit' AND m.valuation_method='MWA'
JOIN public.inventory_valuationpool g ON g.id=(s->>'general_pool')::uuid AND g.status='ACTIVE'
    AND g.scope_type='GENERAL_COMPANY' AND g.project_id IS NULL AND g.general_owner_kind='COMPANY'
    AND g.material_id=m.id AND g.owner_id=o.id
JOIN public.inventory_valuationpool v ON v.id=(s->>'project_pool')::uuid AND v.status='ACTIVE'
    AND v.scope_type='PROJECT_STOCK' AND v.project_id=p.id AND v.material_id=m.id AND v.owner_id=o.id
JOIN public.inventory_stocklocationbalance src ON src.id=(s->>'src')::uuid
    AND src.pool_id=g.id AND src.stock_state='AVAILABLE'
JOIN public.inventory_stocklocationbalance dst ON dst.id=(s->>'dst')::uuid
    AND dst.pool_id=v.id AND dst.stock_state='AVAILABLE'
JOIN public.inventory_warehouse wa ON wa.id=src.warehouse_id AND wa.active
JOIN public.inventory_warehouse wb ON wb.id=dst.warehouse_id AND wb.active AND wb.id<>wa.id
WHERE a.expires>clock_timestamp() AND su.expires>clock_timestamp()
  AND db.oid=(s->>'oid')::oid AND db.datname=s->>'database' AND s->>'role'='a07_web'
  AND db.datname ~ '^erp_su_[a-f0-9]{12}$' AND current_setting('cluster_name')='nahda-c02a-'||right(db.datname,12)
  AND current_setting('server_version_num')::int/10000=18 AND host(inet_server_addr())='127.0.0.1'
  AND inet_server_port()=5432 AND current_setting('transaction_isolation')='read committed'
  AND s->>'currency'='EGP' AND s->>'state'='AVAILABLE' AND p.id=(s->>'project')::uuid
  AND o.id=(s->>'owner')::uuid AND wa.id=(s->>'warehouse_a')::uuid AND wb.id=(s->>'warehouse_b')::uuid
  AND s->>'sender'<>s->>'receiver' AND su.employee=(s->>'employee')::int AND su.manager=(s->>'manager')::int
  AND su.node=(s->>'node')::uuid
  AND su.pins=jsonb_build_object(dst.id::text,jsonb_build_array(v.id,o.id,m.id,wb.id));

CREATE VIEW a07.actors AS
SELECT u.id,ac.project_id,ac.role
FROM public.auth_user u JOIN public.auth_user_groups g ON g.user_id=u.id
JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
LEFT JOIN public.access_control_projectaccess ac ON ac.user_id=u.id AND ac.active
WHERE u.is_active;

CREATE VIEW a07.su AS
SELECT h.id,h.status,l.id AS line,l.qty,h.approved_by_id,h.approved_at,r.manager,h.project_id,l.balance_id,
       sha256(convert_to(jsonb_build_array(r.s,q.request_key,h.id,h.document_no,h.created_by_id,
           h.project_id,h.work_node_id,l.id,l.line_no,l.balance_id,l.qty)::text,'UTF8')) AS fingerprint
FROM a07.route r JOIN public.inventory_stockissue h ON h.created_by_id=r.employee
    AND h.work_node_id=r.node AND h.project_id=(r.s->>'project')::uuid AND h.document_no='SU-'||h.id::text
JOIN public.inventory_stockissueline l ON l.issue_id=h.id AND l.line_no=1 AND l.balance_id=(r.s->>'dst')::uuid
JOIN public.su_request q ON q.issue=h.id AND q.balances=ARRAY[l.balance_id] AND q.quantities=ARRAY[l.qty]
WHERE NOT EXISTS(SELECT FROM public.inventory_stockissueline extra WHERE extra.issue_id=h.id AND extra.id<>l.id);

GRANT SELECT ON ALL TABLES IN SCHEMA a07 TO a07_bridge;
GRANT INSERT ON a07.document,a07.confirmation,a07.leg,a07.cost,a07.envelope TO a07_bridge;
GRANT SELECT ON public.inventory_stockmovement TO a07_bridge;
GRANT SELECT,UPDATE(quantity) ON public.inventory_stocklocationbalance TO a07_bridge;
GRANT SELECT(stock_issue_id,actor_id,project_id,occurred_at,event_type,prior_state,next_state)
    ON public.test_transactions_auditevent TO a07_bridge;

-- A single supported site per pool. Never use an uncommissioned site's stock or a partial cost.
CREATE FUNCTION a07.position_at(site uuid, skip_id uuid DEFAULT NULL) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    WITH entries AS (
        SELECT m.signed_qty qty,c.amount FROM public.inventory_stockmovement m
        LEFT JOIN a07.cost c ON c.movement=m.id
        WHERE m.balance_id=site AND m.id IS DISTINCT FROM skip_id
        UNION ALL SELECT delta,amount FROM a07.leg WHERE balance_id=site
    ), totals AS (
        SELECT sum(qty) qty, CASE WHEN count(*)=count(amount) THEN sum(amount) END AS val FROM entries
    )
    SELECT jsonb_build_object('qty',b.quantity,'value',certified,'average',round(certified/nullif(b.quantity,0),4))
    FROM public.inventory_stocklocationbalance b CROSS JOIN totals t
    CROSS JOIN LATERAL (SELECT CASE WHEN b.quantity=t.qty AND t.val>=0 AND NOT EXISTS(
        SELECT FROM public.inventory_stocklocationbalance other
        WHERE other.pool_id=b.pool_id AND other.id<>site AND other.quantity<>0)
        THEN t.val END AS certified) v WHERE b.id=site
$$;

CREATE FUNCTION a07.context(binding jsonb,actor integer) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('role',CASE WHEN u.id=(s->>'sender')::int THEN 'sender' ELSE 'receiver' END,
        'project_name',project_name,'material_name',material_name,'unit',s->>'unit',
        'source_name',source_name,'destination_name',destination_name,
        'src',a07.position_at((s->>'src')::uuid),'dst',a07.position_at((s->>'dst')::uuid))
    FROM a07.route JOIN a07.actors u ON u.id=actor
    WHERE session_user='a07_web' AND s=binding AND
       ((u.id=(s->>'sender')::int AND sender_active)
         OR (u.id=(s->>'receiver')::int AND receiver_active AND u.project_id=(s->>'project')::uuid AND u.role='OPERATOR'))
    LIMIT 1
$$;
CREATE FUNCTION a07.read_scope(s jsonb,actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT a07.context(s,actor)||jsonb_build_object('documents',coalesce(jsonb_agg(jsonb_build_object(
        'id',d.id,'number','A07-'||d.id,'version',d.version,'quantity',d.quantity,'cost',l.amount,
        'status',CASE WHEN c.document_id IS NULL THEN 'PENDING_RECEIPT' ELSE 'CONFIRMED' END)
        ORDER BY d.created_at DESC),'[]'::jsonb))
    FROM a07.document d LEFT JOIN a07.confirmation c ON c.document_id=d.id
    LEFT JOIN a07.leg l ON l.document_id=d.id AND l.direction='IN' WHERE d.binding=s
$$;

-- Only the bridge may enter this lock-only function. Take the whole affected set
-- in the UUID order of SU, then the authorization fence and live reference locks.
CREATE FUNCTION a07.fence(s jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM id FROM public.inventory_stocklocationbalance
        WHERE pool_id IN ((s->>'general_pool')::uuid,(s->>'project_pool')::uuid) ORDER BY id FOR UPDATE;
    PERFORM singleton FROM a07.anchor WHERE binding=s FOR SHARE;
    PERFORM singleton FROM public.su_scope FOR SHARE;
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR SHARE;
    PERFORM b.id FROM public.inventory_stocklocationbalance b
        JOIN public.inventory_valuationpool p ON p.id=b.pool_id
        JOIN public.projects_party o ON o.id=p.owner_id
        JOIN public.inventory_warehouse w ON w.id=b.warehouse_id
        JOIN public.inventory_material m ON m.id=p.material_id
        WHERE b.id IN ((s->>'src')::uuid,(s->>'dst')::uuid) ORDER BY b.id FOR SHARE OF p,o,w,m;
END $$;

CREATE FUNCTION a07.send(s jsonb,actor integer,k uuid,amount numeric) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ctx jsonb; prior a07.document; result uuid;
BEGIN
    IF k IS NULL OR a07.context(s,actor)->>'role' IS DISTINCT FROM 'sender'
    THEN RAISE insufficient_privilege; END IF;
    PERFORM a07.fence(s);
    ctx := a07.context(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'sender' THEN RAISE insufficient_privilege; END IF;
    IF amount IS NULL OR amount<=0 OR amount>=1e10 OR scale(amount)>4 THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM a07.document WHERE request_key=k;
    IF FOUND THEN
        IF prior.binding<>s OR prior.sender<>actor OR prior.quantity<>amount THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF ctx#>>'{src,value}' IS NULL OR ctx#>>'{dst,value}' IS NULL
       OR (ctx#>>'{src,qty}')::numeric<amount THEN RAISE check_violation; END IF;
    INSERT INTO a07.document(request_key,binding,sender,quantity) VALUES(k,s,actor,amount) RETURNING id INTO result;
    RETURN result;
END $$;

CREATE FUNCTION a07.confirm(s jsonb,actor integer,k uuid,doc uuid,ver uuid,amount numeric) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb; d a07.document; prior a07.confirmation;
    src uuid; dst uuid; book numeric; units numeric; transfer numeric;
BEGIN
    IF k IS NULL OR a07.context(s,actor)->>'role' IS DISTINCT FROM 'receiver'
    THEN RAISE insufficient_privilege; END IF;
    PERFORM a07.fence(s);
    ctx := a07.context(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'receiver' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO d FROM a07.document WHERE id=doc AND binding=s;
    IF NOT FOUND OR d.sender=actor OR d.sender<>(s->>'sender')::int THEN RAISE insufficient_privilege; END IF;
    IF d.version IS DISTINCT FROM ver OR d.quantity IS DISTINCT FROM amount OR scale(amount)>4
    THEN RAISE unique_violation; END IF;
    SELECT * INTO prior FROM a07.confirmation WHERE document_id=doc OR request_key=k;
    IF FOUND THEN
        IF prior.document_id<>doc OR prior.request_key<>k OR prior.receiver<>actor THEN RAISE unique_violation; END IF;
        RETURN doc;
    END IF;
    src := (s->>'src')::uuid;
    dst := (s->>'dst')::uuid;
    units := (ctx#>>'{src,qty}')::numeric;
    book := (ctx#>>'{src,value}')::numeric;
    IF book IS NULL OR units<amount OR ctx#>>'{dst,value}' IS NULL THEN RAISE check_violation; END IF;
    transfer := round(book*amount/units,2);
    INSERT INTO a07.confirmation VALUES(doc,ver,amount,k,actor,clock_timestamp());
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity-amount WHERE id=src AND quantity>=amount;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO a07.leg VALUES(doc,src,'OUT',-amount,-transfer);
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity+amount WHERE id=dst AND quantity+amount<1e10;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO a07.leg VALUES(doc,dst,'IN',amount,transfer);
    IF (a07.position_at(src)->>'value')::numeric IS DISTINCT FROM book-transfer
       OR (a07.position_at(dst)->>'value')::numeric IS DISTINCT FROM (ctx#>>'{dst,value}')::numeric+transfer
    THEN RAISE check_violation; END IF;
    RETURN doc;
END $$;

-- Seal the actual #118 request, header and single line at their creation.
CREATE FUNCTION a07.pin_request() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF session_user<>'su_writer' THEN RAISE insufficient_privilege; END IF;
    INSERT INTO a07.envelope SELECT id,line,fingerprint FROM a07.su WHERE id=NEW.issue AND status='DRAFT';
    IF NOT FOUND THEN RAISE check_violation; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION a07.capture() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope jsonb; proof jsonb; price numeric; request uuid;
    basis jsonb; units numeric; book numeric;
BEGIN
    SELECT s INTO scope FROM a07.route;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    IF NEW.event_kind='OPENING' THEN
        IF session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
        THEN RAISE insufficient_privilege; END IF;
        proof := scope->'origins'->(NEW.balance_id::text);
        IF proof IS NULL THEN RETURN NULL; END IF; -- uncovered native movement, never backfilled
        price := (proof->>'price')::numeric;
        IF price IS NULL OR price<=0 OR price>=1e16 OR scale(price)>4
           OR (proof->>'quantity')::numeric IS DISTINCT FROM NEW.signed_qty
           OR proof->>'currency' IS DISTINCT FROM scope->>'currency'
           OR proof->>'unit' IS DISTINCT FROM scope->>'unit'
           OR (proof->>'document')::uuid IS NULL
        THEN RAISE check_violation; END IF;
        INSERT INTO a07.cost(movement,opening,amount)
            VALUES(NEW.id,(proof->>'document')::uuid,round(NEW.signed_qty*price,2));
    ELSE
        IF NEW.event_kind<>'ISSUE' OR session_user<>'su_review'
        THEN RAISE insufficient_privilege; END IF;
        SELECT u.id INTO request FROM a07.su u JOIN a07.envelope e
            ON e.issue=u.id AND e.line=u.line AND e.fingerprint=u.fingerprint
            WHERE u.line=NEW.issue_line_id AND u.status='DRAFT' AND u.balance_id=NEW.balance_id AND u.qty=-NEW.signed_qty;
        IF NOT FOUND THEN RAISE check_violation; END IF;
        -- #13 appends the movement before the debit. Exclude exactly this UUID.
        basis := a07.position_at(NEW.balance_id,NEW.id);
        units := (basis->>'qty')::numeric;
        book := (basis->>'value')::numeric;
        IF book IS NULL OR units < -NEW.signed_qty OR NOT EXISTS(
            SELECT FROM a07.leg l JOIN a07.document d ON d.id=l.document_id
            WHERE l.direction='IN' AND l.balance_id=NEW.balance_id AND d.binding=scope)
        THEN RAISE check_violation; END IF;
        INSERT INTO a07.cost(movement,issue,amount,basis_qty,basis_value)
            VALUES(NEW.id,request,round(NEW.signed_qty*book/units,2),units,book);
    END IF;
    RETURN NULL;
END $$;

-- Deferred on the native ISSUE, not on the optional existence of a cost row.
CREATE FUNCTION a07.complete_issue() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF session_user<>'su_review' OR NOT EXISTS(
        SELECT FROM a07.su u JOIN a07.envelope e ON e.issue=u.id AND e.line=u.line AND e.fingerprint=u.fingerprint
        JOIN a07.cost c ON c.issue=e.issue AND c.movement=NEW.id
        JOIN a07.actors manager ON manager.id=u.manager AND manager.project_id=u.project_id AND manager.role='MANAGER'
        JOIN public.test_transactions_auditevent audit ON audit.stock_issue_id=u.id AND audit.actor_id=u.manager
            AND audit.project_id=u.project_id AND audit.occurred_at=u.approved_at AND audit.event_type='APPROVED'
            AND audit.prior_state='DRAFT' AND audit.next_state='APPROVED'
        JOIN public.inventory_stocklocationbalance b ON b.id=u.balance_id
        WHERE u.status='APPROVED' AND u.approved_by_id=u.manager AND u.line=NEW.issue_line_id
          AND u.balance_id=NEW.balance_id AND u.qty=-NEW.signed_qty AND b.quantity=c.basis_qty-u.qty
          AND c.amount=-round(c.basis_value*u.qty/c.basis_qty,2)
          AND (a07.position_at(b.id)->>'value')::numeric=c.basis_value+c.amount
    ) THEN RAISE EXCEPTION 'Incomplete SU witness' USING ERRCODE='23514',CONSTRAINT='a07_complete_issue'; END IF;
    RETURN NULL;
END $$;

DO $$
DECLARE f regprocedure;
BEGIN
    FOR f IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace='a07'::regnamespace AND proname<>'fence'
    LOOP EXECUTE format('ALTER FUNCTION %s OWNER TO a07_bridge',f); END LOOP;
END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA a07 FROM PUBLIC,a07_web;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA a07 FROM PUBLIC,a07_web;
GRANT EXECUTE ON FUNCTION a07.fence TO a07_bridge;
GRANT EXECUTE ON FUNCTION a07.read_scope,a07.send,a07.confirm TO a07_web;
CREATE TRIGGER a07_pin AFTER INSERT ON public.su_request FOR EACH ROW EXECUTE FUNCTION a07.pin_request();
CREATE TRIGGER a07_capture AFTER INSERT ON public.inventory_stockmovement FOR EACH ROW EXECUTE FUNCTION a07.capture();
CREATE CONSTRAINT TRIGGER a07_complete AFTER INSERT ON public.inventory_stockmovement
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.event_kind='ISSUE')
    EXECUTE FUNCTION a07.complete_issue();

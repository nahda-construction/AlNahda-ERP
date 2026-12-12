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
       OR to_regnamespace('v03') IS NULL OR to_regnamespace('v04') IS NOT NULL
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE tr_bridge NOLOGIN NOINHERIT;
CREATE SCHEMA tr;
REVOKE ALL ON SCHEMA tr FROM PUBLIC;
GRANT USAGE ON SCHEMA tr TO tr_bridge,tr_web;
CREATE TABLE tr.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    sender_active boolean NOT NULL DEFAULT true, receiver_active boolean NOT NULL DEFAULT true
);
CREATE TRIGGER pinned BEFORE UPDATE OF binding,expires OR DELETE ON tr.anchor
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE TABLE tr.request (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_key uuid UNIQUE NOT NULL,
    digest bytea NOT NULL,
    actor int NOT NULL REFERENCES public.auth_user,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE tr.document (
    id uuid PRIMARY KEY REFERENCES tr.request,
    singleton boolean UNIQUE NOT NULL DEFAULT true CHECK(singleton),
    src uuid NOT NULL REFERENCES v03.origin(balance),
    dst uuid NOT NULL REFERENCES v03.origin(balance),
    quantity numeric NOT NULL CHECK(quantity=8),
    CHECK(src<>dst)
);
-- The receiving employee records an independent original, before confirming it.
CREATE TABLE tr.proof (
    id uuid PRIMARY KEY REFERENCES tr.request,
    doc uuid NOT NULL REFERENCES tr.document,
    prior int NOT NULL CHECK(prior IN (2,3)),
    reference text UNIQUE NOT NULL CHECK(reference ~ '^[A-Z0-9-]{1,80}$'),
    quantity numeric NOT NULL CHECK(quantity>0),
    UNIQUE(doc,prior),
    UNIQUE(id,doc,prior,quantity)
);
CREATE TABLE tr.leg (
    id uuid PRIMARY KEY REFERENCES tr.request,
    doc uuid NOT NULL REFERENCES tr.document,
    prior int NOT NULL,
    kind text NOT NULL,
    balance uuid NOT NULL REFERENCES v03.origin(balance),
    proof uuid UNIQUE,
    quantity numeric NOT NULL CHECK(quantity>0),
    average numeric NOT NULL CHECK(average=110),
    amount numeric GENERATED ALWAYS AS (quantity*average) STORED,
    UNIQUE(doc,prior),
    FOREIGN KEY(proof,doc,prior,quantity) REFERENCES tr.proof(id,doc,prior,quantity),
    CHECK((kind='OUT' AND prior=1 AND proof IS NULL) OR
          (kind='IN' AND prior IN (2,3) AND proof IS NOT NULL))
);
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['request','document','proof','leg'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON tr.%I
            FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()',tab);
    END LOOP;
END $$;

CREATE VIEW tr.route AS
SELECT s, a.sender_active,a.receiver_active,p.name AS project_name,m.name AS material_name,
       wa.name AS source_name,wb.name AS destination_name,su.employee,su.manager,su.node
FROM tr.anchor a CROSS JOIN LATERAL (SELECT a.binding AS s) pin
JOIN pg_database db ON db.datname=current_database()
JOIN public.su_scope su ON su.db_oid=db.oid AND su.nonce=(s->>'nonce')::uuid
JOIN public.projects_project p ON p.id=su.project AND p.status='ACTIVE'
JOIN public.projects_party o ON o.id=p.owner_party_id AND o.active AND o.identity_kind='COMPANY'
JOIN public.inventory_material m ON m.id=(s->>'material')::uuid AND m.active
    AND m.base_unit=s->>'unit' AND m.valuation_method='MWA'
JOIN public.inventory_valuationpool v ON v.id=(s->>'pool')::uuid AND v.status='ACTIVE'
    AND v.scope_type='PROJECT_STOCK' AND v.project_id=p.id AND v.material_id=m.id AND v.owner_id=o.id
JOIN public.inventory_stocklocationbalance src ON src.id=(s->>'src')::uuid
    AND src.pool_id=v.id AND src.stock_state='AVAILABLE'
JOIN public.inventory_stocklocationbalance dst ON dst.id=(s->>'dst')::uuid
    AND dst.pool_id=v.id AND dst.stock_state='AVAILABLE'
JOIN public.inventory_warehouse wa ON wa.id=src.warehouse_id AND wa.active
JOIN public.inventory_warehouse wb ON wb.id=dst.warehouse_id AND wb.active AND wb.id<>wa.id
WHERE a.expires>clock_timestamp() AND su.expires>clock_timestamp()
  AND db.oid=(s->>'oid')::oid AND db.datname=s->>'database' AND s->>'role'='tr_web'
  AND db.datname ~ '^erp_su_[a-f0-9]{12}$' AND current_setting('cluster_name')='nahda-c02a-'||right(db.datname,12)
  AND current_setting('server_version_num')::int/10000=18 AND host(inet_server_addr())='127.0.0.1'
  AND inet_server_port()=5432 AND current_setting('transaction_isolation')='read committed'
  AND s->>'currency'='EGP' AND s->>'state'='AVAILABLE' AND p.id=(s->>'project')::uuid
  AND o.id=(s->>'owner')::uuid AND wa.id=(s->>'warehouse_a')::uuid AND wb.id=(s->>'warehouse_b')::uuid
  AND s->>'sender'<>s->>'receiver' AND su.employee=(s->>'employee')::int AND su.manager=(s->>'manager')::int
  AND su.node=(s->>'node')::uuid
  AND su.pins=jsonb_build_object(src.id::text,jsonb_build_array(v.id,o.id,m.id,wa.id));

CREATE VIEW tr.actors AS
SELECT u.id,ac.project_id,ac.role
FROM public.auth_user u JOIN public.auth_user_groups g ON g.user_id=u.id
JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
LEFT JOIN public.access_control_projectaccess ac ON ac.user_id=u.id AND ac.active
WHERE u.is_active;


-- v03.stock certifies the pair before OUT. After OUT reconcile its frozen
-- opening parts with native quantities and these legs, never write a T site.
CREATE VIEW tr.position AS
WITH moves AS (
    SELECT doc, count(*) AS n, sum(CASE kind WHEN 'OUT' THEN quantity ELSE -quantity END) AS t,
           sum(CASE kind WHEN 'OUT' THEN amount ELSE -amount END) AS tv,
           max(average) FILTER (WHERE kind='OUT') AS basis
    FROM tr.leg GROUP BY doc
), sites AS (
    SELECT l.pool, o.balance, l.quantity, p.cost,
           l.quantity=m.signed_qty+coalesce((SELECT sum(CASE kind WHEN 'OUT' THEN -quantity ELSE quantity END)
               FROM tr.leg WHERE balance=l.balance),0) AS reconciled
    FROM v03.location l JOIN v03.origin o ON o.balance=l.balance AND o.source->'identity'=l.identity
    JOIN v03.part p ON p.movement=o.movement
    JOIN public.inventory_stockmovement m ON m.id=o.movement AND m.balance_id=l.balance AND m.event_kind='OPENING'
)
SELECT r.*,a.quantity AS a,b.quantity AS b,coalesce(g.t,0) AS transit,coalesce(g.tv,0) AS transit_value,
       a.cost+b.cost AS total,coalesce(g.basis,v.average) AS average,d.id AS doc,d.quantity,
       CASE WHEN d.id IS NULL THEN 0 ELSE 1+coalesce(g.n,0) END AS version
FROM tr.route r JOIN sites a ON a.balance=(s->>'src')::uuid
JOIN sites b ON b.balance=(s->>'dst')::uuid JOIN v03.stock v ON v.pool=a.pool
LEFT JOIN tr.document d ON true LEFT JOIN moves g ON g.doc=d.id
WHERE a.reconciled AND b.reconciled AND a.quantity+b.quantity+coalesce(g.t,0)=20
  AND a.cost+b.cost=2200 AND coalesce(g.basis,v.average)=110
  AND coalesce(g.t,0)>=0 AND coalesce(g.tv,0)=coalesce(g.t,0)*110
  AND (SELECT count(*) FROM public.inventory_stockmovement)=2
  AND (SELECT count(*) FROM public.inventory_stocklocationbalance)=2
  AND NOT EXISTS (SELECT FROM st.leg);

CREATE FUNCTION tr.read_scope(binding jsonb,who integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('project_name',project_name,'material_name',material_name,
        'source_name',source_name,'destination_name',destination_name,
        'role',CASE WHEN sending THEN 'sender' ELSE 'receiver' END,
        'a',a,'b',b,'transit',transit,'transit_value',transit_value,'total',total,'average',average,
        'doc',x.doc,'quantity',x.quantity,'version',version,
        'actions',CASE WHEN sending AND version=0 THEN ARRAY['create']
                       WHEN sending AND version=1 THEN ARRAY['send']
                       WHEN NOT sending AND transit>0 THEN ARRAY[CASE WHEN p.id IS NULL THEN 'proof' ELSE 'receive' END]
                       ELSE ARRAY[]::text[] END,
        'proofs',CASE WHEN p.id IS NULL THEN '[]'::jsonb ELSE jsonb_build_array(to_jsonb(p)) END,
        'legs',coalesce((SELECT jsonb_agg(jsonb_build_object('id',l.id,'kind',l.kind,'quantity',l.quantity,
            'amount',l.amount,'reference',o.reference,'actor',j.actor,'at',j.at) ORDER BY l.prior)
            FROM tr.leg l JOIN tr.request j ON j.id=l.id LEFT JOIN tr.proof o ON o.id=l.proof
            WHERE l.doc=x.doc),'[]'::jsonb))
    FROM tr.position x JOIN tr.actors u ON u.id=who AND u.project_id=(s->>'project')::uuid AND u.role='OPERATOR'
    CROSS JOIN LATERAL (SELECT who=(s->>'sender')::int AS sending) side
    LEFT JOIN tr.proof p ON p.doc=x.doc AND p.prior=x.version
    WHERE session_user='tr_web' AND s=binding AND
        ((sending AND sender_active) OR (who=(s->>'receiver')::int AND receiver_active))
$$;

GRANT SELECT ON ALL TABLES IN SCHEMA tr TO tr_bridge;
GRANT INSERT ON tr.document,tr.request,tr.leg,tr.proof TO tr_bridge;
GRANT SELECT,UPDATE(quantity) ON public.inventory_stocklocationbalance TO tr_bridge;

CREATE FUNCTION tr.fence(s jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM id FROM tr.document FOR UPDATE;
    PERFORM id FROM public.inventory_stocklocationbalance
        WHERE pool_id =(s->>'pool')::uuid ORDER BY id FOR UPDATE;
    PERFORM singleton FROM tr.anchor WHERE binding=s FOR SHARE;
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

CREATE FUNCTION tr.act(s jsonb,who integer,k uuid,op text,d uuid,rev int,e uuid,q numeric,ref text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    prior_request tr.request;
    fingerprint bytea;
    result uuid;
    site uuid;
    units numeric;
    available numeric;
    expected_role text;
BEGIN
    expected_role := CASE WHEN op IN ('create','send') THEN 'sender' ELSE 'receiver' END;
    IF k IS NULL OR op IS NULL OR ref IS NULL OR op NOT IN ('create','send','proof','receive')
       OR (op='receive')<>(e IS NOT NULL) OR (op IN ('create','proof'))<>(q IS NOT NULL)
       OR (op='proof')<>(ref<>'') OR q<=0 OR scale(q)>4
       OR tr.read_scope(s,who)->>'role' IS DISTINCT FROM expected_role
    THEN RAISE insufficient_privilege; END IF;

    PERFORM tr.fence(s);
    ctx := tr.read_scope(s,who);
    IF ctx->>'role' IS DISTINCT FROM expected_role THEN RAISE insufficient_privilege; END IF;
    fingerprint := sha256(convert_to(jsonb_build_array(s,who,op,d,rev,e,q,ref)::text,'UTF8'));
    SELECT * INTO prior_request FROM tr.request WHERE request_key=k;
    IF FOUND THEN
        IF prior_request.digest<>fingerprint THEN RAISE unique_violation; END IF;
        RETURN prior_request.id;
    END IF;
    IF rev IS DISTINCT FROM (ctx->>'version')::int OR d IS DISTINCT FROM (ctx->>'doc')::uuid
       OR NOT (ctx->'actions' ? op) THEN RAISE serialization_failure; END IF;

    INSERT INTO tr.request(request_key,digest,actor) VALUES(k,fingerprint,who) RETURNING id INTO result;
    IF op='create' THEN
        INSERT INTO tr.document(id,src,dst,quantity) VALUES(result,(s->>'src')::uuid,(s->>'dst')::uuid,q);
    ELSIF op='proof' THEN
        available := (ctx->>'transit')::numeric;
        IF q>available OR (rev=2 AND q<>3) OR (rev=3 AND q<>available) THEN RAISE check_violation; END IF;
        INSERT INTO tr.proof VALUES(result,d,rev,ref,q);
    ELSE
        IF op='send' THEN
            site := (s->>'src')::uuid;
            units := (ctx->>'quantity')::numeric;
            UPDATE public.inventory_stocklocationbalance SET quantity=quantity-units
                WHERE id=site AND quantity>=units;
        ELSE
            site := (s->>'dst')::uuid;
            SELECT p.quantity INTO units FROM tr.proof p JOIN tr.request j ON j.id=p.id
                WHERE p.doc=d AND p.id=e AND p.prior=rev AND j.actor=who;
            IF units IS NULL OR units>(ctx->>'transit')::numeric THEN RAISE check_violation; END IF;
            UPDATE public.inventory_stocklocationbalance SET quantity=quantity+units WHERE id=site;
        END IF;
        IF NOT FOUND THEN RAISE check_violation; END IF;
        INSERT INTO tr.leg(id,doc,prior,kind,balance,proof,quantity,average)
            VALUES(result,d,rev,CASE WHEN op='send' THEN 'OUT' ELSE 'IN' END,site,e,units,(ctx->>'average')::numeric);
        IF tr.read_scope(s,who) IS NULL THEN RAISE check_violation; END IF;
    END IF;
    RETURN result;
END $$;

ALTER FUNCTION tr.read_scope OWNER TO tr_bridge;
ALTER FUNCTION tr.act OWNER TO tr_bridge;
REVOKE ALL ON ALL TABLES IN SCHEMA tr FROM PUBLIC,tr_web;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA tr FROM PUBLIC,tr_web;
GRANT EXECUTE ON FUNCTION tr.fence TO tr_bridge;
GRANT EXECUTE ON FUNCTION tr.read_scope,tr.act TO tr_web;

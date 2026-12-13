-- Explicit owner installation in a fresh, empty, disposable database only.
DO $$
BEGIN
    IF current_database() !~ '^erp_sp_[a-f0-9]{12}$'
       OR current_setting('cluster_name')<>'nahda-sp-'||right(current_database(),12)
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR current_setting('server_version_num')::int/10000<>18
       OR NOT EXISTS(SELECT FROM pg_database b
           WHERE b.datname=current_database() AND session_user=pg_get_userbyid(b.datdba))
       OR EXISTS(SELECT FROM public.inventory_stockmovement)
       OR EXISTS(SELECT FROM public.inventory_stockissue)
       OR EXISTS(SELECT FROM public.inventory_stocklocationbalance WHERE quantity<>0)
       OR to_regnamespace('v03') IS NOT NULL OR to_regnamespace('v04') IS NOT NULL
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE sp_bridge NOLOGIN NOINHERIT;
CREATE SCHEMA sp;
REVOKE ALL ON SCHEMA sp FROM PUBLIC;
GRANT USAGE ON SCHEMA sp TO sp_bridge,sp_web;
CREATE TABLE sp.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    sender_active boolean NOT NULL DEFAULT true, receiver_active boolean NOT NULL DEFAULT true
);
CREATE TRIGGER pinned BEFORE UPDATE OF binding,expires OR DELETE ON sp.anchor
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE TABLE sp.origin (
    movement uuid PRIMARY KEY REFERENCES public.inventory_stockmovement,
    document uuid UNIQUE NOT NULL,
    balance uuid UNIQUE NOT NULL REFERENCES public.inventory_stocklocationbalance,
    source jsonb NOT NULL,
    digest text NOT NULL CHECK(digest=encode(sha256(convert_to(source::text,'UTF8')),'hex'))
);
CREATE TABLE sp.piece (
    id uuid PRIMARY KEY, label text UNIQUE NOT NULL, movement uuid NOT NULL REFERENCES sp.origin,
    cost numeric NOT NULL CHECK(cost>0), UNIQUE(id,cost)
);
CREATE TABLE sp.custody (
    piece uuid PRIMARY KEY REFERENCES sp.piece,
    balance uuid NOT NULL REFERENCES public.inventory_stocklocationbalance
);

-- Fixture owner only. Capture a complete signed batch in the opening transaction.
CREATE FUNCTION sp.capture() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE s jsonb; units numeric;
BEGIN
    SELECT binding INTO STRICT s FROM sp.anchor WHERE expires>clock_timestamp();
    SELECT m.signed_qty INTO STRICT units FROM public.inventory_stockmovement m
        JOIN public.inventory_stocklocationbalance b ON b.id=m.balance_id
        WHERE m.id=NEW.movement AND m.event_kind='OPENING' AND m.balance_id=NEW.balance
          AND pg_xact_status(m.xmin::text::xid8)='in progress' AND b.quantity=m.signed_qty;
    IF NEW.source IS DISTINCT FROM s->'sources'->(NEW.balance::text)
       OR NEW.balance::text IS DISTINCT FROM NEW.source->>'balance'
       OR NEW.source->>'owner' IS DISTINCT FROM s->>'owner'
       OR NEW.source->>'material' IS DISTINCT FROM s->>'material'
       OR NEW.source->>'unit' IS DISTINCT FROM s->>'unit'
       OR NEW.source->>'currency' IS DISTINCT FROM s->>'currency'
       OR NEW.source->>'pool' IS DISTINCT FROM (
           SELECT pool_id::text FROM public.inventory_stocklocationbalance WHERE id=NEW.balance)
       OR NEW.document::text IS DISTINCT FROM NEW.source->>'document'
       OR jsonb_array_length(NEW.source->'items') IS DISTINCT FROM units
    THEN RAISE check_violation; END IF;
    INSERT INTO sp.piece SELECT id,label,NEW.movement,cost
        FROM jsonb_to_recordset(NEW.source->'items') x(id uuid,label text,cost numeric);
    INSERT INTO sp.custody SELECT id,NEW.balance FROM sp.piece WHERE movement=NEW.movement;
    RETURN NULL;
END $$;
CREATE TRIGGER capture AFTER INSERT ON sp.origin FOR EACH ROW EXECUTE FUNCTION sp.capture();

CREATE TABLE sp.document (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), version uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
    request_key uuid UNIQUE NOT NULL, binding jsonb NOT NULL, sender integer NOT NULL REFERENCES public.auth_user,
    piece uuid NOT NULL, cost numeric NOT NULL, FOREIGN KEY(piece,cost) REFERENCES sp.piece(id,cost),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(id,version,piece,cost)
);
CREATE TABLE sp.confirmation (
    document_id uuid PRIMARY KEY, version uuid NOT NULL, piece uuid UNIQUE NOT NULL, cost numeric NOT NULL,
    request_key uuid UNIQUE NOT NULL, receiver integer NOT NULL REFERENCES public.auth_user,
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(document_id,version,piece,cost) REFERENCES sp.document(id,version,piece,cost)
);
CREATE TABLE sp.leg (
    document_id uuid NOT NULL REFERENCES sp.confirmation,
    balance_id uuid NOT NULL REFERENCES public.inventory_stocklocationbalance,
    direction text NOT NULL, delta integer NOT NULL, amount numeric NOT NULL,
    PRIMARY KEY(document_id,direction), UNIQUE(document_id,balance_id),
    CHECK((direction='OUT' AND delta=-1 AND amount<0) OR (direction='IN' AND delta=1 AND amount>0))
);
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['document','confirmation','leg','origin','piece'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON sp.%I
            FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()',tab);
    END LOOP;
END $$;

-- Fixed views expose only the commissioned pair and SU witness to the non-login bridge.
CREATE VIEW sp.route AS
SELECT s, a.sender_active,a.receiver_active,p.name AS project_name,m.name AS material_name,
       wa.name AS source_name,wb.name AS destination_name
FROM sp.anchor a CROSS JOIN LATERAL (SELECT a.binding AS s) pin
JOIN pg_database db ON db.datname=current_database()
JOIN public.projects_project p ON p.id=(s->>'project')::uuid AND p.status='ACTIVE'
JOIN public.projects_party o ON o.id=p.owner_party_id AND o.active AND o.identity_kind='COMPANY'
JOIN public.inventory_material m ON m.id=(s->>'material')::uuid AND m.active
    AND m.base_unit=s->>'unit' AND m.valuation_method='SPECIFIC'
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
WHERE a.expires>clock_timestamp()
  AND db.oid=(s->>'oid')::oid AND db.datname=s->>'database' AND s->>'role'='sp_web'
  AND db.datname ~ '^erp_sp_[a-f0-9]{12}$' AND current_setting('cluster_name')='nahda-sp-'||right(db.datname,12)
  AND current_setting('server_version_num')::int/10000=18 AND host(inet_server_addr())='127.0.0.1'
  AND inet_server_port()=5432 AND current_setting('transaction_isolation')='read committed'
  AND s->>'currency'='EGP' AND s->>'state'='AVAILABLE' AND p.id=(s->>'project')::uuid
  AND o.id=(s->>'owner')::uuid AND wa.id=(s->>'warehouse_a')::uuid AND wb.id=(s->>'warehouse_b')::uuid
  AND s->>'sender'<>s->>'receiver';

CREATE VIEW sp.actors AS
SELECT u.id,ac.project_id,ac.role
FROM public.auth_user u JOIN public.auth_user_groups g ON g.user_id=u.id
JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
LEFT JOIN public.access_control_projectaccess ac ON ac.user_id=u.id AND ac.active
WHERE u.is_active;

GRANT SELECT ON ALL TABLES IN SCHEMA sp TO sp_bridge;
GRANT INSERT ON sp.document,sp.confirmation,sp.leg TO sp_bridge;
GRANT UPDATE(balance) ON sp.custody TO sp_bridge;
GRANT SELECT ON public.inventory_stockmovement TO sp_bridge;
GRANT SELECT,UPDATE(quantity) ON public.inventory_stocklocationbalance TO sp_bridge;

-- Cost travels with each identity. Check the entire pool and both opening sources.
CREATE FUNCTION sp.position(site uuid) RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('qty',b.quantity,'value',CASE WHEN b.quantity=count(p.id)
        AND NOT EXISTS(SELECT FROM public.inventory_stocklocationbalance other
            WHERE other.pool_id=b.pool_id AND other.id<>site AND other.quantity<>0)
        AND EXISTS(SELECT FROM sp.origin o JOIN sp.anchor a ON o.source=a.binding->'sources'->(site::text)
            JOIN public.inventory_stockmovement m ON m.id=o.movement AND m.balance_id=site AND m.event_kind='OPENING'
            WHERE o.balance=site AND o.source->>'pool'=b.pool_id::text
              AND m.signed_qty=(SELECT count(*) FROM sp.piece i WHERE i.movement=m.id))
        AND NOT EXISTS(SELECT FROM public.inventory_stockmovement m LEFT JOIN sp.origin o ON o.movement=m.id
            WHERE m.balance_id=site AND o.movement IS NULL)
        AND b.quantity=(SELECT sum(signed_qty) FROM public.inventory_stockmovement WHERE balance_id=site)
            +coalesce((SELECT sum(delta) FROM sp.leg WHERE balance_id=site),0)
        THEN sum(p.cost) END)
    FROM public.inventory_stocklocationbalance b LEFT JOIN sp.custody h ON h.balance=b.id
    LEFT JOIN sp.piece p ON p.id=h.piece WHERE b.id=site GROUP BY b.id
$$;

CREATE FUNCTION sp.context(binding jsonb,actor integer) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('role',CASE WHEN u.id=(s->>'sender')::int THEN 'sender' ELSE 'receiver' END,
        'project_name',project_name,'material_name',material_name,'unit',s->>'unit',
        'source_name',source_name,'destination_name',destination_name,
        'src',sp.position((s->>'src')::uuid),'dst',sp.position((s->>'dst')::uuid))
    FROM sp.route JOIN sp.actors u ON u.id=actor
    WHERE session_user='sp_web' AND s=binding AND
       ((u.id=(s->>'sender')::int AND sender_active)
         OR (u.id=(s->>'receiver')::int AND receiver_active AND u.project_id=(s->>'project')::uuid AND u.role='OPERATOR'))
    LIMIT 1
$$;
CREATE FUNCTION sp.read_scope(binding jsonb,actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT context || jsonb_build_object('eligible',ok,'piece',p.id,'label',p.label,'cost',p.cost,
        'digest',o.digest,'origin',o.document,'available',ok AND h.balance=(binding->>'src')::uuid,
        'documents',coalesce((SELECT jsonb_agg(jsonb_build_object('id',d.id,'version',d.version,
            'piece',d.piece,'status',CASE WHEN c.document_id IS NOT NULL THEN 'CONFIRMED'
                WHEN h.balance=(binding->>'dst')::uuid THEN 'UNAVAILABLE' ELSE 'PENDING_RECEIPT' END)
            ORDER BY d.created_at) FROM sp.document d LEFT JOIN sp.confirmation c ON c.document_id=d.id
            WHERE d.binding=$1 AND d.piece=p.id),'[]'::jsonb))
    FROM (SELECT sp.context(binding,actor) AS context) x
    CROSS JOIN LATERAL (SELECT context#>>'{src,value}' IS NOT NULL AND context#>>'{dst,value}' IS NOT NULL AS ok) valid
    LEFT JOIN sp.piece p ON p.id=(binding->>'piece')::uuid AND p.label='U2'
    LEFT JOIN sp.origin o ON o.movement=p.movement AND o.balance=(binding->>'src')::uuid
    LEFT JOIN sp.custody h ON h.piece=p.id
    WHERE context IS NOT NULL
$$;

CREATE FUNCTION sp.fence(s jsonb,doc uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM id FROM public.inventory_stocklocationbalance
        WHERE pool_id IN ((s->>'general_pool')::uuid,(s->>'project_pool')::uuid) ORDER BY id FOR UPDATE;
    PERFORM singleton FROM sp.anchor WHERE binding=s FOR SHARE;
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR SHARE;
    PERFORM b.id FROM public.inventory_stocklocationbalance b
        JOIN public.inventory_valuationpool p ON p.id=b.pool_id
        JOIN public.projects_party o ON o.id=p.owner_id
        JOIN public.inventory_warehouse w ON w.id=b.warehouse_id
        JOIN public.inventory_material m ON m.id=p.material_id
        WHERE b.id IN ((s->>'src')::uuid,(s->>'dst')::uuid) ORDER BY b.id FOR SHARE OF p,o,w,m;
    PERFORM id FROM sp.document WHERE id=doc FOR UPDATE;
    PERFORM piece FROM sp.custody ORDER BY piece FOR UPDATE;
END $$;

CREATE FUNCTION sp.send(s jsonb,actor integer,k uuid,item uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ctx jsonb; prior sp.document; result uuid;
BEGIN
    IF k IS NULL OR sp.context(s,actor)->>'role' IS DISTINCT FROM 'sender'
    THEN RAISE insufficient_privilege; END IF;
    PERFORM sp.fence(s,NULL);
    ctx := sp.read_scope(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'sender' THEN RAISE insufficient_privilege; END IF;
    IF item IS NULL OR item IS DISTINCT FROM (ctx->>'piece')::uuid OR ctx->>'digest' IS NULL
       OR NOT (ctx->>'eligible')::boolean THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM sp.document WHERE request_key=k;
    IF FOUND THEN
        IF prior.binding<>s OR prior.sender<>actor OR prior.piece<>item THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF (ctx->>'available')::boolean IS NOT TRUE THEN RAISE check_violation; END IF;
    INSERT INTO sp.document(request_key,binding,sender,piece,cost)
        VALUES(k,s,actor,item,(ctx->>'cost')::numeric) RETURNING id INTO result;
    RETURN result;
END $$;

CREATE FUNCTION sp.confirm(s jsonb,actor integer,k uuid,doc uuid,ver uuid,item uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ctx jsonb; d sp.document; prior sp.confirmation; src uuid; dst uuid;
BEGIN
    IF k IS NULL OR sp.context(s,actor)->>'role' IS DISTINCT FROM 'receiver'
    THEN RAISE insufficient_privilege; END IF;
    PERFORM sp.fence(s,doc);
    ctx := sp.read_scope(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'receiver' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO d FROM sp.document WHERE id=doc AND binding=s;
    IF NOT FOUND OR d.sender=actor OR d.sender<>(s->>'sender')::int THEN RAISE insufficient_privilege; END IF;
    IF d.version IS DISTINCT FROM ver OR d.piece IS DISTINCT FROM item OR d.piece IS DISTINCT FROM (ctx->>'piece')::uuid
       OR d.cost IS DISTINCT FROM (ctx->>'cost')::numeric OR ctx->>'digest' IS NULL
       OR NOT (ctx->>'eligible')::boolean THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM sp.confirmation WHERE document_id=doc OR request_key=k;
    IF FOUND THEN
        IF prior.document_id<>doc OR prior.request_key<>k OR prior.receiver<>actor THEN RAISE unique_violation; END IF;
        RETURN doc;
    END IF;
    IF (ctx->>'available')::boolean IS NOT TRUE THEN RAISE check_violation; END IF;
    src := (s->>'src')::uuid;
    dst := (s->>'dst')::uuid;
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity-1 WHERE id=src AND quantity>=1;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity+1 WHERE id=dst;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    UPDATE sp.custody SET balance=dst WHERE piece=item AND balance=src;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO sp.confirmation(document_id,version,piece,cost,request_key,receiver)
        VALUES(doc,ver,item,d.cost,k,actor);
    INSERT INTO sp.leg VALUES(doc,src,'OUT',-1,-d.cost),(doc,dst,'IN',1,d.cost);
    IF (sp.position(src)->>'value')::numeric IS DISTINCT FROM (ctx#>>'{src,value}')::numeric-d.cost
       OR (sp.position(dst)->>'value')::numeric IS DISTINCT FROM (ctx#>>'{dst,value}')::numeric+d.cost
    THEN RAISE check_violation; END IF;
    RETURN doc;
END $$;

DO $$
DECLARE f regprocedure;
BEGIN
    FOR f IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace='sp'::regnamespace AND proname NOT IN ('fence','capture')
    LOOP EXECUTE format('ALTER FUNCTION %s OWNER TO sp_bridge',f); END LOOP;
END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA sp FROM PUBLIC,sp_web;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA sp FROM PUBLIC,sp_web;
GRANT EXECUTE ON FUNCTION sp.fence TO sp_bridge;
GRANT EXECUTE ON FUNCTION sp.read_scope,sp.send,sp.confirm TO sp_web;

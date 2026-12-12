-- Installed only in the disposable #155 owner's transaction before the first request.
DO $$
BEGIN
    IF current_user<>session_user OR current_database() !~ '^erp_durable_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR current_setting('cluster_name') <> 'c02-04-'||right(current_database(),12)
       OR NOT EXISTS (
           SELECT FROM pg_database db JOIN d.anchor a ON a.expires>clock_timestamp()
           JOIN p11.scope s ON s.binding=current_setting('v04.binding')::jsonb
           WHERE db.datname=current_database() AND pg_get_userbyid(db.datdba)=session_user
             AND a.binding @> jsonb_build_object('database',db.datname,'oid',db.oid::int,'role','d_web')
             AND a.binding->>'nonce' IS NOT NULL
             AND s.binding=a.binding||jsonb_build_object('project',s.project,'role','p11_web')
             AND s.id=current_setting('v04.scope')::uuid AND s.route='FORMAL')
       OR EXISTS(SELECT FROM p11.event) OR EXISTS(SELECT FROM d.task)
       OR EXISTS(SELECT FROM public.inventory_stockmovement)
       OR to_regnamespace('v03') IS NOT NULL
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE v04_writer NOLOGIN NOINHERIT;
CREATE SCHEMA v04;
REVOKE ALL ON SCHEMA v04 FROM PUBLIC;
GRANT USAGE ON SCHEMA v04 TO v04_writer,p11_owner;

CREATE VIEW v04.site AS
SELECT s.id AS task,b.id AS balance,b.quantity,p.id AS pool,p.owner_id AS owner,
       p.material_id AS material,b.warehouse_id AS warehouse,s.project,s.node,s.unit,s.currency,s.code
FROM p11.scope s
JOIN public.projects_project j ON j.id=s.project AND j.status='ACTIVE'
JOIN public.projects_party o ON o.id=j.owner_party_id AND o.active
JOIN public.inventory_material m ON m.code=s.code AND m.base_unit=s.unit AND m.active
JOIN public.inventory_valuationpool p ON p.material_id=m.id AND p.owner_id=o.id AND p.project_id=j.id
    AND p.scope_type='PROJECT_STOCK' AND p.status='ACTIVE'
JOIN public.inventory_stocklocationbalance b ON b.pool_id=p.id AND b.stock_state='AVAILABLE'
JOIN public.inventory_warehouse w ON w.id=b.warehouse_id AND w.active
WHERE s.route='FORMAL';

CREATE TABLE v04.destination (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    task uuid UNIQUE NOT NULL REFERENCES p11.scope,
    balance uuid UNIQUE NOT NULL REFERENCES public.inventory_stocklocationbalance,
    identity jsonb NOT NULL
);
INSERT INTO v04.destination(task,balance,identity)
SELECT task,balance,to_jsonb(s)-'quantity' FROM v04.site s
WHERE task=current_setting('v04.scope')::uuid AND balance=current_setting('v04.balance')::uuid
  AND quantity=0 AND to_jsonb(s)-'quantity'=current_setting('v04.destination')::jsonb;
DO $$
BEGIN
    IF NOT EXISTS(SELECT FROM v04.destination) THEN RAISE check_violation; END IF;
END $$;
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON v04.destination
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

-- One cost per actual movement. No stock quantity is maintained here.
CREATE TABLE v04.acquisition (
    movement uuid PRIMARY KEY REFERENCES public.inventory_stockmovement,
    version uuid UNIQUE NOT NULL REFERENCES d.receipt_version,
    source jsonb NOT NULL,
    cost numeric(30,2) NOT NULL CHECK(cost>=0 AND cost<'Infinity'::numeric)
);
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON v04.acquisition
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE VIEW v04.evidence AS
SELECT x.task,x.balance,r.id AS row_id,r.accepted,v.id AS version,
       round(r.accepted*l.unit_price,2) AS cost,
       x.identity||jsonb_build_object('purchase',t.purchase,'line',l.id,'price',l.unit_price,
           'order_digest',doc.digest,'receipt',a.id,'row',r.id,'digest',a.digest,'version',v.id) AS source
FROM v04.destination x JOIN v04.site s ON s.task=x.task AND s.balance=x.balance
    AND to_jsonb(s)-'quantity'=x.identity
JOIN d.task t ON t.id=s.task AND t.project=s.project
JOIN d.order_record doc ON doc.task=t.id
JOIN d.authority auth ON auth.submission=doc.id
JOIN public.purchasing_purchaseevidence po ON po.id=t.purchase AND po.route='FORMAL'
    AND po.currency=s.currency AND po.project_id=s.project
JOIN public.purchasing_purchaseline l ON l.purchase_id=po.id AND l.item_code=s.code
    AND l.kind='GOODS' AND l.work_node_id=s.node AND l.unit=s.unit AND l.unit_price>0
JOIN public.purchasing_receiptline r ON r.purchase_line_id=l.id AND r.unit=s.unit AND r.accepted>0
JOIN d.receipt_record rec ON rec.receipt=r.receipt_id AND rec.authority=auth.id
    AND rec.basis->'lines' @> jsonb_build_array(jsonb_build_object('row',r.id,'line',l.id,
        'unit',r.unit,'accepted',trim_scale(r.accepted)::text))
    AND doc.basis->'lines' @> jsonb_build_array(jsonb_build_object('line',l.id,'unit',l.unit,
        'price',trim_scale(l.unit_price)::text))
JOIN p11.event a ON a.id=rec.receipt AND a.scope=t.id AND a.action='receive'
    AND a.digest=rec.digest AND a.body=rec.body AND r.received=(a.data->>'received')::numeric
JOIN d.receipt_version v ON v.receipt=a.id AND v.previous=a.id AND v.number=1 AND v.status='ACCEPTED'
JOIN p11.event e ON e.id=v.id AND e.previous=a.id AND e.scope=t.id AND e.action='inspect'
    AND e.actor=v.actor AND e.created_at=v.recorded_at AND r.accepted=(e.data->>'accepted')::numeric
    AND r.rejected=(e.data->>'rejected')::numeric
WHERE NOT EXISTS(SELECT FROM d.receipt_version later WHERE later.previous=v.id);

-- Start from all movements, never from the subset that has cost rows.
CREATE VIEW v04.coverage AS
SELECT x.balance,b.quantity,
    CASE WHEN count(m.id)>0 AND count(m.id)=count(c.movement) AND sum(m.signed_qty)=b.quantity
         THEN sum(c.cost) END AS verified_cost
FROM v04.destination x JOIN public.inventory_stocklocationbalance b ON b.id=x.balance
LEFT JOIN public.inventory_stockmovement m ON m.balance_id=b.id
LEFT JOIN v04.evidence e ON e.row_id=m.receipt_line_id AND e.balance=b.id
    AND m.event_kind='RECEIPT' AND e.accepted=m.signed_qty
LEFT JOIN v04.acquisition c ON c.movement=m.id AND c.version=e.version AND c.source=e.source AND c.cost=e.cost
GROUP BY x.balance,b.quantity;

GRANT SELECT ON v04.destination,v04.evidence,v04.coverage,v04.acquisition TO v04_writer;
GRANT INSERT ON v04.acquisition TO v04_writer;
GRANT SELECT,INSERT(id,balance_id,receipt_line_id,event_kind,signed_qty,created_at)
    ON public.inventory_stockmovement TO v04_writer;
GRANT SELECT,UPDATE(quantity) ON public.inventory_stocklocationbalance TO v04_writer;
GRANT SELECT(id),UPDATE(id) ON public.inventory_valuationpool,public.inventory_material,
    public.inventory_warehouse,public.projects_party TO v04_writer;

CREATE FUNCTION v04.lock_site(t uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    dest v04.destination;
BEGIN
    IF session_user<>'p11_web' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO STRICT dest FROM v04.destination WHERE task=t;
    PERFORM id FROM public.inventory_stocklocationbalance WHERE id=dest.balance FOR UPDATE;
    PERFORM id FROM public.inventory_valuationpool WHERE id=(dest.identity->>'pool')::uuid FOR SHARE;
    PERFORM id FROM public.inventory_material WHERE id=(dest.identity->>'material')::uuid FOR SHARE;
    PERFORM id FROM public.inventory_warehouse WHERE id=(dest.identity->>'warehouse')::uuid FOR SHARE;
    PERFORM id FROM public.projects_party WHERE id=(dest.identity->>'owner')::uuid FOR SHARE;
END $$;
ALTER FUNCTION v04.lock_site OWNER TO v04_writer;
REVOKE ALL ON FUNCTION v04.lock_site FROM PUBLIC;
GRANT EXECUTE ON FUNCTION v04.lock_site TO p11_owner;

CREATE FUNCTION v04.link(t uuid, inspection uuid, replay boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    dest v04.destination;
    ev v04.evidence;
    mid uuid;
BEGIN
    IF session_user<>'p11_web' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO STRICT dest FROM v04.destination WHERE task=t;
    -- New READ COMMITTED snapshot after all waits; the caller still holds #155's fences.
    SELECT * INTO ev FROM v04.evidence WHERE task=t AND version=inspection;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    IF replay THEN
        IF NOT EXISTS(SELECT FROM public.inventory_stockmovement m JOIN v04.acquisition c ON c.movement=m.id
            WHERE m.receipt_line_id=ev.row_id AND m.balance_id=dest.balance AND m.signed_qty=ev.accepted
              AND m.event_kind='RECEIPT' AND c.source=ev.source AND c.version=inspection AND c.cost=ev.cost)
        THEN RAISE check_violation; END IF;
    ELSE
        INSERT INTO public.inventory_stockmovement(id,balance_id,receipt_line_id,event_kind,signed_qty,created_at)
        VALUES(gen_random_uuid(),dest.balance,ev.row_id,'RECEIPT',ev.accepted,clock_timestamp())
        RETURNING id INTO mid;
        UPDATE public.inventory_stocklocationbalance SET quantity=quantity+ev.accepted WHERE id=dest.balance;
        INSERT INTO v04.acquisition VALUES(mid,inspection,ev.source,ev.cost);
    END IF;
    IF NOT EXISTS(SELECT FROM v04.coverage WHERE verified_cost IS NOT NULL)
    THEN RAISE check_violation; END IF;
END $$;
ALTER FUNCTION v04.link OWNER TO v04_writer;
REVOKE ALL ON FUNCTION v04.link FROM PUBLIC;
GRANT EXECUTE ON FUNCTION v04.link TO p11_owner;

-- Preserve the installed #155 OID, ACL, ordering, actor and replay checks.
-- Add two calls only at unique, checked anchors. No default installation or web entry point.
SET LOCAL ROLE p11_owner;
CREATE FUNCTION p11.stock(s jsonb,u integer,t uuid,event_id uuid,replay boolean)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM v04.lock_site(t);
    IF current_setting('cluster_name') <> 'c02-04-'||right(current_database(),12)
       OR ('inspect'=ANY(p11.allowed(s,u,t))) IS NOT TRUE
    THEN RAISE insufficient_privilege; END IF;
    PERFORM v04.link(t,event_id,replay);
END $$;
REVOKE ALL ON FUNCTION p11.stock FROM PUBLIC;

DO $$
DECLARE
    original text := pg_get_functiondef('p11.act'::regproc);
    publish text := 'PERFORM p11.accept(f,latest,saved);';
    retry text := E'\n        RETURN prior.id;';
BEGIN
    IF array_length(string_to_array(original,publish),1)<>2
       OR array_length(string_to_array(original,retry),1)<>2
    THEN RAISE EXCEPTION 'Unexpected #155 definition'; END IF;
    original := replace(original,publish,publish||$new$
        IF f.id=%SCOPE% THEN PERFORM p11.stock(s,u,t,saved.id,false); END IF;$new$);
    original := replace(original,retry,$old$
        IF f.id=%SCOPE% AND op='inspect' AND (prior.data->>'accepted')::numeric>0
        THEN PERFORM p11.stock(s,u,t,prior.id,true); END IF;$old$||retry);
    EXECUTE replace(original,'%SCOPE%',quote_literal(current_setting('v04.scope')::uuid));
END $$;
RESET ROLE;

-- Disposable DIRECT witness only. No installation in an existing business DB.
DO $$
BEGIN
    IF current_database() !~ '^erp_dg_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.purchasing_purchaseevidence)
       OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE SCHEMA dg;
REVOKE ALL ON SCHEMA dg FROM PUBLIC;
CREATE ROLE dg_guard NOLOGIN;
CREATE ROLE dg_reader NOLOGIN;
CREATE ROLE dg_append NOLOGIN;
CREATE ROLE dg_buyer NOLOGIN;
CREATE ROLE dg_inspector NOLOGIN;
GRANT USAGE ON SCHEMA dg TO dg_guard,dg_reader,dg_append,dg_buyer,dg_inspector,dg_web;

CREATE TABLE dg.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    buyer_active boolean NOT NULL DEFAULT true, inspector_active boolean NOT NULL DEFAULT true,
    accountant_active boolean NOT NULL DEFAULT true, manager_active boolean NOT NULL DEFAULT true
);
CREATE TABLE dg.permit (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    body bytea NOT NULL CHECK(octet_length(body) BETWEEN 2 AND 2097152)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON dg.permit
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

-- One immutable effective version per file. A row grant refers to the
-- unique current document of its kind and its pre-commissioned accountant.
CREATE TABLE dg.document (
    kind text PRIMARY KEY CHECK(kind IN ('purchase','receipt')),
    id uuid UNIQUE NOT NULL, version integer NOT NULL DEFAULT 1 CHECK(version=1),
    actor integer NOT NULL REFERENCES public.auth_user,
    accountant integer NOT NULL REFERENCES public.auth_user CHECK(actor<>accountant),
    request_key uuid UNIQUE NOT NULL, request jsonb NOT NULL, manifest jsonb NOT NULL,
    body bytea NOT NULL, digest text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(octet_length(body) BETWEEN 8 AND 2097152 AND substring(body FROM 1 FOR 5)=decode('255044462d','hex')
          AND encode(sha256(body),'hex')=digest)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON dg.document
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TABLE dg.allowed (
    kind text REFERENCES dg.document, line uuid REFERENCES public.purchasing_purchaseline,
    PRIMARY KEY(kind,line)
);
CREATE TABLE dg.original (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    body bytea NOT NULL CHECK(octet_length(body) BETWEEN 8 AND 2097152
                              AND substring(body FROM 1 FOR 5)=decode('255044462d','hex')),
    manifest jsonb NOT NULL
);
CREATE FUNCTION dg.invoice_manifest(s jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE
SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',s->'invoice','version',1,'digest',s->'digest','number',s->'number',
        'project',s->'project','supplier',s->'supplier','currency','EGP','rows',s->'original',
        'source_lines',s->'lines','purchase',s->'purchase','receipt',s->'receipt')
$$;
ALTER FUNCTION dg.invoice_manifest OWNER TO dg_reader;

CREATE FUNCTION dg.seal_original() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    SELECT dg.invoice_manifest(binding) INTO STRICT NEW.manifest FROM dg.anchor
        WHERE binding->>'digest'=encode(sha256(NEW.body),'hex');
    RETURN NEW;
END $$;
CREATE TRIGGER seal BEFORE INSERT ON dg.original FOR EACH ROW EXECUTE FUNCTION dg.seal_original();
CREATE TRIGGER fixed_ticket BEFORE UPDATE OF binding,expires,singleton OR DELETE ON dg.anchor
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER fixed_invoice BEFORE UPDATE OR DELETE ON dg.original
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

-- The ticket identifies one invoice. A single root and a single successor
-- per event prevent a fork. A nonfinancial review is terminal and unique.
CREATE TABLE dg.event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    previous uuid UNIQUE REFERENCES dg.event(id),
    invoice uuid NOT NULL,
    actor integer NOT NULL REFERENCES public.auth_user,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK(status IN ('DRAFT','SUBMITTED','RETURNED','REVIEWED')),
    request_key uuid UNIQUE NOT NULL, request jsonb NOT NULL,
    evidence jsonb NOT NULL, items jsonb NOT NULL CHECK(jsonb_array_length(items)=2),
    note text NOT NULL, reason text NOT NULL,
    CHECK((status='RETURNED' AND reason ~ '[^[:space:]]') OR (status<>'RETURNED' AND reason=''))
);
CREATE UNIQUE INDEX one_root ON dg.event(invoice) WHERE previous IS NULL;
CREATE UNIQUE INDEX one_review ON dg.event(invoice) WHERE status='REVIEWED';
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON dg.event
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON ALL TABLES IN SCHEMA dg FROM PUBLIC;

-- Minimal column permissions for a NOLOGIN lock-only owner. Do not take
-- an invoice lock before the shared authorization/project/source fences.
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization() TO dg_guard,dg_inspector;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor
    TO dg_guard,dg_inspector;
GRANT SELECT(id),UPDATE(id) ON public.projects_project TO dg_guard,dg_inspector;
GRANT SELECT(singleton),UPDATE(singleton) ON dg.anchor TO dg_guard;
GRANT SELECT(kind),UPDATE(kind) ON dg.document TO dg_guard;
GRANT SELECT(kind,line),UPDATE(line) ON dg.allowed TO dg_guard;
GRANT SELECT(id),UPDATE(id) ON dg.event TO dg_guard;

CREATE FUNCTION dg.fence(project_id uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=project_id FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM singleton FROM dg.anchor FOR UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM kind FROM dg.document ORDER BY kind FOR SHARE;
    PERFORM line FROM dg.allowed ORDER BY kind,line FOR SHARE;
    PERFORM id FROM dg.event ORDER BY id FOR UPDATE;
END $$;
ALTER FUNCTION dg.fence OWNER TO dg_guard;

GRANT INSERT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline TO dg_buyer;
GRANT INSERT ON public.purchasing_receiptevidence,public.purchasing_receiptline TO dg_inspector;
GRANT SELECT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline TO dg_inspector;
GRANT INSERT ON dg.document,dg.allowed TO dg_buyer,dg_inspector;
GRANT SELECT(kind,actor,request_key,request,id) ON dg.document TO dg_buyer,dg_inspector;

GRANT SELECT ON dg.anchor,dg.original,dg.document,dg.allowed,dg.permit,
    public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline TO dg_reader;
GRANT SELECT(receipt_line_id,quantity) ON public.purchasing_matchallocation TO dg_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO dg_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO dg_reader;
GRANT SELECT(id,name) ON public.auth_group TO dg_reader;
GRANT SELECT(user_id,project_id,role,active) ON public.access_control_projectaccess TO dg_reader;
GRANT SELECT(id,status,name) ON public.projects_project TO dg_reader;
GRANT SELECT(id,identity_kind,active) ON public.projects_party TO dg_reader;
GRANT SELECT(id,project_id,status,unit) ON public.projects_worknode TO dg_reader;
GRANT SELECT(id,code,active,base_unit) ON public.inventory_material TO dg_reader;
GRANT SELECT ON dg.event TO dg_reader,dg_append;
GRANT INSERT ON dg.event TO dg_append;

-- The manager can return a submitted version even on loss of source access.
CREATE FUNCTION dg.authority(s jsonb, employee integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('project_name',p.name,
        'role',CASE WHEN u.id=(s->>'manager')::int THEN 'manager'
                    WHEN u.id=(s->>'buyer')::int THEN 'buyer'
                    WHEN u.id=(s->>'inspector')::int THEN 'inspector' ELSE 'accountant' END)
    FROM dg.anchor t
    JOIN public.auth_user u ON u.id=employee AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.active
    JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
    WHERE t.binding=s AND t.expires>clock_timestamp()
      AND current_database()=s->>'database' AND current_database() ~ '^erp_dg_[a-f0-9]{12}$'
      AND (SELECT oid FROM pg_database WHERE datname=current_database())=(s->>'oid')::oid
      AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
      AND current_setting('server_version_num')::int/10000=18
      AND session_user='dg_web' AND s->>'role'=session_user AND (s->>'nonce')::uuid IS NOT NULL
      AND (s->>'invoice')::uuid IS NOT NULL AND s->>'number' ~ '[^[:space:]]'
      AND p.id=(s->>'project')::uuid
      AND (SELECT count(DISTINCT (s->>k)::int)
           FROM unnest(ARRAY['buyer','manager','inspector','accountant']) k)=4
      AND ((u.id=(s->>'accountant')::int AND a.role='VIEWER' AND t.accountant_active)
        OR (u.id=(s->>'manager')::int AND a.role='MANAGER' AND t.manager_active)
        OR (u.id=(s->>'buyer')::int AND a.role='OPERATOR' AND t.buyer_active)
        OR (u.id=(s->>'inspector')::int AND a.role='OPERATOR' AND t.inspector_active))
$$;
ALTER FUNCTION dg.authority OWNER TO dg_reader;

-- The pre-existing permit authenticates the exact purchase. The channel
-- reason is required separately and cannot stand in for this document.
CREATE FUNCTION dg.valid_ticket(s jsonb) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
SELECT EXISTS(
    SELECT FROM dg.permit t
    JOIN public.projects_party vendor ON vendor.id=(s->>'supplier')::uuid
        AND vendor.active AND vendor.identity_kind='EXTERNAL'
    WHERE encode(sha256(t.body),'hex')=s->>'permit_digest'
      AND convert_from(t.body,'UTF8')::jsonb=jsonb_build_object(
          'permit_ref',s->'permit_ref','project',s->'project','supplier',s->'supplier',
          'purchase',s->'purchase','purchase_ref',s->'purchase_ref','purchase_digest',s->'purchase_digest',
          'lines',s->'lines','currency','EGP','route','DIRECT')
      AND s->>'permit_ref' ~ '[^[:space:]]' AND s->>'reason' ~ '[^[:space:]]'
      AND s->>'permit_ref'<>s->>'reason' AND s->>'permit_ref'<>s->>'purchase_ref'
      AND (SELECT count(DISTINCT s->>k) FROM unnest(ARRAY['digest','permit_digest','purchase_digest','receipt_digest']) k)=4
      AND (SELECT count(DISTINCT (s->>k)::uuid) FROM unnest(ARRAY['invoice','receipt','purchase']) k)=3
      AND jsonb_array_length(s->'lines')=2 AND jsonb_array_length(s->'original')=2
      AND (s#>>'{original,0,line}')::uuid<>(s#>>'{original,1,line}')::uuid
      AND (SELECT count(*) FROM jsonb_array_elements(s->'lines') WITH ORDINALITY AS l(pin,n)
           JOIN public.inventory_material m ON m.id=(pin->>'material')::uuid AND m.active
             AND m.code=pin->>'code' AND m.base_unit=pin->>'unit'
           JOIN public.projects_worknode w ON w.id=(pin->>'node')::uuid AND w.status='ACTIVE'
             AND w.project_id=(s->>'project')::uuid AND w.unit=m.base_unit
           WHERE (pin->>'quantity')::numeric=CASE n WHEN 1 THEN 10 ELSE 8 END
             AND (pin->>'price')::numeric=CASE n WHEN 1 THEN 125 ELSE 75 END)=2
)
$$;
ALTER FUNCTION dg.valid_ticket OWNER TO dg_reader;

-- Reconstruct the complete covered set from persisted source rows before
-- considering any visibility. A missing, extra or substituted row fails shut.
CREATE FUNCTION dg.manifest(s jsonb, kind text) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
WITH raw AS MATERIALIZED (
    SELECT l.id,l.number,l.item_code,l.work_node_id,l.kind,l.quantity,l.unit_price,l.unit,
           r.id AS row_id,r.receipt_id,r.received,r.accepted,r.rejected,r.coverage_reference,
           r.unit AS received_unit,r.service_effect_id,s->'lines'->(l.number-1) AS pin
    FROM public.purchasing_purchaseevidence p JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id
    LEFT JOIN public.purchasing_receiptline r ON $2='receipt' AND r.purchase_line_id=l.id
    WHERE p.id=(s->>'purchase')::uuid AND p.identity='DG-'||p.id::text
      AND p.route='DIRECT' AND p.project_id=(s->>'project')::uuid AND p.currency='EGP'
      AND p.supplier_id=(s->>'supplier')::uuid AND p.document_reference=s->>'purchase_ref'
), verified AS (
    SELECT * FROM raw a WHERE a.number IN (1,2) AND a.kind='GOODS'
      AND a.id=(pin->>'line')::uuid AND work_node_id=(pin->>'node')::uuid
      AND item_code=pin->>'code' AND unit=pin->>'unit'
      AND quantity=(pin->>'quantity')::numeric AND unit_price=(pin->>'price')::numeric
      AND ($2='purchase' OR (row_id=(pin->>'row')::uuid AND receipt_id=(s->>'receipt')::uuid
         AND received_unit=unit AND coverage_reference=pin->>'coverage' AND service_effect_id IS NULL
         AND received=CASE number WHEN 1 THEN 8 ELSE 7 END
         AND accepted=CASE number WHEN 1 THEN 6 ELSE 5 END AND rejected=1))
)
SELECT jsonb_build_object('id',s->$2,'kind',$2,'version',1,'digest',s->($2||'_digest'),
    'project',s->'project','supplier',s->'supplier','purchase',s->'purchase','currency','EGP',
    'reference',s->($2||'_ref'),'permit_ref',s->'permit_ref','permit_digest',s->'permit_digest',
    'channel_reason',s->'reason','rows',jsonb_agg(jsonb_build_object(
        'purchase_line',id,'code',item_code,'unit',unit,'node',work_node_id,'material',pin->'material',
        'ordered',trim_scale(quantity)::text,'price',trim_scale(unit_price)::text)
        || CASE WHEN $2='receipt' THEN jsonb_build_object('receipt_line',row_id,'coverage',coverage_reference,
            'received',trim_scale(received)::text,'accepted',trim_scale(accepted)::text,
            'rejected',trim_scale(rejected)::text) ELSE '{}'::jsonb END ORDER BY number))
FROM verified
HAVING count(*)=2 AND (SELECT count(*) FROM raw)=2 AND ($2='purchase' OR (
    (SELECT count(*) FROM public.purchasing_receiptevidence WHERE purchase_id=(s->>'purchase')::uuid)=1
    AND (SELECT count(*) FROM public.purchasing_receiptline WHERE receipt_id=(s->>'receipt')::uuid)=2
    AND EXISTS(SELECT FROM public.purchasing_receiptevidence WHERE id=(s->>'receipt')::uuid
               AND purchase_id=(s->>'purchase')::uuid AND document_reference=s->>'receipt_ref')))
$$;
ALTER FUNCTION dg.manifest OWNER TO dg_reader;

CREATE FUNCTION dg.source(s jsonb, kind text) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
    WITH expected AS MATERIALIZED (SELECT dg.manifest(s,$2) AS doc)
    SELECT doc FROM expected JOIN dg.document d ON d.kind=$2 AND d.manifest=doc AND d.version=1
    WHERE d.accountant=(s->>'accountant')::int AND d.id=(s->>$2)::uuid
      AND d.actor=(s->>(CASE WHEN $2='purchase' THEN 'buyer' ELSE 'inspector' END))::int
      AND d.digest=s->>($2||'_digest') AND encode(sha256(d.body),'hex')=d.digest
      AND NOT EXISTS(SELECT FROM jsonb_array_elements(doc->'rows') row_in
          WHERE NOT EXISTS(SELECT FROM dg.allowed a WHERE a.kind=$2 AND a.line=(row_in->>'purchase_line')::uuid))
$$;
ALTER FUNCTION dg.source OWNER TO dg_reader;

CREATE FUNCTION dg.evidence(s jsonb) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
WITH src AS MATERIALIZED (
    SELECT dg.source(s,'purchase') AS p,dg.source(s,'receipt') AS r
    FROM dg.original WHERE dg.valid_ticket(s) AND manifest=dg.invoice_manifest(s)
      AND encode(sha256(body),'hex')=s->>'digest'
), items AS (
    SELECT item, n, s->'original'->(n-1)::int AS orig,
        coalesce((SELECT sum(a.quantity) FROM public.purchasing_matchallocation a
                  WHERE a.receipt_line_id=(item->>'receipt_line')::uuid),0) AS used
    FROM src, jsonb_array_elements(r->'rows') WITH ORDINALITY AS lines(item,n)
)
SELECT jsonb_build_object('invoice',s->'invoice','number',s->'number','invoice_digest',s->'digest',
    'purchase_id',p->'id','purchase_ref',p->'reference','purchase_digest',p->'digest','purchase_version',p->'version',
    'permit_ref',p->'permit_ref','permit_digest',p->'permit_digest','channel_reason',p->'channel_reason',
    'receipt_id',r->'id','receipt_ref',r->'reference','receipt_digest',r->'digest','receipt_version',r->'version',
    'currency',p->'currency','rows',(SELECT jsonb_agg(item || jsonb_build_object(
        'invoice_line',orig->'line','original_qty',orig->'quantity','original_price',orig->'price',
        'available',trim_scale((item->>'accepted')::numeric-used)::text) ORDER BY n) FROM items))
FROM src WHERE p IS NOT NULL AND r IS NOT NULL AND (SELECT count(*) FROM items
    WHERE used<=(item->>'accepted')::numeric AND orig->>'quantity' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
      AND orig->>'price' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$')=2
$$;
ALTER FUNCTION dg.evidence OWNER TO dg_reader;

-- Keep source references, original document values and staff inputs side by
-- side. A correct total cannot compensate for an invalid individual line.
CREATE FUNCTION dg.annotate(proof jsonb, quantities numeric[], prices numeric[]) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_agg(item || jsonb_build_object(
        'purchase_id',proof->'purchase_id','purchase_digest',proof->'purchase_digest','receipt_id',proof->'receipt_id',
        'receipt_version',proof->'receipt_version','receipt_digest',proof->'receipt_digest',
        'permit_digest',proof->'permit_digest',
        'invoice_digest',proof->'invoice_digest',
        'entered_qty',trim_scale(quantities[n])::text,'entered_price',trim_scale(prices[n])::text,
        'valid',quantities[n]=(item->>'original_qty')::numeric AND quantities[n]<=(item->>'available')::numeric
            AND prices[n]=(item->>'original_price')::numeric AND prices[n]=(item->>'price')::numeric
    ) ORDER BY n)
    FROM jsonb_array_elements(proof->'rows') WITH ORDINALITY AS rows_in(item,n)
$$;
ALTER FUNCTION dg.annotate OWNER TO dg_reader;

-- One stable snapshot for actor, latest event and current source, including
-- grants and the exact file hashes. An unavailable source never falls back
-- to an event's cached quantities or to a historical PDF.
CREATE FUNCTION dg.read_scope(s jsonb, actor integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    prev dg.event;
    proof jsonb;
    items jsonb;
    ready boolean := false;
BEGIN
    ctx := dg.authority(s,actor);
    IF ctx IS NULL THEN RETURN NULL; END IF;
    IF ctx->>'role' IN ('buyer','inspector') THEN
        IF NOT dg.valid_ticket(s) THEN RETURN NULL; END IF;
        proof := dg.source(s,'purchase');
        IF proof IS NULL THEN
            IF ctx->>'role'='inspector' OR EXISTS(SELECT FROM dg.document) THEN RETURN NULL; END IF;
            RETURN ctx || jsonb_build_object('status','OPEN','ready',true);
        END IF;
        ctx := ctx || jsonb_build_object('purchase_ref',proof->'reference');
        IF ctx->>'role'='buyer' THEN
            RETURN ctx || jsonb_build_object('status','RECORDED','ready',false,
                'channel_reason',proof->'channel_reason','rows',proof->'rows');
        END IF;
        items := dg.source(s,'receipt');
        IF items IS NULL AND EXISTS(SELECT FROM dg.document WHERE kind='receipt') THEN RETURN NULL; END IF;
        RETURN ctx || jsonb_build_object(
            'status',CASE WHEN items IS NULL THEN 'OPEN' ELSE 'INSPECTED' END,
            'ready',items IS NULL,'receipt_ref',items->'reference',
            'rows',(SELECT jsonb_agg(row_in - 'price' ORDER BY n)
                    FROM jsonb_array_elements(coalesce(items,proof)->'rows') WITH ORDINALITY AS a(row_in,n)));
    END IF;
    SELECT * INTO prev FROM dg.event e WHERE e.invoice=(s->>'invoice')::uuid
      AND NOT EXISTS(SELECT FROM dg.event newer WHERE newer.previous=e.id);
    IF ctx->>'role'='manager' AND coalesce(prev.status,'') NOT IN ('SUBMITTED','REVIEWED') THEN
        RETURN ctx || jsonb_build_object('status','EMPTY','version',NULL,'eligible',false,'ready',false,'rows','[]'::jsonb);
    END IF;
    ctx := ctx || jsonb_build_object('status',coalesce(prev.status,'EMPTY'),'version',prev.id,
        'reason',coalesce(prev.reason,''),'note',coalesce(prev.note,''));
    proof := dg.evidence(s);
    IF proof IS NULL THEN
        RETURN ctx || jsonb_build_object('eligible',false,'ready',false,'rows','[]'::jsonb);
    END IF;
    IF prev.id IS NOT NULL THEN
        items := dg.annotate(proof,
            ARRAY[(prev.items#>>'{0,entered_qty}')::numeric,(prev.items#>>'{1,entered_qty}')::numeric],
            ARRAY[(prev.items#>>'{0,entered_price}')::numeric,(prev.items#>>'{1,entered_price}')::numeric]);
        ready := prev.evidence=proof AND prev.items=items
            AND items @> '[{"valid":true}]'::jsonb AND NOT items @> '[{"valid":false}]'::jsonb;
    ELSE
        items := dg.annotate(proof,
            ARRAY[(proof#>>'{rows,0,original_qty}')::numeric,(proof#>>'{rows,1,original_qty}')::numeric],
            ARRAY[(proof#>>'{rows,0,original_price}')::numeric,(proof#>>'{rows,1,original_price}')::numeric]);
    END IF;
    -- Pending is a projection, not a second persisted quantity.
    SELECT jsonb_agg(item || jsonb_build_object('pending',trim_scale(
        (item->>'received')::numeric-(item->>'accepted')::numeric-(item->>'rejected')::numeric)::text) ORDER BY n)
    INTO items FROM jsonb_array_elements(items) WITH ORDINALITY AS a(item,n);
    RETURN ctx || proof || jsonb_build_object('eligible',true,'ready',ready,'rows',items);
END $$;
ALTER FUNCTION dg.read_scope OWNER TO dg_reader;

CREATE FUNCTION dg.pdf(s jsonb, actor integer, kind text, digest text) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH permitted AS MATERIALIZED (SELECT dg.read_scope(s,actor) doc)
    SELECT CASE
        WHEN $3='invoice' AND doc->>'invoice_digest'=$4 THEN (SELECT body FROM dg.original)
        WHEN $3 IN ('receipt','purchase') AND doc->>($3||'_digest')=$4 THEN (
            SELECT v.body FROM dg.document v WHERE v.id=(doc->>($3||'_id'))::uuid
              AND v.kind=$3 AND v.version=(doc->>($3||'_version'))::int AND v.digest=$4)
    END FROM permitted WHERE doc->>'eligible'='true'
$$;
ALTER FUNCTION dg.pdf OWNER TO dg_reader;

CREATE FUNCTION dg.act(s jsonb,actor integer,k uuid,expected uuid,action text,
                       quantities numeric[],prices numeric[],note text,reason text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    proof jsonb;
    prev dg.event;
    prior dg.event;
    payload jsonb;
    items jsonb;
    result uuid;
    next_status text;
    doc uuid := (s->>'invoice')::uuid;
BEGIN
    IF session_user<>'dg_web' OR current_setting('transaction_isolation')<>'read committed'
       OR action IS NULL OR action NOT IN ('save','send','return','review') OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM dg.fence((s->>'project')::uuid);
    -- These STABLE functions see the same fresh post-wait statement snapshot.
    SELECT dg.authority(s,actor),dg.evidence(s) INTO ctx,proof;
    IF ctx IS NULL OR ctx->>'role' NOT IN ('accountant','manager') OR (ctx->>'role'='manager')<>(action IN ('review','return'))
    THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO prev FROM dg.event e WHERE e.invoice=doc
      AND NOT EXISTS(SELECT FROM dg.event newer WHERE newer.previous=e.id);
    IF action<>'return' AND proof IS NULL THEN RAISE check_violation; END IF;
    payload := jsonb_build_array(expected,action,quantities,prices,note,reason);
    SELECT * INTO prior FROM dg.event e WHERE e.request_key=k;
    IF FOUND THEN
        IF prior.actor<>actor OR prior.invoice<>doc THEN RAISE insufficient_privilege; END IF;
        IF prior.request<>payload OR prior.id IS DISTINCT FROM prev.id
           OR (action<>'return' AND prior.evidence<>proof)
        THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF prev.id IS DISTINCT FROM expected OR note IS NULL OR reason IS NULL OR length(note)>240
        OR length(reason)>240 OR (action<>'return' AND reason<>'')
        OR (action<>'save' AND (quantities IS NOT NULL OR prices IS NOT NULL OR note<>''))
    THEN RAISE check_violation; END IF;

    IF action='save' AND coalesce(prev.status,'EMPTY') IN ('EMPTY','DRAFT','RETURNED') THEN
        IF array_dims(quantities) IS DISTINCT FROM '[1:2]' OR array_dims(prices) IS DISTINCT FROM '[1:2]'
           OR EXISTS(SELECT FROM unnest(quantities,prices) AS pair(q,p)
                     WHERE q IS NULL OR p IS NULL OR q<=0 OR p<0 OR greatest(q,p)>=1e16
                        OR greatest(scale(q),scale(p))>4)
        THEN RAISE check_violation; END IF;
        items := dg.annotate(proof,quantities,prices);
        next_status := 'DRAFT';
    ELSIF action='return' AND prev.status='SUBMITTED' THEN
        IF reason !~ '[^[:space:]]' THEN RAISE check_violation; END IF;
        -- A still-commissioned manager may return the submitted version
        -- even when its source is now unavailable. Preserve the original.
        proof := prev.evidence;
        items := prev.items;
        next_status := 'RETURNED';
    ELSIF (action='send' AND prev.status='DRAFT') OR (action='review' AND prev.status='SUBMITTED') THEN
        items := dg.annotate(proof,
            ARRAY[(prev.items#>>'{0,entered_qty}')::numeric,(prev.items#>>'{1,entered_qty}')::numeric],
            ARRAY[(prev.items#>>'{0,entered_price}')::numeric,(prev.items#>>'{1,entered_price}')::numeric]);
        IF prev.evidence IS DISTINCT FROM proof OR prev.items IS DISTINCT FROM items
           OR items#>>'{0,valid}' IS DISTINCT FROM 'true' OR items#>>'{1,valid}' IS DISTINCT FROM 'true'
        THEN RAISE check_violation; END IF;
        next_status := CASE WHEN action='send' THEN 'SUBMITTED' ELSE 'REVIEWED' END;
    ELSE
        RAISE check_violation;
    END IF;
    INSERT INTO dg.event(previous,invoice,actor,status,request_key,request,evidence,items,note,reason)
        VALUES(prev.id,doc,actor,next_status,k,payload,proof,items,
            CASE WHEN action='save' THEN note ELSE prev.note END, reason) RETURNING id INTO result;
    RETURN result;
END $$;
ALTER FUNCTION dg.act OWNER TO dg_append;

-- Source acquisition uses two different NOLOGIN owners. Neither writer
-- selects the accountant, line identities, manifest or the channel permit.
CREATE FUNCTION dg.record(s jsonb,actor integer,k uuid,reference text,reason text,
                          quantities numeric[],prices numeric[],body bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    purchase_key uuid := (s->>'purchase')::uuid;
    digest_in text := encode(sha256(body),'hex');
    payload jsonb;
    prior record;
BEGIN
    IF session_user<>'dg_web' OR current_setting('transaction_isolation')<>'read committed' OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM dg.fence((s->>'project')::uuid);
    ctx := dg.authority(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'buyer' THEN RAISE insufficient_privilege; END IF;
    IF NOT dg.valid_ticket(s) OR reference IS DISTINCT FROM s->>'purchase_ref'
       OR reason IS DISTINCT FROM s->>'reason' OR digest_in IS DISTINCT FROM s->>'purchase_digest'
       OR quantities IS DISTINCT FROM ARRAY[10,8]::numeric[] OR prices IS DISTINCT FROM ARRAY[125,75]::numeric[]
       OR EXISTS(SELECT FROM unnest(quantities||prices) x WHERE scale(x)>4)
    THEN RAISE check_violation; END IF;
    payload := jsonb_build_array(reference,reason,quantities,prices,digest_in,s->'permit_ref',s->'permit_digest');
    SELECT d.actor,d.request,d.id,d.request_key INTO prior FROM dg.document d WHERE d.kind='purchase';
    IF FOUND THEN
        IF prior.actor<>actor OR prior.id<>purchase_key OR prior.request_key<>k OR prior.request<>payload
           OR dg.source(s,'purchase') IS NULL THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    INSERT INTO public.purchasing_purchaseevidence(id,project_id,supplier_id,identity,document_reference,route,currency)
        VALUES(purchase_key,(s->>'project')::uuid,(s->>'supplier')::uuid,'DG-'||purchase_key,reference,'DIRECT','EGP');
    INSERT INTO public.purchasing_purchaseline(id,purchase_id,number,kind,work_node_id,item_code,unit,quantity,unit_price)
        SELECT (item->>'line')::uuid,purchase_key,n,'GOODS',(item->>'node')::uuid,item->>'code',item->>'unit',
               quantities[n],prices[n]
        FROM jsonb_array_elements(s->'lines') WITH ORDINALITY AS lines(item,n);
    INSERT INTO dg.document(kind,id,actor,accountant,request_key,request,manifest,body,digest)
        VALUES('purchase',purchase_key,actor,(s->>'accountant')::int,k,payload,dg.manifest(s,'purchase'),body,digest_in);
    INSERT INTO dg.allowed(kind,line)
        SELECT 'purchase',(item->>'line')::uuid FROM jsonb_array_elements(s->'lines') item;
    RETURN purchase_key;
END $$;
ALTER FUNCTION dg.record OWNER TO dg_buyer;

CREATE FUNCTION dg.inspect(s jsonb,actor integer,k uuid,reference text,received numeric[],accepted numeric[],
                           rejected numeric[],reasons text[],body bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    receipt_key uuid := (s->>'receipt')::uuid;
    digest_in text := encode(sha256(body),'hex');
    payload jsonb;
    prior record;
BEGIN
    IF session_user<>'dg_web' OR current_setting('transaction_isolation')<>'read committed' OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM dg.fence((s->>'project')::uuid);
    ctx := dg.authority(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'inspector' THEN RAISE insufficient_privilege; END IF;
    IF NOT dg.valid_ticket(s) OR dg.source(s,'purchase') IS NULL OR reference IS DISTINCT FROM s->>'receipt_ref'
       OR digest_in IS DISTINCT FROM s->>'receipt_digest'
       OR received IS DISTINCT FROM ARRAY[8,7]::numeric[] OR accepted IS DISTINCT FROM ARRAY[6,5]::numeric[]
       OR rejected IS DISTINCT FROM ARRAY[1,1]::numeric[]
       OR EXISTS(SELECT FROM unnest(received||accepted||rejected) x WHERE scale(x)>4)
       OR array_dims(reasons) IS DISTINCT FROM '[1:2]'
       OR EXISTS(SELECT FROM unnest(reasons) x WHERE x IS NULL OR x !~ '[^[:space:]]' OR length(x)>240)
    THEN RAISE check_violation; END IF;
    payload := jsonb_build_array(reference,received,accepted,rejected,reasons,digest_in,s->'purchase');
    SELECT d.actor,d.request,d.id,d.request_key INTO prior FROM dg.document d WHERE d.kind='receipt';
    IF FOUND THEN
        IF prior.actor<>actor OR prior.id<>receipt_key OR prior.request_key<>k OR prior.request<>payload
           OR dg.source(s,'receipt') IS NULL THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    INSERT INTO public.purchasing_receiptevidence(id,purchase_id,document_reference)
        VALUES(receipt_key,(s->>'purchase')::uuid,reference);
    INSERT INTO public.purchasing_receiptline(id,receipt_id,purchase_line_id,coverage_reference,
                                              received,accepted,rejected,unit)
        SELECT (item->>'row')::uuid,receipt_key,(item->>'line')::uuid,item->>'coverage',
               inspect.received[n],inspect.accepted[n],inspect.rejected[n],item->>'unit'
        FROM jsonb_array_elements(s->'lines') WITH ORDINALITY AS lines(item,n);
    INSERT INTO dg.document(kind,id,actor,accountant,request_key,request,manifest,body,digest)
        VALUES('receipt',receipt_key,actor,(s->>'accountant')::int,k,payload,dg.manifest(s,'receipt'),body,digest_in);
    INSERT INTO dg.allowed(kind,line)
        SELECT 'receipt',(item->>'line')::uuid FROM jsonb_array_elements(s->'lines') item;
    RETURN receipt_key;
END $$;
ALTER FUNCTION dg.inspect OWNER TO dg_inspector;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA dg FROM PUBLIC;
GRANT EXECUTE ON FUNCTION dg.fence(uuid),dg.authority(jsonb,integer),dg.valid_ticket(jsonb),
    dg.source(jsonb,text),dg.manifest(jsonb,text) TO dg_buyer,dg_inspector;
GRANT EXECUTE ON FUNCTION dg.record(jsonb,integer,uuid,text,text,numeric[],numeric[],bytea),
    dg.inspect(jsonb,integer,uuid,text,numeric[],numeric[],numeric[],text[],bytea) TO dg_web;
GRANT EXECUTE ON FUNCTION dg.fence(uuid),dg.authority(jsonb,integer),dg.evidence(jsonb),
    dg.annotate(jsonb,numeric[],numeric[]) TO dg_append;
GRANT EXECUTE ON FUNCTION dg.read_scope(jsonb,integer),
    dg.act(jsonb,integer,uuid,uuid,text,numeric[],numeric[],text,text),
    dg.pdf(jsonb,integer,text,text) TO dg_web;

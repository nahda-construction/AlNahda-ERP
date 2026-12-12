-- #116 only. Install before the #135 journey. The commissioned second
-- receipt is a separate slot. No changes to #123, #135 or #139 functions.
DO $$
BEGIN
    IF current_database() !~ '^erp_gr_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.purchasing_purchaseevidence)
       OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
       OR NOT EXISTS (SELECT FROM fo.anchor t JOIN gr.commission g USING(binding)
                      WHERE g.active AND least(t.expires,g.expires)>clock_timestamp())
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE SCHEMA ti;
REVOKE ALL ON SCHEMA ti FROM PUBLIC;
CREATE ROLE ti_recorder NOLOGIN;
CREATE ROLE ti_guard NOLOGIN;
CREATE ROLE ti_reader NOLOGIN;
CREATE ROLE ti_append NOLOGIN;
GRANT USAGE ON SCHEMA ti TO ti_recorder,ti_guard,ti_reader,ti_append,ti_web;
GRANT USAGE ON SCHEMA fo,gr TO ti_recorder,ti_guard,ti_reader;

CREATE TABLE ti.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    accountant_active boolean NOT NULL, manager_active boolean NOT NULL, source_active boolean NOT NULL,
    inspector_active boolean NOT NULL, second_active boolean NOT NULL
);
CREATE TABLE ti.inspection (
    receipt uuid PRIMARY KEY REFERENCES public.purchasing_receiptevidence,
    approval uuid UNIQUE NOT NULL REFERENCES fo.decision,
    actor integer NOT NULL REFERENCES public.auth_user,
    request_key uuid UNIQUE NOT NULL,
    request jsonb NOT NULL, digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON ti.inspection
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TABLE ti.original (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    body bytea NOT NULL CHECK(octet_length(body) BETWEEN 8 AND 2097152
                              AND substring(body FROM 1 FOR 5)=decode('255044462d','hex'))
);
CREATE TRIGGER fixed_ticket BEFORE UPDATE OF binding,expires,singleton OR DELETE ON ti.anchor
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER fixed_invoice BEFORE UPDATE OR DELETE ON ti.original
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

-- The ticket identifies one invoice. A single root and a single successor
-- per event prevent a fork. A nonfinancial review is terminal and unique.
CREATE TABLE ti.event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    previous uuid UNIQUE REFERENCES ti.event(id),
    invoice uuid NOT NULL,
    actor integer NOT NULL REFERENCES public.auth_user,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK(status IN ('DRAFT','SUBMITTED','RETURNED','REVIEWED')),
    request_key uuid UNIQUE NOT NULL, request jsonb NOT NULL,
    evidence jsonb NOT NULL, items jsonb NOT NULL CHECK(jsonb_array_length(items)=2),
    note text NOT NULL, reason text NOT NULL,
    CHECK((status='RETURNED' AND reason ~ '[^[:space:]]') OR (status<>'RETURNED' AND reason=''))
);
CREATE UNIQUE INDEX one_root ON ti.event(invoice) WHERE previous IS NULL;
CREATE UNIQUE INDEX one_review ON ti.event(invoice) WHERE status='REVIEWED';
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON ti.event
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON ALL TABLES IN SCHEMA ti FROM PUBLIC;

-- Minimal column permissions for a NOLOGIN lock-only owner. Do not take
-- an invoice lock before the shared authorization/project/source fences.
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization() TO ti_guard;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor,
    fo.anchor,gr.commission,ti.anchor TO ti_guard;
GRANT SELECT(id),UPDATE(id) ON public.projects_project,ti.event TO ti_guard;

CREATE FUNCTION ti.fence(project_id uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=project_id FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM singleton FROM fo.anchor FOR SHARE;
    PERFORM singleton FROM gr.commission FOR SHARE;
    PERFORM singleton FROM ti.anchor FOR UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM ti.event ORDER BY id FOR UPDATE;
END $$;
ALTER FUNCTION ti.fence OWNER TO ti_guard;

GRANT EXECUTE ON FUNCTION public.erp_lock_authorization() TO ti_recorder;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor TO ti_recorder;
GRANT SELECT(id),UPDATE(id) ON public.projects_project TO ti_recorder;
GRANT SELECT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline,ti.inspection TO ti_recorder;
GRANT INSERT ON public.purchasing_receiptevidence,public.purchasing_receiptline,
    gr.document,gr.revision,gr.effective,gr.allowed_row,ti.inspection TO ti_recorder;

GRANT SELECT ON ti.inspection,ti.anchor,ti.original,fo.anchor,fo.submission,fo.decision,fo.inspection,
    gr.commission,gr.route,gr.allowed_line,gr.document,gr.revision,gr.effective,gr.allowed_row,
    public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline TO ti_reader;
GRANT SELECT(receipt_line_id,quantity) ON public.purchasing_matchallocation TO ti_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO ti_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO ti_reader;
GRANT SELECT(id,name) ON public.auth_group TO ti_reader;
GRANT SELECT(user_id,project_id,role,active) ON public.access_control_projectaccess TO ti_reader;
GRANT SELECT(id,status,name) ON public.projects_project TO ti_reader;
GRANT SELECT(id,identity_kind,active) ON public.projects_party TO ti_reader;
GRANT SELECT(id,project_id,status,unit) ON public.projects_worknode TO ti_reader;
GRANT SELECT(id,code,active,base_unit) ON public.inventory_material TO ti_reader;
GRANT SELECT ON ti.event TO ti_reader,ti_append;
GRANT INSERT ON ti.event TO ti_append;

-- This grant lives independently of #135's current recorder/writer flags.
-- In particular a source problem must not erase the manager's right to return.
CREATE FUNCTION ti.authority(s jsonb, employee integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('project_name',p.name,
        'role',CASE WHEN u.id=(s->>'manager')::int THEN 'manager'
                    WHEN u.id=(s#>>'{second,inspector}')::int THEN 'inspector' ELSE 'accountant' END)
    FROM ti.anchor t
    JOIN public.auth_user u ON u.id=employee AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.active
    JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
    WHERE t.binding=s AND t.expires>clock_timestamp()
      AND current_database()=s->>'database' AND current_database() ~ '^erp_gr_[a-f0-9]{12}$'
      AND (SELECT oid FROM pg_database WHERE datname=current_database())=(s->>'oid')::oid
      AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
      AND current_setting('server_version_num')::int/10000=18
      AND session_user='ti_web' AND s->>'role'=session_user AND (s->>'nonce')::uuid IS NOT NULL
      AND (s->>'invoice')::uuid IS NOT NULL AND s->>'number' ~ '[^[:space:]]'
      AND p.id=(s->>'project')::uuid AND s->'project'=s#>'{source,project}'
      AND s->'database'=s#>'{source,database}' AND s->'oid'=s#>'{source,oid}'
      AND s->'accountant'=s#>'{source,accountant}' AND s->'manager'=s#>'{source,manager}'
      AND s#>'{second,inspector}'=s#>'{source,inspector}' AND s#>'{second,allowed}'=s->'accountant'
      AND (SELECT count(DISTINCT (s->'source'->>key)::int)
           FROM unnest(ARRAY['accountant','manager','inspector','proposer']) AS key)=4
      AND ((u.id=(s->>'accountant')::int AND a.role='VIEWER' AND t.accountant_active)
        OR (u.id=(s->>'manager')::int AND a.role='MANAGER' AND t.manager_active)
        OR (u.id=(s#>>'{second,inspector}')::int AND a.role='OPERATOR' AND t.inspector_active
            AND EXISTS (SELECT FROM fo.anchor f WHERE f.binding=s->'source'
                        AND f.inspector_active AND f.expires>clock_timestamp())))
$$;
ALTER FUNCTION ti.authority OWNER TO ti_reader;

-- Compute both ceilings from all coverage and allocation rows BEFORE
-- visibility joins. The inspector can see limited order metadata with
-- A+B alone. The invoice requires A+B and the separate A receipt.
CREATE FUNCTION ti.evidence(s jsonb) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
WITH purchase AS MATERIALIZED (
    SELECT p.id,p.document_reference,p.currency,d.id AS approval,d.version,v.fingerprint,
           v.q1,v.q2,ii.receipt AS second_id,ii.digest AS second_digest,
           r.id AS receipt,r.document_reference AS receipt_ref,i.digest
    FROM ti.anchor t JOIN fo.anchor f ON f.binding=t.binding->'source'
    JOIN gr.commission g ON g.binding=f.binding AND g.active
    JOIN fo.submission v ON v.fingerprint=f.binding->>'fingerprint'
      AND v.reference=f.binding#>>'{comparison,reference}' AND v.actor=(f.binding->>'proposer')::int
    JOIN fo.decision d ON d.version=v.id AND d.action='approve' AND d.actor=(s->>'manager')::int
    JOIN gr.route route ON route.manager=d.actor AND route.approval=d.id::text
      AND route.approved_on=d.created_at::date
    JOIN public.purchasing_purchaseevidence p ON p.id=route.purchase AND p.route='FORMAL'
      AND p.id=(f.binding->>'formal')::uuid AND p.project_id=(s->>'project')::uuid
      AND p.supplier_id=(f.binding->>'supplier')::uuid AND p.currency=f.binding#>>'{comparison,currency}'
    JOIN public.projects_party vendor ON vendor.id=p.supplier_id AND vendor.active AND vendor.identity_kind='EXTERNAL'
    JOIN public.purchasing_receiptevidence r ON r.purchase_id=p.id AND r.id=(f.binding->>'receipt')::uuid
      AND r.document_reference=f.binding->>'receipt_ref'
    JOIN fo.inspection i ON i.receipt=r.id AND i.version=v.id AND i.actor=(f.binding->>'inspector')::int
      AND i.digest=f.binding->>'pdf_digest'
    LEFT JOIN ti.inspection ii ON ii.approval=d.id
    JOIN ti.original pdf ON encode(sha256(pdf.body),'hex')=s->>'digest' AND s->>'digest'<>i.digest
    WHERE t.binding=s AND t.source_active AND t.second_active
      AND s#>>'{second,digest}' NOT IN (i.digest,s->>'digest')
      AND (s#>>'{second,receipt}')::uuid<>r.id AND s#>>'{second,reference}'<>r.document_reference
      AND s#>>'{second,coverage}' ~ '[^[:space:]]'
      AND (ii.receipt IS NULL OR (ii.receipt=(s#>>'{second,receipt}')::uuid
           AND ii.digest=s#>>'{second,digest}' AND ii.actor=i.actor))
      AND v.q1=100 AND v.q2=20 AND NOT EXISTS(SELECT FROM fo.submission child WHERE child.previous=v.id)
       AND least(g.expires,f.expires,t.expires)>clock_timestamp()
      AND v.fingerprint=encode(sha256(convert_to((f.binding->'comparison')::text,'UTF8')),'hex')
      AND jsonb_array_length(s->'original')=2
      AND (s#>>'{original,0,line}')::uuid<>(s#>>'{original,1,line}')::uuid
), raw AS MATERIALIZED (
    SELECT l.purchase_id,l.id AS line,l.number,l.unit,l.item_code,l.quantity,l.unit_price,l.work_node_id,l.kind,
           r.id AS row_id,r.receipt_id,r.coverage_reference,r.unit AS received_unit,r.received,r.accepted,r.rejected,
           r.service_effect_id,
           coalesce((SELECT sum(x.quantity) FROM public.purchasing_matchallocation x
                     WHERE x.receipt_line_id=r.id),0) AS used
    FROM purchase p
    JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id
    LEFT JOIN public.purchasing_receiptline r ON r.purchase_line_id=l.id
), caps AS MATERIALIZED (
    SELECT line,count(*) AS n,sum(received) AS total_received,sum(accepted) AS total_accepted,
           sum(rejected) AS total_rejected,
           least(max(quantity)-sum(used),sum(accepted-used)) AS available
    FROM raw GROUP BY line
    HAVING bool_and(received_unit=unit AND used<=accepted) AND sum(received)<=max(quantity)
), complete AS MATERIALIZED (
    SELECT p.*,1 AS receipt_version,CASE WHEN p.second_id IS NULL THEN 2 ELSE 3 END AS required
    FROM purchase p
    WHERE (SELECT count(*) FROM raw)=CASE WHEN p.second_id IS NULL THEN 2 ELSE 3 END
      AND (SELECT count(*) FROM public.purchasing_receiptevidence WHERE purchase_id=p.id)
          =CASE WHEN p.second_id IS NULL THEN 1 ELSE 2 END
      AND (SELECT encode(sha256(convert_to(string_agg(concat_ws('|',trim_scale(received),
              trim_scale(accepted),trim_scale(rejected)),'|' ORDER BY number),'UTF8')),'hex')
           FROM raw WHERE receipt_id=p.receipt)=s#>>'{source,amounts_digest}'
), documents AS MATERIALIZED (
    SELECT r.id,d.recorded_on,v.version,v.digest
    FROM complete p JOIN public.purchasing_receiptevidence r
      ON r.purchase_id=p.id AND r.id IN (p.receipt,p.second_id)
    JOIN gr.document d ON d.receipt=r.id
    JOIN gr.effective e ON e.receipt=r.id AND e.version=1
    JOIN gr.revision v ON v.receipt=e.receipt AND v.version=e.version AND v.parent IS NULL
      AND v.digest=CASE r.id WHEN p.receipt THEN p.digest ELSE p.second_digest END
      AND encode(sha256(v.body),'hex')=v.digest
    WHERE r.document_reference=CASE r.id WHEN p.receipt THEN p.receipt_ref ELSE s#>>'{second,reference}' END
      AND (SELECT count(*) FROM public.purchasing_receiptline WHERE receipt_id=r.id)
          =CASE WHEN r.id=p.receipt THEN 2 ELSE 1 END
      AND v.manifest=(SELECT jsonb_object_agg(row_id::text,
            jsonb_build_array(purchase_id,line,receipt_id,row_id,coverage_reference)) FROM raw WHERE receipt_id=r.id)
), visible AS MATERIALIZED (
    SELECT a.*,cap.available,cap.total_received,cap.total_accepted,cap.total_rejected,
           d.version,d.digest,d.recorded_on,o.orig,(a.receipt_id=p.receipt) AS first_doc
    FROM complete p
    JOIN raw a ON a.purchase_id=p.id
    JOIN caps cap ON cap.line=a.line AND cap.n=CASE WHEN a.number=1 THEN p.required-1 ELSE 1 END
    JOIN documents d ON d.id=a.receipt_id
    JOIN gr.allowed_line l ON l.line=a.line
    JOIN gr.allowed_row r ON r.id=a.row_id AND r.receipt=a.receipt_id AND r.version=d.version
    JOIN public.projects_worknode w ON w.id=a.work_node_id AND w.project_id=(s->>'project')::uuid
      AND w.status='ACTIVE' AND w.unit=a.unit
    CROSS JOIN LATERAL (SELECT s#>'{source,comparison,lines}'->(a.number-1) AS pin) x
    CROSS JOIN LATERAL (SELECT s->'original'->(a.number-1) AS orig) o
    JOIN public.inventory_material m ON m.id=(x.pin->>'material')::uuid
      AND m.active AND m.code=a.item_code AND m.base_unit=a.unit
    WHERE a.number IN (1,2) AND a.service_effect_id IS NULL AND a.kind='GOODS'
      AND a.received_unit=a.unit AND a.accepted>=a.used
      AND a.quantity=CASE a.number WHEN 1 THEN p.q1 ELSE p.q2 END
      AND a.line=(x.pin->>'line')::uuid
      AND ((a.receipt_id=p.receipt AND a.row_id=(x.pin->>'row')::uuid
            AND a.coverage_reference='COV-'||(x.pin->>'row'))
        OR (a.receipt_id=p.second_id AND a.number=1 AND a.row_id=(s#>>'{second,row}')::uuid
            AND a.coverage_reference=s#>>'{second,coverage}' AND (a.received,a.accepted,a.rejected)=(30,25,2)))
      AND a.work_node_id=(x.pin->>'node')::uuid AND a.item_code=x.pin->>'code'
      AND a.unit=x.pin->>'unit' AND a.unit_price=(x.pin->>'price')::numeric
      AND o.orig->>'quantity' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
      AND o.orig->>'price' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
)
SELECT jsonb_build_object('invoice',s->'invoice','number',s->'number','invoice_digest',s->'digest',
    'order_id',p.id,'order_ref',p.document_reference,'currency',p.currency,
    'approval',p.approval,'submission',p.version,'fingerprint',p.fingerprint,
    'receipt_id',p.receipt,'receipt_ref',p.receipt_ref,'receipt_version',p.receipt_version,
    'second_id',p.second_id,'second_digest',p.second_digest,'second_ref',s#>>'{second,reference}',
    'receipt_digest',p.digest,'rows',(SELECT jsonb_agg(jsonb_build_object(
        'invoice_line',orig->>'line','purchase_line',line,'code',item_code,'unit',unit,
        'ordered',trim_scale(quantity)::text,'price',trim_scale(unit_price)::text,
        'received',trim_scale(total_received)::text,'accepted',trim_scale(total_accepted)::text,
        'rejected',trim_scale(total_rejected)::text,
        'pending',trim_scale(total_received-total_accepted-total_rejected)::text,
        'unreceived',trim_scale(quantity-total_received)::text,
        'available',trim_scale(available)::text,'original_qty',orig->>'quantity',
        'original_price',orig->>'price','sources',(SELECT jsonb_agg(jsonb_build_object(
            'receipt_id',z.receipt_id,'receipt_line',z.row_id,'coverage',z.coverage_reference,
            'received',trim_scale(z.received)::text,'accepted',trim_scale(z.accepted)::text,
            'rejected',trim_scale(z.rejected)::text,'used',trim_scale(z.used)::text,
            'version',z.version,'digest',z.digest,'recorded_on',z.recorded_on)
            ORDER BY z.first_doc DESC,z.row_id) FROM visible z WHERE z.line=a.line))
        ORDER BY number) FROM visible a WHERE a.first_doc))
FROM complete p WHERE (SELECT count(*) FROM visible)=p.required
$$;
ALTER FUNCTION ti.evidence OWNER TO ti_reader;

-- Keep source references, original document values and staff inputs side by
-- side. A correct total cannot compensate for an invalid individual line.
CREATE FUNCTION ti.annotate(proof jsonb, quantities numeric[], prices numeric[]) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_agg(item || jsonb_build_object(
        'order_id',proof->'order_id','receipt_id',proof->'receipt_id',
        'receipt_version',proof->'receipt_version','receipt_digest',proof->'receipt_digest',
        'approval',proof->'approval','submission',proof->'submission','fingerprint',proof->'fingerprint',
        'invoice_digest',proof->'invoice_digest',
        'entered_qty',trim_scale(quantities[n])::text,'entered_price',trim_scale(prices[n])::text,
        'valid',quantities[n]=(item->>'original_qty')::numeric AND quantities[n]<=(item->>'available')::numeric
            AND prices[n]=(item->>'original_price')::numeric AND prices[n]=(item->>'price')::numeric
    ) ORDER BY n)
    FROM jsonb_array_elements(proof->'rows') WITH ORDINALITY AS rows_in(item,n)
$$;
ALTER FUNCTION ti.annotate OWNER TO ti_reader;

-- One stable snapshot for actor, latest event and current source, including
-- grants and the exact file hashes. An unavailable source never falls back
-- to an event's cached quantities or to a historical PDF.
CREATE FUNCTION ti.read_scope(s jsonb, actor integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    prev ti.event;
    proof jsonb;
    items jsonb;
    ready boolean := false;
BEGIN
    ctx := ti.authority(s,actor);
    IF ctx IS NULL THEN RETURN NULL; END IF;
    IF ctx->>'role'='inspector' THEN
        proof := ti.evidence(s);
        IF proof IS NULL THEN RETURN NULL; END IF;
        RETURN ctx || jsonb_build_object(
            'status',CASE WHEN proof->>'second_id' IS NULL THEN 'OPEN' ELSE 'INSPECTED' END,
            'ready',proof->>'second_id' IS NULL,'order_ref',proof->'order_ref',
            'approval',proof->'approval','receipt_ref',proof->'receipt_ref',
            'second_ref',CASE WHEN proof->>'second_id' IS NOT NULL THEN proof->'second_ref' END);
    END IF;
    SELECT * INTO prev FROM ti.event e WHERE e.invoice=(s->>'invoice')::uuid
      AND NOT EXISTS(SELECT FROM ti.event newer WHERE newer.previous=e.id);
    IF ctx->>'role'='manager' AND coalesce(prev.status,'') NOT IN ('SUBMITTED','REVIEWED') THEN
        RETURN ctx || jsonb_build_object('status','EMPTY','version',NULL,'eligible',false,'ready',false,'rows','[]'::jsonb);
    END IF;
    ctx := ctx || jsonb_build_object('status',coalesce(prev.status,'EMPTY'),'version',prev.id,
        'reason',coalesce(prev.reason,''),'note',coalesce(prev.note,''));
    proof := ti.evidence(s);
    IF proof->>'second_id' IS NULL THEN
        RETURN ctx || jsonb_build_object('eligible',false,'ready',false,'rows','[]'::jsonb);
    END IF;
    IF prev.id IS NOT NULL THEN
        items := ti.annotate(proof,
            ARRAY[(prev.items#>>'{0,entered_qty}')::numeric,(prev.items#>>'{1,entered_qty}')::numeric],
            ARRAY[(prev.items#>>'{0,entered_price}')::numeric,(prev.items#>>'{1,entered_price}')::numeric]);
        ready := prev.evidence=proof AND prev.items=items
            AND items @> '[{"valid":true}]'::jsonb AND NOT items @> '[{"valid":false}]'::jsonb;
    ELSE
        items := ti.annotate(proof,
            ARRAY[(proof#>>'{rows,0,original_qty}')::numeric,(proof#>>'{rows,1,original_qty}')::numeric],
            ARRAY[(proof#>>'{rows,0,original_price}')::numeric,(proof#>>'{rows,1,original_price}')::numeric]);
    END IF;
    RETURN ctx || proof || jsonb_build_object('eligible',true,'ready',ready,'rows',items);
END $$;
ALTER FUNCTION ti.read_scope OWNER TO ti_reader;

CREATE FUNCTION ti.pdf(s jsonb, actor integer, kind text, digest text) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH permitted AS MATERIALIZED (SELECT ti.read_scope(s,actor) doc)
    SELECT CASE
        WHEN kind='invoice' AND doc->>'invoice_digest'=digest THEN (SELECT body FROM ti.original)
        WHEN kind='second' AND doc->>'second_digest'=digest THEN (
            SELECT v.body FROM gr.revision v WHERE v.receipt=(doc->>'second_id')::uuid
              AND v.version=1 AND v.digest=$4)
        WHEN kind='receipt' AND doc->>'receipt_digest'=digest THEN (
            SELECT v.body FROM gr.revision v WHERE v.receipt=(doc->>'receipt_id')::uuid
              AND v.version=(doc->>'receipt_version')::int AND v.digest=$4)
    END FROM permitted WHERE doc->>'eligible'='true'
$$;
ALTER FUNCTION ti.pdf OWNER TO ti_reader;

CREATE FUNCTION ti.act(s jsonb,actor integer,k uuid,expected uuid,action text,
                       quantities numeric[],prices numeric[],note text,reason text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    proof jsonb;
    prev ti.event;
    prior ti.event;
    payload jsonb;
    items jsonb;
    result uuid;
    next_status text;
    doc uuid := (s->>'invoice')::uuid;
BEGIN
    IF session_user<>'ti_web' OR current_setting('transaction_isolation')<>'read committed'
       OR action IS NULL OR action NOT IN ('save','send','return','review') OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM ti.fence((s->>'project')::uuid);
    -- These STABLE functions see the same fresh post-wait statement snapshot.
    SELECT ti.authority(s,actor),ti.evidence(s) INTO ctx,proof;
    IF ctx IS NULL OR ctx->>'role'='inspector' OR (ctx->>'role'='manager')<>(action IN ('review','return'))
    THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO prev FROM ti.event e WHERE e.invoice=doc
      AND NOT EXISTS(SELECT FROM ti.event newer WHERE newer.previous=e.id);
    IF action<>'return' AND proof->>'second_id' IS NULL THEN RAISE check_violation; END IF;
    payload := jsonb_build_array(expected,action,quantities,prices,note,reason);
    SELECT * INTO prior FROM ti.event e WHERE e.request_key=k;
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
        items := ti.annotate(proof,quantities,prices);
        next_status := 'DRAFT';
    ELSIF action='return' AND prev.status='SUBMITTED' THEN
        IF reason !~ '[^[:space:]]' THEN RAISE check_violation; END IF;
        -- A still-commissioned manager may return the submitted version
        -- even when its source is now unavailable. Preserve the original.
        proof := prev.evidence;
        items := prev.items;
        next_status := 'RETURNED';
    ELSIF (action='send' AND prev.status='DRAFT') OR (action='review' AND prev.status='SUBMITTED') THEN
        items := ti.annotate(proof,
            ARRAY[(prev.items#>>'{0,entered_qty}')::numeric,(prev.items#>>'{1,entered_qty}')::numeric],
            ARRAY[(prev.items#>>'{0,entered_price}')::numeric,(prev.items#>>'{1,entered_price}')::numeric]);
        IF prev.evidence IS DISTINCT FROM proof OR prev.items IS DISTINCT FROM items
           OR items#>>'{0,valid}' IS DISTINCT FROM 'true' OR items#>>'{1,valid}' IS DISTINCT FROM 'true'
        THEN RAISE check_violation; END IF;
        next_status := CASE WHEN action='send' THEN 'SUBMITTED' ELSE 'REVIEWED' END;
    ELSE
        RAISE check_violation;
    END IF;
    INSERT INTO ti.event(previous,invoice,actor,status,request_key,request,evidence,items,note,reason)
        VALUES(prev.id,doc,actor,next_status,k,payload,proof,items,
            CASE WHEN action='save' THEN note ELSE prev.note END, reason) RETURNING id INTO result;
    RETURN result;
END $$;
ALTER FUNCTION ti.act OWNER TO ti_append;

-- This role cannot choose the order, row, unit, version or grantee. The
-- pinned PDF in this witness describes exactly 30/25/2 on A, and no B.
CREATE FUNCTION ti.inspect(s jsonb, actor integer, k uuid, reference text, received numeric,
                           accepted numeric, rejected numeric, reason text, body bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    proof jsonb;
    prior ti.inspection;
    payload jsonb;
    receipt_key uuid := (s#>>'{second,receipt}')::uuid;
    row_key uuid := (s#>>'{second,row}')::uuid;
    coverage text := s#>>'{second,coverage}';
    digest_in text := encode(sha256(body),'hex');
    purchase_key uuid;
    line_key uuid;
BEGIN
    IF session_user<>'ti_web' OR current_setting('transaction_isolation')<>'read committed' OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM ti.fence((s->>'project')::uuid);
    SELECT ti.authority(s,actor),ti.evidence(s) INTO ctx,proof;
    IF ctx->>'role' IS DISTINCT FROM 'inspector' THEN RAISE insufficient_privilege; END IF;
    IF proof IS NULL OR reference IS DISTINCT FROM s#>>'{second,reference}'
       OR (received,accepted,rejected) IS DISTINCT FROM (30::numeric,25::numeric,2::numeric)
       OR greatest(scale(received),scale(accepted),scale(rejected))>4
       OR reason IS NULL OR reason !~ '[^[:space:]]' OR length(reason)>300
       OR body IS NULL OR octet_length(body)>2097152 OR substring(body FROM 1 FOR 5)<>decode('255044462d','hex')
       OR digest_in IS DISTINCT FROM s#>>'{second,digest}'
    THEN RAISE check_violation; END IF;

    purchase_key := (proof->>'order_id')::uuid;
    line_key := (proof#>>'{rows,0,purchase_line}')::uuid;
    payload := jsonb_build_array(reference,received,accepted,rejected,reason,digest_in,purchase_key,line_key);
    SELECT * INTO prior FROM ti.inspection i WHERE i.request_key=k;
    IF FOUND THEN
        IF prior.actor<>actor OR prior.request<>payload OR prior.receipt<>receipt_key
           OR prior.approval<>(proof->>'approval')::uuid OR prior.receipt IS DISTINCT FROM (proof->>'second_id')::uuid
        THEN RAISE unique_violation; END IF;
        RETURN prior.receipt;
    END IF;
    IF proof->>'second_id' IS NOT NULL OR received>(proof#>>'{rows,0,unreceived}')::numeric
    THEN RAISE check_violation; END IF;
    INSERT INTO public.purchasing_receiptevidence(id,purchase_id,document_reference)
        VALUES(receipt_key,purchase_key,reference);
    INSERT INTO public.purchasing_receiptline(id,receipt_id,purchase_line_id,coverage_reference,
                                              received,accepted,rejected,unit)
        VALUES(row_key,receipt_key,line_key,coverage,received,accepted,rejected,proof#>>'{rows,0,unit}');
    INSERT INTO gr.document(receipt,recorded_on) VALUES(receipt_key,current_date);
    INSERT INTO gr.revision(receipt,version,manifest,body,digest)
        VALUES(receipt_key,1,jsonb_build_object(row_key::text,
            jsonb_build_array(purchase_key,line_key,receipt_key,row_key,coverage)),body,digest_in);
    INSERT INTO gr.effective(receipt,version) VALUES(receipt_key,1);
    INSERT INTO gr.allowed_row(id,receipt,version) VALUES(row_key,receipt_key,1);
    INSERT INTO ti.inspection(receipt,approval,actor,request_key,request,digest)
        VALUES(receipt_key,(proof->>'approval')::uuid,actor,k,payload,digest_in);
    RETURN receipt_key;
END $$;
ALTER FUNCTION ti.inspect OWNER TO ti_recorder;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ti FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ti.fence(uuid),ti.authority(jsonb,integer),ti.evidence(jsonb) TO ti_recorder;
GRANT EXECUTE ON FUNCTION ti.inspect(jsonb,integer,uuid,text,numeric,numeric,numeric,text,bytea) TO ti_web;
GRANT EXECUTE ON FUNCTION ti.fence(uuid),ti.authority(jsonb,integer),ti.evidence(jsonb),
    ti.annotate(jsonb,numeric[],numeric[]) TO ti_append;
GRANT EXECUTE ON FUNCTION ti.read_scope(jsonb,integer),
    ti.act(jsonb,integer,uuid,uuid,text,numeric[],numeric[],text,text),
    ti.pdf(jsonb,integer,text,text) TO ti_web;

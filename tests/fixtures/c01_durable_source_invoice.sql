-- Install only as part of the disposable runner transaction. No Django migration.
DO $$
BEGIN
    IF current_database() !~ '^erp_durable_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR NOT EXISTS(SELECT FROM public.purchasing_receiptline)
       OR NOT EXISTS(SELECT FROM pg_roles WHERE rolname='d_web' AND rolcanlogin AND NOT rolinherit
             AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolbypassrls)
       OR has_schema_privilege('d_web','public','CREATE')
       OR has_database_privilege('d_web',current_database(),'TEMP,CREATE')
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE d_owner NOLOGIN;
CREATE SCHEMA d AUTHORIZATION d_owner;
REVOKE ALL ON SCHEMA d FROM PUBLIC;
GRANT USAGE ON SCHEMA d TO d_web;
GRANT SELECT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline,public.purchasing_matchdecision,
    public.purchasing_matchallocation,public.projects_worknode,public.projects_party TO d_owner;
GRANT SELECT(supplier_id,supplier_reference) ON public.purchasing_supplierinvoice TO d_owner;
GRANT REFERENCES ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline,public.projects_project,
    public.projects_party,public.auth_user TO d_owner;
GRANT SELECT(id,is_active) ON public.auth_user TO d_owner;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO d_owner;
GRANT SELECT(id,name) ON public.auth_group TO d_owner;
GRANT SELECT(user_id,project_id,role,active) ON public.access_control_projectaccess TO d_owner;
GRANT SELECT(id,status),UPDATE(id) ON public.projects_project TO d_owner;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor TO d_owner;
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization(), public.purch_freeze_source() TO d_owner;
SET LOCAL ROLE d_owner;
CREATE TABLE d.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL
);
CREATE TABLE d.task (
    id uuid PRIMARY KEY, project uuid NOT NULL REFERENCES public.projects_project,
    purchase uuid UNIQUE NOT NULL REFERENCES public.purchasing_purchaseevidence,
    buyer integer NOT NULL REFERENCES public.auth_user
);
CREATE TABLE d.assignment (
    task uuid NOT NULL REFERENCES d.task, actor int NOT NULL REFERENCES public.auth_user,
    action text NOT NULL, channel text NOT NULL, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(task,actor,action,channel)
);
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.anchor FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.task FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION d.live() RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS(SELECT FROM d.anchor a JOIN pg_database b ON b.datname=current_database()
        JOIN pg_roles r ON r.rolname=session_user WHERE session_user='d_web' AND r.oid<>b.datdba
        AND NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolbypassrls
        AND a.expires>clock_timestamp() AND a.binding->>'database'=current_database()
        AND (a.binding->>'oid')::oid=b.oid AND a.binding->>'role'=session_user
        AND current_database() ~ '^erp_durable_[0-9a-f]{12}$'
        AND current_setting('server_version_num')::int/10000=18
        AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432)
$$;
CREATE FUNCTION d.ready(s jsonb) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT d.live() AND EXISTS(SELECT FROM d.anchor WHERE binding=s)
$$;
CREATE FUNCTION d.allowed(t uuid,u integer,a text) RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT d.live() AND EXISTS(
        SELECT FROM d.assignment x JOIN d.task h ON h.id=x.task
        JOIN public.projects_project p ON p.id=h.project AND p.status='ACTIVE'
        JOIN public.auth_user e ON e.id=x.actor AND e.is_active
        JOIN public.auth_user_groups g ON g.user_id=e.id
        JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
        JOIN public.access_control_projectaccess m ON m.project_id=p.id AND m.user_id=e.id AND m.active
        WHERE x.task=t AND x.actor=u AND x.action=a AND x.active
          AND (a NOT IN ('approve','review','return') OR m.role='MANAGER'))
$$;
CREATE FUNCTION d.tasks(p uuid,u integer) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT id FROM d.task WHERE project=p AND (d.allowed(id,u,'read') OR d.allowed(id,u,'source_read'))
    ORDER BY id
$$;
CREATE FUNCTION d.fence(t uuid) RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RAISE insufficient_privilege; END IF;
    PERFORM public.erp_lock_authorization();
    PERFORM p.id FROM public.projects_project p JOIN d.task h ON h.project=p.id
        WHERE h.id=t FOR NO KEY UPDATE OF p;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM d.task WHERE id=t FOR UPDATE;
END $$;
CREATE FUNCTION d.channel_lock() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM singleton FROM public.access_control_authorization_anchor WHERE singleton FOR UPDATE;
    RETURN NULL;
END $$;
CREATE TRIGGER serial BEFORE INSERT OR UPDATE OR DELETE ON d.assignment
    FOR EACH STATEMENT EXECUTE FUNCTION d.channel_lock();
-- A: one immutable order version and one independent authority per purchase.
-- Neither a task assignment nor a buyer's explanation is a decision.
-- Direct purchases have a prior authorization document, not an order approval.
CREATE TABLE d.permit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task uuid UNIQUE NOT NULL REFERENCES d.task,
    issuer integer NOT NULL REFERENCES public.auth_user,
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    version integer NOT NULL DEFAULT 1 CHECK(version=1),
    reference text NOT NULL CHECK(reference ~ '[^[:space:]]'),
    basis jsonb NOT NULL, body bytea NOT NULL,
    digest text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
    UNIQUE(task,id)
);
CREATE TABLE d.order_record (
    permit uuid UNIQUE,
    FOREIGN KEY(task,permit) REFERENCES d.permit(task,id),
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task uuid UNIQUE NOT NULL REFERENCES d.task,
    actor integer NOT NULL REFERENCES public.auth_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    note text NOT NULL, basis jsonb NOT NULL,
    body bytea NOT NULL, digest text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED
);
CREATE TABLE d.authority (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission uuid NOT NULL UNIQUE REFERENCES d.order_record,
    actor integer NOT NULL REFERENCES public.auth_user,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reference text NOT NULL CHECK(reference ~ '[^[:space:]]')
);
-- Store the private bytes and native rows once. No subsequent version has a
-- field capable of replacing them or of carrying a second allocation balance.
CREATE TABLE d.receipt_record (
    receipt uuid PRIMARY KEY REFERENCES public.purchasing_receiptevidence,
    authority uuid NOT NULL REFERENCES d.authority,
    basis jsonb NOT NULL, body bytea NOT NULL,
    digest text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED
);
CREATE TABLE d.receipt_version (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt uuid NOT NULL REFERENCES d.receipt_record,
    number integer NOT NULL CHECK(number>=0),
    previous uuid UNIQUE,
    actor integer NOT NULL REFERENCES public.auth_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK(status IN ('RECORDED','ACCEPTED','SUSPENDED')),
    note text NOT NULL,
    UNIQUE(receipt,number), UNIQUE(receipt,id),
    FOREIGN KEY(receipt,previous) REFERENCES d.receipt_version(receipt,id),
    CHECK((number=0)=(previous IS NULL) AND (number=0)=(status='RECORDED'))
);
DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['permit','order_record','authority','receipt_record','receipt_version'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.%I
            FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()', tbl);
    END LOOP;
END $$;

-- A statement snapshot of all native lines. Fail closed on a mismatched
-- parent or unit rather than making a row disappear from the comparison.
CREATE FUNCTION d.order_basis(t uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('project',p.project_id,'supplier',p.supplier_id,'currency',p.currency,
        'purchase',p.id,'reference',p.document_reference,'identity',p.identity,
        'route',p.route,'kind',min(l.kind),'lines',jsonb_agg(jsonb_build_object(
            'line',l.id,'node',l.work_node_id,'number',l.number,'code',l.item_code,
            'unit',l.unit,'price',trim_scale(l.unit_price)::text,'ordered',trim_scale(l.quantity)::text)
            ORDER BY l.number))
    FROM d.task x JOIN public.purchasing_purchaseevidence p ON p.id=x.purchase AND p.project_id=x.project
    JOIN public.projects_party v ON v.id=p.supplier_id AND v.active AND v.identity_kind='EXTERNAL'
    JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id
    LEFT JOIN public.projects_worknode w ON w.id=l.work_node_id AND w.project_id=p.project_id AND w.status='ACTIVE'
    WHERE x.id=t
    GROUP BY p.id,p.project_id,p.supplier_id,p.currency,p.document_reference,p.identity,p.route
    HAVING count(DISTINCT l.kind)=1 AND count(w.id)=count(*)
$$;

CREATE FUNCTION d.receipt_basis(t uuid,r uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('receipt',e.id,'reference',e.document_reference,'purchase',e.purchase_id,
        'lines',jsonb_agg(jsonb_build_object('row',a.id,'line',a.purchase_line_id,'unit',a.unit,
            'coverage',a.coverage_reference,'received',trim_scale(a.received)::text,
            'accepted',trim_scale(a.accepted)::text,'rejected',trim_scale(a.rejected)::text,
            'pending',trim_scale(a.received-a.accepted-a.rejected)::text) ORDER BY l.number,a.id))
    FROM d.task x JOIN public.purchasing_receiptevidence e ON e.purchase_id=x.purchase
    JOIN public.purchasing_receiptline a ON a.receipt_id=e.id
    JOIN public.purchasing_purchaseline l ON l.id=a.purchase_line_id
    WHERE x.id=t AND e.id=r
    GROUP BY e.id,e.document_reference,e.purchase_id
    HAVING bool_and(l.purchase_id=e.purchase_id AND l.unit=a.unit AND a.service_effect_id IS NULL)
$$;

-- The input contains exactly one entry per native row and only individually
-- verified allocations. Ambiguity fails closed rather than duplicating usage.
CREATE FUNCTION d.capacity(ordered numeric,rows_in jsonb) RETURNS numeric
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
    WITH native AS (
        SELECT (item->>'row')::uuid AS id,(item->>'accepted')::numeric AS accepted,
               item->'allocations' AS allocations FROM jsonb_array_elements(rows_in) x(item)
    ), used AS (
        SELECT n.id,(a->>0)::uuid AS allocation,(a->>2)::numeric AS qty
        FROM native n CROSS JOIN LATERAL jsonb_array_elements(n.allocations) x(a)
    ), balance AS (
        SELECT n.*,coalesce((SELECT sum(qty) FROM used u WHERE u.id=n.id),0) AS consumed FROM native n
    )
    SELECT least(ordered,sum(accepted))-sum(consumed) FROM balance
    HAVING count(*)=count(DISTINCT id) AND count(*)>0
       AND count(accepted)=count(*) AND count(allocations)=count(*)
       AND bool_and(accepted>=consumed) AND ordered>=sum(consumed)
       AND (SELECT count(*)=count(DISTINCT allocation) AND count(*)=count(qty)
                   AND count(*) FILTER (WHERE qty<=0)=0 FROM used)
$$;

-- A single normalized input to B1. Collapse history by receipt, never by
-- order. Aggregate positive confirmed consumption once per native row.
CREATE FUNCTION d.facts(t uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
WITH head AS (
    SELECT d.order_basis(t) AS basis,x.purchase,o.id AS submission,o.actor AS buyer,o.note,o.digest,
           o.basis AS pinned,pr.id AS permit_id,pr.digest AS permit_digest,
           pr.version AS permit_version,pr.reference AS permit_ref,pr.issued_at,pr.issuer,
           (pr.id=o.permit AND pr.id=a.id AND pr.basis=d.order_basis(t) AND pr.issued_at<o.recorded_at
            AND a.decided_at=pr.issued_at AND pr.issuer<>x.buyer AND pr.issuer=a.actor AND pr.reference=a.reference
            AND pr.digest<>o.digest) AS authorized,a.id AS decision,a.actor,a.reference
    FROM d.task x LEFT JOIN d.permit pr ON pr.task=x.id LEFT JOIN d.order_record o ON o.task=x.id
    LEFT JOIN d.authority a ON a.submission=o.id WHERE x.id=t
), docs AS MATERIALIZED (
    SELECT e.id,e.document_reference,rr.digest,rr.basis,d.receipt_basis(t,e.id) AS native,
           v.id AS version,v.status,v.number,v.note,rr.authority,h.decision,
           (SELECT x.actor FROM d.receipt_version x WHERE x.receipt=e.id AND x.number=0) AS inspector,
           (SELECT jsonb_agg(jsonb_build_object('version',x.id,'number',x.number,'actor',x.actor,
                   'status',x.status,'note',x.note,'time',x.recorded_at) ORDER BY x.number)
            FROM d.receipt_version x WHERE x.receipt=e.id) AS history
    FROM head h JOIN public.purchasing_receiptevidence e ON e.purchase_id=h.purchase
    LEFT JOIN d.receipt_record rr ON rr.receipt=e.id
    LEFT JOIN d.receipt_version v ON v.receipt=e.id AND NOT EXISTS (
        SELECT FROM d.receipt_version child WHERE child.previous=v.id)
), detail AS (
    SELECT l.id,l.number,l.quantity,r.id AS row_id,r.receipt_id,r.coverage_reference,r.unit,
           r.received,r.accepted,r.rejected,x.version,x.document_reference,x.digest,
           u.used,u.confirmed,u.allocations
    FROM head h JOIN public.purchasing_purchaseline l ON l.purchase_id=h.purchase
    LEFT JOIN public.purchasing_receiptline r ON r.purchase_line_id=l.id
    LEFT JOIN docs x ON x.id=r.receipt_id
    CROSS JOIN LATERAL (
        SELECT coalesce(sum(m.quantity),0) AS used,
               coalesce(bool_and(m.quantity>0 AND a.reason IS NOT DISTINCT FROM 'MATCHED'),true) AS confirmed,
               coalesce(jsonb_agg(jsonb_build_array(m.id,m.decision_id,trim_scale(m.quantity)::text)
                  ORDER BY m.id),'[]') AS allocations
        FROM public.purchasing_matchallocation m LEFT JOIN public.purchasing_matchdecision a
            ON a.invoice_line_id=m.decision_id WHERE m.receipt_line_id=r.id
    ) u
), grouped AS (
    SELECT id,number,coalesce(sum(accepted),0) AS accepted,max(quantity) AS ordered,
           bool_and(version IS NOT NULL AND confirmed AND accepted>0 AND used<=accepted)
              AND sum(received)<=max(quantity) AS valid,
           coalesce(jsonb_agg(jsonb_build_object('receipt',receipt_id,'row',row_id,'reference',document_reference,
               'version',version,'digest',digest,'coverage',coverage_reference,'unit',unit,
               'received',trim_scale(received)::text,'accepted',trim_scale(accepted)::text,
               'pending',trim_scale(received-accepted-rejected)::text,'rejected',trim_scale(rejected)::text,
               'used',trim_scale(used)::text,'allocations',allocations) ORDER BY receipt_id,row_id)
               FILTER(WHERE row_id IS NOT NULL),'[]') AS receipts
    FROM detail GROUP BY id,number
), totals AS (
    SELECT g.*,d.capacity(g.ordered,g.receipts) AS available FROM grouped g
), result AS (
    SELECT h.*,CASE
        WHEN basis IS NULL THEN 'SCOPE'
        WHEN basis->>'route'='DIRECT' AND authorized IS NOT TRUE THEN 'PRIOR_PERMIT'
        WHEN decision IS NULL THEN 'AUTHORITY'
        WHEN pinned IS DISTINCT FROM basis THEN 'ORDER_CHANGED'
        WHEN NOT EXISTS(SELECT FROM docs) OR EXISTS(SELECT FROM docs WHERE status IS DISTINCT FROM 'ACCEPTED')
             THEN 'NOT_ACCEPTED'
        WHEN EXISTS(SELECT FROM docs WHERE native IS DISTINCT FROM docs.basis OR authority IS DISTINCT FROM docs.decision)
             THEN 'RECEIPT_CHANGED'
        WHEN EXISTS(SELECT FROM totals WHERE valid IS NOT TRUE) THEN 'UNACCEPTED'
        WHEN EXISTS(SELECT FROM totals WHERE available IS NULL OR available<0) THEN 'UNVERIFIED'
        WHEN NOT EXISTS(SELECT FROM totals WHERE available>0) THEN 'EXHAUSTED'
        ELSE '' END AS blocker
    FROM head h
)
SELECT (basis-'lines') || jsonb_build_object(
    'eligible',blocker='','blocker',blocker,'record',submission,'order_digest',digest,
    'recorder',buyer,'order_note',note,'authority',decision,'approver',actor,'permit',reference,
    'permit_id',permit_id,'permit_digest',permit_digest,'permit_version',permit_version,
    'permit_ref',permit_ref,'issued_at',issued_at,'issuer',issuer,
    'receipts',coalesce((SELECT jsonb_agg(jsonb_build_object('receipt',x.id,'reference',x.document_reference,
        'version',x.version,'digest',x.digest,'status',coalesce(x.status,'EMPTY'),'note',x.note,
        'number',coalesce(x.number,0),'inspector',x.inspector,'history',coalesce(x.history,'[]'))
        ORDER BY x.document_reference,x.id) FROM docs x),'[]'),
    'rows',(SELECT jsonb_agg(l.item || jsonb_build_object(
        'accepted',trim_scale(q.accepted)::text,'consumed',trim_scale(q.accepted-q.available)::text,'available',trim_scale(q.available)::text,
        'receipts',q.receipts) ORDER BY q.number)
        FROM jsonb_array_elements(basis->'lines') l(item) JOIN totals q ON q.id=(l.item->>'line')::uuid))
FROM result
$$;

CREATE FUNCTION d.source(t uuid,u integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT d.facts(t) || jsonb_build_object('seen',encode(sha256(convert_to(d.facts(t)::text,'UTF8')),'hex'),'actions',(
        SELECT coalesce(jsonb_agg(a ORDER BY a),'[]')
        FROM unnest(ARRAY['issue','record','approve','inspect','inspect_service','accept','accept_service',
                          'describe','suspend']) AS p(a) WHERE d.allowed(t,u,a)))
    WHERE d.allowed(t,u,'source_read') AND d.allowed(t,u,'original')
$$;

CREATE FUNCTION d.asset(t uuid,version uuid,digest text) RETURNS bytea
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT body FROM d.permit p WHERE p.task=$1 AND p.id=$2 AND p.digest=$3
    UNION ALL
    SELECT body FROM d.order_record o WHERE o.task=$1 AND o.id=$2 AND o.digest=$3
    UNION ALL
    SELECT r.body FROM d.receipt_version v JOIN d.receipt_record r ON r.receipt=v.receipt
    JOIN d.authority a ON a.id=r.authority JOIN d.order_record o ON o.id=a.submission
    WHERE o.task=$1 AND v.id=$2 AND r.digest=$3
$$;

CREATE FUNCTION d.source_pdf(t uuid,u integer,version uuid,digest text) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT d.asset($1,$3,$4) WHERE d.allowed($1,$2,'source_read') AND d.allowed($1,$2,'original')
$$;

CREATE FUNCTION d.record(t uuid,u integer,action text,receipt uuid,expected uuid,note text,body bytea,seen text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    current_doc jsonb;
    snapshot jsonb;
    result uuid;
    state text;
    target uuid := receipt;
    suffix text;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed'
       OR action IS NULL OR action NOT IN ('issue','record','approve','inspect','inspect_service',
                                           'accept','accept_service','describe','suspend')
    THEN RAISE insufficient_privilege; END IF;
    PERFORM d.fence(t);
    ctx := d.source(t,u);
    IF ctx IS NULL OR NOT (ctx->'actions' ? action) THEN RAISE insufficient_privilege; END IF;
    IF seen IS DISTINCT FROM encode(sha256(convert_to(d.facts(t)::text,'UTF8')),'hex')
    THEN RAISE check_violation; END IF;
    IF expected IS NULL OR note IS NULL OR length(note)>240
       OR (action IN ('issue','record','approve','describe','suspend') AND note !~ '[^[:space:]]')
       OR (target IS NULL)<>(action IN ('issue','record','approve'))
       OR (body IS NOT NULL)<>(action IN ('issue','record','inspect','inspect_service'))
       OR (body IS NOT NULL AND (substring(body FROM 1 FOR 5)<>convert_to('%PDF-','UTF8')
                                   OR octet_length(body)>5242880))
    THEN RAISE check_violation; END IF;

    IF action='issue' THEN
        IF ctx->>'route'<>'DIRECT' OR expected<>(ctx->>'purchase')::uuid
           OR ctx->>'record' IS NOT NULL OR ctx->>'permit_id' IS NOT NULL
           OR NOT EXISTS(SELECT FROM d.task WHERE id=t AND buyer<>u)
        THEN RAISE check_violation; END IF;
        INSERT INTO d.permit(task,issuer,reference,basis,body)
        VALUES(t,u,note,d.order_basis(t),body) RETURNING id INTO result;
        RETURN result;
    END IF;
    IF action='record' THEN
        IF expected<>(ctx->>'purchase')::uuid OR ctx->>'record' IS NOT NULL
           OR NOT EXISTS(SELECT FROM d.task x WHERE x.id=t AND x.buyer=u)
        THEN RAISE check_violation; END IF;
        IF ctx->>'route'='DIRECT' THEN
            INSERT INTO d.order_record(task,actor,note,basis,body,permit)
            SELECT t,u,note,p.basis,$7,p.id FROM d.permit p
            WHERE p.task=t AND p.id=(ctx->>'permit_id')::uuid AND p.issuer<>u
              AND p.basis=d.order_basis(t) AND p.issued_at<clock_timestamp()
              AND p.digest<>encode(sha256($7),'hex') RETURNING id INTO result;
            IF NOT FOUND THEN RAISE check_violation; END IF;
            -- Link the already issued decision. The buyer cannot decide or supply its fields.
            INSERT INTO d.authority(id,submission,actor,reference,decided_at)
            SELECT id,result,issuer,reference,issued_at FROM d.permit WHERE task=t;
        ELSE
            INSERT INTO d.order_record(task,actor,note,basis,body)
            VALUES(t,u,note,d.order_basis(t),body) RETURNING id INTO result;
        END IF;
        RETURN result;
    END IF;

    IF NOT EXISTS(SELECT FROM d.order_record o WHERE o.task=t AND o.basis=d.order_basis(t))
    THEN RAISE check_violation; END IF;
    IF action='approve' THEN
        IF expected IS DISTINCT FROM (ctx->>'record')::uuid OR ctx->>'authority' IS NOT NULL
           OR u=(ctx->>'recorder')::integer
           OR ctx->>'route'<>'FORMAL'
        THEN RAISE check_violation; END IF;
        INSERT INTO d.authority(submission,actor,reference)
        VALUES(expected,u,note) RETURNING id INTO result;
        RETURN result;
    END IF;

    SELECT doc INTO current_doc FROM jsonb_array_elements(ctx->'receipts') e(doc)
    WHERE doc->>'receipt'=target::text;
    snapshot := d.receipt_basis(t,target);
    IF current_doc IS NULL OR snapshot IS NULL OR ctx->>'authority' IS NULL
    THEN RAISE check_violation; END IF;
    suffix := CASE WHEN ctx->>'kind'='SERVICE' THEN '_service' ELSE '' END;
    IF action='inspect'||suffix THEN
        IF current_doc->>'status'<>'EMPTY' OR expected<>(ctx->>'authority')::uuid
        THEN RAISE check_violation; END IF;
        INSERT INTO d.receipt_record(receipt,authority,basis,body) VALUES(target,expected,snapshot,body);
        state := 'RECORDED';
    ELSE
        IF expected IS DISTINCT FROM (current_doc->>'version')::uuid
           OR NOT EXISTS(SELECT FROM d.receipt_record r WHERE r.receipt=target
                         AND r.authority=(ctx->>'authority')::uuid AND r.basis=snapshot)
        THEN RAISE check_violation; END IF;
        IF action='accept'||suffix AND current_doc->>'status'='RECORDED'
           AND u<>(current_doc->>'inspector')::integer THEN
            state := 'ACCEPTED';
        ELSIF action IN ('describe','suspend') AND current_doc->>'status'='ACCEPTED' THEN
            IF action='describe' AND note=current_doc->>'note' THEN RAISE check_violation; END IF;
            state := CASE WHEN action='describe' THEN 'ACCEPTED' ELSE 'SUSPENDED' END;
        ELSE
            RAISE check_violation;
        END IF;
    END IF;
    INSERT INTO d.receipt_version(receipt,number,previous,actor,status,note)
    VALUES(target,CASE WHEN state='RECORDED' THEN 0 ELSE (current_doc->>'number')::integer+1 END,(current_doc->>'version')::uuid,u,state,note)
    RETURNING id INTO result;
    RETURN result;
END $$;

-- B1. A task scopes a source. Drafts have independent identities. The supplier key is
-- deliberately wider than a project. No public invoice or allocation writes.
CREATE TABLE d.draft (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), task uuid NOT NULL REFERENCES d.task,
    supplier uuid NOT NULL, reference varchar(160) NOT NULL, currency varchar(3) NOT NULL,
    creator integer NOT NULL, body bytea NOT NULL,
    digest text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
    CHECK(reference=btrim(reference) AND reference ~ '[^[:space:]]' AND reference !~ '[[:cntrl:]]'),
    CHECK(octet_length(body) BETWEEN 5 AND 5242880 AND substring(body,1,5)='\x255044462d'::bytea),
    UNIQUE(supplier,reference)
);
-- Empty by default. Only the lab administrator may opt in a completed
-- formal source, before the first draft. No mode flag comes from the form.
CREATE TABLE d.receipt_mode (task uuid PRIMARY KEY REFERENCES d.task);
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.receipt_mode
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE FUNCTION d.choose_receipts() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE facts jsonb;
BEGIN
    PERFORM d.fence(NEW.task);
    facts := d.facts(NEW.task);
    IF EXISTS (SELECT FROM d.draft WHERE task=NEW.task)
       OR (facts->>'eligible'='true' AND facts->>'route'='FORMAL' AND facts->>'kind'='GOODS'
           AND jsonb_array_length(facts->'rows')=1 AND jsonb_array_length(facts->'receipts')=2)
          IS NOT TRUE
    THEN RAISE check_violation; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER select_mode BEFORE INSERT ON d.receipt_mode
    FOR EACH ROW EXECUTE FUNCTION d.choose_receipts();

-- Project the verified d.facts rows without changing the A reader or
-- replacing its single aggregate capacity. Keep the exact native IDs.
CREATE FUNCTION d.receipt_rows(facts jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
    SELECT jsonb_agg((line - 'receipts') || jsonb_build_object(
        'row',r->'row','receipts',jsonb_build_array(r),'accepted',r->'accepted',
        'consumed',r->'used','line_available',line->'available',
        'available',trim_scale((r->>'accepted')::numeric-(r->>'used')::numeric)::text)
        ORDER BY r->>'reference',r->>'row')
    FROM jsonb_array_elements(facts->'rows') x(line)
    CROSS JOIN LATERAL jsonb_array_elements(line->'receipts') y(r)
    HAVING count(*)=2 AND count(DISTINCT r->>'row')=2 AND count(DISTINCT r->>'receipt')=2
       AND count(DISTINCT line->>'line')=1 AND count(r->>'digest')=2 AND count(r->>'version')=2
       AND bool_and((r->>'unit'=line->>'unit' AND
           (r->>'accepted')::numeric >= (r->>'used')::numeric) IS TRUE)
$$;

CREATE TABLE d.revision (
    id uuid PRIMARY KEY, invoice uuid NOT NULL REFERENCES d.draft,
    preparer integer NOT NULL, authority uuid NOT NULL REFERENCES d.authority,
    facts jsonb NOT NULL, UNIQUE(id,invoice)
);
CREATE TABLE d.item (
    revision uuid NOT NULL REFERENCES d.revision, position integer NOT NULL, line uuid NOT NULL,
    quantity numeric(20,4) NOT NULL CHECK(quantity>0), price numeric(20,4) NOT NULL CHECK(price>=0),
    available numeric(20,4) NOT NULL CHECK(available>0), source_price numeric(20,4) NOT NULL,
    receipt_row uuid REFERENCES public.purchasing_receiptline,
    unit text, source_unit text,
    CHECK ((receipt_row IS NULL AND unit IS NULL AND source_unit IS NULL)
        OR (receipt_row IS NOT NULL AND unit IS NOT NULL AND source_unit IS NOT NULL)),
    valid boolean GENERATED ALWAYS AS
        (quantity<=available AND price=source_price AND unit IS NOT DISTINCT FROM source_unit) STORED,
    PRIMARY KEY(revision,position)
);
CREATE UNIQUE INDEX aggregate_item ON d.item(revision,line) WHERE receipt_row IS NULL;
-- A purchase line can have several current receipts. These are provenance
-- links only: no assignment of quantities to an invoice.
CREATE TABLE d.item_source (
    revision uuid NOT NULL, position integer NOT NULL, receipt_row uuid NOT NULL,
    receipt_version uuid NOT NULL REFERENCES d.receipt_version,
    PRIMARY KEY(revision,receipt_row), FOREIGN KEY(revision,position) REFERENCES d.item
);
CREATE TABLE d.event (
    id uuid PRIMARY KEY, invoice uuid NOT NULL REFERENCES d.draft, revision uuid NOT NULL,
    actor integer NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    previous uuid UNIQUE, request_key uuid UNIQUE NOT NULL, payload jsonb NOT NULL,
    status text NOT NULL CHECK(status IN ('DRAFT','SUBMITTED','RETURNED','REVIEWED')),
    reason text NOT NULL, facts jsonb NOT NULL, digest text NOT NULL,
    CHECK((status='RETURNED' AND reason ~ '[^[:space:]]') OR (status<>'RETURNED' AND reason='')),
    UNIQUE(id,invoice), FOREIGN KEY(previous,invoice) REFERENCES d.event(id,invoice),
    FOREIGN KEY(revision,invoice) REFERENCES d.revision(id,invoice)
);
CREATE UNIQUE INDEX one_first_event ON d.event(invoice) WHERE previous IS NULL;
CREATE UNIQUE INDEX one_review ON d.event(invoice) WHERE status='REVIEWED';
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['draft','revision','item','item_source','event'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.%I
                        FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()', tab);
    END LOOP;
END $$;

-- C10-02 is opt-in per existing #158 draft, never an assignment or a
-- replacement for the application permission matrix. Only the fixture
-- operator can install a route. Its version never freezes anyone's rights.
CREATE TABLE d.workflow (
    invoice uuid PRIMARY KEY REFERENCES d.draft,
    manager integer NOT NULL REFERENCES public.auth_user,
    version uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
    start_event uuid NOT NULL REFERENCES d.event,
    UNIQUE(invoice,version)
);
CREATE FUNCTION d.pin_flow() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE t uuid;
BEGIN
    SELECT a.task INTO STRICT t FROM d.draft a JOIN d.receipt_mode r ON r.task=a.task
        WHERE a.id=NEW.invoice;
    PERFORM d.fence(t);
    SELECT id INTO STRICT NEW.start_event FROM d.event e WHERE e.invoice=NEW.invoice
        AND e.status='DRAFT' AND e.previous IS NULL
        AND NOT EXISTS(SELECT FROM d.event n WHERE n.previous=e.id);
    RETURN NEW;
END $$;
CREATE TRIGGER pin_flow BEFORE INSERT ON d.workflow FOR EACH ROW EXECUTE FUNCTION d.pin_flow();

CREATE TABLE d.bundle (
    request_key uuid PRIMARY KEY REFERENCES d.event(request_key),
    invoice uuid NOT NULL,
    version uuid NOT NULL,
    final_event uuid UNIQUE NOT NULL,
    payload jsonb NOT NULL,
    FOREIGN KEY(invoice,version) REFERENCES d.workflow(invoice,version),
    FOREIGN KEY(final_event,invoice) REFERENCES d.event(id,invoice)
);
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.workflow FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON d.bundle FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE FUNCTION d.invoice(t uuid,u integer,inv uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    live jsonb;
    doc d.draft;
    current_event d.event;
    stage text;
    history jsonb;
    eligible boolean;
    unchanged boolean;
    granted text[];
    actions text[] := '{}';
    prepared boolean;
    within_limits boolean;
    route uuid;
BEGIN
    IF d.allowed(t,u,'read') IS NOT TRUE THEN RETURN NULL; END IF;
    SELECT array_agg(a) INTO granted
    FROM unnest(ARRAY['create','original','prepare','send','return','review']) a
    WHERE d.allowed(t,u,a);
    granted := coalesce(granted,'{}');
    SELECT * INTO doc FROM d.draft WHERE id=inv AND task=t;
    IF inv IS NOT NULL AND NOT FOUND THEN RETURN NULL; END IF;
    SELECT version INTO route FROM d.workflow WHERE invoice=inv;
    SELECT * INTO current_event FROM d.event e WHERE e.invoice=inv
        AND NOT EXISTS(SELECT FROM d.event next WHERE next.previous=e.id);
    stage := coalesce(current_event.status,'EMPTY');
    SELECT EXISTS(SELECT FROM d.revision WHERE id=current_event.revision AND preparer=u) INTO prepared;
    IF stage IN ('DRAFT','RETURNED') AND granted && ARRAY['review','return']
       AND NOT (prepared OR granted && ARRAY['prepare','send'])
    THEN RETURN NULL; END IF;

    live := d.facts(t);
    IF EXISTS (SELECT FROM d.receipt_mode WHERE task=t) THEN
        live := live || jsonb_build_object('receipt_rows',d.receipt_rows(live));
        IF live->'receipt_rows'='null'::jsonb THEN
            live := live || jsonb_build_object('eligible',false,'blocker','UNVERIFIED');
        END IF;
    END IF;
    eligible := coalesce((live->>'eligible')::boolean,false)
        AND NOT EXISTS(SELECT FROM public.purchasing_supplierinvoice i
                       WHERE i.supplier_id=doc.supplier AND btrim(i.supplier_reference)=doc.reference);
    unchanged := eligible AND (stage='EMPTY' OR current_event.facts=live);
    -- Both decisions require the unchanged facts above (including R1,
    -- file digests and allocation IDs). A spare unit cannot migrate across rows.
    within_limits := NOT EXISTS(SELECT FROM d.item WHERE revision=current_event.revision AND NOT valid)
        AND NOT EXISTS(
            SELECT FROM d.item i JOIN jsonb_array_elements(live->'rows') l
                ON i.line=(l->>'line')::uuid
            WHERE i.revision=current_event.revision AND i.receipt_row IS NOT NULL
            GROUP BY i.line,l->>'available' HAVING sum(i.quantity)>(l->>'available')::numeric);
    IF stage='EMPTY' THEN
        IF NOT (eligible AND granted @> ARRAY['create','original']) THEN RETURN NULL; END IF;
        actions := ARRAY['create','original'];
    ELSE
        IF 'original'=ANY(granted) THEN
            actions := array_append(actions,'original');
            IF stage IN ('DRAFT','RETURNED') AND eligible AND 'prepare'=ANY(granted) THEN
                actions := array_append(actions,'prepare');
                IF route IS NOT NULL AND 'send'=ANY(granted) THEN
                    actions := array_append(actions,'prepare_send');
                END IF;
            END IF;
            IF stage='DRAFT' AND unchanged AND within_limits AND 'send'=ANY(granted)
            THEN actions := array_append(actions,'send'); END IF;
            IF stage='SUBMITTED' AND unchanged AND within_limits AND NOT prepared AND current_event.actor<>u
               AND 'review'=ANY(granted)
            THEN actions := array_append(actions,'review'); END IF;
        END IF;
        -- Returning the exact submitted version needs no surviving source or file right.
        IF stage='SUBMITTED' AND NOT prepared AND current_event.actor<>u AND 'return'=ANY(granted)
        THEN actions := array_append(actions,'return'); END IF;
    END IF;
    -- On pinned drafts keep only B1's independent return exception without file access.
    IF route IS NOT NULL AND NOT ('original'=ANY(granted))
       AND NOT ('return'=ANY(actions)) THEN RETURN NULL; END IF;
    WITH RECURSIVE chain AS (
        SELECT e.*,1 AS seq FROM d.event e WHERE e.invoice=inv AND e.previous IS NULL
        UNION ALL
        SELECT e.*,c.seq+1 FROM chain c JOIN d.event e ON e.previous=c.id
    )
    SELECT jsonb_agg(jsonb_build_object('id',e.id,'revision',e.revision,'actor',e.actor,
        'created_at',e.created_at,'status',e.status,'reason',e.reason,'facts',e.facts,
        'items',(SELECT jsonb_agg(jsonb_build_object('line',i.line,
            'quantity',trim_scale(i.quantity)::text,'price',trim_scale(i.price)::text,
            'valid',i.valid) || CASE WHEN i.receipt_row IS NULL THEN '{}'::jsonb
                ELSE jsonb_build_object('row',i.receipt_row,'unit',i.unit,'source_unit',i.source_unit) END
            ORDER BY i.position) FROM d.item i WHERE i.revision=e.revision))
        ORDER BY e.seq) INTO history FROM chain e;
    RETURN (CASE WHEN route IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('workflow',route) END)
        || jsonb_build_object('invoice',doc.id,'status',stage,'version',current_event.id,'actions',actions,
        'reference',doc.reference,'digest',doc.digest,'facts',coalesce(live,current_event.facts),'eligible',unchanged,
        'history',coalesce(history,'[]'::jsonb),
        'fingerprint',encode(sha256(convert_to(
            CASE WHEN route IS NULL THEN live::text ELSE jsonb_build_array(route,live)::text END,'UTF8')),'hex'));
END $$;

-- Only action availability and the version of the pinned route leave this
-- projection. No reference, PDF, amounts or saved draft contents.
CREATE FUNCTION d.workflow_preview(t uuid,u integer,inv uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    route d.workflow;
    current_event d.event;
    people jsonb;
BEGIN
    SELECT w.* INTO route FROM d.workflow w JOIN d.draft a ON a.id=w.invoice
        WHERE a.task=t AND w.invoice=inv AND w.manager=u;
    IF NOT FOUND OR NOT (d.allowed(t,u,'read') AND d.allowed(t,u,'original') AND d.allowed(t,u,'review'))
    THEN RETURN NULL; END IF;
    SELECT * INTO STRICT current_event FROM d.event e WHERE e.invoice=inv
        AND NOT EXISTS(SELECT FROM d.event n WHERE n.previous=e.id);
    WITH candidates AS MATERIALIZED (
        SELECT DISTINCT actor FROM d.assignment WHERE task=t AND active
          AND action IN ('prepare','send','review') AND d.allowed(t,actor,'read')
    ), rights AS MATERIALIZED (
        SELECT actor,d.allowed(t,actor,'original') AS original,
            d.allowed(t,actor,'prepare') AS prep,d.allowed(t,actor,'send') AS send,
            d.allowed(t,actor,'review') AS review,
            coalesce(d.invoice(t,actor,inv)->'actions','[]'::jsonb) AS available
        FROM candidates
    )
    SELECT jsonb_agg(jsonb_build_object('id',actor,'original',original,
        'prepare',prep,'send',send,'review',review,'now',available) ORDER BY actor)
        INTO people FROM rights WHERE prep OR send OR review;
    RETURN jsonb_build_object('version',route.version,'status',current_event.status,
        'people',coalesce(people,'[]'::jsonb));
END $$;

CREATE FUNCTION d.invoices(t uuid,u integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_array(id,reference) ORDER BY reference),'[]')
    FROM d.draft WHERE task=t AND d.invoice(t,u,id) IS NOT NULL
$$;

CREATE FUNCTION d.pdf(t uuid,u integer,version uuid,digest text) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH scope AS MATERIALIZED (SELECT d.invoice($1,$2,(SELECT invoice FROM d.event WHERE id=$3)) ctx)
    SELECT doc.body FROM scope JOIN d.draft doc ON doc.id=(ctx->>'invoice')::uuid
    WHERE (ctx->>'version')::uuid=$3 AND ctx->'actions' ? 'original'
      AND doc.digest=$4 AND encode(sha256(doc.body),'hex')=$4
$$;

CREATE FUNCTION d.act(t uuid,u integer,inv uuid,action text,k uuid,expected uuid,fingerprint text,
                      ref text,items jsonb,reason text,body bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb; live jsonb; payload_in jsonb;
    prior d.event;
    current_rev uuid;
    prepared_id uuid;
    result uuid := gen_random_uuid();
    next_status text;
    body_digest text;
    source jsonb;
    entry jsonb;
    candidates jsonb;
    by_row boolean;
    pos integer;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' OR k IS NULL OR action IS NULL
       OR action NOT IN ('create','prepare','send','return','review','prepare_send')
    THEN RAISE invalid_parameter_value; END IF;
    PERFORM d.fence(t);
    IF (inv IS NULL)<>(action='create') THEN RAISE check_violation; END IF;
    ctx := d.invoice(t,u,inv);
    IF action='prepare_send' THEN
        IF ctx IS NULL OR ctx->>'workflow' IS NULL OR NOT d.allowed(t,u,'original')
           OR NOT d.allowed(t,u,'prepare') OR NOT d.allowed(t,u,'send')
        THEN RAISE insufficient_privilege; END IF;
        IF body IS NOT NULL OR ref IS NOT NULL OR reason IS NOT NULL OR expected IS NULL
           OR ctx->>'fingerprint' IS DISTINCT FROM fingerprint
        THEN RAISE check_violation; END IF;
        payload_in := jsonb_build_array(t,u,inv,expected,fingerprint,items,ctx->>'digest',ctx->>'workflow');
        SELECT * INTO prior FROM d.event WHERE request_key=k;
        IF FOUND THEN
            IF prior.id IS DISTINCT FROM (ctx->>'version')::uuid OR prior.actor<>u
               OR prior.invoice<>inv OR prior.status<>'SUBMITTED' OR NOT EXISTS (
                   SELECT FROM d.bundle b WHERE b.request_key=k AND b.final_event=prior.id
                       AND b.invoice=inv AND b.payload=payload_in)
            THEN RAISE unique_violation; END IF;
            RETURN prior.invoice;
        END IF;
        IF (ctx->>'version')::uuid IS DISTINCT FROM expected OR NOT (ctx->'actions' ? 'prepare_send')
        THEN RAISE check_violation; END IF;

        -- Both calls run behind the same authorization and task fences.
        -- Never expose or reuse the intermediate command as the replay key.
        PERFORM d.act(t,u,inv,'prepare',gen_random_uuid(),expected,fingerprint,NULL,items,NULL,NULL);
        SELECT id INTO STRICT prepared_id FROM d.event WHERE invoice=inv AND previous=expected AND status='DRAFT';
        PERFORM d.act(t,u,inv,'send',k,prepared_id,fingerprint,NULL,NULL,NULL,NULL);
        SELECT id INTO STRICT result FROM d.event
            WHERE request_key=k AND invoice=inv AND previous=prepared_id AND status='SUBMITTED';
        INSERT INTO d.bundle(request_key,invoice,version,final_event,payload)
            VALUES(k,inv,(ctx->>'workflow')::uuid,result,payload_in);
        RETURN inv;
    END IF;
    IF ctx IS NULL OR d.allowed(t,u,action) IS NOT TRUE
       OR (action<>'return' AND d.allowed(t,u,'original') IS NOT TRUE)
    THEN RAISE insufficient_privilege; END IF;
    live := ctx->'facts';
    reason := coalesce(reason,'');
    IF action='create' THEN
        -- Same character validation and space trimming as synthetic_invoice_entry.sql.
        IF ref IS NULL OR ref !~ '^[^[:cntrl:]]{1,160}$' OR ref ~ '^\s*$'
           OR body IS NULL OR octet_length(body) NOT BETWEEN 5 AND 5242880
           OR substring(body,1,5)<>'\x255044462d'::bytea
        THEN RAISE invalid_parameter_value; END IF;
        ref := btrim(ref);
        body_digest := encode(sha256(body),'hex');
    ELSE
        IF body IS NOT NULL OR coalesce(ref,'')<>'' THEN RAISE invalid_parameter_value; END IF;
        body_digest := ctx->>'digest';
    END IF;
    payload_in := jsonb_build_array(action,expected,fingerprint,ref,items,reason,body_digest);
    IF action<>'return' AND (ctx->>'fingerprint' IS DISTINCT FROM fingerprint
       OR (live->>'eligible')::boolean IS NOT TRUE) THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM d.event e WHERE e.request_key=k;
    IF FOUND THEN
        IF EXISTS(SELECT FROM d.bundle WHERE request_key=k)
           OR prior.actor<>u OR NOT EXISTS(SELECT FROM d.draft WHERE id=prior.invoice AND task=t)
           OR (inv IS NOT NULL AND prior.invoice<>inv) OR prior.payload<>payload_in
           OR prior.id IS DISTINCT FROM (d.invoice(t,u,prior.invoice)->>'version')::uuid THEN RAISE unique_violation; END IF;
        RETURN prior.invoice;
    END IF;
    IF expected IS DISTINCT FROM (ctx->>'version')::uuid THEN RAISE unique_violation; END IF;
    IF NOT (ctx->'actions' ? action) THEN RAISE check_violation; END IF;
    IF length(reason)>240 OR (action='return' AND reason !~ '[^[:space:]]')
       OR (action<>'return' AND reason<>'') THEN RAISE invalid_parameter_value; END IF;

    IF action='create' THEN
        IF EXISTS(SELECT FROM public.purchasing_supplierinvoice i
                  WHERE i.supplier_id=(live->>'supplier')::uuid AND btrim(i.supplier_reference)=ref)
        THEN RAISE unique_violation; END IF;
        INSERT INTO d.draft(task,supplier,reference,currency,creator,body)
        VALUES(t,(live->>'supplier')::uuid,ref,live->>'currency',u,body) RETURNING id INTO inv;
    END IF;
    IF action IN ('create','prepare') THEN
        by_row := live ? 'receipt_rows';
        candidates := coalesce(live->'receipt_rows',live->'rows');
        IF jsonb_typeof(items) IS DISTINCT FROM 'array' OR jsonb_array_length(items)=0
           OR jsonb_array_length(items)>jsonb_array_length(candidates)
           OR (SELECT count(DISTINCT e->>(CASE WHEN by_row THEN 'row' ELSE 'line' END))
               FROM jsonb_array_elements(items) e)<>jsonb_array_length(items)
        THEN RAISE invalid_parameter_value; END IF;
        current_rev := gen_random_uuid();
        INSERT INTO d.revision(id,invoice,preparer,authority,facts)
        VALUES(current_rev,inv,u,(live->>'authority')::uuid,live);
        FOR pos IN 1..jsonb_array_length(items) LOOP
            entry := items->(pos-1);
            IF by_row THEN
                IF jsonb_typeof(entry->'unit') IS DISTINCT FROM 'string'
                   OR length(entry->>'unit') NOT BETWEEN 1 AND 40 OR entry->>'unit' !~ '[^[:space:]]'
                   OR entry - ARRAY['line','row','quantity','price','unit'] <> '{}'::jsonb
                THEN RAISE invalid_parameter_value; END IF;
            ELSIF entry ?| ARRAY['row','unit'] THEN RAISE invalid_parameter_value;
            END IF;
            SELECT x INTO source FROM jsonb_array_elements(candidates) x
            WHERE x->>'line'=entry->>'line' AND (x->>'available')::numeric>0
              AND (NOT by_row OR x->>'row'=entry->>'row');
            IF NOT FOUND THEN RAISE check_violation; END IF;
            IF NOT coalesce((entry->>'quantity') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
                        AND (entry->>'price') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$',false)
               OR (entry ? 'line' AND entry->>'line' IS DISTINCT FROM source->>'line')
            THEN RAISE invalid_parameter_value; END IF;
            INSERT INTO d.item(revision,position,line,quantity,price,available,source_price,receipt_row,unit,source_unit)
            VALUES(current_rev,pos,(source->>'line')::uuid,(entry->>'quantity')::numeric,
                   (entry->>'price')::numeric,(source->>'available')::numeric,(source->>'price')::numeric,
                   (source->>'row')::uuid,entry->>'unit',CASE WHEN by_row THEN source->>'unit' END);
            INSERT INTO d.item_source(revision,position,receipt_row,receipt_version)
            SELECT current_rev,pos,(r->>'row')::uuid,(r->>'version')::uuid
            FROM jsonb_array_elements(source->'receipts') r WHERE (r->>'accepted')::numeric>0;
            IF NOT FOUND THEN RAISE check_violation; END IF;
        END LOOP;
        next_status := 'DRAFT';
    ELSE
        IF items IS NOT NULL AND items NOT IN ('null'::jsonb,'[]'::jsonb) THEN RAISE invalid_parameter_value; END IF;
        SELECT e.revision,e.facts INTO STRICT current_rev,live FROM d.event e WHERE e.id=expected AND e.invoice=inv;
        next_status := CASE action WHEN 'send' THEN 'SUBMITTED' WHEN 'return' THEN 'RETURNED' ELSE 'REVIEWED' END;
    END IF;
    INSERT INTO d.event(id,invoice,previous,revision,actor,status,request_key,payload,reason,facts,digest)
    VALUES(result,inv,expected,current_rev,u,next_status,k,payload_in,reason,live,body_digest);
    RETURN inv;
END $$;

-- A B1 file link must belong to the version visible to this actor.
CREATE FUNCTION d.proof(t uuid,u integer,event_id uuid,version uuid,digest text) RETURNS bytea
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ctx jsonb := d.invoice(t,u,(SELECT invoice FROM d.event WHERE id=event_id)); evidence jsonb;
BEGIN
    IF ctx IS NULL OR NOT (ctx->'actions' ? 'original')
       OR coalesce((ctx->>'version')::uuid,t) IS DISTINCT FROM event_id
    THEN RETURN NULL; END IF;
    evidence := CASE WHEN ctx->>'version' IS NULL OR ctx->'actions' ? 'prepare'
                     THEN ctx->'facts' ELSE ctx#>'{history,-1,facts}' END;
    IF (evidence->>'permit_id'=version::text AND evidence->>'permit_digest'=digest)
        OR (evidence->>'record'=version::text AND evidence->>'order_digest'=digest)
        OR EXISTS(SELECT FROM jsonb_array_elements(evidence->'receipts') x(r)
                  WHERE r->>'version'=version::text AND r->>'digest'=digest)
    THEN RETURN d.asset(t,version,digest); END IF;
    RETURN NULL;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA d FROM PUBLIC,d_web;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA d FROM PUBLIC,d_web;
GRANT EXECUTE ON FUNCTION d.ready,d.tasks,d.source,d.source_pdf,d.record,
    d.invoices,d.invoice,d.pdf,d.proof,d.act,d.workflow_preview TO d_web;
RESET ROLE;

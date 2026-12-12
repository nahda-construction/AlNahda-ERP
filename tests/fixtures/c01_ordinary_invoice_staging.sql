-- C01 isolated commissioning only. Install in the same setup transaction
-- as the single signed scope, after the immutable source has been built.
DO $$
BEGIN
    IF current_database() !~ '^erp_(service_receipt|ml|dg|gr)_[0-9a-f]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR NOT EXISTS (SELECT FROM public.purchasing_receiptline)
       OR NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ci_web' AND rolcanlogin AND NOT rolinherit
                      AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls)
       OR has_schema_privilege('ci_web','public','CREATE')
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE ci_owner NOLOGIN;
CREATE ROLE ci_reader NOLOGIN;
CREATE ROLE ci_writer NOLOGIN;
CREATE ROLE ci_guard NOLOGIN;
CREATE SCHEMA ci AUTHORIZATION ci_owner;
REVOKE ALL ON SCHEMA ci FROM PUBLIC;
GRANT USAGE ON SCHEMA ci TO ci_reader,ci_writer,ci_guard,ci_web;

-- An assignment never applies to a different project, party, source set,
-- original or invoice. The only possible parent is the fixed singleton.
CREATE TABLE ci.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    CHECK(jsonb_typeof(binding)='object' AND binding ?& ARRAY[
        'database','oid','role','nonce','profile','project','invoice','number','original','digest','lines','facts'])
);
CREATE DOMAIN ci.permission AS text CHECK(VALUE IN ('read','original','prepare','review'));
CREATE TABLE ci.assignment (
    scope boolean NOT NULL DEFAULT true REFERENCES ci.anchor,
    actor integer NOT NULL REFERENCES public.auth_user,
    action ci.permission NOT NULL, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(actor,action)
);
CREATE TABLE ci.cohort (
    scope boolean NOT NULL DEFAULT true REFERENCES ci.anchor,
    id uuid NOT NULL, action ci.permission NOT NULL, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(id,action)
);
CREATE TABLE ci.member (
    scope boolean NOT NULL DEFAULT true REFERENCES ci.anchor,
    actor integer NOT NULL REFERENCES public.auth_user,
    cohort uuid NOT NULL, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(actor,cohort)
);
CREATE TABLE ci.withdrawal (
    scope boolean PRIMARY KEY DEFAULT true REFERENCES ci.anchor,
    happened timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE ci.draft (
    id uuid PRIMARY KEY, project uuid NOT NULL REFERENCES public.projects_project,
    supplier uuid NOT NULL REFERENCES public.projects_party,
    supplier_reference varchar(160) NOT NULL CHECK(supplier_reference ~ '[^[:space:]]'),
    currency varchar(3) NOT NULL CHECK(currency ~ '^[A-Z]{3}$'),
    preparer integer NOT NULL REFERENCES public.auth_user,
    original uuid NOT NULL, digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'),
    UNIQUE(supplier,supplier_reference)
);
CREATE TABLE ci.revision (
    id uuid PRIMARY KEY, invoice uuid NOT NULL REFERENCES ci.draft,
    evidence jsonb NOT NULL, note varchar(160) NOT NULL, UNIQUE(id,invoice)
);
CREATE TABLE ci.item (
    revision uuid NOT NULL REFERENCES ci.revision, position integer NOT NULL CHECK(position IN (1,2)),
    line uuid NOT NULL REFERENCES public.purchasing_purchaseline,
    original_qty numeric(20,4) NOT NULL, original_price numeric(20,4) NOT NULL,
    available numeric(20,4) NOT NULL, source_price numeric(20,4) NOT NULL,
    quantity numeric(20,4) NOT NULL CHECK(quantity>0), price numeric(20,4) NOT NULL CHECK(price>=0),
    qty_diff numeric(20,4) GENERATED ALWAYS AS (quantity-original_qty) STORED,
    price_diff numeric(20,4) GENERATED ALWAYS AS (price-original_price) STORED,
    valid boolean GENERATED ALWAYS AS (quantity=original_qty AND price=original_price
                                        AND quantity<=available AND price=source_price) STORED,
    PRIMARY KEY(revision,position), UNIQUE(revision,line)
);
CREATE TABLE ci.event (
    id uuid PRIMARY KEY, invoice uuid NOT NULL REFERENCES ci.draft, previous uuid UNIQUE,
    actor integer NOT NULL REFERENCES public.auth_user, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK(status IN ('DRAFT','SUBMITTED','RETURNED','REVIEWED')),
    revision uuid NOT NULL, request_key uuid UNIQUE NOT NULL, payload jsonb NOT NULL,
    reason text NOT NULL, eligible boolean NOT NULL,
    UNIQUE(id,invoice), FOREIGN KEY(previous,invoice) REFERENCES ci.event(id,invoice),
    FOREIGN KEY(revision,invoice) REFERENCES ci.revision(id,invoice),
    CHECK((status='RETURNED' AND reason ~ '[^[:space:]]') OR (status<>'RETURNED' AND reason=''))
);
CREATE UNIQUE INDEX one_root ON ci.event(invoice) WHERE previous IS NULL;
CREATE UNIQUE INDEX one_review ON ci.event(invoice) WHERE status='REVIEWED';
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['anchor','withdrawal','draft','revision','item','event'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON ci.%I
                        FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source()', t);
    END LOOP;
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='ci' LOOP
        EXECUTE format('ALTER TABLE ci.%I OWNER TO ci_owner', t);
    END LOOP;
END $$;
ALTER DOMAIN ci.permission OWNER TO ci_owner;
REVOKE ALL ON ALL TABLES IN SCHEMA ci FROM PUBLIC;
GRANT SELECT ON ci.anchor,ci.assignment,ci.member,ci.cohort,ci.withdrawal,ci.draft,ci.event,
    ci.revision,ci.item TO ci_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO ci_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO ci_reader;
GRANT SELECT(id,name) ON public.auth_group TO ci_reader;
GRANT SELECT(user_id,project_id,active,role) ON public.access_control_projectaccess TO ci_reader;
GRANT SELECT(id,status) ON public.projects_project TO ci_reader;
GRANT SELECT(supplier_id,supplier_reference) ON public.purchasing_supplierinvoice TO ci_reader;
GRANT INSERT,SELECT ON ci.draft,ci.revision,ci.item,ci.event TO ci_writer;
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization() TO ci_guard;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor TO ci_guard;
GRANT SELECT(id),UPDATE(id) ON public.projects_project TO ci_guard;
GRANT SELECT,UPDATE(singleton) ON ci.anchor TO ci_guard;
GRANT SELECT(id),UPDATE(id) ON ci.draft TO ci_guard;

-- Services. #88 has two recorder witnesses. The independent #121 fixture
-- has neither, and cannot be presented as a pair of recorder approvals.
GRANT SELECT(id,project_id,supplier_id,identity,document_reference,route,currency)
    ON public.purchasing_purchaseevidence TO ci_reader;
GRANT SELECT(id,purchase_id,number,item_code,kind,work_node_id,quantity,unit,unit_price)
    ON public.purchasing_purchaseline TO ci_reader;
GRANT SELECT(id,purchase_id,document_reference) ON public.purchasing_receiptevidence TO ci_reader;
GRANT SELECT(id,purchase_line_id,receipt_id,received,accepted,rejected,unit,coverage_reference,service_effect_id)
    ON public.purchasing_receiptline TO ci_reader;
GRANT SELECT(id,quantity,receipt_line_id) ON public.purchasing_matchallocation TO ci_reader;
GRANT SELECT(id,active,identity_kind) ON public.projects_party TO ci_reader;
GRANT SELECT(id,project_id,status,node_type,parent_id) ON public.projects_worknode TO ci_reader;
GRANT SELECT(id,project_id,company_id,supplier_id,work_node_id,recorder_id,version,item_code,unit)
    ON public.purchasing_syntheticdirectpurchaseentitlement TO ci_reader;
GRANT SELECT(id,entitlement_id,purchase_line_id,recorded_by_id,request_digest)
    ON public.purchasing_syntheticdirectpurchaserecord TO ci_reader;
GRANT SELECT(id,project_id,purchase_line_id,recorder_id,version)
    ON public.purchasing_syntheticserviceacceptanceentitlement TO ci_reader;
GRANT SELECT(id,entitlement_id,receipt_line_id,recorded_by_id,request_digest)
    ON public.purchasing_syntheticserviceacceptancerecord TO ci_reader;

CREATE FUNCTION ci.service(s jsonb) RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
WITH scoped AS (
    SELECT n,p.supplier_id,p.currency,p.id AS purchase,p.document_reference AS buy_ref,
           l.id AS line,l.item_code,l.work_node_id,l.unit,l.unit_price,l.quantity,
           d.id AS receipt,d.document_reference,r.id AS row_id,r.coverage_reference,
           r.received,r.accepted,r.rejected,pin->>'digest' AS digest,
           used.qty,used.allocations,
           CASE WHEN s->>'profile'='multi' THEN jsonb_build_object('fixture','121')
                ELSE jsonb_build_object('permit',pe.id,'purchase_record',pr.id,'purchase_digest',pr.request_digest,
                     'acceptance',ae.id,'witness',ar.id,'acceptance_digest',ar.request_digest)
           END AS authority
    FROM jsonb_array_elements(s#>'{pins,rows}') WITH ORDINALITY AS pins(pin,n)
    JOIN public.purchasing_purchaseevidence p ON p.id=(pin->>'purchase')::uuid
    JOIN public.projects_party v ON v.id=p.supplier_id AND v.active AND v.identity_kind='EXTERNAL'
    JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id AND l.id=(pin->>'line')::uuid
    JOIN public.projects_worknode w ON w.id=l.work_node_id AND w.project_id=p.project_id
    JOIN public.purchasing_receiptevidence d ON d.purchase_id=p.id AND d.id=(pin->>'receipt')::uuid
    JOIN public.purchasing_receiptline r ON r.receipt_id=d.id AND r.purchase_line_id=l.id AND r.id=(pin->>'row')::uuid
    CROSS JOIN LATERAL (
        SELECT coalesce(sum(a.quantity),0) AS qty,
          coalesce(jsonb_agg(jsonb_build_array(a.id,trim_scale(a.quantity)::text) ORDER BY a.id),'[]') AS allocations
        FROM public.purchasing_matchallocation a WHERE a.receipt_line_id=r.id
    ) used
    LEFT JOIN public.purchasing_syntheticdirectpurchaserecord pr ON pr.purchase_line_id=l.id
    LEFT JOIN public.purchasing_syntheticdirectpurchaseentitlement pe ON pe.id=pr.entitlement_id
    LEFT JOIN public.purchasing_syntheticserviceacceptancerecord ar ON ar.receipt_line_id=r.id
    LEFT JOIN public.purchasing_syntheticserviceacceptanceentitlement ae ON ae.id=ar.entitlement_id
    WHERE p.project_id=(s->>'project')::uuid AND p.supplier_id=(pin->>'supplier')::uuid
      AND p.route='DIRECT' AND p.currency='EGP' AND l.kind='SERVICE' AND l.number=1
      AND w.id=(pin->>'node')::uuid AND w.status='ACTIVE' AND w.node_type='ITEM'
      AND l.unit=r.unit AND l.unit='EA' AND l.quantity=100 AND r.service_effect_id IS NULL
      AND (r.received,r.accepted,r.rejected)=(50,40,10) AND used.qty<=r.accepted
      AND r.coverage_reference='SYN-SVC-ACCEPT:'||d.id::text AND pin->>'digest' ~ '^[a-f0-9]{64}$'
      AND NOT EXISTS (SELECT FROM public.purchasing_receiptline x WHERE x.purchase_line_id=l.id AND x.id<>r.id)
      AND ((s->>'profile'='service' AND pe.id=(s#>>'{pins,permit}')::bigint
        AND pr.id=(s#>>'{pins,purchase_record}')::bigint AND ae.id=(s#>>'{pins,acceptance}')::bigint
        AND ar.id=(s#>>'{pins,witness}')::bigint AND pe.version='SYN-DIRECT-PROOF/v1'
        AND ae.version='SYN-SERVICE-ACCEPT/v1' AND pe.project_id=p.project_id AND ae.project_id=p.project_id
        AND pe.supplier_id=v.id AND pe.work_node_id=w.id AND pe.recorder_id=pr.recorded_by_id
        AND pe.unit=l.unit AND pe.item_code=l.item_code AND ae.purchase_line_id=l.id
        AND ae.recorder_id=ar.recorded_by_id AND l.unit_price=12.5 AND l.item_code='SYN-SERVICE'
        AND p.document_reference='SYN-CHAIN-PURCHASE' AND d.document_reference='SYN-RECEIPT-READINESS'
        AND EXISTS (SELECT FROM public.projects_party c WHERE c.id=pe.company_id AND c.active AND c.identity_kind='COMPANY')
        AND NOT EXISTS (SELECT FROM public.projects_worknode c WHERE c.parent_id=w.id))
      OR (s->>'profile'='multi' AND pr.id IS NULL AND ar.id IS NULL
        AND (p.identity,p.document_reference,d.document_reference,l.item_code,l.unit_price)=
            (CASE n WHEN 1 THEN 'SYN-A' ELSE 'SYN-B' END, CASE n WHEN 1 THEN 'BUY-A' ELSE 'BUY-B' END,
             CASE n WHEN 1 THEN 'REC-A' ELSE 'REC-B' END, CASE n WHEN 1 THEN 'Service A' ELSE 'Service B' END,
             CASE n WHEN 1 THEN 15 ELSE 10 END)))
)
SELECT jsonb_build_object('supplier',min(supplier_id::text),'currency',min(currency),'rows',
    jsonb_agg(jsonb_build_object('line',line,'purchase',purchase,'purchase_ref',buy_ref,'authority',authority,
        'source_kind','SERVICE','node',work_node_id,'code',item_code,'unit',unit,'price',trim_scale(unit_price)::text,
        'ordered',trim_scale(quantity)::text,'accepted',trim_scale(accepted)::text,
        'available',trim_scale(least(quantity,accepted)-qty)::text,
        'receipts',jsonb_build_array(jsonb_build_object('receipt',receipt,'row',row_id,'digest',digest,
            'coverage',coverage_reference,'received',trim_scale(received)::text,'rejected',trim_scale(rejected)::text,
            'accepted',trim_scale(accepted)::text,'used',trim_scale(qty)::text,'allocations',allocations,
            'reference',document_reference,'version',1))) ORDER BY n))
FROM scoped
HAVING count(*)=CASE s->>'profile' WHEN 'service' THEN 1 WHEN 'multi' THEN 2 END
   AND count(*)=jsonb_array_length(s#>'{pins,rows}') AND count(DISTINCT supplier_id)=1
   AND count(DISTINCT purchase)=count(*) AND count(DISTINCT receipt)=count(*)
$$;
REVOKE ALL ON FUNCTION ci.service(jsonb) FROM PUBLIC;
ALTER FUNCTION ci.service(jsonb) OWNER TO ci_reader;

-- Only the selected source profile exists. Never invoke the upstream lab routines
-- or borrow their web roles. The new reader sees evidence, not upstream assignments.
DO $$
BEGIN
    IF current_database() ~ '^erp_gr_[0-9a-f]{12}$' THEN
        GRANT USAGE ON SCHEMA fo,gr,ti TO ci_reader;
        GRANT SELECT(id,version,action,actor) ON fo.decision TO ci_reader;
        GRANT SELECT(id,previous,fingerprint,q1,q2) ON fo.submission TO ci_reader;
        GRANT SELECT(version,receipt,digest) ON fo.inspection TO ci_reader;
        GRANT SELECT(approval,receipt,digest) ON ti.inspection TO ci_reader;
        GRANT SELECT(purchase,approval,manager) ON gr.route TO ci_reader;
        GRANT SELECT(receipt,version) ON gr.effective TO ci_reader;
        GRANT SELECT(receipt,version,parent,digest,body,manifest) ON gr.revision TO ci_reader;
    ELSIF current_database() ~ '^erp_dg_[0-9a-f]{12}$' THEN
        GRANT USAGE ON SCHEMA dg TO ci_reader;
        GRANT SELECT(body) ON dg.permit TO ci_reader;
        GRANT SELECT(id,kind,version,digest,body,manifest) ON dg.document TO ci_reader;
    ELSE
        RETURN;
    END IF;
    GRANT SELECT(id,project_id,supplier_id,document_reference,currency,route) ON public.purchasing_purchaseevidence TO ci_reader;
    GRANT SELECT(id,purchase_id,number,unit,item_code,work_node_id,kind,unit_price,quantity)
        ON public.purchasing_purchaseline TO ci_reader;
    GRANT SELECT(id,purchase_id,document_reference) ON public.purchasing_receiptevidence TO ci_reader;
    GRANT SELECT(id,purchase_line_id,receipt_id,unit,coverage_reference,received,accepted,rejected,service_effect_id)
        ON public.purchasing_receiptline TO ci_reader;
    GRANT SELECT(id,receipt_line_id,decision_id,quantity) ON public.purchasing_matchallocation TO ci_reader;
    GRANT SELECT(invoice_line_id,reason) ON public.purchasing_matchdecision TO ci_reader;
    GRANT SELECT(id,project_id,status,unit) ON public.projects_worknode TO ci_reader;
    GRANT SELECT(id,identity_kind,active) ON public.projects_party TO ci_reader;
    GRANT SELECT(id,code,base_unit,active) ON public.inventory_material TO ci_reader;
END $$;

CREATE FUNCTION ci.goods(s jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    pin jsonb := s->'pins';
    po uuid := (pin->>'purchase')::uuid;
    is_formal boolean := s->>'profile'='formal';
    authority jsonb;
    answer jsonb;
BEGIN
    IF is_formal AND current_database() ~ '^erp_gr_[0-9a-f]{12}$' THEN
        SELECT jsonb_build_object('approval',d.id,'submission',v.id,'fingerprint',v.fingerprint)
          INTO authority
        FROM fo.submission v JOIN fo.decision d ON d.version=v.id AND d.action='approve'
        JOIN gr.route g ON g.approval=d.id::text AND g.manager=d.actor AND g.purchase=po
        JOIN fo.inspection a ON a.version=v.id AND a.receipt=(pin->>'receipt')::uuid
        JOIN ti.inspection b ON b.approval=d.id AND b.receipt=(pin->>'second')::uuid
        WHERE d.id=(pin->>'approval')::uuid AND v.id=(pin->>'submission')::uuid
          AND v.fingerprint=pin->>'fingerprint' AND v.q1=100 AND v.q2=20
          AND NOT EXISTS(SELECT FROM fo.submission z WHERE z.previous=v.id)
          AND a.receipt<>b.receipt AND a.digest=pin->>'receipt_digest' AND b.digest=pin->>'second_digest'
          AND (SELECT count(*) FROM gr.effective e JOIN gr.revision r USING(receipt,version)
               WHERE e.version=1 AND r.parent IS NULL AND encode(sha256(r.body),'hex')=r.digest
                 AND ((e.receipt=a.receipt AND r.digest=a.digest) OR (e.receipt=b.receipt AND r.digest=b.digest))
                 AND r.manifest=(SELECT jsonb_object_agg(x.id::text,jsonb_build_array(
                         po,x.purchase_line_id,x.receipt_id,x.id,x.coverage_reference))
                     FROM public.purchasing_receiptline x WHERE x.receipt_id=e.receipt))=2;
    ELSIF s->>'profile'='direct' AND current_database() ~ '^erp_dg_[0-9a-f]{12}$' THEN
        SELECT jsonb_build_object('permit_ref',pin->'permit_ref','permit_digest',pin->'permit_digest',
                                  'purchase_digest',pin->'purchase_digest','channel_reason',pin->'reason')
          INTO authority
        FROM dg.permit t
        WHERE encode(sha256(t.body),'hex')=pin->>'permit_digest'
          AND convert_from(t.body,'UTF8')::jsonb=jsonb_build_object(
              'permit_ref',pin->'permit_ref','project',s->'project','supplier',pin->'supplier',
              'purchase',po,'purchase_ref',pin->'purchase_ref','purchase_digest',pin->'purchase_digest',
              'lines',pin->'lines','currency','EGP','route','DIRECT')
          AND pin->>'permit_ref'<>pin->>'reason' AND pin->>'reason' ~ '[^[:space:]]'
          AND (SELECT count(*) FROM dg.document d WHERE d.version=1
               AND d.id=(pin->>d.kind)::uuid AND d.digest=pin->>(d.kind||'_digest')
               AND d.manifest->>'reference'=pin->>(d.kind||'_ref')
               AND d.manifest->>'channel_reason'=pin->>'reason'
               AND d.manifest->>'permit_digest'=pin->>'permit_digest'
               AND d.manifest->>'permit_ref'=pin->>'permit_ref'
               AND d.manifest->>'purchase'=po::text AND d.manifest->>'project'=s->>'project'
               AND d.manifest->>'supplier'=pin->>'supplier'
               AND encode(sha256(d.body),'hex')=d.digest)=2;
    END IF;
    IF authority IS NULL THEN RETURN NULL; END IF;

    -- Establish the entire receipt set and every allocation before testing each
    -- row against the commissioned order, material, coverage and file identity.
    WITH raw AS MATERIALIZED (
        SELECT p.supplier_id,p.currency,p.document_reference,l.id AS line,l.item_code,l.unit,l.work_node_id,
               l.quantity,l.unit_price,l.number,l.kind,x.id AS row_id,x.receipt_id,x.coverage_reference,
               x.received,x.accepted,x.rejected,x.unit AS received_unit,x.service_effect_id,
               r.document_reference AS receipt_ref,r.purchase_id AS parent,
               pin->'lines'->(l.number-1) AS item, x.receipt_id=(pin->>'receipt')::uuid AS first_doc,
               u.used,u.allocations,u.matched
        FROM public.purchasing_purchaseevidence p
        JOIN public.projects_party vendor ON vendor.id=p.supplier_id AND vendor.identity_kind='EXTERNAL' AND vendor.active
        JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id
        LEFT JOIN public.purchasing_receiptline x ON x.purchase_line_id=l.id
        LEFT JOIN public.purchasing_receiptevidence r ON r.id=x.receipt_id
        CROSS JOIN LATERAL (
            SELECT coalesce(sum(a.quantity),0) AS used,
                   coalesce(bool_and(a.quantity>0 AND d.reason IS NOT DISTINCT FROM 'MATCHED'),true) AS matched,
                   coalesce(jsonb_agg(jsonb_build_object('id',a.id,'decision',a.decision_id,
                       'quantity',trim_scale(a.quantity)::text) ORDER BY a.id),'[]'::jsonb) AS allocations
            FROM public.purchasing_matchallocation a
            LEFT JOIN public.purchasing_matchdecision d ON d.invoice_line_id=a.decision_id
            WHERE a.receipt_line_id=x.id
        ) u
        WHERE p.id=po AND p.route=upper(s->>'profile') AND p.project_id=(s->>'project')::uuid
          AND p.supplier_id=(pin->>'supplier')::uuid AND p.document_reference=pin->>'purchase_ref' AND p.currency='EGP'
    ), checked AS (
        SELECT a.* FROM raw a
        JOIN public.projects_worknode w ON w.id=a.work_node_id AND w.status='ACTIVE'
          AND w.unit=a.unit AND w.project_id=(s->>'project')::uuid
        JOIN public.inventory_material m ON m.id=(a.item->>'material')::uuid AND m.active
          AND m.code=a.item_code AND m.base_unit=a.unit
        WHERE a.number IN (1,2) AND a.kind='GOODS' AND a.service_effect_id IS NULL
          AND a.parent=po AND a.received_unit=a.unit AND a.matched AND a.used<=a.accepted
          AND a.line=(a.item->>'line')::uuid AND a.work_node_id=(a.item->>'node')::uuid
          AND a.unit=a.item->>'unit' AND a.item_code=a.item->>'code' AND a.unit_price=(a.item->>'price')::numeric
          AND a.quantity=CASE WHEN is_formal THEN CASE a.number WHEN 1 THEN 100 ELSE 20 END
                              ELSE (a.item->>'quantity')::numeric END
          AND a.coverage_reference='COV-'||a.row_id::text
          AND ((a.first_doc AND a.row_id=(a.item->>'row')::uuid)
            OR (is_formal AND a.number=1 AND a.receipt_id=(pin->>'second')::uuid
                AND a.row_id=(pin->>'second_row')::uuid))
    ), lines AS (
        SELECT supplier_id,currency,document_reference,number,jsonb_build_object(
            'line',line,'code',item_code,'unit',unit,'price',trim_scale(unit_price)::text,
            'node',work_node_id,'material',item->'material','ordered',trim_scale(quantity)::text,
            'accepted',trim_scale(sum(accepted))::text,'available',trim_scale(least(
                quantity-sum(used),sum(accepted-used)))::text,
            'receipts',jsonb_agg(jsonb_build_object('receipt',receipt_id,'row',row_id,
                'reference',receipt_ref,'coverage',coverage_reference,'version',1,
                'digest',CASE WHEN first_doc THEN pin->'receipt_digest' ELSE pin->'second_digest' END,
                'accepted',trim_scale(accepted)::text,'used',trim_scale(used)::text,
                'allocations',allocations) ORDER BY first_doc DESC)) AS entry
        FROM checked
        GROUP BY supplier_id,currency,document_reference,number,line,item_code,unit,unit_price,work_node_id,item,quantity
        HAVING count(*)=CASE WHEN is_formal AND number=1 THEN 2 ELSE 1 END
           AND sum(received)<=quantity AND sum(used)=CASE WHEN is_formal AND number=1 THEN 45 ELSE 0 END
    )
    SELECT authority || jsonb_build_object('purchase',po,'purchase_ref',document_reference,
        'supplier',supplier_id,'currency',currency,'rows',jsonb_agg(entry ORDER BY number))
      INTO answer FROM lines
    GROUP BY supplier_id,currency,document_reference
    HAVING count(*)=2 AND (SELECT count(*) FROM raw)=CASE WHEN is_formal THEN 3 ELSE 2 END
       AND (SELECT count(*) FROM public.purchasing_receiptevidence WHERE purchase_id=po)=CASE WHEN is_formal THEN 2 ELSE 1 END
       AND (SELECT count(*) FROM public.purchasing_receiptline x JOIN public.purchasing_receiptevidence r
            ON r.id=x.receipt_id WHERE r.purchase_id=po)=(SELECT count(*) FROM raw);
    RETURN answer;
END $$;
REVOKE ALL ON FUNCTION ci.goods(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ci.goods(jsonb) TO ci_reader;


ALTER FUNCTION ci.goods OWNER TO ci_reader;
CREATE FUNCTION ci.facts(s jsonb) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT CASE WHEN s->>'profile' IN ('service','multi') THEN ci.service(s) ELSE ci.goods(s) END
$$;
ALTER FUNCTION ci.facts OWNER TO ci_reader;


CREATE FUNCTION ci.ready(s jsonb) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM ci.anchor a JOIN pg_database d ON d.datname=current_database()
        JOIN pg_roles r ON r.rolname=session_user
        WHERE a.binding=s AND a.expires>clock_timestamp()
          AND session_user='ci_web' AND s->>'role'=session_user AND d.datdba<>r.oid
          AND NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolbypassrls
          AND (s->>'nonce')::uuid IS NOT NULL AND (s->>'invoice')::uuid IS NOT NULL
          AND (s->>'original')::uuid IS NOT NULL AND s->>'digest' ~ '^[a-f0-9]{64}$'
          AND s->>'number' ~ '[^[:space:]]' AND length(s->>'number')<=160
          AND s->>'profile' IN ('service','multi','formal','direct')
          AND jsonb_array_length(s->'lines')=CASE WHEN s->>'profile'='service' THEN 1 ELSE 2 END
          AND jsonb_array_length(s#>'{facts,rows}')=jsonb_array_length(s->'lines')
          AND d.datname=s->>'database' AND d.oid=(s->>'oid')::oid
          AND d.datname ~ ('^erp_' || CASE s->>'profile' WHEN 'service' THEN 'service_receipt'
            WHEN 'multi' THEN 'ml' WHEN 'formal' THEN 'gr' WHEN 'direct' THEN 'dg' END || '_[0-9a-f]{12}$')
          AND current_setting('server_version_num')::int/10000=18
          AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432)
$$;
ALTER FUNCTION ci.ready OWNER TO ci_reader;

-- Lock-only privileges are isolated from both the read and append roles.
-- Synthetic pins serialize all their changes under this same ordered fence.
-- No UPDATE privilege on source tables, including for row locking.
CREATE FUNCTION ci.fence() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s jsonb; source_id uuid;
BEGIN
    PERFORM public.erp_lock_authorization();
    SELECT binding INTO STRICT s FROM ci.anchor;
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    FOR source_id IN
        SELECT DISTINCT id FROM jsonb_array_elements(s#>'{facts,rows}') AS x(item)
        CROSS JOIN LATERAL jsonb_array_elements(item->'receipts') AS y(receipt)
        CROSS JOIN LATERAL (VALUES ((item->>'line')::uuid),((receipt->>'receipt')::uuid),
                                   ((receipt->>'row')::uuid)) AS z(id)
        ORDER BY id
    LOOP
        PERFORM pg_advisory_xact_lock(hashtextextended(source_id::text, 0));
    END LOOP;
    PERFORM singleton FROM ci.anchor FOR UPDATE;
    PERFORM id FROM ci.draft WHERE id=(s->>'invoice')::uuid FOR UPDATE;
END $$;
ALTER FUNCTION ci.fence OWNER TO ci_guard;

-- Setup-only pin invalidation. There is no update or reversal routine.
CREATE FUNCTION ci.invalidate() RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM ci.fence();
    INSERT INTO ci.withdrawal DEFAULT VALUES;
END $$;
ALTER FUNCTION ci.invalidate OWNER TO ci_owner;

-- Serialize assignment setup/withdrawal too. No web role can run this path.
CREATE FUNCTION ci.assignment_change() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM ci.fence();
    RETURN NULL;
END $$;
ALTER FUNCTION ci.assignment_change OWNER TO ci_owner;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['assignment','cohort','member'] LOOP
        EXECUTE format('CREATE TRIGGER fence BEFORE INSERT OR UPDATE OR DELETE ON ci.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION ci.assignment_change()', t);
    END LOOP;
END $$;

CREATE FUNCTION ci.read_scope(s jsonb, actor integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    doc uuid;
    project_role text;
    permissions text[];
    creator integer;
    task text;
    current_event ci.event;
    history jsonb;
    eligible boolean;
BEGIN
    IF NOT ci.ready(s) THEN RETURN NULL; END IF;
    doc := (s->>'invoice')::uuid;
    SELECT CASE WHEN bool_or(a.role='MANAGER') THEN 'MANAGER' ELSE min(a.role) END INTO project_role
    FROM public.auth_user u JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.active
    JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
    WHERE u.id=$2 AND u.is_active AND p.id=(s->>'project')::uuid;
    IF project_role IS NULL THEN RETURN NULL; END IF;
    SELECT array_agg(action) INTO permissions FROM (
        SELECT a.action FROM ci.assignment a WHERE a.actor=$2 AND a.active
        UNION
        SELECT c.action FROM ci.cohort c JOIN ci.member m ON m.cohort=c.id
        WHERE m.actor=$2 AND m.active AND c.active
    ) AS effective;
    IF NOT coalesce(permissions @> ARRAY['read','original'],false) THEN RETURN NULL; END IF;
    SELECT d.preparer INTO creator FROM ci.draft d WHERE d.id=doc;
    SELECT * INTO current_event FROM ci.event e WHERE e.invoice=doc
        AND NOT EXISTS (SELECT FROM ci.event n WHERE n.previous=e.id);
    IF project_role='MANAGER' THEN
        IF NOT ('review'=ANY(permissions)) OR creator IS NULL OR creator=$2
           OR coalesce(current_event.status,'EMPTY') NOT IN ('SUBMITTED','REVIEWED')
        THEN RETURN NULL; END IF;
        task := 'review';
    ELSIF 'prepare'=ANY(permissions) AND (creator IS NULL OR creator=$2) THEN
        task := 'prepare';
    ELSE
        task := 'read';
    END IF;
    eligible := NOT EXISTS(SELECT FROM ci.withdrawal)
        AND NOT EXISTS (SELECT FROM public.purchasing_supplierinvoice i
                         WHERE i.supplier_id=(s#>>'{facts,supplier}')::uuid
                           AND i.supplier_reference=s->>'number')
        AND coalesce(ci.facts(s)=s->'facts',false);
    IF NOT eligible AND creator IS NULL THEN RETURN NULL; END IF;

    WITH RECURSIVE chain AS (
        SELECT e.*,1 AS seq FROM ci.event e WHERE e.invoice=doc AND e.previous IS NULL
        UNION ALL
        SELECT n.*,c.seq+1 FROM chain c JOIN ci.event n ON n.previous=c.id
    )
    SELECT jsonb_agg(jsonb_build_object(
        'id',e.id,'status',e.status,'actor',e.actor,'reason',e.reason,'revision',e.revision,
        'created_at',e.created_at,'note',(SELECT v.note FROM ci.revision v WHERE v.id=e.revision),
            'items',(
            SELECT jsonb_agg(jsonb_build_object(
                'quantity',trim_scale(i.quantity)::text,'price',trim_scale(i.price)::text,
                'qty_diff',trim_scale(i.qty_diff)::text,'price_diff',trim_scale(i.price_diff)::text,
                'valid',i.valid) ORDER BY i.position)
            FROM ci.item i WHERE i.revision=e.revision)) ORDER BY e.seq)
    INTO history FROM chain e;
    RETURN jsonb_build_object('status',coalesce(current_event.status,'EMPTY'),'version',current_event.id,
                              'eligible',eligible,'action',task,'history',coalesce(history,'[]'::jsonb));
END $$;
ALTER FUNCTION ci.read_scope OWNER TO ci_reader;

CREATE FUNCTION ci.act(s jsonb, actor integer, k uuid, expected uuid, action text, items jsonb, reason text, note text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    doc uuid;
    request jsonb;
    prior ci.event;
    current_revision uuid;
    next_status text;
    result uuid := gen_random_uuid();
    n integer;
    row_data jsonb;
    original jsonb;
    entry jsonb;
BEGIN
    IF session_user<>'ci_web' OR current_setting('transaction_isolation')<>'read committed'
       OR k IS NULL OR action IS NULL OR action NOT IN ('save','send','return','review')
       OR NOT ci.ready(s)
    THEN RAISE insufficient_privilege; END IF;
    PERFORM ci.fence();
    -- Separate statement intentionally: observe committed changes after a wait.
    ctx := ci.read_scope(s,actor);
    IF ctx IS NULL OR ctx->>'action'<>(CASE WHEN action IN ('review','return') THEN 'review' ELSE 'prepare' END)
    THEN RAISE insufficient_privilege; END IF;
    doc := (s->>'invoice')::uuid;
    IF action<>'return' AND ctx->>'eligible'<>'true' THEN RAISE check_violation; END IF;
    request := jsonb_build_array(expected,action,items,reason,note);
    SELECT * INTO prior FROM ci.event e WHERE e.request_key=k;
    IF FOUND THEN
        IF prior.invoice<>doc OR prior.actor<>actor THEN RAISE insufficient_privilege; END IF;
        IF prior.payload<>request OR prior.id IS DISTINCT FROM (ctx->>'version')::uuid
        THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF expected IS DISTINCT FROM (ctx->>'version')::uuid THEN RAISE unique_violation; END IF;
    IF note IS NULL OR length(note)>160 OR (action<>'save' AND note<>'')
       OR reason IS NULL OR length(reason)>240 OR (action='return' AND reason !~ '[^[:space:]]')
       OR (action<>'return' AND reason<>'')
       OR (action<>'save' AND items IS NOT NULL AND items NOT IN ('null'::jsonb,'[]'::jsonb))
    THEN RAISE check_violation; END IF;

    IF action='save' AND ctx->>'status' IN ('EMPTY','DRAFT','RETURNED') THEN
        IF jsonb_array_length(items) IS DISTINCT FROM jsonb_array_length(s->'lines')
        THEN RAISE invalid_parameter_value; END IF;
        IF expected IS NULL THEN
            INSERT INTO ci.draft(id,project,supplier,supplier_reference,currency,preparer,original,digest)
            VALUES(doc,(s->>'project')::uuid,(s#>>'{facts,supplier}')::uuid,s->>'number',
                   s#>>'{facts,currency}',actor,(s->>'original')::uuid,s->>'digest');
        END IF;
        current_revision := gen_random_uuid();
        INSERT INTO ci.revision(id,invoice,evidence,note) VALUES(current_revision,doc,s,note);
        FOR n IN 0..jsonb_array_length(items)-1 LOOP
            row_data := s#>'{facts,rows}'->n;
            original := s->'lines'->n;
            entry := items->n;
            IF NOT coalesce((entry->>'quantity') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
                         AND (entry->>'price') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$',false)
            THEN RAISE invalid_parameter_value; END IF;
            INSERT INTO ci.item(revision,position,line,original_qty,original_price,available,source_price,quantity,price)
            VALUES(current_revision,n+1,(row_data->>'line')::uuid,
                   (original->>'quantity')::numeric,(original->>'price')::numeric,
                   (row_data->>'available')::numeric,(row_data->>'price')::numeric,
                   (entry->>'quantity')::numeric,(entry->>'price')::numeric);
        END LOOP;
        next_status := 'DRAFT';
    ELSE
        SELECT e.revision INTO current_revision FROM ci.event e WHERE e.id=expected AND e.invoice=doc;
        IF NOT FOUND THEN RAISE check_violation; END IF;
        IF action='return' AND ctx->>'status'='SUBMITTED' THEN
            next_status := 'RETURNED';
        ELSIF (action='send' AND ctx->>'status'='DRAFT') OR (action='review' AND ctx->>'status'='SUBMITTED') THEN
            IF NOT EXISTS (SELECT FROM ci.revision v WHERE v.id=current_revision AND v.evidence=s)
               OR (SELECT count(*) FROM ci.item i WHERE i.revision=current_revision AND i.valid)
                   <>jsonb_array_length(s->'lines')
            THEN RAISE check_violation; END IF;
            next_status := CASE WHEN action='send' THEN 'SUBMITTED' ELSE 'REVIEWED' END;
        ELSE RAISE check_violation;
        END IF;
    END IF;
    INSERT INTO ci.event(id,invoice,previous,actor,status,revision,request_key,payload,reason,eligible)
    VALUES(result,doc,expected,actor,next_status,current_revision,k,request,reason,(ctx->>'eligible')::boolean);
    RETURN result;
END $$;
ALTER FUNCTION ci.act OWNER TO ci_writer;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ci FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ci.ready,ci.read_scope TO ci_writer,ci_web;
GRANT EXECUTE ON FUNCTION ci.fence TO ci_writer;
GRANT EXECUTE ON FUNCTION ci.act TO ci_web;

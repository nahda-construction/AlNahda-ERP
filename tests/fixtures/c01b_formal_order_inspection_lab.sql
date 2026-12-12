-- #133 only. Install in the operator's transaction after the unmodified #123 fixture.
DO $$
BEGIN
    IF current_database() !~ '^erp_gr_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR NOT EXISTS (SELECT FROM gr.commission WHERE active AND expires>clock_timestamp())
       OR EXISTS (SELECT FROM public.purchasing_purchaseevidence)
       OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE SCHEMA fo;
REVOKE ALL ON SCHEMA fo FROM PUBLIC;
CREATE ROLE fo_guard NOLOGIN;
CREATE ROLE fo_reader NOLOGIN;
CREATE ROLE fo_submitter NOLOGIN;
CREATE ROLE fo_decider NOLOGIN;
CREATE ROLE fo_recorder NOLOGIN;
CREATE ROLE fo_projector NOLOGIN;
GRANT USAGE ON SCHEMA fo TO fo_guard,fo_reader,fo_submitter,fo_decider,fo_recorder,fo_projector,
    fo_web,fo_approve,fo_inspect;
GRANT USAGE ON SCHEMA gr TO fo_reader,fo_projector,fo_recorder;

CREATE TABLE fo.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    proposer_active boolean NOT NULL, manager_active boolean NOT NULL, inspector_active boolean NOT NULL
);
CREATE TRIGGER fixed_ticket BEFORE UPDATE OF binding,expires,singleton OR DELETE ON fo.anchor
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

CREATE TABLE fo.submission (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request uuid NOT NULL,
    previous uuid UNIQUE REFERENCES fo.submission(id),
    actor integer NOT NULL REFERENCES public.auth_user,
    request_key uuid UNIQUE NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    q1 numeric(20,4) NOT NULL CHECK(q1>0 AND q1<1e16),
    q2 numeric(20,4) NOT NULL CHECK(q2>0 AND q2<1e16),
    reference text NOT NULL, fingerprint text NOT NULL
);
CREATE UNIQUE INDEX one_root ON fo.submission ((true)) WHERE previous IS NULL;
CREATE TABLE fo.decision (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    version uuid UNIQUE NOT NULL REFERENCES fo.submission,
    actor integer NOT NULL REFERENCES public.auth_user,
    request_key uuid UNIQUE NOT NULL,
    action text NOT NULL, reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((action='return' AND reason ~ '[^[:space:]]') OR (action='approve' AND reason=''))
);
CREATE UNIQUE INDEX one_final ON fo.decision (action) WHERE action='approve';
CREATE TABLE fo.inspection (
    receipt uuid PRIMARY KEY REFERENCES public.purchasing_receiptevidence,
    version uuid UNIQUE NOT NULL REFERENCES fo.decision(version),
    actor integer NOT NULL REFERENCES public.auth_user,
    request_key uuid UNIQUE NOT NULL,
    reasons text[] NOT NULL, digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON fo.submission
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON fo.decision
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON fo.inspection
    FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON ALL TABLES IN SCHEMA fo FROM PUBLIC;

-- Both the fence and the existing invoker trigger on ReceiptLine take these
-- row locks. PostgreSQL requires UPDATE on one column to take the lock.
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization() TO fo_guard,fo_recorder;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor TO fo_guard,fo_recorder;
GRANT SELECT(id),UPDATE(id) ON public.projects_project TO fo_guard,fo_recorder;
GRANT SELECT,UPDATE(singleton) ON fo.anchor TO fo_guard;
GRANT SELECT(id),UPDATE(id) ON fo.submission TO fo_guard;

CREATE FUNCTION fo.fence(s jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RAISE insufficient_privilege; END IF;
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM singleton FROM fo.anchor WHERE binding=s FOR UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM fo.submission ORDER BY id FOR UPDATE;
END $$;
ALTER FUNCTION fo.fence OWNER TO fo_guard;

GRANT SELECT ON fo.anchor,gr.commission TO fo_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO fo_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO fo_reader;
GRANT SELECT(id,name) ON public.auth_group TO fo_reader;
GRANT SELECT(user_id,project_id,role,active) ON public.access_control_projectaccess TO fo_reader;
GRANT SELECT(id,status,name) ON public.projects_project TO fo_reader;
GRANT SELECT(id,active,identity_kind,name) ON public.projects_party TO fo_reader;
GRANT SELECT(id,parent_id,project_id,status,node_type,unit) ON public.projects_worknode TO fo_reader;
GRANT SELECT(id,active,code,base_unit) ON public.inventory_material TO fo_reader;
GRANT SELECT ON fo.submission,fo.decision TO fo_reader,fo_submitter,fo_decider,fo_recorder,fo_projector;
GRANT SELECT ON fo.inspection TO fo_reader,fo_recorder,fo_projector;

-- Never use caller-supplied roles, prices or source identifiers. The same
-- frozen ticket and comparison must be present on both sides of the handoff.
CREATE FUNCTION fo.context(s jsonb, employee integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('project_name',p.name,'supplier_name',vendor.name,
        'role',CASE u.id WHEN (s->>'proposer')::int THEN 'proposer'
                         WHEN (s->>'manager')::int THEN 'manager' ELSE 'inspector' END)
    FROM fo.anchor t JOIN gr.commission c ON c.binding=t.binding AND c.active
    JOIN public.auth_user u ON u.id=employee AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.active
    JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
    JOIN public.projects_party vendor ON vendor.id=(s->>'supplier')::uuid AND vendor.active
        AND vendor.identity_kind='EXTERNAL'
    JOIN public.projects_party company ON company.id=(s->>'company')::uuid AND company.active
        AND company.identity_kind='COMPANY'
    WHERE t.binding=s AND p.id=(s->>'project')::uuid
      AND least(c.expires,t.expires)>clock_timestamp()
      AND current_database()=s->>'database' AND current_database() ~ '^erp_gr_[a-f0-9]{12}$'
      AND (SELECT oid FROM pg_database WHERE datname=current_database())=(s->>'oid')::oid
      AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
      AND current_setting('server_version_num')::int/10000=18
      AND (s->>'nonce')::uuid IS NOT NULL
      AND s->'roles'=jsonb_build_array('fo_web','fo_approve','fo_inspect','gr_web')
      AND (SELECT count(DISTINCT (s->>k)::int) FROM unnest(ARRAY['proposer','manager','inspector','accountant']) k)=4
      AND ((u.id=(s->>'proposer')::int AND a.role='OPERATOR' AND t.proposer_active)
        OR (u.id=(s->>'manager')::int AND a.role='MANAGER' AND t.manager_active)
        OR (u.id=(s->>'inspector')::int AND a.role='OPERATOR' AND t.inspector_active))
      AND s->>'fingerprint'=encode(sha256(convert_to((s->'comparison')::text,'UTF8')),'hex')
      AND s#>>'{comparison,reference}' ~ '[^[:space:]]' AND s#>>'{comparison,currency}' ~ '^[A-Z]{3}$'
      AND jsonb_array_length(s#>'{comparison,lines}')=2
      AND (SELECT count(*)=2 AND count(DISTINCT n.id)=2 AND count(DISTINCT m.id)=2
               AND count(DISTINCT (l->>'line')::uuid)=2 AND count(DISTINCT (l->>'row')::uuid)=2
           FROM jsonb_array_elements(s#>'{comparison,lines}') l
           JOIN public.projects_worknode n ON n.id=(l->>'node')::uuid AND n.project_id=p.id
           JOIN public.inventory_material m ON m.id=(l->>'material')::uuid AND m.active
           WHERE n.status='ACTIVE' AND n.node_type='ITEM' AND n.unit=m.base_unit
             AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=n.id)
             AND m.code=l->>'code' AND m.base_unit=l->>'unit'
             AND l->>'price' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$')
$$;
ALTER FUNCTION fo.context OWNER TO fo_reader;

CREATE FUNCTION fo.read_scope(s jsonb,actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH permission AS MATERIALIZED (
        SELECT fo.context(s,actor) AS ctx WHERE session_user='fo_web'
    )
    SELECT ctx || jsonb_build_object(
        'status',CASE WHEN i.receipt IS NOT NULL THEN 'INSPECTED'
                      WHEN d.action='approve' THEN 'APPROVED'
                      WHEN d.action='return' THEN 'RETURNED'
                      WHEN v.id IS NOT NULL THEN 'SUBMITTED' ELSE 'EMPTY' END,
        'request',v.request,'version',v.id,'q1',trim_scale(v.q1)::text,'q2',trim_scale(v.q2)::text,
        'reference',v.reference,'reason',d.reason,
        'approval',CASE WHEN d.action='approve' THEN d.id END,
        'order_ref',CASE WHEN d.action='approve' THEN 'PO-'||(s->>'formal') END,
        'receipt_ref',CASE WHEN i.receipt IS NOT NULL THEN s->>'receipt_ref' END)
    FROM permission
    LEFT JOIN fo.submission v ON NOT EXISTS (SELECT FROM fo.submission next WHERE next.previous=v.id)
        AND (ctx->>'role'<>'inspector' OR EXISTS (
            SELECT FROM fo.decision x WHERE x.version=v.id AND x.action='approve'))
    LEFT JOIN fo.decision d ON d.version=v.id
    LEFT JOIN fo.inspection i ON i.version=v.id
    WHERE ctx IS NOT NULL
$$;
ALTER FUNCTION fo.read_scope OWNER TO fo_reader;

GRANT INSERT ON fo.submission TO fo_submitter;
CREATE FUNCTION fo.submit(s jsonb,actor integer,k uuid,previous uuid,q1 numeric,q2 numeric,reference text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    prior fo.submission;
    req uuid;
    result uuid;
BEGIN
    IF session_user<>'fo_web' OR k IS NULL THEN RAISE insufficient_privilege; END IF;
    PERFORM fo.fence(s);
    IF fo.context(s,actor)->>'role' IS DISTINCT FROM 'proposer' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO prior FROM fo.submission v WHERE v.request_key=k;
    IF FOUND THEN
        IF prior.actor<>actor OR prior.previous IS DISTINCT FROM previous OR prior.q1 IS DISTINCT FROM q1
           OR prior.q2 IS DISTINCT FROM q2 OR prior.reference IS DISTINCT FROM reference
        THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF q1 IS NULL OR q2 IS NULL OR least(q1,q2)<=0 OR greatest(q1,q2)>=1e16
       OR greatest(scale(q1),scale(q2))>4 OR reference IS NULL
       OR reference NOT IN ('',s#>>'{comparison,reference}') THEN RAISE check_violation; END IF;
    IF previous IS NULL THEN
        req:=gen_random_uuid();
    ELSE
        SELECT v.request INTO req FROM fo.submission v JOIN fo.decision d ON d.version=v.id
        WHERE v.id=submit.previous AND v.actor=submit.actor AND v.q1=submit.q1 AND v.q2=submit.q2
          AND d.action='return' AND submit.reference<>'' AND v.fingerprint=s->>'fingerprint';
        IF NOT FOUND THEN RAISE check_violation; END IF;
    END IF;
    INSERT INTO fo.submission(request,previous,actor,request_key,q1,q2,reference,fingerprint)
    VALUES(req,previous,actor,k,q1,q2,reference,s->>'fingerprint') RETURNING id INTO result;
    RETURN result;
END $$;
ALTER FUNCTION fo.submit OWNER TO fo_submitter;

-- ACL projection runs only from the corresponding source writer. It takes
-- neither a reader identity nor a list of row IDs; all links already exist.
GRANT SELECT ON fo.anchor,gr.commission,public.purchasing_purchaseline,public.purchasing_receiptline,
    gr.effective TO fo_projector;
GRANT INSERT ON gr.route,gr.allowed_line,gr.allowed_row TO fo_projector;

CREATE FUNCTION fo.project_order() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    s jsonb;
    n integer;
BEGIN
    SELECT t.binding INTO STRICT s FROM fo.anchor t JOIN gr.commission c ON c.binding=t.binding
    WHERE c.active AND least(c.expires,t.expires)>clock_timestamp();
    INSERT INTO gr.route(purchase,approval,manager,approved_on)
        SELECT (s->>'formal')::uuid,d.id::text,d.actor,d.created_at::date FROM fo.decision d
        WHERE d.action='approve' AND d.actor=(s->>'manager')::int;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO gr.allowed_line(line)
        SELECT l.id FROM jsonb_array_elements(s#>'{comparison,lines}') x
        JOIN public.purchasing_purchaseline l ON l.id=(x->>'line')::uuid
        WHERE l.purchase_id=(s->>'formal')::uuid AND l.kind='GOODS';
    GET DIAGNOSTICS n=ROW_COUNT;
    IF n<>2
    THEN RAISE check_violation; END IF;
END $$;
ALTER FUNCTION fo.project_order OWNER TO fo_projector;

CREATE FUNCTION fo.project_receipt() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    n integer;
BEGIN
    INSERT INTO gr.allowed_row(id,receipt,version)
        SELECT r.id,r.receipt_id,e.version FROM fo.anchor t
        JOIN gr.commission c ON c.binding=t.binding AND c.active
        JOIN gr.effective e ON e.receipt=(t.binding->>'receipt')::uuid AND e.version=1
        CROSS JOIN LATERAL jsonb_array_elements(t.binding#>'{comparison,lines}') x
        JOIN public.purchasing_receiptline r ON r.receipt_id=e.receipt AND r.id=(x->>'row')::uuid
            AND r.purchase_line_id=(x->>'line')::uuid
        WHERE least(c.expires,t.expires)>clock_timestamp();
    GET DIAGNOSTICS n=ROW_COUNT;
    IF n<>2 THEN RAISE check_violation; END IF;
END $$;
ALTER FUNCTION fo.project_receipt OWNER TO fo_projector;

GRANT INSERT ON public.purchasing_purchaseevidence, public.purchasing_purchaseline TO fo_decider;
GRANT INSERT ON fo.decision TO fo_decider;

CREATE FUNCTION fo.decide(s jsonb,actor integer,k uuid,version uuid,fingerprint text,action text,reason text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    prior fo.decision;
    v fo.submission;
    result uuid;
    purchase uuid := (s->>'formal')::uuid;
BEGIN
    IF session_user<>'fo_approve' OR k IS NULL THEN RAISE insufficient_privilege; END IF;
    PERFORM fo.fence(s);
    IF fo.context(s,actor)->>'role' IS DISTINCT FROM 'manager' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO v FROM fo.submission sub WHERE sub.id=decide.version;
    IF NOT FOUND OR v.fingerprint IS DISTINCT FROM fingerprint OR fingerprint<>s->>'fingerprint'
    THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM fo.decision d WHERE d.request_key=k;
    IF FOUND THEN
        IF prior.actor<>actor OR prior.version<>version OR prior.action IS DISTINCT FROM action
           OR prior.reason IS DISTINCT FROM reason THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF EXISTS (SELECT FROM fo.submission sub WHERE sub.previous=v.id)
       OR (action='approve' AND v.reference<>s#>>'{comparison,reference}')
       OR (action='return' AND v.reference<>'') OR action IS NULL OR reason IS NULL
    THEN RAISE check_violation; END IF;
    INSERT INTO fo.decision(version,actor,request_key,action,reason)
        VALUES(v.id,actor,k,action,reason) RETURNING id INTO result;
    IF action='approve' THEN
        INSERT INTO public.purchasing_purchaseevidence(id,project_id,supplier_id,identity,document_reference,route,currency)
            VALUES(purchase,(s->>'project')::uuid,(s->>'supplier')::uuid,'PO-'||purchase,'PO-'||purchase,
                   'FORMAL',s#>>'{comparison,currency}');
        INSERT INTO public.purchasing_purchaseline(id,purchase_id,number,kind,work_node_id,item_code,unit,quantity,unit_price)
            SELECT (item->>'line')::uuid,purchase,n,'GOODS',(item->>'node')::uuid,item->>'code',item->>'unit',
                   CASE n WHEN 1 THEN v.q1 ELSE v.q2 END,(item->>'price')::numeric
            FROM jsonb_array_elements(s#>'{comparison,lines}') WITH ORDINALITY AS lines(item,n);
        PERFORM fo.project_order();
    END IF;
    RETURN result;
END $$;
ALTER FUNCTION fo.decide OWNER TO fo_decider;

GRANT INSERT ON public.purchasing_receiptevidence,public.purchasing_receiptline,fo.inspection,
    gr.document,gr.revision,gr.effective TO fo_recorder;
GRANT SELECT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline,gr.route TO fo_recorder;

CREATE FUNCTION fo.inspect(s jsonb,actor integer,k uuid,version uuid,received numeric[],accepted numeric[],
                           rejected numeric[],reasons text[],body bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    prior fo.inspection;
    order_id uuid := (s->>'formal')::uuid;
    receipt_id_in uuid := (s->>'receipt')::uuid;
    digest_in text := encode(sha256(body),'hex');
    evidence jsonb;
    idx integer;
BEGIN
    IF session_user<>'fo_inspect' OR k IS NULL THEN RAISE insufficient_privilege; END IF;
    PERFORM fo.fence(s);
    IF fo.context(s,actor)->>'role' IS DISTINCT FROM 'inspector' THEN RAISE insufficient_privilege; END IF;
    IF NOT EXISTS (
        SELECT FROM fo.submission v JOIN fo.decision d ON d.version=v.id AND d.action='approve'
        JOIN gr.route r ON r.approval=d.id::text AND r.manager=d.actor
        JOIN public.purchasing_purchaseevidence p ON p.id=r.purchase AND p.id=order_id
        WHERE v.id=inspect.version AND v.fingerprint=s->>'fingerprint'
          AND v.reference=s#>>'{comparison,reference}' AND p.route='FORMAL'
          AND p.supplier_id=(s->>'supplier')::uuid AND p.project_id=(s->>'project')::uuid
          AND p.currency=s#>>'{comparison,currency}'
    ) THEN RAISE check_violation; END IF;
    IF array_dims(received) IS DISTINCT FROM '[1:2]' OR array_dims(accepted) IS DISTINCT FROM '[1:2]'
       OR array_dims(rejected) IS DISTINCT FROM '[1:2]' OR array_dims(reasons) IS DISTINCT FROM '[1:2]'
       OR body IS NULL OR octet_length(body)>2097152 OR digest_in IS DISTINCT FROM s->>'pdf_digest'
       OR substring(body FROM 1 FOR 5)<>decode('255044462d','hex')
    THEN RAISE check_violation; END IF;
    FOR idx IN 1..2 LOOP
        IF received[idx] IS NULL OR accepted[idx] IS NULL OR rejected[idx] IS NULL OR reasons[idx] IS NULL
           OR received[idx]<=0 OR least(accepted[idx],rejected[idx])<0
           OR accepted[idx]+rejected[idx]>received[idx]
           OR greatest(scale(received[idx]),scale(accepted[idx]),scale(rejected[idx]))>4
           OR (rejected[idx]>0 AND reasons[idx] !~ '[^[:space:]]')
           OR (rejected[idx]=0 AND reasons[idx]<>'')
           OR NOT EXISTS (
              SELECT FROM public.purchasing_purchaseline l
              WHERE l.purchase_id=order_id AND l.number=idx AND l.kind='GOODS' AND l.quantity>=received[idx]
                AND l.id=(s->'comparison'->'lines'->(idx-1)->>'line')::uuid
                AND l.work_node_id=(s->'comparison'->'lines'->(idx-1)->>'node')::uuid
                AND l.unit=s->'comparison'->'lines'->(idx-1)->>'unit'
                AND l.item_code=s->'comparison'->'lines'->(idx-1)->>'code')
        THEN RAISE check_violation; END IF;
    END LOOP;
    -- The document and its six input fields are pinned by the same ticket.
    IF encode(sha256(convert_to(concat_ws('|',trim_scale(received[1]),trim_scale(accepted[1]),
        trim_scale(rejected[1]),trim_scale(received[2]),trim_scale(accepted[2]),trim_scale(rejected[2])),
        'UTF8')),'hex') IS DISTINCT FROM s->>'amounts_digest' THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM fo.inspection i WHERE i.request_key=k;
    IF FOUND THEN
        IF prior.actor<>actor OR prior.version<>version OR prior.digest<>digest_in
            OR prior.reasons<>reasons THEN RAISE unique_violation; END IF;
        RETURN prior.receipt;
    END IF;
    INSERT INTO public.purchasing_receiptevidence(id,purchase_id,document_reference)
        VALUES(receipt_id_in,order_id,s->>'receipt_ref');
    INSERT INTO public.purchasing_receiptline(id,receipt_id,purchase_line_id,coverage_reference,
                                              received,accepted,rejected,unit)
        SELECT (item->>'row')::uuid,receipt_id_in,(item->>'line')::uuid,'COV-'||(item->>'row'),
               inspect.received[n],inspect.accepted[n],inspect.rejected[n],item->>'unit'
        FROM jsonb_array_elements(s#>'{comparison,lines}') WITH ORDINALITY AS lines(item,n);
    INSERT INTO fo.inspection(receipt,version,actor,request_key,reasons,digest)
        VALUES(receipt_id_in,version,actor,k,reasons,digest_in);
    SELECT jsonb_object_agg(r.id::text,jsonb_build_array(l.purchase_id,l.id,r.receipt_id,r.id,r.coverage_reference))
        INTO evidence FROM public.purchasing_receiptline r
        JOIN public.purchasing_purchaseline l ON l.id=r.purchase_line_id WHERE r.receipt_id=receipt_id_in;
    INSERT INTO gr.document(receipt,recorded_on) VALUES(receipt_id_in,current_date);
    INSERT INTO gr.revision(receipt,version,manifest,body,digest) VALUES(receipt_id_in,1,evidence,body,digest_in);
    INSERT INTO gr.effective(receipt,version) VALUES(receipt_id_in,1);
    PERFORM fo.project_receipt();
    RETURN receipt_id_in;
END $$;
ALTER FUNCTION fo.inspect OWNER TO fo_recorder;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA fo FROM PUBLIC;
GRANT EXECUTE ON FUNCTION fo.fence(jsonb),fo.context(jsonb,integer) TO fo_submitter,fo_decider,fo_recorder;
GRANT EXECUTE ON FUNCTION fo.project_order() TO fo_decider;
GRANT EXECUTE ON FUNCTION fo.project_receipt() TO fo_recorder;
GRANT EXECUTE ON FUNCTION fo.read_scope(jsonb,integer),fo.submit(jsonb,integer,uuid,uuid,numeric,numeric,text)
    TO fo_web;
GRANT EXECUTE ON FUNCTION fo.decide(jsonb,integer,uuid,uuid,text,text,text) TO fo_approve;
GRANT EXECUTE ON FUNCTION fo.inspect(jsonb,integer,uuid,uuid,numeric[],numeric[],numeric[],text[],bytea) TO fo_inspect;

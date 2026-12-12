-- Installed in the disposable database owner's transaction, after #151.
DO $$
BEGIN
    IF session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR current_database() !~ '^erp_durable_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR NOT EXISTS(SELECT FROM d.anchor WHERE expires>clock_timestamp()
           AND binding->>'database'=current_database()
           AND (binding->>'oid')::oid=(SELECT oid FROM pg_database WHERE datname=current_database()))
       OR NOT EXISTS(SELECT FROM pg_roles WHERE rolname='p11_web' AND rolcanlogin AND NOT rolinherit
                     AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls)
       OR has_database_privilege('p11_web',current_database(),'TEMP,CREATE')
       OR has_schema_privilege('p11_web','public','CREATE')
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE p11_owner NOLOGIN;
CREATE SCHEMA p11 AUTHORIZATION p11_owner;
REVOKE ALL ON SCHEMA p11 FROM PUBLIC;
GRANT USAGE ON SCHEMA p11 TO p11_web;
GRANT USAGE ON SCHEMA d TO p11_owner;
GRANT SELECT ON d.anchor,d.task,d.authority,d.order_record,d.receipt_version TO p11_owner;
GRANT INSERT ON d.task,d.assignment,d.permit,d.order_record,d.authority,d.receipt_record,d.receipt_version TO p11_owner;
GRANT EXECUTE ON FUNCTION d.order_basis(uuid),d.receipt_basis(uuid,uuid) TO p11_owner;
GRANT SELECT,INSERT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline TO p11_owner;
GRANT SELECT(id,is_active),REFERENCES(id) ON public.auth_user TO p11_owner;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO p11_owner;
GRANT SELECT(id,name) ON public.auth_group TO p11_owner;
GRANT SELECT(user_id,project_id,active,role) ON public.access_control_projectaccess TO p11_owner;
GRANT SELECT(id,name,active,identity_kind),REFERENCES(id) ON public.projects_party TO p11_owner;
GRANT SELECT(id,project_id,status),REFERENCES(id) ON public.projects_worknode TO p11_owner;
-- Lock-only columns used by the authorization fence and the existing invoker triggers.
GRANT SELECT(id,status),UPDATE(id),REFERENCES(id) ON public.projects_project TO p11_owner;
GRANT SELECT(singleton),UPDATE(singleton) ON public.access_control_authorization_anchor TO p11_owner;
GRANT EXECUTE ON FUNCTION public.erp_lock_authorization(), public.purch_freeze_source() TO p11_owner;

SET LOCAL ROLE p11_owner;
CREATE TABLE p11.scope (
    id uuid PRIMARY KEY, project uuid NOT NULL REFERENCES public.projects_project,
    node uuid NOT NULL REFERENCES public.projects_worknode,
    route text NOT NULL CHECK(route IN ('FORMAL','DIRECT')),
    supplier1 uuid NOT NULL REFERENCES public.projects_party, supplier2 uuid REFERENCES public.projects_party,
    code text NOT NULL CHECK(length(code) BETWEEN 1 AND 80),
    unit text NOT NULL CHECK(length(unit) BETWEEN 1 AND 40),
    currency text NOT NULL CHECK(currency ~ '^[A-Z]{3}$'),
    comparison boolean NOT NULL, binding jsonb NOT NULL,
    CHECK(comparison=(route='FORMAL') AND (NOT comparison OR supplier2 IS NOT NULL)),
    CHECK(supplier1 IS DISTINCT FROM supplier2),
    CHECK(binding->>'project'=project::text),
    UNIQUE(project,id)
);
CREATE TABLE p11.assignment (
    scope uuid NOT NULL REFERENCES p11.scope, actor integer NOT NULL REFERENCES public.auth_user,
    action text NOT NULL CHECK(action IN ('submit','approve','issue','buy','receive','inspect','source_read','original')),
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(scope,actor,action)
);
CREATE TABLE p11.event (
    id uuid PRIMARY KEY, project uuid NOT NULL, scope uuid NOT NULL,
    seq integer NOT NULL, previous uuid UNIQUE, request_key uuid UNIQUE NOT NULL,
    action text NOT NULL, actor integer NOT NULL REFERENCES public.auth_user,
    data jsonb NOT NULL, body bytea, digest text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
    created_at timestamptz NOT NULL,
    FOREIGN KEY(project,scope) REFERENCES p11.scope(project,id),
    UNIQUE(scope,seq), UNIQUE(scope,id), FOREIGN KEY(scope,previous) REFERENCES p11.event(scope,id),
    CHECK((seq=1)=(previous IS NULL)),
    CHECK((body IS NOT NULL)=(action IN ('issue','quote','buy','receive'))),
    CHECK(octet_length(body) BETWEEN 5 AND 5242880 AND substring(body,1,5)=decode('255044462d','hex'))
);
CREATE UNIQUE INDEX one_purchase ON p11.event(scope) WHERE action IN ('approve','buy');
CREATE UNIQUE INDEX one_reference ON p11.event(project,(data->>'reference')) WHERE action IN ('approve','buy');
CREATE UNIQUE INDEX unique_document ON p11.event(scope,digest) WHERE digest IS NOT NULL;
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON p11.scope FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON p11.event FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE FUNCTION p11.lock_grants() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM singleton FROM public.access_control_authorization_anchor WHERE singleton FOR UPDATE;
    RETURN NULL;
END $$;
CREATE TRIGGER serialize BEFORE INSERT OR UPDATE OR DELETE ON p11.assignment
    FOR EACH STATEMENT EXECUTE FUNCTION p11.lock_grants();

CREATE FUNCTION p11.allowed(s jsonb,u integer,t uuid) RETURNS text[]
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT array_agg(DISTINCT g.action ORDER BY g.action)
    FROM p11.scope f JOIN p11.assignment g ON g.scope=f.id AND g.actor=u AND g.active
    JOIN public.projects_project p ON p.id=f.project AND p.status='ACTIVE'
    JOIN public.projects_worknode n ON n.id=f.node AND n.project_id=p.id AND n.status='ACTIVE'
    JOIN public.projects_party v ON v.id=f.supplier1 AND v.active AND v.identity_kind='EXTERNAL'
    JOIN public.auth_user e ON e.id=u AND e.is_active
    JOIN public.auth_user_groups m ON m.user_id=e.id
    JOIN public.auth_group staff ON staff.id=m.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u AND a.project_id=p.id AND a.active
    JOIN d.anchor reader ON reader.expires>clock_timestamp()
    JOIN pg_database db ON db.datname=current_database()
    JOIN pg_roles r ON r.rolname=session_user
    WHERE f.id=t AND f.binding=s AND s->>'project'=f.project::text
      AND g.action NOT IN ('source_read','original')
      AND (g.action NOT IN ('approve','issue') OR a.role='MANAGER')
      AND (NOT f.comparison OR EXISTS(SELECT FROM public.projects_party x
          WHERE x.id=f.supplier2 AND x.active AND x.identity_kind='EXTERNAL'))
      AND session_user='p11_web' AND s->>'role'=session_user AND db.datdba<>r.oid
      AND NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb AND NOT r.rolbypassrls
      AND reader.binding->>'role'='d_web'
      AND (reader.binding-'role') @> jsonb_build_object('nonce',s->'nonce','oid',s->'oid','database',s->'database')
      AND s->>'database'=db.datname AND (s->>'oid')::oid=db.oid
      AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
      AND current_setting('server_version_num')::int/10000=18
$$;

CREATE FUNCTION p11.read(s jsonb,u integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH visible AS MATERIALIZED (SELECT f.*,p11.allowed(s,u,f.id) AS actions FROM p11.scope f WHERE f.binding=s)
    SELECT coalesce(jsonb_agg((to_jsonb(v)-'binding') || jsonb_build_object(
        'vendor1',a.name,'vendor2',b.name,'events',coalesce(log.history,'[]'),
        'version',log.history -> -1 -> 'id') ORDER BY v.route DESC,v.id),'[]')
    FROM visible v JOIN public.projects_party a ON a.id=v.supplier1
    LEFT JOIN public.projects_party b ON b.id=v.supplier2
    CROSS JOIN LATERAL (SELECT jsonb_agg(jsonb_build_object('id',e.id,'actor',e.actor,
        'action',e.action,'data',e.data,'digest',e.digest,'time',e.created_at) ORDER BY e.seq) AS history
        FROM p11.event e WHERE e.scope=v.id) log
    WHERE v.actions IS NOT NULL
$$;
CREATE FUNCTION p11.pdf(s jsonb,u integer,t uuid,version uuid,hash text) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT e.body FROM p11.event e WHERE e.scope=t AND e.id=version AND e.digest=hash
      AND p11.allowed(s,u,t) IS NOT NULL
$$;

-- The committed approval or direct purchase supplies all identifiers and
-- decision fields. No approval is synthesized by the reader.
CREATE FUNCTION p11.publish(f p11.scope,req p11.event,op p11.event,proof p11.event)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    formal boolean := f.route='FORMAL';
    source uuid := gen_random_uuid();
    buyer integer := CASE WHEN formal THEN req.actor ELSE op.actor END;
    record_id uuid := CASE WHEN formal THEN req.id ELSE op.id END;
    basis jsonb;
BEGIN
    INSERT INTO public.purchasing_purchaseevidence(id,project_id,supplier_id,identity,document_reference,route,currency)
    VALUES(source,f.project,CASE WHEN formal THEN (proof.data->>'supplier')::uuid ELSE f.supplier1 END,
           req.data->>'reference',op.data->>'reference',f.route,f.currency);
    INSERT INTO public.purchasing_purchaseline(id,purchase_id,number,kind,work_node_id,item_code,unit,quantity,unit_price)
    VALUES(gen_random_uuid(),source,1,'GOODS',f.node,f.code,f.unit,(req.data->>'quantity')::numeric,
           (CASE WHEN formal THEN proof.data ELSE req.data END->>'price')::numeric);
    INSERT INTO d.task(id,project,purchase,buyer) VALUES(f.id,f.project,source,buyer);
    INSERT INTO d.assignment(task,actor,action,channel)
        SELECT f.id,a.actor,a.action,'p11' FROM p11.assignment a
        WHERE a.scope=f.id AND a.active AND a.action IN ('source_read','original');
    basis := d.order_basis(f.id);
    IF NOT formal THEN
        INSERT INTO d.permit(id,task,issuer,issued_at,reference,basis,body)
        VALUES(proof.id,f.id,proof.actor,proof.created_at,proof.data->>'reference',basis,proof.body);
    END IF;
    INSERT INTO d.order_record(id,task,permit,actor,recorded_at,note,basis,body)
    VALUES(record_id,f.id,CASE WHEN NOT formal THEN proof.id END,buyer,
           CASE WHEN formal THEN proof.created_at ELSE op.created_at END,
           CASE WHEN formal THEN proof.data->>'reference' ELSE op.data->>'reason' END,basis,
           CASE WHEN formal THEN proof.body ELSE op.body END);
    IF formal THEN
        INSERT INTO d.authority(id,submission,actor,decided_at,reference)
        VALUES(op.id,record_id,op.actor,op.created_at,op.data->>'reference');
    ELSE
        INSERT INTO d.authority(id,submission,actor,decided_at,reference)
        VALUES(proof.id,record_id,proof.actor,proof.created_at,proof.data->>'reference');
    END IF;
END $$;

-- R0 is the exact arrival event. R1 is the exact independent inspection.
CREATE FUNCTION p11.accept(f p11.scope,arrival p11.event,op p11.event)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    source uuid;
    line uuid;
    decision uuid;
BEGIN
    SELECT t.purchase,l.id,a.id INTO STRICT source,line,decision
    FROM d.task t JOIN d.order_record doc ON doc.task=t.id
    JOIN d.authority a ON a.submission=doc.id
    JOIN public.purchasing_purchaseline l ON l.purchase_id=t.purchase
    WHERE t.id=f.id AND doc.basis=d.order_basis(f.id) AND l.unit=f.unit AND l.item_code=f.code;
    INSERT INTO public.purchasing_receiptevidence(id,purchase_id,document_reference)
    VALUES(arrival.id,source,arrival.data->>'reference');
    INSERT INTO public.purchasing_receiptline(id,receipt_id,purchase_line_id,coverage_reference,
                                              received,accepted,rejected,unit)
    VALUES(gen_random_uuid(),arrival.id,line,'COV-'||arrival.id,(arrival.data->>'received')::numeric,
           (op.data->>'accepted')::numeric,(op.data->>'rejected')::numeric,f.unit);
    INSERT INTO d.receipt_record(receipt,authority,basis,body)
    VALUES(arrival.id,decision,d.receipt_basis(f.id,arrival.id),arrival.body);
    INSERT INTO d.receipt_version(id,receipt,number,previous,actor,recorded_at,status,note)
    VALUES(arrival.id,arrival.id,0,NULL,arrival.actor,arrival.created_at,'RECORDED',arrival.data->>'reference'),
          (op.id,arrival.id,1,arrival.id,op.actor,op.created_at,'ACCEPTED',op.data->>'reason');
END $$;

CREATE FUNCTION p11.act(s jsonb,u integer,t uuid,k uuid,expected uuid,op text,payload jsonb,file_bytes bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    f p11.scope;
    req p11.event;
    latest p11.event;
    prior p11.event;
    proof p11.event;
    saved p11.event;
    required text[];
    right_name text := CASE op WHEN 'quote' THEN 'submit' WHEN 'return' THEN 'approve' ELSE op END;
    now_at timestamptz;
    v text;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' OR session_user<>'p11_web'
       OR op IS NULL OR op NOT IN ('submit','quote','approve','return','issue','buy','receive','inspect')
       OR k IS NULL OR p11.allowed(s,u,t) IS NULL
    THEN RAISE insufficient_privilege; END IF;

    -- Same order as #151. Take the exclusive authorization lock up front
    -- because d.assignment's existing trigger needs it during publication.
    PERFORM singleton FROM public.access_control_authorization_anchor WHERE singleton FOR UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR NO KEY UPDATE;
    SELECT * INTO f FROM p11.scope WHERE id=t AND binding=s FOR UPDATE;
    IF NOT FOUND OR (right_name=ANY(p11.allowed(s,u,t))) IS NOT TRUE
    THEN RAISE insufficient_privilege; END IF;
    now_at := clock_timestamp();

    SELECT * INTO prior FROM p11.event e WHERE e.request_key=k;
    IF FOUND THEN
        IF prior.scope<>t OR prior.actor<>u OR prior.action<>op OR prior.previous IS DISTINCT FROM expected
           OR prior.data IS DISTINCT FROM payload OR prior.body IS DISTINCT FROM file_bytes
        THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    SELECT * INTO latest FROM p11.event e WHERE e.scope=t ORDER BY e.seq DESC LIMIT 1;
    IF latest.id IS DISTINCT FROM expected THEN
        -- A repeat approval of the identical submitted snapshot is a read.
        SELECT * INTO prior FROM p11.event e WHERE e.scope=t AND e.previous=expected AND e.action='approve';
        IF FOUND AND op='approve' AND prior.actor=u AND prior.data=payload AND file_bytes IS NULL
        THEN RETURN prior.id; END IF;
        RAISE check_violation;
    END IF;
    SELECT * INTO req FROM p11.event e WHERE e.scope=t AND e.action='submit' ORDER BY e.seq DESC LIMIT 1;

    required := CASE op
        WHEN 'submit' THEN CASE WHEN f.comparison THEN ARRAY['reference','quantity']
                                ELSE ARRAY['reference','quantity','price'] END
        WHEN 'quote' THEN ARRAY['reference','supplier','price']
        WHEN 'approve' THEN ARRAY['reference','supplier']
        WHEN 'return' THEN ARRAY['reason']
        WHEN 'issue' THEN ARRAY['reference','expires']
        WHEN 'buy' THEN ARRAY['reference','reason']
        WHEN 'receive' THEN ARRAY['reference','received']
        WHEN 'inspect' THEN ARRAY['accepted','rejected','reason'] END;
    IF jsonb_typeof(payload) IS DISTINCT FROM 'object' OR NOT (payload ?& required)
       OR payload-required<>'{}'::jsonb OR EXISTS (
            SELECT FROM jsonb_each(payload) kv
            WHERE jsonb_typeof(value)<>'string' OR length(payload->>key)>240
              OR ((payload->>key) !~ '[^[:space:]]' AND NOT (op='inspect' AND key='reason')))
       OR length(payload->>'reference')>160 OR btrim(payload->>'reference')<>payload->>'reference'
       OR (file_bytes IS NOT NULL)<>(op IN ('quote','issue','buy','receive'))
    THEN RAISE check_violation; END IF;
    FOREACH v IN ARRAY ARRAY['quantity','price','received','accepted','rejected'] LOOP
        IF payload ? v AND ((payload->>v) !~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
              OR (v IN ('received','price','quantity') AND (payload->>v)::numeric<=0))
        THEN RAISE check_violation; END IF;
    END LOOP;

    IF op='submit' THEN
        IF latest.id IS NOT NULL AND (latest.action<>'return' OR req.actor<>u)
        THEN RAISE check_violation; END IF;
    ELSIF req.id IS NULL THEN
        RAISE check_violation;
    ELSIF op IN ('quote','approve','return') THEN
        IF NOT f.comparison OR latest.action NOT IN ('submit','quote')
           OR (op='quote')<>(req.actor=u) THEN RAISE check_violation; END IF;
        IF op='quote' THEN
            IF (payload->>'supplier' IN (f.supplier1::text,f.supplier2::text)) IS NOT TRUE
               OR EXISTS(SELECT FROM p11.event e WHERE e.scope=t AND e.action='quote' AND e.seq>req.seq
                         AND (e.data->>'supplier'=payload->>'supplier' OR e.data->>'reference'=payload->>'reference'))
            THEN RAISE check_violation; END IF;
        ELSIF op='approve' THEN
            IF (SELECT count(DISTINCT e.data->>'supplier') FROM p11.event e
                WHERE e.scope=t AND e.seq>req.seq AND e.action='quote')<>2 THEN RAISE check_violation; END IF;
            SELECT * INTO proof FROM p11.event e WHERE e.scope=t AND e.seq>req.seq AND e.action='quote'
                AND e.data->>'supplier'=payload->>'supplier';
            IF NOT FOUND THEN RAISE check_violation; END IF;
        END IF;
    ELSIF op='issue' THEN
        IF f.route<>'DIRECT' OR latest.id<>req.id OR u=req.actor
           OR payload->>'expires' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}([.][0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})$'
           OR NOT isfinite((payload->>'expires')::timestamptz)
           OR (payload->>'expires')::timestamptz<=now_at THEN RAISE check_violation; END IF;
    ELSIF op='buy' THEN
        IF f.route<>'DIRECT' OR latest.action<>'issue' OR latest.previous<>req.id OR latest.actor=u
           OR latest.created_at>=now_at OR (latest.data->>'expires')::timestamptz<=now_at
        THEN RAISE check_violation; END IF;
        proof := latest;
    ELSIF op='receive' THEN
        IF latest.action NOT IN ('approve','buy','inspect')
           OR (f.route='DIRECT' AND latest.action<>'buy')
           OR EXISTS(SELECT FROM p11.event e WHERE e.scope=t AND e.action IN ('approve','issue','buy') AND e.actor=u)
           OR (payload->>'received')::numeric + (SELECT coalesce(sum((e.data->>'received')::numeric),0)
                 FROM p11.event e WHERE e.scope=t AND e.action='receive') > (req.data->>'quantity')::numeric
           OR EXISTS(SELECT FROM p11.event e WHERE e.action='receive' AND e.data->>'reference'=payload->>'reference')
        THEN RAISE check_violation; END IF;
    ELSIF op='inspect' THEN
        IF latest.action<>'receive' OR latest.actor=u
           OR EXISTS(SELECT FROM p11.event e WHERE e.scope=t AND e.action IN ('approve','issue','buy') AND e.actor=u)
           OR (payload->>'accepted')::numeric+(payload->>'rejected')::numeric>(latest.data->>'received')::numeric
           OR ((payload->>'accepted')::numeric<(latest.data->>'received')::numeric
               AND payload->>'reason' !~ '[^[:space:]]')
        THEN RAISE check_violation; END IF;
    END IF;

    INSERT INTO p11.event(id,project,scope,seq,previous,request_key,action,actor,data,body,created_at)
    VALUES(gen_random_uuid(),f.project,t,coalesce(latest.seq,0)+1,expected,k,op,u,payload,file_bytes,now_at)
    RETURNING * INTO saved;
    IF op IN ('approve','buy') THEN
        PERFORM p11.publish(f,req,saved,proof);
    ELSIF op='inspect' AND (payload->>'accepted')::numeric>0 THEN
        PERFORM p11.accept(f,latest,saved);
    END IF;
    RETURN saved.id;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA p11 FROM PUBLIC,p11_web;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA p11 FROM PUBLIC,p11_web;
GRANT EXECUTE ON FUNCTION p11.read,p11.pdf,p11.act TO p11_web;
RESET ROLE;

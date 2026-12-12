-- Owner setup in an empty, disposable #51 cluster. No ordinary installation.
DO $$
BEGIN
    IF current_database() !~ '^erp_technical_history_[a-f0-9]{12}$'
       OR current_setting('cluster_name')<>'c03b-'||right(current_database(),12)
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS(SELECT FROM public.contracts_synthetictechnicalmeasureassignment)
       OR to_regnamespace('td') IS NOT NULL
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE tw_writer NOLOGIN NOINHERIT;
CREATE SCHEMA tw;
REVOKE ALL ON SCHEMA tw FROM PUBLIC;
GRANT USAGE ON SCHEMA tw TO tw_writer,tw_web;

-- Independent authority exists before a subcontract or draft does.
CREATE TABLE tw.permit (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    id uuid NOT NULL UNIQUE, reference text NOT NULL UNIQUE CHECK(btrim(reference)<>''),
    issued timestamptz NOT NULL DEFAULT clock_timestamp(), expires timestamptz NOT NULL,
    binding jsonb NOT NULL, CHECK(issued<expires AND expires-issued<=interval '1 hour'),
    CHECK(id=(binding->>'authority')::uuid)
);
CREATE TABLE tw.rights (
    authority uuid NOT NULL REFERENCES tw.permit(id),
    duty text NOT NULL CHECK(duty IN ('issuer','preparer','reviewer')),
    actor integer NOT NULL REFERENCES public.auth_user, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(authority,duty), UNIQUE(authority,actor)
);
CREATE TRIGGER serialize BEFORE INSERT OR DELETE OR UPDATE ON tw.rights
    FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TABLE tw.subcontract (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), authority uuid UNIQUE NOT NULL REFERENCES tw.permit(id),
    party uuid NOT NULL REFERENCES public.projects_party, project uuid NOT NULL REFERENCES public.projects_project,
    item uuid NOT NULL REFERENCES public.projects_worknode, unit text NOT NULL CHECK(unit='m²'),
    capacity numeric(20,4) NOT NULL CHECK(capacity=80)
);
CREATE TABLE tw.origin (
    id uuid PRIMARY KEY, contract uuid NOT NULL UNIQUE REFERENCES tw.subcontract,
    reference text UNIQUE NOT NULL CHECK(reference ~ '^[^[:cntrl:]]{1,80}$' AND reference !~ '^\s*$'),
    actor integer NOT NULL REFERENCES public.auth_user, issued timestamptz NOT NULL DEFAULT clock_timestamp(),
    assignment bigint UNIQUE NOT NULL REFERENCES public.contracts_synthetictechnicalmeasureassignment,
    digest text NOT NULL
);
CREATE TABLE tw.draft (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), origin uuid NOT NULL UNIQUE REFERENCES tw.origin
);
CREATE TABLE tw.version (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), draft uuid NOT NULL REFERENCES tw.draft,
    number integer NOT NULL CHECK(number IN (1,2)), preparer integer NOT NULL REFERENCES public.auth_user,
    source text NOT NULL, pairs jsonb NOT NULL, total numeric(20,4) NOT NULL CHECK(total>0 AND total<=80),
    UNIQUE(draft,number), UNIQUE(draft,source), UNIQUE(draft,id)
);
CREATE TABLE tw.component (
    version uuid PRIMARY KEY REFERENCES tw.version, item uuid NOT NULL REFERENCES public.projects_worknode,
    unit text NOT NULL CHECK(unit='m²')
);
CREATE TABLE tw.pair (
    version uuid NOT NULL REFERENCES tw.component,
    measurement uuid NOT NULL REFERENCES public.contracts_synthetictechnicalhistorymeasurement,
    verification bigint NOT NULL REFERENCES public.contracts_synthetictechnicalhistorycheck,
    PRIMARY KEY(version,measurement), UNIQUE(version,verification)
);
-- The event is also the durable idempotency receipt. No update-in-place state.
CREATE TABLE tw.event (
    id uuid PRIMARY KEY, request_key uuid NOT NULL UNIQUE, payload jsonb NOT NULL,
    origin uuid NOT NULL REFERENCES tw.origin, draft uuid REFERENCES tw.draft, version uuid,
    previous uuid UNIQUE REFERENCES tw.event, action text NOT NULL,
    actor integer NOT NULL REFERENCES public.auth_user, at_time timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason text NOT NULL, UNIQUE(version,action),
    FOREIGN KEY(draft,version) REFERENCES tw.version(draft,id),
    CHECK((action='issue' AND previous IS NULL AND draft IS NULL AND version IS NULL)
       OR (action IN ('prepare','send','return','decide') AND previous IS NOT NULL
           AND draft IS NOT NULL AND version IS NOT NULL)),
    CHECK(CASE WHEN action='return' THEN length(reason)<=240 AND reason !~ '^\s*$' ELSE reason='' END)
);
CREATE UNIQUE INDEX once_issued ON tw.event(origin) WHERE action='issue';
CREATE UNIQUE INDEX one_decision ON tw.event(version) WHERE action IN ('return','decide');
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['permit','subcontract','origin','draft','version','component','pair','event'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON tw.%I
            FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze()',tab);
    END LOOP;
END $$;

-- This owner can establish the assignment only. No #51 measurement/check writer or history EXECUTE.
GRANT SELECT ON ALL TABLES IN SCHEMA tw TO tw_writer;
GRANT INSERT ON tw.subcontract,tw.origin,tw.draft,tw.version,tw.component,tw.pair,tw.event TO tw_writer;
GRANT INSERT(project_id,execution_item_id,recorder_id,engineer_id,assignment_reference,version,maximum,previous,unit)
    ON public.contracts_synthetictechnicalmeasureassignment TO tw_writer;
DO $$
DECLARE seq regclass := pg_get_serial_sequence('public.contracts_synthetictechnicalmeasureassignment','id');
BEGIN
    IF seq IS NOT NULL THEN EXECUTE format('GRANT USAGE ON SEQUENCE %s TO tw_writer',seq); END IF;
END $$;

CREATE FUNCTION tw.hash(j jsonb) RETURNS text LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT encode(sha256(convert_to(j::text,'UTF8')),'hex')
$$;

CREATE VIEW tw.scope AS
SELECT t.binding AS s,t.id,t.reference,t.issued,p.name,n.code,n.name AS item,v.name AS party
FROM tw.permit t CROSS JOIN LATERAL (SELECT t.binding AS b) token
JOIN pg_database db ON db.datname=current_database() AND db.oid=(b->>'oid')::oid
JOIN public.projects_project p ON p.id=(b->>'project')::uuid AND p.status='ACTIVE'
JOIN public.projects_worknode n ON n.project_id=p.id AND n.id=(b->>'item')::uuid
    AND n.status='ACTIVE' AND n.node_type='ITEM' AND n.unit='m²'
JOIN public.projects_party v ON v.id=(b->>'party')::uuid AND v.active AND v.identity_kind='EXTERNAL'
WHERE session_user='tw_web' AND b->>'role'=session_user AND db.datname=b->>'database'
  AND db.datname ~ '^erp_technical_history_[a-f0-9]{12}$'
  AND current_setting('cluster_name')='c03b-'||right(db.datname,12)
  AND current_setting('server_version_num')::int/10000=18 AND host(inet_server_addr())='127.0.0.1'
  AND inet_server_port()=5432 AND current_setting('transaction_isolation')='read committed'
  AND t.issued<=clock_timestamp() AND t.expires>clock_timestamp() AND t.id=(b->>'authority')::uuid
  AND b->>'unit'=n.unit AND (b->>'limit')::numeric=80 AND (b->>'nonce')::uuid IS NOT NULL
  AND NOT EXISTS(SELECT FROM public.projects_worknode child WHERE child.parent_id=n.id)
  AND (SELECT count(DISTINCT (b->>k)::integer) FROM unnest(ARRAY['issuer','recorder','checker','preparer','reviewer']) k)=5;

CREATE VIEW tw.authorized AS
SELECT t.*,a.actor,a.duty FROM tw.scope t JOIN tw.rights a ON a.authority=t.id AND a.active
JOIN public.auth_user u ON u.id=a.actor AND u.is_active AND u.id=(t.s->>a.duty)::int
JOIN public.auth_user_groups g ON g.user_id=u.id
JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
JOIN public.access_control_projectaccess ac ON ac.user_id=u.id AND ac.project_id=(t.s->>'project')::uuid
    AND ac.active AND ac.role=CASE WHEN a.duty='reviewer' THEN 'VIEWER' ELSE 'OPERATOR' END;

CREATE VIEW tw.proven AS
SELECT o.*,t.s FROM tw.scope t JOIN tw.subcontract k ON k.authority=t.id
JOIN tw.origin o ON o.contract=k.id AND o.actor=(t.s->>'issuer')::int AND o.issued>=t.issued
JOIN public.contracts_synthetictechnicalmeasureassignment a ON a.id=o.assignment
    AND a.assignment_reference=o.reference AND a.project_id=k.project AND a.execution_item_id=k.item
    AND a.recorder_id=(t.s->>'recorder')::int AND a.engineer_id=(t.s->>'checker')::int
    AND a.version='SYN-LABOR-UP/v1' AND a.unit=k.unit AND a.maximum-a.previous=k.capacity
WHERE k.item=(t.s->>'item')::uuid AND k.project=(t.s->>'project')::uuid
  AND k.party=(t.s->>'party')::uuid AND k.capacity=(t.s->>'limit')::numeric
  AND o.digest=tw.hash(jsonb_build_array(t.s,k.id,o.id,o.reference,o.actor,extract(epoch FROM o.issued),a.id));

CREATE VIEW tw.checked AS
SELECT o.id AS origin,m.id,m.ordinal,m.predecessor_id,m.recorded_at,c.checked_at,c.id AS verification,
       m.source,m.current AS qty,
       m.recorded_by_id=(o.s->>'recorder')::int AND c.checked_by_id=(o.s->>'checker')::int
       AND c.checked_at>=m.recorded_at AND m.current>0 AND btrim(m.source)<>'' AS valid,
       jsonb_build_object('measurement',m.id,'check',c.id,'source',m.source,'quantity',trim_scale(m.current)::text,
           'execution',m.execution_document_date,'recorded',m.recorded_at,'checked',c.checked_at,
           'recorder',m.recorded_by_id,'checker',c.checked_by_id) AS evidence
FROM tw.proven o JOIN public.contracts_synthetictechnicalhistorymeasurement m ON m.assignment_id=o.assignment
JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id;

GRANT SELECT ON tw.scope,tw.authorized,tw.proven,tw.checked TO tw_writer;
CREATE FUNCTION tw.bound(binding jsonb) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
    SELECT EXISTS(SELECT FROM tw.scope WHERE s=binding)
$$;

CREATE FUNCTION tw.read_scope(binding jsonb,who integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET timezone='UTC' AS $$
DECLARE
    a tw.authorized; o tw.proven; last_event tw.event; v tw.version;
    choices text[] := '{}'; pairs jsonb := '[]'; history jsonb := '[]'; fingerprint text;
BEGIN
    SELECT * INTO a FROM tw.authorized WHERE s=binding AND actor=who;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO o FROM tw.proven WHERE s=binding;
    IF NOT FOUND THEN
        IF a.duty<>'issuer' OR EXISTS(SELECT FROM tw.origin) THEN RETURN NULL; END IF;
        choices := ARRAY['issue'];
    ELSIF a.duty<>'issuer' THEN
        SELECT * INTO last_event FROM tw.event e WHERE e.origin=o.id
            AND NOT EXISTS(SELECT FROM tw.event child WHERE child.previous=e.id);
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF a.duty='reviewer' THEN
            IF last_event.action IN ('issue','prepare') THEN RETURN NULL; END IF;
            IF last_event.action='send' THEN choices := ARRAY['return','decide']; END IF;
        END IF;
        SELECT * INTO v FROM tw.version WHERE id=last_event.version;
        IF a.duty='preparer' THEN
            SELECT coalesce(jsonb_agg(q.evidence ORDER BY q.ordinal),'[]') INTO pairs
            FROM tw.checked q WHERE q.origin=o.id
            HAVING count(*)=count(DISTINCT lower(btrim(q.source))) AND count(*)=count(DISTINCT q.verification)
               AND coalesce(sum(q.qty),0)<=(binding->>'limit')::numeric
               AND NOT EXISTS(SELECT FROM tw.checked x WHERE x.origin=o.id AND
                   (NOT x.valid OR (x.ordinal=2 AND NOT EXISTS(SELECT FROM tw.checked first
                    WHERE first.id=x.predecessor_id AND first.origin=x.origin AND first.ordinal=1
                      AND first.checked_at<=x.recorded_at))));
            IF pairs IS NULL THEN RETURN NULL; END IF;
            IF last_event.action='issue' AND jsonb_array_length(pairs)>0
               OR last_event.action='return' AND v.number=1 AND jsonb_array_length(pairs)>jsonb_array_length(v.pairs)
            THEN choices := ARRAY['prepare'];
            ELSIF last_event.action='prepare' AND pairs=v.pairs THEN choices := ARRAY['send']; END IF;
        ELSE
            pairs := v.pairs;
        END IF;
        SELECT coalesce(jsonb_agg(jsonb_build_object(
            'id',e.id,'actor',e.actor,'action',e.action,'at',e.at_time,'reason',e.reason,
            'revision',r.number,'total',trim_scale(r.total)::text,'pairs',r.pairs)
            ORDER BY r.number,CASE e.action WHEN 'prepare' THEN 1 WHEN 'send' THEN 2 ELSE 3 END),'[]')
        INTO history FROM tw.event e JOIN tw.version r ON r.id=e.version WHERE e.origin=o.id;
    END IF;
    fingerprint := tw.hash(jsonb_build_array(binding,o.digest,pairs));
    RETURN jsonb_build_object('role',a.duty,'name',a.name,'code',a.code,'item',a.item,'unit',binding->>'unit',
        'party',a.party,'authority',a.reference,'limit',binding->>'limit','source',fingerprint,
        'origin',CASE WHEN o.id IS NOT NULL THEN to_jsonb(o)-'s' END,
        'draft',last_event.draft,'event',last_event.id,'actions',choices,
        'pairs',CASE WHEN a.duty='preparer' THEN pairs ELSE '[]'::jsonb END,'history',history);
END $$;

-- Lock-only helper uses the #51 order. No reference UPDATE privileges on the writer.
CREATE FUNCTION tw.fence(b jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=(b->>'project')::uuid AND status='ACTIVE' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM public.projects_worknode WHERE id=(b->>'item')::uuid AND project_id=(b->>'project')::uuid
        AND status='ACTIVE' AND node_type='ITEM' AND unit='m²' FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM public.projects_party WHERE id=(b->>'party')::uuid FOR SHARE;
    IF NOT EXISTS(SELECT FROM tw.scope WHERE s=b) THEN RAISE insufficient_privilege; END IF;
    PERFORM id FROM tw.draft FOR UPDATE;
END $$;

CREATE FUNCTION tw.act(b jsonb,who integer,k uuid,op text,doc uuid,expected uuid,proof text,note text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET timezone='UTC' AS $$
DECLARE
    ctx jsonb; payload_in jsonb; prior tw.event; parent tw.event; revision tw.version;
    assignment_id bigint; contract_id uuid; origin_id uuid; moment timestamptz;
    result uuid := gen_random_uuid(); total_qty numeric;
BEGIN
    IF k IS NULL OR op IS NULL OR note IS NULL OR NOT EXISTS(
        SELECT FROM tw.authorized WHERE s=b AND actor=who AND duty=CASE
           WHEN op='issue' THEN 'issuer' WHEN op IN ('prepare','send') THEN 'preparer'
           WHEN op IN ('return','decide') THEN 'reviewer' END)
    THEN RAISE insufficient_privilege; END IF;
    PERFORM tw.fence(b);
    ctx := tw.read_scope(b,who);
    IF ctx IS NULL THEN RAISE insufficient_privilege; END IF;
    payload_in := jsonb_build_array(b,who,op,doc,expected,proof,note);
    SELECT * INTO prior FROM tw.event WHERE request_key=k;
    IF FOUND THEN
        IF prior.payload<>payload_in THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF doc IS DISTINCT FROM (ctx->>'draft')::uuid OR expected IS DISTINCT FROM (ctx->>'event')::uuid
       OR proof IS DISTINCT FROM ctx->>'source' OR NOT (ctx->'actions' ? op)
    THEN RAISE unique_violation; END IF;
    IF op NOT IN ('return','issue') AND note<>'' THEN RAISE check_violation; END IF;
    IF op='issue' THEN
        IF length(note)>80 OR note ~ '[[:cntrl:]]' OR note ~ '^\s*$' THEN RAISE check_violation; END IF;
        INSERT INTO tw.subcontract(authority,party,project,item,unit,capacity)
        VALUES((b->>'authority')::uuid,(b->>'party')::uuid,(b->>'project')::uuid,(b->>'item')::uuid,
               b->>'unit',(b->>'limit')::numeric) RETURNING id INTO contract_id;
        INSERT INTO public.contracts_synthetictechnicalmeasureassignment
            (project_id,execution_item_id,recorder_id,engineer_id,assignment_reference,version,maximum,previous,unit)
        VALUES((b->>'project')::uuid,(b->>'item')::uuid,(b->>'recorder')::int,(b->>'checker')::int,
               note,'SYN-LABOR-UP/v1',100,20,b->>'unit') RETURNING id INTO assignment_id;
        origin_id := gen_random_uuid();
        moment := clock_timestamp();
        INSERT INTO tw.origin VALUES(origin_id,contract_id,note,who,moment,assignment_id,
            tw.hash(jsonb_build_array(b,contract_id,origin_id,note,who,extract(epoch FROM moment),assignment_id)));
        IF NOT EXISTS(SELECT FROM tw.proven WHERE id=origin_id) THEN RAISE check_violation; END IF;
    ELSE
        SELECT * INTO STRICT parent FROM tw.event WHERE id=expected;
        origin_id := parent.origin;
        IF op='prepare' THEN
            IF doc IS NULL THEN
                INSERT INTO tw.draft(origin) VALUES(origin_id) RETURNING id INTO doc;
            END IF;
            SELECT sum((pair->>'quantity')::numeric) INTO total_qty FROM jsonb_array_elements(ctx->'pairs') pair;
            INSERT INTO tw.version(draft,number,preparer,source,pairs,total)
            VALUES(doc,CASE WHEN parent.action='issue' THEN 1 ELSE 2 END,who,proof,ctx->'pairs',total_qty)
            RETURNING * INTO revision;
            INSERT INTO tw.component VALUES(revision.id,(b->>'item')::uuid,b->>'unit');
            INSERT INTO tw.pair SELECT revision.id,(entry->>'measurement')::uuid,(entry->>'check')::bigint
                FROM jsonb_array_elements(revision.pairs) entry;
        ELSE
            SELECT * INTO STRICT revision FROM tw.version WHERE id=parent.version AND draft=doc;
            IF revision.source<>proof OR (op='send' AND revision.preparer<>who)
               OR (op IN ('return','decide') AND who IN (revision.preparer,parent.actor))
            THEN RAISE insufficient_privilege; END IF;
        END IF;
    END IF;
    INSERT INTO tw.event(id,request_key,payload,origin,draft,version,previous,action,actor,reason)
    VALUES(result,k,payload_in,origin_id,doc,revision.id,expected,op,who,CASE WHEN op='return' THEN note ELSE '' END);
    RETURN result;
END $$;

GRANT SELECT(id) ON public.contracts_synthetictechnicalmeasureassignment TO tw_writer;
ALTER FUNCTION tw.hash OWNER TO tw_writer;
ALTER FUNCTION tw.bound OWNER TO tw_writer;
ALTER FUNCTION tw.read_scope OWNER TO tw_writer;
ALTER FUNCTION tw.act OWNER TO tw_writer;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA tw FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tw.fence TO tw_writer;
GRANT EXECUTE ON FUNCTION tw.bound,tw.read_scope,tw.act TO tw_web;

-- One disposable cluster per run. Installed in a single setup transaction.
DO $$
BEGIN
    IF current_database() !~ '^erp_ml_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000 <> 18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE TABLE public.ml_scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL
);
CREATE TABLE public.ml_file (
    id uuid PRIMARY KEY, body bytea NOT NULL CHECK (octet_length(body) BETWEEN 8 AND 1048576)
);
CREATE TABLE public.ml_event (
    invoice uuid NOT NULL, revision integer NOT NULL CHECK(revision>0),
    actor integer NOT NULL REFERENCES public.auth_user(id),
    happened timestamptz NOT NULL DEFAULT clock_timestamp(),
    state text NOT NULL CHECK(state IN ('DRAFT','SENT','RETURNED','REVIEWED')),
    request_key uuid UNIQUE NOT NULL, request jsonb NOT NULL,
    evidence jsonb NOT NULL, items jsonb NOT NULL CHECK(jsonb_array_length(items)=2),
    note text NOT NULL, PRIMARY KEY(invoice, revision)
);
CREATE TRIGGER ml_history BEFORE UPDATE OR DELETE ON public.ml_event
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
REVOKE ALL ON public.ml_scope,public.ml_file,public.ml_event FROM PUBLIC;

-- Only this fixed lock helper needs row-lock privileges. No business writes.
CREATE FUNCTION public.ml_lock() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
DECLARE s jsonb;
BEGIN
    SELECT binding INTO s FROM public.ml_scope FOR SHARE;
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR SHARE;
    PERFORM id FROM public.projects_party WHERE id=(s->>'supplier')::uuid FOR SHARE;
    PERFORM id FROM public.projects_worknode WHERE id=(s->>'node')::uuid FOR SHARE;
    PERFORM id FROM public.ml_file ORDER BY id FOR SHARE;
    PERFORM public.erp_lock_authorization();
END $$;
REVOKE ALL ON FUNCTION public.ml_lock FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ml_lock TO ml_append;
GRANT SELECT ON public.ml_scope,public.ml_file,public.ml_event,
    public.auth_user_groups,public.auth_group,public.access_control_projectaccess,
    public.projects_project,public.projects_worknode,public.purchasing_receiptline,
    public.purchasing_receiptevidence,public.purchasing_purchaseline,public.purchasing_purchaseevidence,
    public.purchasing_matchallocation TO ml_append;
GRANT SELECT(id,is_active) ON public.auth_user TO ml_append;
GRANT SELECT(id,name,identity_kind,active) ON public.projects_party TO ml_append;
GRANT INSERT ON public.ml_event TO ml_append;

-- The two numbered source keys and the original belong to the signed
-- commissioning, never to browser-supplied form fields.
CREATE FUNCTION public.ml_sources(s jsonb) RETURNS jsonb LANGUAGE sql STABLE
SET search_path=pg_catalog AS $$
    SELECT jsonb_agg(jsonb_build_object(
        'line',pin->>'line','purchase_id',l.id,'receipt_id',a.id,
        'purchase',p.document_reference,'receipt',r.document_reference,
        'coverage',a.coverage_reference,'unit',l.unit,'item',l.item_code,
        'ordered',l.quantity::text,'accepted',a.accepted::text,'available',cap.qty::text,
        'price',l.unit_price::text,'file',pin->>'file','sha',pin->>'sha',
        'proof_ok',coalesce(encode(sha256(f.body),'hex')=pin->>'sha',false)
    ) ORDER BY n)
    FROM jsonb_array_elements(s->'sources') WITH ORDINALITY AS pins(pin,n)
    JOIN public.purchasing_receiptline a ON a.id=(pin->>'receipt')::uuid
    JOIN public.purchasing_receiptevidence r ON r.id=a.receipt_id
    JOIN public.purchasing_purchaseline l ON l.id=a.purchase_line_id AND l.id=(pin->>'purchase')::uuid
    JOIN public.purchasing_purchaseevidence p ON p.id=l.purchase_id AND r.purchase_id=p.id
    JOIN public.projects_worknode w ON w.id=l.work_node_id AND w.project_id=p.project_id
    LEFT JOIN public.ml_file f ON f.id=a.id
    CROSS JOIN LATERAL (
        SELECT greatest(0,least(a.accepted-coalesce(sum(m.quantity) FILTER (WHERE m.receipt_line_id=a.id),0),
                                l.quantity-coalesce(sum(m.quantity),0)))::numeric(20,4) qty
        FROM public.purchasing_matchallocation m
        JOIN public.purchasing_receiptline t ON t.id=m.receipt_line_id WHERE t.purchase_line_id=l.id
    ) cap
    WHERE p.project_id=(s->>'project')::uuid AND p.supplier_id=(s->>'supplier')::uuid
      AND p.route='DIRECT' AND p.currency='EGP' AND l.kind='SERVICE'
      AND w.id=(s->>'node')::uuid AND w.status='ACTIVE' AND a.unit=l.unit
      AND a.accepted>0 AND a.service_effect_id IS NULL
      AND NOT EXISTS (SELECT FROM public.purchasing_receiptline other
                      WHERE other.purchase_line_id=l.id AND other.service_effect_id IS NOT NULL);
$$;
REVOKE ALL ON FUNCTION public.ml_sources FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ml_sources TO ml_append;

-- NUMERIC only. An exact partial quantity is compared to its own extension.
CREATE FUNCTION public.ml_compare(src jsonb, vals jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE
    result jsonb := '[]'; i int; row_data jsonb; item jsonb;
    q numeric; price numeric; net numeric; expected numeric; problem text;
BEGIN
    IF jsonb_array_length(vals) IS DISTINCT FROM 2 THEN RAISE invalid_parameter_value; END IF;
    FOR i IN 0..1 LOOP
        row_data := src->i;
        item := vals->i;
        IF (item->>'line') IS DISTINCT FROM (row_data->>'line')
           OR NOT coalesce((item->>'qty') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
              AND (item->>'price') ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
              AND (item->>'net') ~ '^[0-9]{1,18}([.][0-9]{1,2})?$',false)
        THEN RAISE invalid_parameter_value; END IF;
        q := (item->>'qty')::numeric;
        price := (item->>'price')::numeric;
        net := (item->>'net')::numeric;
        expected := q*(row_data->>'price')::numeric;
        problem := CASE
            WHEN NOT (row_data->>'proof_ok')::boolean THEN 'دليل القبول غير متاح أو تغير'
            WHEN q<=0 OR q>(row_data->>'available')::numeric THEN 'الكمية خارج المتاح'
            WHEN q*price<>net THEN 'صافي البند لا يساوي الكمية في السعر'
            WHEN price<>(row_data->>'price')::numeric THEN 'سعر مختلف عن المصدر يحتاج تصحيحًا أو إثباتًا'
            ELSE '' END;
        result := result || jsonb_build_array(jsonb_build_object(
            'line',item->>'line','qty',q::text,'price',price::text,'net',net::text,
            'expected',expected::text,'difference',(net-expected)::text,'problem',problem));
    END LOOP;
    RETURN result;
END $$;
REVOKE ALL ON FUNCTION public.ml_compare FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ml_compare TO ml_append;

CREATE FUNCTION public.ml_review(s jsonb, employee integer, cmd text, ver integer, seen text,
                                  replay uuid, data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    doc uuid := (s->>'invoice')::uuid;
    project_key uuid := (s->>'project')::uuid;
    manager boolean := employee=(s->>'manager')::int;
    prior public.ml_event;
    last_event public.ml_event;
    source jsonb; evidence jsonb; items jsonb; request_body jsonb;
    version_now integer; fingerprint text; next_state text; file_id uuid;
    original_ok boolean; stale boolean; supplier text; note text := '';
BEGIN
    IF session_user<>'ml_web' OR current_database() !~ '^erp_ml_[0-9a-f]{12}$'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR current_setting('server_version_num')::int/10000<>18
       OR current_setting('transaction_isolation')<>'read committed'
       OR cmd IS NULL OR cmd NOT IN ('read','file','save','send','return','review')
    THEN RAISE insufficient_privilege; END IF;

    -- No state read before serialization. Read committed refreshes the next
    -- statement after a competing revision, scope change or ACL writer.
    IF cmd NOT IN ('read','file') THEN
        PERFORM pg_advisory_xact_lock(hashtextextended(doc::text,115));
    ELSE
        PERFORM pg_advisory_xact_lock_shared(hashtextextended(doc::text,115));
    END IF;
    PERFORM public.ml_lock();
    SELECT party.name INTO supplier FROM public.ml_scope c
    JOIN public.projects_project p ON p.id=project_key AND p.status='ACTIVE'
    JOIN public.projects_party party ON party.id=(s->>'supplier')::uuid
        AND party.active AND party.identity_kind='EXTERNAL'
    JOIN public.access_control_projectaccess a ON a.project_id=p.id AND a.active AND a.user_id=employee
    JOIN public.auth_user u ON u.id=employee AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group r ON r.id=g.group_id AND r.name='ERP_EMPLOYEE'
    WHERE c.binding=s AND c.expires>clock_timestamp() AND s->>'database'=current_database()
        AND (s->>'oid')::oid=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND ((employee=(s->>'preparer')::int AND a.role='OPERATOR') OR (manager AND a.role='MANAGER'));
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;

    SELECT * INTO last_event FROM public.ml_event WHERE invoice=doc ORDER BY revision DESC LIMIT 1;
    version_now := coalesce(last_event.revision,0);
    IF manager AND coalesce(last_event.state,'') NOT IN ('SENT','REVIEWED')
       AND cmd NOT IN ('return','review') THEN RAISE insufficient_privilege; END IF;
    source := public.ml_sources(s);
    IF jsonb_array_length(source) IS DISTINCT FROM 2
       OR source->0->>'purchase_id'=source->1->>'purchase_id'
       OR source->0->>'line'=source->1->>'line'
    THEN RAISE insufficient_privilege; END IF;
    original_ok := EXISTS (SELECT FROM public.ml_file WHERE id=doc AND encode(sha256(body),'hex')=s->>'sha');
    evidence := jsonb_build_object('binding',s,'sources',source,'original_ok',original_ok);
    fingerprint := encode(sha256(convert_to(evidence::text,'UTF8')),'hex');
    stale := version_now>0 AND last_event.evidence<>evidence;

    IF cmd='read' THEN
        RETURN jsonb_build_object('version',version_now,'state',coalesce(last_event.state,'NEW'),
            'manager',manager,'supplier',supplier,'sources',source,'items',last_event.items,
            'note',last_event.note,'original_ok',original_ok,'stale',stale,'digest',fingerprint);
    END IF;
    IF seen IS DISTINCT FROM fingerprint THEN RAISE serialization_failure; END IF;
    IF cmd='file' THEN
        IF ver IS DISTINCT FROM version_now THEN RAISE insufficient_privilege; END IF;
        file_id := CASE data->>'slot' WHEN 'original' THEN doc
            WHEN '1' THEN (source->0->>'receipt_id')::uuid WHEN '2' THEN (source->1->>'receipt_id')::uuid END;
        IF file_id IS NULL OR (file_id=doc AND NOT original_ok)
           OR (file_id<>doc AND NOT EXISTS (SELECT FROM jsonb_array_elements(source) x
               WHERE (x->>'receipt_id')::uuid=file_id AND (x->>'proof_ok')::boolean))
        THEN RAISE insufficient_privilege; END IF;
        RETURN (SELECT to_jsonb(encode(body,'hex')) FROM public.ml_file WHERE id=file_id);
    END IF;

    IF manager<>(cmd IN ('return','review')) OR replay IS NULL THEN RAISE insufficient_privilege; END IF;
    request_body := jsonb_build_array(cmd,ver,seen,data);
    SELECT * INTO prior FROM public.ml_event WHERE request_key=replay;
    IF FOUND THEN
        IF prior.actor<>employee OR prior.invoice<>doc THEN RAISE insufficient_privilege; END IF;
        IF prior.request<>request_body OR prior.revision<>version_now THEN RAISE serialization_failure; END IF;
        RETURN to_jsonb(version_now);
    END IF;
    IF ver IS DISTINCT FROM version_now THEN RAISE serialization_failure; END IF;
    IF cmd='save' AND coalesce(last_event.state,'NEW') IN ('NEW','DRAFT','RETURNED') THEN
        items := public.ml_compare(source,data);
        next_state := 'DRAFT';
    ELSIF cmd='return' AND last_event.state='SENT' THEN
        note := btrim(coalesce(data->>'note',''));
        IF length(note) NOT BETWEEN 1 AND 240 THEN RAISE invalid_parameter_value; END IF;
        items := last_event.items;
        evidence := last_event.evidence;
        next_state := 'RETURNED';
    ELSIF (cmd='send' AND last_event.state='DRAFT') OR (cmd='review' AND last_event.state='SENT') THEN
        IF stale OR NOT original_ok THEN RAISE serialization_failure; END IF;
        items := public.ml_compare(source,last_event.items);
        IF items<>last_event.items OR EXISTS (SELECT FROM jsonb_array_elements(items) x WHERE x->>'problem'<>'')
        THEN RAISE check_violation; END IF;
        next_state := CASE cmd WHEN 'review' THEN 'REVIEWED' ELSE 'SENT' END;
    ELSE
        RAISE serialization_failure;
    END IF;
    INSERT INTO public.ml_event(invoice,revision,actor,state,request_key,request,evidence,items,note)
    VALUES(doc,version_now+1,employee,next_state,replay,request_body,evidence,items,note);
    RETURN to_jsonb(version_now+1);
END $$;
ALTER FUNCTION public.ml_review OWNER TO ml_append;
REVOKE ALL ON FUNCTION public.ml_review FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.ml_review TO ml_web;

-- One disposable PG18 database provisioned alongside the unmodified SU lab.
DO $$
BEGIN
    IF current_database() !~ '^erp_su_[a-f0-9]{12}$'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port() <> 5432
       OR current_setting('server_version_num')::int / 10000 <> 18
       OR session_user <> pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.inventory_stockissue)
       OR NOT EXISTS (SELECT FROM public.su_scope WHERE db_oid =
                      (SELECT oid FROM pg_database WHERE datname=current_database()))
    THEN RAISE EXCEPTION 'New local ST/SU lab required'; END IF;
END $$;

CREATE SCHEMA st;
REVOKE ALL ON SCHEMA st FROM PUBLIC;
CREATE ROLE st_reader NOLOGIN;
CREATE ROLE st_sender NOLOGIN;
CREATE ROLE st_receiver NOLOGIN;
GRANT USAGE ON SCHEMA st TO st_reader, st_sender, st_receiver, st_web;

CREATE TABLE st.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    sender_active boolean NOT NULL, receiver_active boolean NOT NULL
);

-- The issued header is the immutable pending request. Completion is derived
-- from its single receipt, never an edit to that request or an SU movement.
CREATE TABLE st.document (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    number text GENERATED ALWAYS AS ('ST-' || id::text) STORED UNIQUE,
    version uuid NOT NULL DEFAULT gen_random_uuid(),
    request_key uuid UNIQUE NOT NULL,
    binding jsonb NOT NULL,
    sender integer NOT NULL REFERENCES public.auth_user(id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    quantity numeric(14,4) NOT NULL CHECK (quantity > 0 AND quantity < 1e10),
    UNIQUE(id, version, quantity)
);
CREATE TABLE st.confirmation (
    document_id uuid PRIMARY KEY,
    version uuid NOT NULL,
    quantity numeric(14,4) NOT NULL,
    request_key uuid UNIQUE NOT NULL,
    receiver integer NOT NULL REFERENCES public.auth_user(id),
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(document_id,version,quantity) REFERENCES st.document(id,version,quantity)
);
CREATE TABLE st.leg (
    document_id uuid NOT NULL REFERENCES st.confirmation(document_id),
    balance_id uuid NOT NULL REFERENCES public.inventory_stocklocationbalance(id),
    direction text NOT NULL,
    delta numeric(14,4) NOT NULL,
    PRIMARY KEY(document_id,direction),
    UNIQUE(document_id,balance_id),
    CHECK ((direction='OUT' AND delta<0) OR (direction='IN' AND delta>0))
);

CREATE FUNCTION st.immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'Immutable ST record' USING ERRCODE='23514';
END $$;
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON st.document
    FOR EACH ROW EXECUTE FUNCTION st.immutable();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON st.leg
    FOR EACH ROW EXECUTE FUNCTION st.immutable();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON st.confirmation
    FOR EACH ROW EXECUTE FUNCTION st.immutable();

GRANT SELECT ON st.anchor, st.document, st.confirmation, public.su_scope TO st_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO st_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO st_reader;
GRANT SELECT(id,name) ON public.auth_group TO st_reader;
GRANT SELECT(user_id,project_id,active,role) ON public.access_control_projectaccess TO st_reader;
GRANT SELECT(id,status,name) ON public.projects_project TO st_reader;
GRANT SELECT(id,active) ON public.projects_party TO st_reader;
GRANT SELECT(id,active,name,base_unit) ON public.inventory_material TO st_reader;
GRANT SELECT(id,active,name) ON public.inventory_warehouse TO st_reader;
GRANT SELECT ON public.inventory_stocklocationbalance,public.inventory_valuationpool TO st_reader;
GRANT SELECT ON st.document TO st_sender,st_receiver;
GRANT INSERT ON st.document TO st_sender;
GRANT SELECT,INSERT ON st.confirmation TO st_receiver;
GRANT INSERT ON st.leg TO st_receiver;
GRANT SELECT(id,quantity),UPDATE(quantity) ON public.inventory_stocklocationbalance TO st_receiver;

-- One snapshot for actor, assignment, actual ordered pair and SU balance set.
-- Only the requesting party's current right is needed, even on replay.
CREATE FUNCTION st.context(s jsonb, actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object(
        'role',CASE WHEN u.id=(s->>'sender')::int THEN 'sender' ELSE 'receiver' END,
        'project_name',p.name,'material_name',m.name,'unit',m.base_unit,
        'source_name',wa.name,'destination_name',wb.name,
        'current_quantity',CASE WHEN u.id=(s->>'sender')::int THEN a.quantity::text ELSE b.quantity::text END
    )
    FROM st.anchor t
    JOIN public.auth_user u ON u.id=actor AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group r ON r.id=g.group_id AND r.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess ac ON ac.user_id=u.id AND ac.active AND ac.role='OPERATOR'
    JOIN public.projects_project p ON p.id=ac.project_id AND p.status='ACTIVE'
    JOIN public.inventory_valuationpool v ON v.project_id=p.id AND v.status='ACTIVE' AND v.scope_type='PROJECT_STOCK'
    JOIN public.inventory_material m ON m.id=v.material_id AND m.active
    JOIN public.projects_party o ON o.id=v.owner_id AND o.active
    JOIN public.inventory_stocklocationbalance a ON a.pool_id=v.id AND a.stock_state='AVAILABLE'
    JOIN public.inventory_stocklocationbalance b ON b.pool_id=v.id AND b.stock_state='AVAILABLE'
    JOIN public.inventory_warehouse wa ON wa.id=a.warehouse_id AND wa.active
    JOIN public.inventory_warehouse wb ON wb.id=b.warehouse_id AND wb.active
    JOIN public.su_scope su ON su.project=p.id AND su.db_oid=(s->>'oid')::oid
    WHERE current_setting('transaction_isolation')='read committed'
      AND session_user='st_web' AND session_user=s->>'role' AND current_database()=s->>'database'
      AND current_database() ~ '^erp_su_[a-f0-9]{12}$' AND host(inet_server_addr())='127.0.0.1'
      AND inet_server_port()=5432 AND current_setting('server_version_num')::int/10000=18
      AND su.db_oid=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND t.binding=s AND t.expires>clock_timestamp() AND (s->>'nonce')::uuid IS NOT NULL
      AND (s->>'sender')::int<>(s->>'receiver')::int
      AND ((u.id=(s->>'sender')::int AND t.sender_active)
        OR (u.id=(s->>'receiver')::int AND t.receiver_active))
      AND p.id=(s->>'project')::uuid AND v.id=(s->>'pool')::uuid
      AND o.id=(s->>'owner')::uuid AND m.id=(s->>'material')::uuid
      AND a.id=(s->>'src')::uuid AND b.id=(s->>'dst')::uuid AND s->>'state'='AVAILABLE'
      AND wa.id=(s->>'warehouse_a')::uuid AND wb.id=(s->>'warehouse_b')::uuid AND wa.id<>wb.id
      AND su.pins=jsonb_build_object(a.id::text,jsonb_build_array(v.id,o.id,m.id,wa.id),
                                    b.id::text,jsonb_build_array(v.id,o.id,m.id,wb.id))
$$;
ALTER FUNCTION st.context OWNER TO st_reader;

CREATE FUNCTION st.read_scope(s jsonb, actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    WITH permitted AS MATERIALIZED (SELECT st.context(s, actor) AS ctx)
    SELECT ctx || jsonb_build_object('documents', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'id',d.id,'number',d.number,'version',d.version,'quantity',d.quantity::text,
            'sender',d.sender,'created_at',d.created_at,'receiver',c.receiver,'confirmed_at',c.confirmed_at,
            'status',CASE WHEN c.document_id IS NULL THEN 'PENDING_RECEIPT' ELSE 'COMPLETED' END
        ) ORDER BY d.created_at DESC,d.id)
        FROM st.document d LEFT JOIN st.confirmation c ON c.document_id=d.id
        WHERE d.binding=s
    ), '[]'::jsonb))
    FROM permitted WHERE ctx IS NOT NULL
$$;
ALTER FUNCTION st.read_scope OWNER TO st_reader;

-- Lock-only helper, inaccessible to web roles. Neither the sender nor the
-- receiver needs UPDATE rights on documents, assignments or reference data.
CREATE FUNCTION st.fence(s jsonb, doc uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF doc IS NOT NULL THEN
        PERFORM id FROM st.document WHERE id=doc AND binding=s FOR UPDATE;
        IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
        PERFORM id FROM public.inventory_stocklocationbalance
          WHERE id IN ((s->>'src')::uuid,(s->>'dst')::uuid) ORDER BY id FOR UPDATE;
    ELSE
        PERFORM id FROM public.inventory_stocklocationbalance
          WHERE id IN ((s->>'src')::uuid,(s->>'dst')::uuid) ORDER BY id FOR SHARE;
    END IF;
    PERFORM singleton FROM st.anchor WHERE binding=s FOR SHARE;
    IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
    PERFORM singleton FROM public.su_scope FOR SHARE;
    PERFORM public.erp_lock_authorization();
    PERFORM id FROM public.projects_project WHERE id=(s->>'project')::uuid FOR SHARE;
    PERFORM b.id FROM public.inventory_stocklocationbalance b
      JOIN public.inventory_valuationpool v ON v.id=b.pool_id
      JOIN public.inventory_material m ON m.id=v.material_id
      JOIN public.inventory_warehouse w ON w.id=b.warehouse_id
      JOIN public.projects_party o ON o.id=v.owner_id
      WHERE b.id IN ((s->>'src')::uuid,(s->>'dst')::uuid) ORDER BY b.id FOR SHARE OF v,m,w,o;
END $$;

CREATE FUNCTION st.send(s jsonb, actor integer, k uuid, amount numeric) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    ctx jsonb;
    prior st.document;
    result uuid;
BEGIN
    IF st.context(s,actor)->>'role' IS DISTINCT FROM 'sender' OR k IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('st-send:'||k::text,0));
    PERFORM st.fence(s,NULL);
    ctx := st.context(s,actor);
    IF ctx->>'role' IS DISTINCT FROM 'sender' THEN RAISE insufficient_privilege; END IF;
    IF amount IS NULL OR amount<=0 OR amount>=1e10 OR scale(amount)>4 THEN RAISE check_violation; END IF;
    SELECT * INTO prior FROM st.document WHERE request_key=k;
    IF FOUND THEN
        IF prior.binding<>s OR prior.sender<>actor THEN RAISE insufficient_privilege; END IF;
        IF prior.quantity<>amount THEN RAISE unique_violation; END IF;
        RETURN prior.id;
    END IF;
    IF (ctx->>'current_quantity')::numeric < amount THEN RAISE check_violation; END IF;
    INSERT INTO st.document(request_key,binding,sender,quantity) VALUES(k,s,actor,amount)
        RETURNING id INTO result;
    RETURN result;
END $$;
ALTER FUNCTION st.send OWNER TO st_sender;

CREATE FUNCTION st.confirm(s jsonb, actor integer, k uuid, doc uuid, ver uuid, amount numeric) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    d st.document;
    prior st.confirmation;
    src uuid;
    dst uuid;
BEGIN
    IF st.context(s,actor)->>'role' IS DISTINCT FROM 'receiver' OR k IS NULL OR doc IS NULL
    THEN RAISE insufficient_privilege; END IF;
    PERFORM st.fence(s,doc);
    -- Fresh statements under READ COMMITTED, after all lock waits.
    IF st.context(s,actor)->>'role' IS DISTINCT FROM 'receiver' THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO d FROM st.document WHERE id=doc AND binding=s;
    IF NOT FOUND OR d.sender=actor THEN RAISE insufficient_privilege; END IF;
    IF d.version IS DISTINCT FROM ver OR d.quantity IS DISTINCT FROM amount OR scale(amount)>4
    THEN RAISE unique_violation; END IF;
    SELECT * INTO prior FROM st.confirmation WHERE document_id=doc OR request_key=k;
    IF FOUND THEN
        IF prior.document_id<>doc OR prior.request_key<>k OR prior.receiver<>actor
        THEN RAISE unique_violation; END IF;
        RETURN doc;
    END IF;

    src := (d.binding->>'src')::uuid;
    dst := (d.binding->>'dst')::uuid;
    INSERT INTO st.confirmation(document_id,version,quantity,request_key,receiver)
        VALUES(d.id,d.version,d.quantity,k,actor);
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity-d.quantity
        WHERE id=src AND quantity>=d.quantity;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO st.leg(document_id,balance_id,direction,delta) VALUES(d.id,src,'OUT',-d.quantity);
    UPDATE public.inventory_stocklocationbalance SET quantity=quantity+d.quantity
        WHERE id=dst AND quantity+d.quantity<1e10;
    IF NOT FOUND THEN RAISE check_violation; END IF;
    INSERT INTO st.leg(document_id,balance_id,direction,delta) VALUES(d.id,dst,'IN',d.quantity);
    RETURN doc;
END $$;
ALTER FUNCTION st.confirm OWNER TO st_receiver;

REVOKE ALL ON ALL TABLES IN SCHEMA st FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA st FROM PUBLIC;
GRANT EXECUTE ON FUNCTION st.context(jsonb,integer),st.fence(jsonb,uuid) TO st_sender,st_receiver;
GRANT EXECUTE ON FUNCTION st.read_scope(jsonb,integer),st.send(jsonb,integer,uuid,numeric),
    st.confirm(jsonb,integer,uuid,uuid,uuid,numeric) TO st_web;

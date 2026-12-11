-- Installed once inside the isolated runner's provisioning transaction only.
DO $$
BEGIN
    IF current_database() !~ '^erp_su_[a-f0-9]{12}$'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR current_setting('server_version_num')::int / 10000 <> 18
       OR session_user <> pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.inventory_stockissue) THEN
        RAISE EXCEPTION 'Empty disposable SU fixture required';
    END IF;
END $$;

CREATE TABLE public.su_scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    db_oid oid NOT NULL, nonce uuid NOT NULL, expires timestamptz NOT NULL,
    project uuid NOT NULL, node uuid NOT NULL, employee integer NOT NULL, manager integer NOT NULL,
    pins jsonb NOT NULL, CHECK (employee <> manager)
);
CREATE TABLE public.su_request (
    request_key uuid PRIMARY KEY, issue uuid UNIQUE NOT NULL REFERENCES public.inventory_stockissue(id),
    balances uuid[] NOT NULL, quantities numeric[] NOT NULL
);
REVOKE ALL ON public.su_scope, public.su_request FROM PUBLIC;
GRANT SELECT ON public.su_scope TO su_review;
GRANT SELECT(issue, balances, quantities) ON public.su_request TO su_review;

-- A lock-only helper. No UPDATE on stock/reference rows is delegated to the
-- draft function's owner. Take the authorization fence AFTER balance waits.
CREATE FUNCTION public.su_fence() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog AS $$
DECLARE s public.su_scope;
BEGIN
    SELECT * INTO STRICT s FROM public.su_scope FOR SHARE;
    PERFORM b.id FROM public.inventory_stocklocationbalance b
    WHERE s.pins ? b.id::text ORDER BY b.id FOR SHARE;
    PERFORM public.erp_lock_authorization();
    PERFORM p.id FROM public.projects_project p WHERE p.id=s.project FOR SHARE;
    PERFORM n.id FROM public.projects_worknode n WHERE n.id=s.node FOR SHARE;
    PERFORM b.id FROM public.inventory_stocklocationbalance b
      JOIN public.inventory_valuationpool p ON p.id=b.pool_id
      JOIN public.inventory_material m ON m.id=p.material_id
      JOIN public.inventory_warehouse w ON w.id=b.warehouse_id
      JOIN public.projects_party o ON o.id=p.owner_id
      WHERE s.pins ? b.id::text ORDER BY b.id FOR SHARE OF p,m,w,o;
END $$;
REVOKE ALL ON FUNCTION public.su_fence() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.su_fence() TO su_review, su_insert;

-- NOLOGIN owner. The existing line trigger SELECTs the header FOR SHARE,
-- requiring UPDATE on one column. reverses_id is constrained to NULL (#13).
GRANT SELECT ON public.su_scope, public.su_request, public.inventory_stockissue,
    public.inventory_stockissueline, public.inventory_stocklocationbalance,
    public.inventory_valuationpool, public.projects_worknode, public.projects_project,
    public.access_control_projectaccess, public.auth_user_groups, public.auth_group TO su_insert;
GRANT SELECT(id, is_active) ON public.auth_user TO su_insert;
GRANT SELECT(id, active) ON public.projects_party, public.inventory_material, public.inventory_warehouse TO su_insert;
GRANT INSERT ON public.su_request, public.inventory_stockissue, public.inventory_stockissueline TO su_insert;
GRANT UPDATE(reverses_id) ON public.inventory_stockissue TO su_insert;

CREATE FUNCTION public.su_draft(token uuid, expected_pins jsonb, actor integer, project_id_in uuid, node_in uuid,
                                k uuid, ids uuid[], amounts numeric[])
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    s public.su_scope;
    previous public.su_request;
    result uuid;
BEGIN
    IF session_user <> 'su_writer' OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR current_setting('server_version_num')::int / 10000 <> 18
       OR current_database() !~ '^erp_su_[a-f0-9]{12}$'
       OR k IS NULL OR cardinality(ids) IS NULL OR cardinality(ids) NOT BETWEEN 1 AND 2
       OR array_dims(ids) IS DISTINCT FROM array_dims(amounts)
       OR array_ndims(ids)<>1 OR array_lower(ids,1)<>1
       OR EXISTS (SELECT FROM unnest(amounts) q WHERE q IS NULL OR q<=0 OR q>=1e10 OR scale(q)>4)
    THEN RAISE insufficient_privilege; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('su:'||k::text,0));
    PERFORM public.su_fence();
    SELECT * INTO s FROM public.su_scope c
    WHERE c.db_oid=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND c.nonce=token AND c.pins=expected_pins AND c.expires>clock_timestamp() AND c.employee=actor
      AND c.project=project_id_in AND c.node=node_in;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.auth_user u
        JOIN public.auth_user_groups g ON g.user_id=u.id
        JOIN public.auth_group r ON r.id=g.group_id AND r.name='ERP_EMPLOYEE'
        JOIN public.access_control_projectaccess a ON a.user_id=u.id
        JOIN public.projects_project p ON p.id=a.project_id
        JOIN public.projects_worknode n ON n.project_id=p.id
        WHERE u.id=actor AND u.is_active AND a.active AND a.role='OPERATOR'
          AND p.id=s.project AND p.status='ACTIVE' AND n.id=s.node
          AND n.status='ACTIVE' AND n.node_type IN ('ITEM','ACTIVITY_1','ACTIVITY_2')
    ) THEN RAISE insufficient_privilege; END IF;
    IF EXISTS (SELECT FROM unnest(ids) i WHERE i IS NULL OR NOT (s.pins ? i::text))
       OR (SELECT count(*) FROM public.inventory_stocklocationbalance b
           JOIN public.inventory_valuationpool p ON p.id=b.pool_id
           JOIN public.inventory_material m ON m.id=p.material_id AND m.active
           JOIN public.inventory_warehouse w ON w.id=b.warehouse_id AND w.active
           JOIN public.projects_party o ON o.id=p.owner_id AND o.active
           WHERE b.stock_state='AVAILABLE' AND p.status='ACTIVE'
             AND p.project_id=s.project AND p.scope_type='PROJECT_STOCK'
             AND s.pins->(b.id::text)=jsonb_build_array(p.id,p.owner_id,p.material_id,b.warehouse_id)
       ) <> (SELECT count(*) FROM jsonb_object_keys(s.pins))
    THEN RAISE insufficient_privilege; END IF;

    SELECT * INTO previous FROM public.su_request WHERE request_key=k;
    IF FOUND THEN
        IF EXISTS (SELECT FROM unnest(previous.balances) i WHERE NOT (s.pins ? i::text))
           OR NOT EXISTS (
            SELECT FROM public.inventory_stockissue h
            WHERE h.id=previous.issue AND h.created_by_id=actor AND h.project_id=s.project
              AND h.work_node_id=s.node AND h.document_no='SU-'||h.id::text
              AND h.status IN ('DRAFT','APPROVED')
              AND (SELECT array_agg(l.line_no ORDER BY l.line_no) FROM public.inventory_stockissueline l
                   WHERE l.issue_id=h.id)=ARRAY(SELECT generate_series(1,cardinality(previous.balances)))
              AND (SELECT array_agg(l.balance_id ORDER BY l.line_no) FROM public.inventory_stockissueline l
                   WHERE l.issue_id=h.id)=previous.balances
              AND (SELECT array_agg(l.qty ORDER BY l.line_no) FROM public.inventory_stockissueline l
                   WHERE l.issue_id=h.id)=previous.quantities
        ) THEN RAISE insufficient_privilege; END IF;
        IF previous.balances<>ids OR previous.quantities<>amounts THEN RAISE unique_violation; END IF;
        RETURN previous.issue;
    END IF;
    IF EXISTS (SELECT FROM unnest(ids,amounts) t(id,q)
               JOIN public.inventory_stocklocationbalance b ON b.id=t.id
               GROUP BY b.id,b.quantity HAVING sum(t.q)>b.quantity)
    THEN RAISE check_violation; END IF;

    result := gen_random_uuid();
    INSERT INTO public.inventory_stockissue(id,project_id,document_no,work_node_id,status,created_by_id)
    VALUES(result,s.project,'SU-'||result::text,s.node,'DRAFT',actor);
    INSERT INTO public.inventory_stockissueline(id,issue_id,balance_id,qty,line_no)
    SELECT gen_random_uuid(),result,i,q,n FROM unnest(ids,amounts) WITH ORDINALITY AS lines(i,q,n);
    INSERT INTO public.su_request VALUES(k,result,ids,amounts);
    RETURN result;
END $$;
ALTER FUNCTION public.su_draft OWNER TO su_insert;
REVOKE ALL ON FUNCTION public.su_draft FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.su_draft TO su_writer;

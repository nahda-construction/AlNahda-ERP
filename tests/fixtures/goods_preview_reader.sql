-- Only installed after the original #90 fixture and never by application migrations.
CREATE TABLE goods_witness_test.reader (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 scope jsonb NOT NULL,
 token_digest bytea NOT NULL,
 expires_at timestamptz NOT NULL
);
CREATE FUNCTION goods_witness_test.read_preview(token text,actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE reader goods_witness_test.reader%ROWTYPE; src jsonb; result jsonb;
BEGIN
 SELECT * INTO reader FROM goods_witness_test.reader WHERE singleton;
 src:=reader.scope->'source';
 IF NOT FOUND OR reader.expires_at<=clock_timestamp()
    OR sha256(convert_to(token,'UTF8')) IS DISTINCT FROM reader.token_digest
    OR actor IS DISTINCT FROM (reader.scope->>'employee')::integer
    OR current_database() !~ '^test_erp_goodswitness_[a-f0-9]{12}$'
    OR session_user !~ '^erp_goodsread_[a-f0-9]{10}$'
    OR session_user IS DISTINCT FROM reader.scope->>'role'
    OR current_database() IS DISTINCT FROM reader.scope->>'database'
    OR (SELECT oid::bigint FROM pg_database WHERE datname=current_database()) IS DISTINCT FROM (reader.scope->>'oid')::bigint
    OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
    OR inet_server_port() IS DISTINCT FROM (reader.scope->>'port')::integer
    OR current_setting('server_version_num')::int/10000<>18
    OR EXISTS (SELECT FROM pg_roles WHERE rolname=reader.scope->>'retired_recorder' AND rolcanlogin)
 THEN RAISE EXCEPTION 'Uncommissioned GOODS reader' USING ERRCODE='42501'; END IF;

 SELECT jsonb_build_object('project',pr.code,'owner',o.name,'warehouse',wh.name,'unit',r.unit,
      'reference',r.coverage_reference,'purchased',pl.quantity::text,'received',r.received::text,
      'accepted',r.accepted::text,'rejected',r.rejected::text,
      'pending',(r.received-r.accepted-r.rejected)::text) INTO result
 FROM goods_witness_test.witness w
 JOIN public.purchasing_receiptline r ON r.id=w.source_line AND r.id=(src->>'line')::uuid
 JOIN public.purchasing_receiptevidence rh ON rh.id=r.receipt_id
 JOIN public.purchasing_purchaseline pl ON pl.id=r.purchase_line_id AND pl.kind='GOODS'
 JOIN public.purchasing_purchaseevidence pe ON pe.id=pl.purchase_id AND pe.id=rh.purchase_id
 JOIN public.projects_project pr ON pr.id=pe.project_id AND pr.id=(src->>'project')::uuid AND pr.status='ACTIVE'
 JOIN public.auth_user u ON u.id=actor AND u.is_active
 JOIN public.auth_user_groups m ON m.user_id=u.id
 JOIN public.auth_group g ON g.id=m.group_id AND g.name='ERP_EMPLOYEE'
 JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.project_id=pr.id AND a.active AND a.role='VIEWER'
 JOIN public.inventory_valuationpool pool ON pool.id=(src->>'pool')::uuid AND pool.project_id=pr.id
      AND pool.scope_type='PROJECT_STOCK' AND pool.status='ACTIVE'
 JOIN public.projects_party o ON o.id=pool.owner_id AND o.id=(src->>'owner')::uuid AND o.active
 JOIN public.inventory_material mat ON mat.id=pool.material_id AND mat.id=(src->>'material')::uuid
      AND mat.active AND mat.code=pl.item_code AND mat.base_unit=pl.unit
 JOIN public.inventory_warehouse wh ON wh.id=(src->>'warehouse')::uuid AND wh.active
 WHERE w.id=(reader.scope->>'witness')::uuid AND w.evidence @> src AND r.service_effect_id IS NULL
   AND r.unit=pl.unit AND r.unit=src->>'unit'
   AND w.evidence @> jsonb_build_object('purchase_line',pl.id,'receipt',rh.id,
      'coverage_reference',r.coverage_reference,'received',r.received::text,'accepted',r.accepted::text,
      'rejected',r.rejected::text,'remaining',(r.received-r.accepted-r.rejected)::text)
   AND w.fingerprint=encode(sha256(convert_to(w.evidence::text,'UTF8')),'hex')
   AND EXISTS (SELECT FROM public.inventory_stocklocationbalance b WHERE b.pool_id=pool.id AND b.warehouse_id=wh.id);
 RETURN result;
END $$;
REVOKE ALL ON FUNCTION goods_witness_test.read_preview(text,integer) FROM PUBLIC;

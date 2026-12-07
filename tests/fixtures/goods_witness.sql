-- Test-only schema. Never install into an application or shared database.
DO $$
BEGIN
    IF current_database() !~ '^test_erp_goodswitness_[a-f0-9]{12}$'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR current_setting('server_version_num')::integer / 10000 <> 18 THEN
        RAISE EXCEPTION 'Disposable loopback PostgreSQL 18 fixture required' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE SCHEMA goods_witness_test;
REVOKE ALL ON SCHEMA goods_witness_test FROM PUBLIC;

CREATE TABLE goods_witness_test.admission (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    scope jsonb NOT NULL,
    token_digest bytea NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE TABLE goods_witness_test.witness (
    source_line uuid PRIMARY KEY,
    id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    evidence jsonb NOT NULL,
    fingerprint text NOT NULL
);

CREATE FUNCTION goods_witness_test.record(token text, actor_id bigint, requested_source jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
    permit goods_witness_test.admission%ROWTYPE;
    saved goods_witness_test.witness%ROWTYPE;
    evidence_data jsonb;
    evidence_hash text;
    source_scope jsonb;
BEGIN
    SELECT * INTO permit FROM goods_witness_test.admission WHERE singleton FOR UPDATE;
    source_scope := permit.scope->'source';
    IF NOT FOUND OR permit.expires_at <= clock_timestamp()
       OR sha256(convert_to(token, 'UTF8')) IS DISTINCT FROM permit.token_digest
       OR actor_id IS DISTINCT FROM (permit.scope->>'actor')::bigint
       OR requested_source IS DISTINCT FROM source_scope
       OR session_user IS DISTINCT FROM permit.scope->>'role'
       OR current_database() IS DISTINCT FROM permit.scope->>'database'
       OR (SELECT oid::bigint FROM pg_database WHERE datname=current_database())
           IS DISTINCT FROM (permit.scope->>'oid')::bigint
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR inet_server_port() IS DISTINCT FROM (permit.scope->>'port')::integer
       OR current_setting('server_version_num')::integer / 10000 <> 18
       OR NOT EXISTS (
           SELECT FROM public.auth_user employee
           JOIN public.auth_user_groups membership ON membership.user_id = employee.id
           JOIN public.auth_group employee_group ON employee_group.id = membership.group_id
           WHERE employee.id = actor_id AND employee.username = permit.scope->>'username'
             AND employee.is_active AND employee_group.name = 'ERP_EMPLOYEE'
       ) THEN
        RAISE EXCEPTION 'Goods witness outside synthetic admission' USING ERRCODE = '42501';
    END IF;

    SELECT source_scope || jsonb_build_object(
        'purchase_line', item.id, 'receipt', header.id, 'coverage_reference', receipt.coverage_reference,
        'received', receipt.received::text, 'accepted', receipt.accepted::text,
        'rejected', receipt.rejected::text,
        'remaining', (receipt.received - receipt.accepted - receipt.rejected)::text
    ) INTO evidence_data
    FROM public.purchasing_receiptline receipt
    JOIN public.purchasing_receiptevidence header ON header.id = receipt.receipt_id
    JOIN public.purchasing_purchaseline item ON item.id = receipt.purchase_line_id
    JOIN public.purchasing_purchaseevidence purchase ON purchase.id = item.purchase_id
    JOIN public.inventory_valuationpool pool ON pool.id = (source_scope->>'pool')::uuid
    JOIN public.inventory_stocklocationbalance balance ON balance.pool_id = pool.id
    JOIN public.inventory_material material ON material.id = pool.material_id
    JOIN public.inventory_warehouse warehouse ON warehouse.id = balance.warehouse_id
    JOIN public.projects_party owner ON owner.id = pool.owner_id
    WHERE receipt.id = (source_scope->>'line')::uuid AND header.purchase_id = purchase.id
      AND item.kind = 'GOODS' AND receipt.service_effect_id IS NULL
      AND purchase.project_id = (source_scope->>'project')::uuid
      AND item.unit = receipt.unit AND receipt.unit = source_scope->>'unit'
      AND material.active AND material.id = (source_scope->>'material')::uuid
      AND material.code = item.item_code AND material.base_unit = item.unit
      AND warehouse.active AND warehouse.id = (source_scope->>'warehouse')::uuid
      AND pool.status = 'ACTIVE' AND owner.active AND owner.id = (source_scope->>'owner')::uuid
      AND (pool.project_id = purchase.project_id OR (
          pool.scope_type = 'GENERAL_COMPANY' AND pool.owner_id = (source_scope->>'company')::uuid
      ))
      AND EXISTS (
          SELECT FROM public.projects_party company
          WHERE company.id = (source_scope->>'company')::uuid
            AND company.identity_kind = 'COMPANY' AND company.active
      );

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Goods source is inconsistent with synthetic admission' USING ERRCODE = '22023';
    END IF;
    evidence_hash := encode(sha256(convert_to(evidence_data::text, 'UTF8')), 'hex');
    SELECT * INTO saved FROM goods_witness_test.witness WHERE source_line = (source_scope->>'line')::uuid;
    IF FOUND THEN
        IF saved.fingerprint IS DISTINCT FROM evidence_hash
           OR saved.evidence IS DISTINCT FROM evidence_data THEN
            RAISE EXCEPTION 'Goods source fingerprint conflict' USING ERRCODE = '22023';
        END IF;
    ELSE
        INSERT INTO goods_witness_test.witness(source_line, evidence, fingerprint)
        VALUES ((source_scope->>'line')::uuid, evidence_data, evidence_hash) RETURNING * INTO saved;
    END IF;
    RETURN jsonb_build_object('id', saved.id, 'fingerprint', saved.fingerprint, 'evidence', saved.evidence);
END
$$;

REVOKE ALL ON FUNCTION goods_witness_test.record(text,bigint,jsonb) FROM PUBLIC;

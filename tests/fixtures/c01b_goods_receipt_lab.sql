-- Fixture only. The caller installs this after checking a new empty PG18 lab.
DO $$
BEGIN
    IF current_database() !~ '^erp_gr_[a-f0-9]{12}$'
       OR current_setting('server_version_num')::int/10000<>18
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
       OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
       OR EXISTS (SELECT FROM public.purchasing_supplierinvoice)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE SCHEMA gr;
REVOKE ALL ON SCHEMA gr FROM PUBLIC;
CREATE TABLE gr.commission (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL, active boolean NOT NULL
);
CREATE TABLE gr.route (
    purchase uuid PRIMARY KEY REFERENCES public.purchasing_purchaseevidence,
    approval text, manager int REFERENCES public.auth_user, approved_on date,
    reason text, original bytea, digest text, direct_line uuid REFERENCES public.purchasing_purchaseline,
    CHECK ((approval IS NOT NULL AND btrim(approval)<>'' AND manager IS NOT NULL AND approved_on IS NOT NULL
            AND reason IS NULL AND original IS NULL AND digest IS NULL AND direct_line IS NULL)
        OR (approval IS NULL AND manager IS NULL AND approved_on IS NULL AND reason IS NOT NULL
            AND btrim(reason)<>'' AND original IS NOT NULL AND direct_line IS NOT NULL AND digest IS NOT NULL
            AND encode(sha256(original),'hex')=digest))
);
CREATE TABLE gr.document (
    receipt uuid PRIMARY KEY REFERENCES public.purchasing_receiptevidence,
    recorded_on date NOT NULL
);
CREATE TABLE gr.revision (
    receipt uuid REFERENCES gr.document, version int CHECK(version>0), parent int,
    manifest jsonb NOT NULL, body bytea NOT NULL, digest text NOT NULL,
    PRIMARY KEY(receipt,version), FOREIGN KEY(receipt,parent) REFERENCES gr.revision(receipt,version),
    CHECK ((version=1 AND parent IS NULL) OR (version>1 AND parent IS NOT NULL AND parent<version)),
    CHECK (encode(sha256(body),'hex')=digest AND substring(body FROM 1 FOR 5)=decode('255044462d','hex'))
);
CREATE TABLE gr.effective (
    receipt uuid PRIMARY KEY, version int NOT NULL,
    FOREIGN KEY(receipt,version) REFERENCES gr.revision(receipt,version)
);
CREATE TABLE gr.allowed_line (
    line uuid PRIMARY KEY REFERENCES public.purchasing_purchaseline
);
CREATE TABLE gr.allowed_row (
    id uuid PRIMARY KEY REFERENCES public.purchasing_receiptline, receipt uuid NOT NULL, version int NOT NULL,
    FOREIGN KEY(receipt,version) REFERENCES gr.revision(receipt,version)
);
CREATE TRIGGER immutable_version BEFORE UPDATE OR DELETE ON gr.revision
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER immutable_document BEFORE UPDATE OR DELETE ON gr.document
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();
CREATE TRIGGER immutable_route BEFORE UPDATE OR DELETE ON gr.route
FOR EACH ROW EXECUTE FUNCTION public.purch_freeze_source();

GRANT USAGE ON SCHEMA gr TO gr_reader,gr_web;
GRANT SELECT ON ALL TABLES IN SCHEMA gr TO gr_reader;
GRANT SELECT ON public.purchasing_purchaseevidence,public.purchasing_purchaseline,
    public.purchasing_receiptevidence,public.purchasing_receiptline,
    public.projects_project,public.access_control_projectaccess,public.auth_user_groups,
    public.auth_group TO gr_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO gr_reader;

-- One statement snapshot. Authorization and version joins cannot remove
-- receipt rows from the input to the sums, or multiply them.
CREATE FUNCTION gr.read_receipts(s jsonb, employee int, project_key uuid, target uuid,
                                  file_receipt uuid, file_version int, file_hash text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
WITH actor AS MATERIALIZED (
    SELECT p.id,p.name FROM gr.commission c
    JOIN public.projects_project p ON p.id=project_key AND p.status='ACTIVE'
    JOIN public.auth_user u ON u.id=employee AND u.is_active
    JOIN public.auth_user_groups m ON m.user_id=u.id
    JOIN public.auth_group g ON g.id=m.group_id AND g.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.project_id=p.id
      AND a.active AND a.role='VIEWER'
    WHERE c.binding=s AND c.active AND c.expires>statement_timestamp()
      AND p.id=(s->>'project')::uuid AND employee=(s->>'accountant')::int
      AND session_user='gr_web' AND current_database()=s->>'database'
      AND current_database() ~ '^erp_gr_[a-f0-9]{12}$'
      AND (SELECT oid FROM pg_database WHERE datname=current_database())=(s->>'oid')::oid
      AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
      AND current_setting('server_version_num')::int/10000=18
), raw AS MATERIALIZED (
    SELECT a.id,a.purchase_line_id AS line,a.receipt_id AS receipt,a.coverage_reference AS coverage,
           a.received,a.accepted,a.rejected,a.received-a.accepted-a.rejected AS pending,
           a.unit,l.unit AS required_unit,l.purchase_id AS purchase,
           jsonb_build_array(l.purchase_id,l.id,a.receipt_id,a.id,a.coverage_reference) AS identity
    FROM public.purchasing_receiptline a
    JOIN public.purchasing_purchaseline l ON l.id=a.purchase_line_id
    JOIN public.purchasing_purchaseevidence p ON p.id=l.purchase_id
    WHERE p.project_id=project_key
), totals AS MATERIALIZED (
    SELECT line,count(*) AS n,sum(received) AS received,sum(accepted) AS accepted,
           sum(rejected) AS rejected,sum(pending) AS pending,bool_and(unit=required_unit) AS units_ok
    FROM raw GROUP BY line
), permitted AS MATERIALIZED (
    SELECT l.id AS line,l.number,l.item_code,l.unit,l.quantity,p.id AS purchase,p.document_reference,
           p.route,r.approval,r.approved_on,r.reason,r.digest,actor.name
    FROM actor JOIN public.purchasing_purchaseevidence p ON p.project_id=actor.id
    JOIN public.purchasing_purchaseline l ON l.purchase_id=p.id AND l.kind='GOODS'
    JOIN gr.allowed_line ok ON ok.line=l.id
    JOIN gr.route r ON r.purchase=p.id
    WHERE p.supplier_id=(s->>'supplier')::uuid AND (
        (p.route='FORMAL' AND r.approval IS NOT NULL AND r.manager=(s->>'manager')::int
         AND p.id=(s->>'formal')::uuid)
        OR (p.route='DIRECT' AND r.reason IS NOT NULL AND r.direct_line=l.id AND p.id=(s->>'direct')::uuid
            AND NOT EXISTS (SELECT FROM public.purchasing_purchaseline z WHERE z.purchase_id=p.id AND z.id<>l.id))
    )
), visible AS MATERIALIZED (
    SELECT a.*,r.document_reference,d.recorded_on,v.version,v.digest
    FROM raw a JOIN permitted l ON l.line=a.line
    JOIN public.purchasing_receiptevidence r ON r.id=a.receipt AND r.purchase_id=a.purchase
    JOIN gr.document d ON d.receipt=r.id
    JOIN gr.effective e ON e.receipt=r.id
    JOIN gr.revision v ON v.receipt=e.receipt AND v.version=e.version
    JOIN gr.allowed_row ok ON ok.id=a.id AND ok.receipt=r.id AND ok.version=e.version
    WHERE v.manifest->(a.id::text)=a.identity AND encode(sha256(v.body),'hex')=v.digest
), downloadable AS MATERIALIZED (
    -- Exact equality in both directions. A shared PDF is indivisible.
    SELECT v.receipt,v.version,v.digest
    FROM gr.effective e JOIN gr.revision v USING(receipt,version)
    WHERE v.manifest=(SELECT jsonb_object_agg(x.id::text,x.identity) FROM visible x WHERE x.receipt=v.receipt)
      AND NOT EXISTS (SELECT FROM public.purchasing_receiptline z WHERE z.receipt_id=v.receipt
          AND NOT EXISTS (SELECT FROM visible x WHERE x.id=z.id AND x.unit=x.required_unit))
), documents AS (
    SELECT x.line,x.receipt,x.document_reference,x.recorded_on,x.version,f.digest,
           count(*) AS n,jsonb_agg(jsonb_build_object(
              'coverage',x.coverage,'unit',x.unit,'received',trim_scale(x.received)::text,
              'accepted',trim_scale(x.accepted)::text,'rejected',trim_scale(x.rejected)::text,
              'pending',trim_scale(x.pending)::text) ORDER BY x.id) AS rows
    FROM visible x LEFT JOIN downloadable f USING(receipt,version)
    GROUP BY x.line,x.receipt,x.document_reference,x.recorded_on,x.version,f.digest
), summary AS (
    SELECT line,sum(n) AS n,jsonb_agg(jsonb_build_object('id',receipt,'ref',document_reference,
        'day',recorded_on,'version',version,'digest',digest,'rows',rows) ORDER BY recorded_on,receipt) AS docs
    FROM documents GROUP BY line
), output AS (
    SELECT p.*,d.docs,
        CASE WHEN t.units_ok AND d.n=t.n AND t.received<=p.quantity THEN jsonb_build_object(
            'received',trim_scale(t.received)::text,'accepted',trim_scale(t.accepted)::text,
            'rejected',trim_scale(t.rejected)::text,'pending',trim_scale(t.pending)::text,
            'remaining',trim_scale(p.quantity-t.received)::text)
        END AS totals,
        (t.units_ok AND d.n=t.n AND t.received>p.quantity) AS excess
    FROM permitted p LEFT JOIN totals t ON t.line=p.line LEFT JOIN summary d ON d.line=p.line
)
SELECT CASE
    WHEN file_hash IS NULL THEN
        (SELECT jsonb_agg(jsonb_build_object('line',line,'project',name,'ref',document_reference,
            'route',route,'approval',approval,'approved_on',approved_on,'reason',reason,'digest',digest,
            'number',number,'item',item_code,'unit',unit,'ordered',trim_scale(quantity)::text,
            'receipts',docs,'totals',totals,'excess',coalesce(excess,false))
            ORDER BY document_reference,number) FROM output WHERE target IS NULL OR line=target)
    WHEN file_receipt IS NULL THEN
        (SELECT to_jsonb(encode(r.original,'hex')) FROM permitted p JOIN gr.route r ON r.purchase=p.purchase
         WHERE p.line=target AND p.route='DIRECT' AND file_version IS NULL AND r.digest=file_hash
           AND encode(sha256(r.original),'hex')=file_hash)
    ELSE
        (SELECT to_jsonb(encode(v.body,'hex')) FROM downloadable f JOIN gr.revision v USING(receipt,version)
         WHERE f.receipt=file_receipt AND f.version=file_version AND f.digest=file_hash
           AND EXISTS (SELECT FROM visible x WHERE x.receipt=f.receipt AND x.line=target))
END
$$;
ALTER FUNCTION gr.read_receipts OWNER TO gr_reader;
REVOKE ALL ON FUNCTION gr.read_receipts FROM PUBLIC;
GRANT EXECUTE ON FUNCTION gr.read_receipts TO gr_web;

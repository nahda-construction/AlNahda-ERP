-- Disposable extension installed by the fixture owner after the unmodified ST/SU scripts.
DO $$
BEGIN
    IF current_database() !~ '^erp_su_[a-f0-9]{12}$'
       OR current_setting('cluster_name') <> 'nahda-c02a-' || right(current_database(),12)
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port() <> 5432
       OR current_setting('server_version_num')::int/10000 <> 18
       OR NOT EXISTS (SELECT FROM pg_database d JOIN public.su_scope s ON s.db_oid=d.oid
                      WHERE d.datname=current_database() AND session_user=pg_get_userbyid(d.datdba)
                      AND s.expires>clock_timestamp())
       OR EXISTS (SELECT FROM public.inventory_stockmovement)
       OR EXISTS (SELECT FROM st.document)
    THEN RAISE EXCEPTION 'Fresh named local SU/ST fixture required'; END IF;
END $$;

CREATE SCHEMA v03;
REVOKE ALL ON SCHEMA v03 FROM PUBLIC;
CREATE ROLE v03_bridge NOLOGIN NOINHERIT;

CREATE VIEW v03.location AS
SELECT b.id AS balance,b.pool_id AS pool,b.quantity,
       jsonb_build_object('pool',p.id,'scope',p.scope_type,'project',p.project_id,'owner',p.owner_id,
           'material',p.material_id,'method',m.valuation_method,'unit',m.base_unit,
           'currency','EGP','warehouse',b.warehouse_id,'balance',b.id) AS identity
FROM public.inventory_stocklocationbalance b
JOIN public.inventory_valuationpool p ON p.id=b.pool_id
JOIN public.inventory_material m ON m.id=p.material_id;

-- One synthetic source document per opening. Parts describe original cost,
-- never a mutable quantity balance. Their physical source is the native movement.
CREATE TABLE v03.origin (
    movement uuid PRIMARY KEY REFERENCES public.inventory_stockmovement,
    request_key uuid NOT NULL UNIQUE,
    document uuid NOT NULL UNIQUE,
    balance uuid NOT NULL UNIQUE REFERENCES public.inventory_stocklocationbalance,
    source jsonb NOT NULL,
    digest text NOT NULL CHECK(digest=encode(sha256(convert_to(source::text,'UTF8')),'hex'))
);
CREATE TABLE v03.part (
    id uuid PRIMARY KEY,
    movement uuid NOT NULL REFERENCES v03.origin,
    units numeric(14,4) NOT NULL CHECK(units>0),
    price numeric(20,4) NOT NULL CHECK(price>=0),
    direct numeric(20,4) NOT NULL CHECK(direct>=0),
    discount numeric(20,4) NOT NULL CHECK(discount>=0),
    recoverable_tax numeric(20,4) NOT NULL CHECK(recoverable_tax>=0),
    overhead numeric(20,4) NOT NULL CHECK(overhead>=0),
    cost numeric(30,2) GENERATED ALWAYS AS (round(units*(price+direct-discount),2)) STORED,
    CHECK(price+direct>=discount)
);
CREATE TABLE v03.custody (
    piece uuid PRIMARY KEY REFERENCES v03.part,
    balance uuid NOT NULL REFERENCES public.inventory_stocklocationbalance
);

CREATE FUNCTION v03.capture() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    m public.inventory_stockmovement;
    site v03.location;
    method text;
BEGIN
    -- No retrospective coverage of a committed opening, including an
    -- opening in a Django savepoint that committed in an earlier transaction.
    SELECT x.* INTO m FROM public.inventory_stockmovement x
        WHERE x.id=NEW.movement AND x.balance_id=NEW.balance AND x.event_kind='OPENING'
          AND pg_xact_status(x.xmin::text::xid8)='in progress';
    SELECT * INTO STRICT site FROM v03.location WHERE balance=NEW.balance;
    method := site.identity->>'method';
    IF m.id IS NULL OR site.quantity<>m.signed_qty OR method NOT IN ('MWA','SPECIFIC')
       OR NEW.source->'identity' IS DISTINCT FROM site.identity
       OR NEW.source->>'document' IS DISTINCT FROM NEW.document::text
       OR NEW.source->>'quantity' IS DISTINCT FROM m.signed_qty::text
    THEN RAISE check_violation; END IF;
    -- Reject excess precision before any typmod can silently round it.
    IF EXISTS (SELECT FROM jsonb_array_elements(NEW.source->'parts') AS parts(part)
        CROSS JOIN LATERAL jsonb_each(parts.part - 'id') AS field(k,val)
        WHERE jsonb_typeof(val)<>'number' OR scale(val::text::numeric)>4)
    THEN RAISE check_violation; END IF;
    INSERT INTO v03.part(id,movement,units,price,direct,discount,recoverable_tax,overhead)
    SELECT id,NEW.movement,units,price,direct,discount,recoverable_tax,overhead
    FROM jsonb_to_recordset(NEW.source->'parts') AS r(id uuid,units numeric,price numeric,
        direct numeric,discount numeric,recoverable_tax numeric,overhead numeric);
    IF (SELECT sum(units)=m.signed_qty AND
            CASE WHEN method='SPECIFIC' THEN bool_and(units=1) ELSE count(*)=1 END
        FROM v03.part WHERE movement=m.id) IS NOT TRUE
    THEN RAISE check_violation; END IF;
    IF method='SPECIFIC' THEN
        INSERT INTO v03.custody SELECT id,NEW.balance FROM v03.part WHERE movement=m.id;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER capture AFTER INSERT ON v03.origin FOR EACH ROW EXECUTE FUNCTION v03.capture();

CREATE TABLE v03.plan (
    document uuid PRIMARY KEY REFERENCES st.document,
    version uuid NOT NULL,
    request_key uuid NOT NULL UNIQUE,
    binding jsonb NOT NULL,
    origins uuid[] NOT NULL,
    pieces uuid[] NOT NULL
);
CREATE TABLE v03.link (
    document uuid PRIMARY KEY REFERENCES v03.plan,
    confirmation uuid NOT NULL UNIQUE REFERENCES st.confirmation(request_key)
);
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['origin','part','plan','link'] LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON v03.%I
            FOR EACH ROW EXECUTE FUNCTION st.immutable()',tab);
    END LOOP;
END $$;

-- Always read quantities from SU. Every native movement and every ST leg
-- must have proof. Missing coverage invalidates the entire pool's value.
CREATE VIEW v03.stock AS
WITH sites AS (
    SELECT l.pool,sum(l.quantity) AS qty,
        bool_and(l.quantity=coalesce((SELECT sum(m.signed_qty) FROM public.inventory_stockmovement m
                                    WHERE m.balance_id=l.balance),0)
                    +coalesce((SELECT sum(g.delta) FROM st.leg g WHERE g.balance_id=l.balance),0)
            AND NOT EXISTS (SELECT FROM public.inventory_stockmovement m
                LEFT JOIN v03.origin o ON o.movement=m.id
                WHERE m.balance_id=l.balance AND (o.movement IS NULL OR o.source->'identity'<>l.identity))
            AND NOT EXISTS (SELECT FROM st.leg g LEFT JOIN v03.link k ON k.document=g.document_id
                WHERE g.balance_id=l.balance AND k.document IS NULL)
            AND (l.identity->>'method'<>'SPECIFIC' OR l.quantity=(
                SELECT count(*) FROM v03.custody c WHERE c.balance=l.balance))) AS covered
    FROM v03.location l GROUP BY l.pool
), costs AS (
    SELECT l.pool,array_agg(o.movement ORDER BY o.movement) AS origins,
           sum((SELECT sum(p.cost) FROM v03.part p WHERE p.movement=o.movement)) AS total
    FROM v03.origin o JOIN v03.location l ON l.balance=o.balance GROUP BY l.pool
)
SELECT s.pool,s.qty,c.origins,m.valuation_method AS method,
       CASE WHEN s.covered THEN c.total END AS total,
       CASE WHEN s.covered AND m.valuation_method='MWA' THEN round(c.total/nullif(s.qty,0),4) END AS average
FROM sites s LEFT JOIN costs c ON c.pool=s.pool
JOIN public.inventory_valuationpool p ON p.id=s.pool
JOIN public.inventory_material m ON m.id=p.material_id;

-- Administrator only. Serialize with the document, never lock custody here.
CREATE FUNCTION v03.pin() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE d st.document; stock v03.stock;
BEGIN
    SELECT * INTO d FROM st.document WHERE id=NEW.document FOR UPDATE;
    SELECT * INTO stock FROM v03.stock WHERE pool=(d.binding->>'pool')::uuid;
    IF d.id IS NULL OR d.version<>NEW.version OR NEW.binding<>d.binding OR stock.total IS NULL
       OR EXISTS (SELECT FROM st.confirmation WHERE document_id=d.id)
       OR (stock.method='MWA' AND cardinality(NEW.pieces)<>0)
       OR (stock.method='SPECIFIC' AND (cardinality(NEW.pieces)<>d.quantity OR
           (SELECT count(*) FROM v03.part WHERE id=ANY(NEW.pieces)
                AND movement=ANY(stock.origins))<>d.quantity))
    THEN RAISE check_violation; END IF;
    NEW.origins := stock.origins;
    RETURN NEW;
END $$;
CREATE TRIGGER pin BEFORE INSERT ON v03.plan FOR EACH ROW EXECUTE FUNCTION v03.pin();

GRANT USAGE ON SCHEMA v03,st TO v03_bridge;
GRANT SELECT ON st.confirmation,st.leg,v03.plan,v03.part,v03.custody,v03.stock TO v03_bridge;
GRANT UPDATE(balance) ON v03.custody TO v03_bridge;
GRANT INSERT ON v03.link TO v03_bridge;

CREATE FUNCTION v03.arrived() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    p v03.plan;
    src uuid;
    dst uuid;
    stock v03.stock;
BEGIN
    SELECT * INTO p FROM v03.plan WHERE document=NEW.document_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    src := (p.binding->>'src')::uuid;
    dst := (p.binding->>'dst')::uuid;
    IF session_user<>'st_web' OR NEW.balance_id<>dst OR NOT EXISTS (
        SELECT FROM st.confirmation c JOIN st.leg a ON a.document_id=c.document_id
        JOIN st.leg b ON b.document_id=c.document_id
        WHERE c.document_id=p.document AND c.version=p.version AND c.request_key=p.request_key
          AND c.receiver=(p.binding->>'receiver')::integer AND c.quantity=NEW.delta
          AND a.direction='OUT' AND a.balance_id=src AND a.delta=-c.quantity
          AND b.direction='IN' AND b.balance_id=dst AND b.delta=c.quantity)
    THEN RAISE unique_violation; END IF;

    IF cardinality(p.pieces)>0 THEN
        PERFORM piece FROM v03.custody WHERE piece=ANY(p.pieces) ORDER BY piece FOR UPDATE;
        -- New statement after any wait. Identity, origin and current site
        -- must still agree before advancing the selected individual pieces.
        IF (SELECT count(*) FROM v03.custody c JOIN v03.part a ON a.id=c.piece
            WHERE c.piece=ANY(p.pieces) AND c.balance=src AND a.movement=ANY(p.origins)
              AND a.units=1 AND a.cost IS NOT NULL)<>NEW.delta
        THEN RAISE check_violation; END IF;
        UPDATE v03.custody SET balance=dst WHERE piece=ANY(p.pieces);
    END IF;
    INSERT INTO v03.link VALUES(p.document,p.request_key);
    SELECT * INTO stock FROM v03.stock WHERE pool=(p.binding->>'pool')::uuid;
    IF stock.total IS NULL OR stock.origins IS DISTINCT FROM p.origins
    THEN RAISE check_violation; END IF;
    RETURN NULL;
END $$;
ALTER FUNCTION v03.arrived OWNER TO v03_bridge;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA v03 FROM PUBLIC;
CREATE TRIGGER v03_in AFTER INSERT ON st.leg FOR EACH ROW
    WHEN (NEW.direction='IN') EXECUTE FUNCTION v03.arrived();

-- One temporary cluster, pre-provisioned by the runner. No ordinary migration.
DO $$
BEGIN
    IF current_database() !~ '^erp_oc_[a-f0-9]{12}$'
       OR current_setting('cluster_name') <> 'nahda-oc-'||right(current_database(),12)
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' OR inet_server_port()<>5432
       OR current_setting('server_version_num')::int/10000<>18
       OR NOT EXISTS (SELECT FROM pg_database WHERE datname=current_database()
                      AND pg_get_userbyid(datdba)=session_user AND session_user='erp_synthetic')
       OR EXISTS (SELECT FROM public.accounting_ledgerposting)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE ROLE oc_bridge NOLOGIN NOINHERIT;
CREATE SCHEMA oc;
REVOKE ALL ON SCHEMA oc FROM PUBLIC;
GRANT USAGE ON SCHEMA oc TO oc_bridge,oc_web;

CREATE TABLE oc.origin (
    id uuid PRIMARY KEY, company uuid NOT NULL REFERENCES public.projects_party,
    project uuid NOT NULL REFERENCES public.projects_project,
    cutoff uuid NOT NULL REFERENCES public.accounting_analysiscutoff,
    kind text NOT NULL CHECK(kind='OPENING'), reference text UNIQUE NOT NULL CHECK(btrim(reference)<>''),
    part text NOT NULL CHECK(part='ALL'), revision integer NOT NULL CHECK(revision>0),
    observed timestamptz NOT NULL, currency text NOT NULL CHECK(currency='EGP'),
    singleton boolean UNIQUE DEFAULT true CHECK(singleton) NOT NULL,
    UNIQUE(company,kind,id,part)
);

-- The fixture's typed control assignment, not new values of #31 Account.control_kind.
CREATE TABLE oc.member (
    code text PRIMARY KEY, book text NOT NULL CHECK(book IN
        ('CASH','BANK','CUSTOMER','SUPPLIER','CONTRACTOR','EMPLOYEE','CUSTODY','ADVANCE','STOCK')),
    account uuid NOT NULL REFERENCES public.accounting_account,
    center uuid NOT NULL REFERENCES public.accounting_costcenter,
    scope text NOT NULL, party uuid REFERENCES public.projects_party,
    employee integer REFERENCES public.auth_user, pool uuid REFERENCES public.inventory_valuationpool,
    piece text, instrument text,
    CHECK ((party IS NOT NULL)=(book IN ('CUSTOMER','SUPPLIER','CONTRACTOR'))),
    CHECK ((employee IS NOT NULL)=(book IN ('EMPLOYEE','CUSTODY','ADVANCE'))),
    CHECK ((pool IS NOT NULL)=(book='STOCK')),
    CHECK ((instrument IS NOT NULL)=(book IN ('CASH','BANK','CUSTODY','ADVANCE'))),
    CHECK (piece IS NULL OR pool IS NOT NULL),
    UNIQUE NULLS NOT DISTINCT (book,party,employee,pool,piece,instrument)
);

-- Independent opening details, auxiliary confirmations and GL opening statement.
CREATE TABLE oc.detail (
    ref text PRIMARY KEY, member text NOT NULL REFERENCES oc.member,
    dimensions jsonb NOT NULL, amount numeric(18,2) NOT NULL
);
CREATE TABLE oc.confirmation (
    ref text PRIMARY KEY, member text UNIQUE NOT NULL REFERENCES oc.member,
    dimensions jsonb NOT NULL, amount numeric(18,2) NOT NULL
);
CREATE TABLE oc.gl (
    ref text PRIMARY KEY, account uuid UNIQUE NOT NULL REFERENCES public.accounting_account,
    header jsonb NOT NULL, amount numeric(18,2) NOT NULL
);

CREATE VIEW oc.bounds AS
SELECT o.*, w.closed,
    jsonb_build_object('company',o.company,'cutoff',o.cutoff,'window',w.id,'currency',o.currency,
        'start',c.starts_on,'end',c.ends_on,'day',c.ends_on-1) AS header
FROM oc.origin o
JOIN public.projects_party p ON p.id=o.company AND p.active AND p.identity_kind='COMPANY'
JOIN public.accounting_analysiscutoff c ON c.id=o.cutoff AND c.company_id=o.company AND c.sealed
JOIN public.accounting_analysiswindow w ON w.id=c.window_id AND w.company_id=o.company
    AND (w.starts_on,w.ends_on)=(c.starts_on,c.ends_on)
WHERE (o.observed AT TIME ZONE 'Africa/Cairo')::date=c.ends_on-1 AND o.observed<=c.captured_at;

CREATE VIEW oc.targets AS
SELECT m.code,m.book,m.account,a.code AS account_code,
    b.header || jsonb_build_object('book',m.book,'account',m.account,'center',m.center,
        'scope',m.scope,'project',c.project_id,'party',m.party,'employee',m.employee,
        'instrument',m.instrument,'pool',m.pool,'owner',v.owner_id,'material',v.material_id,
        'method',i.valuation_method,'piece',m.piece) AS dimensions
FROM oc.member m JOIN oc.bounds b ON true
JOIN public.projects_project j ON j.id=b.project AND j.status='ACTIVE'
JOIN public.accounting_account a ON a.company_id=b.company AND a.active AND a.posting
JOIN public.accounting_costcenter c ON c.company_id=b.company AND c.active
LEFT JOIN public.inventory_valuationpool v ON v.id=m.pool
LEFT JOIN public.inventory_material i ON i.id=v.material_id
WHERE a.id=m.account AND c.id=m.center AND c.kind=m.scope
    AND (c.kind<>'PROJECT' OR c.project_id=b.project)
    AND ((m.book='SUPPLIER')=(a.control_kind='SUPPLIER'))
    AND (m.book<>'SUPPLIER' OR EXISTS (SELECT FROM public.accounting_supplierenrollment suppl
         WHERE suppl.company_id=b.company AND suppl.party_id=m.party AND suppl.active))
    AND (m.party IS NULL OR EXISTS (SELECT FROM public.projects_party
         WHERE id=m.party AND active AND identity_kind='EXTERNAL'))
    AND (m.employee IS NULL OR EXISTS (SELECT FROM public.auth_user WHERE id=m.employee AND is_active))
    AND (m.pool IS NULL OR (v.status='ACTIVE' AND i.active AND v.scope_type='PROJECT_STOCK'
         AND v.project_id=c.project_id AND (
             (v.owner_id=b.company AND a.code='SC') OR
             (v.owner_id=j.owner_party_id AND v.owner_id<>b.company AND a.code='SO'))
         AND ((i.valuation_method='SPECIFIC' AND btrim(m.piece)<>'')
           OR (i.valuation_method='MWA' AND m.piece IS NULL))));

-- Reconcile each member before rolling up by control account. No movements are read.
CREATE VIEW oc.membership AS
SELECT t.*, k.ref AS confirmation, k.amount AS expected, d.total, d.lines,
    CASE WHEN t.code IS NULL OR k.ref IS NULL OR d.lines IS NULL THEN 'MISSING'
         WHEN btrim(k.ref)='' OR NOT d.has_refs THEN 'REFERENCE'
         WHEN k.dimensions<>t.dimensions OR NOT d.aligned THEN 'DIMENSION'
         WHEN d.total<>k.amount THEN 'MEMBER_AMOUNT' END AS problem
FROM oc.member m LEFT JOIN oc.targets t ON t.code=m.code
LEFT JOIN oc.confirmation k ON k.member=m.code
LEFT JOIN LATERAL (
    SELECT sum(x.amount) AS total, bool_and(x.dimensions=t.dimensions) AS aligned,
           bool_and(btrim(x.ref)<>'') AS has_refs,
           jsonb_agg(to_jsonb(x) ORDER BY x.ref) AS lines
    FROM oc.detail x WHERE x.member=m.code
) d ON true;

CREATE VIEW oc.totals AS
SELECT g.ref,g.header,g.account,g.amount,t.total,t.account_code,
    CASE WHEN t.total IS NULL OR g.ref IS NULL THEN 'MISSING'
         WHEN btrim(g.ref)='' THEN 'REFERENCE'
         WHEN g.header IS DISTINCT FROM (SELECT header FROM oc.bounds) THEN 'DIMENSION'
         WHEN g.amount<>t.total THEN 'CONTROL_AMOUNT' END AS problem
FROM oc.gl g FULL JOIN (
    SELECT account,account_code,sum(total) AS total FROM oc.membership
    GROUP BY account,account_code
) t USING(account);

CREATE VIEW oc.preview AS
SELECT s.*,encode(sha256(convert_to(s.payload::text,'UTF8')),'hex') AS digest
FROM (
    SELECT b.closed,b.id,b.company,b.kind,b.part,b.revision,
        coalesce((SELECT min(problem) FROM oc.membership),(SELECT min(problem) FROM oc.totals),
            CASE WHEN (SELECT count(DISTINCT book) FROM oc.membership)<>9 THEN 'MISSING' END) AS problem,
        jsonb_build_object('source',(to_jsonb(b)-'closed') || jsonb_build_object(
                'observed',to_char(b.observed AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"')),
            'members',(SELECT jsonb_agg(to_jsonb(m) ORDER BY code) FROM oc.membership m),
            'gl',(SELECT jsonb_agg(to_jsonb(g) ORDER BY ref) FROM oc.totals g)) AS payload
    FROM oc.bounds b
) s;

CREATE TABLE oc.gate (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL, accepting boolean NOT NULL DEFAULT true,
    lock_only boolean NOT NULL DEFAULT true CHECK(lock_only)
);
CREATE TABLE oc.access (
    actor integer PRIMARY KEY REFERENCES public.auth_user,
    history boolean NOT NULL, prepare boolean NOT NULL
);
CREATE TABLE oc.incoming (
    request uuid PRIMARY KEY, channel text UNIQUE NOT NULL, actor integer UNIQUE NOT NULL REFERENCES oc.access,
    origin uuid NOT NULL REFERENCES oc.origin, revision integer NOT NULL, digest text NOT NULL,
    UNIQUE(request,actor,channel)
);
CREATE TABLE oc.batch (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company uuid NOT NULL, kind text NOT NULL, origin uuid NOT NULL, part text NOT NULL,
    effect text NOT NULL DEFAULT 'OPENING_PREVIEW' CHECK(effect='OPENING_PREVIEW'),
    UNIQUE(company,kind,origin,part,effect),
    FOREIGN KEY(company,kind,origin,part) REFERENCES oc.origin(company,kind,id,part),
    state text NOT NULL DEFAULT 'PREPARED' CHECK(state='PREPARED'),
    revision integer NOT NULL, digest text NOT NULL, payload jsonb NOT NULL,
    prepared_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE oc.link (
    request uuid PRIMARY KEY REFERENCES oc.incoming, batch uuid NOT NULL REFERENCES oc.batch,
    actor integer NOT NULL REFERENCES oc.access, channel text NOT NULL,
    FOREIGN KEY (request,actor,channel) REFERENCES oc.incoming(request,actor,channel)
);

GRANT SELECT ON ALL TABLES IN SCHEMA oc TO oc_bridge;
GRANT UPDATE(lock_only) ON oc.gate TO oc_bridge;
GRANT INSERT ON oc.batch,oc.link TO oc_bridge;
GRANT SELECT ON public.auth_permission,public.auth_user_user_permissions,public.auth_user_groups,
    public.auth_group_permissions,public.django_content_type,public.access_control_projectaccess,public.projects_project TO oc_bridge;
GRANT EXECUTE ON FUNCTION public.acc_lock_report_access(integer),public.acc_has_permission(integer,text) TO oc_bridge;

CREATE FUNCTION oc.opening(scope jsonb, who integer, action text, seen text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp SET timezone='UTC'
AS $$
DECLARE
    gate oc.gate;
    rights oc.access;
    event oc.incoming;
    src oc.preview;
    saved oc.batch;
BEGIN
    IF session_user<>'oc_web' OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
        OR current_setting('transaction_isolation')<>'read committed'
        OR scope->>'database' IS DISTINCT FROM current_database()
        OR current_setting('cluster_name')<>'nahda-oc-'||right(current_database(),12)
        OR NOT EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND oid::text=scope->>'oid')
    THEN RAISE insufficient_privilege; END IF;
    -- Setup changes to lab rights and source take the same gate first.
    SELECT * INTO STRICT gate FROM oc.gate FOR UPDATE;
    IF gate.binding IS DISTINCT FROM scope OR public.acc_lock_report_access(who) IS NOT TRUE
        OR gate.expires<=clock_timestamp()
        OR NOT public.acc_has_permission(who,'acc_company') OR public.acc_has_permission(who,'acc_post')
        OR NOT EXISTS (SELECT FROM public.access_control_projectaccess a
            JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
            WHERE a.active AND a.user_id=who AND a.project_id::text=scope->>'project' AND a.role='OPERATOR')
    THEN RAISE insufficient_privilege; END IF;

    SELECT * INTO rights FROM oc.access WHERE actor=who;
    SELECT * INTO saved FROM oc.batch WHERE origin::text=scope->>'origin' AND company::text=scope->>'company';
    IF action='history' AND rights.history IS TRUE AND saved.id IS NOT NULL THEN
        RETURN to_jsonb(saved);
    END IF;
    IF rights.prepare IS NOT TRUE OR NOT gate.accepting OR action NOT IN ('preview','prepare')
        OR action IS NULL OR NOT public.acc_has_permission(who,'acc_prepare')
    THEN RAISE insufficient_privilege; END IF;
    SELECT * INTO event FROM oc.incoming WHERE actor=who;
    SELECT * INTO src FROM oc.preview;
    IF src.id IS NULL OR src.closed OR event.origin IS DISTINCT FROM src.id
        OR src.id::text<>scope->>'origin' OR src.company::text<>scope->>'company'
        OR src.payload->'source'->>'project'<>scope->>'project'
    THEN RAISE insufficient_privilege; END IF;
    IF src.problem IS NOT NULL THEN RETURN jsonb_build_object('problem',src.problem); END IF;
    IF (event.revision,event.digest) IS DISTINCT FROM (src.revision,src.digest)
       OR src.digest IS DISTINCT FROM scope->>'digest'
       OR (saved.id IS NOT NULL AND (saved.digest,saved.revision) IS DISTINCT FROM (src.digest,src.revision))
       OR (action='prepare' AND seen IS DISTINCT FROM src.digest)
    THEN RETURN jsonb_build_object('problem','SOURCE_CHANGED'); END IF;
    IF action='preview' THEN
        RETURN jsonb_build_object('payload',src.payload,'digest',src.digest,'channel',event.channel);
    END IF;
    IF saved.id IS NULL THEN
        INSERT INTO oc.batch(company,kind,origin,part,revision,digest,payload)
        VALUES(src.company,src.kind,src.id,src.part,src.revision,src.digest,src.payload)
        RETURNING * INTO saved;
    END IF;
    IF NOT EXISTS (SELECT FROM oc.link WHERE request=event.request) THEN
        INSERT INTO oc.link VALUES(event.request,saved.id,who,event.channel);
    END IF;
    RETURN jsonb_build_object('id',saved.id);
END $$;
REVOKE ALL ON FUNCTION oc.opening FROM PUBLIC;
ALTER FUNCTION oc.opening OWNER TO oc_bridge;
GRANT EXECUTE ON FUNCTION oc.opening TO oc_web;

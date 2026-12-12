-- Only in the provisioning transaction of the disposable #51 database.
DO $$
BEGIN
    IF current_database() !~ '^erp_technical_history_[a-f0-9]{12}$'
        OR current_setting('server_version_num')::int/10000<>18
        OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
        OR session_user<>pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
        OR EXISTS (SELECT FROM public.contracts_synthetictechnicalhistorymeasurement)
    THEN RAISE insufficient_privilege; END IF;
END $$;

CREATE SCHEMA td;
REVOKE ALL ON SCHEMA td FROM PUBLIC;
-- No quantities or source copies. Only the operator can change the assignment.
CREATE TABLE td.anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    binding jsonb NOT NULL, expires timestamptz NOT NULL,
    preparer_active boolean NOT NULL, reviewer_active boolean NOT NULL
);
GRANT USAGE ON SCHEMA td TO td_reader,td_web;
GRANT SELECT ON td.anchor TO td_reader;
GRANT SELECT(id,project_id,execution_item_id,recorder_id,engineer_id,assignment_reference,version,unit)
    ON public.contracts_synthetictechnicalmeasureassignment TO td_reader;
GRANT SELECT(id,assignment_id,ordinal,predecessor_id,source,current,recorded_by_id,recorded_at,execution_document_date)
    ON public.contracts_synthetictechnicalhistorymeasurement TO td_reader;
GRANT SELECT(id,measurement_id,checked_by_id,checked_at)
    ON public.contracts_synthetictechnicalhistorycheck TO td_reader;
GRANT SELECT(id,is_active) ON public.auth_user TO td_reader;
GRANT SELECT(user_id,group_id) ON public.auth_user_groups TO td_reader;
GRANT SELECT(id,name) ON public.auth_group TO td_reader;
GRANT SELECT(user_id,project_id,role,active) ON public.access_control_projectaccess TO td_reader;
GRANT SELECT(id,name,status) ON public.projects_project TO td_reader;
GRANT SELECT(id,project_id,parent_id,code,name,status,node_type,unit) ON public.projects_worknode TO td_reader;

-- This predicate returns no source data; the signed binding is matched in
-- full, including the unique lab nonce, draft, subcontract revision and component.
CREATE FUNCTION td.bound(s jsonb) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM td.anchor t
        JOIN public.contracts_synthetictechnicalmeasureassignment a ON a.id=(s->>'assignment')::bigint
        JOIN public.projects_project p ON p.id=a.project_id AND p.status='ACTIVE'
        JOIN public.projects_worknode n ON n.id=a.execution_item_id AND n.project_id=p.id
        WHERE t.binding=s AND t.expires>statement_timestamp()
          AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
          AND current_database() ~ '^erp_technical_history_[a-f0-9]{12}$'
          AND current_database()=s->>'database' AND current_setting('server_version_num')::int/10000=18
          AND session_user='td_web' AND session_user=s->>'role'
          AND (SELECT oid FROM pg_database WHERE datname=current_database())=(s->>'oid')::oid
          AND p.id=(s->>'project')::uuid AND n.id=(s->>'item')::uuid
          AND n.status='ACTIVE' AND n.node_type='ITEM' AND n.unit=a.unit
          AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=n.id)
          AND a.assignment_reference=s->>'reference' AND a.version='SYN-LABOR-UP/v1'
          AND a.unit='m²' AND a.unit=s->>'unit'
          AND a.recorder_id=(s->>'preparer')::int AND a.engineer_id=(s->>'checker')::int
          AND (s->>'reviewer')::int NOT IN (a.recorder_id,a.engineer_id)
          AND EXISTS (SELECT FROM public.auth_user WHERE id=(s->>'reviewer')::int)
          AND (s->>'draft')::uuid IS NOT NULL
          AND btrim(s->>'subcontract')<>'' AND btrim(s->>'revision')<>'' AND btrim(s->>'component')<>''
    )
$$;
ALTER FUNCTION td.bound OWNER TO td_reader;
REVOKE ALL ON FUNCTION td.bound FROM PUBLIC;
GRANT EXECUTE ON FUNCTION td.bound TO td_web;

-- Single statement snapshot for role, binding and all committed pairs.
-- Only the requesting person's *draft* assignment must still be active.
CREATE FUNCTION td.read_draft(s jsonb, actor integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
WITH permitted AS MATERIALIZED (
    SELECT p.name,n.code,n.name AS item
    FROM td.anchor t JOIN public.projects_project p ON p.id=(s->>'project')::uuid
    JOIN public.projects_worknode n ON n.id=(s->>'item')::uuid
    JOIN public.auth_user u ON u.id=actor AND u.is_active
    JOIN public.auth_user_groups g ON g.user_id=u.id
    JOIN public.auth_group staff ON staff.id=g.group_id AND staff.name='ERP_EMPLOYEE'
    JOIN public.access_control_projectaccess a ON a.user_id=u.id AND a.project_id=p.id AND a.active
    WHERE td.bound(s)
      AND ((actor=(s->>'preparer')::int AND t.preparer_active AND a.role='OPERATOR')
        OR (actor=(s->>'reviewer')::int AND t.reviewer_active AND a.role='VIEWER'))
), pairs AS MATERIALIZED (
    SELECT m.id,m.ordinal,m.predecessor_id,m.source,m.current,m.recorded_at,m.execution_document_date,
           c.id AS check_id,c.checked_at,
           m.recorded_by_id=(s->>'preparer')::int AND c.checked_by_id=(s->>'checker')::int
           AND c.checked_at>=m.recorded_at AND btrim(m.source)<>'' AS valid
    FROM public.contracts_synthetictechnicalhistorymeasurement m
    JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
    WHERE m.assignment_id=(s->>'assignment')::bigint AND EXISTS (SELECT FROM permitted)
), verified AS (
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'measurement',id,'check',check_id,'source',source,'quantity',current::text,
        'recorded',recorded_at,'checked',checked_at,'execution',execution_document_date
    ) ORDER BY ordinal),'[]'::jsonb) AS rows
    FROM pairs
    -- Never silently omit an invalid checked pair or accept an orphan successor.
    HAVING count(*)=count(DISTINCT lower(btrim(source))) AND count(*)=count(DISTINCT check_id)
       AND NOT EXISTS (SELECT FROM pairs q WHERE NOT q.valid OR (q.ordinal=2 AND NOT EXISTS (
            SELECT FROM pairs first WHERE first.ordinal=1 AND first.id=q.predecessor_id
            AND first.checked_at<=q.recorded_at)))
)
SELECT jsonb_build_object('name',p.name,'item',p.item,'code',p.code,'pairs',v.rows)
FROM permitted p CROSS JOIN verified v
$$;
ALTER FUNCTION td.read_draft OWNER TO td_reader;
REVOKE ALL ON FUNCTION td.read_draft FROM PUBLIC;
GRANT EXECUTE ON FUNCTION td.read_draft TO td_web;

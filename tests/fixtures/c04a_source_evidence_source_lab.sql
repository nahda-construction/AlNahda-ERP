-- Install only in the original two-item fixture, after its committed decision.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_database db JOIN tw.permit p ON (p.binding->>'oid')::oid=db.oid
        JOIN tw.work_order o ON o.authority=p.id
        JOIN tw.step d ON d.origin=o.id AND d.action='decide'
        JOIN tw.rights r ON r.authority=p.id AND r.duty='reviewer' AND NOT r.active AND r.actor=d.actor
        WHERE db.datname=current_database() AND db.datname=p.binding->>'database'
          AND db.datname ~ '^erp_technical_history_[a-f0-9]{12}$'
          AND current_setting('cluster_name')='c03b-'||right(db.datname,12)
          AND current_setting('server_version_num')::int/10000=18
          AND host(inet_server_addr())='127.0.0.1' AND inet_server_port()=5432
          AND session_user=pg_get_userbyid(db.datdba) AND p.binding->>'mode'='two'
          AND p.expires>clock_timestamp() AND pg_xact_status(d.xmin::text::xid8)='committed')
    THEN RAISE insufficient_privilege; END IF;
END $$;

-- The login gets no direct access to #173. The definer has no writer membership.
CREATE ROLE r2_export NOLOGIN NOINHERIT;
GRANT USAGE ON SCHEMA tw TO r2_export;
GRANT SELECT ON tw.permit,tw.rights,tw.work_order,tw.step,tw.revision,tw.line,tw.evidence,
    public.projects_project,public.projects_worknode TO r2_export;
GRANT EXECUTE ON FUNCTION tw.hash(jsonb) TO r2_export;

CREATE FUNCTION public.export_r2() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
    IF session_user<>'r2_reader' OR current_setting('transaction_read_only')<>'on'
       OR NOT EXISTS (SELECT FROM pg_roles u WHERE u.rolname=session_user AND u.rolcanlogin
          AND NOT (u.rolsuper OR u.rolinherit OR u.rolcreatedb OR u.rolcreaterole OR u.rolbypassrls OR u.rolreplication)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=u.oid)
          AND NOT has_schema_privilege(u.oid,'tw','USAGE')
          AND NOT has_database_privilege(u.oid,current_database(),'CREATE'))
    THEN RAISE insufficient_privilege; END IF;

    -- Rebuild the original ordered fingerprints. The historic part keys, not
    -- a fresh join to whichever check is latest, must cover both live lines.
    SELECT jsonb_build_object(
        'database',db.datname,'oid',db.oid::bigint,'nonce',p.binding->>'nonce',
        'project',o.project,'origin',o.id,'contract',o.contract,'order_digest',o.digest,
        'draft',v.draft,'revision',v.id,'number',v.number,'source',v.source,
        'decision',d.id,'decided',extract(epoch FROM d.at_time),'lines',proof.lines)
    INTO result
    FROM tw.permit p JOIN pg_database db ON db.datname=current_database() AND db.oid=(p.binding->>'oid')::oid
    JOIN tw.work_order o ON o.authority=p.id AND o.project=(p.binding->>'project')::uuid
    JOIN public.projects_project project ON project.id=o.project AND project.status='ACTIVE'
    JOIN tw.revision v ON v.origin=o.id AND v.number=2
    JOIN tw.step d ON d.revision=v.id AND d.action='decide'
    JOIN tw.step sent ON sent.id=d.previous AND sent.revision=v.id AND sent.action='send'
    JOIN tw.step prep ON prep.id=sent.previous AND prep.revision=v.id AND prep.action='prepare'
    JOIN tw.rights r ON r.authority=p.id AND r.duty='reviewer' AND r.actor=d.actor AND NOT r.active
    CROSS JOIN LATERAL (
        SELECT jsonb_agg(l.id ORDER BY l.position) AS ids,
               jsonb_agg(e.row_data ORDER BY l.position) AS rows_seen,
               jsonb_agg((e.row_data - ARRAY['name','recorder','checker'])
                   ||jsonb_build_object('digest',tw.hash(e.row_data)) ORDER BY l.position) AS lines
        FROM tw.line l JOIN tw.evidence e ON e.origin=l.origin AND e.position=l.position AND e.revision=v.id
        JOIN tw.evidence live ON live.origin=l.origin AND live.position=l.position AND live.revision IS NULL
            AND e.row_data=live.row_data
        JOIN public.projects_worknode w ON w.id=l.item AND w.unit=l.unit AND w.project_id=o.project
            AND w.status='ACTIVE' AND w.node_type='ITEM'
        WHERE l.origin=o.id AND p.binding->'items'->(l.position-1)=jsonb_build_object('item',l.item,'unit',l.unit)
          AND e.row_data->>'verification' IS NOT NULL AND e.row_data->>'measurement' IS NOT NULL
          AND e.row_data->>'recorder'=p.binding->>'recorder' AND e.row_data->>'checker'=p.binding->>'checker'
          AND (e.row_data->>'recorded')::numeric>=extract(epoch FROM o.issued)
          AND (e.row_data->>'verified')::numeric BETWEEN (e.row_data->>'recorded')::numeric AND extract(epoch FROM v.created)
    ) proof
    WHERE db.datname=p.binding->>'database' AND db.datname ~ '^erp_technical_history_[a-f0-9]{12}$'
      AND current_setting('cluster_name')='c03b-'||right(db.datname,12)
      AND current_setting('server_version_num')::int/10000=18 AND host(inet_server_addr())='127.0.0.1'
      AND inet_server_port()=5432 AND p.binding->>'mode'='two' AND p.binding->>'role'='tw_web'
      AND p.issued<=o.issued AND p.expires>clock_timestamp() AND o.actor=(p.binding->>'issuer')::int
      AND jsonb_array_length(proof.ids)=2
      AND o.digest=tw.hash(jsonb_build_array(p.binding,o.contract,o.id,o.reference,o.actor,
          extract(epoch FROM o.issued),proof.ids))
      AND v.source=tw.hash(jsonb_build_array(o.digest,proof.rows_seen))
      AND v.preparer=(p.binding->>'preparer')::int AND prep.actor=v.preparer AND sent.actor=v.preparer
      AND d.actor=(p.binding->>'reviewer')::int AND d.actor<>v.preparer
      AND v.created<=prep.at_time AND prep.at_time<=sent.at_time AND sent.at_time<=d.at_time
      AND d.at_time<=clock_timestamp() AND pg_xact_status(d.xmin::text::xid8)='committed'
      AND d.payload=tw.hash(jsonb_build_array(p.binding,d.actor,'decide',v.draft,sent.id,v.source,''))
      AND NOT EXISTS (SELECT FROM tw.step next_step WHERE next_step.previous=d.id);
    IF result IS NULL THEN RAISE insufficient_privilege; END IF;
    RETURN result;
END $$;
ALTER FUNCTION public.export_r2() OWNER TO r2_export;
REVOKE ALL ON FUNCTION public.export_r2() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.export_r2() TO r2_reader;

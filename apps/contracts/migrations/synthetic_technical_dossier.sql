CREATE FUNCTION public.contracts_dossier_read(quantity_assignment bigint,milestone_assignment bigint,
    target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    allowed record;
    measured jsonb;
    reviewed numeric(20,4);
    stage jsonb;
BEGIN
    IF current_database() !~ '^erp_technical_dossier_[a-f0-9]{12}$'
       OR session_user !~ '^erp_dossier_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Synthetic technical dossier is isolated' USING ERRCODE='42501';
    END IF;
    -- Independent sources may have different execution leaves. Their project and named engineer must both match.
    SELECT q.assignment_reference,q.unit,s.milestone_code,s.evidence_version INTO allowed
    FROM public.contracts_synthetictechnicalmeasureassignment q
    JOIN public.contracts_syntheticmilestoneassignment s ON s.id=milestone_assignment AND s.project_id=q.project_id
    JOIN public.projects_project p ON p.id=q.project_id
    JOIN public.projects_worknode q_item ON q_item.id=q.execution_item_id AND q_item.project_id=p.id
    JOIN public.projects_worknode s_item ON s_item.id=s.execution_item_id AND s_item.project_id=p.id
    JOIN public.auth_user u ON u.id=actor
    JOIN public.auth_user_groups membership ON membership.user_id=u.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=u.id AND access.project_id=p.id
    WHERE q.id=quantity_assignment AND p.id=target_project AND q.engineer_id=u.id AND s.engineer_id=u.id
      AND q.version='SYN-LABOR-UP/v1' AND p.status='ACTIVE' AND u.is_active AND staff.name='ERP_EMPLOYEE'
      AND access.active AND access.role='VIEWER'
      AND q_item.status='ACTIVE' AND q_item.node_type='ITEM' AND s_item.status='ACTIVE' AND s_item.node_type='ITEM'
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=q_item.id)
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=s_item.id);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Synthetic technical dossier is unavailable' USING ERRCODE='42501';
    END IF;
    SELECT coalesce(sum(m.current) FILTER (WHERE c.id IS NOT NULL),0),
           coalesce(jsonb_agg(jsonb_build_object('id',m.id,'ordinal',m.ordinal,'source',m.source,
                'current',m.current,'recorded_at',m.recorded_at,'checked_at',c.checked_at) ORDER BY m.ordinal),'[]'::jsonb)
      INTO reviewed,measured
      FROM public.contracts_synthetictechnicalhistorymeasurement m
      LEFT JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
      WHERE m.assignment_id=quantity_assignment;
    SELECT jsonb_build_object('id',ref.id,'source',ref.source,'recorded_at',ref.recorded_at,
                              'reviewed_at',review.reviewed_at)
      INTO stage
      FROM public.contracts_syntheticmilestonereference ref
      LEFT JOIN public.contracts_syntheticmilestonereview review ON review.reference_id=ref.id
      WHERE ref.assignment_id=milestone_assignment;
    RETURN jsonb_build_object('quantity',jsonb_build_object('assignment',allowed.assignment_reference,
      'unit',allowed.unit,'reviewed',reviewed,'history',measured),'milestone',jsonb_build_object(
      'code',allowed.milestone_code,'version',allowed.evidence_version,'reference',stage));
END
$$;
REVOKE ALL ON FUNCTION public.contracts_dossier_read(bigint,bigint,uuid,integer) FROM PUBLIC;

CREATE FUNCTION public.contracts_milestone_scope(assignment_key bigint,target_project uuid,actor integer,purpose text)
RETURNS public.contracts_syntheticmilestoneassignment
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE scope public.contracts_syntheticmilestoneassignment%ROWTYPE;
BEGIN
    IF current_database() !~ '^erp_milestone_ref_[a-f0-9]{12}$'
       OR session_user !~ '^erp_milestone_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Isolated synthetic stage reference only' USING ERRCODE='42501';
    END IF;
    SELECT a.* INTO scope FROM public.contracts_syntheticmilestoneassignment a
    JOIN public.projects_project p ON p.id=a.project_id
    JOIN public.projects_worknode node ON node.id=a.execution_item_id AND node.project_id=a.project_id
    JOIN public.auth_user u ON u.id=actor
    JOIN public.auth_user_groups membership ON membership.user_id=u.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=u.id AND access.project_id=a.project_id
    WHERE a.id=assignment_key AND a.project_id=target_project
      AND p.status='ACTIVE' AND node.status='ACTIVE' AND node.node_type='ITEM'
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=node.id)
      AND u.is_active AND staff.name='ERP_EMPLOYEE' AND access.active
      AND ((a.recorder_id=actor AND access.role='OPERATOR' AND purpose IN ('READ','RECORD'))
        OR (a.engineer_id=actor AND access.role='VIEWER' AND purpose IN ('READ','CHECK')));
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable milestone reference' USING ERRCODE='42501'; END IF;
    RETURN scope;
END
$$;

CREATE FUNCTION public.contracts_milestone_write_scope(assignment_key bigint,target_project uuid,actor integer,purpose text)
RETURNS public.contracts_syntheticmilestoneassignment LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE scope public.contracts_syntheticmilestoneassignment%ROWTYPE;
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.contracts_milestone_scope(assignment_key,target_project,actor,purpose);
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    scope := public.contracts_milestone_scope(assignment_key,target_project,actor,purpose);
    PERFORM FROM public.projects_worknode WHERE id=scope.execution_item_id FOR SHARE;
    RETURN public.contracts_milestone_scope(assignment_key,target_project,actor,purpose);
END
$$;

CREATE FUNCTION public.contracts_milestone_read(assignment_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_syntheticmilestoneassignment%ROWTYPE;
    result jsonb;
BEGIN
    scope:=public.contracts_milestone_scope(assignment_key,target_project,actor,'READ');
    SELECT jsonb_build_object('code',scope.milestone_code,'version',scope.evidence_version,
           'for_recorder',scope.recorder_id=actor,'snapshot',ref.id,'source',ref.source,
           'recorded_at',ref.recorded_at,'recorder',author.username,
           'reviewed_at',review.reviewed_at,'reviewer',engineer.username)
    INTO STRICT result FROM public.contracts_syntheticmilestoneassignment a
    LEFT JOIN public.contracts_syntheticmilestonereference ref ON ref.assignment_id=a.id
    LEFT JOIN public.contracts_syntheticmilestonereview review ON review.reference_id=ref.id
    LEFT JOIN public.auth_user author ON author.id=ref.recorded_by_id
    LEFT JOIN public.auth_user engineer ON engineer.id=review.reviewed_by_id
    WHERE a.id=scope.id;
    RETURN result;
END
$$;

CREATE FUNCTION public.contracts_milestone_record(assignment_key bigint,target_project uuid,actor integer,
    request_key uuid,source_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_syntheticmilestoneassignment%ROWTYPE;
    existing public.contracts_syntheticmilestonereference%ROWTYPE;
    snapshot uuid:=gen_random_uuid();
BEGIN
    scope:=public.contracts_milestone_write_scope(assignment_key,target_project,actor,'RECORD');
    IF request_key IS NULL OR source_text IS NULL OR source_text !~ '^[^[:cntrl:]]{1,160}$'
       OR source_text ~ '^[[:space:]]*$' THEN
        RAISE EXCEPTION 'Malformed stage reference' USING ERRCODE='22023';
    END IF;
    source_text:=btrim(source_text);
    SELECT * INTO existing FROM public.contracts_syntheticmilestonereference WHERE assignment_id=scope.id;
    IF FOUND THEN
        IF (existing.recorded_by_id,existing.replay_key,existing.source)=(actor,request_key,source_text)
        THEN RETURN existing.id; END IF;
        RAISE EXCEPTION 'Stage reference exists; rewrites or new requests are not permitted' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.contracts_syntheticmilestonereference(id,assignment_id,source,recorded_by_id,recorded_at,replay_key)
      VALUES(snapshot,scope.id,source_text,actor,clock_timestamp(),request_key);
    RETURN snapshot;
END
$$;

CREATE FUNCTION public.contracts_milestone_check(assignment_key bigint,target_project uuid,actor integer,
    snapshot uuid,evidence_version text,request_key uuid)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_syntheticmilestoneassignment%ROWTYPE;
    recorded public.contracts_syntheticmilestonereference%ROWTYPE;
    existing public.contracts_syntheticmilestonereview%ROWTYPE;
BEGIN
    scope:=public.contracts_milestone_write_scope(assignment_key,target_project,actor,'CHECK');
    SELECT * INTO recorded FROM public.contracts_syntheticmilestonereference WHERE assignment_id=scope.id AND id=snapshot;
    IF NOT FOUND OR request_key IS NULL OR evidence_version IS DISTINCT FROM scope.evidence_version
       OR recorded.recorded_by_id<>scope.recorder_id OR actor=recorded.recorded_by_id THEN
        RAISE EXCEPTION 'Review must bind the exact stage reference and version' USING ERRCODE='23505';
    END IF;
    SELECT * INTO existing FROM public.contracts_syntheticmilestonereview WHERE reference_id=snapshot;
    IF FOUND THEN
        IF (existing.reviewed_by_id,existing.replay_key)=(actor,request_key) THEN RETURN snapshot; END IF;
        RAISE EXCEPTION 'A different stage reference review already exists' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.contracts_syntheticmilestonereview(reference_id,reviewed_by_id,reviewed_at,replay_key)
      VALUES(snapshot,actor,clock_timestamp(),request_key);
    RETURN snapshot;
END
$$;

CREATE TRIGGER contracts_freeze_milestone_scope BEFORE UPDATE OR DELETE ON public.contracts_syntheticmilestoneassignment
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
CREATE TRIGGER contracts_freeze_milestone_ref BEFORE UPDATE OR DELETE ON public.contracts_syntheticmilestonereference
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
CREATE TRIGGER contracts_freeze_milestone_review BEFORE UPDATE OR DELETE ON public.contracts_syntheticmilestonereview
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
REVOKE ALL ON TABLE public.contracts_syntheticmilestoneassignment,public.contracts_syntheticmilestonereference,
    public.contracts_syntheticmilestonereview FROM PUBLIC;
REVOKE ALL ON FUNCTION public.contracts_milestone_scope(bigint,uuid,integer,text),
    public.contracts_milestone_write_scope(bigint,uuid,integer,text),public.contracts_milestone_read(bigint,uuid,integer),
    public.contracts_milestone_record(bigint,uuid,integer,uuid,text),
    public.contracts_milestone_check(bigint,uuid,integer,uuid,text,uuid) FROM PUBLIC;

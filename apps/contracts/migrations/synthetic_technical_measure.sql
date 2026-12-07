CREATE FUNCTION public.contracts_technical_scope(assignment_key bigint, target_project uuid, actor integer, purpose text)
RETURNS public.contracts_synthetictechnicalmeasureassignment
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
BEGIN
    IF current_database() !~ '^erp_technical_measure_[a-f0-9]{12}$'
       OR session_user !~ '^erp_measure_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Isolated synthetic technical measurements only' USING ERRCODE='42501';
    END IF;
    SELECT a.* INTO scope FROM public.contracts_synthetictechnicalmeasureassignment a
    JOIN public.projects_project p ON p.id=a.project_id
    JOIN public.projects_worknode node ON node.id=a.execution_item_id AND node.project_id=a.project_id
    JOIN public.auth_user u ON u.id=actor
    JOIN public.auth_user_groups membership ON membership.user_id=u.id
    JOIN public.auth_group staff ON staff.id=membership.group_id
    JOIN public.access_control_projectaccess access ON access.user_id=u.id AND access.project_id=a.project_id
    WHERE a.id=assignment_key AND a.project_id=target_project AND a.version='SYN-LABOR-UP/v1'
      AND p.status='ACTIVE' AND node.status='ACTIVE' AND node.node_type='ITEM'
      AND NOT EXISTS (SELECT FROM public.projects_worknode child WHERE child.parent_id=node.id)
      AND u.is_active AND staff.name='ERP_EMPLOYEE' AND access.active
      AND ((a.recorder_id=actor AND access.role='OPERATOR' AND purpose IN ('READ','RECORD'))
        OR (a.engineer_id=actor AND access.role='VIEWER' AND purpose IN ('READ','CHECK')));
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable technical assignment' USING ERRCODE='42501'; END IF;
    RETURN scope;
END
$$;

CREATE FUNCTION public.contracts_technical_read(assignment_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    result jsonb;
BEGIN
    scope := public.contracts_technical_scope(assignment_key,target_project,actor,'READ');
    SELECT jsonb_build_object('assignment',scope.assignment_reference, 'unit',scope.unit,'item',node.name,
      'previous',scope.previous,'maximum',scope.maximum,'can_record',scope.recorder_id=actor,
      'can_check',scope.engineer_id=actor,'snapshot',m.id,'source',m.source,'current',m.current,
      'recorded_at',m.recorded_at,'recorder',recorder.username,'checked_at',review.checked_at,
      'engineer',checker.username,'verified_total',CASE WHEN review.id IS NOT NULL THEN scope.previous+m.current END)
    INTO STRICT result FROM public.projects_worknode node
    LEFT JOIN public.contracts_synthetictechnicalmeasurement m ON m.assignment_id=scope.id
    LEFT JOIN public.contracts_synthetictechnicalmeasurecheck review ON review.measurement_id=m.id
    LEFT JOIN public.auth_user recorder ON recorder.id=m.recorded_by_id
    LEFT JOIN public.auth_user checker ON checker.id=review.checked_by_id
    WHERE node.id=scope.execution_item_id;
    RETURN result;
END
$$;

CREATE FUNCTION public.contracts_technical_record(assignment_key bigint,target_project uuid,actor integer,
    request_key uuid, source_text text, quantity_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    existing public.contracts_synthetictechnicalmeasurement%ROWTYPE;
    qty numeric(20,4);
    snapshot uuid := gen_random_uuid();
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.contracts_technical_scope(assignment_key,target_project,actor,'RECORD');
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    scope := public.contracts_technical_scope(assignment_key,target_project,actor,'RECORD');
    PERFORM FROM public.projects_worknode WHERE id=scope.execution_item_id FOR SHARE;
    scope := public.contracts_technical_scope(assignment_key,target_project,actor,'RECORD');
    IF request_key IS NULL OR source_text IS NULL OR quantity_text IS NULL OR
       source_text !~ '^[^[:cntrl:]]{1,160}$' OR source_text ~ '^[[:space:]]*$' OR
       quantity_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        RAISE EXCEPTION 'Malformed technical quantity or evidence reference' USING ERRCODE='22023';
    END IF;
    source_text:=btrim(source_text);
    qty:=quantity_text::numeric;
    IF qty<=0 OR qty+scope.previous>scope.maximum THEN
        RAISE EXCEPTION 'Technical quantity exceeds the commissioned fixture bound' USING ERRCODE='22023';
    END IF;
    SELECT * INTO existing FROM public.contracts_synthetictechnicalmeasurement WHERE assignment_id=scope.id;
    IF FOUND THEN
        IF (existing.recorded_by_id,existing.replay_key,existing.source,existing.current) =
           (actor,request_key,source_text,qty) THEN RETURN existing.id; END IF;
        RAISE EXCEPTION 'A different snapshot is already recorded' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.contracts_synthetictechnicalmeasurement(id,assignment_id,source,current,recorded_at,recorded_by_id,replay_key)
      VALUES(snapshot,scope.id,source_text,qty,clock_timestamp(),actor,request_key);
    RETURN snapshot;
END
$$;

CREATE FUNCTION public.contracts_technical_check(assignment_key bigint,target_project uuid,actor integer,
    snapshot uuid,request_key uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    row public.contracts_synthetictechnicalmeasurement%ROWTYPE;
    existing public.contracts_synthetictechnicalmeasurecheck%ROWTYPE;
    witness bigint;
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.contracts_technical_scope(assignment_key,target_project,actor,'CHECK');
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    scope := public.contracts_technical_scope(assignment_key,target_project,actor,'CHECK');
    PERFORM FROM public.projects_worknode WHERE id=scope.execution_item_id FOR SHARE;
    scope := public.contracts_technical_scope(assignment_key,target_project,actor,'CHECK');
    SELECT * INTO row FROM public.contracts_synthetictechnicalmeasurement WHERE assignment_id=scope.id;
    IF NOT FOUND OR snapshot IS NULL OR request_key IS NULL OR row.id<>snapshot
       OR row.recorded_by_id<>scope.recorder_id OR actor=row.recorded_by_id THEN
        RAISE EXCEPTION 'Technical review must bind the exact recorded snapshot' USING ERRCODE='23505';
    END IF;
    SELECT * INTO existing FROM public.contracts_synthetictechnicalmeasurecheck WHERE measurement_id=row.id;
    IF FOUND THEN
        IF (existing.checked_by_id,existing.replay_key)=(actor,request_key) THEN RETURN existing.id; END IF;
        RAISE EXCEPTION 'A different technical review is already recorded' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.contracts_synthetictechnicalmeasurecheck(measurement_id,checked_by_id,checked_at,replay_key)
      VALUES(row.id,actor,clock_timestamp(),request_key) RETURNING id INTO witness;
    RETURN witness;
END
$$;

CREATE FUNCTION public.contracts_technical_freeze()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'Synthetic technical evidence is immutable' USING ERRCODE='23514'; END
$$;
CREATE TRIGGER contracts_freeze_measure_assignment BEFORE UPDATE OR DELETE ON public.contracts_synthetictechnicalmeasureassignment
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
CREATE TRIGGER contracts_freeze_measure_snapshot BEFORE UPDATE OR DELETE ON public.contracts_synthetictechnicalmeasurement
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
CREATE TRIGGER contracts_freeze_measure_check BEFORE UPDATE OR DELETE ON public.contracts_synthetictechnicalmeasurecheck
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
REVOKE ALL ON TABLE public.contracts_synthetictechnicalmeasureassignment,
    public.contracts_synthetictechnicalmeasurement,public.contracts_synthetictechnicalmeasurecheck FROM PUBLIC;
REVOKE ALL ON FUNCTION public.contracts_technical_scope(bigint,uuid,integer,text),
    public.contracts_technical_freeze(),public.contracts_technical_read(bigint,uuid,integer),
    public.contracts_technical_record(bigint,uuid,integer,uuid,text,text),
    public.contracts_technical_check(bigint,uuid,integer,uuid,uuid) FROM PUBLIC;

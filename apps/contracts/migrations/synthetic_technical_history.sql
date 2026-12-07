CREATE FUNCTION public.contracts_history_scope(assignment_key bigint,target_project uuid,actor integer,purpose text)
RETURNS public.contracts_synthetictechnicalmeasureassignment
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
BEGIN
    IF current_database() !~ '^erp_technical_history_[a-f0-9]{12}$'
       OR session_user !~ '^erp_history_[a-f0-9]{10}$'
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Isolated synthetic history only' USING ERRCODE='42501';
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
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable technical history assignment' USING ERRCODE='42501'; END IF;
    RETURN scope;
END
$$;

CREATE FUNCTION public.contracts_history_write_scope(assignment_key bigint,target_project uuid,actor integer,purpose text)
RETURNS public.contracts_synthetictechnicalmeasureassignment LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
BEGIN
    PERFORM public.erp_lock_authorization();
    PERFORM public.contracts_history_scope(assignment_key,target_project,actor,purpose);
    PERFORM FROM public.projects_project WHERE id=target_project AND status='ACTIVE' FOR NO KEY UPDATE;
    scope := public.contracts_history_scope(assignment_key,target_project,actor,purpose);
    PERFORM FROM public.projects_worknode WHERE id=scope.execution_item_id FOR SHARE;
    RETURN public.contracts_history_scope(assignment_key,target_project,actor,purpose);
END
$$;

CREATE FUNCTION public.contracts_history_read(assignment_key bigint,target_project uuid,actor integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    latest record;
    reviewed numeric(20,4);
    snapshots jsonb;
BEGIN
    scope := public.contracts_history_scope(assignment_key,target_project,actor,'READ');
    SELECT m.id,m.ordinal,c.id AS check_id INTO latest
      FROM public.contracts_synthetictechnicalhistorymeasurement m
      LEFT JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
      WHERE m.assignment_id=scope.id ORDER BY m.ordinal DESC LIMIT 1;
    SELECT coalesce(sum(m.current) FILTER (WHERE c.id IS NOT NULL),0),
           coalesce(jsonb_agg(jsonb_build_object('id',m.id,'ordinal',m.ordinal,'source',m.source,
                'current',m.current,'recorded_at',m.recorded_at,'checked_at',c.checked_at)
                ORDER BY m.ordinal),'[]'::jsonb)
      INTO reviewed,snapshots
      FROM public.contracts_synthetictechnicalhistorymeasurement m
      LEFT JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
      WHERE m.assignment_id=scope.id;
    RETURN jsonb_build_object('assignment',scope.assignment_reference,'unit',scope.unit,'maximum',scope.maximum,
      'reviewed',reviewed,'history',snapshots,'for_recorder',scope.recorder_id=actor,'can_record',scope.recorder_id=actor AND
           (latest.id IS NULL OR (latest.ordinal=1 AND latest.check_id IS NOT NULL)),
      'can_check',scope.engineer_id=actor AND latest.id IS NOT NULL AND latest.check_id IS NULL,
      'pending',CASE WHEN latest.check_id IS NULL THEN latest.id END,
      'next_ordinal',coalesce(latest.ordinal,0)+1,'predecessor',latest.id);
END
$$;

CREATE FUNCTION public.contracts_history_record(assignment_key bigint,target_project uuid,actor integer,
    request_key uuid,ordinal_input smallint,predecessor_input uuid,source_text text,quantity_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    existing public.contracts_synthetictechnicalhistorymeasurement%ROWTYPE;
    latest record;
    qty numeric(20,4);
    reviewed numeric(20,4);
    snapshot uuid := gen_random_uuid();
BEGIN
    scope := public.contracts_history_write_scope(assignment_key,target_project,actor,'RECORD');
    IF request_key IS NULL OR ordinal_input IS NULL OR source_text IS NULL OR quantity_text IS NULL OR
       source_text !~ '^[^[:cntrl:]]{1,160}$' OR source_text ~ '^[[:space:]]*$' OR
       quantity_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        RAISE EXCEPTION 'Malformed technical history request' USING ERRCODE='22023';
    END IF;
    source_text:=btrim(source_text);
    qty:=quantity_text::numeric;
    IF qty<=0 OR qty>scope.maximum THEN
        RAISE EXCEPTION 'Technical quantity exceeds fixture bound' USING ERRCODE='22023';
    END IF;
    SELECT * INTO existing FROM public.contracts_synthetictechnicalhistorymeasurement
       WHERE assignment_id=scope.id AND replay_key=request_key;
    IF FOUND THEN
        IF (existing.recorded_by_id,existing.ordinal,existing.source,existing.current) =
           (actor,ordinal_input,source_text,qty) AND existing.predecessor_id IS NOT DISTINCT FROM predecessor_input
        THEN RETURN existing.id; END IF;
        RAISE EXCEPTION 'Different request under the same technical witness key' USING ERRCODE='23505';
    END IF;
    SELECT m.id,m.ordinal,c.id AS check_id INTO latest
      FROM public.contracts_synthetictechnicalhistorymeasurement m
      LEFT JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id
      WHERE m.assignment_id=scope.id ORDER BY m.ordinal DESC LIMIT 1;
    IF ordinal_input<>coalesce(latest.ordinal,0)+1 OR ordinal_input NOT IN (1,2)
       OR predecessor_input IS DISTINCT FROM latest.id
       OR (latest.id IS NOT NULL AND latest.check_id IS NULL) THEN
        RAISE EXCEPTION 'A preceding exact snapshot must be checked before the next measurement' USING ERRCODE='23505';
    END IF;
    SELECT coalesce(sum(m.current),0) INTO reviewed FROM public.contracts_synthetictechnicalhistorymeasurement m
      JOIN public.contracts_synthetictechnicalhistorycheck c ON c.measurement_id=m.id WHERE m.assignment_id=scope.id;
    IF reviewed+qty>scope.maximum THEN
        RAISE EXCEPTION 'Cumulative technical quantity exceeds fixture bound' USING ERRCODE='22023';
    END IF;
    INSERT INTO public.contracts_synthetictechnicalhistorymeasurement
      (id,assignment_id,ordinal,predecessor_id,source,current,recorded_at,recorded_by_id,replay_key)
      VALUES(snapshot,scope.id,ordinal_input,predecessor_input,source_text,qty,clock_timestamp(),actor,request_key);
    RETURN snapshot;
END
$$;

CREATE FUNCTION public.contracts_history_check(assignment_key bigint,target_project uuid,actor integer,
    snapshot uuid,request_key uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    recorded public.contracts_synthetictechnicalhistorymeasurement%ROWTYPE;
    existing public.contracts_synthetictechnicalhistorycheck%ROWTYPE;
    witness bigint;
BEGIN
    scope := public.contracts_history_write_scope(assignment_key,target_project,actor,'CHECK');
    SELECT * INTO recorded FROM public.contracts_synthetictechnicalhistorymeasurement WHERE assignment_id=scope.id AND id=snapshot;
    IF NOT FOUND OR request_key IS NULL OR recorded.recorded_by_id<>scope.recorder_id OR actor=recorded.recorded_by_id THEN
        RAISE EXCEPTION 'Check must bind the exact technical snapshot in the assignment' USING ERRCODE='23505';
    END IF;
    SELECT * INTO existing FROM public.contracts_synthetictechnicalhistorycheck WHERE measurement_id=recorded.id;
    IF FOUND THEN
        IF (existing.checked_by_id,existing.replay_key)=(actor,request_key) THEN RETURN existing.id; END IF;
        RAISE EXCEPTION 'A different check is already recorded' USING ERRCODE='23505';
    END IF;
    IF EXISTS (SELECT FROM public.contracts_synthetictechnicalhistorymeasurement m WHERE m.assignment_id=scope.id
               AND m.ordinal>recorded.ordinal)
       OR (recorded.ordinal=2 AND NOT EXISTS (
          SELECT FROM public.contracts_synthetictechnicalhistorycheck c JOIN public.contracts_synthetictechnicalhistorymeasurement m
             ON m.id=c.measurement_id WHERE m.id=recorded.predecessor_id AND m.assignment_id=scope.id AND m.ordinal=1
       )) OR EXISTS (
          SELECT FROM public.contracts_synthetictechnicalhistorycheck c JOIN public.contracts_synthetictechnicalhistorymeasurement m
             ON m.id=c.measurement_id WHERE m.assignment_id=scope.id AND c.replay_key=request_key
       ) THEN
        RAISE EXCEPTION 'Missing earlier check or reused technical review key' USING ERRCODE='23505';
    END IF;
    INSERT INTO public.contracts_synthetictechnicalhistorycheck(measurement_id,checked_by_id,checked_at,replay_key)
      VALUES(recorded.id,actor,clock_timestamp(),request_key) RETURNING id INTO witness;
    RETURN witness;
END
$$;

CREATE TRIGGER contracts_freeze_hist_snapshot BEFORE UPDATE OR DELETE ON public.contracts_synthetictechnicalhistorymeasurement
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
CREATE TRIGGER contracts_freeze_hist_check BEFORE UPDATE OR DELETE ON public.contracts_synthetictechnicalhistorycheck
FOR EACH ROW EXECUTE FUNCTION public.contracts_technical_freeze();
REVOKE ALL ON TABLE public.contracts_synthetictechnicalhistorymeasurement,public.contracts_synthetictechnicalhistorycheck FROM PUBLIC;
REVOKE ALL ON FUNCTION public.contracts_history_scope(bigint,uuid,integer,text),
    public.contracts_history_write_scope(bigint,uuid,integer,text),public.contracts_history_read(bigint,uuid,integer),
    public.contracts_history_record(bigint,uuid,integer,uuid,smallint,uuid,text,text),
    public.contracts_history_check(bigint,uuid,integer,uuid,uuid) FROM PUBLIC;

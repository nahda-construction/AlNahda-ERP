CREATE OR REPLACE FUNCTION public.contracts_history_read(assignment_key bigint,target_project uuid,actor integer)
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
                'current',m.current,'execution_document_date',m.execution_document_date,'recorded_at',m.recorded_at,'checked_at',c.checked_at)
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

CREATE OR REPLACE FUNCTION public.contracts_history_record(assignment_key bigint,target_project uuid,actor integer,
    request_key uuid,ordinal_input smallint,predecessor_input uuid,source_text text,quantity_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope public.contracts_synthetictechnicalmeasureassignment%ROWTYPE;
    existing public.contracts_synthetictechnicalhistorymeasurement%ROWTYPE;
    latest record;
    documentary_date date;
    date_token text;
    qty numeric(20,4);
    reviewed numeric(20,4);
    snapshot uuid := gen_random_uuid();
BEGIN
    scope := public.contracts_history_write_scope(assignment_key,target_project,actor,'RECORD');
    IF request_key IS NULL OR ordinal_input IS NULL OR source_text IS NULL OR quantity_text IS NULL OR
       source_text !~ '^[^[:cntrl:]]{1,160}$' OR source_text ~ '^[[:space:]]*$' THEN
        RAISE EXCEPTION 'Malformed technical history request' USING ERRCODE='22023';
    END IF;
    source_text:=btrim(source_text);
    -- Private staging ABI: an unchanged legacy decimal, or ISO date | decimal.
    IF quantity_text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}\|[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        date_token:=split_part(quantity_text,'|',1);
        BEGIN
            IF left(date_token,4)='0000' THEN
                RAISE EXCEPTION 'Malformed documentary date' USING ERRCODE='22023';
            END IF;
            documentary_date:=make_date(left(date_token,4)::integer,substring(date_token,6,2)::integer,right(date_token,2)::integer);
        EXCEPTION WHEN datetime_field_overflow THEN
            RAISE EXCEPTION 'Malformed documentary date' USING ERRCODE='22023';
        END;
        quantity_text:=split_part(quantity_text,'|',2);
    ELSIF quantity_text !~ '^[0-9]{1,16}(\.[0-9]{1,4})?$' THEN
        RAISE EXCEPTION 'Malformed technical history quantity' USING ERRCODE='22023';
    END IF;
    qty:=quantity_text::numeric;
    IF qty<=0 OR qty>scope.maximum THEN
        RAISE EXCEPTION 'Technical quantity exceeds fixture bound' USING ERRCODE='22023';
    END IF;
    SELECT * INTO existing FROM public.contracts_synthetictechnicalhistorymeasurement
       WHERE assignment_id=scope.id AND replay_key=request_key;
    IF FOUND THEN
        IF (existing.recorded_by_id,existing.ordinal,existing.source,existing.current) =
           (actor,ordinal_input,source_text,qty) AND existing.predecessor_id IS NOT DISTINCT FROM predecessor_input
           AND existing.execution_document_date IS NOT DISTINCT FROM documentary_date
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
      (id,assignment_id,ordinal,predecessor_id,source,current,execution_document_date,recorded_at,recorded_by_id,replay_key)
      VALUES(snapshot,scope.id,ordinal_input,predecessor_input,source_text,qty,documentary_date,clock_timestamp(),actor,request_key);
    RETURN snapshot;
END
$$;

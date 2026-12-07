CREATE FUNCTION public.expense_fixture_runtime() RETURNS void
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
BEGIN
 IF current_database() !~ '^erp_expense_stage_[a-f0-9]{12}$'
    OR session_user !~ '^erp_expense_[a-f0-9]{10}$'
    OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
    OR current_setting('server_version_num')::integer / 10000 <> 18
    OR current_setting('transaction_isolation') <> 'read committed' THEN
  RAISE EXCEPTION 'Unavailable synthetic expense scope' USING ERRCODE='42501';
 END IF;
END
$$;

CREATE FUNCTION public.expense_fixture_scopes(actor_id integer)
RETURNS TABLE(scope_key bigint,project_key uuid,project_label text,lane text)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT g.id,p.id,p.code,g.lane
 FROM public.expense_evidence_fixtureexpensescope g
 JOIN public.auth_user u ON u.id=g.employee_id AND u.is_active
 JOIN public.projects_project p ON p.id=g.project_id AND p.status='ACTIVE'
 WHERE g.active AND g.employee_id=actor_id
  AND EXISTS (
    SELECT FROM public.auth_group staff JOIN public.auth_user_groups m ON staff.id=m.group_id
    WHERE staff.name='ERP_EMPLOYEE' AND m.user_id=u.id
  )
  AND EXISTS (
    SELECT FROM public.access_control_projectaccess a WHERE a.user_id=u.id AND a.project_id=p.id AND a.active
    AND (g.lane,a.role) IN (('PREPARE','OPERATOR'),('REVIEW','MANAGER'))
  )
$$;

CREATE FUNCTION public.expense_fixture_read(viewer_key integer, requested_voucher uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.expense_fixture_runtime();
 IF NOT EXISTS (SELECT FROM public.expense_fixture_scopes(viewer_key)) THEN
  RAISE EXCEPTION 'Unavailable synthetic expense scope' USING ERRCODE='42501'; END IF;
 WITH visible AS (
  SELECT v.id,p.code AS project,v.evidence_date AS day,v.evidence_amount::text AS amount,v.document_reference AS reference,
         CASE WHEN requested_voucher IS NOT NULL THEN v.reason END AS reason,
         CASE WHEN approved.id IS NOT NULL THEN 'ADMIN_OK' WHEN sent.id IS NOT NULL THEN 'SUBMITTED' ELSE 'DRAFT' END AS status,
         src.employee_id=viewer_key AND sent.id IS NULL AS can_submit,
         approved.id IS NULL AND sent.id IS NOT NULL AND EXISTS (
           SELECT FROM public.expense_fixture_scopes(viewer_key) g WHERE g.project_key=src.project_id AND g.lane='REVIEW'
         ) AS can_approve
  FROM public.expense_evidence_fixtureexpensevoucher v
  JOIN public.expense_evidence_fixtureexpensescope src ON src.id=v.scope_id
  JOIN public.projects_project p ON p.id=src.project_id
  LEFT JOIN public.expense_evidence_fixtureexpenseevent sent ON sent.voucher_id=v.id AND sent.kind='SUBMITTED'
  LEFT JOIN public.expense_evidence_fixtureexpenseevent approved ON approved.voucher_id=v.id AND approved.kind='ADMIN_OK'
  WHERE (requested_voucher IS NULL OR v.id=requested_voucher)
    AND EXISTS (SELECT FROM public.expense_fixture_scopes(viewer_key) g
      WHERE g.scope_key=src.id OR (sent.id IS NOT NULL AND g.project_key=src.project_id AND g.lane='REVIEW'))
 )
 SELECT CASE WHEN requested_voucher IS NULL THEN jsonb_build_object(
  'vouchers',coalesce(jsonb_agg(to_jsonb(visible)-'reason' ORDER BY id),'[]'::jsonb),
  'choices',coalesce((SELECT jsonb_agg(jsonb_build_object('id',scope_key,'label',project_label) ORDER BY scope_key)
     FROM public.expense_fixture_scopes(viewer_key) WHERE lane='PREPARE'),'[]'::jsonb))
 ELSE jsonb_agg(to_jsonb(visible))->0 END INTO result FROM visible;
 IF result IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic expense voucher' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

CREATE FUNCTION public.expense_fixture_create(actor_id integer, prepared_scope_key bigint, attempt uuid,
 evidence_day date, amount numeric, evidence_reason text, doc_ref text)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE saved record; result uuid;
BEGIN
 PERFORM public.expense_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 PERFORM FROM public.expense_evidence_fixtureexpensescope g
 JOIN public.projects_project p ON p.id=g.project_id
 WHERE g.id=prepared_scope_key AND g.employee_id=actor_id AND g.active AND g.lane='PREPARE'
 FOR UPDATE OF g FOR SHARE OF p;
 IF NOT FOUND OR NOT EXISTS (SELECT FROM public.expense_fixture_scopes(actor_id) g WHERE g.scope_key=prepared_scope_key)
 THEN RAISE EXCEPTION 'Unavailable synthetic expense scope' USING ERRCODE='42501'; END IF;
 IF attempt IS NULL OR evidence_day IS NULL OR NOT isfinite(evidence_day)
    OR amount IS NULL OR NOT (amount>0 AND amount<100000000000000::numeric) OR scale(amount)>2
    OR evidence_reason IS NULL OR evidence_reason ~ '^[[:space:]]*$' OR char_length(evidence_reason)>400
    OR doc_ref IS NULL OR doc_ref !~ '^SYN-EXP-[A-Z0-9-]{1,48}$'
 THEN RAISE EXCEPTION 'Invalid synthetic expense evidence' USING ERRCODE='22023'; END IF;
 SELECT v.id,v.evidence_date,v.evidence_amount,v.reason,v.document_reference INTO saved
 FROM public.expense_evidence_fixtureexpensevoucher v WHERE v.scope_id=prepared_scope_key AND v.request_key=attempt;
 IF FOUND THEN
  IF (saved.evidence_date,saved.evidence_amount,saved.reason,saved.document_reference)
     IS NOT DISTINCT FROM (evidence_day,amount,evidence_reason,doc_ref)
  THEN RETURN saved.id; END IF;
  RAISE EXCEPTION 'Conflicting synthetic expense replay' USING ERRCODE='22023';
 END IF;
 result:=gen_random_uuid();
 INSERT INTO public.expense_evidence_fixtureexpensevoucher
  (id,scope_id,request_key,evidence_date,evidence_amount,reason,document_reference,recorded_at)
 VALUES (result,prepared_scope_key,attempt,evidence_day,amount,evidence_reason,doc_ref,clock_timestamp());
 RETURN result;
END
$$;

CREATE FUNCTION public.expense_fixture_advance(actor_id integer,requested_voucher uuid,event_kind text)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE src record; entitled bigint; previous record; result uuid;
BEGIN
 PERFORM public.expense_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 SELECT g.id AS author_scope,g.project_id,g.employee_id INTO src
 FROM public.expense_evidence_fixtureexpensevoucher v
 JOIN public.expense_evidence_fixtureexpensescope g ON g.id=v.scope_id
 JOIN public.projects_project p ON p.id=g.project_id
 WHERE v.id=requested_voucher FOR UPDATE OF v FOR SHARE OF p;
 IF NOT FOUND OR event_kind IS NULL OR event_kind NOT IN ('SUBMITTED','ADMIN_OK')
 THEN RAISE EXCEPTION 'Unavailable synthetic expense voucher' USING ERRCODE='42501'; END IF;
 SELECT g.id INTO entitled FROM public.expense_evidence_fixtureexpensescope g
 WHERE g.employee_id=actor_id AND g.project_id=src.project_id AND g.active
 AND ((event_kind='SUBMITTED' AND g.id=src.author_scope)
       OR (event_kind='ADMIN_OK' AND g.lane='REVIEW')) FOR SHARE;
 IF NOT FOUND OR NOT EXISTS (
   SELECT FROM public.expense_fixture_scopes(actor_id) f WHERE f.scope_key=entitled
 ) OR (event_kind='ADMIN_OK' AND NOT EXISTS (
   SELECT FROM public.expense_evidence_fixtureexpenseevent e
   WHERE e.voucher_id=requested_voucher AND e.kind='SUBMITTED'
 )) THEN RAISE EXCEPTION 'Unavailable synthetic expense transition' USING ERRCODE='42501'; END IF;
 SELECT e.id,e.actor_id INTO previous FROM public.expense_evidence_fixtureexpenseevent e
 WHERE e.voucher_id=requested_voucher AND e.kind=event_kind;
 IF FOUND THEN
  IF previous.actor_id=actor_id THEN RETURN previous.id; END IF;
  RAISE EXCEPTION 'Synthetic expense already has a recorded event' USING ERRCODE='22023';
 END IF;
 result:=gen_random_uuid();
 INSERT INTO public.expense_evidence_fixtureexpenseevent(id,voucher_id,actor_id,kind,occurred_at)
 VALUES(result,requested_voucher,actor_id,event_kind,clock_timestamp());
 RETURN result;
END
$$;

CREATE FUNCTION public.expense_fixture_immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 RAISE EXCEPTION 'Synthetic expense evidence is immutable' USING ERRCODE='23514';
END
$$;
CREATE FUNCTION public.expense_fixture_scope_identity() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF (NEW.id,NEW.employee_id,NEW.project_id,NEW.lane) IS DISTINCT FROM (OLD.id,OLD.employee_id,OLD.project_id,OLD.lane)
 THEN RAISE EXCEPTION 'Synthetic expense scope identity is immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER expense_freeze_scope BEFORE UPDATE ON public.expense_evidence_fixtureexpensescope
 FOR EACH ROW EXECUTE FUNCTION public.expense_fixture_scope_identity();
CREATE TRIGGER expense_freeze_voucher BEFORE UPDATE OR DELETE ON public.expense_evidence_fixtureexpensevoucher
 FOR EACH ROW EXECUTE FUNCTION public.expense_fixture_immutable();
CREATE TRIGGER expense_freeze_event BEFORE UPDATE OR DELETE ON public.expense_evidence_fixtureexpenseevent
 FOR EACH ROW EXECUTE FUNCTION public.expense_fixture_immutable();
REVOKE ALL ON TABLE public.expense_evidence_fixtureexpensescope,
 public.expense_evidence_fixtureexpensevoucher,public.expense_evidence_fixtureexpenseevent FROM PUBLIC;
REVOKE ALL ON FUNCTION public.expense_fixture_runtime(),public.expense_fixture_scopes(integer),
 public.expense_fixture_read(integer,uuid),public.expense_fixture_create(integer,bigint,uuid,date,numeric,text,text),
 public.expense_fixture_advance(integer,uuid,text),public.expense_fixture_immutable(),
 public.expense_fixture_scope_identity() FROM PUBLIC;

CREATE FUNCTION public.claim_fixture_runtime()
RETURNS void LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
BEGIN
 IF current_database() !~ '^erp_claim_stage_[a-f0-9]{12}$'
    OR session_user !~ '^erp_claim_[a-f0-9]{10}$'
    OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
    OR current_setting('server_version_num')::integer / 10000 <> 18
    OR current_setting('transaction_isolation') <> 'read committed' THEN
  RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501';
 END IF;
END
$$;

CREATE FUNCTION public.claim_fixture_scope_rows(actor integer)
RETURNS TABLE(scope_id uuid, project_id uuid, project_code text, contract_id uuid, contract_code text,
              revision_id uuid, revision_no integer, component_id uuid, component_code text, pricing_method text)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT g.id,p.id,p.code,k.id,k.code,r.id,r.revision_no,c.id,c.component_code,c.pricing_method
 FROM public.claim_evidence_fixturescope g
 JOIN public.auth_user u ON u.id=g.employee_id AND u.is_active
 JOIN public.projects_project p ON p.id=g.project_id AND p.status='ACTIVE'
 JOIN public.contracts_contractcomponent c ON c.id=g.component_id
 JOIN public.contracts_contractrevision r ON r.id=c.revision_id AND r.status='APPROVED'
 JOIN public.contracts_ownercontract k ON k.id=r.contract_id AND k.project_id=p.id AND k.status='ACTIVE'
 WHERE g.active AND g.employee_id=actor
 AND EXISTS (SELECT FROM public.auth_user_groups m JOIN public.auth_group a ON a.id=m.group_id
             WHERE m.user_id=u.id AND a.name='ERP_EMPLOYEE')
 AND EXISTS (SELECT FROM public.access_control_projectaccess a
             WHERE a.user_id=actor AND a.project_id=p.id AND a.active AND a.role='OPERATOR')
$$;

CREATE FUNCTION public.claim_fixture_read(actor integer, evidence_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 PERFORM public.claim_fixture_runtime();
 IF NOT EXISTS (SELECT FROM public.claim_fixture_scope_rows(actor)) THEN
  RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501';
 END IF;
 IF evidence_key IS NULL THEN
  RETURN jsonb_build_object(
   'candidates',coalesce((
     SELECT jsonb_agg(jsonb_build_object('scope',g.scope_id,'id',s.id,'reference',s.reference,
                    'project_code',g.project_code,'component_code',g.component_code) ORDER BY s.reference)
     FROM public.claim_fixture_scope_rows(actor) g
     JOIN public.claim_evidence_fixturesource s ON (s.project_id,s.revision_id,s.component_id)
                                                  =(g.project_id,g.revision_id,g.component_id)
   ),'[]'::jsonb),
   'evidence', coalesce((
     SELECT jsonb_agg(jsonb_build_object('id',e.id,'reference',e.identity_snapshot->>'reference')
                       ORDER BY e.recorded_at,e.id)
     FROM public.claim_evidence_fixtureevidence e
     JOIN public.claim_fixture_scope_rows(actor) g ON g.scope_id=e.scope_id
   ),'[]'::jsonb));
 END IF;
 SELECT e.identity_snapshot INTO result FROM public.claim_evidence_fixtureevidence e
 JOIN public.claim_fixture_scope_rows(actor) g ON g.scope_id=e.scope_id
 WHERE e.id=evidence_key;
 IF result IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501'; END IF;
 RETURN result;
END
$$;

CREATE FUNCTION public.claim_fixture_record(actor integer, scope_key uuid, source_key uuid)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE candidate jsonb; result uuid;
BEGIN
 PERFORM public.claim_fixture_runtime();
 PERFORM public.erp_lock_authorization();
 -- The scope row serializes registration and named-scope revocation. Contract
 -- identity and chosen source stay fixed while the positive snapshot is built.
 PERFORM FROM public.claim_evidence_fixturescope g
 WHERE g.id=scope_key AND g.employee_id=actor AND g.active FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501'; END IF;
 PERFORM FROM public.claim_evidence_fixturesource s
 JOIN public.projects_project p ON p.id=s.project_id
 JOIN public.contracts_contractcomponent c ON c.id=s.component_id AND c.revision_id=s.revision_id
 JOIN public.contracts_contractrevision r ON r.id=s.revision_id
 JOIN public.contracts_ownercontract k ON k.id=r.contract_id AND k.project_id=p.id
 JOIN public.claim_evidence_fixturescope g ON g.id=scope_key AND g.project_id=p.id AND g.component_id=c.id
 WHERE s.id=source_key FOR SHARE OF s,p,c,r,k;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501'; END IF;
 SELECT to_jsonb(g)-'scope_id' || jsonb_build_object('source_id',s.id,'reference',s.reference,
                              'source_type',s.source_type,'source_date',s.source_date)
 INTO candidate FROM public.claim_fixture_scope_rows(actor) g
 JOIN public.claim_evidence_fixturesource s ON (s.project_id,s.revision_id,s.component_id)
                                               =(g.project_id,g.revision_id,g.component_id)
 WHERE g.scope_id=scope_key AND s.id=source_key;
 IF candidate IS NULL THEN RAISE EXCEPTION 'Unavailable synthetic claim evidence' USING ERRCODE='42501'; END IF;
 SELECT e.id INTO result FROM public.claim_evidence_fixtureevidence e
 WHERE e.scope_id=scope_key AND e.source_id=source_key;
 IF FOUND THEN RETURN result; END IF;
 INSERT INTO public.claim_evidence_fixtureevidence(id,scope_id,source_id,identity_snapshot,recorded_at,status)
 VALUES (gen_random_uuid(),scope_key,source_key,candidate,clock_timestamp(),'EVIDENCE_REVIEW')
 RETURNING id INTO result;
 RETURN result;
END
$$;

CREATE FUNCTION public.claim_fixture_freeze()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 RAISE EXCEPTION 'Synthetic claim evidence and source identities are immutable' USING ERRCODE='23514';
END
$$;
CREATE FUNCTION public.claim_fixture_keep_scope_identity()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF (NEW.id,NEW.employee_id,NEW.project_id,NEW.component_id) IS DISTINCT FROM
    (OLD.id,OLD.employee_id,OLD.project_id,OLD.component_id) THEN
  RAISE EXCEPTION 'Synthetic claim evidence scope identity is immutable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER claim_fixture_freeze_source BEFORE UPDATE OR DELETE ON public.claim_evidence_fixturesource
 FOR EACH ROW EXECUTE FUNCTION public.claim_fixture_freeze();
CREATE TRIGGER claim_fixture_freeze_evidence BEFORE UPDATE OR DELETE ON public.claim_evidence_fixtureevidence
 FOR EACH ROW EXECUTE FUNCTION public.claim_fixture_freeze();
CREATE TRIGGER claim_fixture_keep_scope BEFORE UPDATE ON public.claim_evidence_fixturescope
 FOR EACH ROW EXECUTE FUNCTION public.claim_fixture_keep_scope_identity();
REVOKE ALL ON TABLE public.claim_evidence_fixturescope,public.claim_evidence_fixturesource,
 public.claim_evidence_fixtureevidence FROM PUBLIC;
REVOKE ALL ON FUNCTION public.claim_fixture_runtime(),public.claim_fixture_scope_rows(integer),
 public.claim_fixture_read(integer,uuid),public.claim_fixture_record(integer,uuid,uuid),
 public.claim_fixture_freeze(),public.claim_fixture_keep_scope_identity() FROM PUBLIC;

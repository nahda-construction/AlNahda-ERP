CREATE TABLE tm_template(version int PRIMARY KEY, approved_by int REFERENCES auth_user,
  approved_at timestamptz, guard boolean);
CREATE TABLE tm_leaf(version int REFERENCES tm_template, item text, title varchar(160) NOT NULL,
  unit varchar(24) NOT NULL, PRIMARY KEY(version,item));
CREATE TABLE tm_scope(project uuid PRIMARY KEY REFERENCES projects_project,
  parent uuid NOT NULL REFERENCES projects_worknode, guard boolean);
CREATE TABLE tm_right(project uuid REFERENCES tm_scope, actor int REFERENCES auth_user,
  duty text NOT NULL, active boolean NOT NULL DEFAULT true, guard boolean, PRIMARY KEY(project,actor));
CREATE TABLE tm_source(project uuid PRIMARY KEY REFERENCES tm_scope, body bytea NOT NULL,
  stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED);
CREATE TABLE tm_event(project uuid REFERENCES tm_scope, action text, actor int NOT NULL,
  signature text NOT NULL, body bytea NOT NULL, stamp text GENERATED ALWAYS AS (encode(sha256(body),'hex')) STORED,
  receipt uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(), created timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(project,action), FOREIGN KEY(project,actor) REFERENCES tm_right(project,actor));
CREATE TABLE tm_retry(token uuid PRIMARY KEY, receipt uuid NOT NULL REFERENCES tm_event(receipt));
CREATE TABLE tm_copy(project uuid REFERENCES tm_scope, version int, item text, node uuid UNIQUE REFERENCES projects_worknode,
  PRIMARY KEY(project,item), FOREIGN KEY(version,item) REFERENCES tm_leaf);
GRANT SELECT ON tm_template,tm_leaf,tm_scope,tm_right,tm_source,tm_event,tm_retry,tm_copy,
  projects_project,projects_worknode,contracts_ownercontract,contracts_contractrevision,contracts_contractcomponent,
  auth_user,auth_user_groups,auth_group,auth_group_permissions,auth_permission,auth_user_user_permissions,
  django_content_type,access_control_projectaccess TO tm_web;
GRANT UPDATE(guard) ON tm_scope,tm_right,tm_template TO tm_web;
GRANT INSERT ON tm_event,tm_retry TO tm_web;
GRANT SELECT,INSERT,UPDATE,DELETE ON django_session TO tm_web;
GRANT EXECUTE ON FUNCTION budget_scope_read_lock(uuid) TO tm_web;
GRANT SELECT ON budgets_budgetscope,budgets_budgetversion,budgets_budgetapproval,
 budgets_budgetcancellation,budgets_budgetline,budgets_budgetresource,budgets_budgetcoverage TO tm_web;

-- Join the established permission order without exposing the anchor table.
CREATE FUNCTION tm_guard() RETURNS void LANGUAGE sql SECURITY DEFINER
 SET search_path=pg_catalog AS $$ SELECT public.erp_lock_authorization() $$;
REVOKE ALL ON FUNCTION tm_guard() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tm_guard() TO tm_web;

CREATE FUNCTION tm_stabilize(p uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
 SET search_path=pg_catalog,public AS $$
BEGIN
 PERFORM 1 FROM projects_project WHERE id=p FOR SHARE;
 PERFORM 1 FROM projects_worknode WHERE project_id=p ORDER BY id FOR SHARE;
 PERFORM 1 FROM contracts_contractrevision r JOIN contracts_ownercontract c ON c.id=r.contract_id
 WHERE c.project_id=p FOR SHARE OF r,c;
 PERFORM 1 FROM tm_source WHERE project=p FOR SHARE;
END $$;
REVOKE ALL ON FUNCTION tm_stabilize(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tm_stabilize(uuid) TO tm_web;

-- Fixed laboratory commands. No generic node write grant for the web role.
CREATE FUNCTION tm_apply(p uuid, who int, op text, v int, label text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE parent_node uuid; leaf record; new_node uuid;
BEGIN
 SELECT s.parent INTO STRICT parent_node FROM tm_scope s JOIN projects_project a ON a.id=s.project
 JOIN projects_worknode w ON w.id=s.parent AND w.project_id=s.project
 JOIN tm_right r ON r.project=s.project JOIN auth_user u ON u.id=r.actor
 JOIN access_control_projectaccess m ON m.project_id=s.project AND m.user_id=u.id
 WHERE s.project=p AND a.status='ACTIVE' AND w.status='ACTIVE' AND w.node_type='SCOPE'
 AND r.active AND u.is_active AND r.actor=who AND m.active AND
 ((op='publish' AND r.duty='library' AND m.role='MANAGER' AND a.code='DEMO-A')
 OR (op IN ('copy','rename') AND r.duty='copy' AND m.role='OPERATOR'))
 FOR SHARE OF w,a,r,u,m;
 IF op='publish' THEN
   UPDATE tm_template SET approved_by=who,approved_at=clock_timestamp() WHERE version=2 AND v=2 AND approved_by IS NULL;
   IF NOT FOUND THEN RAISE check_violation; END IF;
 ELSIF op='copy' THEN
   PERFORM 1 FROM tm_template WHERE version=v AND approved_by IS NOT NULL AND approved_at<=clock_timestamp() FOR SHARE;
   IF NOT FOUND THEN RAISE check_violation; END IF;
   FOR leaf IN SELECT * FROM tm_leaf WHERE version=v ORDER BY item LOOP
     new_node:=gen_random_uuid();
     INSERT INTO projects_worknode(id,project_id,parent_id,parent_type,node_type,code,name,status,unit)
     VALUES(new_node,p,parent_node,'SCOPE','ITEM','TM-'||leaf.item,leaf.title,'ACTIVE',leaf.unit);
     INSERT INTO tm_copy VALUES(p,v,leaf.item,new_node);
   END LOOP;
 ELSIF op='rename' THEN
   UPDATE projects_worknode w SET name=label FROM tm_copy c
   WHERE c.project=p AND c.node=w.id AND c.version=v AND c.item='1'
     AND w.parent_id=parent_node AND w.project_id=p AND w.status='ACTIVE' AND length(trim(label)) BETWEEN 1 AND 160
     AND NOT EXISTS(SELECT FROM budgets_budgetline l WHERE l.work_node_id=w.id);
   IF NOT FOUND THEN RAISE check_violation; END IF;
 END IF;
END $$;
REVOKE ALL ON FUNCTION tm_apply(uuid,int,text,int,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tm_apply(uuid,int,text,int,text) TO tm_web;

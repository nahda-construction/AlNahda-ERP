CREATE SCHEMA stage_synthetic;
REVOKE ALL ON SCHEMA stage_synthetic FROM PUBLIC;
CREATE TABLE stage_synthetic.actor(
  id integer PRIMARY KEY, name text UNIQUE NOT NULL, user_type text NOT NULL, password text NOT NULL, active boolean NOT NULL
);
CREATE TABLE stage_synthetic.project(id uuid PRIMARY KEY,label text NOT NULL);
CREATE TABLE stage_synthetic.item(
  id uuid PRIMARY KEY, project uuid REFERENCES stage_synthetic.project, label text NOT NULL, open boolean NOT NULL,
  UNIQUE(project,id)
);
CREATE TABLE stage_synthetic.assignment(
  actor integer REFERENCES stage_synthetic.actor, project uuid, item uuid, active boolean NOT NULL,
  PRIMARY KEY(actor,project,item), FOREIGN KEY(project,item) REFERENCES stage_synthetic.item(project,id)
);
CREATE TABLE stage_synthetic.source_evidence(
  id uuid PRIMARY KEY, project uuid, item uuid, label text NOT NULL, units text NOT NULL,
  FOREIGN KEY(project,item) REFERENCES stage_synthetic.item(project,id)
);
CREATE TABLE stage_synthetic.draft(
  id uuid PRIMARY KEY, actor integer, project uuid, item uuid, project_label text NOT NULL, item_label text NOT NULL,
  start_date date NOT NULL, end_date date NOT NULL, title text NOT NULL, note text NOT NULL,
  made_at timestamptz NOT NULL DEFAULT clock_timestamp(), status text NOT NULL DEFAULT 'DRAFT',
  FOREIGN KEY(actor,project,item) REFERENCES stage_synthetic.assignment(actor,project,item),
  CHECK(start_date<=end_date AND status='DRAFT' AND char_length(title) BETWEEN 1 AND 120 AND char_length(note) BETWEEN 1 AND 2000)
);

CREATE FUNCTION stage_synthetic.fixture_runtime()
RETURNS void LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
BEGIN
  IF current_database() !~ '^erp_staff_draft_[a-f0-9]{12}$' OR session_user !~ '^erp_stdraft_[a-f0-9]{10}$'
     OR host(inet_server_addr())<>'127.0.0.1' OR current_setting('transaction_isolation')<>'read committed' THEN
    RAISE EXCEPTION 'Not a dedicated synthetic runtime' USING ERRCODE='42501';
  END IF;
END
$$;

CREATE FUNCTION stage_synthetic.fixture_login(username text)
RETURNS TABLE(id integer,password text) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
  PERFORM stage_synthetic.fixture_runtime();
  RETURN QUERY SELECT a.id,a.password FROM stage_synthetic.actor a
   WHERE a.name=username AND a.active AND a.user_type='NAMED_ENGINEER';
END
$$;

CREATE FUNCTION stage_synthetic.scope_for(actor_key integer,project_key uuid,item_key uuid,writes boolean)
RETURNS TABLE(project_label text,item_label text) LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  PERFORM stage_synthetic.fixture_runtime();
  IF writes THEN
    RETURN QUERY SELECT p.label,i.label FROM stage_synthetic.assignment g
    JOIN stage_synthetic.actor a ON a.id=g.actor
    JOIN stage_synthetic.item i ON (i.project,i.id)=(g.project,g.item)
    JOIN stage_synthetic.project p ON p.id=g.project
    WHERE g.actor=actor_key AND g.project=project_key AND g.item=item_key AND g.active AND a.active
       AND a.user_type='NAMED_ENGINEER' AND i.open FOR SHARE OF g,a,i,p;
  ELSE
    RETURN QUERY SELECT p.label,i.label FROM stage_synthetic.assignment g
    JOIN stage_synthetic.actor a ON a.id=g.actor
    JOIN stage_synthetic.item i ON (i.project,i.id)=(g.project,g.item)
    JOIN stage_synthetic.project p ON p.id=g.project
    WHERE g.actor=actor_key AND g.project=project_key AND g.item=item_key AND g.active AND a.active
       AND a.user_type='NAMED_ENGINEER' AND i.open;
  END IF;
  IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic assignment' USING ERRCODE='42501'; END IF;
END
$$;

CREATE FUNCTION stage_synthetic.fixture_read(actor_key integer,project_key uuid,item_key uuid,draft_key uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE labels record; result jsonb;
BEGIN
  SELECT * INTO STRICT labels FROM stage_synthetic.scope_for(actor_key,project_key,item_key,false);
  IF draft_key IS NULL THEN
    RETURN jsonb_build_object('project_label',labels.project_label,'item_label',labels.item_label);
  END IF;
  SELECT jsonb_build_object('project_label',d.project_label,'item_label',d.item_label,'id',d.id,
      'start_date',d.start_date,'end_date',d.end_date,'title',d.title,'note',d.note,'status',d.status)
  INTO result FROM stage_synthetic.draft d
  WHERE (d.id,d.actor,d.project,d.item)=(draft_key,actor_key,project_key,item_key);
  IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable synthetic draft' USING ERRCODE='42501'; END IF;
  RETURN result;
END
$$;

CREATE FUNCTION stage_synthetic.fixture_create(actor_key integer,project_key uuid,item_key uuid,
  first_date date,last_date date,title_text text,note_text text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE labels record; created uuid:=gen_random_uuid();
BEGIN
  SELECT * INTO STRICT labels FROM stage_synthetic.scope_for(actor_key,project_key,item_key,true);
  IF first_date IS NULL OR last_date IS NULL OR first_date>last_date OR title_text IS NULL OR note_text IS NULL
     OR char_length(title_text)>120 OR char_length(note_text)>2000 OR title_text ~ '^[[:space:]]*$'
     OR note_text ~ '^[[:space:]]*$' THEN
    RAISE EXCEPTION 'Invalid synthetic text or reporting dates' USING ERRCODE='22023';
  END IF;
  INSERT INTO stage_synthetic.draft(id,actor,project,item,project_label,item_label,start_date,end_date,title,note)
  VALUES(created,actor_key,project_key,item_key,labels.project_label,labels.item_label,first_date,last_date,title_text,note_text);
  RETURN created;
END
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA stage_synthetic FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA stage_synthetic FROM PUBLIC;

-- Tenant-scoped metadata, lineage, projections, audit and outbox.
-- Every child row references its parent through (tenant_id, id), so a row can never point
-- at another tenant's record even if application code is wrong.

CREATE TABLE tenants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug text NOT NULL UNIQUE,
  name text NOT NULL,
  policy jsonb NOT NULL DEFAULT '{}',
  quota_bytes bigint NOT NULL DEFAULT 5368709120,
  quota_active_runs int NOT NULL DEFAULT 4,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  issuer text NOT NULL,
  subject text NOT NULL,
  display_name text NOT NULL,
  UNIQUE (issuer, subject)
);

CREATE TABLE memberships (
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  user_id uuid NOT NULL REFERENCES users(id),
  role text NOT NULL CHECK (role IN ('viewer','analyst','reviewer','operator')),
  can_access_raw boolean NOT NULL DEFAULT false,
  can_download_models boolean NOT NULL DEFAULT false,
  PRIMARY KEY (tenant_id, user_id)
);

CREATE TABLE sessions (
  token_hash bytea PRIMARY KEY,
  tenant_id uuid NOT NULL,
  user_id uuid NOT NULL,
  csrf_token text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  FOREIGN KEY (tenant_id, user_id) REFERENCES memberships(tenant_id, user_id) ON DELETE CASCADE
);

CREATE TABLE projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);

CREATE TABLE datasets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, project_id, name),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id)
);

CREATE TABLE uploads (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  dataset_name text NOT NULL,
  file_format text NOT NULL,
  declared_bytes bigint NOT NULL CHECK (declared_bytes > 0),
  received_bytes bigint,
  received_sha256 text,
  storage_key text NOT NULL,
  status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved','received','completed','expired')),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id)
);
CREATE INDEX uploads_open ON uploads (expires_at) WHERE status IN ('reserved','received');

CREATE TABLE dataset_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  upload_id uuid NOT NULL,
  number int NOT NULL,
  file_format text NOT NULL,
  bytes bigint NOT NULL,
  sha256 text NOT NULL,
  storage_key text NOT NULL,
  status text NOT NULL DEFAULT 'inspecting' CHECK (status IN ('inspecting','ready','rejected','deleted')),
  scan_verdict text CHECK (scan_verdict IN ('clean','infected','not_scanned')),
  inspection jsonb,
  error_code text,
  error_message text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id),
  UNIQUE (tenant_id, dataset_id, number),
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES uploads(tenant_id, id)
);

CREATE TABLE workflow_templates (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  draft_graph jsonb NOT NULL,
  draft_revision int NOT NULL DEFAULT 1,
  created_by uuid NOT NULL REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);

CREATE TABLE runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  dataset_version_id uuid NOT NULL,
  mode text NOT NULL CHECK (mode IN ('luna','template')),
  status text NOT NULL DEFAULT 'pending',
  revision int NOT NULL DEFAULT 1,
  data_contract jsonb NOT NULL DEFAULT '{}',
  prediction_contract jsonb,
  budget jsonb NOT NULL,
  policy jsonb NOT NULL,
  plan_revision_id uuid,
  last_seq bigint NOT NULL DEFAULT 0,
  error_code text,
  error_message text,
  request_key text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  purged_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, request_key),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id),
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);
CREATE INDEX runs_recent ON runs (tenant_id, created_at DESC);

CREATE TABLE plan_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  source text NOT NULL CHECK (source IN ('bootstrap','luna','replan','template')),
  template_id uuid,
  run_id uuid,
  number int NOT NULL,
  graph jsonb NOT NULL,
  digest text NOT NULL,
  previous_digest text,
  reason text,
  planner text,
  fallback_reason text,
  decisions jsonb NOT NULL DEFAULT '[]',
  steps jsonb NOT NULL DEFAULT '[]',
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, template_id, number),
  UNIQUE (tenant_id, run_id, number),
  CHECK ((template_id IS NULL) <> (run_id IS NULL)),
  FOREIGN KEY (tenant_id, template_id) REFERENCES workflow_templates(tenant_id, id),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
ALTER TABLE runs ADD FOREIGN KEY (tenant_id, plan_revision_id) REFERENCES plan_revisions(tenant_id, id);

CREATE TABLE node_states (
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  node_id text NOT NULL,
  kind text NOT NULL,
  state text NOT NULL,
  progress real NOT NULL DEFAULT 0,
  progress_code text,
  attempts int NOT NULL DEFAULT 0,
  reason text,
  receipt jsonb,
  started_at timestamptz,
  finished_at timestamptz,
  PRIMARY KEY (run_id, node_id),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);

CREATE TABLE node_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  node_id text NOT NULL,
  attempt int NOT NULL,
  worker text NOT NULL,
  outcome text NOT NULL DEFAULT 'started'
    CHECK (outcome IN ('started','committed','recovered','failed','cancelled','lost')),
  error_code text,
  queue_seconds real,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE INDEX node_attempts_run ON node_attempts (run_id, started_at);

-- One committed manifest per operation key: tenant + run + node + inputs + recipe.
CREATE TABLE manifests (
  op_key text PRIMARY KEY,
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  node_id text NOT NULL,
  status text NOT NULL CHECK (status IN ('reserved','committed')),
  attempt_token uuid NOT NULL,
  receipt jsonb,
  reserved_at timestamptz NOT NULL DEFAULT now(),
  committed_at timestamptz,
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE UNIQUE INDEX manifests_one_commit ON manifests (run_id, node_id, op_key) WHERE status = 'committed';

CREATE TABLE artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  node_id text NOT NULL,
  op_key text NOT NULL REFERENCES manifests(op_key),
  name text NOT NULL,
  kind text NOT NULL,
  port text,
  media_type text NOT NULL,
  sensitivity text NOT NULL CHECK (sensitivity IN ('aggregate','internal','restricted')),
  retention_class text NOT NULL,
  storage_key text NOT NULL UNIQUE,
  sha256 text NOT NULL,
  bytes bigint NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (op_key, name),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE INDEX artifacts_run ON artifacts (run_id);

CREATE TABLE reviews (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  node_id text NOT NULL,
  plan_digest text NOT NULL,
  reason text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','approved','rejected','expired','cancelled')),
  decided_by uuid REFERENCES users(id),
  decided_at timestamptz,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (run_id, node_id, plan_digest),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);

CREATE TABLE run_commands (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  action text NOT NULL CHECK (action IN ('pause','resume','cancel','approve','reject')),
  node_id text,
  status text NOT NULL DEFAULT 'accepted' CHECK (status IN ('accepted','applied','rejected')),
  detail text,
  requested_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  settled_at timestamptz,
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);

CREATE TABLE run_events (
  run_id uuid NOT NULL,
  seq bigint NOT NULL,
  tenant_id uuid NOT NULL,
  type text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, seq),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);

CREATE TABLE audit_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  actor_id uuid REFERENCES users(id),
  action text NOT NULL,
  object_type text NOT NULL,
  object_id text NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_recent ON audit_events (tenant_id, id DESC);

CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON audit_events
  FOR EACH ROW EXECUTE FUNCTION refuse_change();

CREATE FUNCTION refuse_plan_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.graph IS DISTINCT FROM OLD.graph OR NEW.digest <> OLD.digest THEN
    RAISE EXCEPTION 'published plan revisions are immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER plan_revisions_immutable BEFORE UPDATE ON plan_revisions
  FOR EACH ROW EXECUTE FUNCTION refuse_plan_change();

CREATE TABLE outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  topic text NOT NULL,
  key text NOT NULL,
  payload jsonb NOT NULL DEFAULT '{}',
  attempts int NOT NULL DEFAULT 0,
  available_at timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now(),
  done_at timestamptz,
  last_error text,
  UNIQUE (topic, key)
);
CREATE INDEX outbox_ready ON outbox (available_at) WHERE done_at IS NULL;

CREATE TABLE deletions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  dataset_version_id uuid NOT NULL,
  requested_by uuid NOT NULL REFERENCES users(id),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed')),
  receipt jsonb,
  requested_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE (tenant_id, dataset_version_id),
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);

CREATE TABLE worker_heartbeats (
  worker text PRIMARY KEY,
  queues text[] NOT NULL,
  seen_at timestamptz NOT NULL DEFAULT now()
);

-- Development only: a one-shot crash point, consumed atomically. Ignored unless
-- LUNA_ENV=dev and LUNA_FAULT_INJECTION=1.
CREATE TABLE dev_faults (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  point text NOT NULL CHECK (point IN ('before_commit','after_commit')),
  node_kind text NOT NULL,
  consumed_at timestamptz
);

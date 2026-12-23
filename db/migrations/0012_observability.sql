-- What the System page, the run timeline and alerts are built from: ids, codes and measurements only.

-- Work outside a stage, such as checking a file or planning. Stages keep their own node_attempts.
CREATE TABLE work_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  work text NOT NULL,  -- check_file | plan_initial | plan_replan; other parts of the product may add their own
  subject uuid NOT NULL,  -- the run or the dataset version it was for
  run_id uuid,
  attempt int NOT NULL,
  worker text NOT NULL,
  outcome text NOT NULL DEFAULT 'started' CHECK (outcome IN ('started','committed','failed','cancelled','lost')),
  error_code text,
  queue_seconds real,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE INDEX work_attempts_subject ON work_attempts (subject, started_at);
CREATE INDEX work_attempts_recent ON work_attempts (tenant_id, started_at);
CREATE INDEX node_attempts_recent ON node_attempts (tenant_id, started_at);

-- Every attempt that failed, or was lost with its worker, in stages and other work alike.
CREATE VIEW failed_attempts AS
  SELECT tenant_id, CASE outcome WHEN 'lost' THEN 'worker_lost' ELSE coalesce(error_code, 'internal') END AS code, coalesce(finished_at, started_at) AS at
    FROM node_attempts WHERE outcome IN ('failed','lost')
  UNION ALL
  SELECT tenant_id, CASE outcome WHEN 'lost' THEN 'worker_lost' ELSE coalesce(error_code, 'internal') END, coalesce(finished_at, started_at)
    FROM work_attempts WHERE outcome IN ('failed','lost');

-- Every request to a model provider: how long it took and what it used, never what was said.
CREATE TABLE model_calls (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  run_id uuid,
  purpose text NOT NULL,  -- plan; other parts of the product add their own
  model text NOT NULL,
  outcome text NOT NULL CHECK (outcome IN ('ok','failed')),
  error_code text,
  seconds real NOT NULL,
  input_tokens int,
  output_tokens int,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE INDEX model_calls_recent ON model_calls (tenant_id, created_at);

-- The parts this installation is made of, as last measured by the dispatcher. Shared by all organizations.
CREATE TABLE component_checks (
  component text PRIMARY KEY,
  state text NOT NULL CHECK (state IN ('ok','down','off')),
  reason text,
  seconds real,
  detail jsonb NOT NULL DEFAULT '{}',
  since timestamptz NOT NULL DEFAULT now(),
  checked_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE component_samples (
  component text NOT NULL,
  at timestamptz NOT NULL DEFAULT now(),
  ok boolean NOT NULL,
  seconds real,
  PRIMARY KEY (component, at)
);
CREATE INDEX component_samples_at ON component_samples (at);

-- Rules are off until an admin turns them on.
CREATE TABLE alert_rules (
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  kind text NOT NULL,
  enabled boolean NOT NULL,
  threshold int NOT NULL,
  updated_by uuid NOT NULL REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, kind)
);
CREATE TABLE alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  kind text NOT NULL,
  subject text NOT NULL,  -- a run id, a component or an error code
  detail jsonb NOT NULL DEFAULT '{}',
  opened_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz,
  acknowledged_by uuid REFERENCES users(id),
  acknowledged_at timestamptz
);
CREATE UNIQUE INDEX alerts_open ON alerts (tenant_id, kind, subject) WHERE resolved_at IS NULL;
CREATE INDEX alerts_recent ON alerts (tenant_id, opened_at DESC);

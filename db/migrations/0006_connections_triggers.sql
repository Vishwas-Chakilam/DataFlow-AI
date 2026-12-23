-- Connections to customers' data stores, and runs that start by themselves.

-- Servers an admin approved, within the ceiling the installation sets. Nothing else can be reached.
CREATE TABLE approved_hosts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  host text NOT NULL,
  port int NOT NULL CHECK (port BETWEEN 1 AND 65535),
  approved_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, host, port)
);

CREATE TABLE connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  kind text NOT NULL CHECK (kind IN ('postgresql','mysql','sqlserver','mongodb','s3','web')),
  host text NOT NULL,
  port int NOT NULL CHECK (port BETWEEN 1 AND 65535),
  database_name text NOT NULL,  -- the bucket, for s3; the start of every path, for web
  username text NOT NULL,       -- the access key ID, for s3; the header's name, for web
  region text,
  tls text NOT NULL DEFAULT 'verify' CHECK (tls IN ('verify','unverified','off')),
  ca_pem text,
  secret bytea NOT NULL,        -- sealed; see luna_platform/sealing.py
  key_id text NOT NULL,
  revision int NOT NULL DEFAULT 1,
  check_id uuid,
  check_status text CHECK (check_status IN ('running','ok','failed')),
  check_code text,
  check_message text,
  checked_at timestamptz,
  catalog jsonb,                -- tables and columns the account may read, from the last check
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, name)
);

-- One table (or bucket prefix) that feeds one dataset of a project, and how far it has been read.
CREATE TABLE import_sources (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  connection_id uuid NOT NULL,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  schema_name text,
  table_name text NOT NULL,     -- the prefix, for s3; the path, for web
  columns text[] NOT NULL DEFAULT '{}',  -- none means every column
  options jsonb NOT NULL DEFAULT '{}',   -- for web: where the records are, and how to ask for more
  cursor_column text,
  cursor_value text,            -- rows up to and including this value are already here
  marker text,                  -- identifies the last content, to tell when nothing changed
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, project_id, name),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id),
  FOREIGN KEY (tenant_id, connection_id) REFERENCES connections(tenant_id, id) ON DELETE CASCADE
);

-- An import shares its ID with the upload it fills, so an interrupted one is cleaned up like any other upload.
CREATE TABLE imports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  tenant_id uuid NOT NULL,
  source_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','imported','unchanged','failed')),
  row_count bigint,
  dataset_version_id uuid,
  error_code text,
  error_message text,
  requested_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES import_sources(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);
CREATE INDEX imports_recent ON imports (source_id, seq DESC);
CREATE UNIQUE INDEX imports_one_open ON imports (source_id) WHERE status IN ('queued','running');

-- Where an imported file came from: connection name, table and time. Removed with the dataset.
ALTER TABLE dataset_versions ADD COLUMN origin jsonb;

CREATE TABLE triggers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  kind text NOT NULL CHECK (kind IN ('schedule','arrival','api')),
  source_id uuid,               -- import from here first, or
  dataset_id uuid,              -- use the newest version of this dataset
  setup_run_id uuid,            -- repeat the setup of this run, or
  plan_revision_id uuid,        -- run this published workflow; with neither, only import
  schedule jsonb,               -- set for schedules, and for arrival checks on a source
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused')),
  pause_reason text,
  failures int NOT NULL DEFAULT 0,
  revision int NOT NULL DEFAULT 1,
  token_hash bytea UNIQUE,
  owner_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CHECK (num_nonnulls(source_id, dataset_id) <= 1),  -- none once the connection was deleted
  CHECK (num_nonnulls(setup_run_id, plan_revision_id) <= 1),
  CHECK (token_hash IS NULL OR kind = 'api'),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES import_sources(tenant_id, id) ON DELETE SET NULL (source_id),
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id),
  FOREIGN KEY (tenant_id, setup_run_id) REFERENCES runs(tenant_id, id),
  FOREIGN KEY (tenant_id, plan_revision_id) REFERENCES plan_revisions(tenant_id, id)
);
CREATE INDEX triggers_project ON triggers (tenant_id, project_id);
CREATE INDEX triggers_dataset ON triggers (dataset_id) WHERE kind = 'arrival';

-- Every time a trigger fired, whether or not a run came of it.
CREATE TABLE trigger_firings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  tenant_id uuid NOT NULL,
  trigger_id uuid NOT NULL,
  cause text NOT NULL CHECK (cause IN ('schedule','arrival','api','manual')),
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued','running','succeeded','failed','stopped','skipped','no_new_data')),
  reason_code text,
  reason text,
  repeats int NOT NULL DEFAULT 1,  -- checks in a row that found nothing are kept as one entry
  idempotency_key text NOT NULL,
  import_id uuid,
  dataset_version_id uuid,
  run_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (trigger_id, idempotency_key),
  FOREIGN KEY (tenant_id, trigger_id) REFERENCES triggers(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, import_id) REFERENCES imports(tenant_id, id) ON DELETE SET NULL (import_id),
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id)
);
CREATE INDEX trigger_firings_recent ON trigger_firings (trigger_id, seq DESC);
CREATE INDEX trigger_firings_run ON trigger_firings (run_id) WHERE run_id IS NOT NULL;
CREATE UNIQUE INDEX trigger_firings_one_open ON trigger_firings (trigger_id) WHERE status IN ('queued','running');

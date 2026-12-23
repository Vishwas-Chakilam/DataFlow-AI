-- Questions about a run's cleaned table, what people said its columns mean, and saved dashboards.
-- Independent of 0010 to 0012, so it may run before or after them.

-- What a person said the columns of a dataset mean. Used by every later run of the same dataset.
CREATE TABLE dataset_meanings (
  tenant_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  meanings jsonb NOT NULL,  -- the same fields as a data contract: row_meaning, meanings, units
  updated_by uuid NOT NULL REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, dataset_id),
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id)
);

-- One question, or all findings worked out again, about one run. The worker writes the result.
CREATE TABLE explorations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('question','findings')),
  question jsonb,
  question_digest text NOT NULL,
  meanings jsonb NOT NULL,  -- as they were when this was asked
  digest text NOT NULL,     -- the question and the meanings together
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
  result jsonb,
  error_code text,
  error_message text,
  requested_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  requested_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (run_id, digest),
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id),
  CHECK ((kind = 'question') = (question IS NOT NULL)),
  CHECK ((status = 'done') = (result IS NOT NULL))
);
CREATE INDEX explorations_open ON explorations (tenant_id) WHERE status IN ('queued','running');
CREATE INDEX explorations_answers ON explorations (run_id, question_digest, requested_at DESC);

CREATE TABLE dashboards (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  revision int NOT NULL DEFAULT 1,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id)
);

-- A tile keeps a question, not figures. Its figures come from the newest finished run of the dataset.
CREATE TABLE dashboard_tiles (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  dashboard_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  position int NOT NULL,
  width text NOT NULL DEFAULT 'half' CHECK (width IN ('half','full')),
  heading text CHECK (length(heading) BETWEEN 1 AND 160),
  question jsonb NOT NULL,
  question_digest text NOT NULL,
  added_by uuid NOT NULL REFERENCES users(id),
  added_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (dashboard_id, dataset_id, question_digest),
  FOREIGN KEY (tenant_id, dashboard_id) REFERENCES dashboards(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id)
);
CREATE INDEX dashboard_tiles_dataset ON dashboard_tiles (tenant_id, dataset_id);

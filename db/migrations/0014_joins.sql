-- Combining files: the jobs that suggest, preview and build, and which versions a combined file was made from.
-- Needs only 0001, so it may run before or after the migrations numbered between.

CREATE TABLE join_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('suggest','preview','build')),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','done','failed','removed')),
  source_ids uuid[] NOT NULL,
  recipe jsonb,                      -- column names only, never values
  skipped jsonb NOT NULL DEFAULT '{}',
  result jsonb,                      -- counts, column names and reasons, never values
  sample_key text,                   -- a few result rows, kept in object storage and only for a short time
  want_sample boolean NOT NULL DEFAULT false,
  preview_id uuid REFERENCES join_jobs(id),
  dataset_name text,
  target_dataset_id uuid,            -- set when an existing combined file gets a new version
  output_version_id uuid,
  error_code text,
  error_message text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id),
  FOREIGN KEY (tenant_id, target_dataset_id) REFERENCES datasets(tenant_id, id),
  FOREIGN KEY (tenant_id, output_version_id) REFERENCES dataset_versions(tenant_id, id),
  CHECK (kind <> 'build' OR preview_id IS NOT NULL)
);
CREATE INDEX join_jobs_project ON join_jobs (tenant_id, project_id, created_at DESC);
CREATE INDEX join_jobs_sources ON join_jobs USING gin (source_ids);
CREATE UNIQUE INDEX join_jobs_one_build ON join_jobs (preview_id) WHERE kind = 'build' AND status IN ('queued','done');
CREATE UNIQUE INDEX join_jobs_output ON join_jobs (output_version_id) WHERE output_version_id IS NOT NULL;

CREATE TABLE dataset_sources (
  tenant_id uuid NOT NULL,
  dataset_version_id uuid NOT NULL,  -- the combined file
  position int NOT NULL,
  source_version_id uuid NOT NULL,
  PRIMARY KEY (dataset_version_id, position),
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id),
  FOREIGN KEY (tenant_id, source_version_id) REFERENCES dataset_versions(tenant_id, id)
);
CREATE INDEX dataset_sources_source ON dataset_sources (source_version_id);

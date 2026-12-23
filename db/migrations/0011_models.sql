-- Models a person asks for: what a dataset supports, and runs built around the chosen models.

ALTER TABLE runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE runs ADD CONSTRAINT runs_mode_check CHECK (mode IN ('luna','template','models'));
ALTER TABLE plan_revisions DROP CONSTRAINT plan_revisions_source_check;
ALTER TABLE plan_revisions ADD CONSTRAINT plan_revisions_source_check CHECK (source IN ('bootstrap','luna','replan','template','models'));

-- Which models a dataset could support. Worked out once per dataset version, after the file is accepted.
CREATE TABLE model_ideas (
  dataset_version_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'working' CHECK (status IN ('working','done','failed')),
  attempt int NOT NULL DEFAULT 1,
  result jsonb,
  error_message text,
  requested_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);

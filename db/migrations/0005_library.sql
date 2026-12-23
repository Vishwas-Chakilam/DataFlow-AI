-- Run outputs an organization chose to keep together. An entry points at the original file and never copies it,
-- so permissions and deletion keep working as they do for the run.
CREATE TABLE library_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  artifact_id uuid NOT NULL,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  note text NOT NULL DEFAULT '' CHECK (length(note) <= 1000),
  saved_by uuid NOT NULL REFERENCES users(id),
  saved_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, artifact_id),
  FOREIGN KEY (tenant_id, artifact_id) REFERENCES artifacts(tenant_id, id)
);

-- Written guidance and preset options an organization adds. All of it is data: nothing here is ever executed.
CREATE TABLE plugins (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  manifest jsonb NOT NULL,
  digest text NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  revision int NOT NULL DEFAULT 1,
  template_id uuid,           -- the workflow it published, which stays when the plugin is removed
  installed_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, name),
  FOREIGN KEY (tenant_id, template_id) REFERENCES workflow_templates(tenant_id, id)
);

CREATE TABLE skills (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  plugin_id uuid,             -- set when the skill came with a plugin and is managed there
  name text NOT NULL CHECK (name ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(name) <= 64),
  enabled boolean NOT NULL DEFAULT true,
  version int NOT NULL DEFAULT 1,
  revision int NOT NULL DEFAULT 1,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, name),
  FOREIGN KEY (tenant_id, plugin_id) REFERENCES plugins(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE skill_versions (
  tenant_id uuid NOT NULL,
  skill_id uuid NOT NULL,
  number int NOT NULL,
  content jsonb NOT NULL,     -- the parsed SKILL.md and its text files
  digest text NOT NULL,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (skill_id, number),
  FOREIGN KEY (tenant_id, skill_id) REFERENCES skills(tenant_id, id) ON DELETE CASCADE
);
CREATE TRIGGER skill_versions_immutable BEFORE UPDATE ON skill_versions
  FOR EACH ROW EXECUTE FUNCTION refuse_change();

-- Which own skills and presets a plan was given, by name, version and code:
-- {"skills": [{"name", "version", "status"}], "presets": [{"plugin", "stage", "field", "status"}]}
ALTER TABLE plan_revisions ADD COLUMN guidance jsonb NOT NULL DEFAULT '{}';

-- The own skills picked for a run. Empty means every enabled one.
ALTER TABLE runs ADD COLUMN skills uuid[];

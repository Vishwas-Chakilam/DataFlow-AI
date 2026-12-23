-- Ask Luna: the model connection, conversations, answers, proposals and usage.
-- Refers only to tables from 0001, so it may run before or after 0006 to 0009.

-- One language model per organization. The key is sealed for this organization, provider and address.
CREATE TABLE model_connections (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id),
  provider text NOT NULL CHECK (provider IN ('anthropic','openai','gemini','azure','compatible')),
  address text NOT NULL,
  model text CHECK (length(model) BETWEEN 1 AND 200),
  effort text CHECK (effort IN ('none','low','medium','high')),
  secret bytea,
  key_id text,
  private_approved boolean NOT NULL DEFAULT false,
  share_categories boolean NOT NULL DEFAULT false,
  use_for_planning boolean NOT NULL DEFAULT false,
  enabled boolean NOT NULL DEFAULT false,
  daily_questions int NOT NULL DEFAULT 200 CHECK (daily_questions BETWEEN 1 AND 100000),
  monthly_tokens bigint NOT NULL DEFAULT 5000000 CHECK (monthly_tokens BETWEEN 1000 AND 100000000000),
  revision int NOT NULL DEFAULT 1,
  tested_revision int,
  test_result jsonb,
  tested_at timestamptz,
  updated_by uuid NOT NULL REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((secret IS NULL) = (key_id IS NULL)),
  CHECK (NOT enabled OR (model IS NOT NULL AND tested_revision = revision))
);

CREATE TABLE conversations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES users(id),
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id)
);
CREATE INDEX conversations_mine ON conversations (tenant_id, user_id, project_id, updated_at DESC);

CREATE TABLE messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  number int NOT NULL,
  author text NOT NULL CHECK (author IN ('person','luna')),
  status text NOT NULL CHECK (status IN ('waiting','answering','complete','stopped','interrupted','failed','removed')),
  content text NOT NULL DEFAULT '',
  focus jsonb NOT NULL DEFAULT '{}',
  steps jsonb NOT NULL DEFAULT '[]',
  sources jsonb NOT NULL DEFAULT '[]',
  memories jsonb NOT NULL DEFAULT '[]',
  unverified jsonb NOT NULL DEFAULT '[]',
  dataset_version_ids uuid[] NOT NULL DEFAULT '{}',
  model text,
  error_code text,
  error_message text,
  last_seq bigint NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (conversation_id, number),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations(tenant_id, id) ON DELETE CASCADE
);
-- One answer at a time in a conversation.
CREATE UNIQUE INDEX messages_one_open ON messages (conversation_id) WHERE status IN ('waiting','answering');

CREATE TABLE message_events (
  message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  seq bigint NOT NULL,
  type text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (message_id, seq)
);

-- The words behind stand-ins such as value_3. A model sees the stand-in; the person sees the word.
CREATE TABLE conversation_values (
  conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  number int NOT NULL,
  value text NOT NULL,
  restricted boolean NOT NULL DEFAULT false,  -- from a private column: shown only with row-level data access
  dataset_version_id uuid NOT NULL,
  PRIMARY KEY (conversation_id, number),
  UNIQUE (conversation_id, dataset_version_id, value)
);

-- Tables and charts Luna worked out. Aggregates only, with small groups already hidden.
CREATE TABLE answers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  message_id uuid NOT NULL,
  dataset_version_id uuid NOT NULL,
  run_id uuid,
  question jsonb NOT NULL,
  result jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, message_id) REFERENCES messages(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);
CREATE INDEX answers_dataset ON answers (dataset_version_id);

CREATE TABLE proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  message_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES users(id),
  kind text NOT NULL,
  arguments jsonb NOT NULL,
  digest text NOT NULL,
  card jsonb NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','confirmed','declined')),
  result jsonb,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, message_id) REFERENCES messages(tenant_id, id) ON DELETE CASCADE
);
CREATE FUNCTION refuse_proposal_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.kind, NEW.arguments, NEW.digest, NEW.user_id) IS DISTINCT FROM (OLD.kind, OLD.arguments, OLD.digest, OLD.user_id) OR OLD.status <> 'open' THEN
    RAISE EXCEPTION 'a proposal cannot be changed';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER proposals_fixed BEFORE UPDATE ON proposals FOR EACH ROW EXECUTE FUNCTION refuse_proposal_change();

-- Work for the agent and tools services. A lease that runs out means the service stopped.
CREATE TABLE luna_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  kind text NOT NULL CHECK (kind IN ('answer','models','test','plan','tool')),
  message_id uuid REFERENCES messages(id) ON DELETE CASCADE,
  user_id uuid REFERENCES users(id),
  session_hash bytea,
  payload jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','active','done','failed')),
  worker text,
  lease_until timestamptz,
  stop_requested boolean NOT NULL DEFAULT false,
  result jsonb,
  error_code text,
  error_message text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE INDEX luna_requests_ready ON luna_requests (created_at) WHERE status = 'queued';
CREATE INDEX luna_requests_leased ON luna_requests (lease_until) WHERE status = 'active';
CREATE INDEX luna_requests_message ON luna_requests (message_id);

-- Kept when a conversation is deleted, so a budget cannot be reset by deleting.
CREATE TABLE model_usage (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  user_id uuid REFERENCES users(id),
  purpose text NOT NULL CHECK (purpose IN ('answer','test','plan')),
  request_id uuid NOT NULL,
  model text NOT NULL,
  input_tokens int NOT NULL,
  output_tokens int NOT NULL,
  estimated boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX model_usage_recent ON model_usage (tenant_id, created_at);

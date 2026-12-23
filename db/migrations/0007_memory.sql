-- What Luna remembers: facts from finished runs and short notes that a person or Luna chose to keep.
-- Facts are checked in code before they are written and never hold a value from a file. PostgreSQL is always the
-- system of record; an outside vector store only ever receives a vector, a memory ID and a random tenant reference.
CREATE TABLE memory_settings (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id),  -- no row means memory is on
  enabled boolean NOT NULL,
  revision int NOT NULL DEFAULT 1,
  updated_by uuid NOT NULL REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id uuid NOT NULL,
  project_id uuid NOT NULL,
  key text NOT NULL,          -- what the memory is about; one per project
  claim text NOT NULL,        -- what it says; the same claim again strengthens it, another replaces it
  kind text NOT NULL CHECK (kind IN ('schema','contract','check','plan','outcome','change','review','note')),
  fingerprint text NOT NULL DEFAULT '',
  fact jsonb NOT NULL,
  summary text NOT NULL CHECK (length(summary) <= 2000),
  correction text CHECK (length(correction) BETWEEN 1 AND 300),  -- a person's words, shown instead; plans no longer use the fact
  author uuid REFERENCES users(id),        -- who wrote or corrected it; empty for facts from runs
  conversation_id uuid,                    -- where Luna noted it down, if in a conversation
  embed_text text NOT NULL CHECK (length(embed_text) <= 2000),
  vector bytea CHECK (octet_length(vector) <= 8192),  -- little-endian float32, filled in by the memory service
  model text,                 -- the model that made the vector; another model means it is made again
  revision int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL,
  CHECK ((vector IS NULL) = (model IS NULL)),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, project_id, key),
  FOREIGN KEY (tenant_id, project_id) REFERENCES projects(tenant_id, id)
);
CREATE INDEX memories_recent ON memories (tenant_id, seq DESC);
CREATE INDEX memories_to_embed ON memories (seq) WHERE vector IS NULL;

-- Every dataset a memory was learned from, with the run unless it came up in a conversation. Deleting any one of these datasets deletes the memory.
CREATE TABLE memory_sources (
  tenant_id uuid NOT NULL,
  memory_id uuid NOT NULL,
  run_id uuid,
  dataset_version_id uuid NOT NULL,
  UNIQUE NULLS NOT DISTINCT (memory_id, run_id, dataset_version_id),
  FOREIGN KEY (tenant_id, memory_id) REFERENCES memories(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id),
  FOREIGN KEY (tenant_id, dataset_version_id) REFERENCES dataset_versions(tenant_id, id)
);
CREATE INDEX memory_sources_dataset ON memory_sources (tenant_id, dataset_version_id);

-- Conversations in which Luna was given a memory. Runs keep theirs on the plan.
CREATE TABLE memory_uses (
  tenant_id uuid NOT NULL,
  memory_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  used_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (memory_id, conversation_id),
  FOREIGN KEY (tenant_id, memory_id) REFERENCES memories(tenant_id, id) ON DELETE CASCADE
);

-- The memories a plan was shown: [{"ref": "m1", "id": "...", "used": true}]. IDs only, so a deleted memory leaves no text behind.
ALTER TABLE plan_revisions ADD COLUMN memories jsonb NOT NULL DEFAULT '[]';

-- --- outside vector stores -----------------------------------------------------------------------
-- No active row means the built-in search is used. One store can be filled while another still answers.
CREATE TABLE memory_stores (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  kind text NOT NULL CHECK (kind IN ('qdrant','pinecone')),
  host text NOT NULL CHECK (length(host) BETWEEN 1 AND 253),
  port int NOT NULL CHECK (port BETWEEN 1 AND 65535),
  tls boolean NOT NULL,
  collection text NOT NULL DEFAULT '' CHECK (length(collection) <= 100),
  tenant_ref uuid NOT NULL DEFAULT gen_random_uuid(),  -- the only name for the organization that leaves
  secret bytea,               -- the API key, sealed for exactly this address
  key_id text,
  statement text NOT NULL,    -- what the admin agreed to, word for word
  agreed_by uuid NOT NULL REFERENCES users(id),
  agreed_at timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'indexing' CHECK (status IN ('indexing','active','removing','removed','abandoned')),
  holds int,                  -- how many memories it said it has, when last asked
  last_error text,            -- our own words, never the outside server's
  failed_at timestamptz,
  answered_at timestamptz,
  next_at timestamptz NOT NULL DEFAULT now(),
  attempts int NOT NULL DEFAULT 0,
  stopped_at timestamptz,     -- nothing more was sent there after this moment
  ended_at timestamptz,
  UNIQUE (tenant_id, id),
  CHECK ((secret IS NULL) = (key_id IS NULL))
);
CREATE UNIQUE INDEX memory_stores_one_active ON memory_stores (tenant_id) WHERE status = 'active';
CREATE UNIQUE INDEX memory_stores_one_indexing ON memory_stores (tenant_id) WHERE status = 'indexing';

-- Memories whose copy in a store is out of date. The memory service sends what PostgreSQL holds at that moment, or
-- removes it there when the memory is gone. A row disappears only if nothing changed while it was being sent.
CREATE TABLE memory_sync (
  store_id uuid NOT NULL REFERENCES memory_stores(id) ON DELETE CASCADE,
  memory_id uuid NOT NULL,
  revision bigint NOT NULL DEFAULT 1,
  since timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (store_id, memory_id)
);

CREATE FUNCTION memory_changed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE changed memories := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
BEGIN
  IF TG_OP <> 'DELETE' AND NEW.vector IS NULL THEN
    PERFORM pg_notify('luna_memory', '');
    RETURN NULL;
  END IF;
  INSERT INTO memory_sync (store_id, memory_id)
    SELECT id, changed.id FROM memory_stores WHERE tenant_id = changed.tenant_id AND status IN ('indexing', 'active')
    ON CONFLICT (store_id, memory_id) DO UPDATE SET revision = memory_sync.revision + 1;
  IF FOUND THEN PERFORM pg_notify('luna_memory', ''); END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER memories_added_or_removed AFTER INSERT OR DELETE ON memories FOR EACH ROW EXECUTE FUNCTION memory_changed();
CREATE TRIGGER memories_vector_changed AFTER UPDATE OF vector ON memories
  FOR EACH ROW WHEN (OLD.vector IS DISTINCT FROM NEW.vector) EXECUTE FUNCTION memory_changed();

-- A question for the memory service, which has the sentence model and the only way out. Asked, answered and deleted
-- within seconds, so it needs no crash safety.
CREATE UNLOGGED TABLE memory_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  query text NOT NULL CHECK (length(query) <= 2000),
  vector bytea,
  model text,
  store text,                 -- which search answered: builtin, qdrant or pinecone
  found uuid[],               -- candidates from an outside store, checked against PostgreSQL by whoever asked
  store_failed boolean NOT NULL DEFAULT false,
  answered boolean NOT NULL DEFAULT false,
  asked_at timestamptz NOT NULL DEFAULT now()
);

-- OpenID Connect sign-in.

-- One row per sign-in in progress. The browser and state values are stored as hashes; the row is
-- deleted when the provider returns, so a response can be used once.
CREATE TABLE login_transactions (
  browser_hash bytea PRIMARY KEY,
  state_hash bytea NOT NULL,
  nonce text NOT NULL,
  code_verifier text NOT NULL,
  return_to text NOT NULL,
  replaces bytea,
  expires_at timestamptz NOT NULL
);
CREATE INDEX login_transactions_expiry ON login_transactions (expires_at);

-- Sent back to the provider at sign-out, and deleted with the session.
ALTER TABLE sessions ADD COLUMN id_token text;

-- Someone who was refused at sign-in belongs to no tenant, but the refusal must still be recorded.
ALTER TABLE audit_events ALTER COLUMN tenant_id DROP NOT NULL;
ALTER TABLE audit_events ADD CHECK (tenant_id IS NOT NULL OR action = 'sign_in.denied');

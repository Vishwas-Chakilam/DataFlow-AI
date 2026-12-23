-- Email and password accounts, invitations, and the developer and admin roles.
-- Independent of 0006 to 0008, so it may run before or after them.

ALTER TABLE memberships DROP CONSTRAINT memberships_role_check;
UPDATE memberships SET role = 'admin' WHERE role = 'operator';
ALTER TABLE memberships ADD CONSTRAINT memberships_role_check CHECK (role IN ('viewer','analyst','reviewer','developer','admin'));
ALTER TABLE memberships ADD COLUMN disabled_at timestamptz;
ALTER TABLE users ADD COLUMN last_sign_in_at timestamptz;

CREATE TABLE credentials (
  user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  password_hash text NOT NULL,
  changed_at timestamptz NOT NULL DEFAULT now(),
  failures int NOT NULL DEFAULT 0,
  locked_until timestamptz
);

-- One-time links. Only a hash of the token is stored. An 'organization' link creates an
-- organization and its first admin, a 'join' link adds a person, a 'reset' link sets a new password.
CREATE TABLE invitations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  token_hash bytea NOT NULL UNIQUE,
  purpose text NOT NULL CHECK (purpose IN ('organization','join','reset')),
  tenant_id uuid REFERENCES tenants(id),
  user_id uuid REFERENCES users(id),
  email text,
  role text CHECK (role IN ('viewer','analyst','reviewer','developer','admin')),
  can_access_raw boolean NOT NULL DEFAULT false,
  can_download_models boolean NOT NULL DEFAULT false,
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  CHECK (purpose <> 'join' OR (tenant_id IS NOT NULL AND email IS NOT NULL AND role IS NOT NULL)),
  CHECK (purpose <> 'reset' OR user_id IS NOT NULL)
);
CREATE INDEX invitations_open ON invitations (tenant_id) WHERE used_at IS NULL;

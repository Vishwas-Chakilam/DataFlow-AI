# Set up sign-in

People sign in with their own account. There are two ways to run this, and one installation uses one of them:

- **Email and password**, the default. An admin invites people. Nothing else has to be installed.
- **Your organization's identity provider**, with OpenID Connect. The provider decides who may enter. See [below](#use-your-identity-provider).

## Roles

| Role | Can |
|---|---|
| Viewer | Read results, memory, skills and plugins |
| Analyst | Also add and import data, start and stop runs, edit workflows, set up automatic runs, and add, correct or delete memories |
| Reviewer | Also decide open reviews and read the audit log |
| Developer | Does what an analyst does, and can also watch the **System** page, read the audit log, make access tokens so that another system can start a run, and clear a project's memories |
| Admin | All of this, and also manages people, connections, approved servers, skills, plugins, memory stores, the language model and the organization's rules |

Two permissions are separate from the role: seeing raw data and downloading cleaned data, and downloading models.

## Email and password

### The first admin

`python scripts/luna.py up` prints a one-time link while nobody has an account. Open it, name the organization, and enter your name, email and a password. The link works once, for 24 hours.

| Command | Effect |
|---|---|
| `python scripts/luna.py link` | Prints a new first link. The earlier one stops working. Once someone has an account, it prints none. |
| `python scripts/luna.py organization` | Prints a link that creates a further organization with its own admin. Organizations do not see each other's data. |
| `python scripts/luna.py password EMAIL` | Prints a link to choose a new password, for example when the only admin has forgotten theirs. |

Whoever opens such a link first can use it. Send it over a channel you trust.

### Everyone else

An admin opens **People** and chooses **Invite someone**, enters an email, picks a role and the two permissions, and chooses **Create invitation link**. DataFlowAI sends no email: copy the link and send it yourself. It is shown once and works once, for 7 days. A new invitation to the same email replaces the earlier one, and an open one can be withdrawn.

On the same page an admin can change someone's role and permissions, create a **New password link** (24 hours; the admin never sees the password), and **Turn off** an account, which ends its sessions at once. The last admin cannot be turned off or given another role.

### Rules for passwords and sessions

- Passwords have 12 to 200 characters. Ones that are easy to guess are refused.
- After five wrong attempts in a row, sign-in for that account pauses for 30 seconds, then longer each time, up to 15 minutes.
- A new password signs the person out everywhere else.
- A session ends after 8 hours.

There is no second factor and no "forgot password" email. If you need either, use your identity provider.

## Use your identity provider

This works with any provider that supports the authorization code flow, signs ID tokens with RSA or ECDSA keys, and accepts a client secret.

Switching to it turns email accounts off: their sessions end, invitations and password links stop working, and the **People** page only shows who has access. Give one group the role `admin`, or nobody can set anything up.

### 1. Register the application with your provider

| Setting | Value |
|---|---|
| Type | Web application (confidential client), authorization code flow |
| Redirect address | `https://<your host>/api/v1/auth/oidc/callback` |
| Address after sign-out | `https://<your host>/` |
| PKCE | S256, required if your provider lets you require it |
| ID token | Must contain the claim you map in step 2. The separate UserInfo address is not read. |

### 2. Decide who may enter

Nobody has access until a rule grants it. Write the rules as a JSON file:

```json
{
  "claim": "groups",
  "rules": [
    {"value": "analytics-admins", "tenant": "example", "role": "admin", "raw_access": true, "model_download": true},
    {"value": "analytics-reviewers", "tenant": "example", "role": "reviewer", "raw_access": true},
    {"value": "analytics-viewers", "tenant": "example", "role": "viewer"}
  ]
}
```

- `claim` is a claim name, or a list for a nested claim, such as `["realm_access", "roles"]`. It may hold one text value or a list.
- **The first rule that matches decides everything.** Put the most capable group first. Each person belongs to one tenant at a time.
- `role` is `viewer`, `analyst`, `reviewer`, `developer` or `admin`. `raw_access` and `model_download` are off unless set to `true`.
- A claim with "email" in its name counts only when the provider also sends `email_verified: true`. Names people can choose themselves, such as `preferred_username`, are refused. Prefer groups or application roles.
- A tenant is one organization. Tenants are not created automatically. Create each one once [in the database](runbook.md#open-the-database): `INSERT INTO tenants (slug, name) VALUES ('example', 'Example organization');`

The rules are applied at every sign-in and replace whatever was there, including memberships edited by hand. Someone who no longer matches loses their membership, and all their sessions end, at their next sign-in attempt. **Until then an open session continues, for at most `LUNA_OIDC_SESSION_HOURS`.**

To remove someone at once, first take away the group or role at the provider, otherwise their next sign-in would let them in again. Then delete their membership, which ends their sessions:

```sql
DELETE FROM memberships USING users u WHERE user_id = u.id AND u.subject = '<subject at the provider>';
```

After you tighten or remove a rule, restart the API and run `DELETE FROM sessions`, so that everyone signs in again under the new rules.

### 3. Configure the API

Set these for the `api` service. It refuses to start if something is missing or unsafe. `LUNA_ENV` and `LUNA_AUTH_MODE` must be the same for every service; the others need none of the rest, and should not be given the client secret.

The supplied `infra/compose/compose.yml` fixes `LUNA_ENV`, `LUNA_AUTH_MODE` and `LUNA_ALLOWED_HOSTS` for use on one computer. Change them there or in an additional Compose file, not in `.env`. The `agent` service has its own copy of `LUNA_ENV` and `LUNA_AUTH_MODE`, so change them in both places. `infra/compose/compose.oidc.yml` shows a complete set of values for the API; it is a separate stack for tests.

**The repository tests only sign-in with these settings,** not uploads, runs or Ask Luna. Try the whole product with your own provider before anyone depends on it.

| Variable | Meaning |
|---|---|
| `LUNA_ENV=customer` | Requires https and a malware scanner: every service then needs `LUNA_SCANNER_ADDRESS`, such as `scanner:3310`, or it does not start |
| `LUNA_AUTH_MODE=oidc` | Uses your provider and turns email accounts off |
| `LUNA_PUBLIC_URL` | The address people open, such as `https://data.example.com`. Add its host to `LUNA_ALLOWED_HOSTS` and keep `127.0.0.1` there, because the API's health check uses it. |
| `LUNA_OIDC_ISSUER` | Exactly as in the provider's discovery document, including any final slash |
| `LUNA_OIDC_CLIENT_ID` | From step 1 |
| `LUNA_OIDC_CLIENT_SECRET` or `LUNA_OIDC_CLIENT_SECRET_FILE` | The secret, or the path of a file that holds it |
| `LUNA_OIDC_ACCESS_FILE` or `LUNA_OIDC_ACCESS` | The rules from step 2, as a path or as JSON. Restart the API after a change. |
| `LUNA_OIDC_LABEL` | Optional. Text on the sign-in button |
| `LUNA_OIDC_SCOPES` | Optional. Default `openid profile`. Add what your provider needs to send the mapped claim, such as `email` or `groups` |
| `LUNA_OIDC_SESSION_HOURS` | Optional. 1 to 24, default 8. A session ends then, however active it is |
| `LUNA_OIDC_CA_FILE` | Optional. Certificate authority, if your provider uses a private one |

**Network.** In the supplied Compose file the API has no route out. Give the `api` service, and no other, a network that reaches the provider over https. `HTTPS_PROXY` is respected.

**Ingress.** Serve the site over https. Limit the request rate on `/api/v1/auth/`. Do not write the query string of `/api/v1/auth/oidc/callback` to the logs of your own proxy: it holds a one-time code. The code is useless without a value only the API holds, but it does not belong in a log. The access log of the supplied `web` container leaves out query strings.

## When sign-in stops

This part and the next are about sign-in with a provider. For email accounts, see [someone cannot sign in](runbook.md#someone-cannot-sign-in).

The person sees a short message. The API log has a `sign_in_stopped` event with a reason and the check that failed. It never contains tokens, codes or claims.

| Reason | Usual cause |
|---|---|
| `not_permitted` | No rule matches, or the claim is not in the ID token. Some providers leave out groups when a person has very many; use application roles instead. If `sign_in_rule_names_unknown_tenant` is also logged, create the tenant. |
| `misconfigured` | The named setting does not match the provider: issuer, client secret, or no support for S256 |
| `unavailable` | The provider could not be reached. It is tried again after ten seconds. |
| `rejected` | A check on the response failed. `iat` or `exp` usually means a clock is wrong by more than a minute. |
| `expired` | More than ten minutes passed, the address was opened twice, or cookies are blocked |

Successful sign-ins, changes of access and sign-outs are in each tenant's audit log. Someone who was refused has no tenant, so refusals are read from the database. The person is identified by a fingerprint of the issuer and subject:

```sql
SELECT created_at, object_id FROM audit_events WHERE action = 'sign_in.denied' ORDER BY id DESC;
SELECT encode(sha256(convert_to('<issuer>' || ' ' || '<subject>', 'UTF8')), 'hex');
```

## What to know

- Signing out also ends the session at the provider, if it offers that. For this the ID token is kept with the session and deleted with it; database backups can contain it.
- Someone who is refused and chooses "Sign in again" is refused again at once, because the provider remembers them. To use another account they must first sign out at the provider.
- Not supported: several providers at once, sign-out started by the provider (back-channel logout), provisioning by SCIM, `private_key_jwt` or mutual TLS client authentication, encrypted ID tokens.
- Tested with Keycloak 26.3.5 only: `uv run pytest tests/e2e/test_oidc.py`. Try your own provider with one person per role, and one person who should be refused, before you open it to others.

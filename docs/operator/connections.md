# Connections and automatic runs

DataFlowAI can read tables and files from where they already are, and repeat an analysis by itself. This page is for the person who runs it and for admins.

## Who may do what

| | Viewer | Analyst, reviewer | Developer | Admin |
|---|---|---|---|---|
| Add, test, change or delete a connection; approve servers | | | | yes |
| Browse a connection, import from it | | yes | yes | yes |
| Set up automatic imports and runs | | yes | yes | yes |
| Make or withdraw a token for another system | | | yes | yes |
| See automatic runs and their history | yes | yes | yes | yes |

The password is never shown again, to anyone. The user name and the certificate are shown to admins only.

## Set it up

`python scripts/luna.py up` adds `LUNA_CONNECTION_KEYS` to `infra/compose/.env` and starts the `connector` service. Then an admin opens **Integrations**, chooses **Add a connection**, and ticks the box that lets DataFlowAI connect to that server.

| Setting | Meaning |
|---|---|
| `LUNA_CONNECTOR_ALLOW` | The most an admin may approve. `*` allows every server and is the default. Otherwise a list of `host:port` separated by commas, where `*` can stand for any host or any port, as in `*:5432` or `db.example.com:*`. Parts of a name cannot be patterns. Empty turns connections off. |
| `LUNA_CONNECTION_KEYS` | Encrypts stored passwords. 64 hexadecimal characters. Keep a copy outside the backups. |

Restart `api` and `connector` after a change. Loopback, link-local and cloud metadata addresses, and DataFlowAI's own services, are always refused.

**A database on the same computer:** use `host.docker.internal` as the server. The database must listen on more than its own loopback address, and its firewall and access rules must let Docker in.

## Give the account the least it needs

Make an account for DataFlowAI alone, which can read only what you want to share. The form shows the same commands.

**PostgreSQL** (reads in a read-only transaction)

```sql
CREATE ROLE dataflow_reader LOGIN PASSWORD '…';
GRANT CONNECT ON DATABASE shop TO dataflow_reader;
GRANT USAGE ON SCHEMA public TO dataflow_reader;
GRANT SELECT ON public.orders TO dataflow_reader;
```

**MySQL and MariaDB** (reads in a read-only transaction)

```sql
CREATE USER 'dataflow_reader'@'%' IDENTIFIED BY '…' REQUIRE SSL;
GRANT SELECT ON shop.orders TO 'dataflow_reader'@'%';
```

**MongoDB** (has no read-only session, so the role is the only guard)

```js
db.createUser({ user: "dataflow_reader", pwd: "…", roles: [{ role: "read", db: "shop" }] })
```

**S3-compatible bucket:** `s3:ListBucket` on the bucket and `s3:GetObject` on its objects, or only on one prefix.

**Web address:** a token that can only read. It is sent as one header, over GET, to that server only. Redirects are not followed.

## What an import does

- It reads one table, or the newest file under a prefix, or one web address, within the organization's limits for rows and size. If the limit is passed, nothing is imported.
- The file is scanned and inspected like an upload, and says which connection and table it came from and when.
- **New rows only** uses a column that grows, such as a number or a time. Rows that change later, rows that appear with an earlier value than the last one read, and rows where it is empty are not seen. If that matters, read the whole table each time.
- MongoDB documents become rows. Nested fields are kept as JSON text. `mongodb+srv` addresses are not supported; give one server of the set.

## Automatic runs

A run repeats the setup of an earlier run, or a published workflow, and is compared with the last one that succeeded. Without a setup, only the import repeats. Every start is in the history, with a reason if no run followed: the last one was still going, nothing was new, a quota was full, or a column the setup needs is missing.

It runs with the permissions of the person who set it up or last resumed it. It pauses by itself after three failures in a row, or when that person loses access or the right to start runs.

Times follow the chosen time zone. When clocks go forward, a time that does not exist that day is skipped. When they go back, a time that comes twice starts at least once; in some time zones it starts both times.

**From another system:**

```
curl -X POST https://<your host>/api/v1/triggers/<id>/call \
  -H "Authorization: Bearer <token>" -H "Idempotency-Key: 2026-03-01"
```

Repeating a key returns the first answer and starts nothing. Ten calls a minute are accepted.

## Change the encryption key

1. Make a key: `python -c "import secrets; print(secrets.token_hex(32))"`.
2. Put it first in `LUNA_CONNECTION_KEYS`, before the old one, separated by a comma. Run `python scripts/luna.py up`.
3. Seal every password with the new key: `docker compose -p luna-agent --env-file infra/compose/.env -f infra/compose/compose.yml exec api python -m luna_platform.sealing rotate`.
4. Remove the old key and run `up` again. Keep the old key as long as you keep backups made with it.

If a key may have leaked, change the passwords in the databases as well.

## When something does not work

| Message | Meaning |
|---|---|
| "This server is not approved yet" | An admin has to approve that host and port. Withdrawing an approval has the same effect. |
| "This address belongs to DataFlowAI itself or to a protected range" | The name leads to an address that is always refused. |
| "This installation does not permit this server and port" | It is outside `LUNA_CONNECTOR_ALLOW`. |
| The test stays on "Testing", then fails | The `connector` service is not running: `python scripts/luna.py status`. |

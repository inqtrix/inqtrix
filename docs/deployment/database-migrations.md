# Database migrations

## Scope

This page defines the production contract for schema upgrades on bundled and
managed PostgreSQL. Inqtrix uses tenant row-level security (RLS), including
`FORCE ROW LEVEL SECURITY`, so a generic application login is not sufficient
for data-moving migrations. Managed/external production databases deliberately
separate the privileged migration credential from the runtime credential. The
bundled PostgreSQL compatibility path instead derives a direct migration DSN
from the same config/secrets pair and does not require a third file.

Every Inqtrix schema migration requires PostgreSQL 15 or newer, regardless of
the revision involved. The migration preflight checks the server version before
taking locks or changing schema state and fails with an operator-facing
diagnostic on older releases.

Inqtrix uses PostgreSQL relationally only (RLS-protected tables); no PostgreSQL
extension is required — in particular not pgvector. A pgvector-flavoured image such
as pgvector 0.5.1 on Postgres 15 is PostgreSQL 15 and therefore satisfies the
requirement; the extension simply remains unused.

## The three-identity rule

Production uses three database identities. Two of them are logins; the third
never logs in at all.

| Identity | Where it is available | Required properties |
|---|---|---|
| Application role (`inqtrix_app`) | Nowhere — entered for each transaction with `set_config('role', ..., true)`, the function form of `SET LOCAL ROLE` | `NOLOGIN NOSUPERUSER NOBYPASSRLS`, schema `USAGE` without database/schema `CREATE`, cannot own, inherit or assume an object-owner/BYPASS role, always tenant-scoped. |
| Runtime login (`inqtrix_runtime`) | API and worker only | `LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION`, can `SET ROLE` to the application role, holds no schema `CREATE`, owns no RLS table and can assume no owner/BYPASS role. |
| Migration login (`inqtrix_migrate`) | One-shot migration job only | A direct PostgreSQL connection, `USAGE` **and** `CREATE` on the active schema, ownership (direct or inherited) of every managed table, the tenant-policy function and both identity sequences, and `ADMIN OPTION` on the application role. Either the `bypass` or `owner` authority described below. Never expose it through API/worker env, Collaboration, PgBouncer transaction pooling, or the browser. |

The runtime login and the migration login are never members of each other in
either direction. This three-identity split is mandatory for managed/external
production databases.
The official bundled PostgreSQL service retains its documented
`bundled_legacy` compatibility identity, but the one-shot migration still uses
a direct `postgres:5432` DSN and never the optional PgBouncer runtime target.

When set, `INQTRIX_MIGRATION_DATABASE_URL` supplies the migration-only
connection. Otherwise the migrator uses `INQTRIX_DATABASE_URL`; bundled
Compose/Helm installations deliberately provide a direct database value on
that path. A managed production database must always supply the separate
migration Secret.

### Bootstrap SQL for an external database

`INQTRIX_DATABASE_RUNTIME_LOGIN_POLICY=restricted` is the managed-production
default. Run the following once, as a database administrator (`postgres` on a
self-managed server, or the provider's admin role such as `azure_pg_admin`,
`rds_superuser` or `cloudsqlsuperuser`). Inqtrix itself never needs that
account again afterwards: no superuser runs `inqtrix-migrate`.

```sql
-- 1. Application role: the SET LOCAL ROLE target. Never a login.
CREATE ROLE inqtrix_app NOLOGIN NOSUPERUSER NOBYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION;

-- 2. Runtime login for API and worker.
CREATE ROLE inqtrix_runtime LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '<runtime-secret>';
GRANT inqtrix_app TO inqtrix_runtime;

-- 3. Migration login: no superuser, no BYPASSRLS, no CREATEROLE.
--    Revision 0001 grants the application role to this login, so it needs
--    ADMIN OPTION on that role.
CREATE ROLE inqtrix_migrate LOGIN NOSUPERUSER NOBYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '<migration-secret>';
GRANT inqtrix_app TO inqtrix_migrate WITH ADMIN OPTION;

-- 4. Database and schema ownership.
CREATE DATABASE inqtrix OWNER inqtrix_migrate;
\connect inqtrix
ALTER SCHEMA public OWNER TO inqtrix_migrate;
REVOKE ALL ON DATABASE inqtrix FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE inqtrix TO inqtrix_runtime, inqtrix_migrate;
GRANT USAGE ON SCHEMA public TO inqtrix_app;
GRANT USAGE, CREATE ON SCHEMA public TO inqtrix_migrate;
```

No table, function or sequence grants are made by hand: the migrations issue the
exact least-privilege contract for `inqtrix_app` themselves.

`inqtrix_runtime` deliberately receives no schema `USAGE` of its own and is never
a member of `inqtrix_migrate`. `NOINHERIT` plus `SET ROLE inqtrix_app` is the
isolation boundary; membership in the owning role makes readiness fail with
*"must not assume an RLS table-owner role"*.

PostgreSQL 16 split role membership into separate `INHERIT` and `SET` options.
`GRANT` enables `SET` by default, so the statements above are correct as
written, but automation that grants `WITH SET FALSE` leaves a runtime login that
cannot enter the application role. The readiness probe evaluates the same
distinction (`SET` on PostgreSQL 16+, `MEMBER` on PostgreSQL 15), so state the
option explicitly when a platform's role automation is not under your control.

When moving an **existing** database onto this split, its objects still belong
to the previous owner. Reassign them as an administrator before the first
migration, otherwise the preflight rejects the run:

```sql
REASSIGN OWNED BY <previous-owner> TO inqtrix_migrate;
```

This covers the tables, `inqtrix_current_tenant_id()`, `audit_log_id_seq` and
`user_events_id_seq` — all of which the preflight checks individually.

### Naming: what is fixed and what is yours

The database and both login names are yours. The application role name is not:
`inqtrix_app` is written into the migrations and into the runtime contract.

| Name | Where you declare it | Free to choose |
|---|---|---|
| Database | inside both connection URLs | yes |
| Runtime login | inside `INQTRIX_DATABASE_URL` | yes |
| Migration login | inside `INQTRIX_MIGRATION_DATABASE_URL` | yes |
| Application role | fixed as `inqtrix_app` | no |

Revision 0001 creates `inqtrix_app` by that name and every later revision
grants the table, function and sequence contract to that name.
`inqtrix-migrate` refuses to run against an installed schema whose
`inqtrix_app` role is missing, and readiness fails unless the canonical grants
still sit on that role.

`INQTRIX_DATABASE_APP_ROLE` selects which role a transaction enters with
`SET LOCAL ROLE`; it does not rename the role the migrations grant to. Point it
at a different role only if that role reaches the same privileges through
membership in `inqtrix_app`, and keep `inqtrix_app` itself in place. Empty
disables the switch, which then requires the login itself to satisfy the
contract.

The `inqtrix` role name seen in bundled deployments is the `POSTGRES_USER` of
the official PostgreSQL image (`postgres.auth.username` in the Helm chart), not
a requirement. See
[Bundled versus external databases](#bundled-versus-external-databases) for why
that identity behaves differently.

### Connection URL format

Both URLs use the same anatomy. The scheme is not interchangeable: the migrator
rejects anything but a direct `postgresql+asyncpg` URL.

```text
postgresql+asyncpg://<ROLE>:<PASSWORD>@<HOST>:<PORT>/<DATABASE>
```

```dotenv
# Runtime — API and worker
INQTRIX_DATABASE_URL=postgresql+asyncpg://inqtrix_runtime:s3cr3t@db.example.com:5432/inqtrix

# Migration — the one-shot job only
INQTRIX_MIGRATION_DATABASE_URL=postgresql+asyncpg://inqtrix_migrate:0th3r@db.example.com:5432/inqtrix
```

Four rules that cost the most time when missed:

- **Percent-encode the password.** It sits in the userinfo part of a URL, so
  `@`, `/`, `:`, `?`, `#` and `%` must be escaped (`p@ss` becomes `p%40ss`).
- **TLS is `ssl`, not `sslmode`.** Query parameters are passed straight through
  to asyncpg, which knows `ssl` and not libpq's `sslmode`. Use
  `?ssl=require` (or `verify-full`); `?sslmode=require` fails with
  `TypeError: connect() got an unexpected keyword argument 'sslmode'`.
- **The migration URL must be direct.** Never point it at PgBouncer or any
  other transaction pooler — migrations hold session-level locks across
  statements.
- **The two URLs differ only in the role and its password.** Same host, same
  port, same database.

The migration identity owns every Inqtrix schema object that migrations alter
(`alembic_version`, application tables, tenant-policy functions and identity
sequences), or has `BYPASSRLS` plus equivalent object authority. Use a dedicated
database before revoking `public` schema creation if other applications currently
share it. The migrations issue the exact grant contract for `inqtrix_app`; it is
checked under [Readiness and incident diagnosis](#readiness-and-incident-diagnosis).

PostgreSQL documents that superusers and roles with `BYPASSRLS` always bypass
RLS, while a table owner is subject to policies when `FORCE ROW LEVEL SECURITY`
is active. It also documents that `row_security=off` raises an error rather
than bypassing a policy. Inqtrix therefore never treats `row_security=off` or a
special tenant value as migration authority. See [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
and [`ALTER TABLE ... NO FORCE ROW LEVEL SECURITY`](https://www.postgresql.org/docs/current/sql-altertable.html).

### Bundled versus external databases

The bundled demo database looks like it breaks every rule above, and
understanding why prevents the most common external-database mistake.

The official PostgreSQL image creates its `POSTGRES_USER` as a **superuser** that
owns every object in the database. The Helm chart sets that user from
`postgres.auth.username` (default `inqtrix`) and builds `INQTRIX_DATABASE_URL`
from it, so the bundled runtime login is privileged by construction. To keep
that working, the chart derives the login policy from whether the database is
bundled at all:

| `postgres.enabled` | derived `INQTRIX_DATABASE_RUNTIME_LOGIN_POLICY` | what the runtime login must be |
|---|---|---|
| `true` (bundled demo) | `bundled_legacy` | the image's `LOGIN` superuser owning every RLS table |
| `false` (external) | `restricted` | an unprivileged `LOGIN` that can only `SET ROLE` to the application role |

Two consequences for anyone writing their own values file or chart:

- With an external database, `postgres.auth.*` is **ignored**. The chart reads
  it only when `postgres.enabled=true`; changing the username there does not
  rename anything in your managed database.
- If `/readyz` reports `"database_contract": "violation"` and the worker
  stops with *"Unhandled exception; the process stops: RuntimeError: Worker
  database runtime contract failed before queue claims: PostgreSQL runtime
  session login must be LOGIN NOSUPERUSER NOBYPASSRLS …"*, the fix is a
  restricted runtime login — **not**
  setting `INQTRIX_DATABASE_RUNTIME_LOGIN_POLICY=bundled_legacy`. That override
  does take effect (explicit config wins over the derived value) and it accepts
  a session login with full database authority. Tenant isolation still holds
  while every statement runs inside the application-role switch, but the
  privilege is one `RESET ROLE` away instead of absent from the credential.
  `bundled_legacy` exists only for the identity the bundled image creates; the
  runtime probe verifies that exact shape and never treats it as a general
  compatibility switch.

## Which setup needs which command

Not every deployment needs the bootstrap above. Find your row first.

| Setup | Create roles by hand? | Where migrations run |
|---|---|---|
| Bundled Postgres (Compose `postgres` service, Helm `postgres.enabled=true`) | No. The image's superuser already owns everything and `bundled_legacy` accepts it. | Automatically: the `migrate` Compose service, or the chart's migration hook Job. |
| External database, supplied Helm chart | **Yes**, once — the bootstrap SQL above. | The chart's migration hook Job, pointed at `migrations.databaseSecret`. |
| External database, your own chart or manifests | **Yes**, once — the bootstrap SQL above. | A one-shot Job you own, from the Inqtrix **API** image. See [Custom charts](#custom-charts). |
| Local development (`INQTRIX_STORAGE_BACKEND=memory`) | No. | Not applicable — there is no schema. |

### Where each command runs

The bootstrap and the migration are different tools in different places. This
trips people up because both are "database work".

| Task | Tool | Runs where |
|---|---|---|
| Create roles, grant ownership | `psql` | Inside the bundled Postgres pod/container, or from a bastion against the managed endpoint. With an external database there is no Inqtrix-managed database pod. |
| Apply the schema | `inqtrix-migrate` | Only from the Inqtrix **API image**, as a separate one-shot Job or Pod. |

`inqtrix-migrate` is a console script from the Inqtrix Python package. It does
**not** exist inside the PostgreSQL container, and running it there fails with
`command not found`.

It also cannot be run inside a live API pod: the chart deliberately blanks
`INQTRIX_MIGRATION_DATABASE_URL` in API and worker containers, **and** the runtime
login holds no schema `CREATE` (*"migration role requires USAGE and CREATE on the
active schema"*), **and** an installed-schema migration refuses to start while any
other client session is connected — including that pod's own connection pool.
Since a schema change requires the API to be scaled to zero anyway, there is no
API pod left to enter. A separate one-shot Job is the only shape that works.

For a break-glass run, every value can be passed as a flag instead of an
environment variable:

```bash
inqtrix-migrate --migration-database-url postgresql+asyncpg://inqtrix_migrate:0th3r@db.example.com:5432/inqtrix --rls-mode owner --confirm-services-quiesced
```

Drop `--confirm-services-quiesced` on a **fresh, empty** database: an install
into an empty schema needs no maintenance window. Every later revision change
requires it.

## RLS modes

Set `INQTRIX_MIGRATION_RLS_MODE` to one of:

| Mode | Intended deployment | Contract |
|---|---|---|
| `auto` | Fresh installations and existing bundled/dev installations | On a fresh, empty schema it also accepts an ordinary schema owner that is neither superuser nor `BYPASSRLS`, and stays silent. On an installed schema it accepts only a superuser or `BYPASSRLS` login and emits a visible compatibility warning. It never silently enters owner maintenance. |
| `bypass` | Preferred when the managed service permits it | Requires a dedicated `NOSUPERUSER BYPASSRLS` migration login. Runtime workloads still switch to the restricted `inqtrix_app` role. |
| `owner` | Managed services that do not grant `BYPASSRLS` | Requires ownership and DDL/grant authority over every managed Inqtrix table, function and sequence. |

RLS mode selects migration authority; it never makes a live schema change
safe. Every actual revision change on an installed schema requires API,
worker, Collaboration and every connection pooler to be stopped, all database
client sessions to be drained, and
`INQTRIX_MIGRATION_SERVICES_QUIESCED=true`. A no-op invocation at the already
installed target does not require a maintenance window.

If the provider grants neither `BYPASSRLS` nor ownership/DDL authority over all
managed schema objects, schema-changing upgrades are not technically possible.
The migration preflight rejects that state before changing the schema.

## What the migration command guarantees

`inqtrix-migrate` is the internal command run by the orchestrator's one-shot
job. Its preflight verifies a direct PostgreSQL connection, current/session
roles, superuser/BYPASS properties, ownership of the revision table, tenant
tables, policy function and identity sequences, required DDL/grant rights and
the selected RLS mode.

Every installed-schema transition performs one atomic PostgreSQL transaction:

1. Verify the explicit quiescence assertion and require the migration
   connection to be the database's only client backend.
2. Set a transaction-local ten-second `lock_timeout`, then acquire the global
   Inqtrix transaction-level advisory lock and `ACCESS EXCLUSIVE` locks on
   `alembic_version` and every tenant table present at the source revision.
   The timeout bounds only lock acquisition; it is not a data-processing or
   migration deadline. A timeout rolls back the transaction and reports that
   no schema transition was published.
3. In owner mode only, change those owner-controlled tables to
   `NO FORCE ROW LEVEL SECURITY`.
   After each Alembic revision, newly created or recreated tenant tables are
   locked and changed the same way before the next revision runs. RLS remains
   enabled; `DISABLE ROW LEVEL SECURITY` is never used.
4. Run all Alembic revisions on that same injected connection and transaction.
5. Verify the target revision, managed-object owners, enabled/forced RLS state,
   tenant policies and exact runtime ACLs before commit.

Any failure rolls back schema changes, data backfills, Alembic revision and RLS
state together. `SET LOCAL row_security=off` is retained only as a fail-closed
detector for an unexpected tenant table. PostgreSQL holds explicit locks to the
end of the transaction. See
[explicit locking](https://www.postgresql.org/docs/current/explicit-locking.html)
and [transaction advisory locks](https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADVISORY-LOCKS).

## Normal orchestration

### Compose

Compose starts `migrate` automatically and starts API/worker only after that
one-shot service exits successfully. With bundled PostgreSQL, the job receives
a transparent direct `postgres:5432` DSN assembled from the same
config/secrets pair—even when API and worker use optional PgBouncer. There is
no third file in bundled mode.

For a managed/external database:

1. Copy `deploy/.env.migrate.secrets.example` to a named, uncommitted file such
   as `deploy/.env.migrate.secrets.azure` and set mode `0600`.
2. Put only the direct privileged `INQTRIX_MIGRATION_DATABASE_URL` in it.
3. Set the root-relative pointer and non-secret RLS mode in the selected stack
   config:

   ```dotenv
   INQTRIX_MIGRATION_ENV_FILE=deploy/.env.migrate.secrets.azure
   INQTRIX_MIGRATION_RLS_MODE=bypass
   ```

4. Choose exactly one update path:
   - For every RLS mode, use the raw-Compose maintenance sequence below:
     build first, stop ingress and every database client, run the one-shot
     migration with the quiescence assertion, verify head, then recreate the
     recorded workloads.
   - For external `owner`, the optional CLI can run
     `inqtrix-deploy ... owner-upgrade` instead of a
     preceding `compose up`. The command records the active workloads, builds
     the new migration and workload images while the old release is still
     serving, stops the active web ingress and database clients, runs the
     one-shot migration,
     and recreates the previously active API, worker, Collaboration and web
     services from the new images. A failure before the migration attempt
     restarts stopped old containers. Once the attempt begins, any non-zero or
     interrupted result leaves database clients stopped: a disconnected CLI
     cannot prove whether PostgreSQL committed, rolled back, or still has a
     live migration session. Verify the migration job and database revision
     before deliberately resuming or rolling back.

The following command is suitable for a fresh external bypass installation or
an already-at-head restart. It is not an installed-schema upgrade procedure:

```bash
inqtrix-deploy \
  --external-db \
  --migration-env-file deploy/.env.migrate.secrets.azure \
  --secrets-file deploy/.env.stack.secrets.azure \
  --env-file deploy/.env.stack.azure \
  up --detach --build
```

The exact raw Compose counterpart consumes the same pair and the config-side
migration pointer. On an installed schema it is used only after the manual
maintenance migration has reached head:

```bash
docker compose \
  -f deploy/compose/compose.stack.yaml \
  -f deploy/compose/compose.external-db.yaml \
  --env-file deploy/.env.stack.secrets.azure \
  --env-file deploy/.env.stack.azure \
  up -d --build
```

For owner mode, the guarded command additionally requires explicit project
confirmation:

```bash
inqtrix-deploy \
  --external-db \
  --migration-env-file deploy/.env.migrate.secrets.azure \
  --secrets-file deploy/.env.stack.secrets.azure \
  --env-file deploy/.env.stack.azure \
  owner-upgrade --confirm-project inqtrix
```

The canonical raw-Compose upgrade sequence is: record
`compose ps --services --filter status=running`; build the new `migrate` plus
those workload images; stop `web`, `api`, and every running worker,
Collaboration, and pooler; run exactly one
`compose run --rm --no-deps -e INQTRIX_MIGRATION_SERVICES_QUIESCED=true
migrate`; verify Alembic head; then force-recreate only the workloads recorded
at the start. The migrator additionally refuses to start while another
database client session remains. External/operator-managed poolers cannot be
scaled by Inqtrix and must be drained by the operator. If the migration command
is interrupted or its commit outcome is
unknown, keep all clients stopped. The CLI automates these safety conditions;
the raw sequence is intentionally not hidden in another shell script.

Do not start new workload containers before this sequence completes. Fresh
installs and already-at-head restarts retain the normal Compose dependency on
the one-shot `migrate` service.

To run the Compose stack against an external PostgreSQL, add the
`deploy/compose/compose.external-db.yaml` override (it deactivates the
bundled database container) and follow the "External PostgreSQL" block in
`deploy/.env.stack.example`: external runtime DSN with a dedicated
unprivileged login, `INQTRIX_DATABASE_RUNTIME_LOGIN_POLICY=restricted`, a
migration env file, and an explicit `INQTRIX_MIGRATION_RLS_MODE`. Swapping
the bundled service's image in place (Postgres 18 to a Postgres 15 based
image) works only with a FRESH data volume: an existing Postgres 18 data
directory is not downgrade-compatible and the images mount different data
paths — attaching an external database is the supported route.

### Helm

Configure:

```yaml
migrations:
  databaseSecret:
    name: inqtrix-migration-database
    key: INQTRIX_MIGRATION_DATABASE_URL
  rlsMode: bypass
  maintenanceConfirmed: false
```

The Secret is injected only into the hook Job. Helm blocks the release when the
job fails. On every upgrade, `maintenanceConfirmed: true` authorizes a
chart-owned pre-upgrade hook to remove the API HPA, scale API, worker,
Collaboration and the chart-owned PgBouncer to zero, and wait until their pods
have terminated.
The hook revokes its own temporary RoleBinding before exit. The migration hook
runs only after that bounded quiesce job succeeds; after migration, the normal
release apply writes a positive API `minReplicas` once to reactivate an HPA from
Kubernetes' zero-replica maintenance state.

`migrations.databaseSecret.name` must not be the runtime application Secret.
The chart rejects that collision. It also rejects
`secret.data.INQTRIX_MIGRATION_DATABASE_URL`: the chart-managed runtime Secret
is not an alternative location for a privileged migration credential. The
workload templates defensively blank
`INQTRIX_MIGRATION_DATABASE_URL` in API/worker even when an externally managed
runtime Secret contains the key by mistake.

For every RLS mode, the production sequence is:

1. Back up PostgreSQL and verify the restore procedure.
2. Set `maintenanceConfirmed: true` to authorize the narrow maintenance
   ServiceAccount and quiesce hook.
3. Run the Helm upgrade; the hook scales database clients to zero and drains
   their pools before the migration job starts.
4. Require the hook postcondition and Alembic head check to pass.
5. Start the new workloads and wait for `/readyz` before admitting traffic.

If the migration hook fails, the chart deliberately leaves database clients
quiesced instead of starting an image whose schema contract is unknown. Correct
the migration authority or roll back, rerun the release, and only then restore
traffic. The successful Helm apply recreates the desired replicas and HPA.

An external/operator-managed pooler is outside the chart's RBAC scope. Drain it
before starting the Helm upgrade; the migration job verifies that no residual
database client session remains.

### Custom charts

A bring-your-own-manifests deployment must preserve the same dependency graph
as the supplied chart: stop workloads for every installed-schema change, run
exactly one direct migration Job (`inqtrix-migrate`, `backoffLimit` low enough
to fail loudly), wait for it to succeed, then start the new API and workers.
A post-start hook or a new image serving against an old schema breaks the
boundary. `deploy/helm/inqtrix/templates/job-migrate.yaml` is the reference
implementation, including the environment the Job needs
(`INQTRIX_MIGRATION_RLS_MODE`, `INQTRIX_MIGRATION_SERVICES_QUIESCED`,
`INQTRIX_MIGRATION_DATABASE_URL`).

Against an external database the deployment also owns the one-time role
bootstrap: run
[Bootstrap SQL for an external database](#bootstrap-sql-for-an-external-database)
before the first Job. PostgreSQL 15 or newer, no extensions required.

## Data-moving integrity contracts

Legacy Knowledge metadata is never trusted to mint an asset identity. The
migration resolves `source_id`, `fileId` and `file_id` only against canonical
same-tenant asset/file rows. Every supplied hint must resolve to one asset and
the collection must contain only one document claiming it; dangling,
contradictory or duplicate claims remain stored but are quarantined and cannot
become active evidence.

Every reconciled Knowledge document also receives a server-owned
tenant/owner/workspace source binding; a row whose scope cannot be proved stays
quarantined. See "Why source scope is typed" in [the Knowledge engine](../architecture/knowledge-engine.md).

Ledger relationships include `tenant_id` in their database foreign keys, not only
in row-level-security predicates, so children cannot reference a known parent
identifier from another tenant. Stored-byte migration validates the aggregate
quota counter and each file stock row against its canonical bound file before the
transaction commits.

Lifecycle fencing, deletion receipts, immutable Knowledge history and release
integrity reconciliation cannot be represented truthfully by older schemas.
Their migrations reject schema downgrade instead of deleting or relabelling
state. Production rollback follows the established contract: stop new
binaries, restore the verified pre-upgrade database backup, then start the
matching old binaries.

### SCIM provisioning state (`0097_scim_users`)

Revision `0097_scim_users` stores the state of SCIM 2.0 user provisioning,
which runs only in `INQTRIX_AUTH_MODE=gateway` with `INQTRIX_SCIM_ENABLED=true`
([Settings: Gateway mode](../configuration/settings-and-env.md#gateway-mode),
[Create and manage users: Administration in `gateway` mode](create-and-manage-users.md#administration-in-gateway-mode)).
It adds four nullable columns to `users`. Every existing account takes NULL,
so nothing is backfilled:

| Column | Type | Holds |
|---|---|---|
| `scim_user_name` | `TEXT` | The SCIM `userName`. |
| `scim_name` | `JSONB` | The SCIM `name` object (`givenName`, `familyName`, `formatted`). |
| `scim_deleted_at` | `TIMESTAMPTZ` | A tombstone: the identity system deleted the account, and neither a sign-in nor provisioning brings it back. |
| `disabled_source` | `TEXT`, check constraint `ck_users_disabled_source` | Who disabled the account: `admin` or `provisioning`. NULL counts as `admin`, because every disable before this revision came from an administrator. |

It also creates the partial unique index `uq_users_scim_user_name` on
`(tenant_id, issuer, lower(scim_user_name)) WHERE scim_user_name IS NOT NULL`:
a `userName` is unique per tenant and issuer without regard to case, and
accounts SCIM never bound stay out of the index.

**Downgrade.** A downgrade below this revision is lossless only without SCIM
state. It first counts, across all tenants, the accounts with a
`scim_user_name`, with a `scim_name`, with a tombstone and with
`disabled_source = 'provisioning'`. While any count is above zero it refuses
with the four counts alone, never a value, and the schema stays at
`0097_scim_users`:

```text
SCIM users downgrade blocked: scim_user_names=2 scim_names=2 tombstones=0 provisioning_disables=1. Dropping this state would change how accounts map to identities. Restore the matching pre-upgrade database backup instead.
```

Otherwise it drops the index, the check constraint and the four columns. An
account an administrator disabled (`disabled_source = 'admin'`) does not
block it: dropping the column leaves NULL, which means the same. The refusal
protects the mapping of accounts to identities. Dropping SCIM state would let
provisioning adopt a former tombstone after a later upgrade, and would turn a
disable by provisioning into one the identity system can no longer lift.

So the revision is reversible without loss for every installation that never
wrote SCIM state. After the first SCIM write it is one-way: the way back to
an Inqtrix version from before `0097_scim_users` is restoring the database
backup taken before the upgrade, as for the one-way revisions above, and
everything written after that backup is lost. Switching `INQTRIX_AUTH_MODE`
back to another mode needs no schema change; see
[Switching an existing deployment](auth-modes.md#switching-an-existing-deployment).

### Project namespaces of script rows (`0098_project_namespace_backfill`)

A signed-in client that wrote without the `X-Inqtrix-Workspace-Id` header, for
example a script with a personal access token, stored its rows without a
project namespace (`workspace_id` NULL). The UI lists by the person's canonical
project namespace (`users.default_workspace_id`), so these rows never appeared
there. From this version on, such a write takes the writer's canonical
namespace ([Build a UI on Inqtrix](../extending/ui.md)). Revision
`0098_project_namespace_backfill` moves the rows written before, once:

1. An owner of such rows without a canonical namespace gets one of the form the
   browser creates (`ws_` and 32 hex digits); the next session start returns it.
2. A prepared asset section (roles `temporary`, `library`, `project_sources`)
   without a namespace whose twin of the same role already exists in the
   owner's namespace is merged into the twin: its groups and assets move there,
   and the empty duplicate is deleted.
3. Every owned row without a namespace moves into its owner's namespace: editor
   documents and folders, chat threads and their groups, agent and knowledge
   sessions and their groups, asset sections, groups and records, files,
   vector indexes, runs, indexing jobs, upload and deletion operations, and
   source lifecycles together with their key. A knowledge document indexed from
   an asset takes the asset's new namespace as its source namespace.

What stays as it is, and why:

- rows without an owner, written in modes `apikey` and `none`;
- the usage ledger `llm_usage`, a historical record;
- knowledge sources managed through the API, bound to their collection;
- a twinned prepared section that a queued or running deletion reaches (the
  section, a group or an asset of it), with its groups, assets and the
  operations on them, so the deletion finishes what was asked;
- a queued or running upload or deletion operation, or a source lifecycle,
  whose target already has one in the owner's namespace.

The migration job logs one `INFO` line per step with the number of rows it
moved, and one `WARNING` with the count for everything it leaves out:

```text
Rows moved into their owner's project namespace in editor_documents: 3.
Asset sections left without a project namespace because a running deletion reaches them while a twin of the same role exists: 1.
```

Without such rows the revision changes nothing. After the upgrade, script data
appears in its owner's UI, and runs a script started appear in the owner's run
list. During a rolling update, pods of the old version can still write a few
rows without a namespace until they stop.

**Downgrade.** The downgrade changes nothing: which rows had no namespace is
not recorded, so the move cannot be undone. The way back to an Inqtrix
version from before this revision is the database backup taken before the
upgrade, as for the one-way revisions above.

### Skill tool lists that named the retired mission tool (`0101_retire_mission_skill_tools`)

The mission engine is out of service, and with it the agent tool
`run_deep_mission`: the agent no longer has it, and the skill vocabulary no
longer accepts it. A stored skill whose allowed tools named it would restrict
its runs to a tool that no longer exists. Revision
`0101_retire_mission_skill_tools` rewrites these lists once, in every tenant:

1. `run_web_research`, the multi-step web research the agent delegates
   instead, takes the place of `run_deep_mission` in the list; a list that
   already allowed the research names it once.
2. No list ends up empty, so no skill silently loses its restriction.
3. The skill's revision and its `updated_at` stay: nobody edited the skill,
   and runs bound to its revision keep reading it.

The migration job logs the number of rewritten skills, as a `WARNING` when
there were any:

```text
Skills whose tool list named the retired run_deep_mission now name run_web_research instead: 2.
```

Without such skills the revision changes nothing and logs the count 0 at
`INFO`. A skill file exported before this version whose tool list names
`run_deep_mission` is refused on import with `400` until the name is removed
from its list.

**Downgrade.** The downgrade changes nothing: which lists named the mission
tool is not recorded, and the rewritten lists are valid for the previous
revision too. Back up the database before the upgrade.

### Who saved a skill's current version (`0103_skill_last_editor`)

A recipient with an edit grant may rewrite a skill's text, and the owner's
model activates the owner's `model_allowed` skills on its own. From this
revision on every write records its writer in
`skill_templates.updated_by_user_id` (the owner on create, the signed-in
user on update), and the owner's model activates a skill on its own only in
a version the owner saved. The column refers to `users(id)` with
`ON DELETE RESTRICT`; erasing an account clears the writer on other people's
skills first, and the text stays with its owner.

Who saved an existing version was never recorded. Only a skill nobody saved
after creating it (`updated_at = created_at`) is known to be its owner's own
version, so only such rows get the owner as their writer, in every tenant.
Every other skill with an owner stays unrecorded: the owner's model no
longer activates it on its own, and the skill library marks it, until the
owner saves it once. The owner may still attach it to a run. The migration
job logs both counts, as a `WARNING` when `model_allowed` skills are among
the unrecorded ones:

```text
Skills whose last editor is not recorded: 5, of them model_allowed: 2. Their owner's model no longer activates them on its own until the owner saves them once.
```

Without such skills it logs the counts at `INFO`. To know the numbers before
the upgrade, count on the old schema:

```sql
-- skills whose owner's model stops activating them on its own
SELECT count(*) FROM skill_templates
WHERE owner_user_id IS NOT NULL AND invocation = 'model_allowed' AND updated_at <> created_at;
-- skills the library marks until their owner saves them
SELECT count(*) FROM skill_templates
WHERE owner_user_id IS NOT NULL AND updated_at <> created_at;
```

**Downgrade.** The downgrade drops the foreign key and the column, and with
them every recorded writer. After a new upgrade every skill saved after its
creation is unrecorded again, including the ones their owners took over in
between; no skill text is lost. The previous code does not record writers,
so a version saved under it would keep its old writer: code and schema go
back together, and the readiness check holds the API until both match. Back
up the database before the upgrade.

### Who saved a library rule's current version (`0104_prompt_template_last_editor`)

A recipient with an edit grant may rewrite a library rule's text, and the
owner attaches the rule to runs as a requirement in the owner's name. From
this revision on every write records its writer in
`prompt_templates.updated_by_user_id` (the owner on create and on the stock
seed, the signed-in user on update), and the requirement frame of an own rule
says when another user saved its current version:
`[Rule: <label> (own rule, last edited by another user)]`. The column refers
to `users(id)` with `ON DELETE RESTRICT`; erasing an account clears the writer
on other people's rules first, and the text stays with its owner.

Who saved an existing version was never recorded. Only a rule nobody saved
after creating it (`updated_at = created_at`) is known to be its owner's own
version, so only such rows get the owner as their writer, in every tenant.
Every other rule with an owner stays unrecorded until the owner saves it once;
until then its frame reads `[Rule: <label> (own rule, last editor not
recorded)]`. A stored run keeps the frame it was composed with. The migration
job logs the count at `INFO`:

```text
Library rules whose last editor is not recorded: 3. Their frame says so until their owner saves them once.
```

To know the number before the upgrade, count on the old schema:

```sql
SELECT count(*) FROM prompt_templates
WHERE owner_user_id IS NOT NULL AND updated_at <> created_at;
```

**Downgrade.** The downgrade drops the foreign key and the column, and with
them every recorded writer. After a new upgrade every rule saved after its
creation is unrecorded again, including the ones their owners took over in
between; no rule text is lost. The previous code does not record writers,
so a version saved under it would keep its old writer: code and schema go
back together, and the readiness check holds the API until both match. Back
up the database before the upgrade.

### The end time of terminal runs (`0106_runs_terminal_finished`)

The run sweep deletes a terminal run once its retention has passed, once a
minute and in batches, and finds such runs by status and end time. The partial
index `ix_runs_terminal_finished` holds the end time of terminal runs
(`cancelled`, `completed`, `failed`) only, so a batch no longer reads through
every run. The revision adds no data and changes no row. On a large `runs`
table the index build takes a while and holds a lock that blocks writes to
`runs` until it is done; the canonical workflow has stopped the clients
before it runs. The downgrade drops the index.

### The envelope of a run's events (`0107_run_events_envelope_v2`)

Each row of a run's event log names, beside its type and payload, the version
of its payload model (`schema_version`), the execution segment and the claim
attempt that wrote it (`segment_id`, `attempt`) and the call it belongs to
(`invocation_id`). The revision adds these four columns to `run_events`.
`schema_version` is `SMALLINT NOT NULL DEFAULT 1`: a constant default, so the
column rewrites no row, and every existing row reads 1. The other three are
nullable and stay `NULL` on existing rows: which segment wrote them was never
recorded. Rows no segment writes, the run's state changes and a user's own
writes, keep them `NULL` as well.

The rows a child run projects into its parent's log
(`inqtrix.agent.child.progress`) name the child's place in the parent's tree
from this version on: `path` (the child's run id), `depth` (1) and
`parent_invocation_id` (the parent's call that started the child, the part of
`task_id` before its first `:`). One statement gives the stored child rows
these keys, with `origin_sequence` set to `null`; a row without `task_id`
gets no `parent_invocation_id`. `run_events.data` is `json`, so the statement
converts through `jsonb`, and the keys of a rewritten payload may come back
in another order. The migration job logs how many rows it rewrote at `INFO`:

```text
Child rows of the run logs given their place in the child tree: 12.
```

To know the number before the upgrade, count on the old schema:

```sql
SELECT count(*) FROM run_events WHERE type = 'inqtrix.agent.child.progress';
```

Adding the columns takes a lock on `run_events` that blocks its readers and
writers until the revision's transaction ends, the rewrite of the child rows
included; the canonical workflow has stopped the clients before it runs.

**Downgrade.** The downgrade removes the four keys from every child row that
has them, rows written after the upgrade included, and drops the four columns
with the values they held. Back up the database before the upgrade.

### The statuses of an artifact's revisions (`0108_artifact_revision_status`)

Each revision of an artifact records the status of its write (since
`0084_revision_status`): `writing` for a write the agent had not finished,
`ready` for a finished write or a user edit. The answer of a run records two
statuses of its own from this version on: `draft`, the answer a reviewed run
shows while its review runs, and `interrupted`, the answer text a stop cut
off. A draft leaves the artifact's own row `writing` while the review runs;
the stop's write releases the row to `ready`. The row keeps its two statuses
and its own check. The revision adds the check
`ck_run_artifact_revisions_status`, which admits these four values and no
other; every stored revision carries `writing` or `ready` and stays valid.
The revision rewrites no row. Adding the check reads every row of
`run_artifact_revisions` once and holds a lock that blocks its readers and
writers until it is done; the canonical workflow has stopped the clients
before it runs.

**Downgrade.** The downgrade drops the check and changes no row. A `draft` or
`interrupted` revision stays as it is, and the previous code lists it among
the versions a reader may pick, like a finished write.

### Until when a running job lives (`0109_job_leases`)

A worker that claims a run, an indexing job or a deletion writes a lease into
the job's row: `lease_until`, the database clock in epoch seconds plus one
heartbeat less than the reclaim threshold (`INQTRIX_WORKER_CLAIM_IDLE_SECONDS`
minus `INQTRIX_WORKER_HEARTBEAT_SECONDS`, 75 s by default). The worker renews
it on every heartbeat. Whether a running job may be taken over, the lease
decides by the database clock: a job whose lease ran out has lost its worker,
and the next claim takes it over; a living lease no claim takes, whatever
message arrives. A claim of a process that renews nothing (the API process
without a queue, the account erasure) writes `NULL`; such a row never runs
out, and only a redelivery from the job stream takes it, as before this
version. Uploads keep their own lease, the update time of their row.

The revision adds the nullable column `lease_until` without a default to
`runs`, `indexing_jobs` and `deletion_operations`, so adding it rewrites no
row, and no index covers it. The canonical workflow has stopped every service
before the revision runs, so a row still running then has no worker left: the
revision gives every `running` run, every `running` or `cancelling` indexing
job and every `running` deletion a lease that has already run out (the
revision's own clock), and the first claim after the start may take it over.
Queued and finished rows keep `NULL`. To know the number of such rows before
the upgrade, count on the old schema:

```sql
SELECT (SELECT count(*) FROM runs WHERE status = 'running')
     + (SELECT count(*) FROM indexing_jobs WHERE status IN ('running', 'cancelling'))
     + (SELECT count(*) FROM deletion_operations WHERE status = 'running');
```

Adding the columns takes a lock on each of the three tables that blocks their
readers and writers until the revision's transaction ends; the canonical
workflow has stopped the clients before it runs.

**Downgrade.** The downgrade drops the three columns with the leases they
held. The previous code takes a running job over only on a redelivery from
the job stream; start it only once no row is `running`.

### The stored parts of an answer's text (`0110_drop_output_text_delta`)

**This revision is irreversible. Back up the database before the upgrade.**

A finished answer used to be published as `inqtrix.output_text.delta` rows of
its run's event log: its text in parts of at most 2 KB, each a durable row.
From this version on no code writes or reads such a row (run event contract
version 3): the run's result holds the text of the answer whole, an agent
run's answer artifact too, and a reader of a run's stream gets the text as
transient `inqtrix.answer.delta` frames. The revision deletes every row of
this type, in every run and every tenant, and no other row.

`run_events` has no index on `type`, so the revision reads the runs page by
page, 500 run ids at a time in their order, and deletes the rows of the type
of each page through the primary key `(run_id, sequence)`; all pages run in
the revision's one transaction. The rows that stay keep their
`(run_id, sequence)` and their payload: nothing is renumbered, and each run's
counter `runs.event_seq` stays where it is, so no sequence a deleted row held
is given out again. A client that resumes a stream after the sequence of a
deleted row (`after=`) gets the next stored row, which names that sequence as
its `prev_sequence`, so it sees no gap. The migration job logs how many rows
it deleted at `INFO`:

```text
Rows of the answer text a publication stored in parts deleted from the run logs: 41830.
```

To know the number, and the time the deletion takes, before the upgrade,
count on the old schema, and run the upgrade once against a restored copy of
the backup:

```sql
SELECT count(*) FROM run_events WHERE type = 'inqtrix.output_text.delta';
```

The deletes take row locks on `run_events` until the revision's transaction
ends; the canonical workflow has stopped the clients before it runs. The
space the rows held stays with the table and is reused for new rows; a
`VACUUM` of `run_events` after the upgrade makes it reusable at once, and only
`VACUUM FULL`, which locks the table while it runs, gives it back to the file
system.

**Downgrade.** The downgrade refuses: the deleted rows exist nowhere else. To
go back, stop the services and restore the backup taken before the upgrade.
A database restored from an older backup stands on an older revision; the
server's runtime contract refuses it (its revision is not the packaged head)
until the migration has run again, and the revision then deletes that
backup's rows of the type too.

### Agent session inputs (`0111_agent_inputs`)

The upgrade adds a counter starting at zero to each agent session and
creates an empty, tenant-isolated table for its messages. The session owns
these rows. Removing the target run clears the target link and retains the
request identity and any follow-up receipt. Deleting the session removes
its inputs.

Before rolling back, stop the services. The managed migration checks the
entire table under an exclusive lock. Outside owner maintenance even the
table owner can have a filtered view. A manual count is valid only when
`row_security_active('agent_inputs'::regclass)` is false. Any retained input,
including a cancelled message or a completed receipt, prevents the downgrade.
Preserve the backup taken before the upgrade. Restoring that backup after
new messages have arrived would lose those messages.

### Agent follow-up eligibility (`0112_agent_followup`)

Stop all API and worker processes before migrating and restart them together
on the same version. The upgrade adds a nullable run reference to agent
sessions and indexes populated references for run deletion. Existing
sessions start without an eligible predecessor. Timestamps alone cannot
establish which run finished last or whether its result was partial.
Removing a run clears the reference without removing the session.

The downgrade removes this derived reference only when the migration can
verify that `agent_inputs` is empty across all tenants. The same backup and
maintenance requirements apply as for `0111_agent_inputs`.

### Run budget accounts (`0113_run_budget_accounts`)

Before the upgrade, pause new submissions and let queued and running work
finish, including automatic follow-ups. Resolve parked work with its owners.
If that is not possible, postpone the upgrade. Check all tenants. Stopping
the workers alone leaves open jobs in the database.

Take a matching backup of PostgreSQL and object storage. Follow the
quiescence procedure above. The migration refuses to proceed if a run is
unfinished, a follow-up is ready for automatic submission, or row security
prevents an unfiltered check. It never cancels a run or discards a pending
message. A failed precondition rolls back the migration transaction.

The account table starts empty. Completed usage is not charged again.
A stored run error of type `token_budget_exceeded` becomes
`budget_exhausted` with `meter` set to `tokens`, the combined input and
output allowance. Other error fields are preserved. The change is
irreversible. To roll back, restore the matching pre-upgrade backup.

### Provider usage (`0114_provider_usage`)

The existing usage ledger accepts separate reranking attempts and stores
measurement status, search tool identifier and reported tool count. Existing
rows keep those fields empty. The upgrade changes the operation constraint
and validates the added checks. Allow time for PostgreSQL to check the table
while it is locked. The application role retains its existing access.

A downgrade requires an unfiltered view of every tenant and no rows using
the added fields or operation. Otherwise restore a matching backup.

### Agent execution tiers (`0115_agent_overrides_tier`)

**Back up PostgreSQL and object storage together. This migration is
irreversible.** Pause new submissions and drain the queue, including
automatic follow-ups. Resolve paused runs with their owners before
stopping the services. The same checks as in
[run budget accounts](#run-budget-accounts-0113_run_budget_accounts)
require an unfiltered view across tenants and refuse the upgrade if a
run is unfinished or an automatic follow-up is ready to start.

The migration replaces `agent_tier` and `depth` with `tier` in the
`agent_overrides` of agent runs, including child runs. It writes the
same tier to the run summary and the saved request body when present.

| Stored selection | Resulting `tier` |
|---|---|
| Nonempty `agent_tier` | Keep that tier |
| No explicit tier and `depth=deep` | `tief` |
| No explicit tier and any other or missing depth | `gruendlich` |

For each field, the run summary takes precedence over the saved request
when the summary value is nonempty. The migration logs a warning with
the number of runs that contain an explicitly empty `agent_tier`.
It leaves held input receipts intact.

Verify that the schema head is `0115_agent_overrides_tier`. Restart the
API and workers together on the same version. To roll back, restore the
matching pre-upgrade backup.

## Readiness and incident diagnosis

Runtime readiness validates more than `SELECT 1`: the database must be at the
packaged Alembic head, every expected tenant table must have enabled and forced
RLS with the canonical fail-closed policy and exact least-privilege grants, and
a transaction must be able to switch to the restricted application role with a
tenant GUC. `alembic_version` must resolve in that active schema with explicit
`SELECT` only, the policy function must be explicitly executable only by the
application role, and both runtime identity sequences must have exactly
`USAGE`. The probe audits rights held directly and through every role the
effective role or restricted session login can actually assume (`MEMBER` on
PostgreSQL 15, the separate `SET` option on PostgreSQL 16+). Owned, inherited or
assumable ownership-role access, database/schema `CREATE`, missing dependencies,
PUBLIC grants and
excessive table/column rights such as `TRUNCATE`, `REFERENCES`, grant options or
non-append-only mutation of the append-only tables (`audit_log`, `llm_usage`)
fail readiness. Named reporting roles that
the runtime cannot use remain the database operator's boundary. The probe also
requires `row_security=on`, active RLS, a writable transaction, a successful
policy-function call and a harmless protected-table query. The catalog checks
use the active schema rather than assuming `public`. A
mismatch is `not_ready`; workers do not take new jobs. This turns an incomplete
rollout into one deployment error instead of unrelated 500 responses from runs,
preferences, skills and files.

The characteristic managed-PostgreSQL failure is SQLSTATE `28000`. The
migration job stops with a `CRITICAL` line whose chain of causes names
`InvalidAuthorizationSpecificationError[sqlstate=28000]`; the job's log shows
driver errors only by type and code, because their messages can quote values.
The database's own message for this failure is in the PostgreSQL server log:

```text
inqtrix.tenant_id is not set; refusing the tenant-scoped query (use tenant_session)
```

That means a data migration touched a forced-RLS table without valid migration
authority. It is not fixed by setting a tenant environment variable. Check the
migration job's selected RLS mode and role properties, then rerun the normal
orchestrated rollout after correcting the Secret or maintenance boundary.

Manual `inqtrix-migrate` execution is a break-glass action only. Stop all
workloads, use the same migration-only environment as the job, capture the
preflight output and take a backup first.

Alembic `--sql`/offline rendering is intentionally unsupported. The migration
chain performs data-dependent reconciliation and postcondition checks that
cannot be represented truthfully without the target database. Use only the
managed online runner so locks, data changes, revision stamping and validation
share one transaction.

## Related docs

- [Kubernetes](kubernetes.md) — Helm values, Secrets and
  custom-chart parity.
- [Security model](security-model.md) — Runtime role and
  tenant-isolation requirements.
- [Runbooks](runbooks.md) — Deployment and incident-response procedures.
- [Settings and environment](../configuration/settings-and-env.md) — Complete
  variable reference.

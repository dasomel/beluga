# ADR-0008: Dedicated Iceberg maintenance service identity

English | [한국어](0008-iceberg-maintenance-service-identity-ko.md)

- Status: Accepted
- Date: 2026-11-10
- Supersedes: —
- Superseded by: —

Decision IDs: D-MAINT-1 (identity), D-MAINT-2 (procedure grants), D-MAINT-3 (pod/TLS),
D-MAINT-4 (missing tables), D-MAINT-5 (live procedure input), D-MAINT-6 (zero-column scan),
D-MAINT-7 (unpaused on creation, 2026-11-28). Owner: dasomel, 2026-11-10, issue #387.

## Context

The hourly `iceberg_table_maintenance` DAG used an unauthenticated HTTP Trino CLI
against an OAuth2/PASSWORD server and had no table-procedure authorization. It had
never run. Copy the service-identity contract from [ADR-0007](0007-dbt-core-transformation-layer.md)
D-DBT-9–15 without borrowing dbt's data privileges or changing browser authentication.

## Decision

### D-MAINT-1: Dedicated principal, group and credential

Keycloak confidential client `maintenance` enables service accounts only, with no
login flows, redirects, full scope or linked shared scopes. Dedicated mappers emit
`preferred_username=svc-maintenance` in access tokens and UserInfo and audience
`trino`. The existing subset mapper comparison and scope reconciliation iterate a
small service-identity table shared with dbt; dbt's declared settings stay identical.
LDAP seeds/resyncs passwordless `svc-maintenance` in `maintainers`; LDAP remains the
group source. There are no role inheritance edges or human memberships.

Bootstrap `ensure_cred client-secret-maintenance` supplies fresh and existing clusters
from `platform-system/beluga-credentials`, then copies only to
`iam` and `analytics` as `keycloak-maintenance-client-secret/maintenance`.
The credential never enters shared `keycloak-client-secrets` or logs.
Cost: one identity and two Secret copies. Escape hatch: retire these together.

### D-MAINT-2: Explicit table AND procedure allowlists

`procedureGrants` names catalog `iceberg`, tables `lake.orders`, `lake.customers`,
`lake.events_enriched`, `silver_shop.orders`, `gold_shop.daily_revenue`, `gold_shop.dbt_run_audit` (#18), and procedures
`optimize`, `expire_snapshots`. Wildcards are rejected. The generated OPA
`ExecuteTableProcedure` rule requires both the exact table and procedure; it examines
`resource.table.{catalogName,schemaName,tableName}` and
`lower(resource.function.functionName)` (live input corrected in D-MAINT-5).
Query/catalog gates (`ExecuteQuery`, `AccessCatalog`, `FilterCatalogs` for `iceberg`)
and D-MAINT-6 zero-column scans accompany it. No column-value SELECT, INSERT, DELETE,
CREATE or DROP is granted, including PII customers.
The direct Python client does not require adapter metadata queries, so fixed system
metadata grants are omitted. Manager's overview lists exact table/procedure pairs.
Cost: explicit inventory maintenance. Escape hatch: separately reviewed grants based
on observed operations; never pre-grant extra data privileges.

### D-MAINT-3: Airflow pod, verified TLS and private token bootstrap

Keep the hourly DAG ID, `catchup=False`, `max_active_runs=1`; it is unpaused on creation (D-MAINT-7).
KubernetesPodOperator in `analytics` uses the same tag+digest `beluga-dbt` image as
dbt. Python pops the Secret from its environment, requests `client_credentials` with
`scope=openid` from the internal Keycloak token URL, and connects as `svc-maintenance`
with JWT authentication to `https://trino.analytics.svc.cluster.local:8443`, verifying
`/etc/internal-ca/ca.crt` from read-only `beluga-internal-ca`. Trino OAuth2/UserInfo
configuration remains unchanged. Each table runs optimize then expire_snapshots with
`retention_threshold => '7d'`, consuming results. Pod specs are not logged on failure;
pods are deleted on finish. No token/secret is printed.
Cost: one token must outlive the run (realm default 300 seconds).
Escape hatch: reviewed refresh if runs exceed that lifetime, never disable TLS checks.

### D-MAINT-4: Skip only missing tables

A fresh cluster may lack dbt output tables. Catch only Trino `TABLE_NOT_FOUND` per
table, skip its remaining procedures and continue; every other error fails the task.
Cost: an absent table waits until the next run. Escape hatch: require output presence
once all producers are operational.

### D-MAINT-5: Match the captured live procedure input

On 2026-11-10, the first colima run with Trino 483 + OPA authenticated
`svc-maintenance` with groups `[maintainers]`, passed TLS and `ExecuteQuery`, then
received `PERMISSION_DENIED: Cannot execute table procedure OPTIMIZE on iceberg.lake.orders`.
The captured decision-log `input.action` was:

```json
{"operation":"ExecuteTableProcedure","resource":{"function":{"functionName":"OPTIMIZE"},"table":{"catalogName":"iceberg","schemaName":"lake","tableName":"orders"}}}
```

Reason: documentation-derived `function.name` fixtures hid the real serialized field
and uppercase procedure name. Compile `lower(input.action.resource.function.functionName)`
against the declared lowercase names; retain exact table and group checks. Missing
`functionName`, including the old `.name` shape, is denied without a fallback.
Cost: maintain fixtures captured from live decision logs and replay upper/lowercase
allow cases and deny boundaries with OPA. Escape hatch: review a new captured input
when Trino changes its contract, then update compiler and fixtures atomically;
never broaden grants to bypass a shape mismatch.

### D-MAINT-6: Grant only optimize's zero-column scan

In colima `live-387-2`, `svc-maintenance/[maintainers]` passed `ExecuteTableProcedure`
OPTIMIZE, then the table scan was denied. Captured `input.action`:

```json
{"operation":"SelectFromColumns","resource":{"table":{"catalogName":"iceberg","columns":[],"schemaName":"lake","tableName":"orders"}}}
```

For each listed table in a procedure grant containing `optimize`, allow
`SelectFromColumns` only with exact catalog/schema/table and group matches and a
present, empty `columns` array (`is_array` and `count == 0`). Missing, null or any
column is denied. Add no other operation; human-role, column-mask and row-filter
rules remain unchanged.
Cost: maintainers can learn row counts of the listed tables, including the PII table
`lake.customers`, but no column values. Escape hatch: drop optimize for a table or
move maintenance to a non-Trino path.

### D-MAINT-7: Run without a manual unpause (2026-11-28)

The paused-on-creation default meant compaction and snapshot expiry never ran on a
fresh cluster (measured 2026-11-28: no run since bootstrap, while the Flink sinks
commit every 30s). The DAG is now created unpaused, so the hourly schedule starts on
its own. Only the declared tables and procedures run (D-MAINT-2); missing dbt outputs
are skipped (D-MAINT-4). The first manual run on the lab succeeded (tests/28) without
affecting the streaming jobs. Cost: hourly Trino load. `optimize` can fail
validation when a Flink upsert commit adds equality deletes while it rewrites; Iceberg
retries only metadata compare-and-swap conflicts, so that run fails (no data is lost; the
validation prevents deleted rows from returning) and Airflow retries once after 5 minutes.
On the Flink side the Iceberg 1.7.1 committer commits in `notifyCheckpointComplete`; a commit
that still fails after its compare-and-swap retries surfaces as a task failure and job
restart inside the JobManager, not as a counted failed checkpoint; only a repeating failure
shows up, through `FlinkCheckpointsStalled` or `FlinkNoRunningJobs`. A Trino query error on one
table (user, external or internal; Trino 483 reports the optimize/upsert conflict as
`ICEBERG_COMMIT_ERROR`, an external error) no longer skips the other tables: the DAG records it
(`FAIL: iceberg.<table>: <error>`), continues, and fails the task at the end. HTTP, auth and
connection errors still abort the run. The DAG runs at half past every hour (`30 * * * *`), so
it does not start together with the `@daily` dbt build, whose `table` rebuilds would otherwise
collide with `optimize` on the dbt outputs; this holds while the dbt build finishes within 30
minutes (live builds: under a minute) and its retries fail fast (ADR-0007 D-DBT-19). `dbt_shop_medallion` is unpaused on creation too (ADR-0007 D-DBT-18). `expire_snapshots(7d)` now actually runs, so time travel on the listed tables
is limited to 7 days; nothing in dbt, docs or tests reads older snapshots.
Escape hatch: pause the DAG in Airflow (state is kept in the Airflow DB) or revert.
`is_paused_upon_creation` applies only when Airflow first registers the DAG; an
existing cluster keeps its current paused state until an operator unpauses it.

## Consequences and verification

Offline compilation and OPA allow/deny cases verify the declared contract. Supplied
colima evidence confirms procedure allowance followed by zero-column scan denial.
Grant only the scope proven by that capture. The new zero-column rule, gateway path,
compaction and snapshot effects remain unverified live. Other operations require
new captured live decisions before any grant.

On an authorized rollout, populate the dedicated Secrets before syncing the client
Job/DAG; verify the Keycloak and LDAP reconcile Jobs. Restart Airflow after its DAG
ConfigMap changes. Manually trigger `iceberg_table_maintenance` (unpause it first on a cluster
that registered the DAG before D-MAINT-7), then run
`MAINT_RUN_ID=<run-id> bash tests/28-iceberg-maintenance.sh` with an isolated kubeconfig.
It observes run success and gateway column-value SELECT denial on `iceberg.lake.orders`;
without MAINT_RUN_ID it skips before cluster access. Inspect live OPA decisions before
changing privileges. Rollback: pause the DAG, revert source, and remove unused
credential copies/identity only through an authorized rollout.

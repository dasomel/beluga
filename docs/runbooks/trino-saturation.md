# Trino saturation

English | [한국어](trino-saturation-ko.md)

For [issue #14](https://github.com/dasomel/beluga/issues/14). Applies to Trino 484 (pin in
[VERSIONS.md](../../VERSIONS.md)).
**Status: written from the repository. This procedure has not been exercised on a live cluster, and no saturation test
has been run.** Response targets, incident owners and on-call are not decided (owner decisions D2-D5 in
[monitoring coverage](../monitoring-alerting-coverage.md)).

## What runs

| Fact | Value (`beluga-data` chart, `06-trino.yaml`) |
|---|---|
| Namespace / Service | `analytics` / `trino` (8080, HTTPS 8443); gateway `https://trino.local.beluga.internal` (your `baseDomain`) |
| Coordinator | Deployment `trino-coordinator`, 1 replica, also executes query work (`node-scheduler.include-coordinator=true`) |
| Worker | Deployment `trino-worker`, 1 replica, only with `trino.workerEnabled` (off by default, on in the full profile) |
| Each pod | requests 500m / 2Gi, limits 2 CPU / 3584Mi; `/data/trino` emptyDir 2Gi, `/tmp` 256Mi, ephemeral limit 2560Mi |
| JVM | heap 80% of the memory limit; exits on a Java `OutOfMemoryError` |
| Limits and queues | **none configured**: no resource groups, no `query.max-*` settings, so Trino's defaults apply |
| Probes, priority class | none declared |

Clients: interactive users, Superset, the Manager, and the Airflow DAGs `dbt_shop_medallion` (daily) and
`iceberg_table_maintenance` (hourly at :30; `optimize` and `expire_snapshots`). Trino needs OPA (`iam`), Keycloak,
OpenLDAP, Lakekeeper and SeaweedFS. If OPA is unreachable, queries are refused, which is not saturation.

## Symptoms

Slow or queued queries, clients timing out, errors about exceeded memory limits, the coordinator or worker restarting
(`OOMKilled`, or a plain error exit after a Java heap OOM), pods `Evicted` or `Pending`.

## Alerts

**There is no Trino alert, exporter or scrape job.** Only generic alerts can point here:

- `ContainerRestartingFrequently`: needs at least three restarts in 30m; a single OOM kill raises nothing.
- `NodeMemoryLow`, `KubeletPodEvictions`, `NodeRootFilesystemLow`: node pressure.
- `ArgoCDAppUnhealthy`: only if the Deployment becomes unhealthy. Without probes, a hung but running Trino stays healthy.

## Diagnose (read-only)

Use the isolated kubeconfig for every command in this runbook ([AGENTS.md](../../AGENTS.md)).

Set the isolated kubeconfig, then look at pods, nodes and events. `describe` shows the last state, reason, exit code and limits.

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
kubectl -n analytics get pod -l app=trino -o wide
kubectl -n analytics top pod -l app=trino --containers
kubectl top nodes
kubectl -n analytics describe pod -l app=trino
kubectl -n analytics get events --sort-by=.lastTimestamp | tail -30
```

Coordinator log:

```bash
kubectl -n analytics logs deploy/trino-coordinator --tail=300
```

Coordinator log of the previous container (only after a restart):

```bash
kubectl -n analytics logs deploy/trino-coordinator --previous --tail=300
```

Worker log (only if the worker exists):

```bash
kubectl -n analytics logs deploy/trino-worker --tail=300
```

Do not start a Trino CLI, `jcmd`, `jmap` or `jstack` inside a Trino pod: another JVM counts against the same memory
limit (a JVM CLI has OOM-killed a Kafka broker here). Query from outside the pod.

Also check whether a scheduled DAG is running now (Airflow UI), especially the hourly maintenance.

### Seeing the running queries

The generated policy `files/opa/trino.rego` is `default allow := false` and contains:

- no access to `system.runtime` for any group (the `system` rules cover only the `jdbc` and `metadata` schemas), so
  `system.runtime.queries` and `system.runtime.nodes` are expected to be denied, **including for `admins`**;
- one rule covering three operations on other users' queries (`ViewQueryOwnedBy`, `FilterViewQueryOwnedBy`, `KillQueryOwnedBy`), for the
  `admins` group only ([`policies/catalog.yaml`](../../policies/catalog.yaml), owner decision 2026-12-23), and no
  `ExecuteProcedure` rule for them.

So an `admins` member sees every user's queries in the Web UI and `/v1/query` and can kill them. Treat what they see as
sensitive: the SQL text with its literals and, through `/v1/query/<queryId>`, the owner's session (groups, client
address, user agent, session properties), stages, inputs and referenced tables. Other users see only their **own** queries: Trino 484 skips access
control when the caller is the query owner (`AccessControlUtil`). Superset and DAG queries run as their own accounts.
This was checked with a local Trino 484 and OPA (REST API, and the Web UI endpoints with fixed authentication), not on
a live cluster or with OAuth2/LDAP. Do not edit `trino.rego` (generated) or widen grants during an incident; who may
operate queries is an owner decision made in `policies/`.

For a record of access decisions, read the OPA logs (OPA runs with `decision_logs.console: true`). Trino's
`opa.log-requests=true` writes only at DEBUG level, which nothing enables here.

```bash
kubectl -n iam logs deploy/opa --since=15m --tail=200
```

These logs may contain user names and query context: do not paste them into tickets unredacted.

## Immediate relief

In this order, stopping when pressure drops. None of these was exercised.

1. **The query owner cancels it** from the client that submitted it (CLI `Ctrl-C`, the client's stop button, stopping
   the Airflow task) or from the Web UI signed in as that user.
2. **An `admins` member kills it** (someone else's query): Web UI signed in as that user, open the query and use
   *Kill*, or call `PUT /v1/query/<queryId>/killed` (the request body is the reason shown to the owner) or
   `DELETE /v1/query/<queryId>` with their own credentials. Not exercised on a live cluster.

   The service accounts' queries are killable too, `svc-dbt` and `svc-maintenance` included, and their DAGs retry:
   - `iceberg_table_maintenance` (`retries: 1`, after 5 minutes): after a killed `optimize` or `expire_snapshots`, the
     run skips what is left for that table, goes on with the other tables, then fails. The retry runs all tables again.
     A killed `optimize` commits no compaction; files it already wrote may stay unreferenced.
   - `dbt_shop_medallion` (`retries: 2`, 10 minutes apart): the killed model fails, the models and tests that depend on
     it are skipped, and each retry is a full `dbt build`. With dbt-trino's default `on_table_exists=rename` the live
     table stays as it was if the kill lands while the new one is being built; a kill during the rename or drop steps
     may leave the table missing or a `__dbt_tmp`/`__dbt_backup` relation behind.

   So one kill does not stop the job: mark the Airflow task failed to prevent the retry. These outcomes are read from
   the DAGs and tool defaults, not exercised.
3. Ask users and dashboard owners to stop refreshing; hold the next DAG run in Airflow (pausing a DAG does not stop a
   running task). Do not plan on `CALL system.runtime.kill_query`: it also needs `ExecuteProcedure`, which no rule
   allows, so OPA denies it, admins included.
4. **Restart Trino (needs owner approval): every running query fails**, including a maintenance or dbt run.

   ```bash
   kubectl -n analytics delete pod -l app=trino,role=coordinator
   ```

   For the worker, use `role=worker` in the selector. The replacement may be created while the old pod is still
   terminating, so memory is not guaranteed to be free first. `rollout restart` starts the new coordinator beside the
   old one and may stay `Pending` on a node short of memory. A restart relieves the symptom only; the same query can
   saturate Trino again.

## Lasting changes (Git only)

`beluga-data` has `selfHeal: true`, so `kubectl scale`, `edit` or `patch` on these objects is reverted. Change the chart,
merge, and let ArgoCD sync; see [GitOps break-glass](gitops-break-glass.md) if a manual change must hold. Candidates,
each a reviewed design change with capacity checked first:

- enable the worker (`trino.workerEnabled`) if off; more replicas need a template change (`replicas: 1` is fixed);
- memory and CPU limits, within node capacity;
- query memory limits or resource groups (none exist today);
- DAG schedules that collide with interactive load;
- a Trino exporter and alerts, and probes (not present).

After the change, check through both the Service and the gateway with a real query that reads data: a metadata-only
`SHOW TABLES` does not prove the storage path.

## Escalate and record

Escalate to the repository owner if restarts repeat, a node is short of memory, or a permission change is needed.
Record the incident in [mistakes-log](../mistakes-log.md).

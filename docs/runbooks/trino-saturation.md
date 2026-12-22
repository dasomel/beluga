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

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml

kubectl -n analytics get pod -l app=trino -o wide
kubectl -n analytics top pod -l app=trino --containers
kubectl top nodes
kubectl -n analytics describe pod -l app=trino        # Last State, reason, exit code, limits, events
kubectl -n analytics get events --sort-by=.lastTimestamp | tail -30
kubectl -n analytics logs deploy/trino-coordinator --tail=300
kubectl -n analytics logs deploy/trino-coordinator --previous --tail=300   # after a restart
kubectl -n analytics logs deploy/trino-worker --tail=300                   # if the worker exists
```

Do not start a Trino CLI, `jcmd`, `jmap` or `jstack` inside a Trino pod: another JVM counts against the same memory
limit (a JVM CLI has OOM-killed a Kafka broker here). Query from outside the pod.

Also check whether a scheduled DAG is running now (Airflow UI), especially the hourly maintenance.

### Seeing the running queries

The generated policy `files/opa/trino.rego` is `default allow := false` and contains:

- no access to `system.runtime` for any group (the `system` rules cover only the `jdbc` and `metadata` schemas), so
  `system.runtime.queries` and `system.runtime.nodes` are expected to be denied, **including for `admins`**;
- no rule for viewing or killing other users' queries (`ViewQueryOwnedBy`, `FilterViewQueryOwnedBy`,
  `KillQueryOwnedBy`), so the Web UI and `/v1/query` are expected not to show other users' queries.

Whether Trino still lets a user see and cancel their own queries without such a rule is not verified here. None of this
was checked live. Do not edit `trino.rego` (generated) or widen grants during an incident; who may operate queries is an
owner decision made in `policies/`. The coordinator log and OPA decision logging (`opa.log-requests=true`) are the
available records.

## Immediate relief

In this order, stopping when pressure drops. None of these was exercised.

1. **Cancel from the client that submitted the query** (CLI `Ctrl-C`, the client's stop button, or stopping the Airflow
   task). This is Trino client-protocol behaviour, not verified on this platform.
2. Ask users and dashboard owners to stop refreshing; hold the next DAG run in Airflow (pausing a DAG does not stop a
   running task).
3. `KILL QUERY` / `system.runtime.kill_query`: **no group is granted this** by the current policy, so do not plan on it.
4. **Restart Trino (needs owner approval): every running query fails**, including a maintenance or dbt run.

   ```bash
   kubectl -n analytics delete pod -l app=trino,role=coordinator     # or role=worker
   ```

   Deleting the pod frees its memory before the replacement starts. `rollout restart` would start the new coordinator
   beside the old one and may stay `Pending` on a node short of memory. This relieves the symptom only; the same query
   can saturate it again.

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

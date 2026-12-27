# ADR-0016: Central audit log store (VictoriaLogs and Fluent Bit)

English | [한국어](0016-central-audit-log-store-ko.md)

- Status: Accepted (implementation declared; live verification pending)
- Date: 2026-12-27
- Owner: dasomel, issues #9, #35, #44 (owner decision 2026-12-27: VictoriaLogs, 90 days, audit sources first)
- Change: two new components, one new namespace with a read-only `hostPath` (security exception SE-015), no new RBAC

## Context

Audit-relevant records went only to container stdout. Node log rotation deletes them by size and a replaced pod takes
its log with it ([audit-retention](../audit-retention.md) 2.4). The four sources wrote about
14 MB per hour in total on 2026-12-27 and about 29 MB per hour while queries ran (see Cost). The lab has one control plane node with little free memory and three workers.

## Decisions

- **D-LOG-1: store.** VictoriaLogs single node in `platform-system` (same family as the deployed VictoriaMetrics),
  retention `90d`, a 20Gi `local-path` PVC and `-retention.maxDiskSpaceUsageBytes=16GiB`. No gateway route. `/delete/*`
  stays disabled; management endpoints need the key already bootstrapped for VictoriaMetrics.
- **D-LOG-2: collector.** Fluent Bit DaemonSet that tails only the container log paths of the four sources in
  `/var/log/pods`. No ServiceAccount token, no RBAC, no Kubernetes API egress.
- **D-LOG-3: namespace.** `hostPath` is outside Pod Security `baseline`, so the DaemonSet is alone in `log-collection`
  (`audit=restricted`, `warn=privileged`, default-deny both ways) instead of lowering `platform-system`.
- **D-LOG-4: identity.** uid 65534, gid 0, capabilities dropped, read-only root. gid 0 reads the runtime's
  `0640 root:root` log files. State is an `emptyDir`: a replaced collector reads the current files again.
- **D-LOG-5: what is kept.** OPA: only `Decision Log` lines. APISIX: only stdout (the access log without query
  strings); the error log on stderr can carry OAuth codes ([privileged-access-logging](../privileged-access-logging.md)
  2.1.2). Lakekeeper: only `"event_source":"audit"`. Keycloak: the whole server log; the chart now logs successful
  events at `info` (`KC_SPI_EVENTS_LISTENER__JBOSS_LOGGING__SUCCESS_LEVEL`), by default only failures were printed.
- **D-LOG-6: alerts.** Store down, a node without a collector, no rows for 30 minutes, one source without a collected
  record (APISIX 30 minutes, the others 3 hours, then 90 minutes pending), delivery retries, data near the cap. Every
  source is active without users: APISIX logs the ingress controller's sync every 60 seconds; Lakekeeper is written to
  by Flink and the hourly Iceberg maintenance, which also produces OPA decisions and Keycloak token requests.
- **D-LOG-7: disabled store.** With `logStore.enabled: false` the alert rules `rules/logs.yml` are not loaded.
- **D-LOG-8: records outlive the manifests.** The PVC carries `Prune=false,Delete=false`: disabling the store or
  reverting the change leaves the claim and the records. Deleting the Application with cascade does not: it also removes
  the chart-owned namespace `platform-system`, and the claim with it.

## Options considered

| Collector option | Access it needs | Why not chosen / chosen |
|---|---|---|
| **Fluent Bit DaemonSet, file tail** | read-only `hostPath` `/var/log/pods` on each node | Chosen: no API credential, small footprint, keeps reading a file while the store is down |
| Vector DaemonSet, `kubernetes_logs` | the same `hostPath` plus cluster-wide pod list/watch | More access; MPL-2.0; larger image |
| vlagent Kubernetes collector | the same `hostPath` plus pod list/watch | More access than a plain file tail |
| One Deployment reading `pods/log` through the API | Roles with `pods/log` in three namespaces, a token and API egress | No `hostPath` and narrower reach, but it widens RBAC, adds API egress and loses lines of pods that die while it is not following |
| Applications push directly | per-component sink configuration | No common mechanism for the four sources |

## Cost

- The collector can read every pod log file of its node, not only the four sources; only its configuration limits it.
- Requests: VictoriaLogs 50m CPU and 128Mi; each collector 10m and 32Mi (4 nodes: 256Mi and 90m in total). Limits:
  512Mi and 4 x 128Mi. Unrequested memory read on 2026-12-27 was about 980Mi (master-1), 1.9Gi (worker-1), 300Mi
  (worker-2) and 490Mi (worker-3).
- Duplicates after a collector pod is replaced. A line can be lost when the pod that wrote it is deleted while the
  collector on that node is not running.
- Volume, measured 2026-12-27 06:03 UTC with `kubectl logs --timestamps` over the current log files (0.4 h for OPA, about
  1 h for the others), message bytes only: OPA 3.7, APISIX 1.6, Lakekeeper 8.0, Keycloak 0.5, together 13.8 MB/h. A
  read earlier the same day saw about 29 MB/h in total while queries ran (Lakekeeper driven by Flink: about 5.9 MB/h
  over 40 minutes).
- Compression, measured the same day by ingesting 11.7 MB of copied log lines with the v1.57.0 binary: 1.29 MB on disk
  (9.1x; an independent run got 8.8x).
- At a sustained 29 MB/h, 90 days are about 63 GB of raw lines, about 7 GB stored. A 4GiB cap would have removed records
  after about 54 days, so the cap is 16GiB (about 7 months at that rate; 90 days up to about 70 MB/h). Above the cap the
  oldest days are dropped first; `LogStoreNearDiskCap` fires at 90% and the [runbook](../runbooks/central-log-store.md)
  shows how to read the oldest record. `local-path` does not enforce the PVC size; the workers had 41 to 45 of 975 GiB
  used.
- Records hold user names and addresses; see the [runbook](../runbooks/central-log-store.md) for who can read them.

## Not provided

No separate failure or administration domain and no Object Lock ([audit-retention](../audit-retention.md) D2, D3):
a cluster administrator can read, change or delete the records, and losing the node volume loses them. No hash chain
or signature. **This is not tamper-resistant audit evidence.**

## Escape hatch

`observability.logStore.enabled: false` removes the store, the collector, its namespace, the scrape jobs and the log
alert rules. The PVC `platform-system/victoria-logs-data` stays with its records (ArgoCD reports it as requiring
pruning); enabling the store again reuses it. To delete the records, delete the claim by hand. Moving to an external
store means changing the Fluent Bit output.

# ADR-0016: Central audit log store (VictoriaLogs and Fluent Bit)

English | [한국어](0016-central-audit-log-store-ko.md)

- Status: Accepted (implementation declared; live verification pending)
- Date: 2026-12-27
- Owner: dasomel, issues #9, #35, #44 (owner decision 2026-12-27: VictoriaLogs, 90 days, audit sources first)
- Change: two new components, one new namespace with a read-only `hostPath` (security exception SE-015), no new RBAC

## Context

Audit-relevant records went only to container stdout. Node log rotation deletes them by size and a replaced pod takes
its log with it ([audit-retention](../audit-retention.md) 2.4). The measured volume of the four sources is about
2 MB per hour in total. The lab has one control plane node with little free memory and three workers.

## Decisions

- **D-LOG-1: store.** VictoriaLogs single node in `platform-system` (same family as the deployed VictoriaMetrics),
  retention `90d`, a 5Gi `local-path` PVC and `-retention.maxDiskSpaceUsageBytes=4GiB`. No gateway route. `/delete/*`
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
- **D-LOG-6: alerts.** Store down, a node without a collector, no rows for 30 minutes, delivery retries, data near the cap.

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
- 2 MB/h is about 4.3 GB of raw lines in 90 days. The stored size was not measured. Above the 4GiB cap the oldest days
  are dropped before 90 days (alert `LogStoreNearDiskCap`). `local-path` does not enforce the PVC size.
- Records hold user names and addresses; see the [runbook](../runbooks/central-log-store.md) for who can read them.

## Not provided

No separate failure or administration domain and no Object Lock ([audit-retention](../audit-retention.md) D2, D3):
a cluster administrator can read, change or delete the records, and losing the node volume loses them. No hash chain
or signature. **This is not tamper-resistant audit evidence.**

## Escape hatch

`observability.logStore.enabled: false` removes the store, the collector, its namespace and the scrape jobs; also
remove `rules/logs.yml`, or `LogStoreDown`, `LogCollectorDown` and `LogIngestionStopped` fire. Deleting the PVC
deletes the stored records. Moving to an external store means changing the Fluent Bit output.

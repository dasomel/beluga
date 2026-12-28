# Service-Level Monitoring, Alerting and Incident Response Coverage (Proposal)


## Core service and Kafka broker presence (2026-12-23, #14)

50 rules in 6 groups across the same 14 scrape jobs: one new rule file `rules/services.yml`. No exporter, pod, RBAC,
NetworkPolicy or version change. Runbook: [service down](runbooks/service-down.md).

- **D-ALERT-38:** a core service that disappeared (pod gone, scaled to 0, image pull failure, unschedulable) raised no
  alert; only restart loops did. The kubelet `/metrics/resource` endpoint reports `container_start_time_seconds` only
  for running containers (measured 2026-12-23: all 87 running containers, none of 17 terminated), so absence is the
  signal.

  | Alert | Severity, `for` | Fires when |
  |---|---|---|
  | `ServiceDown` (`service`) | critical, 10m | no running container: `apisix`, `apisix-ingress-controller`, `manager-domain-api`, `manager-web`, `keycloak`, `openldap`, `opa`, `openfga`, `lakekeeper`, `seaweedfs` (`master-volume-s3`), `airflow`, `trino-coordinator`, `superset`, `debezium-connect` |
  | `KafkaBrokerMissing` | warning, 10m | fewer than 3 brokers running, none included |
  | `KafkaQuorumLost` | critical, 0m | fewer than 2 running (none included) in 10 of the last 15 minutes, and a broker still missing |
  | `KafkaAllBrokersDown` | critical, 10m | no broker running |

  - *Cumulative.* The three broker conditions overlap on purpose: exclusive bands reset `for` while the count moved,
    so a flapping broker hid a lost one and a staggered loss read as "resolved". `or vector(0)` covers no broker at all.
  - *Window.* `KafkaQuorumLost` counts below-quorum minutes, so a broker that comes back briefly does not reset it.
    It needs a broker still missing now, so it clears together with `KafkaBrokerMissing`. Moments with all 3 running
    clear both. A single flapping broker with the other two up is left to `ContainerRestartingFrequently`.
  - *Inhibition.* `KafkaAllBrokersDown` mutes the other two, `KafkaQuorumLost` mutes `KafkaBrokerMissing`
    (`inhibit_rules`, checked by the contract). Muted alerts stay firing in vmalert. Alertmanager v0.35.1 (local run,
    webhook receiver) sends no "resolved" when an alert becomes muted, so the portal keeps showing an already notified
    lesser alert as firing. It also never sends the "resolved" of an alert that resolves while muted; the cumulative
    conditions keep a lesser alert from resolving before its source.
  - *Portal.* `ServiceDown` for `manager-domain-api` cannot reach the Beluga Manager portal, which is that service and
    the only receiver enabled by default. It is visible in vmalert, Alertmanager and Grafana only.
  - *Limit.* A hung or not-Ready container that is still running is not detected; neither is a crash loop whose
    container comes back within 10m (`ContainerRestartingFrequently` covers that, now including the brokers).
  - *10m.* Longer than a normal rolling or recreate rollout, a broker rolling restart and a laptop boot; same as
    `ScrapeTargetDown`. A boot or image pull that takes longer is reported, correctly.
  - *Scrape gate.* The rules are evaluated only while at least one `kubelet-resource` scrape succeeds, so lost scraping
    does not page every service. It is not silent: failed scrapes raise `ScrapeTargetDown` (warning, 10m), lost target
    discovery raises `NodeMemoryMetricsMissing` (warning, 15m). If VictoriaMetrics or vmalert is down, no rule
    evaluates; only the stale Watchdog heartbeat in the Manager (30m) shows it.
  - *Node loss.* Fires for the services and brokers that ran on that node, next to `ScrapeTargetDown`, because they are
    not known to be running. Cost: a healthy node whose kubelet alone cannot be scraped gives the same alerts; these
    metrics cannot tell the two apart.
  - *Not listed.* The monitoring stack itself; optional or lab-only workloads (`trino-worker`, OpenMetadata,
    OpenSearch, `clickstream-gen`, `shop-gen`, the backup copy and its follower, off on single-node labs); CNPG
    (`CNPGDatabaseDown`); the Flink JobManager (`FlinkNoRunningJobs`); operators installed outside the two charts.
  - *Drift.* The rule file is not templated. `check-alerting-pipeline.py` renders every shipped profile (plus the Colima
    overrides) and fails if a listed container is not rendered, a new Deployment or StatefulSet is neither listed nor
    exempted, or the `KafkaNodePool` replica count is not 3.
  - *Evidence.* Static, render and `vmalert-tool` v1.158.0. A read-only live query found every selector matching one
    running container (three brokers) and no expression true. Firing was not demonstrated live.

## CNPG backup and database alerts (2026-12-23, #5)

33 rules in 5 groups across the same 14 scrape jobs: one new rule file `rules/cnpg.yml` and three more series kept by the
`cnpg` scrape job. No RBAC, NetworkPolicy, version or backup-schedule change.

- **D-ALERT-37:** nothing alerted on a failed or stale base backup, or on a CNPG database being down, for
  `postgres-main` and `manager-db`. All five alerts link the [CNPG failure runbook](runbooks/cnpg-failure.md).

  | Alert | Severity, `for` | Fires when |
  |---|---|---|
  | `CNPGDatabaseDown` | critical, 10m | `cnpg_collector_up` is 0, or the cluster has no series at all (pod gone, not `Running`, not scraped) |
  | `CNPGBackupMetricsMissing` | warning, 15m | the database is up but a plugin backup series is absent (plugin disabled or renamed) |
  | `CNPGBackupFailed` | warning, 5m | last failed backup is newer than the last completed one |
  | `CNPGBackupStale` | critical, 1h | last completed backup is older than 26h |
  | `CNPGBackupNeverSucceeded` | critical, 1h | the completed-backup timestamp is 0 |

  - *Plugin series only.* With the Barman Cloud Plugin the exporter's `cnpg_collector_*_backup_timestamp` and
    `..._first_recoverability_point` are always 0; the rules read `barman_cloud_cloudnative_pg_io_*`. The exporter's own
    `cluster` label collides with the scrape target label and becomes `exported_cluster`; the rules use `cluster`, set
    from the pod label `cnpg.io/cluster`.
  - *26h.* Both `ScheduledBackup`s are daily (02:00 and 02:30 UTC): 24h period plus 2h for the run. A timestamp of 0
    means never and is not treated as an age.
  - *VM switched off (laptop).* After a boot past the schedule, `Stale` is true and correct. CNPG 1.30.2 creates a
    backup as soon as the next run time after `lastCheckTime` is past (read in
    `scheduledbackup_controller.go`, not exercised), so `for: 1h` leaves time for start-up and that run. A catch-up whose
    upload errors raises `CNPGBackupFailed`: plugin v0.16.0 sets the failed timestamp only when `backupCmd.Take`
    errors. A backup that CNPG marks `failed` after an instance-manager restart leaves the series untouched, so only
    `CNPGBackupStale` fires (about 27h after the last good backup). Limit: if the VM never stays up for an hour, `Stale` never fires.
  - *Fresh cluster.* `immediate: true` takes the first backup at creation; `NeverSucceeded` waits 1h. A cluster that
    existed before the plugin was enabled can show it until the next scheduled run.
  - *Per cluster by name.* `absent()` needs the two cluster names; a new CNPG cluster has to be added to the rules, the
    scrape job and `check-alerting-pipeline.py`. With `managerDb.backup.enabled=false`,
    `CNPGBackupMetricsMissing` fires for `manager-db`: it has no backup.
  - *Not covered.* `ContinuousArchiving=False` as such (only `WalArchiveBacklog`), a backup that is restorable (see
    `tests/34`), and failure of the whole VM, which also stops the alerting stack.
- **Evidence.** Series and values read by the lead from each instance's `:9187/metrics` on 2026-12-22.
  Static: `check-alerting-pipeline.py` and `tests/test_alerting_pipeline_contract.py` (exact expressions, windows,
  severities, keep filter). Behaviour: `tests/test_cnpg_backup_alerts.py` with `vmalert-tool` v1.158.0, run on the
  author's host; it is skipped where `vmalert-tool` is absent, including the current CI. **Live verification pending:**
  the series through VictoriaMetrics, rule load (`tests/31` now expects 33 rules) and any firing.

## ArgoCD Application alerts (2026-12-21, #14)

28 rules in 4 groups across the same 14 scrape jobs: two rules added to `rules/pipeline.yml`; no scrape job, component,
RBAC or network change. This implements detection layer 1 of [GitOps drift control](gitops-drift-control.md) 4.2.

- **D-ALERT-36:** `argocd_app_info` was already scraped (job `argocd-application-controller`, `argocd-metrics:8082`)
  but no rule used it. `ArgoCDAppOutOfSync` (warning, `for: 30m`) fires when an Application is not `Synced`
  (`OutOfSync` or `Unknown`); `ArgoCDAppUnhealthy` (warning, `for: 15m`) when its health is `Degraded`, `Missing` or
  `Unknown`. Both link the new section
  [GitOps state recovery: Symptoms and alerts](runbooks/gitops-state-recovery.md#symptoms-and-alerts).
  - *No Application names.* The selectors filter only `job`, so the Kakao Applications and any later ones are covered;
    `tests/31` requires one series per live Application (read with `kubectl get applications -A`), not named ones.
  - *Aggregated per Application.* ArgoCD v3.5.0 exports the info metric with `autosync_enabled`, `repo`,
    `dest_server`, `dest_namespace`, `sync_status`, `health_status` and `operation` as labels
    (`controller/metrics/metrics.go` at v3.5.0), so a sync retry (`operation` flips between empty and `sync`), a
    break-glass pause (`autosync_enabled` flips) or a `Progressing` flap starts a new series and would restart the
    `for` timer. Live there were 12 series for 3 Applications since 2026-12-18. Both rules therefore use
    `max by (namespace, name, project) (...) == 1`; `namespace` is the Application's namespace (`argocd`), which also
    keeps Alertmanager's `alertname, namespace` grouping meaningful.
  - *Health values.* v3.5.0 (`gitops-engine/pkg/health/health.go`) emits `Healthy`, `Progressing`, `Suspended`,
    `Degraded`, `Missing` and `Unknown`; sync status is `Synced`, `OutOfSync` or `Unknown`. `Progressing` is excluded
    (every rollout and hook passes through it; live it lasted at most 1.5 min), `Suspended` too (a deliberate pause).
    A stuck rollout still reaches `Degraded` once its progress deadline passes.
  - *Severity: warning, Degraded included.* Critical is reserved for data loss or a layer outage with a direct signal
    (`FlinkNoRunningJobs`, `FlinkCheckpointsStalled`, `CertificateExpiringSoon`, `NodeMemoryLow` <10%). Application health
    is an aggregate over a whole chart: one non-ready optional component makes `beluga-data` `Degraded`, and drift
    control 4.1 classes Degraded health as tolerated, report only. The component alert for the same failure carries the
    critical page with the layer context, so a critical ArgoCD tier would duplicate it. Escape: add a critical tier
    after measured episodes.
  - *Windows.* 30m is several reconcile periods (the default 3 min) plus retries; 15m matches the existing
    `NodeMemoryMetricsMissing` and certificate grace windows.
  - *Cost.* An authorised break-glass that pauses auto-sync for more than 30m fires `ArgoCDAppOutOfSync` on
    `beluga-root` and the paused child (expected; the runbook says to note it in the record and silence it until expiry).
    If the application controller is down, the series disappear and neither rule fires; only `ScrapeTargetDown` covers
    it (no `absent()` rule, which would fire on every profile without ArgoCD metrics). A deleted Application is silent too.
- **Evidence.** Labels read live and read-only on the Vagrant cluster on 2026-12-21 through VictoriaMetrics
  (`name`, `namespace=argocd`, `project=default`, `sync_status`, `health_status`, `autosync_enabled`, `operation`,
  `dest_namespace`, `dest_server`, `repo`): `beluga-root`, `beluga-platform`, `beluga-data` all `Synced`/`Healthy`,
  both expressions return no series. Replayed over the stored history (since 2026-12-18 15:15Z, the rebuild) at 30s:
  not-Synced episodes of 6.0, 1.0, 1.0, 4.5 and 4.5 min (the last two the 2026-12-20 break-glass drill), so none
  would have reached 30m; no `Degraded`/`Missing`/`Unknown` sample at all, only `Progressing` up to 1.5 min.
  Static: `check-alerting-pipeline.py` (self-test mutations for the job filter, both exclusions, the aggregation,
  the windows, severity, runbook anchor and summary), `tests/test_alerting_pipeline_contract.py`,
  `tests/test_external_endpoints.py`. **Not live yet:** the rules load only after merge and the ArgoCD sync of
  `beluga-platform`; `tests/31` then expects 28 rules. Firing is not verified.

## Certificate alerts (2026-12-08, #47)

26 rules in 4 groups across the same 14 scrape jobs: one new rule file, no scrape job, component, RBAC or network change.

- **D-ALERT-35:** cert-manager was already scraped (job `cert-manager`, 9402) but no rule used it.
  `rules/certificates.yml` (group `certificates`) adds `CertificateNotReady` (warning, `Ready != True` for 15m),
  `CertificateRenewalOverdue` (warning, more than 1h past `renewalTime`, `for: 5m`) and `CertificateExpiringSoon`
  (critical, `notAfter` under 7 days, `for: 5m`) on `certmanager_certificate_ready_status{condition="True"}`,
  `certmanager_certificate_renewal_timestamp_seconds` and `certmanager_certificate_not_after_timestamp_seconds`, linked to
  [certificate lifecycle 3.1](certificate-lifecycle.md#31-certificate-alerts-d-alert-35-2026-12-08). The timestamp rules ignore the 0
  samples cert-manager exports for a never-issued Certificate, and `CertificateExpiringSoon` inhibits
  `CertificateRenewalOverdue` for the same `namespace`/`name`. That section records the grace
  and floor rationale (interim values for its D4) and the response steps.
- **Evidence.** Metric names and labels measured read-only on the Vagrant cluster (cert-manager v1.21.1, 6 Certificates,
  2026-12-08); the three expressions return no series there. Static: `check-alerting-pipeline.py`,
  `tests/test_alerting_pipeline_contract.py`, `vmalert -dryRun` (v1.155.0). **Not live yet:** the rules load only after merge
  and the ArgoCD sync of `beluga-platform`; `tests/31` then expects 26 rules in 4 groups and one `ready_status` series per
  live Certificate. Firing is not verified.

## Internal portal receiver: Beluga Manager (2026-12-03)

Owner decision: for now Alertmanager notifies the internal portal, Beluga Manager, instead of an external channel.
D-ALERT-34 ([ADR-0011](adr/0011-alerting-vmalert-alertmanager.md)) adds the `manager-portal` webhook receiver and
the Manager intake (D-MALERT-1..4, [API reference](../manager/docs/api-reference.md#alerts)); the console
**Alerts** view lists what was delivered, with a `Watchdog` heartbeat panel. No rule changes (23 rules).

- **On since the Manager pin.** `observability.alertmanager.portal.enabled` ships `true` since the Manager images
  were pinned to the main `2f3ed0d` build, which contains the intake. On an existing cluster, run
  `scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only` before that sync.
  Steps and troubleshooting: [runbook](runbooks/alertmanager-portal-receiver.md).
- **Routing when on.** `Watchdog` goes only to the portal every 10 minutes and is shown as the heartbeat (stale after
  30 minutes without a firing delivery), so a silent vmalert -> Alertmanager -> Manager path becomes visible in the
  console. Every other alert goes to the portal first with `continue: true`, so the D-ALERT-32 receiver below still
  gets `critical`/`warning` when it is enabled.
- **Inside the cluster only.** URL and token come from the bootstrap Secret `alertmanager-portal-receiver`;
  Alertmanager egress gains only `manager-domain-api:8787`, and `manager-alert-intake-ingress` admits only
  Alertmanager there. The gateway path is refused (404 on proxy headers).
- **Evidence.** Render checks and a local delivery run (pinned Alertmanager v0.34.2 -> real Manager app -> Postgres:
  three deliveries accepted, Watchdog heartbeat stored, a test alert stored once and resolved once). Live since the
  #539 pin (2026-12-03): `tests/31` passes the portal check (routing, webhook delivery counters, Manager intake), the
  Watchdog heartbeat is stored, and a real `KubeletPodEvictions` alert reached the portal (D-ALERT-31 below).

Not covered: acknowledging or silencing from the console (use the Alertmanager UI), per-user notification, and an
external dead-man check for `Watchdog` (the portal heartbeat sits inside the same cluster).

## Backup copy freshness alert (2026-12-02, #5)

23 rules across 14 scrape jobs: one new static scrape job; no component or RBAC.

- **D-ALERT-33:** the off-node copy of the PostgreSQL backups (D-DR-2, [HA/DR objectives](ha-dr-objectives.md)
  2.5) is only as fresh as its `weed filer.sync` follower, and the follower retries forever without
  restarting, so `ContainerRestartingFrequently` never sees a stall. Each follower container (one per followed
  bucket path: `filer-sync` for the postgres-main backups, one more per `seaweedfs.backupCopy.extraPaths`
  entry, D-BCP-4) runs with its own `-metricsPort` (`metricsPort` + i: 9327, 9328, ...; the containers share
  the pod network). VictoriaMetrics scrapes one target per container through
  `storage/seaweedfs-backup-sync-metrics` (job `seaweedfs-backup-sync`, target label `backup_path`, keeping only
  `SeaweedFS_filerSync_sync_offset`; `observability.seaweedfsBackupSync.paths` lists the same paths in the same
  order and the checker compares it with the rendered follower), and `BackupCopySyncStalled` (warning,
  `for: 10m`) fires per `backup_path` when `time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset) / 1e9 > 900`,
  or when that target is up but has never reported an offset. Metric name and behaviour are from the SeaweedFS 4.41 source:
  the gauge holds the last processed event time (unix ns), and the filer's 5 s idle heartbeat moves it to the
  current time while the follower is caught up. Scratch check (two throwaway 4.41 servers, 2026-12-02): the
  gauge tracked the current time while idle; with filer B stopped the follower kept running (no restart) and
  the gauge stayed at the last processed event, so the lag grew. Network: `victoria-metrics-egress` gains
  storage/`app=seaweedfs-backup-sync` on each metrics port and `seaweedfs-backup-sync-metrics-ingress` admits only
  VictoriaMetrics. Toggle `observability.seaweedfsBackupSync.enabled` (beluga-platform) together with
  `seaweedfs.backupCopy.enabled` (beluga-data); the checker requires them to agree. Cost: a full replay after
  the copy is rebuilt can fire it once. Escape: tune the threshold from live lag samples. **Not caught:** a
  single event whose write fails is retried for 6 s, logged and skipped (the saved offset stays at the oldest
  failure and is replayed on restart), and while the follower is caught up the 5 s heartbeat keeps the gauge
  current; so copy-side volume slot exhaustion (`volumeMax` 16, "no free volumes") or a failed chunk read drops
  files without firing it. Those drops are caught only by `tests/35` and the follower logs (a filling copy disk is
  covered by `DataFilesystemLow`). **Firing is not
  verified live.** Response: [HA/DR objectives 2.5](ha-dr-objectives.md).

## Notification receiver, off by default (2026-11-30, #408)

Alertmanager still ships with the null receiver: the 23 rules are evaluated and visible in Grafana, and
**no notification leaves the cluster**. D-ALERT-32 ([ADR-0011](adr/0011-alerting-vmalert-alertmanager.md))
adds the mechanism only; the destination is still an owner decision.

To turn it on (all three are required, otherwise the chart fails to render):

1. Create the Secret that holds the webhook URL, in `platform-system`. The URL never goes into values or Git:
   `kubectl -n platform-system create secret generic alertmanager-receiver --from-file=url=/path/to/url-file`
   (a file with the URL on one line, no trailing newline).
2. Set `observability.alertmanager.receiver.enabled: true`, `secretName: alertmanager-receiver` and, for a
   Slack-compatible incoming webhook, `type: slack` (default `webhook` posts the Alertmanager JSON payload).
3. Add the destination to `observability.alertmanager.extraEgress` as a NetworkPolicy egress rule (peer and port).
   An `ipBlock` rule on TCP 443 is rejected by `check-alerting-pipeline.py` (D-ALERT-14) and needs a reviewed
   contract change first.

Do step 1 before step 2. The chart cannot check that the Secret exists, and the Alertmanager Deployment is
`Recreate` with a required Secret volume: if the Secret or its key is missing when the change syncs, the running
Alertmanager pod is stopped and the new one stays in `ContainerCreating` (`kubectl -n platform-system describe pod
-l app=alertmanager` shows `FailedMount ... secret "alertmanager-receiver" not found`), so the Alertmanager UI
and silences are unavailable and `tests/31` fails. Fix: create the Secret with the configured key (the pod then
starts on its own), or set `receiver.enabled: false` again.

Every `extraEgress` rule needs both `to` and `ports` while the receiver is enabled; an empty rule would allow all
egress and fails the render.

Routing when enabled: `critical` and `warning` alerts go to the receiver (critical repeats hourly, warning every
4 hours); `Watchdog` and any other severity stay on the null receiver. Evidence so far is render-only
(`tests/test_alertmanager_receiver.py`); delivery has not been measured live. A lab check without any external
service: run a disposable HTTP sink pod labelled `app: alert-sink` in `platform-system`, point the Secret at
`http://<sink-service>.platform-system.svc.cluster.local:8080/`, allow that pod and port in `extraEgress`,
and confirm the sink logs a POST for a firing warning alert.

Not covered: email, PagerDuty, per-team routes and an external dead-man check for `Watchdog`. Showing alerts in
Beluga Manager is the [internal portal receiver](#internal-portal-receiver-beluga-manager-2026-12-03) (D-ALERT-34).

## Pod eviction alert (2026-11-30, #408)

22 rules across 13 scrape jobs; no new scrape job, component or RBAC.

- **D-ALERT-31:** kubelet `/metrics` has no per-pod ephemeral-storage usage series (D-ALERT-6),
  so nothing warned when a pod crossed the #403/#408 bounds. `KubeletPodEvictions` (warning,
  immediate) fires when `kubelet_evictions{job="kubelet"}` grew in the last 30m, per node and
  `eviction_signal`: `ephemeralcontainerfs.limit`, `ephemeralpodfs.limit` and `emptydirfs.limit`
  for the declared bounds, and the node-pressure signals (`nodefs.available`,
  `imagefs.available`, `memory.available`, ...). The kubelet job's keep filter now retains
  that one counter. The series does not exist until a node's first eviction, so the rule
  compares against the value 30m earlier or 0, and test 31 cannot require the series.
  Cost: it reports after the eviction, names only node and signal (find the pod with
  `kubectl get events -A --field-selector reason=Evicted`), and stays up for 30m.
  Escape hatch: kube-state-metrics pod status reasons, or a reviewed per-pod usage source.
  Evidence: the expression was evaluated on the lab VictoriaMetrics on 2026-11-30 (empty
  result, no evictions; the same shape over `vm_rows_inserted_total` returned growth, including
  the no-earlier-sample branch). The metric name and its limit signals come from the upstream
  kubelet source. **Firing confirmed live on 2026-12-03:** a disposable pod over its 20Mi
  ephemeral-storage limit was evicted on `worker-3`; the alert went active with
  `eviction_signal=ephemeralpodfs.limit` about 20 s later and reached the Beluga Manager portal
  (D-ALERT-34) within a minute. `emptydirfs.limit` was not exercised
  ([evidence](ephemeral-storage-bounds.md#confirmed-live-2026-12-03-vagrant-lab)).
  Response: [ephemeral storage bounds](ephemeral-storage-bounds.md#responding-to-kubeletpodevictions).

## Data freshness: Flink checkpoint alerts (2026-11-28)

21 rules across 13 scrape jobs (22 since D-ALERT-31); no new scrape job, component or RBAC.

- **D-ALERT-29:** Iceberg sinks commit only on a completed checkpoint, so a Flink job can
  stay `RUNNING` while its table silently stops updating; `FlinkNoRunningJobs` only sees job
  counts. `FlinkCheckpointsStalled` (critical, 5m) fires when a reported job's
  `flink_jobmanager_job_numberOfCompletedCheckpoints` has not changed for 10m (all jobs
  checkpoint every 30s, about 20 per window). `FlinkCheckpointsFailing` (warning, 5m) fires
  when `..._numberOfFailedCheckpoints` changes at least 3 times in 15m. Both use the per-job
  series the existing `flink` job already scrapes. VictoriaMetrics counts a new series' first
  sample as a change: Stalled cannot fire in a job's first 10m, and Failing needs only two
  real failures within 15m of a resubmission or JobManager restart. Known gap: a job that
  reaches FAILED/CANCELED loses its per-job series while others keep `numRunningJobs >= 1`,
  so neither rule fires for it; D-ALERT-30 below closes this. Measured live before
  merge: every job completed 20 checkpoints per 10m and both expressions were empty.
  Cost: JobManager-only metrics, fixed windows; escape: tune from measured checkpoint times.
- **D-ALERT-30:** `FlinkJobMissing` (critical, 10m) is one `absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="<name>"})`
  per expected SQL job (`beluga_cdc_orders`, `beluga_cdc_customers`,
  `beluga_events_sessionization`; beluga-data `flink.sqlJobsEnabled` is true in every
  profile). It fires when one job is gone while others still run, which the count-based and
  per-series rules cannot see. Live before merge: the expression was empty; a non-existent
  name returned a series labelled with that `job_name`. The expression is gated with
  `and on() up{job="flink"} == 1`, so a JobManager or scrape outage pages only through
  `FlinkNoRunningJobs`/`ScrapeTargetDown` instead of three extra critical alerts. Cost: a new SQL job needs a reviewed
  entry here and in tests/31; escape: drop an entry when its job is retired.

## Node memory, restarts and clock checks (2026-11-16, #45 / #408)

Declared, not verified live: 18 rules across 13 scrape jobs; no new components or RBAC.

- **D-ALERT-22:** `NodeMemoryLow` uses `100 * (1 - working_set / capacity)`,
  aggregating each input by `node` before division because resource and cAdvisor jobs
  have different labels. Warning: <15% for 5m; critical: <10% for 2m.
  The supplied incident estimate 22/24 GiB implies 8.3% headroom and would cross both
  thresholds if sustained. This is an inference, not a replay of incident metrics.
  Working set is not Linux `MemAvailable` and does not isolate unreclaimable slab or
  count OOM kills. Cost: heuristic lead time/cache accounting; escape: tune with live samples.
  cAdvisor now also keeps `machine_memory_bytes`, which has no `id`/`device` labels;
  filesystem filters still exclude overlay/tmpfs and `/dev/shm`.
- **D-ALERT-26/27 (#428 follow-ups):** `NodeMemoryMetricsMissing` warns when either
  exact memory input selector is globally absent for 15m, matching the filesystem
  absence grace to tolerate node restarts. It does not detect partial node loss;
  test 31 still checks inputs on every node. Inspect kubelet scrapes and metric filters.
  Alertmanager suppresses `NodeMemoryLow` warning while critical fires for the same
  `node`: aggregation removes `instance`, so instance equality would suppress other
  nodes' warnings too. Cost: delayed/global absence and hidden duplicate warning;
  escape: reviewed per-node inventory or a coordinated aggregation/inhibition change.
- **D-ALERT-23:** `ContainerRestartingFrequently` warns after 5m when start time
  changes >=3 times in 30m for the same Pod/container series. New Pod names during
  rollouts are separate series, never summed. Resource metrics have no owner-kind
  label. The rule therefore allowlists the chart's Deployment/StatefulSet Pod name
  patterns with Kubernetes safe-encoded hashes; chart Jobs (including migration/seed/hooks) are excluded. Operator-managed
  Kafka/CNPG/Flink and custom workloads are outside this generic rule; Flink's existing
  restart rule remains. A custom Job deliberately reusing an allowlisted controller's
  Pod naming pattern cannot be distinguished with these inputs. Cost: bounded
  coverage; escape: reviewed owner metadata, not a fake `owner_kind` selector.
- **D-ALERT-24/25:** no in-cluster vmalert rule can compare the node clock to an
  independent reference when the node, exporter and evaluator share that clock.
  Run `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/32-node-clock-sanity.sh`
  on the trusted operator host. It privately flattens the caller/repo kubeconfig;
  kubectl retains CA/client-certificate verification and reads `/healthz` response
  `Date` via `-v=8` (not `/version` body time). It prints API skew and each Ready
  heartbeat's future skew. Default `NODE_CLOCK_MAX_SKEW_SECONDS=120` must be a positive
  integer. Absolute API skew above the threshold, a future heartbeat above it, missing
  headers/heartbeats, TLS/auth failures and API unavailability fail closed. Request
  latency and HTTP Date's one-second precision are allowed in the API comparison.
  Cost: point-in-time check, trusted host/proxy time, client-go text-header format;
  escape: inspect host/guest time directly if the API/TLS is broken. This is neither
  continuous paging nor NTP configuration/remediation.

Metric provenance: the [Kubernetes v1.35 resource collector](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.35.0/pkg/kubelet/metrics/collectors/resource_metrics.go)
was read and confirms the working-set and start-time names and Pod/container/namespace
labels. The [cAdvisor v0.53 machine collector](https://raw.githubusercontent.com/google/cadvisor/v0.53.0/metrics/prometheus_machine.go)
was read and confirms machine capacity and its lack of filesystem labels.
The [client-go v0.35 transport](https://raw.githubusercontent.com/kubernetes/client-go/v0.35.0/transport/round_trippers.go)
was read and confirms verbosity 8 response headers. These are upstream contracts;
export/collection on the deployed kubelet is inferred, not measured by this worker.
Repository incident raw/28 establishes only the earlier 14-rule test, not the new inputs.
The [controller hash](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.35.0/pkg/controller/controller_utils.go)
and [safe-encoding alphabet](https://raw.githubusercontent.com/kubernetes/apimachinery/v0.35.0/pkg/util/rand/rand.go)
were also read: excluding vowels in the hash segment avoids matching names such as
`keycloak-clients-*` and `lakekeeper-bootstrap-*` as Deployment Pods. The offline
checker verifies every rendered chart Job is excluded and every chart Deployment/
StatefulSet is included for all four value combinations.

Operator response: inspect host/VM memory, slab, OOM logs and previous container logs;
reduce the identified workload only after reviewing its availability impact. If the API
is unreachable, use host/VM diagnostics. Compare trusted host time with guest/RTC before
using the documented [Colima recovery procedure](colima-single-node.md). No automatic
reboot, workload deletion or clock correction is added here. Existing null receiver sends
no external notifications; whole-node/evaluator failure still needs an external watchdog.

To confirm live: test 31 must find positive capacity/working set on every node, matching
node labels, restart series, and 18 healthy rules; test 32 must read Date using the real
client-certificate kubeconfig and reject future heartbeat/clock drift. Confirm warning and
critical transitions under separately authorized tests, cache/slab behavior and notification
routing. Offline checks validate structure and stubs, not PromQL evaluation or delivery.

> **Update 2026-11-15 — issues #408 and #412, declared state (not verified live):** VictoriaMetrics now discovers all nodes and CNPG pods in `database`/`platform-system`, and scrapes the Flink JobManager Prometheus reporter (`:9249`) via static `Service/flink-cluster-metrics` (`flink-cluster-metrics.streaming.svc.cluster.local:9249`, `D-ALERT-21`) with **no new RBAC**. Direct kubelet TLS `:10250` uses ServiceAccount `victoria-metrics`, `nodes/metrics get` and node list/watch; pod discovery has namespace-scoped list/watch only. No `nodes/proxy` or Secret API access. Three kubelet jobs keep filesystem/resource series (`kubelet-resource` also retains `container_start_time_seconds` for Flink restart detection); cAdvisor also keeps machine memory capacity and keeps host filesystem usage/limit with `id="/",device=~"/dev/.+",device!="/dev/shm"`, discarding tmpfs/overlay series. NodeRootFilesystemLow keeps its name and evaluates capacity >1073741824 bytes per `node, device` (root/data disks). The measured 100%-full cloud-init ISO makes worst-of-all-devices incorrect. Filesystems <=1 GiB or outside `/dev/` are uncovered; the absence alert and test 31 (capacity >1 GiB on every node, devices printed) are backstops; escape: node-exporter mountpoint labels. No node-exporter or kube-state-metrics is added. vmalert evaluates 18 rules across 13 scrape jobs: root/data free <20% warning / <12% critical, slot WAL >512MiB/10m warning / >900MiB/2m critical, inactive slots /15m, pg_wal >2GiB/10m, archive ready >20/15m, scrape down /10m, `NodeRootFilesystemMetricAbsent` /15m warning (global absence of the exact usage/limit selectors; test 31 checks every node), `FlinkNoRunningJobs` /5m critical (`up{job="flink"} == 0` or `absent(flink_jobmanager_numRunningJobs{job="flink"})` or `< 1`), `FlinkJobManagerRestarting` /5m warning (`changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2` or `resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2`), and Watchdog. Per-pod ephemeral storage is omitted: container fs does not establish total logs/emptyDir usage. Single-node VM remains a shared failure domain. Alertmanager retains silences/nflog on a 256Mi PVC; its default null receiver sends **no external notifications**. Receiver/channel ownership is open; `observability.alertmanager.config` plus `extraEgress` support a later approved values change. Grafana's built-in Alertmanager datasource and VM's `-vmalert.proxyURL` expose alerts/rules without a plugin or public hostname. `check-alerting-pipeline.py` checks only structure; `tests/31-alerting-pipeline.sh` must confirm Ready, TLS/RBAC/discovery, series, evaluations and Watchdog delivery. See [ADR-0011](adr/0011-alerting-vmalert-alertmanager.md), [CDC/storage runbook](runbooks/cdc-slot-wal-retention.md), and [Flink HA broken checkpoint runbook](runbooks/flink-ha-broken-checkpoint.md). The proposal below is historical; its “no evaluator/Alertmanager” statements describe the earlier state.

> **2026-11-12 CDC disk detection:** `tests/29-cdc-slot-wal-retention.sh` reads retained slot WAL (<1GiB), `/kafka/logs` allocated usage on every Connect pod (<=200MiB), and kubelet nodefs/imagefs free space (>=20%). Connect's unbounded hourly logs independently filled nodefs while WAL filled imagefs. GitOps now declares console logging, ERROR reconnect loggers, bounded log/tmp emptyDirs and an ephemeral-storage limit; runtime log rotation and eviction behavior remain unverified by this change. The current VM scrape list has no CNPG 9187 or node exporter target, no custom-query ConfigMap, alert evaluator or provisioned-dashboard convention. Default CNPG `cnpg_pg_replication_slots_*` metrics do not establish VM collection/alerting. This is a point-in-time check; scheduling and automatic notification remain a gap. [Recovery runbook](runbooks/cdc-slot-wal-retention.md).

English | [한국어](monitoring-alerting-coverage-ko.md)

> **Update 2026-11-09 (issue #366):** the findings below describe the 2026-10-07 state. The Prometheus Stack claim was replaced by VictoriaMetrics single-node + Grafana (`gitops/charts/beluga-platform/templates/observability.yaml`, VERSIONS.md rows), the `grafana-external` NodePort shim was removed, and Grafana is served at `grafana.<baseDomain>` through APISIX with Keycloak SSO. Alerting rules, Alertmanager and logs (Loki) remain out of scope; logs stay on Kubernetes Events.

Refs [Issue #14](https://github.com/dasomel/beluga/issues/14) ("Define service-level monitoring, alerting, and incident response coverage").

> **Status: PROPOSAL. Documentation only.** No rule, exporter, dashboard, script or manifest is changed. Repository statements
> carry a `file:line` read at the commit this document was written against. Live statements come from read-only `kubectl`
> commands run on 2026-10-07 (~14:07 UTC) and are labelled **L#**; unmeasured items are **not verified live**. External
> statements cite an official page `[S#]` (accessed 2026-10-07) or say **no official recommendation**. Severity, response
> targets and ownership are **Owner decisions**: they are offered as options with a basis, never as facts.

---

## 1. Purpose and issue mapping

| Issue #14 acceptance criterion | Where addressed |
|---|---|
| Critical services have actionable alerts | Sections 3 (gap) and 4.2 (catalog) |
| Severity and response targets documented | Section 4.3 (options) |
| Runbooks exist and are linked from alerts | Section 4.5 |
| One controlled fault per major layer demonstrates detection | Section 5 |
| Operational health reporting generated repeatably | Section 4.6 |

---

## 2. Current state (verified)

### 2.1 Repository

Historical baseline (2026-10-07), from before the alerting stack existed.

| Fact | Evidence |
|---|---|
| "Prometheus Stack 67.4.0 (`prometheus-community/kube-prometheus-stack`)" is listed as a component and in the README architecture table | [`VERSIONS.md:20`](../VERSIONS.md#L20), [`README.md:66`](../README.md#L66) |
| The only repository artifacts for it are a values block (`prometheusGrafana.enabled: true`, ports) and a NodePort `Service` `grafana-external` selecting `app.kubernetes.io/name=grafana`. A repo-wide search for `kube-prometheus`, `alertmanager`, `PrometheusRule`/`ServiceMonitor` finds only the `VERSIONS.md` row; no template, bootstrap step or ArgoCD Application installs the stack | [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22), [`platform-services.yaml:8-21`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L21) |
| Kafka has no `metricsConfig`, and no pod carries `prometheus.io/scrape` annotations (search over `gitops/`: no match) | [`03-strimzi-kafka.yaml:34-108`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L34-L108) |
| Keycloak registers a `grafana` OIDC client (the login side exists, the service does not) | [`keycloak.yaml:211`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L211) |
| `make test` / `tests/01-cluster-health.sh` check node count and pod phases once; they are state checks, not monitoring (`tests/01` lines 13-37) | [`01-cluster-health.sh:13-37`](../tests/01-cluster-health.sh#L13-L37), [`run-all.sh:12-29`](../tests/run-all.sh#L12-L29) |
| Existing report-style tooling that can be a pattern: `make drift-live --out` JSON, `scripts/generate_sizing_report.py`, `scripts/generate_release_qa_report.py` | [`Makefile:147-155`](../Makefile#L147-L155) |
| The mistakes log shows silent failures that monitoring should have surfaced: stuck hook Jobs, a 10-day Keycloak CrashLoop, a stalled import Job for 8 days, `selfHeal` silently reverting a fix | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:63`](mistakes-log.md#L63), [`:86`](mistakes-log.md#L86), and the 2026-09-08 entry |

### 2.2 Live measurements (read-only, 2026-10-07)

Historical baseline from before the alerting stack existed. Section 3 has the current state.

| # | Command | Result |
|---|---|---|
| L1 | `kubectl get prometheusrules,servicemonitors,podmonitors,alertmanagers,prometheuses -A` | `error: the server doesn't have a resource type "prometheusrules"` (the Prometheus Operator CRDs are not installed) |
| L2 | `kubectl get pods -A \| grep -E "prometheus\|alertmanager\|grafana\|kube-state\|node-exporter"` and `kubectl get svc -A \| grep -i -E "prom\|graf\|alert"` | no pod; one Service `platform-system/grafana-external` (NodePort 30000) whose Endpoints are `<none>` |
| L3 | `kubectl get apiservices \| grep metrics` | `metrics.k8s.io` served by `kube-system/metrics-server` (resource metrics only; no alert evaluation) |
| L4 | `kubectl -n argocd get cm argocd-notifications-cm` | exists with `DATA 0` (no triggers/services configured); the notifications controller pod runs |
| L5 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; cluster `status.conditions` | two backups (started 2026-10-05T02:00:00Z; second created 2026-10-07T02:09:09Z) hung for about 2 days and about 7h50m and were marked `failed` only at the instance-manager restarts ("instance manager was restarted during backup"); no `lastSuccessfulBackup`; `ContinuousArchiving=False` since 2026-10-04T07:19:43Z (`AccessDenied ... CreateBucket`, see [HA/DR objectives](ha-dr-objectives.md) 2.2). Nothing alerted on it (no alerting stack, L1): a rule must cover both "backup running longer than N hours" and "ContinuousArchiving false" |
| L6 | `kubectl -n streaming get kafka beluga-kafka` conditions | `Ready=True` plus a `Warning` `KafkaMinInsyncReplicas` ("min.insync.replicas ... defaults to 1 which does not guarantee reliability") |
| L7 | `kubectl get certificates -A` | 4 Certificates `Ready=True`; renewal times 2026-12-03 (3 leaf certs) and 2027-06-04 (internal CA) |
| L8 | `kubectl get pods -A` restart counts (cumulative, 3d6h cluster age) | highest: `metallb-frr-k8s` 258, `metallb-speaker` 251, `cert-manager-cainjector` 242, `clickstream-gen` 217, `openldap` 205, `apisix-ingress-controller` 186, `seaweedfs-0` 165, `cnpg-controller-manager` 156; cause not investigated. No non-Running pods; no Warning events at measurement time |
| L9 | `kubectl get --raw .../flink-cluster-rest:8081/proxy/jobs/overview` | 3 jobs `RUNNING`; started 10:19 UTC (not the cluster creation time), i.e. restarted at least once without anything signalling it |

---

## 3. Gaps against the acceptance criteria

| Criterion | Status | Gap |
|---|---|---|
| Critical services have actionable alerts | **Partial (2026-12-28)** | vmalert and Alertmanager run (ADR-0011), and every rule links a runbook. Still without an alert of their own, among others: Trino query health (no metrics exporter), Kafka lag and under-replicated partitions, a failed Kafka Connect connector or task, PostgreSQL replication lag, a login probe, and a container that runs but hangs |
| Severity and response targets | **Partial** | Every rule has a severity. Response targets, ownership and report cadence are owner decisions (section 6) |
| Runbooks linked from alerts | **Met** | Every rule carries a `runbook_url`; the static gate checks it. Some links lead to a reference document instead of a runbook |
| Controlled fault per layer | **Met (2026-12-28)** | One controlled fault for each of the six layers of section 5 raised its alert on the Vagrant cluster |
| Repeatable health report | **Partial** | A point-in-time report pattern exists (2.1) but nothing covers service health or trends |

The table was rewritten on 2026-12-28. The first version (2026-10-07) found no metrics stack at all.

---

## 4. Proposal (all **Proposed**)

### 4.1 Principles

Alert on symptoms that matter to users, keep alerts few, tolerate short blips, make every alert actionable and link it to a console and a runbook [S1]. Alertmanager only routes and groups notifications; rule evaluation is Prometheus' job [S2].

### 4.2 Alert catalog (starting set, per layer)

Metric names are quoted only where an official page was read; other rows say "confirm during implementation".

| Layer | Signal (condition to alert on) | Metric / source | Severity (option) |
|---|---|---|---|
| GitOps | Application not `Synced` for 30m (`ArgoCDAppOutOfSync`) or health `Degraded`/`Missing`/`Unknown` for 15m (`ArgoCDAppUnhealthy`, D-ALERT-36, [runbook](runbooks/gitops-state-recovery.md#symptoms-and-alerts)) | `argocd_app_info{job="argocd-application-controller"}` [S3], aggregated `max by (namespace, name, project)` | warning (both; Degraded stays warning, see [D-ALERT-36](#argocd-application-alerts-2026-12-21-14)) |
| GitOps drift | unauthorized drift reported | `make drift-live` JSON (see [GitOps drift control](gitops-drift-control.md)) | warning |
| PostgreSQL | instance down; replication lag; **no recent successful backup / no recoverability point** | `cnpg_collector_up`, `cnpg_pg_replication_lag`, `cnpg_collector_last_failed_backup_timestamp`, `cnpg_collector_last_available_backup_timestamp` (port 9187, PodMonitor created manually) [S4]; with the Barman Cloud Plugin (manager-db, and postgres-main after D-BCP-3) the backup ones are `barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp`, `..._last_available_backup_timestamp`, `..._first_recoverability_point` (plugin v0.16.0 `web/docs/observability.md`; scraped and alerted since [D-ALERT-37](#cnpg-backup-and-database-alerts-2026-12-23-5); replication lag is not) | critical (down, backup stale) |
| Kafka | broker/controller down, under-replicated partitions, consumer lag (CDC) | needs `metricsConfig` (JMX exporter or Strimzi Metrics Reporter) and Strimzi's example rules [S5]; metric names: confirm | critical / warning |
| Kafka Connect (Debezium) | connector or task `FAILED` | Strimzi `KafkaConnector` status; metric names: confirm | critical |
| Flink | job not `RUNNING` / JobManager not serving (`FlinkNoRunningJobs`); JobManager restarting repeatedly (`FlinkJobManagerRestarting`); data freshness: no completed checkpoint, hence no Iceberg commit, for 10m (`FlinkCheckpointsStalled`) or repeated checkpoint failures (`FlinkCheckpointsFailing`, D-ALERT-29) | Prometheus reporter on port 9249 [S6] via static `Service/flink-cluster-metrics` (`flink_jobmanager_numRunningJobs`, `flink_jobmanager_Status_JVM_CPU_Time`, per-job `flink_jobmanager_job_numberOf{Completed,Failed}Checkpoints`) plus `kubelet-resource` `container_start_time_seconds` (`D-ALERT-21`, [runbook](runbooks/flink-ha-broken-checkpoint.md)) | critical (`FlinkNoRunningJobs`, `FlinkCheckpointsStalled`, 5m) / warning (`FlinkJobManagerRestarting`, `FlinkCheckpointsFailing`, 5m) |
| Trino | coordinator unavailable; queued/failed query ratio (saturation) | Trino JMX/metrics: **not verified**, confirm | warning |
| Object storage | volume capacity (PVCs are 5Gi), S3 endpoint availability | kubelet volume stats via kube-prometheus-stack (confirm), blackbox probe | critical at high fill |
| Identity | Keycloak/OpenLDAP down, login probe failing | blackbox/synthetic probe (reuse tests 06/07/10 logic) | critical |
| Certificates | not Ready (`CertificateNotReady`), renewal overdue (`CertificateRenewalOverdue`), expiry under 7 days (`CertificateExpiringSoon`, D-ALERT-35); CNPG and Kafka CA certificates (D-ALERT-39, [certificate lifecycle](certificate-lifecycle.md) 3.5) | cert-manager controller on port 9402 [S7]: `certmanager_certificate_ready_status`, `certmanager_certificate_renewal_timestamp_seconds`, `certmanager_certificate_not_after_timestamp_seconds` (measured live 2026-12-08; [certificate lifecycle 3.1](certificate-lifecycle.md#31-certificate-alerts-d-alert-35-2026-12-08)) | warning (not Ready 15m, overdue 1h) / critical (under 7 days) |
| Platform | pod restart rate, node memory/disk pressure, PDB at 0 allowed disruptions | kube-state-metrics / node-exporter of the stack (confirm) | warning |

### 4.3 Severity and response targets (options, **Owner decision**)

Offer three classes. **No official recommendation** exists for numeric targets; the owner picks them.

| Class | Meaning | Option for response target | Notification |
|---|---|---|---|
| P1 critical | data loss risk or full outage of a layer (CNPG down, backups stale, Kafka below ISR, Flink jobs stopped) | acknowledge within hours of business hours vs 24x7: **Owner decision** | page |
| P2 warning | degraded or at risk, no immediate loss | next business day | ticket/chat |
| P3 info | trend/hygiene (cert renewal window, restarts) | weekly review | report only |

### 4.4 Ownership and escalation

The repository names no on-call owner. Proposed: a table in the runbook index with role (platform operator, data engineer, identity owner), primary/backup contact fields and an escalation step to the repository owner. Concrete names are an **Owner decision**.

### 4.5 Runbooks

Directory `docs/runbooks/` (+ `-ko`), one page per issue-listed failure, each with: symptom and alert, first three read-only checks, safe mitigations, escalate-when, post-incident log entry (in `mistakes-log.md`). Pages: Kafka lag; connector failure; Flink job failure (include the hook-resubmit path and the JobManager-restart job loss, see [upgrade procedures](upgrade-rollback-procedures.md) G1/G2); Trino saturation; CNPG failure and failed backups; object-storage capacity; Keycloak/LDAP failure; ArgoCD drift. Alert annotations carry the `runbook_url`.

Written so far for the two pages that had none: [CNPG failure](runbooks/cnpg-failure.md) (`postgres-main` and
`manager-db`) and [Trino saturation](runbooks/trino-saturation.md). Neither has been exercised on a live cluster.
The CNPG backup and database alerts (D-ALERT-37) link the CNPG failure page. Follow-up: other alerts that concern
these pages do not (changing `runbook_url`, for example on `WalArchiveBacklog`, is a chart change), and there is still
no Trino alert.

### 4.6 Periodic health report

A read-only script `scripts/ops/health-report.py` writing deterministic JSON plus a short Markdown summary: node and pod health, Application sync/health, CNPG backup freshness, Flink job states, certificate expiry, restart outliers (the measurements L5-L9 are the first set). It reuses the `drift-live --out` pattern. Cadence and retention are an **Owner decision**.

### 4.7 Development-profile noise

Two rule sets selected by profile (see [environment profiles](environment-profiles.md)): production-style enables all P1/P2; the development profile keeps P1 only and routes P2/P3 to the report. Single-replica workloads and PDBs with 0 allowed disruptions are expected there and must not page.

---

## 5. Verification and test ideas (controlled faults, lab only)

### 5.1 Drill of 2026-12-28 (Vagrant, 32 GB profile)

All four nodes were cordoned and one pod per service was deleted, so the replacements stayed `Pending` for 14 minutes. A test
Certificate with a short lifetime and an ArgoCD Application with a path that does not exist were added. Times are from the
injection, 04:54:52 UTC, sampled about every 15 seconds.

| Layer | Fault | Alert that fired | After |
|---|---|---|---|
| Certificates | Certificate already inside the 7-day window | `CertificateExpiringSoon` | 6 min 33 s |
| Flink | JobManager pod deleted | `FlinkNoRunningJobs`, then `ScrapeTargetDown` | 6 min 33 s, 11 min 35 s |
| Identity | Keycloak pod deleted | `ServiceDown` | 10 min 49 s |
| Kafka | one of three brokers deleted | `KafkaBrokerMissing` | 11 min 20 s |
| PostgreSQL | `manager-db` instance deleted | `CNPGDatabaseDown` | 11 min 35 s |
| GitOps | Application with an unknown sync state | `ArgoCDAppOutOfSync` | about 31 min (the rule waits 30 min) |

After the nodes were uncordoned, no alert of the injected pod faults was firing 1 min 46 s later. The samples are the
`ALERTS` series vmalert writes to VictoriaMetrics. Delivery of each alert to the Manager portal was not checked, and the drill does not cover a hung container, a full disk or
the loss of a node.

### 5.2 Original test ideas

| Layer | Fault | Expected detection |
|---|---|---|
| GitOps | scale a Deployment by hand with `selfHeal` temporarily paused (owner-run) | drift report finding or `OutOfSync` alert |
| PostgreSQL | block WAL archiving (e.g. a wrong bucket in a scratch cluster, reproduces the L5 condition) | archiving-failing and backup-stale alerts within one scrape plus the rule window |
| Kafka | stop one broker | under-replicated / broker-down alert (note: with RF=1 the loss is data unavailability, not only a warning) |
| Flink | delete the JobManager pod (reproduces the job loss) | job-not-running alert |
| Identity | scale Keycloak to 0 | login probe alert |
| Certificates | issue a short-lived test certificate | expiry-window alert |

Run each against a rehearsal cluster only. 5.1 used other faults for GitOps, PostgreSQL and Identity; blocked WAL archiving and a
hand-made drift have not been tried as drills.

---

## 6. Owner decisions remaining

| # | Decision | Recommendation (basis) |
|---|---|---|
| D1 | Install the Prometheus Stack from the repo, or remove the claim from README/`VERSIONS.md` | Decided: VictoriaMetrics with vmalert and Alertmanager ([ADR-0011](adr/0011-alerting-vmalert-alertmanager.md)) |
| D2 | Operating hours (24x7 or agreed hours) and response targets | Agreed hours for the learning profile; revisit with an HA profile |
| D3 | Notification channel (chat/email) | Needs owner input; ArgoCD notifications are empty (L4) |
| D4 | Who owns each class and escalation | Fill the ownership table in 4.4 |
| D5 | Report cadence and retention | Weekly report, keep as release artifacts |
| D6 | Fault-test cadence | At each release rehearsal |

---

## 7. Follow-up implementation tasks (ordered, small)

| # | Task | Acceptance test idea |
|---|---|---|
| T1 | Done with another stack (ADR-0011). Original task: deploy the metrics stack (ArgoCD Application) and Alertmanager with a null receiver | `kubectl get prometheusrules` works; targets up |
| T2 | Expose Kafka, Flink and CNPG metrics (PodMonitors) | targets listed for each |
| T3 | Rules: CNPG backup stale (done: D-ALERT-37), ArgoCD not synced (done: D-ALERT-36), certificates (done: D-ALERT-35), pod restarts | rules load; a forced fault fires |
| T4 | `docs/runbooks/` skeleton and annotation links | CI check that each rule has a runbook URL |
| T5 | `scripts/ops/health-report.py` | repeatable output on two runs |
| T6 | Controlled fault drills (done 2026-12-28, section 5.1) | one evidence file per layer |

---

## 2026-11-12 update: emptyDir and ephemeral storage bounds (#403)

Disk emptyDir bounds and container ephemeral-storage requests/limits (including init)
are declared for every standard workload and Job rendered by the two charts. The render
gate enforces positive disk sizeLimit and request ≤ limit across default, full, SSO and
full+SSO, retaining the Connect mount contract. **No Memory emptyDirs are rendered in
this scope**; they are exempt from this disk check. CNPG shm belongs to the separate
operator scope. See the [budget inventory](ephemeral-storage-bounds.md) for all workloads,
limits, consequences, follow-up fields and explicit live confirmation items.

Airflow's supplied 2,009,600KiB home total includes installed packages; the chart explicitly
sets task/DAG-processor log paths and runs its 3.4.0 Docker `/clean-logs` helper with
three-day retention every 15 minutes on both log locations. Bursts/open files can still
evict its single LocalExecutor pod and interrupt tasks. Source inspection and static
render/syntax checks do not prove runtime cleanup, eviction or recovery. **There is still
no automatic storage alert collection/evaluation/notification pipeline.**

### Supplied live evidence (colima, 2026-11-12)

Copied verbatim from the task's `emptydir-usage.txt`, then that scratch file was removed.
These are supplied observations, not live queries from this worker; units are KiB and
missing pods/volumes are not zero. The incident Connect log high-water mark was 10.9GB;
this later snapshot shows the post-mitigation volume sizes.

```text
# live emptyDir usage on colima, captured 2026-11-12 (KiB namespace pod volume)
2009600 orchestration airflow-webserver-665b66499b-8p5jp airflow-home
231080 argocd argocd-repo-server-fb87d8994-5tjp7 var-files
231080 argocd argocd-dex-server-6fb56f4676-lrw77 static-files
78692 analytics superset-7fcddf4b99-ltx8p tmp
64668 metallb-system metallb-frr-k8s-gfs7k metrics
58120 database postgres-main-1 scratch-data
58116 platform-system manager-db-1 scratch-data
56540 metallb-system metallb-frr-k8s-gfs7k frr-status
54280 analytics superset-7fcddf4b99-ltx8p pylibs
40052 storage seaweedfs-0 tmp
21012 argocd argocd-repo-server-fb87d8994-5tjp7 tmp
12984 argocd argocd-application-controller-0 argocd-application-controller-tmp
12036 database postgres-main-1 shm
3304 iam keycloak-6fcc796c58-65252 quarkus-build
3092 analytics trino-coordinator-f988dbb8d-4tvmh tmp
2432 streaming clickstream-gen-645bc7897d-rsgqj pylibs
1464 analytics trino-coordinator-f988dbb8d-4tvmh data-volume
1056 platform-system manager-db-1 shm
656 kube-system cilium-5tfh2 tmp
652 analytics superset-7fcddf4b99-ltx8p superset-home
532 orchestration airflow-webserver-665b66499b-8p5jp airflow-state
228 analytics superset-7fcddf4b99-ltx8p ca-bundle
220 orchestration airflow-webserver-665b66499b-8p5jp ca-bundle
216 iam keycloak-6fcc796c58-65252 keycloak-data
140 metallb-system metallb-frr-k8s-gfs7k frr-tmp
60 platform-system apisix-5456d9d645-98x7v conf-rw
52 iam keycloak-6fcc796c58-65252 tmp
36 argocd argocd-repo-server-fb87d8994-5tjp7 gpg-keyring
28 metallb-system metallb-frr-k8s-gfs7k reloader
28 metallb-system metallb-frr-k8s-gfs7k frr-sockets
24 platform-system manager-web-8d9f84d6d-4f6xx nginx-cache
20 metallb-system metallb-frr-k8s-gfs7k frr-conf
16 metallb-system metallb-frr-k8s-gfs7k frr-lib
12 kube-system metrics-server-6dc596dfb8-tdkfv tmp-dir
12 iam openldap-5f4c775fb7-92vld ldap-run
12 argocd argocd-dex-server-6fb56f4676-lrw77 dexconfig
8 storage seaweedfs-0 identities
8 platform-system manager-web-8d9f84d6d-4f6xx nginx-run
8 platform-system manager-web-8d9f84d6d-4f6xx nginx-conf
8 platform-system apisix-ingress-controller-77484f479c-nlvwm conf-rw
8 platform-system apisix-5456d9d645-98x7v tmp
8 platform-system apisix-5456d9d645-98x7v apisix-logs
8 argocd argocd-server-5b9cfd9b9c-9sgmr plugins-home
8 argocd argocd-application-controller-0 argocd-home
8 analytics trino-coordinator-f988dbb8d-4tvmh truststore-volume
4 streaming flink-kubernetes-operator-6c97f5d8c5-pgt8s flink-artifacts-volume
4 streaming flink-cluster-774ccc5dfc-wj5mv user-artifacts-volume
4 streaming debezium-connect-9665f6dbf-z7lsv tmp
4 streaming debezium-connect-9665f6dbf-z7lsv kafka-logs
4 streaming clickstream-gen-645bc7897d-rsgqj tmp
4 platform-system manager-domain-api-797dc7785-7v6zm tmp
4 platform-system grafana-7488797b78-nw455 tmp
4 platform-system apisix-5456d9d645-98x7v uwsgi-temp
4 platform-system apisix-5456d9d645-98x7v scgi-temp
4 platform-system apisix-5456d9d645-98x7v proxy-temp
4 platform-system apisix-5456d9d645-98x7v fastcgi-temp
4 platform-system apisix-5456d9d645-98x7v client-body-temp
4 orchestration airflow-webserver-665b66499b-8p5jp tmp
4 iam openldap-5f4c775fb7-92vld tmp
4 cnpg-system cnpg-controller-manager-9f5cd66db-5w2xt scratch-data
4 argocd argocd-server-5b9cfd9b9c-9sgmr tmp
4 argocd argocd-repo-server-fb87d8994-5tjp7 plugins
4 argocd argocd-repo-server-fb87d8994-5tjp7 helm-working-dir
4 argocd argocd-applicationset-controller-5b768d786f-p94ms tmp
4 argocd argocd-applicationset-controller-5b768d786f-p94ms gpg-keyring
```

---

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | Prometheus, Alerting practices: https://prometheus.io/docs/practices/alerting/ |
| S2 | Alertmanager configuration: https://prometheus.io/docs/alerting/latest/configuration/ |
| S3 | ArgoCD metrics: https://argo-cd.readthedocs.io/en/stable/operator-manual/metrics/ |
| S4 | CloudNativePG 1.30 monitoring: https://cloudnative-pg.io/docs/1.30/monitoring |
| S5 | Strimzi deploying guide, metrics: https://strimzi.io/docs/operators/latest/deploying#assembly-metrics-config-files-str |
| S6 | Flink 1.20 metric reporters: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/metric_reporters/ |
| S7 | cert-manager Prometheus metrics: https://cert-manager.io/docs/devops-tips/prometheus-metrics/ |

`ContainerRestartingFrequently` also covers opt-in `database/shop-gen`; persistent DB failures exit after seven attempts and invalid configuration exits non-zero; pip outages retry in-process. See [shop traffic](shop-traffic-generator.md).

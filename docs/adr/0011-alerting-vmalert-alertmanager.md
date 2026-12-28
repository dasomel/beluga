# ADR-0011: vmalert and Alertmanager for storage/CDC alerts

English | [한국어](0011-alerting-vmalert-alertmanager-ko.md)

- Status: Accepted (implementation declared; live verification pending)
- Date: 2026-11-13
- Owner: dasomel, issue #408 (owner decision 2026-11-13)
- Change: approved new components and metrics-read RBAC; no other permission expansion

## Context

The [2026-11-12 incident record](../../research/incidents/2026-11-12-cdc-slot-wal-disk-pressure/README.md)
identifies independent Connect root-disk log growth and retained slot WAL on the data
disk. Test 29 is a point-in-time check, not continuous detection. No node-exporter,
kube-state-metrics or Prometheus Operator is deployed. The owner selected vmalert
and Alertmanager over Grafana-managed evaluation. ADR-0010 is occupied; use 0011.

## Decisions

- **D-ALERT-1 — direct kubelet and bounded discovery.** VM's Kubernetes SD discovers
  nodes and CNPG exporter pods. ClusterRole grants only `list/watch nodes` and
  `get nodes/metrics`; namespace Roles grant only `list/watch pods` in database and
  platform-system. TLS + SA token scrape kubelet `:10250` `/metrics`,
  `/metrics/cadvisor`, `/metrics/resource`. The API-proxy alternative requires
  `nodes/proxy`, which authorizes arbitrary kubelet proxy requests, so is absent.
  Node SD keeps its default node InternalIP:10250 address (no address rewrite).
  Owner-provided colima evidence (2026-11-13): `nodes/metrics get` plus nodes
  list/watch suffices; `nodes/proxy` is unnecessary. The kubelet serving certificate
  is issued by `k3s-server-ca`, verifies with the SA `ca.crt`, and has node-name and
  InternalIP `192.168.5.3` SANs. Keep `tls_config.ca_file` and full verification;
  never set `insecure_skip_verify`. Cost: other environments still need CA/SAN
  and authenticated scrape confirmation. Escape: fix routing/serving certs;
  a proxy fallback requires a separate explicit security review, never skip TLS.
  The new SA has no Secret API access. Pod SD filters CNPG cluster label and 9187;
  no monitor CRDs or exporter additions are needed.
- **D-ALERT-2 — pins.** vmalert v1.155.0 matches VM. Use owner-supplied Alertmanager
  v0.34.2, since v0.35.0 was only four days old at the decision. Both are Apache-2.0
  and owner-supplied multi-arch amd64/arm64 digest pins. Cost: newer fixes delayed;
  escape: reviewed VERSIONS.md/image/license update after regression checks.
- **D-ALERT-3 — null receiver.** Group by alertname/namespace, default receiver
  exactly `name: "null"` without integrations. No notification leaves the cluster.
  Cost: no operator paging and no external Watchdog dead-man signal. Escape:
  owner chooses channel, routing and credentials; change `alertmanager.config`
  and `extraEgress` values, design Secret projection if credentials are needed.
- **D-ALERT-4 — state and Grafana.** vmalert queries VM and uses remote write/read
  to retain alert pending state across restarts (within the upstream lookback).
  Those endpoints do not require VM's admin auth-key: retain all existing file://
  management keys in VM only. VM's `-vmalert.proxyURL` proxies rules/alerts to Grafana;
  `manageAlerts: true` with `prometheusType: Prometheus` permits viewing external
  rules, not Grafana rule storage. Built-in Alertmanager datasource uses Prometheus
  implementation, `handleGrafanaManagedAlerts: false`; no plugin/new public host.
  Cost: VM/evaluator single failure domain. Escape: future reviewed HA topology.
- **D-ALERT-5 — Cilium network boundaries.** The namespaced
  `victoria-metrics-entity-egress` CiliumNetworkPolicy selects only
  `app=victoria-metrics` in platform-system. Its two additive egress rules allow
  `kube-apiserver` TCP 6443/443 and `host, remote-node` TCP 10250. Plain `ipBlock`
  does not select these Cilium identities (security baseline REQ-015).
  Owner-provided colima evidence (2026-11-13, k3s+Cilium tunnel mode,
  `policy-cidr-match-mode` unset): VM pod probes of nodeIP:10250 and
  kubernetes.default.svc timed out under CIDR rules, returned HTTP 401 with the
  temporary entity policy, and timed out again after removal. HTTP 401 proves
  reachability, not successful authenticated collection. Both supported environments
  (Vagrant and Kakao) use Cilium; the CRD exists on the tested colima cluster.
  `observability.ciliumEntityEgress` defaults true. Cost: Cilium CRD dependency;
  escape: non-Cilium clusters may set false, but node metrics are not scraped
  without a separately designed replacement network path. No CIDR values remain.
  Pod-level policies constrain all alerting paths; Alertmanager egress defaults
  to DNS only. `manager-db-ingress` adds only VM TCP 9187 (D-ALERT-15); database
  has no NetworkPolicy in either chart, so postgres-main needs no ingress change.
  Existing DB clients and namespace defaults stay as declared.
- **D-ALERT-6 — truthful storage coverage.** Keep cAdvisor host usage/limit
  with `id="/",device=~"/dev/.+",device!="/dev/shm"`; discard tmpfs/overlay series.
  D-ALERT-16 evaluates capacity >1073741824 bytes (1 GiB) per `node, device`,
  covering root and data disks. The measured Colima cloud-init ISO `/dev/vdc`
  is permanently 100% full: worst-of-all-devices causes a permanent false alert.
  Cost: filesystems <=1 GiB or outside `/dev/` are uncovered; the global absence
  alert (same label selector, no size filter) and test 31 are backstops. Test 31
  requires a selected capacity >1 GiB per node and prints devices. Escape:
  node-exporter with mountpoint labels. Alert names remain stable.
  `NodeRootFilesystemMetricAbsent` warns after 15m; there are 28 rule entries total (18 before the D-ALERT-29 Flink freshness pair, 20 before D-ALERT-30, 21 before the D-ALERT-31 kubelet eviction alert, 22 before the D-ALERT-33 backup copy alert, 23 before the D-ALERT-35 certificate alerts, 26 before the D-ALERT-36 ArgoCD alerts)
  across 14 scrape jobs (13 before D-ALERT-33; the `seaweedfs-backup-sync` job exists only while the backup copy is enabled);
  keep kubelet volume stats and node/pod resource CPU/memory (plus
  `container_start_time_seconds` for Flink restart detection, D-ALERT-21)
  for basic dashboard queries. local-path volume available bytes measures the
  backing data filesystem, not a PVC quota. Container fs does not reliably include
  all pod logs/emptyDirs, so omit PodEphemeralStorageHigh. Cost: no per-pod storage
  attribution alert. Escape: add a measured usable metric/denominator first.
- **D-ALERT-7/8 — configuration and persistence.** Rule ConfigMap uses raw file
  content, preserving annotation templates, with rollout checksum. Alertmanager's
  config has its own checksum; a Recreate Deployment uses a 256Mi local-path PVC
  for silences/nflog. Cost: node-local state and brief replacement downtime.
  Escape: reviewed replicated storage/HA; do not silently discard silences via emptyDir.
- **D-ALERT-9 — thresholds.** Root/data free <20% warning for 10m / <12% critical
  for 2m, before approximate 10–15% eviction. Slot WAL >512MiB for 10m warning /
  >900MiB for 2m critical, approaching the 1GiB checkpoint-time cap. Inactive slot
  15m; pg_wal >2GiB 10m; archive ready >20 15m; scrape down 10m; Watchdog 1m.
  Cost: heuristic lead time cannot guarantee intervention before a rapid fill;
  tune from measured growth/evaluation latency. Every rule includes severity,
  duration, summary, description and runbook ([CDC/storage](../runbooks/cdc-slot-wal-retention.md) or [Flink HA](../runbooks/flink-ha-broken-checkpoint.md)).
- **D-ALERT-10/11/12 — evidence.** Existing PyYAML plus stdlib checker validates
  rendered rules, exact metric allowlist, auth/TLS, RBAC, pins and null receiver;
  25 rule/auth/wiring/Flink fixtures plus 32 network fixtures fail closed; the network check
  covers both charts and both ends of each new pod path (D-ALERT-14). This is not a PromQL evaluator. Test 31 uses
  isolated kubeconfig and ephemeral port-forwards, and only reads APIs/status.
  Cost: no offline engine/notification proof; escape: live test plus future engine tests.

- **D-ALERT-13 — endpoint inventory.** The exact runbook annotation is human
  navigation metadata, not pod egress. Exclude only that file-path/URL pattern.
  Cost: a bounded extractor exception; escape: structural endpoint extraction.
  Regression reproduces the original failure and still catches actual URLs in
  the same file or similarly named keys in executable sources. No baseline growth.
- **D-ALERT-21 — Flink JobManager scrape, restart detection and network path (#412).**
  Enable Flink's built-in Prometheus reporter (`metrics.reporter.prom.factory.class: org.apache.flink.metrics.prometheus.PrometheusReporterFactory`,
  port `9249`, already packaged in `/opt/flink/plugins/metrics-prometheus/flink-metrics-prometheus-2.3.1.jar`
  in the Flink 2.3.1 base image; `ENABLE_BUILT_IN_PLUGINS` is for `/opt/flink/opt/` only and is unchanged)
  and expose the JobManager via static `Service/flink-cluster-metrics`
  (`selector: {app: flink-cluster, component: jobmanager}`, target
  `flink-cluster-metrics.streaming.svc.cluster.local:9249`, scrape job `flink`).
  This needs **no new RBAC** (pod SD in `streaming` or `kube-state-metrics` would
  require new RBAC and owner approval). `FlinkNoRunningJobs` (`critical`, `5m`) fires on
  `up{job="flink"} == 0 or absent(flink_jobmanager_numRunningJobs{job="flink"}) or flink_jobmanager_numRunningJobs{job="flink"} < 1`;
  `FlinkJobManagerRestarting` (`warning`, `5m`) fires on
  `changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2 or resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2`
  (retaining `container_start_time_seconds` on `kubelet-resource`), linked to the
  [Flink HA broken checkpoint runbook](../runbooks/flink-ha-broken-checkpoint.md).
  `victoria-metrics-egress` allows TCP `9249` to `streaming`/`app=flink-cluster`, and
  `flink-cluster-ingress` in `streaming` restricts TCP `9249` to `platform-system`/`app=victoria-metrics`
  only while preserving existing REST (`8081`) and pinned internal RPC/blob/data/metric-query (`6121-6125`) peers.
  Cost: TaskManager metrics are not scraped individually; escape: owner-approved `streaming` pod SD RBAC.

- **D-ALERT-32 — opt-in notification receiver, off by default (2026-11-30, #408).**
  D-ALERT-3 stays the shipped behaviour: no destination has been chosen, so the default
  render is unchanged and nothing leaves the cluster. `observability.alertmanager.receiver`
  adds one receiver when `enabled: true`: `type: webhook` (`url_file`) or `type: slack`
  (Slack-compatible incoming webhook, `api_url_file`). The URL is read only from a file
  projected from an operator-created Secret in `platform-system` (`secretName`/`secretKey`,
  mounted read-only at `/etc/alertmanager-receiver/url`); it is never a chart value and
  never in the ConfigMap. Routing: `Watchdog` stays on the default receiver, `severity="critical"`
  goes to the receiver with `group_wait: 10s` and `repeat_interval: 1h`, `severity="warning"`
  goes to it with the root timings (30s / 5m / 4h); anything else stays on the default receiver.
  Fail-closed: the render fails when the receiver is enabled without a Secret reference, without
  an explicit `extraEgress` rule (the pod's egress is DNS-only otherwise), with an `extraEgress`
  rule that lacks `to` or `ports` (an empty rule allows all egress), with an unknown type, a
  non-boolean `sendResolved`, a malformed duration, or a name that collides with an existing receiver.
  The render cannot see the Secret: the volume is required and the Deployment is `Recreate`, so
  enabling before the Secret and key exist stops the running Alertmanager and leaves the new pod in
  `ContainerCreating` (`FailedMount`), with the UI and silences unavailable until the Secret is
  created. Create the Secret first. The chart renders no Secret and opens
  no egress by itself. Alertmanager re-reads the file per notification, so rotating the URL needs
  no restart; enabling or changing the routing rolls the pod through `checksum/config`.
  Cost: the operator supplies the Secret and the egress rule together, and the offline network
  contract (D-ALERT-14) still rejects an `ipBlock` rule on TCP 443, so a SaaS webhook over 443
  needs a reviewed contract change (or an in-cluster relay) first; email, PagerDuty and per-team
  routing are not modelled. Escape: `enabled: false` (byte-identical to the null-receiver render),
  or a hand-written `alertmanager.config` for shapes this block does not cover.
  Evidence: `tests/test_alertmanager_receiver.py` and `check-alerting-pipeline.py` are render
  checks only; no notification has been delivered live.

- **D-ALERT-33 — off-node backup copy freshness (2026-12-02, #5).** The D-DR-2 copy is fed by
  `weed filer.sync` followers (one container per followed bucket, D-BCP-4) that retry forever without
  restarting, so D-ALERT-23 never sees a stall. Each container serves `SeaweedFS_filerSync_sync_offset`
  on `metricsPort` + i; a static job `seaweedfs-backup-sync` scrapes one target per container through
  `storage/seaweedfs-backup-sync-metrics`, labelled `backup_path`, keeping only that gauge.
  `BackupCopySyncStalled` (`warning`, `10m`) fires per path on
  `(time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"}) / 1e9 > 900) or on(backup_path) (up{job="seaweedfs-backup-sync"} == 1 unless on(backup_path) SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"})`,
  linked to [HA/DR objectives](../ha-dr-objectives.md) 2.5. `victoria-metrics-egress` allows each metrics
  port to `storage`/`app=seaweedfs-backup-sync`, and `seaweedfs-backup-sync-metrics-ingress` admits only
  `platform-system`/`app=victoria-metrics`. `observability.seaweedfsBackupSync` (enabled, port, paths) must
  match `seaweedfs.backupCopy` in beluga-data; the checker compares it with the rendered follower.
  Cost: a full replay after the copy is rebuilt can fire it once, and a single event whose write fails
  is skipped after a 6 s retry while the heartbeat keeps the gauge current, so such drops (for example
  copy volume slot exhaustion) are caught only by `tests/35` and the follower logs. Escape: both toggles
  false on a single-node lab; tune the threshold from live lag samples. Evidence: metric semantics from
  the 4.41 source and two scratch servers; render checks; firing not verified live.

- **D-ALERT-34 — internal portal receiver: Beluga Manager (2026-12-03).** Owner decision: for now the
  notification destination is the internal portal, not an external channel. `observability.alertmanager.portal`
  adds a webhook receiver `manager-portal` (`send_resolved: true`, `max_alerts: 100`) that posts Alertmanager
  webhook v4 to `POST /api/v1/alerts/alertmanager` on `manager-domain-api` (D-MALERT-1..4 in the
  [API reference](../../manager/docs/api-reference.md#alerts)). URL and bearer token are files of the
  bootstrap-created Secret `alertmanager-portal-receiver` (`url`, `token`; `url_file` and
  `http_config.authorization.credentials_file`), never chart values or ConfigMap text;
  `01-argocd-bootstrap.sh --alert-receiver-secrets-only` creates it idempotently without printing it, and the
  full bootstrap calls the same function. The URL is the Service FQDN
  `manager-domain-api.platform-system.svc.cluster.local:8787`; the Manager mounts only the `token` key.
  Both mounts are `optional` (Alertmanager v0.34.2 starts and reports ready with the files missing; delivery
  then fails and is counted), so a missing Secret degrades delivery instead of blocking the `Recreate` rollout
  D-ALERT-32 warns about. Routing: `Watchdog` goes only to the portal as a heartbeat (10s / 5m / 10m), stored
  by the Manager as a heartbeat rather than an alert and shown stale after 30 minutes without a firing delivery;
  every other alert goes to the portal with `continue: true`, so D-ALERT-32 receiver routes still match after it.
  Network: `alertmanager-egress` gains TCP 8787 to `app=manager-domain-api` only, and
  `manager-alert-intake-ingress` admits TCP 8787 to the Manager from `app=alertmanager` only (plain
  NetworkPolicy; other Manager ingress policies are unchanged). The intake is not routed through the gateway: it
  answers 404 when `X-Forwarded-For`, `Forwarded` or `X-Real-IP` is present, which APISIX always sets.
  Shipped `enabled: false`: the pinned Manager image predates the intake, so the follow-up PR that pins the
  Manager images built from this change flips it to `true` (two-step pattern of D-MQH-3 / D-MCAT-7). Render
  fails on a malformed or colliding `name` or an empty `secretName`.
  Cost: a bearer token over in-cluster plain HTTP (no mesh TLS in Beluga); the token is the only intake
  authentication besides the NetworkPolicy. Delivery counters in Alertmanager v0.34.2 carry no receiver label,
  so test 31 attributes webhook successes to the portal only while it is the only webhook receiver.
  Escape: `portal.enabled: false` (byte-identical to the previous render). Evidence: render checks
  (`tests/test_alertmanager_portal_receiver.py`, `check-alerting-pipeline.py` `portal` / `portal-kakao`),
  `amtool check-config` and a local delivery run with the pinned Alertmanager against the real Manager app and
  Postgres; not yet delivered on a live cluster.

- **D-ALERT-35 — certificate alerts (2026-12-08, #47).** The `cert-manager` job was scraped but unused. A fourth rule
  file `certificates.yml` (group `certificates`) adds `CertificateNotReady`
  (`certmanager_certificate_ready_status{job="cert-manager",condition="True"} != 1`, `15m`, warning),
  `CertificateRenewalOverdue` (`time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 3600`,
  `5m`, warning) and `CertificateExpiringSoon`
  (`(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 604800`, `5m`, critical), linked
  to [certificate lifecycle](../certificate-lifecycle.md) 3.1. Metric names and labels were measured read-only on the
  live cert-manager v1.21.1 controller; the two timestamp gauges exist with value 0 for a never-issued Certificate,
  so both rules keep only samples `> 0` and leave that case to `CertificateNotReady`. An inhibit rule suppresses
  `CertificateRenewalOverdue` while `CertificateExpiringSoon` fires for the same `namespace`/`name`. The 1h grace covers cert-manager's first 1h retry of a failed issuance; the
  7d floor is below every renewBefore in use (shortest 360h, barman plugin), so it is a backstop after renewal has
  failed for days. Both are interim values for that document's owner decision D4. Cost: a certificate with
  `renewBefore` or `duration` under 7d would always fire; a stopped controller removes the series (left to
  `ScrapeTargetDown` and test 31). Escape: tune the values in the rule file and the checker together. Evidence:
  `check-alerting-pipeline.py`, `tests/test_alerting_pipeline_contract.py`, `vmalert -dryRun`, read-only live queries of
  the expressions (no series); loaded only after the `beluga-platform` sync, firing not verified.
- **D-ALERT-36 — ArgoCD Application alerts (2026-12-21, #14).** `argocd_app_info` (job `argocd-application-controller`)
  was scraped but unused. `pipeline.yml` adds `ArgoCDAppOutOfSync`
  (`max by (namespace, name, project) (argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}) == 1`,
  `30m`, warning) and `ArgoCDAppUnhealthy` (same aggregation over `health_status=~"Degraded|Missing|Unknown"`, `15m`,
  warning), linked to the GitOps-state runbook section `#symptoms-and-alerts`. No Application name is matched. The
  aggregation keeps the `for` timer across changes of `operation`, `autosync_enabled` and the other status label, which
  ArgoCD v3.5.0 puts into the series identity. Degraded stays warning: Application health aggregates a whole chart and
  the component alerts carry the critical pages. Cost: an authorised break-glass pause over 30m fires; a down controller
  removes the series (left to `ScrapeTargetDown`). Escape: a critical tier after measured episodes. Evidence and the
  live replay: [coverage](../monitoring-alerting-coverage.md#argocd-application-alerts-2026-12-21-14); loaded only after
  the `beluga-platform` sync, firing not verified.
- **D-ALERT-39 — CNPG and Strimzi certificate alerts (2026-12-28, #47).** cert-manager metrics do not show the certificates
  these operators issue. An hourly CronJob with `get` on the two CNPG Clusters pushes their expiries to VictoriaMetrics, and a
  static scrape target reads the Strimzi operator's CA expiry gauge. Four warnings: under 5 days (CNPG) or 14 days (Kafka CAs), and
  a missing reading for each. Cost: one short pod an hour, two Roles, and a failed run marks `beluga-platform` Degraded. Escape:
  remove `cnpg-cert-expiry.yaml`, the scrape job and the rules. Details: [certificate lifecycle](../certificate-lifecycle.md) 3.5.
  Static evidence only until the sync.

## Node safeguards follow-up (#45 / #408)

D-ALERT-22 adds working-set headroom warning <15%/5m and critical <10%/2m,
using capacity retained through every cAdvisor filter. D-ALERT-23 counts >=3 start-time
changes/30m per allowlisted chart Deployment/StatefulSet Pod/container, warning /5m;
Jobs are excluded and custom/operator coverage is bounded. D-ALERT-24/25 use the
trusted operator host and API HTTP Date/Ready heartbeat in test 32, default 120s,
fail closed. No fake in-cluster clock-reference rule, component or RBAC is added.
Costs, escape hatches, verified upstream metric names, inferred deployment support
and live confirmation requirements are recorded in the
[coverage and operator response](../monitoring-alerting-coverage.md#node-memory-restarts-and-clock-checks-2026-11-16-45--408).
28 rules total since D-ALERT-36 ([ArgoCD Application alerts](../monitoring-alerting-coverage.md#argocd-application-alerts-2026-12-21-14), [certificate alerts](../monitoring-alerting-coverage.md#certificate-alerts-2026-12-08-47), [backup copy freshness](../monitoring-alerting-coverage.md#backup-copy-freshness-alert-2026-12-02-5), [pod eviction](../monitoring-alerting-coverage.md#pod-eviction-alert-2026-11-30-408), [data freshness](../monitoring-alerting-coverage.md#data-freshness-flink-checkpoint-alerts-2026-11-28)); static checks do not establish live evaluation or external notification.

## Verification and remaining decisions

Offline: `python3 scripts/ci/check-alerting-pipeline.py`, individual CI gates and
Helm default/SSO/full/Kakao renders, plus non-Cilium opt-out. This worker accessed
no live cluster; the colima observations above are supplied by the orchestrator.
To confirm live: test 31 after deployment and >1m warmup; confirm chart-managed
Cilium rules, authenticated kubelet TLS scrapes on all nodes and both CNPG clusters; verify Grafana SSO rule
and Alertmanager views. Under separately authorized restart testing, observe
pending-state restoration and persistence of silences/nflog. Since D-ALERT-34 the
destination is the internal portal; after the Manager pin PR enables it, confirm the portal block of test 31
(routing, webhook delivery counters, Manager intake) and the console Alerts view. An external channel
(its Secret and egress rule; the mechanism is D-ALERT-32), owner response targets, HA and per-pod storage
remain open.

Rollback: revert chart/values/rules and corresponding inventory together via GitOps.
Removing PVC declaration does not authorize deleting stored silences. No hooks added.

## Upstream references read for this decision

- [Kubelet authentication/authorization](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-authn-authz/): metrics vs proxy subresources.
- [VM Kubernetes SD](https://docs.victoriametrics.com/victoriametrics/sd_configs/#kubernetes_sd_configs): single-node supports node/pod roles and node address/port discovery.
- [vmalert](https://docs.victoriametrics.com/victoriametrics/vmalert/): remote read/write and rules/alerts APIs.
- [VM vmalert proxy](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/#vmalert): Grafana rule proxy.
- [Grafana Prometheus config](https://grafana.com/docs/grafana/latest/datasources/prometheus/configure/): manageAlerts/Prometheus view-only rules.
- [Grafana Alertmanager config](https://grafana.com/docs/grafana/latest/datasources/alertmanager/): built-in datasource and silences.
- [CNPG default monitoring](https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/main/config/manager/default-monitoring.yaml): slot_name label. Metric existence is the owner's 2026-11-13 live evidence, not inferred from upstream defaults.

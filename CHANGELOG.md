# Changelog

English | [한국어](CHANGELOG-ko.md)

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
starting with 0.1.0. Pre-1.0, `main` is the only supported line. Versions describe the
platform definition (IaC), not any single component — see [RELEASING.md](RELEASING.md).

## [Unreleased]

### Fixed

- D-DNS-HA-1 / D-CP-SOFT-1 (#548): Vagrant k3s bootstrap and the manual Vagrant/Colima `scripts/cluster/apply-coredns-ha.sh` set CoreDNS to `COREDNS_REPLICAS` (default 2) and optionally add a control-plane `PreferNoSchedule` taint (`CONTROL_PLANE_PREFER_NO_SCHEDULE`, default true). k3s v1.36.6+k3s1's applied addon manifest omits `spec.replicas`, so addon reconciliation preserves the scaled count. The soft taint lowers scheduler preference but does not block required placement, DaemonSets or local-path PV pods. The host procedure auto-runs only when the parsed kubeconfig server host equals `MASTER_IP`; other providers require `COREDNS_HA_ENABLE=1`. Kakao never sets the opt-in. Colima uses it from the runbook, including with a direct-VM-IP kubeconfig. Node bootstrap still identifies Kakao with `BELUGA_SRC=/opt/beluga`. Added live `tests/37` and offline fake-kubectl coverage. The replica count is capped at the number of Ready schedulable nodes (single-node Colima gets 1). Live on the Vagrant cluster (2026-12-03): the script scaled CoreDNS to 2 (worker-1 and master-1) and tainted master-1; a second run was idempotent; `tests/36`, `tests/37` and `tests/01` passed. The procedure order was then changed to taint before scaling; the revised script was re-run live (context `default`, server `192.168.77.10`, not treated as Kakao), `tests/37` passed, and `COREDNS_REPLICAS=0` was rejected with exit 2. Persistence across a k3s restart is inferred from the applied manifest, not observed. Colima has a manual procedure only; it has no automated bootstrap. This update fixes provider gating, offline coverage and runbook parity. The requested `python3 tests/test_cluster_dns_ha.py` and `bash -n` passed; live behavior for this update was not verified.

### Security

- D-UPS-10 (#103): all 18 chart image repositories that were tag-only are now pinned with tag@sha256 OCI index digests. The 18 digests were resolved twice over HTTPS on 2026-12-03 and include linux/amd64 and linux/arm64; etcd returned HTTP 200 after following the registry.k8s.io redirect, with digest `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39`. A read-only live comparison found matching pinned index digests for the other 17 newly pinned repositories. The sole exception, moving tag `python:3.12-slim`, is running older digest `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`; its current pin is `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`, so a rollout will pull a newer 3.12 patch image. On sync, `postgres-main` and `manager-db` each have one instance, so their image changes cause brief database restarts affecting Keycloak, OpenFGA, Lakekeeper, Airflow, Superset, OpenMetadata, and Manager. The FlinkDeployment init container image change triggers operator reconciliation and a JobManager restart. Strimzi Kafka brokers do not restart because the Kafka CR declares no image. All 18 changed Jobs are Sync hooks with `BeforeHookCreation`. No rollout was performed or verified.

### Added

- Helm chart archive locks (D-UPS-9, #103): Cilium 1.20.0, MetalLB 0.16.1 and Flink Kubernetes Operator 1.15.0 are fetched with `fetch_verified` using exact URLs and locally recomputed SHA-256 values, then installed from local `.tgz` files. The artifact gate parses shell tokens across logical lines and rejects repository adds, chart pulls/fetches, `--repo`, HTTP(S)/OCI and `repo/chart` references; only versioned verified archives and explicit relative or `${BELUGA_ROOT}` local chart paths pass. In addition, every non-comment shell line that mentions the Helm binary (also after removing whitespace, quotes and backslashes) must equal a reviewed entry in `HELM_LINES`, and stale entries fail, so a new or changed Helm line cannot merge unreviewed; deliberately hidden indirection stays with the independent review gate. The pin gate also classifies HTTP(S) chart URLs as remote. The Flink install no longer suppresses failure with `|| true`; `upgrade --install` remains safe to retry with the pinned archive. Archive hashes matched the chart index digests; Apache also publishes `.sha512` and `.asc` for Flink. `bash -n`, shellcheck (if available), the artifact gate and its self-tests, and `helm template` are the static verification; no cluster install was performed.

- Alert intake follow-ups (D-MALERT-1..4): oversized label/annotation maps and values now truncate deterministically per alert and set `annotations.beluga_truncated`, preserving the rest of a valid batch and the fingerprint/`startsAt` key. `tests/31-alerting-pipeline.sh` also checks the database Watchdog heartbeat age (30-minute maximum, the Manager's own stale bound; Watchdog is re-sent about every 15 minutes) when the portal is enabled. The alert and heartbeat reads remain available to any signed-in user, matching events; no role changed. `make verify`, the AlertStore Postgres integration test, and `bash -n tests/31-alerting-pipeline.sh` passed. `npm test` passed 1,457 tests; its one failure is the known Node 26 locale expectation in `web/src/i18n/format.test.ts`. Live: `tests/31` passes on the Vagrant lab with the new check.

- Alertmanager now has an internal portal receiver: Beluga Manager (D-ALERT-34, D-MALERT-1..4; owner decision 2026-12-03). The Manager accepts Alertmanager webhook v4 at `POST /api/v1/alerts/alertmanager` with its own bearer token (bootstrap Secret `alertmanager-portal-receiver`, read per request, no gateway path: proxied requests get 404), a 1 MiB limit and schema validation, and stores alerts idempotently by fingerprint and start time in manager-db (migration `0002_alerts.sql`, 30-day prune). `Watchdog` is kept as a heartbeat. Signed-in users read them through `GET /api/v1/alerts` and `/api/v1/alerts/heartbeat` and the new console **Alerts** view (Korean and English); no role is widened. The chart adds receiver `manager-portal` (Watchdog only to the portal every 10m, everything else to the portal with `continue: true` so the D-ALERT-32 receiver keeps working), Alertmanager egress to `manager-domain-api:8787` only and the ingress policy `manager-alert-intake-ingress`. `observability.alertmanager.portal.enabled` ships `false`: the pinned Manager image has no intake yet, so the follow-up Manager image pin turns it on, after `01-argocd-bootstrap.sh --alert-receiver-secrets-only` (new flag; the full bootstrap also creates the Secret). On this sync only the `manager-db-migrate` hook Job reruns (two new tables); no pod restarts. `tests/31` checks routing, webhook delivery counters and the Manager intake once enabled. Runbook: `docs/runbooks/alertmanager-portal-receiver.md`. Verified by unit, Postgres integration and render tests and a local delivery run with the pinned Alertmanager; not delivered live yet.
- Off-node backup copy follow-ups (D-ALERT-33, #5). A stalled `filer.sync` follower retries forever without restarting, so nothing noticed it: each follower container (one per followed bucket, including the manager-db extra path) now exposes `SeaweedFS_filerSync_sync_offset` on its own port (`-metricsPort` 9327 + i), VictoriaMetrics scrapes one target per container labelled `backup_path` (job `seaweedfs-backup-sync`, `observability.seaweedfsBackupSync.paths` must list the same paths, toggle `observability.seaweedfsBackupSync.enabled`, which must match `seaweedfs.backupCopy.enabled`), and `BackupCopySyncStalled` (warning) fires per path on more than 15 min lag for 10m or when no offset is reported; 23 rules, 14 scrape jobs. Firing is not verified live. `tests/35` now fails on an empty download (pipefail, empty-input MD5) and when no `postgres-main` pod is found, and compares, per bucket and server, the oldest base backup present on both sides with one retry, so an in-flight retention delete is not a false failure. The restore-from-copy procedure now says to delete the dead node's `local-path` PVC first and to stop the follower before touching a partly alive primary (deletes propagate). The VictoriaMetrics pod restarts on sync (scrape config checksum). Docs: the Kakao README lists the #530 pre-sync steps for clusters that auto-sync `HEAD`, and the Barman plugin runbook says re-enabling manager-db backups needs a new destination or a cleared prefix.
- Off-node copy of the PostgreSQL backups (D-DR-2, #5 D4, owner decision 2026-12-01). The backups lived in the SeaweedFS instance on the same node as `postgres-main`, so one node or disk loss took the database and every recovery point. `beluga-data` now runs a second small SeaweedFS (`storage/seaweedfs-backup-copy`, filer only, no S3 gateway, 5Gi) that must be on another node than the primary SeaweedFS and every `postgres-main` pod and off the control plane, and one follower (`seaweedfs-backup-sync`) running `weed filer.sync -isActivePassive` for `/buckets/beluga-postgres-backups` only. It uses the already pinned SeaweedFS image and no S3 credential; NetworkPolicies open only the two filers' HTTP/gRPC ports to the follower. Deletes follow the primary, so this is a second failure domain inside the cluster, not deletion protection or an off-cluster backup. `tests/35-postgres-backup-copy-verify.sh` (live, read-only) checks placement, that every settled object matches by size and MD5 and that a base-backup file streams identically from both; `tests/test_seaweedfs_backup_copy.py` checks the render. Toggle `seaweedfs.backupCopy.enabled` (single-node labs set `false`). The D-FSYNC-4 init containers moved to a shared template; the primary's render is unchanged. Not live until synced; a restore from the copy is documented but not exercised (T10, `docs/ha-dr-objectives.md` 2.5).
- CloudNativePG Barman Cloud Plugin v0.16.0 and `manager-db` backups (D-BCP-1, D-BCP-2, #5; owner approved 2026-12-01). The bootstrap installs the plugin into `cnpg-system` after the CNPG rollout, from a SHA-256-locked upstream manifest with both images pinned by digest (`scripts/gitops/barman-cloud-plugin/`); existing clusters run `scripts/gitops/install-barman-cloud-plugin.sh` and `01-argocd-bootstrap.sh --manager-db-secrets-only` before the sync. `manager-db` gets an `ObjectStore`, the plugin as WAL archiver and a daily 02:30 `ScheduledBackup` (30-day retention) into a new bucket `beluga-manager-db-backups` with its own SeaweedFS identity limited to that bucket; its pods may reach the SeaweedFS S3 port only. The off-node backup copy (D-DR-2) now also follows `beluga-manager-db-backups` through a second `weed filer.sync` container in the follower pod (`seaweedfs.backupCopy.extraPaths`, D-BCP-4), and `tests/35` compares every followed bucket. The sync restarts the primary SeaweedFS pod, the follower pod and the `manager-db` pod once. `postgres-main` stays on the deprecated in-tree Barman Cloud until a separate change; the procedure (same destination and server name, one atomic change, drill switched to plugin recovery) is in `docs/runbooks/cnpg-barman-cloud-plugin.md` (D-BCP-3). Not yet live: verified by render tests and a server-side dry run only.
- PII classification is now cross-checked between the registry and the enforcement policy (D-PII-1, #8). `scripts/ci/check-data-standards.py` fails `make validate` when a `policies/resources.yaml` resource's classification or `sensitiveColumns` differs from `policies/data-standards.yaml`, when a `pii` resource has no registry entry, or when a Flink SQL file creates a durable `lakekeeper.*` table outside the registry's schema sources. The existing drift is fixed: `lake.customers` and `public.customers` now list `city`, `email` and `name` as sensitive (only `email` before); the generated `trino.rego` and `db-roles.sql` are unchanged. `tests/test_trino_opa_policy.py` (D-PII-2) evaluates the deployed `trino.rego` and the compiler's masked golden output with the chart's OPA image: analysts stay denied on `lake.customers`, undeclared tables are denied to every group, and a compiled column mask and row filter apply to analysts but not to `allowUnmasked` engineers. No access was widened.
- PostgreSQL restore drill (D-DR-1, #5): `tests/34-postgres-restore-verify.sh` recovers a throwaway CNPG Cluster in namespace `beluga-restore-drill` from the `postgres-main` object-store backups, checks that every table of every database is present, that the restore reaches the source's archived WAL and that `shop.customers` matches as of the recovered point, records the restore time and the archive age, and always deletes what it created. It is opt-in (`RESTORE_DRILL=1`) and needs a worker node. The chart adds one narrow SeaweedFS ingress allowance for it (`seaweedfs-restore-drill-ingress`, S3 port, toggle `cnpg.restoreDrill.enabled`). Live on 2026-12-01: 4 of 4 runs passed, restored in 41–51 s; the last archived WAL was 144 s old (WAL is archived at least every 5 min). `docs/ha-dr-objectives.md` records the current backup posture and the measured learning-profile baseline (RPO <= 15 min, RTO <= 20 min), and two findings: `manager-db` has no backups, and the backups share one SeaweedFS instance and node with the primary.
- Alertmanager notification receiver, off by default (D-ALERT-32, #408). `observability.alertmanager.receiver` adds a webhook or Slack-compatible receiver whose URL is read only from an operator-created Secret file; `critical` and `warning` alerts route to it and `Watchdog` stays on the null receiver. Enabling it without a Secret reference or an explicit `extraEgress` rule fails the render. The default render is unchanged, so no notification leaves the cluster until an owner picks a destination; delivery has not been measured live.
- `scripts/ops/seaweedfs-fsync-crash-test.sh`: a scratch crash test (throwaway SeaweedFS on a device-mapper `flakey` device) for whether the per-path fsync rule keeps acknowledged PUTs across a page-cache loss, with a no-rule control cycle (#412). Measured on 2026-11-30 (worker-3, SeaweedFS 4.41): the merged rule lost all 20 acknowledged objects in 16 of 16 runs, the same as the control, so the rule as merged does not make S3 PUTs durable on 4.41 (the S3 gateway never asks the volume server to fsync; 0 fsync calls traced); `chattr +S` on the data directory kept everything in 14 of 17 cycles and is not applied. Results and limits are in the runbook.
- `KubeletPodEvictions` alert (D-ALERT-31, #408): a warning when kubelet evicts a pod, per node and eviction signal, covering pods that exceed their ephemeral-storage or emptyDir bound and node-pressure evictions. There was no alert for either; kubelet exposes no per-pod ephemeral usage metric. The kubelet scrape keeps one more counter (`kubelet_evictions`); 22 rules total. Firing is not verified live (no eviction was triggered).
- Manager Pipelines & topology: Flink sink Iceberg tables now show freshness instead of a fixed "unknown" (D-MCAT-8, ADR-0010). domain-api reads only the current snapshot time and operation (`LoadTable ?snapshots=refs`) with the existing catalog reader and marks the stage healthy, stale, unavailable (missing) or unknown (compaction, unreadable catalog); pipeline stages carry an optional `entity` so the topology node finds its own stage. Enabled by `BELUGA_FLINK_SINK_WAREHOUSES=lakekeeper=lake` in the chart; takes effect with the next Manager image pin.
- Manager Query Workspace: the primary action now opens the table's read-only starter SQL in Superset SQL Lab (`sqlEditorUrl`, D-MSQL-1; prefilled, never auto-run), because the Trino web UI only shows status and cannot run SQL. The Trino link stays as a secondary status link. Superset `engineers`/`analysts` get the built-in `sql_lab` role (D-SSQL-1), and analysts also `beluga_trino_sql`, which the import Job keeps at exactly `database_access` on "Beluga Trino" (D-SSQL-2; sql_lab alone grants no database). SQL Lab runs on the shared `trino-svc` connection under the analyst Trino policy, so this adds a query UI, not data access. The button is shown to every Manager user; only users with these Superset roles can run the SQL.
- Alert `FlinkJobMissing` (critical, D-ALERT-30): fires when one expected Flink SQL job (`beluga_cdc_orders`, `beluga_cdc_customers`, `beluga_events_sessionization`) is no longer reported for 10m while other jobs keep running, a case the job-count and per-series checkpoint alerts could not see.
- Data-freshness alerts `FlinkCheckpointsStalled` (critical: a reported Flink job completed no checkpoint, so no Iceberg commit, for 10m) and `FlinkCheckpointsFailing` (warning: 3+ failed checkpoints in 15m). A job can stay `RUNNING` while its lakehouse table silently stops updating; no alert covered that before.
- Manager Architecture view: a "Current composition" perspective that lays out the platform by layer with declared (dashed, non-animated) data/query/auth/control flows and only the status Manager actually observes. Each component's status is labelled by its source: registered service, Kubernetes workloads, not reported (absent from a namespace read completely), or not observed (#463–#465). Shipped with the Manager image pin `sha-628f0e142ba254d16efbc8ba495cc7605b2e45f5`.
- SSO login `admin` (same password and `admins` group as `beluga-admin`, like narwhal; the PostgreSQL LDAP login and DB roles remain `beluga-admin` only), with the Superset local admin renamed `superset-admin` so the two never share a row, and `admin` listed as an OpenMetadata admin principal (#455).
- Manager query history through a dedicated Keycloak service identity (`manager-query-history`, aud `trino`, own queries only by design; ADR-0012, #453), enabled with the Manager image pin `sha-d4ea6bf796b01787eb7bcf01d17a02723745c875` that also ships the query-workspace table listing fix (#460).
- Opt-in (default-off) bounded shop CDC traffic with a dedicated CNPG login, scoped Cilium policies and offline tests; [configuration and live checks](docs/shop-traffic-generator.md). Live propagation remains unverified.

- Add opt-in CDC lifecycle test 33 with offline protocol fixtures. Tests 04/05 remain pod checks; real query/DAG-load checks await a live-verified follow-up. Live paths have not been executed.
- [VM vCPU-stall incident and evidence](research/incidents/2026-11-16-vm-vcpu-stall/README.md): **measured** two lab stall episodes and supplied recovery checks; host memory pressure attribution is **inferred**, kernel/VZ cause **unknown**. Includes host-memory and boot-ID gotchas; memory budget and kernel choice remain owner decisions.
- Node memory warning/critical tiers, bounded non-Job container restart detection and operator-host API Date/heartbeat clock sanity test 32 (#45, #408; D-ALERT-22–25). Offline contracts and EN/KO response/coverage docs updated; live confirmation pending.
- [VM clock-jump incident and evidence](research/incidents/2026-11-16-vm-clock-jump/README.md), VM-local clock guard and dnsmasq installation record, and Colima recovery gotchas. The owner approved retaining unattended reboot and applying VM-local HWE 7.0.0-43 on 2026-11-16. Records distinguish measured 00:42 root fsck failure → emergency shell from inferred SSH/other-boot causality, and include offline disk repair and post-kernel verification. Broker writes were ~3.4 MB/s each versus stdout ~0.15 MB/s; the remaining destination was unmeasured. Clock correction reduced writes to ~9 KB/s (raw/17,28). Recurrence prevention on 7.0 and the real-jump reboot path remain unproven.
- Flink JobManager alerting and broken-checkpoint recovery runbook (#412, `D-ALERT-21`):
  enable Flink's built-in Prometheus reporter on `:9249` via static
  `Service/flink-cluster-metrics` (`flink-cluster-metrics.streaming.svc.cluster.local:9249`)
  with no new RBAC, bidirectional `NetworkPolicy` allowances (`victoria-metrics-egress`
  and `flink-cluster-ingress`), `vmalert` rules `FlinkNoRunningJobs` (`critical`, 5m) and
  `FlinkJobManagerRestarting` (`warning`, 5m), static/live contract checks (`scripts/ci/check-alerting-pipeline.py`,
  `tests/31-alerting-pipeline.sh`), and [runbook](docs/runbooks/flink-ha-broken-checkpoint.md)
  ([KO](docs/runbooks/flink-ha-broken-checkpoint-ko.md)).

### Changed

- The Manager images are pinned to the main `f9a97a5` build (OCI index digests for `domain-api` and `web`; the previous pin was the main `2f3ed0d` build), which ships the alert intake follow-ups of #542: an alert with oversized labels or annotations is truncated and stored (`beluga_truncated`) instead of failing its whole Alertmanager batch. No chart or values change besides the digests; the sync rolls `manager-domain-api` and `manager-web` once.
- `KubeletPodEvictions` (D-ALERT-31) firing is now confirmed live (#408, 2026-12-03): a disposable pod over its 20Mi ephemeral-storage limit was evicted on `worker-3` at 02:21:12Z; the alert (`ephemeralpodfs.limit`) went active at 02:21:30Z and was stored by the Beluga Manager portal at 02:22:24Z. The infrastructure pods (cert-manager, ArgoCD, MetalLB; D-ES-LR-3) and the `streaming` operators (Flink operator, Kafka entity operator; D-ES-LR-2) were restarted one at a time so they pick up their LimitRanges; every running container outside `kube-system` now has an ephemeral-storage limit. Evidence in `docs/ephemeral-storage-bounds.md`.
- The Manager images are pinned to the main `2f3ed0d` build (OCI index digests for `domain-api` and `web`; previously `2b0170b`) and the Alertmanager internal portal receiver is turned on (`observability.alertmanager.portal.enabled: true`, D-ALERT-34, D-MALERT-1..4; owner decision 2026-12-03). The new images add the alert intake and the console **Alerts** view; the only other Manager change in the range is #523, which only changed the policy version hash in `overviewPolicy.generated.ts`. Existing clusters run `01-argocd-bootstrap.sh --alert-receiver-secrets-only` before the sync. The sync rolls `manager-domain-api`, `manager-web` and Alertmanager once.
- `postgres-main` backups moved from the deprecated in-tree Barman Cloud to the CloudNativePG Barman Cloud Plugin (D-BCP-3, #5; owner approved 2026-12-03), following the plugin v0.16.0 migration guide. New ObjectStore `database/postgres-main-backups` (sync-wave -1) carries the former `spec.backup.barmanObjectStore` field for field plus the 30-day retention; the Cluster drops `spec.backup` and lists the plugin as WAL archiver with `enabled: true` spelled out (D-BCP-5) and `serverName: postgres-main`, the name in-tree used implicitly, so the existing base backups and WAL archive stay one catalogue; the ScheduledBackup uses `method: plugin`. Same bucket, Secret and SeaweedFS identity; the off-node copy path, alerts (`cnpg_collector_pg_wal*`, live on manager-db) and NetworkPolicies are unchanged; the sidecar requests 128 Mi (limit 512 Mi), sized from the live manager-db sidecar (17 Mi idle). The sync restarts `postgres-main` once to inject the sidecar (estimated 30 s to 4 min of refused connections for every platform database and the Debezium slot, not measured); WAL written before the restart is archived afterwards to the same place, so there is no hole. `tests/34` restores from a plugin ObjectStore through a drill-namespace copy and `externalClusters[].plugin`, reads the recovery point from the ObjectStore (the plugin leaves the Cluster fields empty), still supports an in-tree source for a rollback, and drills manager-db with `RESTORE_SOURCE=platform-system/manager-db` (D-BCP-6, T8). `check-postgres-backup-config.py` and `check-seaweedfs-volume-limits.py` now check the plugin layout. Not live: verified by unit/render tests and a server-side dry run against the live API (the CNPG deprecation warning is gone); migration, disruption and rollback in `docs/runbooks/cnpg-barman-cloud-plugin.md`.
- The Flink HA handle guard now repairs by default (`flink.haHandleGuard.mode: repair`, D-FHA-2, #412): a checkpoint handle confirmed broken for the grace period is backed up to ConfigMap `flink-cluster-ha-guard-backup` and removed, and the affected job restarts without that checkpoint's state. Measured on the lab on 2026-11-30: in `report` mode a deliberately broken `cdc_orders` handle crash-looped the whole JobManager (all three jobs down); the repair removed it and all three jobs came back RUNNING with their original job ids, `cdc_orders` with `restored: 0`; the `lake.orders` row count, distinct `order_id` count and duplicated-id count (1001, 1001, 0) and the Postgres row count (1001) were the same before and after (id sets and row contents were not compared). Only a clean 404 was injected; a truncated object answered with a 5xx or reset would be left alone. The repair ran as a one-off pod with the init container's script and identity, not inside the init container. Set the mode to `report` to keep a person in the loop, and on storage with several volume servers.
- OpenMetadata's OpenSearch index moved from a 2Gi `emptyDir` to the `governance/opensearch-data` PVC (D-ES-OS-1, #408; 2Gi `local-path`, `Prune=false,Delete=false`). Before, every eviction, reschedule or node replacement emptied the index until someone reindexed. The Deployment keeps its kind and rolls with `maxSurge: 0` so the old pod releases the data directory first; `Recreate` is not used because ArgoCD's server-side apply rejects that switch on the existing Deployment. The container's ephemeral-storage limit drops from 4Gi to 2Gi. The first rollout on an existing cluster starts on an empty volume and needs one reindex: see `docs/runbooks/opensearch-index-pvc.md`.
- The install scripts now apply an ephemeral-storage `LimitRange` to the infrastructure namespaces they own, before installing each component (D-ES-LR-3, #408): `argocd` 32Mi/2Gi, and `metallb-system`, `cert-manager` and `cnpg-system` 32Mi/1Gi, sized from kubelet measurements on 2026-11-30. This lifts the 2026-11-13 exclusion of these namespaces. `kube-system` (Cilium and the k3s add-ons) stays excluded: its pods run at system-critical priority, which the kubelet does not evict. ArgoCD does not track these objects. An existing cluster is unchanged until `scripts/gitops/apply-infra-limitranges.sh` is run and the pods are restarted in the order given in `docs/ephemeral-storage-bounds.md`.
- Manager Query Workspace history panel: it now says why it is normally empty (Trino `GET /v1/query` returns only the caller's own queries, and the panel reads as Manager's own service identity, ADR-0012 D-MQH-1) and links each user to their own persistent query history in Superset SQL Lab (`/sqllab/history/`, D-MQH-4). The query context gains `sqlHistoryUrl` (null without `BELUGA_SQL_EDITOR_URL`); an empty Trino snapshot points to that link. The shared-credential notice now says other users' queries appear only if that credential is allowed to view them. Takes effect with the next Manager image pin.
- Manager images pinned to `sha-2b0170b97806c4b2dadcdb490933c3376690d742`, shipping distinct architecture graph nodes for same-service pipeline stages (#506).
- Manager images pinned to `sha-f6beae2ccb74bedc38dc8370b767d2bb024d239d`, shipping the sign-in recovery for a callback whose state is missing (#504, D-MLOGIN-5).
- Manager images pinned to `sha-732bcccf312d33ca794c86f0f64d67f4165138be`, shipping the Query Workspace pointer to each user's SQL Lab query history (#502, D-MQH-4).
- Manager images pinned to `sha-5da41fe90d5b12767acfea0d8cca9c5a380316bf`, shipping the pipeline sink-table freshness (#497, #499) and the Superset SQL Lab handoff (#498).
- The `dbt_shop_medallion` DAG is created unpaused (D-DBT-18, ADR-0007), so a fresh cluster builds Silver/Gold daily without a manual unpause; the task retries twice, 10 minutes apart (D-DBT-19), so a first run that starts before Flink created `lake.orders` does not leave Silver/Gold empty until the next day. Clusters that registered it earlier keep their state.
- Analysts (and the engineers/admins that include them) can now SELECT the dbt outputs `iceberg.silver_shop.orders` and `iceberg.gold_shop.daily_revenue` (D-DBT-17). Before, only the `transformers` service role could read them, so no human or BI client could use Silver/Gold. Neither table carries customer attributes; writes stay with `transformers`.
- The Kafka topics the Flink jobs read (`cdc.shop.public.orders`, `cdc.shop.public.customers`, `events.clickstream`) are declared as Strimzi KafkaTopics with an explicit 7-day retention (D-KT-1) instead of relying on broker auto-creation and the broker default. Shape matches the live topics (1 partition, RF 1); `Prune=false,Delete=false` keeps an ArgoCD prune or Application deletion from deleting a topic and its data. The `events_sessionization` SQL now states that it is a one-minute tumbling window, not a session window; its name is kept as the resubmission and alert key.
- The Vagrant/Colima lab now runs the shop CDC generator (D-SHOP-15), so orders change and flow through CDC, Iceberg and the dbt Gold model instead of staying at three seed rows. Kakao stays off; older lab clusters provision the Secret with `01-argocd-bootstrap.sh --shop-generator-secrets-only` before syncing.
- The `iceberg_table_maintenance` DAG is created unpaused, runs at half past every hour (`30 * * * *`, clear of the `@daily` dbt build) and keeps maintaining the other tables when one fails with a Trino query error, failing the task at the end (D-MAINT-7, ADR-0008): the paused default meant compaction and snapshot expiry never ran on a fresh cluster while the Flink sinks commit every 30s. Clusters that registered it earlier keep their paused state until an operator unpauses it.
- Manager "Current composition" diagram readability: components sit on a hand-placed grid where every arrow goes left to right into the next column (the data path PostgreSQL to SeaweedFS is one row), flows are told apart by kind (data, query, auth) through both colour and dash pattern, with a legend instead of text labels on the canvas, and Manager's declared read adapters (Trino, Lakekeeper, Flink, Argo CD; each only when configured) move from edges into its detail panel (#469). Deployed with the Manager image pin `sha-fed6354a81405666fdbd7efb5b079f92d065d85d`.

### Fixed

- Strimzi entity operator resources (D-STRIMZI-EO-RES-1): the topic and user operators now request 50m CPU / 256Mi memory each (limits 500m / 512Mi). They were BestEffort; on 2026-12-03 the pod landed on master-1, which a rollout had pushed to 145% memory, and both containers crash-looped (topic-operator OOMKilled). Requests keep the pod off a full node and out of the first eviction class. Changing the Kafka CR's entity operator restarts only the entity operator pod, not the brokers.
- The restore drill memory guard (D-BCP-6, follow-up to #538) now fails closed: every non-control-plane worker must have a `kubectl top nodes` line, and an empty worker list, a missing metric or an unparseable one (`<unknown>`) refuses the drill (new unit cases; the busy/healthy cases are kept). Docs: `RESTORE_DRILL=1 tests/34` passed live on 2026-12-03 against both plugin ObjectStores (`postgres-main` 61 s, `manager-db` 62 s), which closes the drill half of T8; `docs/ha-dr-objectives.md` 2.6 records the D-BCP-3 rollout as live, and the upgrade gate "recovery point exists" in `docs/upgrade-rollback-procedures.md` no longer says it fails (L3 was October evidence).
- `tests/34` (restore drill) refused to start on every run after D-NODE-RES-1: its memory guard read `kubectl top nodes` percentages, which report the control-plane node against its reduced allocatable (about 119% in normal operation). The guard now checks only the non-control-plane nodes the restore instance can be scheduled on, and fails if there are none.
- `tests/31` skipped the backup copy follower checks (D-ALERT-33) on a cluster that runs the follower: it looked the Deployment up by the `app` label, which the chart sets only on the pod template. It now looks it up by name.
- Cluster DNS no longer depends on the VMware NAT DNS (D-POD-DNS-1..3). From 2026-12-01 15:14Z to 2026-12-02 about 14:00Z every ArgoCD sync failed with `lookup github.com on 10.43.0.10:53: no such host`: on the Vagrant/VMware nodes k3s's CoreDNS forwarded to the node's resolv.conf, whose VMware NAT DNS proxy answers EDNS queries with a bogus OPT record, which breaks Go resolvers (glibc tools kept working). The bootstrap's in-place Corefile edit that had avoided it was reverted by k3s, which re-applies its CoreDNS manifest at every server start. Vagrant nodes now get a k3s `resolv-conf` drop-in pointing the kubelet at `/etc/beluga/k3s-resolv.conf` (master-1 dnsmasq, 8.8.8.8, 1.1.1.1), written by `scripts/cluster/k3s-pod-dns.sh` before k3s starts; this also covers hostNetwork pods (Cilium, MetalLB). The Corefile stays k3s-managed. Kakao and Colima are unchanged unless `K3S_POD_UPSTREAM_DNS` is set. Existing clusters: `scripts/cluster/apply-pod-dns.sh` (plan and EDNS preflight by default, `--apply` node by node, `--verify`). New live test `tests/36-cluster-dns-upstream.sh` (Go lookup through CoreDNS from argocd-repo-server) and offline `tests/test_pod_dns_upstream.py`. Runbook: [docs/runbooks/cluster-dns-upstream.md](docs/runbooks/cluster-dns-upstream.md).
- manager-db stayed OutOfSync after the Barman Cloud Plugin change (D-BCP-5). CNPG defaults `spec.plugins[].enabled` to `true`; the chart left it out and `plugins` is an atomic list, so ArgoCD saw a difference on every comparison and selfHeal re-synced the Cluster in a loop. The chart now spells out `enabled: true`.
- `postgres-main` OOM kill (D-PGMEM-1, D-PGMEM-2). On 2026-12-01 at 14:30:14Z the single PostgreSQL instance was OOMKilled at its 1536Mi limit, 11 s after the hourly `iceberg_table_maintenance` run started; after the restart it sat at 1250–1311Mi. Measured live (read-only): about 850MiB of the container's 1.07GiB anonymous memory was held by eight idle Lakekeeper backends (60–187MB each, only a few MB in PostgreSQL memory contexts). Lakekeeper's `load_tables()` aggregates every snapshot of a table into one row (orders has 9,304 snapshots; 30 s commits with 7-day retention reach about 20,000), spilling 4–8MB sorts to temp files every few seconds, and glibc kept that transient memory on each pooled backend's heap. A local reproduction with the same image kept 55–58MB per backend after repeated loads and 6–7MB with a fixed glibc mmap/trim threshold; the per-load peak (136MB at 9,304 snapshots, 235MB at 20,160) is unchanged. `postgres-main` now sets `MALLOC_MMAP_THRESHOLD_`/`MALLOC_TRIM_THRESHOLD_`, requests 1536Mi (was 512Mi, below its real use) with a 2Gi limit and shm, and logs temp files over 10MB; Lakekeeper's pools are capped at 4 read + 2 write connections (default 10 + 5) and recycled every 30 min. `tests/test_postgres_memory_budget.py` checks that the limit holds the base plus every Lakekeeper connection at the 7-day peak. Syncing restarts the single `postgres-main` instance once (short outage for every database user) and rolls Lakekeeper. Not live until synced; the effect on the live working set is not measured yet.
- Control-plane node headroom (D-NODE-RES-1, D-FLINK-NODE-1): the node bootstrap now writes a k3s kubelet drop-in that reserves memory for k3s and the OS, sized by the node's memory (6 GiB master 1536Mi + 512Mi, 4 GiB master 768Mi + 256Mi, workers 512Mi + 512Mi/256Mi) and restores a `memory.available<300Mi` eviction threshold, which k3s's own `eviction-hard` default dropped. Measured on master-1: k3s-server uses 1.6 GiB that the scheduler did not count, so master-1 looked emptiest while it was fullest, and with no memory eviction the kernel OOM killer acted instead (2026-11-30, 2026-12-01). The Flink JobManager and TaskManagers also stay off the control-plane node (`flink.avoidControlPlane`, default true). Existing clusters use `scripts/cluster/apply-kubelet-reserve.sh` (plan by default; refuses if a node's pod requests would not fit; waits for the kubelet to report the change).
- Test and doc hygiene (2026-12-01): `tests/13` no longer fails about 3% of runs with exit 141 (the two-awk FlinkDeployment extraction is one awk with byte-identical output, so no SIGPIPE under `pipefail`); `tests/34` judges WAL distance only on segment-shaped names (a `.history` file gives "unknown" instead of a cast error) and re-reads once before failing on 2 segments behind, and its missing-table list no longer uses `| head`; the Colima guide now says a lost CDC slot loses the change events and needs the reviewed re-snapshot procedure; PII decisions D3 (keep analysts denied on `lake.customers`) and D4 (`null` masks by default; `hash` only by a separately approved exception) are recorded as decided (owner, recommended option, 2026-12-01).
- Supply chain (#103, D-UPS-1..6): the node bootstrap no longer pipes mutable remote scripts to a shell. Helm v3.16.4 comes from the exact release tarball per architecture and the k3s installer from the `v1.36.6+k3s1` tag, both SHA-256 pinned in `configs/upstream-artifacts.sha256` and fetched with `fetch_verified` (fail-closed). The k3s binary is still resolved by the approved channel (D16), now a documented exception with owner, reason and issue. `check-upstream-artifacts.py` also scans `csp/`, rejects `curl`/`wget` downloads to a file outside `fetch_verified`, Dockerfile `pip install` without `--require-hashes` and channel-based k3s installs without an exception, and fails on stale or incomplete exceptions. The demo clickstream image installs with hashes. `verified-fetch.sh` no longer uses a `{64}` regex repetition that old `mawk` (Debian bookworm) lacks; this was why the gate failed in the bookworm validation container. Exceptions are scoped to one rule (only `k3s-channel` accepts one), so an exception cannot re-admit `curl | sh`; the gate joins backslash continuations, catches `sudo`/`env`/process-substitution/`sh -c "$(curl ...)"`/redirect/`--remote-name`/`kubectl --filename=URL` forms, checks each `RUN` segment and `ADD` URLs in Dockerfiles, and keeps the installer URLs and the new `VERSIONS.md` rows (Helm CLI v3.16.4, k3s installer v1.36.6+k3s1) consistent with the lock. It remains a line-based heuristic (URLs in variables and downloads inside other languages are not detected).
- Debezium Connect stays off the control-plane node and is replaced without overlapping workers (`maxSurge: 0`) (D-CDC-NODE-1, D-CDC-RECREATE-1, #525). On 2026-12-01 a replacement Connect pod scheduled on `master-1` put it into System OOM (MetalLB, Alertmanager and Connect itself were OOMKilled). A single-node cluster whose only node is the control plane must set `debezium.avoidControlPlane: false`, or Connect stays Pending. `tests/02` now waits up to 90 s for RUNNING after a rebalance.
- CDC no longer stalls unnoticed after a Kafka broker roll (#521 follow-up). On 2026-12-01 the `shop-cdc` connector stayed UNASSIGNED with a stuck task after the brokers restarted, and `tests/02` passed because it only read the task state. `tests/02` now also requires the connector RUNNING, a resolvable worker id, the replication slot active and the CDC end offsets advancing while the shop generator writes. Debezium Connect advertises its pod IP (D-CDC-ADV-1; under Cilium the image advertised `cilium_cni:eth0`, so the worker id read `null:-1`), and a liveness probe restarts Connect when `shop-cdc` stays UNASSIGNED or FAILED for about 10 minutes (D-CDC-LIVE-1). Applying this restarts Connect once.
- SeaweedFS writes are now synchronous (D-FSYNC-4, #412). SeaweedFS 4.41 never fsyncs on the S3 PUT path, so acknowledged objects (Flink HA handles, Iceberg files, PostgreSQL backups) could be lost with the page cache. Two init containers set the filesystem sync attribute (`chattr +S`) on the data volume before SeaweedFS starts: `sync-data-dir` (root, no capability, the root-owned `/data` itself) and `sync-data-files` (uid 1000, no capabilities, everything inside); each checks its result and blocks start-up on failure, because BusyBox `chattr` exits 0 even when it fails. Scratch crash test on worker-3 with the same commands and identities: every acknowledged object kept while the control lost all of them; about 5% slower for 8 MiB objects and about twice as slow for 6.6 KB objects. Rollback: `seaweedfs.syncWrites: false`. Not covered: a real power cut and the platform's write throughput.
- The governance JVMs (OpenMetadata server, the `openmetadata-migration` hook and OpenSearch) no longer schedule onto the control-plane node: they carry a required node affinity on `node-role.kubernetes.io/control-plane` `DoesNotExist` (D-GOV-NODE-1, #516), switched by `openmetadata.avoidControlPlane` (default `true`). On 2026-11-30 those JVMs drove the 5.25Gi `master-1` into System OOM. Single-node clusters that enable OpenMetadata must set the value to `false`, otherwise the pods stay Pending. Not yet verified live.
- OpenSearch index runbook (`docs/runbooks/opensearch-index-pvc.md`): records the lab rollout of 2026-11-30, in which the control-plane node `master-1` (5.25Gi) ran out of memory. The rollout's migration hook JVM and then the CLI reindex JVMs ran there; the node logged 9 System OOM events and killed manager-web, alertmanager, openfga, the OpenMetadata server and MetalLB containers. The runbook now prefers the in-server reindex (UI, not exercised), requires a node-memory check before any CLI reindex, and keeps the heap-capped CLI command only as a fallback that completed once while node OOM kills were still happening. Where the governance JVMs may schedule is recorded as an open problem (#408).
- Flink HA handle guard (`repair` mode): a removal whose outcome is unknown (timeout, dropped connection or a 5xx reply after the patch was sent) now keeps the backup entry instead of dropping it, so the saved copy survives if the API server did apply the removal. Only a definite 4xx rejection drops the entry.
- A broken Flink HA checkpoint handle is now detected before the JobManager starts (#412, D-FHA-1). A JobManager init container (`ha-handle-guard`) waits for the API server and storage after a cold boot (up to `startupWaitSeconds`, default 600), then reads every retained `checkpointID-*` handle's object. A handle whose object stays unreadable (404, empty or truncated body) for the grace period (default 300s) while a `jobGraph-*` control object reads fine is confirmed broken. The default `report` mode logs it with the exact recovery command and changes nothing, so the JobManager still crash-loops until an operator runs the runbook. The opt-in `repair` mode saves the value to ConfigMap `flink-cluster-ha-guard-backup` and removes the key, so the job restarts without that checkpoint's state; it has not been exercised live. `flink.haHandleGuard.mode=off` removes the guard.
- The bootstrap applies the chart-owned ephemeral-storage LimitRanges before it installs operators (D-ES-LR-2, #408). The Strimzi and Flink operator pods start before the charts sync, so on a new cluster they had no ephemeral-storage limit until their first restart. Existing clusters are unchanged until those pods are replaced.
- Manager architecture view: pipeline stages that share a service (for example two Iceberg tables behind `svc-iceberg`) now get their own graph node. They shared one node id before, so the graph collapsed them and a click always opened the first stage.
- Manager sign-in no longer stops at "Sign-in failed: No matching state found in storage" when the OIDC callback's state is missing from the tab (browser Back to Keycloak, a reloaded or bookmarked callback URL, a login finished in another tab, or a login left open past 15 minutes). It restarts sign-in once automatically (no prompt with the Keycloak SSO cookie); a repeat within 5 minutes shows a localized notice and the sign-in button instead of looping (D-MLOGIN-5).
- The Superset Deployment now rolls when its config Secret changes (`checksum/config`). `superset_config.py` is a subPath mount, so the D-SSQL role mapping change only took effect after a manual restart on 2026-11-29.
- Shop generator order lifecycle: orders are inserted `PENDING` and only advance `PENDING -> SHIPPED -> COMPLETED` (or `PENDING -> CANCELLED`) with their amount unchanged. Before, every update rewrote both status and amount at random (an order's value changed on shipping and `COMPLETED` could go back to `PENDING`), which made Gold `completed_revenue` meaningless once the generator is enabled. The dbt docs now state that Gold dates are UTC calendar dates of the latest update.
- The Manager query workspace listed no tables on a Lakekeeper catalog; it now requests `kind=table` (#452).
- `postgres-main` connection budget: `max_connections` 200 and capped OpenMetadata/OpenFGA pools, so the OpenMetadata migration hook no longer stalls beluga-data syncs (#456).
- Superset metadata now lives in a dedicated Postgres `superset` DB instead of a pod-local SQLite file that was lost on every pod replacement (#457); dashboards are imported only after the new pod is Ready (#458).
- The `superset` and `openfga` databases are CNPG `Database` resources, because the `db-roles-setup` hook role has no CREATEDB (#457, #459).
- Place opt-in shop-gen after all other sync waves and preserve seed customers/orders during updates; clarify aggregate health versus sync waiting. Offline regression checks added; live behavior remains unverified.
- Close #428 alert follow-ups: warn on missing memory inputs after 15m and inhibit same-node memory warnings during critical alerts. Preserve the deliberate controller-only restart coverage; enforce the contracts with offline regression tests. Live verification pending.
- Apply and verify SeaweedFS fsync for the shared Flink HA/checkpoint prefix via an idempotent Sync hook (#412); add offline mismatch fixtures and a fail-closed live assertion. This narrows the durability window; it does not repair broken handles.
- Live-suite follow-ups (#412): normalize Go timestamp fractions for Python 3.10, fail on missing Flink resources when its CRD exists, and cover TLS step 3 wiring offline.

### Security
- D-UPS-8 (#103): replaced all four chart pod-start Python installs with universal, fully pinned SHA-256 locks served from read-only ConfigMaps; Airflow resolution uses its official version/Python constraints. The rendered-manifest gate now uses an explicit container and canonical-command allowlist (the command must stand alone as a shell command, exactly once, with no other installer word in any normalized form), recursively scans operator CRD pod specs, lifecycle hooks, exec probes and ephemeral containers per value profile, validates lock mounts and byte-identical ConfigMap data, and rejects non-hash pip options in lock lines. It prevents accidental or unreviewed rendered-manifest drift, not deliberate runtime obfuscation (independent review remains the control). Added uv 0.9.11 lock regeneration with a 14-day cooling window. Verified: regression fixtures and rendered charts; native linux/arm64 dry-run installs in all four exact images were previously verified. Live pod behavior is not verified.

- k3s is pinned to the exact release `v1.36.6+k3s1` (D-UPS-7, #103; owner-approved recommended option, replaces the D16 channel install). The node bootstrap fetches `k3s` (amd64) or `k3s-arm64` through `fetch_verified` against SHA-256 values recorded in `configs/upstream-artifacts.sha256` (equal to the release checksum files and a local recomputation; the live arm64 nodes run exactly the pinned binary) and runs the pinned installer with `INSTALL_K3S_SKIP_DOWNLOAD=true`, so the binary is no longer checked only against a checksum file from the same release. The upstream-artifact gate's last exception is gone: a channel install or an installer run without `INSTALL_K3S_SKIP_DOWNLOAD=true` now fails CI, and `K3S_VERSION`, the lock and the `VERSIONS.md` k3s rows must name the same release. Running nodes are unchanged.
- D-UPS-7 follow-up (#528 review): `check-upstream-artifacts.py` now rejects any run of the k3s installer without `INSTALL_K3S_SKIP_DOWNLOAD=true` (or `binary`, which the pinned `install.sh` also treats as skipping the binary) on the same line: a join with only `K3S_URL`/`K3S_TOKEN`, a bare `sh "${K3S_INSTALLER}"`, `bash`/`env`/`sudo`/absolute-path shells, a directly executed installer, and `export INSTALL_K3S_*` forms. It also checks that the `VERSIONS.md` Kubernetes row names the pinned k3s release. The upgrade steps (bootstrap comment, `VERSIONS.md`, upgrade procedures D6) now list every place a k3s bump touches, including the Kakao egress probe URL; stale channel wording in the design spec (D16) and the vulnerability-assessment triggers is corrected.
- Kafka gains an internal TLS listener (`tls`, port 9095) with SCRAM-SHA-512 authentication, next to the plaintext 9092 listener, so clients can move one at a time (D-KTLS-1, #6). The clickstream generator moves first (D-KTLS-2): it connects with its own KafkaUser over TLS, verifies the broker against the Strimzi cluster CA and refuses to start rather than fall back to plaintext. The listener security gate now requires an owner and a review-by date on every frozen plaintext listener and pins the exact set of clients still on 9092 (D-KTLS-3). Adding the listener restarts the three brokers one at a time; topics with replication factor 1 are briefly unavailable on each restart. Migration order: `docs/kafka-tls-migration.md`. Rollback: `strimzi.scramTlsListener.enabled: false`.
- Trino now validates bearer JWTs locally (`use-userinfo-endpoint=false`) and every token-issuing realm client emits an audience, so tokens issued to other services (for example Lakekeeper or Grafana logins) can no longer be replayed to Trino (#454).
- `hono` 4.13.16 (#421) deployed via the Manager image pin `sha-8f39078b25fc2ca7e63214e33f751ffa149c05a0`.

## [0.2.0] - 2026-11-14

### Added

- [Colima single-node lab guide](docs/colima-single-node.md): macOS API/gateway access,
  live-test prerequisites, Vagrant differences and recovery after an unclean shutdown.
- Kakao Cloud deployment path under `csp/kakao-cloud/` (OpenTofu VPC/VMs/NLB/bastion,
  `kakao-up.sh` bootstrap, ArgoCD overlay). Private nodes egress through a bastion squid
  proxy; the gateway is exposed as NLB -> worker NodePort 31080/31443 -> APISIX. The default
  Vagrant path and the default `beluga-platform` render are unchanged. Applied live once
  on 2026-10-16 (see Fixed).
- Kakao Cloud public IPs are now stable across VM/NLB recreation (D-KAKAO-12): the bastion
  uses a standalone network interface and both `kakaocloud_public_ip` resources ignore
  `related_resource` changes. NLB re-association after replacement is a manual console step
  (`csp/kakao-cloud/README.md`). Verified live 2026-10-16.
- Kakao Cloud keeps its own platform domain `kakao.beluga.internal`, separate from the Vagrant
  `local.beluga.internal` (`gitops/values/domain-kakao.yaml`, checked against terraform
  `base_domain` by `tests/19`).
- Beluga Manager runs on the cluster behind `manager.<baseDomain>` with Keycloak PKCE login and
  bearer-JWT API authentication. Manager images are built and published to GHCR from `main`
  (arm64 on native runners, #359) and pinned by digest in the chart. Unauthenticated users go
  straight to SSO sign-in (#342); the user menu shows groups from the verified access token via
  `GET /api/v1/me` (#348).
- Manager reads live platform state instead of fixtures: service health and events from the
  Kubernetes API (#347), workloads, resources, policies and audit decisions on the overview
  (#365; decisions are admins-only), Flink pipelines (#344), Grafana/VictoriaMetrics health
  (#366), and Lakekeeper data-asset names through a describe-only service identity (#372,
  [ADR-0010](docs/adr/0010-manager-lakekeeper-read-identity.md)). Local development runs against
  fake upstreams (#252).
- SSO change requests through a GitHub pull request (ADR-0009, see
  [manager/docs/adr](manager/docs/adr/0009-sso-change-requests-via-git-pr.md)): read-only SSO view
  backed by `gitops/values/sso.yaml` (label form, resolved against `BASE_DOMAIN`), audit database
  with preview/submit (step 3), and a GitHub App pull-request writer with reconciler, cancel and UI
  (step 4). Live acceptance in `tests/23` and `tests/24`.
- Gateway and application SSO ([ADR-0006](docs/adr/0006-gateway-sso-oidc-architecture.md)): OIDC at
  the gateway for UIs without their own login, ArgoCD SSO (D-SSO-1..4), per-route `allowedGroups`
  for Flink and the filer (D-MSSO-14), working app-level logins for OpenMetadata, Airflow, the
  Trino UI and the Lakekeeper UI, and a Beluga-branded Keycloak login theme (#343).
- dbt Core transformation layer ([ADR-0007](docs/adr/0007-dbt-core-transformation-layer.md), #95):
  DuckDB CI and a digest-pinned runtime image (#381), the `dbt_shop_medallion` Airflow DAG running
  in-cluster as the `svc-dbt` service identity limited to `silver_shop`/`gold_shop` (#382,
  `tests/27`), and a per-node run audit in `gold_shop.dbt_run_audit` (#395).
- Iceberg table maintenance runs under a procedure-only identity
  ([ADR-0008](docs/adr/0008-iceberg-maintenance-service-identity.md), #387): the `maintenance`
  Keycloak client and `maintainers` group are limited to `optimize` and `expire_snapshots` on five
  tables via wildcard-free `procedureGrants` in the policy compiler (`tests/28`). The DAG had never
  run before.
- Data-contract tooling: ODCS contract with DDL drift validator for `lake.events_enriched` (#91),
  OpenAPI source-contract drift validator (#78), shop CDC source manifest with connector preflight
  (#71), and static column-level lineage extracted from Flink SQL (#88). dbt lineage visibility and
  a Silver publish gate are proposed in docs (#396).
- Observability: VictoriaMetrics and Grafana (SSO-only, group-mapped roles) at
  `grafana.<baseDomain>` (#366; the AGPL-3.0 Grafana exception is recorded as a license review),
  and vmalert + Alertmanager with node filesystem, PVC fill and CDC replication-slot WAL rules
  ([ADR-0011](docs/adr/0011-alerting-vmalert-alertmanager.md), #408, `tests/31`).
- 48/64GB profile components (OpenMetadata, Trino worker) are managed by ArgoCD through
  `gitops/values/profile-full.yaml` and the `gitops/profiles/full` overlay (#333); bootstrap applies
  only the root Application when switching profiles.
- Flink runs on a Beluga image with the connector JARs built in, so pod starts no longer download
  from Maven Central (#361, #362, #364).
- CI: weekly GitHub Actions research-evidence backfill (#375), a manager compose runtime smoke
  test, and Dependabot ignores semver-major Docker base bumps.

### Fixed

- Live-test fixes (#413): `tests/01` accepts `EXPECTED_NODES` (default 4; use 1 on Colima),
  `tests/03` fails instead of skipping when Flink is declared but down, and `tests/10` uses
  OpenSSL with a public-root bundle for the negative TLS check independently of macOS login
  keychain trust.
- Kakao Cloud first live apply (2026-10-16): attach an internet gateway to the VPC (D-KAKAO-13,
  public IP association failed with 409), route the subnets through a `0.0.0.0/0 -> igw` route
  table (D-KAKAO-14, bastion SSH timed out), filter AAAA in a bastion-local dnsmasq for squid
  (D-KAKAO-15, `CONNECT` 503 over IPv6), and default `bastion_ip_offset` to 11 with validation
  (`.5` is Kakao-reserved). The LB module now also waits for the network and the bastion NIC.
- `tests/01-cluster-health.sh` follows the gateway exposure mode (`BELUGA_LB_MODE` or the live
  `apisix-gateway` Service type): NodePort mode needs no MetalLB and expects 80:31080/443:31443.
- Kakao Cloud bastion: the VPC DHCP DNS (169.254.169.253) timed out from every VM live (second
  deployment, 2026-10-16), so cloud-init `packages` failed and squid never ran. A `bootcmd` now adds
  `bastion_upstream_dns` (default 1.1.1.1, 8.8.8.8; `[]` disables) to systemd-resolved (D-KAKAO-16).
  A `user_data` change does not replace an existing bastion; use `-replace`.
- CDC replication slot WAL growth (#399, #401): on 2026-11-12 an idle `shop` database let the
  Debezium slot retain 22.85 GB of WAL and the full disk evicted pods in every namespace. Debezium
  now writes a 10 s heartbeat, CNPG sets `max_slot_wal_keep_size=1GB` (a lagging slot is then
  invalidated and needs a re-snapshot), debezium-connect logs to console with bounded ephemeral
  storage, and `tests/29` checks slot state and node headroom. Incident record under
  `research/incidents/2026-11-12-cdc-slot-wal-disk-pressure`.
- Flink survives JobManager restarts: Kubernetes HA with durable checkpoints on SeaweedFS and
  Kafka sources that resume from committed offsets, so resubmission no longer re-reads topics and
  re-appends to Iceberg (#350).
- ArgoCD now sees Sync-hook-only changes: each chart renders a `*-hook-revision` ConfigMap holding a
  hash per hook, so such a commit makes the Application OutOfSync and re-runs hooks (#404).
- Live dbt run findings: keycloak-clients crash loop on Keycloak 26 mapper defaults (D-DBT-12),
  Trino system metadata rules (D-DBT-13), TLS verification enabled for dbt-trino (D-DBT-14), and
  read access to analytics pod events for the Airflow pod operator (#383, #384, #385).
- Iceberg maintenance policy matched to Trino's live input shape: upper-case procedure names and
  the zero-column scan planned by `optimize` (#391, #393).
- OpenMetadata is rolled out only after its migration hook completes (#329); fresh installs assign
  the missing default scopes to `beluga-manager` (#331); Trino rolls on config change and the
  OpenMetadata auth config is reseeded; client-origin reconcile works by replacement with
  per-domain hosts; Airflow stays on LocalExecutor.
- Manager compose web container serves the real nginx config (CSP, SPA fallback) and the Vite dev
  server binds to loopback (#252).
- Demo `clickstream-gen` image builds from the chart's producer script.

### Changed

- Version inventory now distinguishes the Flink operator 1.15.0 release tag from the official Helm chart's default image (repository `ghcr.io/apache/flink-kubernetes-operator`, tag `79d730b`), confirmed against the chart archive and live deployment.
- `csp/kakao-cloud` documents the live verification (public IP stability, import, NLB source IP,
  tests, bootstrap timing) and operational gotchas; `tests/19` asserts the new contracts.
- `csp/kakao-cloud` records measured deployment timings (apply ~8 min, `kakao-up.sh` 21 min,
  ~38 min end to end) in place of the earlier ~13 min bootstrap estimate.
- Ephemeral storage is bounded across both charts (#403, #408; sizing in
  [docs/ephemeral-storage-bounds.md](docs/ephemeral-storage-bounds.md)): every disk-backed
  `emptyDir` has a `sizeLimit`, every container an ephemeral-storage request/limit,
  KubernetesPodOperator, CNPG and Flink job pods carry bounds, and chart-owned namespaces get an
  ephemeral-storage LimitRange default. Both single-instance CNPG clusters restart when this syncs.
- Dockerfile base images are pinned by digest (#103), and Trivy HIGH findings are now blocking (#117).
- Routine dependency updates (Manager npm packages, GitHub Actions) were merged through Dependabot
  without individual entries.

### Security

- VictoriaMetrics admin endpoints (`delete_series`, `snapshot`, `flags`, `pprof`, ...) require a
  random key from a bootstrap-generated Secret (#369).
- keycloak-clients no longer logs client secret prefixes (#386); the identity bootstrap checker
  rejects secret-derived output and propagates taint (#394).
- Read-only root filesystem for Airflow, Superset, flink-sql-submit and the OpenMetadata init
  containers (#117, KSV-0014).
- Manager audit decisions are restricted to the `admins` group (#365). Service identities for dbt,
  Iceberg maintenance and the Manager catalog reader are scoped to their own secrets and grants.

### Known limitations

- Flink HA cannot recover automatically from an unreadable checkpoint handle after unclean
  storage loss, and there is no Flink alert yet (#412).
- The changes since 0.1.0 were verified live on a single-node colima k3s cluster. Re-validation on
  the Vagrant multi-node reference environment is deferred.
- Alertmanager ships with a null receiver: alerts fire and are visible in Grafana and Alertmanager
  but are not delivered anywhere until a notification channel is configured (#408).
- Namespace LimitRange defaults apply to pods at creation. Operator-created pods that existed
  before the upgrade stay unbounded until they are restarted.
- Risk-accepted issues #6 (Kafka TLS-only and authentication) and #103 (fail-closed build
  dependencies) remain open.

## [0.1.0] - 2026-10-15

First tagged release.

### Added

- Core data platform: Kafka(+CDC) -> Flink -> Iceberg lakehouse -> Trino/Superset ->
  Airflow, deployed via Vagrant + k3s + ArgoCD GitOps. Clean-install E2E verified.
- Two end-to-end demos: a synthetic clickstream event pipeline and a Postgres CDC
  pipeline.
- Gateway and identity: APISIX unifies the HTTP UIs under `*.local.beluga.internal`;
  Keycloak + OpenLDAP provide SSO and accounts; Lakekeeper authorization via OpenFGA
  (#159).
- `manager/` control plane (TypeScript npm workspaces: `domain-api`, `policy-compiler`,
  `web`), consolidated into this repository from `beluga-manager` (#261,
  [ADR-0005](docs/adr/0005-consolidate-beluga-manager-into-monorepo.md)).
- Policy compiler: declarative YAML in `policies/` compiles to OPA Rego
  (`trino.rego`), the generated body of `db-roles.sql` and Keycloak outputs; seam test
  `tests/14-policy-compiler-seam.sh` recompiles in-repo and diffs the generated files.
- Tag-triggered release pipeline (#100, #181): gate on main ancestry, vulnerability
  scans, `make lint` and `make validate` (including the license-change gate), then a
  CycloneDX SBOM, license inventory, platform asset inventory and checksummed evidence
  bundle with GitHub build provenance. See `docs/development.md` "Release evidence".
- Independent-review merge gate: SHA-bound `independent-review` commit status
  (#201, `scripts/ci/mark-review-pass.py`).
- Bootstrap-time random credential generation into a Kubernetes Secret (no committed
  credentials — see [SECURITY.md](SECURITY.md)).
- SBOM generation against live cluster images (`scripts/generate-sbom.sh`).
- OpenForge compliance baseline: bilingual documentation set, `docs/adr/`, GitHub
  templates, and CI workflows (lint, static validation, doc/ADR pairing check,
  supply-chain policy check, IaC static analysis).

### Security

- APISIX request-size limit (#165) and PostgreSQL backup retention (#166).

### Known limitations

- Live deployment/verification of the policy compiler outputs against a cluster (Trino
  LDAP group provider, policy cutover, Superset role mapping, catalog-browsing gaps) is
  outstanding. The live suite (`tests/01`-`18`) passed against the local cluster on
  2026-10-15 for this release, but it covers those paths only statically (group-name
  seam, `tests/14`), not end to end.
- Kafka listeners are not yet TLS-only and authenticated (#6); the platform assumes a
  single-host local lab network.
- Fail-closed build dependency and upstream artifact verification is not complete
  (#103); image-digest attestation against a live cluster and tag signing are not
  covered by the release evidence.

See [docs/mistakes-log.md](docs/mistakes-log.md) for the detailed, dated record of
defects found and fixed during development.

[Unreleased]: https://github.com/dasomel/beluga/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/dasomel/beluga/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/dasomel/beluga/releases/tag/v0.1.0

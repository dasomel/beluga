# Ephemeral storage bounds (#403, #408)

The two Beluga charts declare disk `emptyDir.sizeLimit` and container (including init)
`resources.requests/limits.ephemeral-storage` for all rendered Deployments, StatefulSets,
DaemonSets and Jobs. The current default/full/SSO union has 38 workloads, 52 containers,
no DaemonSets and **no `medium: Memory` emptyDirs**. CronJobs are also covered by the checker.
The [security render gate](../scripts/ci/check-k8s-security-baseline.py) rejects missing,
zero/negative bounds and requests above limits; Memory-only volumes are exempt. There is
no storage exception allowlist for standard rendered workloads. #408 additionally checks
CNPG/Flink CR inputs and admission defaults in chart-owned namespaces. The script-installed
infrastructure namespaces get admission defaults from the install scripts (D-ES-LR-3);
`kube-system` remains an explicit exception below. Existing runtime-security debt remains
independently ratcheted.

## Budget basis and consequences

This is a declared bound, **not a hard filesystem quota or proof of scheduling capacity**.
Each container limit covers the sum of the disk emptyDir limits it mounts plus at least
128Mi for stdout logs and the writable layer. Shared volumes are counted conservatively
in each writer's budget; their use is also charged against the pod's aggregate limit.
Requests reserve a smaller measured working set or a conservative unmeasured floor, not
all possible simultaneous volume growth. Init requests are phase-dependent (Airflow's
home copy requests 2Gi); CPU/memory sizing is unchanged. Cluster/node placement and
nodefs/imagefs headroom still need live measurements; the sum of possible limits can
exceed the incident node's 19GB root filesystem. Kubelet detection is periodic and
storage/filesystem accounting must be supported. A container restart retains emptyDir;
pod replacement clears it. Controllers replace evicted long-running pods; Jobs may need
retry or hook re-sync according to their existing backoff policy.

- Configuration, CA/truststore and PID/socket bundles: 8–16Mi against observed 8–228KiB;
  Keycloak's 3,304KiB Quarkus build gets 256Mi for rebuilds. Its data/tmp get 128Mi each.
- Python dependencies: Superset 256Mi versus 54,280KiB; generator 32Mi versus 2,432KiB.
  Superset tmp gets 512Mi versus 78,692KiB, SeaweedFS tmp 256Mi versus 40,052KiB;
  other tmp volumes use 64–512Mi depending on API, JVM or installation work.
- APISIX logs: 256Mi versus 8KiB; each nginx body/proxy/FastCGI/uWSGI/SCGI buffer gets
  64Mi. Manager nginx cache gets 64Mi versus 24KiB. Excess can interrupt the single
  gateway/control pod and user traffic; no automatic notification pipeline is added.
- Trino: 2Gi per data/spill volume against coordinator 1,464KiB (worker not sampled),
  tmp 256Mi, truststore 16Mi. Eviction drops running queries and transient spill.
- OpenSearch: the search index is on the 2Gi `opensearch-data` PVC (D-ES-OS-1, measured
  12.7MiB on 2026-11-30); config/log/tmp bounds stay 64Mi/1Gi/512Mi (logs 3.4MiB, tmp 64KiB
  measured). Eviction interrupts this single database until the pod restarts, and the index
  survives. OpenMetadata's existing log/tmp budgets and migration limits stay bounded; it
  was not sampled.
- SeaweedFS, LDAP, VictoriaMetrics and Grafana keep their PVCs (etcd had one until #757 removed it). Exceeding scratch,
  writable-layer or stdout limits can still interrupt their single replica. No PVC,
  replica count, image, probe or permission was changed.

## Airflow log retention and the 2GiB observation

The supplied snapshot labels **2,009,600KiB as `airflow-home`**. In the chart that volume
mounts `/home/airflow`, populated by copying the image's `.local` packages (the earlier
image inspection recorded about 1.9G). It is not a per-directory log measurement.
`airflow-state` mounts `/opt/airflow` and was only 532KiB in the same snapshot. Log growth
must be checked by directory live rather than inferred from the volume name.

The home limit remains **4Gi**, above the approximately 1.92GiB observed; state stays 2Gi,
tmp gets 512Mi and CA gets 8Mi. Main request/limit is **2304Mi/7Gi**. Explicit
`AIRFLOW_HOME=/opt/airflow`, `[logging] base_log_folder=/opt/airflow/logs` and
`dag_processor_child_process_log_directory=/opt/airflow/logs/dag_processor` put task and
DAG-processor file logs in the bounded state volume. The existing single LocalExecutor
pod starts two image `/clean-logs` processes covering `/opt/airflow/logs` and defensive
`/home/airflow/logs` cleanup. `AIRFLOW__LOG_RETENTION_DAYS=3` and
`AIRFLOW__LOG_CLEANUP_FREQUENCY_MINUTES=15` configure the **official Docker helper**,
not a core `[logging]` retention option. The existing supervisor's `wait -n` observes
helper termination as well as Airflow service failure.

The pinned [3.4.0 configuration source](https://github.com/apache/airflow/blob/3.4.0/airflow-core/src/airflow/config_templates/config.yml),
[Dockerfile](https://github.com/apache/airflow/blob/3.4.0/Dockerfile) and
[log groomer](https://github.com/apache/airflow/blob/3.4.0/scripts/docker/clean-logs.sh)
were inspected: the image installs `/clean-logs`; it removes aged `*.log` files by mtime
and prunes empty directories. Core `delete_local_logs` applies after remote upload;
it stays `False` (see remote logging below).
The `/clean-logs` script and its `AIRFLOW__LOG_RETENTION_DAYS`/`AIRFLOW__LOG_CLEANUP_FREQUENCY_MINUTES` contract were re-read on the 3.4.0 sources (#757); the 2,009,600KiB home figure was measured on the earlier 3.3.0 image and has **not** been re-measured on the 3.4.0 (Debian 13) image.
Static rendering, environment wiring and `bash -n` were verified locally; the actual
image helper, effective config, cleanup and task-log UI were **not executed live**.
An actively written/open file or a burst inside three days can still exceed a bound,
evict the **single LocalExecutor pod** and interrupt tasks. Retention is not a byte quota;
revise budgets from measured rates.

**Remote logging (D-AIRFLOW-RLOG-1).** Finished task logs are also uploaded to SeaweedFS S3
(`s3://airflow-logs/logs`, amazon provider `S3RemoteLogIO`, bucket-scoped credential
`orchestration/airflow-s3-log-credential`; [runbook](runbooks/airflow-remote-logging.md)). The
local logs and both `/clean-logs` processes are unchanged: a running task is still read from the
local file, and after the upload the provider empties that file. The cost "local log loss" on
eviction or restart therefore shrinks to the logs of tasks that were still running (and any
upload that failed); finished logs survive and stay viewable in the UI past three days. Remote
objects are **not pruned** (no bucket lifecycle exists in the repo yet; follow-up in the
runbook). Static only: not yet applied or verified live.

## Declared workload inventory

All values below are binary quantities; container entries are `name=request/limit`,
`init:` identifies init containers. Observed max is the largest individual volume in the
provided 2026-11-12 colima sample, not a pod total, peak history or new measurement.
"not sampled" is not zero. Connect's sample is post-incident; its earlier unbounded
log directory reached 10.9GB (issue #401), not 4KiB.

| Workload | Disk emptyDir (sizeLimit) | Container ephemeral request/limit | Live observed max |
|---|---|---|---|
| `Deployment/analytics/superset` | pylibs=256Mi, tmp=512Mi, superset-home=128Mi, ca-bundle=8Mi | superset=256Mi/1280Mi; init:install-authlib=192Mi/1Gi; init:build-ca-bundle=16Mi/256Mi | 78,692KiB (tmp) |
| `Deployment/analytics/trino-coordinator` | data-volume=2Gi, tmp=256Mi, truststore-volume=16Mi | trino=128Mi/2560Mi; init:build-truststore=16Mi/256Mi | 3,092KiB (tmp) |
| `Deployment/analytics/trino-worker` | data-volume=2Gi, tmp=256Mi | trino=128Mi/2560Mi | not sampled |
| `Deployment/governance/openmetadata` | truststore-volume=16Mi, tmp=512Mi, openmetadata-logs=1Gi | openmetadata=128Mi/2Gi; init:reseed-security-config=64Mi/1664Mi; init:build-truststore=32Mi/768Mi | not sampled |
| `Deployment/governance/opensearch` | opensearch-config=64Mi, opensearch-logs=1Gi, tmp=512Mi (data on PVC `opensearch-data`) | opensearch=256Mi/2Gi; init:copy-opensearch-config=16Mi/256Mi | 3,468KiB (opensearch-logs) |
| `Deployment/iam/keycloak` | keycloak-data=128Mi, tmp=128Mi, quarkus-build=256Mi | keycloak=64Mi/768Mi; init:wait-for-database=16Mi/256Mi; init:init-quarkus=32Mi/384Mi | 3,304KiB (quarkus-build) |
| `Deployment/iam/opa` | — | opa=32Mi/256Mi | not sampled |
| `Deployment/iam/openfga` | — | openfga=32Mi/256Mi; init:wait-for-database=16Mi/256Mi; init:migrate=16Mi/256Mi | not sampled |
| `Deployment/iam/openldap` | ldap-run=16Mi, tmp=64Mi | openldap=16Mi/256Mi | 12KiB (ldap-run) |
| `Deployment/lakehouse/lakekeeper` | — | lakekeeper=32Mi/256Mi | not sampled |
| `Deployment/orchestration/airflow-webserver` | ca-bundle=8Mi, airflow-home=4Gi, airflow-state=2Gi, tmp=512Mi | airflow=2304Mi/7Gi; init:build-ca-bundle=16Mi/256Mi; init:copy-airflow-home=2Gi/4608Mi | 2,009,600KiB (airflow-home) |
| `Deployment/platform-system/apisix` | conf-rw=16Mi, apisix-logs=256Mi, tmp=128Mi, client-body-temp=64Mi, proxy-temp=64Mi, fastcgi-temp=64Mi, uwsgi-temp=64Mi, scgi-temp=64Mi | apisix=64Mi/1Gi; init:init-conf=16Mi/256Mi | 60KiB (conf-rw) |
| `Deployment/platform-system/apisix-ingress-controller` | socket=16Mi, adc-tmp=64Mi (controller·ADC 공유 /tmp) | ingress-controller=32Mi/256Mi; adc-server=32Mi/256Mi | not sampled (2.2.0 layout, #757) |
| `Deployment/platform-system/grafana` | tmp=64Mi | grafana=32Mi/256Mi | 4KiB (tmp) |
| `Deployment/platform-system/manager-domain-api` | tmp=64Mi | domain-api=32Mi/256Mi | 4KiB (tmp) |
| `Deployment/platform-system/manager-web` | nginx-conf=8Mi, nginx-cache=64Mi, nginx-run=8Mi | web=16Mi/256Mi | 24KiB (nginx-cache) |
| `Deployment/streaming/clickstream-gen` | pylibs=32Mi, tmp=128Mi | producer=32Mi/384Mi | 2,432KiB (pylibs) |
| `Deployment/streaming/debezium-connect` | kafka-logs=256Mi, tmp=128Mi | connect=128Mi/512Mi | 4KiB (tmp) |
| `Job/analytics/superset-dashboard-import` | — | import=16Mi/256Mi | not sampled |
| `Job/database/db-roles-setup` | — | setup-roles=16Mi/256Mi | not sampled |
| `Job/database/shop-seed` | — | seed=16Mi/256Mi | not sampled |
| `Job/governance/openmetadata-migration` | tmp=256Mi, openmetadata-logs=256Mi | openmetadata-migration=64Mi/768Mi | not sampled |
| `Job/iam/keycloak-clients` | — | keycloak-clients=16Mi/256Mi | not sampled |
| `Job/iam/keycloak-group-mapper` | — | mapper=16Mi/256Mi | not sampled |
| `Job/iam/keycloak-ldap-federation` | — | keycloak-ldap-federation=16Mi/256Mi | not sampled |
| `Job/iam/keycloak-role-migration` | — | keycloak-role-migration=16Mi/256Mi | not sampled |
| `Job/iam/keycloak-users` | — | keycloak-users=16Mi/256Mi | not sampled |
| `Job/iam/openldap-init` | — | openldap-init=16Mi/256Mi | not sampled |
| `Job/lakehouse/lakekeeper-bootstrap` | tmp=64Mi | bootstrap=16Mi/256Mi | not sampled |
| `Job/lakehouse/lakekeeper-migrate` | — | migrate=16Mi/256Mi | not sampled |
| `CronJob/platform-system/cnpg-cert-expiry` | — | push=16Mi/256Mi | not sampled |
| `Job/platform-system/internal-ca-distribution` | — | distribute=16Mi/256Mi | not sampled |
| `Job/platform-system/manager-db-migrate` | tmp=64Mi | migrate=16Mi/256Mi | not sampled |
| `Job/storage/postgres-backup-bucket` | tmp=64Mi | create-bucket=16Mi/256Mi | not sampled |
| `Job/storage/seaweedfs-flink-fsync` | tmp=64Mi | configure=16Mi/256Mi | not sampled |
| `Job/streaming/debezium-register-shop` | tmp=64Mi | register=16Mi/256Mi | not sampled |
| `Job/streaming/flink-sql-submit` | rendered-sql-files=16Mi, flink-log=512Mi, tmp=256Mi | submit-sql=128Mi/1Gi | not sampled |
| `StatefulSet/platform-system/victoria-metrics` | — | victoria-metrics=32Mi/256Mi | not sampled |
| `StatefulSet/storage/seaweedfs` | identities=8Mi, tmp=256Mi | master-volume-s3=64Mi/512Mi; init:render-s3-identities=16Mi/256Mi | 40,052KiB (tmp) |

## Operator and task pods bounded in #408

The supplied **2026-11-13 colima kubelet `/stats/summary`** observations below are
pod totals (disk emptyDir + logs + writable layer), unlike the older volume samples.
They are single observations supplied by the owner, not new measurements or peaks.
No live cluster was accessed for this change.

| Source / supplied observation | Declared bounds and consequence |
|---|---|
| `postgres-main-1` 60.4MiB, `manager-db-1` 56.9MiB; scratch-data about 57MiB | Both CNPG `Cluster.spec.resources`: 64Mi/1280Mi ephemeral request/limit; `ephemeralVolumesSizeLimit.temporaryData: 1Gi` leaves ample scratch headroom plus 256Mi for logs/layer. Exceeding a bound can evict/restart a **single-instance database**; PVC data remains. |
| CNPG rollout | Both clusters are single-instance: changing `resources`/`ephemeralVolumesSizeLimit` changes the pod spec, so the operator recreates the only instance. Expect a short outage of postgres-main and manager-db at sync and a Debezium reconnect; verify with `tests/29` afterwards. |
| CNPG Memory shm: postgres-main 12MiB | `ephemeralVolumesSizeLimit.shm`: postgres-main **2Gi**, manager-db **512Mi**, equal to their memory limits (postgres-main went from 1536Mi to 2Gi with D-PGMEM-1, 2026-12-01). Neither CR configures `shared_buffers` (PostgreSQL default 128MB). Main shared buffers and dynamic parallel-query shared memory are distinct; sizing shm from the observed 12MiB or shared_buffers alone can cause ENOSPC. Allowing the entire memory budget avoids an earlier arbitrary shm ceiling. Tmpfs is charged to RAM as used, is not disk ephemeral storage, does not reserve that capacity, and can still cause OOM at the unchanged memory limit. Effective settings must be confirmed live. |
| Flink JM 40.4MiB, TMs 57.9/46.4MiB | Shared `podTemplate` main container **128Mi/2Gi**, inherited by JM/TM; no role-specific templates or emptyDirs are declared here. `io.tmp.dirs` and `state.backend`/RocksDB are not configured: default local tmp/artifacts use this generous budget; HA/checkpoints remain on S3. Operator-generated volumes still require live inspection. CPU/memory `jobManager.resource` and `taskManager.resource` are unchanged; operator merge must preserve the storage keys. Eviction interrupts work and requires job recovery. |
| dbt and maintenance KPOs: unmeasured short-lived runs | dbt ephemeral **64Mi/1Gi**; Python Trino client ephemeral **16Mi/256Mi**. No CPU/memory requests or limits are added (unmeasured; a guessed memory limit would add an OOM-kill failure mode). Only the existing read-only CA ConfigMap is mounted; no emptyDirs need a sizeLimit. dbt image source creates/chowns `/opt/beluga/dbt` to UID 10001, runs as dbt, and the DAG sets no read-only root securityContext. Thus project `target/`, `logs/` and `/tmp` remain writable by source inspection; paths, environment, volumes and behavior were not changed. Eviction fails/retries the task under its existing policy. |
| Kafka brokers 6–7MiB (data on PVC); entity operator 41.1MiB; Flink operator 11.8MiB | Namespace admission defaults below. The pinned Strimzi 1.3.1 CRD schema is not vendored and support for arbitrary ephemeral-storage resource keys / pod-template tmp limits cannot be established offline. No speculative `KafkaNodePool`/`Kafka` field or PVC change was made. |

The CNPG operator is pinned to **1.30.2** in VERSIONS.md, but no CRD schema is vendored.
The CNPG field declarations above are **to confirm live against the installed CRD
(`kubectl explain cluster.spec.ephemeralVolumesSizeLimit`)**; offline Helm rendering
cannot validate upstream CRD acceptance or reconciliation.

## Namespace admission defaults (owner decision, 2026-11-13)

One `LimitRange` per chart-owned namespace sets **only** Container
`defaultRequest.ephemeral-storage: 32Mi` and `default.ephemeral-storage: 1Gi`.
No CPU/memory default, min, max or ratio is added. The 1Gi limit is over 16 times
the largest supplied unbounded chart-namespace pod observation (~60MiB); 32Mi is a
small scheduling reservation, not a predicted peak. A legitimate larger writer
without explicit limits can be evicted: give that workload an explicit measured budget.

- beluga-data: `database`, `storage`, `streaming`, `lakehouse`, `analytics`,
  `orchestration`, `governance`.
- beluga-platform: `platform-system`, `iam`.
- Namespaces wave **-5**, LimitRanges wave **-4**, before the earliest chart workloads/
  hooks (-2 in data, -1 in platform). Namespace creation therefore precedes admission
  defaults even on first install. No cross-Application ordering is implied.

Admission affects **only newly created pods and missing container fields**, not
running pods. On their next replacement, Kafka brokers (including generated init
containers), entity-operator containers, Strimzi operator and Flink operator in
`streaming` receive defaults where missing. CNPG-generated init/auxiliary containers
may also receive defaults if their operator omits explicit keys. CNPG database main
containers, Flink JM/TM main containers and both KPOs instead use the explicit budgets
above **if the installed operators preserve the CR inputs**; if they do not, their
missing fields receive defaults. This is a projected list from configuration and the
supplied snapshot, not an inventory of currently admitted live containers.

Static request calculation (default/SSO and full/SSO-full): standard pod scheduling
uses max(sum of app requests, largest init request), multiplied by replicas; includes
both CNPG instances, a conservative JM + two TMs, Kafka pool defaults, **all rendered
Jobs concurrently**, and both KPOs. Full totals **4,960Mi** (base **4,384Mi**). Adding a
conservative envelope of **100 additional defaulted containers = 3,200Mi** for upstream
operators/generated init/entity containers yields **8,160Mi = 8.556GB** (base 7.952GB),
below the supplied **18.7GB allocatable**. The 100 is a capacity scenario, not a measured
container count. It shows these small defaults fit aggregate disk request capacity;
it does not prove actual placement, other workloads, node pressure or filesystem space.
The CPU/memory sizing generator intentionally does not account for storage defaults.

## Live state and operator pods (2026-11-30, #408)

Measured read-only on the Vagrant lab (4 nodes, k3s v1.36.6) from pod specs and kubelet
`/stats/summary`; single observations, not peaks.

- **Chart namespaces:** every Running container has an ephemeral-storage limit except two
  operator containers, `streaming/flink-kubernetes-operator` (24.8MiB used) and
  `streaming/strimzi-cluster-operator` (0.3MiB). The bootstrap starts them (12:10Z) before
  the charts create the `streaming` LimitRange (12:17Z), and admission never revisits a
  running pod. Kafka brokers, the entity operator, CNPG instances, Flink JM/TM and the KPO
  pods are bounded; Flink TMs use 153.5/98.6MiB of their 2Gi, the JM 33.3MiB.
- **D-ES-LR-2:** `scripts/gitops/01-argocd-bootstrap.sh` now applies the charts' own
  `00-ephemeral-limitranges.yaml` right after it creates the namespaces and before any
  operator install, so operator pods on a new cluster are admitted with the 32Mi/1Gi
  defaults. The template stays the single source and ArgoCD keeps owning the objects. A failed
  pre-apply only warns and leaves the old behaviour. **An existing cluster is unchanged:** its
  two operator pods take the defaults at their next replacement; nothing restarts them here.
  Cost: the bootstrap is coupled to that template path. Escape hatch: remove the block.
- **Two disk emptyDirs without `sizeLimit` remain** in chart namespaces, both operator
  generated: `user-artifacts-volume` in the Flink JobManager pod and `flink-artifacts-volume`
  in the Flink operator pod. They are still bounded: emptyDir usage counts toward the pod's
  ephemeral-storage, and kubelet evicts a pod whose total exceeds the sum of its container
  limits (2Gi for the JM; 1Gi for the operator once it has the default). No Flink setting
  was changed for them: turning the JM volume off (`kubernetes.user.artifacts.emptyDir.enable`)
  restarts the session cluster for no additional bound.
- **Separately owned namespaces** (excluded by the owner decision of 2026-11-13) had 47
  unbounded disk emptyDirs and 93 containers without a limit: `argocd` (13 / 10),
  `metallb-system` (28 / 42), `kube-system` (5 / 37), `cnpg-system` (1 / 1) and `cert-manager`
  (0 / 3). Largest pod totals: `argocd-repo-server` 276.3MiB, `argocd-dex-server` 225.7MiB.
  D-ES-LR-3 below lifts that exclusion for all of them except `kube-system`.

## Responding to KubeletPodEvictions

The alert (D-ALERT-31) names a node and an `eviction_signal`. Its `runbook_url` opens the
[coverage page](monitoring-alerting-coverage.md#pod-eviction-alert-2026-11-30-408), which links here.

1. Find the pod and the message: `kubectl get events -A --field-selector reason=Evicted`
   (events expire after about an hour) and `kubectl get pods -A --field-selector status.phase=Failed`.
2. `ephemeralcontainerfs.limit`, `ephemeralpodfs.limit` or `emptydirfs.limit`: the pod exceeded
   a bound declared here. The event names the container or volume and the limit. Look for the
   writer first (logs, tmp, spill); raise the budget in the owning chart only from a measured
   need, and through GitOps.
3. `nodefs.available`, `imagefs.available`, `memory.available` and similar: node pressure, not
   a pod bound. Check `NodeRootFilesystemLow` / `NodeMemoryLow` and the
   [CDC/storage runbook](runbooks/cdc-slot-wal-retention.md).
4. Controllers replace evicted Deployment/StatefulSet pods; emptyDir content is lost (the
   OpenSearch index is on a PVC and survives, D-ES-OS-1). Evicted Job pods follow their backoff policy. Delete
   leftover `Failed` pods after reading their status.

## Infrastructure namespaces (D-ES-LR-3, owner decision 2026-11-30)

Owner decision **2026-11-13 (b)** limited the rollout to the nine chart-owned namespaces and
left the separately installed components unbounded. On **2026-11-30** the owner asked for the
excluded items to be handled, which lifts that exclusion. **D-ES-LR-3:** the install scripts
apply one `LimitRange/ephemeral-storage-defaults` to each infrastructure namespace they own,
before they install the component. As in D-ES-LR-1 it sets only Container
`defaultRequest`/`default` for `ephemeral-storage`; no CPU/memory default, min, max or ratio.

| Namespace (installer) | Measured 2026-11-30, pod total | Default request / limit | Pod-level bound after restart |
|---|---|---|---|
| `argocd` (`01-argocd-bootstrap.sh`, upstream `install.yaml`) | repo-server **277.9MiB** (`var-files` 225.7, `tmp` 30.4, logs 21.8), dex-server **225.7MiB** (`static-files`), application-controller 26.5MiB, notifications 9.1MiB, others <1MiB | 32Mi / **2Gi** | 2Gi per pod (one app container each): 7x the largest pod |
| `metallb-system` (`03-cni-metallb.sh`, helm) | frr-k8s **119.4-119.9MiB** on each of 4 nodes (`metrics` 63.1, `frr-status` 55.2), speaker 0.6-0.8MiB, controller 0.3MiB, statuscleaner 0 | 32Mi / **1Gi** | frr-k8s 5Gi (5 app containers), others 1Gi |
| `cert-manager` (`01-argocd-bootstrap.sh`, upstream manifest) | controller 0.1MiB, cainjector and webhook 0 | 32Mi / **1Gi** | 1Gi per pod |
| `cnpg-system` (`01-argocd-bootstrap.sh`, upstream manifest) | controller-manager 0.1MiB (`scratch-data` 0) | 32Mi / **1Gi** | 1Gi |

The numbers are single read-only observations from kubelet `/stats/summary` on the Vagrant lab
(4 nodes, k3s v1.36.6), not peaks. The two ~226MiB ArgoCD volumes are filled by the `copyutil`
init container at start (the dex figure equals the about 226MiB supplied from colima on
2026-11-13); repo-server `tmp` grows with the repositories and renders it caches, which is why `argocd`
gets 2Gi.

- **Source and ownership.** `scripts/common/limitrange.sh` holds the table
  (`BELUGA_INFRA_LIMITRANGES`) and the helper. `03-cni-metallb.sh` applies `metallb-system`
  before the MetalLB helm install (skipped with `BELUGA_LB_MODE=nodeport`, where MetalLB is not
  installed); `01-argocd-bootstrap.sh` applies `argocd`, `cert-manager` and `cnpg-system`
  before each install. The objects carry `app.kubernetes.io/managed-by: beluga-bootstrap`.
  **ArgoCD does not track them.** The pods in these namespaces are created by the bootstrap
  before the first ArgoCD sync, so a chart-rendered LimitRange would arrive after admission
  (the D-ES-LR-2 problem) unless the scripts pre-applied it anyway. `metallb-system` exists
  only in `metallb` mode, and a chart-declared LimitRange in a missing namespace would fail the
  whole `beluga-platform` sync. `argocd`, `metallb-system` and `cnpg-system` are not declared
  by any chart; `Namespace/cert-manager` is the exception, declared by the platform chart
  (`platform-services.yaml`) and tracked by ArgoCD, but its LimitRange stays with the script
  that installs cert-manager for the admission-order reason. Cost: no self-heal for these four
  objects. `tests/01-cluster-health.sh` fails when one is missing or differs from the table,
  and reports (as a warning) containers that still lack a limit. A failed apply only warns.
- **Existing cluster.** Nothing changes until an operator runs
  `KUBECONFIG=<isolated> bash scripts/gitops/apply-infra-limitranges.sh`. It refuses to run
  without `KUBECONFIG`, prints the target context and server, and creates or updates
  the LimitRange in each namespace that exists, never creates a namespace and never restarts a
  pod. Admission only affects pods created afterwards, so the running pods stay unbounded
  until they are replaced.
- **Restart list and order** (not done by any script; each step is a live mutation that needs
  a go-ahead). Lowest impact first, checking `kubectl -n <ns> get pods` and the recreated
  pod's `resources` after each step:
  1. `cnpg-system`: `deployment/cnpg-controller-manager`. Reconciliation pauses for seconds;
     `postgres-main` and `manager-db` keep running.
  2. `cert-manager`: `deployment/cert-manager-cainjector`, `deployment/cert-manager`, then
     `deployment/cert-manager-webhook`. Certificate writes fail while the webhook is down.
  3. `metallb-system`: `deployment/metallb-controller`,
     `deployment/metallb-frr-k8s-statuscleaner`, then `daemonset/metallb-frr-k8s` and
     `daemonset/metallb-speaker` one DaemonSet at a time (each rolls one node at a time). When
     the speaker that announces the gateway VIP restarts, L2 fails over to another node:
     expect a short interruption of `*.<baseDomain>`, then run the gateway tests.
  4. `argocd`: `deployment/argocd-redis`, `deployment/argocd-repo-server`,
     `deployment/argocd-applicationset-controller`, `deployment/argocd-notifications-controller`,
     `deployment/argocd-dex-server`, `deployment/argocd-server`, then
     `statefulset/argocd-application-controller`. The UI and SSO login are unavailable for a
     short time and syncs pause; confirm every Application returns to Synced/Healthy.
- **What stays uncapped.** A LimitRange cannot set `emptyDir.sizeLimit`, so the 42 disk
  emptyDirs in these four namespaces still have none. They are bounded only at the pod level:
  kubelet evicts a pod whose total (emptyDirs + logs + writable layers) exceeds the sum of its
  app-container limits. A bound reserves nothing, and an evicted pod is replaced by its
  controller with empty scratch (the ArgoCD repo cache and copied files are rebuilt at start).
- **Risk of the bound itself.** An ArgoCD repo-server that legitimately needs more than 2Gi of
  cache, or an FRR pod above 5Gi, is evicted and replaced repeatedly. Escape hatch: raise the
  entry in `BELUGA_INFRA_LIMITRANGES` and re-run the script, or delete the LimitRange; either
  way the pod must be recreated to pick the change up.

### Remaining exception: `kube-system`

`kube-system` keeps **no LimitRange** (5 disk emptyDirs, 37 containers without a limit).

| Workloads | Measured 2026-11-30 | Why no admission default |
|---|---|---|
| Cilium agent (4), cilium-envoy (4), cilium-operator (2), installed by `03-cni-metallb.sh` | agent 1.3-2.7MiB (`tmp` 0.6MiB, logs up to 2.1MiB), envoy 0, operator 0.7-0.8MiB | All run at `system-node-critical` or `system-cluster-critical`. The kubelet eviction manager does not evict critical pods (upstream `evictPod` returns early for `IsCriticalPod`; read from the Kubernetes source, not exercised live), so a limit there would be declared but not enforced, while a mistake in it would touch the CNI of every node. |
| k3s add-ons: coredns, local-path-provisioner, metrics-server (`tmp-dir` 0) | 0-0.7MiB each | Same priority classes, and k3s owns these manifests and the namespace. A LimitRange would also default the short-lived local-path helper pods that k3s creates there. |

Their growth is covered at the node level: container logs are rotated by the kubelet,
`NodeRootFilesystemLow` watches every node's root filesystem, and `KubeletPodEvictions`
(D-ALERT-31) reports node-pressure evictions. Revisit with per-workload values in the Cilium
helm release if a measured need appears.

**OpenSearch-on-emptyDir durability** is closed by **D-ES-OS-1**: the index is on the
`governance/opensearch-data` PVC (2Gi, `local-path`, `Prune=false,Delete=false`). The first
rollout on an existing cluster starts on an empty volume and needs one reindex; see the
[OpenSearch index runbook](runbooks/opensearch-index-pvc.md). **Airflow remote
logging** is added by D-AIRFLOW-RLOG-1 (see the Airflow section; to confirm live); local
retention above is still not durable storage or a byte quota.

## Hook revision ordering (#408)

The ordinary hook-revision ConfigMaps now follow every rendered Sync hook:
**beluga-data wave 2 > max hook wave 1**, **beluga-platform wave 6 > max hook wave 5**.
Sync-phase hooks and ordinary resources share wave ordering; earlier waves must succeed/
be healthy before the revision is applied. On a hook-only change, a failed earlier hook
should leave the revision out of sync so the next full sync retries, instead of recording
success prematurely. The checker asserts this against rendered hooks for every profile
and rejects equal/earlier-wave fixtures. Actual ArgoCD health and failed-hook/re-sync
behavior are **to confirm live**; this does not add automatic retries of failed syncs.

## Confirmed live (2026-12-03, Vagrant lab)

- **D-ES-LR-3 (and the D-ES-LR-2 `streaming` operators) on an existing cluster:** after
  `apply-infra-limitranges.sh`, rolling restarts one workload at a time, 02:12–02:20Z
  (cert-manager, `flink-kubernetes-operator`, every ArgoCD workload,
  `beluga-kafka-entity-operator`, then MetalLB controller, statuscleaner, `frr-k8s` and
  `speaker`). The gateway answered 200 after each MetalLB step and
  the ArgoCD apps stayed Synced/Healthy. Every running container outside `kube-system` then
  had an ephemeral-storage limit (0 without one); `tests/01` passed. Not yet observed: a full
  day without evictions.
- **`KubeletPodEvictions` firing and delivery (D-ALERT-31, D-ALERT-34):** a disposable pod in
  namespace `beluga-evict-test` on `worker-3` (container ephemeral-storage limit 20Mi, writing
  64Mi to an emptyDir) was evicted at 02:21:12Z ("Pod ephemeral local storage usage exceeds
  the total limit of containers 20Mi"). The alert was active in Alertmanager with
  `node=worker-3`, `eviction_signal=ephemeralpodfs.limit` (startsAt 02:21:30Z) and was stored by
  the Beluga Manager portal (`alert_occurrence`, firing) at 02:22:24Z. The namespace was
  deleted afterwards. The `emptydirfs.limit` signal (emptyDir `sizeLimit`) was exercised on 2026-12-03 the same way: pod `emptydir-overrun` on `worker-3` (emptyDir `sizeLimit` 16Mi, writing 48Mi) was evicted at 13:45:17Z ("Usage of EmptyDir volume \"scratch\" exceeds the limit \"16Mi\""), the alert was active with `eviction_signal=emptydirfs.limit` (startsAt 13:45:30Z), and the portal stored it as firing at 13:46:24Z; the namespace was deleted afterwards.

## To confirm live

- Effective node ephemeral allocatable, placement/requests, nodefs/imagefs accounting and
  steady/burst rates; bounds do not reserve their whole size or guarantee 20% free disk.
- Airflow actual `/clean-logs`, effective log paths and per-directory usage, aged-file
  removal over an interval, recent/active task logs in the UI, helper shutdown behavior.
- Airflow remote logging (D-AIRFLOW-RLOG-1): `tests/38-airflow-remote-logging.sh`, the UI reading
  a finished task's log from S3, and a finished log surviving an `airflow-webserver` restart.
- Controlled over-limit eviction/replacement in a disposable test workload, retained PVC
  data and service recovery; no production fault is authorized here.
- OpenSearch on its PVC (D-ES-OS-1): the first rollout was run on the lab on 2026-11-30. The
  storage change worked, and the rollout pushed `master-1` into System OOM (see the runbook's
  evidence section and its open problem). Still to confirm: a safe reindex route, search
  through the gateway UI, the index surviving a pod restart and the
  node-loss branches.
- Installed CNPG CRD: `kubectl explain cluster.spec.ephemeralVolumesSizeLimit` and
  `cluster.spec.resources`; field retention, generated Pod disk budgets/emptyDirs,
  effective shared_buffers, parallel-query shm growth and unchanged memory limits.
- Flink generated JM/TM Pod resources after operator merging (CPU/memory retained,
  ephemeral keys preserved), generated artifact volumes, actual local tmp/state paths.
- Strimzi/other streaming operators' admitted containers, generated init/sidecars,
  defaults on replacement, actual counts and per-node summed requests vs allocatable.
- First-install Namespace → LimitRange → workloads, no defaults in `kube-system`;
  existing pods stay unchanged until replacement.
- Hook-only change + controlled failed hook: revision remains OutOfSync, next full sync
  re-executes hooks, successful completion advances revision; full-profile budgets.
- D-ES-LR-3 on a fresh cluster: ArgoCD, MetalLB, cert-manager and CNPG operator pods show
  the namespace default right after `make up`, and the upstream manifests / `helm
  --create-namespace` still apply with the namespace created first. On an existing cluster
  (restarts confirmed above): no pod is evicted over the following day.
- Alert collection/evaluation/notification.
- D-ES-LR-2 on a fresh cluster: operator pods in `streaming` show 32Mi/1Gi right after `make up`.

# Upgrade, Rollback, Compatibility and Maintenance Procedures (Proposal)

English | [한국어](upgrade-rollback-procedures-ko.md)

Refs [Issue #13](https://github.com/dasomel/beluga/issues/13) ("Define upgrade, rollback, compatibility, and maintenance procedures").

> **Status: PROPOSAL. Documentation only.** No manifest, script, `VERSIONS.md` entry or policy is changed. Repository
> statements carry a `file:line` read at the commit this document was written against. Live-cluster statements come from
> read-only `kubectl get` commands run on 2026-10-07 (~14:07 UTC) and are labelled **L#**; anything not measured is labelled
> **not verified live**. External statements cite an official page `[S#]` (accessed 2026-10-07) or say **no official
> recommendation**. Items marked **Proposed** or **Owner decision** have no basis in the repository.

---

## 1. Purpose and issue mapping

| Issue #13 acceptance criterion | Where addressed |
|---|---|
| Supported upgrade path is documented | Section 4.1 (proposed order), section 2.1 (how versions are pinned today) |
| One representative upgrade and rollback tested from a clean environment | Section 4.6 (rehearsal design); not executed here |
| Data compatibility checked before stateful upgrades | Section 4.2 (pre-upgrade gates) |
| Recovery from a failed upgrade demonstrated | Section 4.4, section 5 (not executed here) |
| Service impact and maintenance procedure documented | Section 4.3, section 4.5 |
| Compatibility matrix maintained with every release | Section 4.7 |

---

## 2. Current state (verified)

### 2.1 How versions are pinned and changed today

| Fact | Evidence |
|---|---|
| `VERSIONS.md` is the single source for component and image versions | [`VERSIONS.md:1-5`](../VERSIONS.md) (rows: [`:14-20`](../VERSIONS.md#L14-L20) platform, [`:28`](../VERSIONS.md#L28) Strimzi) |
| `make validate` runs a drift check between `VERSIONS.md` and rendered images (two chart combinations); operator versions are checked against the pins in the bootstrap script | [`Makefile:64`](../Makefile#L64), [`check-version-consistency.py:18-22`](../scripts/ci/check-version-consistency.py#L18-L22), [`:150`](../scripts/ci/check-version-consistency.py#L150) |
| Operators and base add-ons are **not** ArgoCD Applications: the bootstrap script applies ArgoCD v3.6.4 (`:23`), cert-manager 1.21.3 (`:299`), CNPG 1.30.2 (`:306`), Strimzi 1.3.1 (`:313`) with `kubectl apply`, and the Flink operator with `helm upgrade --install` 1.15.0 (`:320-322`). Downloads are SHA-256 locked | [`01-argocd-bootstrap.sh:23-24`](../scripts/gitops/01-argocd-bootstrap.sh#L23-L24), [`:299-300`](../scripts/gitops/01-argocd-bootstrap.sh#L299-L300), [`:306-307`](../scripts/gitops/01-argocd-bootstrap.sh#L306-L307), [`:313`](../scripts/gitops/01-argocd-bootstrap.sh#L313), [`:320-322`](../scripts/gitops/01-argocd-bootstrap.sh#L320-L322), [`upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256) |
| k3s was installed from a **channel** (`INSTALL_K3S_CHANNEL=v${K8S_VERSION}`, `K8S_VERSION=1.36`), i.e. the patch level was whatever the channel served at install time. **Since 2026-12-01 (D-UPS-7) the bootstrap installs the exact release (now `v1.36.7+k3s1`, #757) with a lock-verified binary**; no upgrade script exists in `scripts/cluster/` | [`cluster.env:21`](../configs/cluster.env#L21), [`02-k8s-init.sh:46`](../scripts/cluster/02-k8s-init.sh#L46) (`K3S_VERSION`), [`:81`](../scripts/cluster/02-k8s-init.sh#L81), [`:120`](../scripts/cluster/02-k8s-init.sh#L120) (pinned installs) |
| Workload charts (`beluga-platform`, `beluga-data`) are deployed by ArgoCD with `automated: {prune: true, selfHeal: true}` at `targetRevision: HEAD` | [`beluga-data.yaml:10`](../gitops/apps/beluga-data.yaml#L10), [`:20-26`](../gitops/apps/beluga-data.yaml#L20-L26) |
| Known incompatibility is recorded only as free text in `VERSIONS.md` notes (e.g. Strimzi 0.45 is "incompatible with K8s 1.36", measured; APISIX Ingress Controller 2.x was held back until #757). There is no structured matrix | [`VERSIONS.md:28`](../VERSIONS.md#L28), [`:48-49`](../VERSIONS.md#L48-L49) |
| The bootstrap-rerun upgrade path swallows failures: `kubectl apply ... cnpg.yaml \|\| true` (and the same `\|\| true` on the Strimzi apply, the Flink operator `helm upgrade`, and the final chart `helm template \| kubectl apply`), so a failed operator upgrade can look successful; any rerun must check each step's result explicitly | [`01-argocd-bootstrap.sh:307`](../scripts/gitops/01-argocd-bootstrap.sh#L307), [`:315`](../scripts/gitops/01-argocd-bootstrap.sh#L315), [`:325`](../scripts/gitops/01-argocd-bootstrap.sh#L325), [`:346`](../scripts/gitops/01-argocd-bootstrap.sh#L346), [`:361`](../scripts/gitops/01-argocd-bootstrap.sh#L361) |
| No upgrade rehearsal or rollback test exists under `tests/` (listing of `tests/` at this commit: 01-18 functional/render checks only) | [`tests/run-all.sh:12-29`](../tests/run-all.sh#L12-L29) |
| No Kubernetes-resource backup tool is planned ("no Velero in Beluga"); CNPG barman to SeaweedFS is the only backup | [`portfolio-integration-matrix.md:80`](portfolio-integration-matrix.md#L80), [`02-cnpg.yaml:57-71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L71) |

### 2.2 Lifecycle gotchas already recorded in the mistakes log (relevant to every upgrade)

| # | Gotcha | Evidence | Consequence for an upgrade |
|---|---|---|---|
| G1 | Flink SQL jobs are submitted by an ArgoCD **Sync hook** Job (`flink-sql-submit`, `backoffLimit: 10`), not by a controller. After a restart the jobs are only resubmitted when a sync runs the hook. CI never executes hooks, so a hook failure (e.g. the `drop ALL` + root `curl` failure) is invisible before merge | [`14-flink-jobs.yaml:27-31`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L27-L31), [`mistakes-log.md:86`](mistakes-log.md#L86), [`:88`](mistakes-log.md#L88) |
| G2 | The Flink session cluster has no HA and no checkpoint directory configured (only `execution.checkpointing.interval/mode`); live config confirms (L5). Flink documents that without HA a JobManager crash makes running programs fail [S7] | [`05-flink-operator.yaml:10-14`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L10-L14) |
| G3 | Cached dependencies hide egress/identity gaps: Lakekeeper ran 5 hours on an in-memory JWKS cache and failed only after a pod restart (default-deny egress did not allow the gateway) | [`mistakes-log.md:88`](mistakes-log.md#L88) |
| G4 | init containers must be re-runnable: Trino `keytool -importcert` failed on a second run in the same pod after a node restart | [`mistakes-log.md:85`](mistakes-log.md#L85) |
| G5 | `selfHeal: true` silently reverts live edits and any fix that was committed but not pushed; an operation stuck on an old hook revision can pin an Application | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:53`](mistakes-log.md#L53), [`:63`](mistakes-log.md#L63) |

### 2.3 Live measurements (read-only, 2026-10-07)

| # | Command (`KUBECONFIG` set to the lab kubeconfig) | Result |
|---|---|---|
| L1 | `kubectl get nodes -o wide` | 4 nodes (1 control-plane `master-1`, 3 workers), all `Ready`, `v1.36.5+k3s1`, 3d6h old |
| L2 | `kubectl -n argocd get applications` | `beluga-root`, `beluga-platform`, `beluga-data`: Synced/Healthy at revision `9f74c2be...` **as of the measurement (2026-10-07 ~14:07 UTC)**, which equalled `origin/main` then; `origin/main` has moved since (the current head is a later commit), so do not read this revision as current; only 3 Applications exist, so no operator is Argo-managed |
| L3 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`, cluster `status.conditions`, `logs postgres-main-1` | Two `Backup` objects (first started 2026-10-05T02:00:00Z, second created 2026-10-07T02:09:09Z) both ended `failed` only when the instance manager restarted (2026-10-07T02:08:09Z and 09:58:43Z, probably VM restarts, not investigated) after sitting unfinished for about 2 days and about 7h50m with no `startedAt`/`stoppedAt`: the backups **hung**. `lastSuccessfulBackup` and `firstRecoverabilityPoint` are empty. `ContinuousArchiving=False` since 2026-10-04T07:19:43Z with `barman-cloud-check-wal-archive ... AccessDenied ... CreateBucket` in the log (details: [HA/DR objectives](ha-dr-objectives.md) section 2.2) |
| L4 | `kubectl get pdb -A` | `postgres-main-primary` min 1 / allowed disruptions 0; `beluga-kafka-kafka` min 2 / allowed 1; `beluga-kafka-entity-operator` allowed 1; no other PDB |
| L5 | `kubectl get --raw .../flink-cluster-rest:8081/proxy/jobs/overview` and `/jobmanager/config` (GET through the API server) | 3 jobs `RUNNING` (`beluga-cdc_orders`, `beluga-cdc_customers`, `beluga-events_sessionization`), all started 2026-10-07 10:19 UTC although the cluster is 3 days old; the config keys matching `high-availability`/`checkpoint`/`state` are only `execution.checkpointing.mode/interval`. The start time matches a restart of `postgres-main-1` ("2 restarts, last 4h8m ago") and is consistent with jobs being resubmitted after a VM restart (inference; the restart cause was not investigated) |
| L6 | `kubectl get sc` / `kubectl get pv` | Only `local-path`, reclaim policy `Delete`; every PV has node affinity to one node (Postgres `worker-2`; SeaweedFS and Kafka broker 1 `master-1`; Kafka brokers 0 and 2 both `worker-3`) |
| L7 | `make drift-live` (read-only) at the same revision | `PASS (no unauthorized drift)`: 0 expected, 15 tolerated (hook-created objects without sync status), 0 unauthorized; 14 images checked, 28 live workloads skipped (operators, ArgoCD itself, add-ons) |
| L8 | `kubectl get deploy,sts -A` (spec/ready replicas) | Every Beluga workload listed has 1 replica (Deployments and the `seaweedfs` / ArgoCD controller StatefulSets); only `cilium-operator` has 2. Kafka: `KafkaNodePool/mixed` has 3 nodes with roles controller+broker |

---

## 3. Gaps against the acceptance criteria

| Criterion | Status | Gap |
|---|---|---|
| Supported upgrade path documented | **Open** | Pins and checks exist (2.1) but no order, no per-component procedure, no supported version jumps. Operators/ArgoCD/k3s sit outside GitOps, so the upgrade path for them is "edit pin + lock + rerun bootstrap", which is not documented or tested (**not verified live**) |
| Clean-environment upgrade and rollback tested | **Open** | No rehearsal exists (2.1) |
| Data compatibility checked before stateful upgrades | **Open** | No pre-upgrade gate yet. A backup checkpoint can now be satisfied: both CNPG clusters back up through the Barman Cloud Plugin and `tests/34` restored each of them on 2026-12-03 ([HA/DR objectives](ha-dr-objectives.md) 2.6); L3 is historical evidence from October. The data compatibility check itself is still not defined |
| Recovery from failed upgrade demonstrated | **Open** | Nothing demonstrates it; rollback of auto-synced Applications is by Git, because ArgoCD does not allow `rollback` on an Application with automated sync [S3] |
| Impact and maintenance procedure documented | **Open** | No maintenance-window or impact statement exists |
| Matrix maintained every release | **Open** | Free-text notes only (2.1) |

---

## 4. Proposal (all **Proposed**)

### 4.1 Upgrade order

Rationale: infrastructure first, then controllers that own CRDs, then stateful stores, then identity, then the data path, then the
edge. Vendor documents give per-product ordering only (k3s servers before agents and no skipped minor versions [S1]; Kubernetes
control plane before kubelets [S2]; ArgoCD read per-minor upgrade notes [S3]; Strimzi Cluster Operator before the Kafka cluster [S5]; CNPG replicas before primary [S4]). **No official recommendation** was found for the cross-product order below; it is derived from the dependencies visible in the charts and is the owner's to confirm.

| Step | Components | Mechanism today | Rollback class |
|---|---|---|---|
| 0 | Preflight (4.2) | scripts to be written | n/a |
| 1 | k3s / Kubernetes (server, then agents; one minor at a time) | manual (no script) | **Snapshot restore only** [S1b] |
| 2 | Cilium, MetalLB, cert-manager | helm/bootstrap | CRD changes: forward-fix preferred |
| 3 | ArgoCD | bootstrap `kubectl apply --server-side --force-conflicts` [S3] | restore settings backup [S3] |
| 4 | CNPG, Strimzi, Flink operators (CRDs, then controllers) | bootstrap | operator image rollback only if CRD/schema unchanged (not verified) |
| 5 | Stateful: PostgreSQL minor (image tag), SeaweedFS, Kafka (Strimzi, then Kafka version, then metadata version) | Git (chart) | Postgres major and Kafka metadata version: **treat as irreversible** |
| 6 | OpenLDAP, Keycloak, OpenFGA, OPA | Git | DB-schema dependent (not verified) |
| 7 | Lakekeeper (has a `lakekeeper-migrate` Job), OpenMetadata, Airflow, Superset | Git | restore DB checkpoint |
| 8 | Trino, Flink runtime and connectors, Debezium | Git | `git revert` |
| 8a | Beluga Manager (`manager-domain-api`, `manager-web`; `manager-db` schema) | Git (image pins, 4.8) | `git revert` of the pin commit for the images; the `manager-db` schema is **not** reverted (4.8.4) |
| 9 | APISIX, APISIX Ingress Controller | Git | `git revert` |

### 4.2 Pre-upgrade gates (read-only, scriptable)

1. `make release-preflight RELEASE_REV=<sha>` passes (`PREFLIGHT PASS <sha>`) on a clean checkout of the **currently deployed/synced SHA** (the Applications' `status.sync.revision`), with `KUBECONFIG` pointing at the target cluster: it runs `make validate` on that tree and then `drift-live` with `--expect-revision <sha>` (no unauthorized drift, untracked-object check performed, automated prune/selfHeal intact) and finally the certificate and CA trust check (#47), fail closed on any error. Do **not** run it on the upgrade SHA before promotion: the Applications track `HEAD`, so the cluster is still at the old commit and the revision mismatch is reported as unauthorized drift. After promotion, once ArgoCD has synced, run it again with the upgrade SHA. Keep the evidence JSON and its `.meta.json` sidecar (cluster context/server) ([drift control](gitops-drift-control.md) 4.5).
2. All three Applications `Synced/Healthy`; no hook Job in `Failed` (G1).
3. **Recovery point exists**: with the Barman Cloud Plugin (postgres-main after D-BCP-3, manager-db) the ObjectStore's `status.serverRecoveryWindow.<server>` has a recent `lastSuccessfulBackupTime` and a `firstRecoverabilityPoint` (the plugin leaves the Cluster's fields empty); with in-tree Barman Cloud, the Cluster's `status.lastSuccessfulBackup` and `firstRecoverabilityPoint`. CNPG recovery needs a physical base backup; a WAL archive alone is not enough [S4b]. As of 2026-12-03 this gate passes for both `postgres-main` and `manager-db`: each has a plugin recovery window and passed `RESTORE_DRILL=1 tests/34` ([HA/DR objectives](ha-dr-objectives.md) 2.6). Re-check it before every upgrade; it is a point-in-time state.
4. k3s datastore snapshot taken on the version being left (k3s rollback of a minor version needs a snapshot taken on the older minor [S1b]); the datastore is embedded etcd since 2026-12-28 ([ADR-0017](adr/0017-k3s-embedded-etcd.md)): `k3s etcd-snapshot save` (not exercised here).
5. Compatibility check: the target versions appear in the lifecycle matrix (4.7) as supported, and the vendor release notes were read (ArgoCD, Strimzi, CNPG, Flink operator).
6. Stateful specifics: Kafka `min.insync.replicas` and topic replication known (L4/section 5), Flink job list and last checkpoint recorded (G2).

### 4.3 Maintenance windows and expected impact

Qualitative today; numeric windows are an owner decision. With the current singleton layout (L8: one replica for Postgres, SeaweedFS,
Trino coordinator, Keycloak, Lakekeeper, APISIX, Flink JobManager; Kafka has 3 brokers but replication factor 1) any restart of those workloads is a visible interruption, and `postgres-main-primary` allows 0 disruptions (L4), so a node drain stops at the PDB. An explicit window is therefore required for every step in 4.1 until an HA profile exists (see [HA/DR objectives](ha-dr-objectives.md)).

### 4.4 Rollback criteria and procedure

- **PostgreSQL 18 is fresh-install only (#757).** `postgres-main`, `manager-db` and every other CNPG Cluster now name a PostgreSQL 18.7 `imageName`. A Cluster whose PGDATA was initialised by PostgreSQL 17 cannot start on that image, and ArgoCD selfHeal applies the new `imageName` to any existing cluster as soon as the change reaches `main`. Existing clusters must be rebuilt (`vagrant destroy` / `up`) or upgraded by a `pg_upgrade` or dump/restore procedure, which this repository does not have yet. Do not sync this change onto a cluster with PostgreSQL 17 data you need.
- **Trigger (Proposed):** any of: Application not `Healthy` after the agreed settle time; any hook Job `Failed`; `tests/run-all.sh` failing; `make drift-live` exit 1; data-path check failing (rows still flowing Kafka to Iceberg, Trino query returns).
- **Stateless/Git-managed:** `git revert` of the upgrade commit and push; then hard refresh. Not `argocd app rollback` [S3]. Confirm the push happened (G5).
- **Stateful with schema migration (Lakekeeper, Airflow, Superset, OpenMetadata, Keycloak):** whether the migration is reversible is **not verified**; rollback = restore the pre-upgrade database checkpoint, then revert the image.
- **PostgreSQL:** minor upgrade is an image-tag change with CNPG rolling update [S4a]; major upgrades are logical dump/restore, logical replication or offline `pg_upgrade`, and CNPG strongly recommends a full backup first and a new base backup afterwards [S4c].
- **Kafka:** metadata-version upgrade cannot be assumed reversible (**no official recommendation** retrieved here; Strimzi documents the version ordering [S5]).
- **Flink:** with no checkpoint directory, `last-state`/`savepoint` upgrade modes are not usable [S6]; a runtime upgrade means resubmitting jobs (data replay from Kafka offsets is the only recovery).

### 4.5 Post-upgrade checks (add to the runbook)

1. Re-run the three gotcha probes: every restarted pod passed readiness; hook Jobs `Complete`; Flink `jobs/overview` shows all 3 jobs `RUNNING` (G1/G2).
2. Force the first dependency lookup after a pod restart (Lakekeeper JWKS fetch in logs) (G3).
3. `make drift-live`, then `bash tests/run-all.sh`.
4. A new CNPG base backup completes (gate 3 again).

### 4.6 Clean-cluster rehearsal (design only)

Provision a clean cluster at the previous tagged release, load the demo data, take a CNPG backup, apply the upgrade step by step from 4.1 through Git, run 4.5, then roll back using 4.4 and run 4.5 again; record timings (they become the numbers for 4.3). Provisioning uses the existing Vagrant flow; **not run in this lane**.

### 4.7 Lifecycle matrix

Proposed file `docs/lifecycle-matrix.md` (+ `-ko`): per component the current pin, the last tested pair, the supported upgrade jump, known-bad combinations with evidence, and rollback class. A new `make validate` check would compare its "current" column with `VERSIONS.md` (same pattern as `check-version-consistency.py`) so it cannot go stale.

### 4.8 Beluga Manager (domain-api, web, manager-db)

Scope: `manager-domain-api` and `manager-web` (Deployments in `platform-system`), their audit database `manager-db` (CNPG Cluster plus the `manager-db-migrate` hook Job) and the read-only `manager-live-reader` Roles, all rendered by the `beluga-platform` chart ([`manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml), [`manager-db.yaml`](../gitops/charts/beluga-platform/templates/manager-db.yaml), [`manager-db-backup.yaml`](../gitops/charts/beluga-platform/templates/manager-db-backup.yaml), [`manager-live-reader.yaml`](../gitops/charts/beluga-platform/templates/manager-live-reader.yaml)). This section is repository-derived and **Proposed**; no upgrade or rollback of the Manager was executed or measured live here. Follow-up for the open parts: [#675](https://github.com/dasomel/beluga/issues/675).

#### 4.8.1 How the Manager images are pinned and published

| Fact | Evidence |
|---|---|
| Both images are pinned in the chart as `ghcr.io/dasomel/beluga-manager-{domain-api,web}:sha-<40-char commit SHA>@sha256:<index digest>`; the chart has no `imagePullPolicy` for them, so the Kubernetes default applies | [`manager.yaml:100`](../gitops/charts/beluga-platform/templates/manager.yaml#L100) (domain-api), [`:414`](../gitops/charts/beluga-platform/templates/manager.yaml#L414) (web) |
| The same two references are rows in `VERSIONS.md`; `make validate` fails when a rendered image differs from the row's tag or digest, so the chart pin and the `VERSIONS.md` row must change in the same commit | [`VERSIONS.md:52-53`](../VERSIONS.md#L52-L53), [`check-version-consistency.py:76-98`](../scripts/ci/check-version-consistency.py#L76-L98) |
| Images are built and published by `manager-images.yml` on push to `main` (paths `manager/**`) and manual runs on `main`. The only tag is `sha-<commit SHA>` (no `latest`); a merge job combines the amd64 and arm64 builds into one index and its summary prints the `digest (pin charts by this)` line, which is the digest the chart must pin. PRs build without pushing | [`manager-images.yml:1-22`](../.github/workflows/manager-images.yml#L1-L22), [`manager/docs/development.md`](../manager/docs/development.md) section "Container Images (GHCR)" |
| Compiler and chart ship from one repository, so a Manager change and its chart pin can land in one PR | [ADR-0005](adr/0005-consolidate-beluga-manager-into-monorepo.md) |
| `beluga-platform` is synced by ArgoCD with `automated: {prune: true, selfHeal: true}` from `targetRevision: HEAD` | [`beluga-platform.yaml:6-26`](../gitops/apps/beluga-platform.yaml#L6-L26) |
| Some chart switches require a minimum Manager image: `managerCatalogReader` needs the image built from `ea27200` or later, `managerQueryHistory` needs `d4ea6bf` or later (an older pin fails startup with "BELUGA_TRINO_TOKEN_FILE or BELUGA_TRINO_TOKEN is required"). `managerQualityReader` needs `ebe35f4` or later; an older one starts and shows no test results | [`values.yaml:140-166`](../gitops/charts/beluga-platform/values.yaml#L140-L166) |

#### 4.8.2 Upgrade procedure (Proposed)

1. Pre-gates from 4.2: all Applications `Synced/Healthy`, no hook Job `Failed`, and a recent `manager-db` recovery point (the `manager-db-backups` ObjectStore reports a recovery window; gate 3).
2. Take the new image from a successful `manager-images.yml` run on `main`: the commit SHA for the tag and the merged index digest from the job summary. Do not pin by tag alone.
3. In one commit change the tag and digest in `manager.yaml` (domain-api line 100 and/or web line 414) and in the matching `VERSIONS.md` rows. If the new Manager build needs a chart switch (see the last row of 4.8.1) or a new migration file, include it in the same commit.
4. Run `make validate` (version-consistency drift check) before pushing; open a PR through the normal independent-review gate, merge, and let ArgoCD sync. A change that was not pushed is reverted by `selfHeal` (G5).
5. Verify the new image is the one running (4.8.3).

Impact: both Deployments have `replicas: 1` ([`manager.yaml:74`](../gitops/charts/beluga-platform/templates/manager.yaml#L74), [`:366`](../gitops/charts/beluga-platform/templates/manager.yaml#L366)), so a pin change is a short interruption of the Manager console/API (a rolling update still replaces the single pod; whether the surge pod becomes ready first was **not verified live**). No `strategy` is set, so the Kubernetes default applies.

#### 4.8.3 Verification that the new image is running (Proposed)

1. `kubectl -n argocd get applications beluga-platform` is `Synced/Healthy` at the commit that carries the pin.
2. `kubectl -n platform-system rollout status deploy/manager-domain-api deploy/manager-web` completes (the readiness probes are defined at [`manager.yaml:276`](../gitops/charts/beluga-platform/templates/manager.yaml#L276) and [`:431`](../gitops/charts/beluga-platform/templates/manager.yaml#L431)).
3. Compare the digest that was pulled with the pin: each running container reports `status.containerStatuses[].imageID` (observable after the fact, see [image provenance policy](image-provenance-sbom-policy.md)). The `sha256:` in `imageID` must equal the `@sha256:` in the chart pin and in `VERSIONS.md`. Use `kubectl -n platform-system get pods -l app=manager-domain-api -o jsonpath='{.items[*].status.containerStatuses[*].imageID}'` and the same with `app=manager-web` (the pod labels are `app: manager-domain-api` at [`manager.yaml:81`](../gitops/charts/beluga-platform/templates/manager.yaml#L81) and `app: manager-web` at [`:373`](../gitops/charts/beluga-platform/templates/manager.yaml#L373); the commands themselves were **not run**).
4. Reach the real entry point (`manager.<baseDomain>` through the gateway) as well as the Service, per the repository rule for gateway and auth changes.
5. After the `manager-db-migrate` hook Job completes (4.8.4), run `make drift-live` and `bash tests/run-all.sh` as in 4.5.

#### 4.8.4 Database and migrations

- Schema source: `gitops/charts/beluga-platform/files/manager-db/migrations/NNNN_*.sql`. Two files exist today: `0001_sso_change.sql` and `0002_alerts.sql`. There are no down or rollback scripts.
- The `manager-db-migrate` Job is an ArgoCD `Sync` hook (`hook-delete-policy: BeforeHookCreation`, sync-wave `5`, `backoffLimit: 6`) that applies every file in lexical order with `psql -v ON_ERROR_STOP=1` as the owner role on **every sync**, not only on image changes. Each file must be re-runnable; the two existing files use `CREATE TABLE/INDEX IF NOT EXISTS` and guarded statements ([`manager-db.yaml:133-265`](../gitops/charts/beluga-platform/templates/manager-db.yaml#L133-L265), the header comment at `:1-5`, and the files themselves). The mechanism has no applied-migrations table: it is "re-apply everything", so it is **forward-only and additive by convention**.
- Consequence for rollback: reverting a pin commit that also added a migration file removes the file from the ConfigMap but does **not** undo what was already applied. Whether an older Manager image tolerates a newer schema is **not verified**; an additive `CREATE ... IF NOT EXISTS` normally leaves older code working, but that is an inference, not a test.
- Ordering: the Deployments carry no sync-wave annotation and the migration is a wave-5 hook, so by annotation the new Deployment is applied before the migration runs. A new Manager image that needs a new migration can therefore start before its table exists (inference from annotations, **not verified live**); the hook's own retry loop waits for the `manager_writer` role, not for the Deployment.
- Recovery point: `manager-db` is backed up through the Barman Cloud Plugin into `beluga-manager-db-backups` when `managerDb.backup.enabled` is true (default) ([`manager-db-backup.yaml`](../gitops/charts/beluga-platform/templates/manager-db-backup.yaml), [`values.yaml:155-170`](../gitops/charts/beluga-platform/values.yaml#L155-L170)); check the recovery window before any Manager upgrade that adds or changes a migration (gate 3 in 4.2).
- `manager-db` is the audit database: `sso_change_event` is insert/select only for `manager_writer`, so a restore from backup rolls the audit trail back too. The database image (`ghcr.io/cloudnative-pg/postgresql:18.7-system-trixie`) is a separate pin and follows the PostgreSQL rules in 4.4, not this section.

#### 4.8.5 Rollback procedure (Proposed)

- **Trigger:** the criteria in 4.4 plus: `manager-domain-api` or `manager-web` not ready after the settle time, the `imageID` check in 4.8.3 fails, or `manager-db-migrate` is `Failed`.
- **Images:** `git revert` the pin commit (chart pin and `VERSIONS.md` rows together), push, let `beluga-platform` sync, then hard refresh if needed. Not `argocd app rollback` (automated sync forbids it [S3]). Re-run 4.8.3 against the previous digest.
- **Do not roll the image behind a switch:** if the reverted pin is older than `ea27200` (`managerCatalogReader`) or `d4ea6bf` (`managerQueryHistory`), revert or disable that switch in the same commit (4.8.1 last row), otherwise the old image fails at startup.
- **Schema:** nothing to revert for an image-only change. If a migration was added, see 4.8.4: the schema stays at the newer version; restoring `manager-db` from the pre-upgrade recovery point is the only documented path back and also discards audit rows written since (restore procedure: [HA/DR objectives](ha-dr-objectives.md)).
- **Stuck sync:** a failed `manager-db-migrate` hook can pin the Application on an old hook revision (G5); fix forward through Git rather than editing live objects.

#### 4.8.6 Air-gap and image mirroring

- The Manager images are referenced by **absolute** `ghcr.io/dasomel/...@sha256:...` strings inside the two Deployment templates. The `beluga-platform` chart exposes **no** registry, repository or image-tag value for them (`values.yaml` has no `registry`/`repository` key, and `manager.yaml` has no `.Values` reference in the two `image:` lines). Only `managerCatalogReader`, `managerQueryHistory` and `managerDb` switches exist ([`values.yaml:140-170`](../gitops/charts/beluga-platform/values.yaml#L140-L170)). The chart also sets no `imagePullSecrets` for them. `manager/docs/development.md` records that the owner must set the GHCR package visibility to public after the first publish (manual step); the current visibility is not verified.
- What is possible today without a new chart value: mirror each image **by digest** (the index, so both architectures and the attestations come along, for example with `docker buildx imagetools create` or `crane copy`, which this repository does not ship or test) into the private registry, confirm the mirrored digest equals the pinned one, then change the `image:` reference in `manager.yaml` (lines 100 and 414) and the `VERSIONS.md` rows to the mirror host with the same `@sha256`. A digest is content-addressed, so the node verifies the same content as before ([image provenance policy](image-provenance-sbom-policy.md)). The `VERSIONS.md` rows and the chart must change together (4.8.1). The external-endpoint inventory ([external-dependencies](external-dependencies.md)) requires every baseline host to be listed, so a new registry host probably needs an inventory change too (not verified). **Not run here**; whether `check-version-consistency.py` and the inventory gate accept a non-`ghcr.io` repository for these rows was not tested.
- The Manager's other egress is not removed by mirroring: `manager-domain-api` also reaches `api.github.com` (per the network-policy comment at [`values.yaml:47-48`](../gitops/charts/beluga-platform/values.yaml#L47-L48)), so a fully offline cluster is a separate question. A chart-level registry override is the follow-up in [#675](https://github.com/dasomel/beluga/issues/675); this document does not add one.

---

## 5. Verification and test ideas

| Idea | Acceptance signal |
|---|---|
| `scripts/ops/preupgrade-check.sh` (read-only; JSON report) | exit non-zero while no recent CNPG recovery point exists (reproduces L3) |
| Matrix freshness check in `make validate` | fails when `VERSIONS.md` changes without a matrix row change |
| Rehearsal job (manual, documented) | upgrade and rollback each end with 4.5 green |
| Fault drill: delete the Flink JobManager pod | documents job loss and the resubmission path (confirms G1/G2) |

---

## 6. Owner decisions remaining

| # | Decision | Recommendation (basis) |
|---|---|---|
| D1 | Maintenance window length/frequency and tolerated outage per step | Start with an explicit announced window for every step while workloads are singletons (L4) |
| D2 | Supported version-jump policy | One minor version at a time for k3s and ArgoCD [S1][S3]; no official statement for the rest |
| D3 | Where the compatibility matrix lives | New `docs/lifecycle-matrix.md` with a validate check (4.7) |
| D4 | Rehearsal environment size and cadence | Per release, full 4-VM profile; cheaper alternatives need owner input |
| D5 | Should operators/ArgoCD move under GitOps | Defer; first document the bootstrap-rerun path |
| D6 | Pin the k3s patch version instead of the channel | **Decided 2026-12-01 (owner-approved recommended option): pinned to `v1.36.6+k3s1`, D-UPS-7.** Patch updates now need an explicit version bump, in one change: `K3S_VERSION` and the three release URLs in `scripts/cluster/02-k8s-init.sh`, their three entries in `configs/upstream-artifacts.sha256`, the egress probe URL in `csp/kakao-cloud/scripts/kakao-up.sh`, and the `VERSIONS.md` rows Kubernetes (`vX.Y.Z (k3s <tag>)`), k3s installer script and k3s binary. `scripts/ci/check-upstream-artifacts.py` fails if any of them disagrees with the lock |
| D7 | Accept downtime for singleton stateful upgrades | Yes for the learning profile; revisit with the HA profile |

---

## 7. Follow-up implementation tasks (ordered, small)

| # | Task | Acceptance test idea |
|---|---|---|
| T1 | Make CNPG scheduled backups and WAL archiving succeed; start with the diagnosis steps in [HA/DR objectives](ha-dr-objectives.md) T1 (the backups hang, WAL archiving fails with `CreateBucket` AccessDenied) | `lastSuccessfulBackup` populated within 24 h |
| T2 | Add `docs/lifecycle-matrix.md` and validate check | check fails on a deliberate mismatch |
| T3 | Write `scripts/ops/preupgrade-check.sh` | fails on L3 state, passes after T1 |
| T4 | Write `scripts/ops/postupgrade-check.sh` (4.5) | detects a deleted Flink job |
| T5 | Pin k3s patch (D6) | node versions equal the pin |
| T6 | Rehearsal runbook with recorded timings | one upgrade+rollback evidence file |

---

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | k3s manual upgrade: https://docs.k3s.io/upgrades/manual (servers first, one at a time; do not skip minor versions) |
| S1b | k3s rollback: https://docs.k3s.io/upgrades/roll-back (needs a snapshot from the older version) |
| S2 | Kubernetes version skew policy: https://kubernetes.io/releases/version-skew-policy/ |
| S3 | ArgoCD upgrade overview https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/overview/ ; automated sync https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/ ("Rollback cannot be performed against an application with automated sync enabled") |
| S4 | CloudNativePG 1.30: (a) rolling updates https://cloudnative-pg.io/docs/1.30/rolling_update ; (b) backup https://cloudnative-pg.io/docs/1.30/backup ; (c) PostgreSQL upgrades https://cloudnative-pg.io/docs/1.30/postgres_upgrades |
| S5 | Strimzi deploying guide, upgrades: https://strimzi.io/docs/operators/latest/deploying#assembly-upgrade-str |
| S6 | Flink Kubernetes Operator 1.15 job management: https://nightlies.apache.org/flink/flink-kubernetes-operator-docs-release-1.15/docs/custom-resource/job-management/ |
| S7 | Flink 1.20 HA overview: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/ha/overview/ |

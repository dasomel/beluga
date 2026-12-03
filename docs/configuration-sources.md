# Authoritative Configuration Sources and Drift Boundaries

English | [한국어](configuration-sources-ko.md)

This document establishes the configuration baseline for the Beluga data platform, fulfilling Criterion 1 of [Issue #39](https://github.com/dasomel/beluga/issues/39) ("Authoritative configuration sources are documented"). Criteria 2, 3 and 5 are met only within the scope of `make drift-live` (section 4); criterion 4 (repeatable reconciliation procedure) stays open pending an owner decision.

---

## 1. Single Sources of Truth (Authoritative Configuration)

All deployable infrastructure, application parameters, images, and access control policies originate from declarative files tracked in Git. No manual or imperative mutation is authoritative.

| Domain | Authoritative File(s) | Description & Scope | Verification / Consumers |
|---|---|---|---|
| **Cluster & Network Sizing** | [`configs/cluster.env`](../configs/cluster.env) | Master/worker node IPs (`192.168.77.x`), RAM profile sizing (`BELUGA_PROFILE=64`), VM provider, MetalLB address pool (`192.168.77.200-220`), APISIX LB IP (`192.168.77.200`), and `*.local.beluga.internal` domain registry. | Sourced by `Vagrantfile`, `scripts/up.sh`, node provisioning scripts (`scripts/cluster/`), and `scripts/gitops/01-argocd-bootstrap.sh`. |
| **Component & Image Versions** | [`VERSIONS.md`](../VERSIONS.md) | Canonical versions, image tags (`repo:tag`), and software licenses for all 31 infrastructure, data platform, operator, and utility images. | Enforced by [`scripts/ci/check-version-consistency.py`](../scripts/ci/check-version-consistency.py) (fails if Helm template image tags drift from `VERSIONS.md`) and [`scripts/ci/check-license-policy.py`](../scripts/ci/check-license-policy.py). |
| **Platform Helm Values** | [`gitops/charts/beluga-platform/values.yaml`](../gitops/charts/beluga-platform/values.yaml) | Base domain (`local.beluga.internal`; Kakao Cloud overrides it with [`gitops/values/domain-kakao.yaml`](../gitops/values/domain-kakao.yaml) = `kakao.beluga.internal`), APISIX load balancer IP, cert-manager enabled status/version, and Prometheus/Grafana ports. | Rendered by `helm template gitops/charts/beluga-platform`; managed by ArgoCD `beluga-platform`. |
| **Data Stack Helm Values** | [`gitops/charts/beluga-data/values.yaml`](../gitops/charts/beluga-data/values.yaml) | Base domain, SeaweedFS port/image, CNPG Postgres version/database names (`shop`, `beluga_meta`), Strimzi Kafka replicas/ports/auth flags, Lakekeeper port and OpenFGA authorization toggle/endpoint, Flink memory sizing, Trino heap/port, Airflow executor, and Superset port. | Rendered by `helm template gitops/charts/beluga-data`; managed by ArgoCD `beluga-data`. |
| **GitOps Applications** | [`gitops/apps/app-of-apps.yaml`](../gitops/apps/app-of-apps.yaml)<br>[`gitops/apps/beluga-platform.yaml`](../gitops/apps/beluga-platform.yaml)<br>[`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml) | ArgoCD Application definitions specifying Git repo URL, branch (`HEAD`), chart path, target destination namespaces, server-side apply, automated prune, and `selfHeal: true`. | Validated by [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py); bootstrapped by [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh). |
| **Declarative Access Policies** | [`policies/catalog.yaml`](../policies/catalog.yaml)<br>[`policies/groups.yaml`](../policies/groups.yaml)<br>[`policies/resources.yaml`](../policies/resources.yaml)<br>[`policies/roles.yaml`](../policies/roles.yaml)<br>[`policies/logins.yaml`](../policies/logins.yaml) | Declarative definitions of data catalogs, user groups (`admins`, `engineers`, `analysts`), schemas/tables, role permissions, and the D20 PostgreSQL LDAP login accounts (`logins.yaml`, [ADR-0013](adr/0013-postgres-db-roles-epilogue-ownership.md)). | Syntax validated by [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py); compiled by external policy compiler into runtime artifacts. |

### Compiled Policy Outputs and Generation Seam

The declarative YAML in [`policies/`](../policies/) is never consumed directly by query engines or databases; instead, it is compiled into service-native formats by the in-repo control plane [`manager/`](../manager/) via its CLI compiler `policyctl` (`cd manager && npm run policyctl -- compile ../policies --out <dir>`):

1. **Trino OPA Rego**: Compiled into [`gitops/charts/beluga-platform/files/opa/trino.rego`](../gitops/charts/beluga-platform/files/opa/trino.rego) (package `trino`). Enforces query authorization rules at the OPA sidecar.
2. **Keycloak Roles & LDAP Seam**: Compiled into `keycloak.json` (realm roles and group memberships). Checked against the LDAP schema and group CNs declared in [`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml).
3. **PostgreSQL Roles DDL**: Compiled into the **Generated Body** of [`gitops/charts/beluga-data/files/db-roles.sql`](../gitops/charts/beluga-data/files/db-roles.sql) (between `-- BEGIN GENERATED BODY` and `-- END GENERATED BODY`). This body defines NOLOGIN roles (`admins`, `engineers`, `analysts`, ...), role inheritance (`engineers` -> `admins`, `analysts` -> `engineers`), explicit schema/table/sequence `GRANT`s, and, from `policies/logins.yaml`, the D20 LDAP login accounts (`beluga-analyst`, `beluga-engineer`, `beluga-admin`), their role memberships and `CONNECT` on `shop`. Only the Prelude (`\set ON_ERROR_STOP on`) and a pinned Epilogue are hand-maintained: E1 bootstrap wiring (`GRANT admins TO beluga_admin`, `GRANT ALL PRIVILEGES ON DATABASE shop TO admins`) and E2 one-time legacy role cleanup ([ADR-0013](adr/0013-postgres-db-roles-epilogue-ownership.md)).

The integrity of this compilation boundary is validated by [`tests/14-policy-compiler-seam.sh`](../tests/14-policy-compiler-seam.sh) in `make validate`.

---

The Manager domain API reads live Flink state through `BELUGA_FLINK_REST_URL=http://flink-cluster-rest.streaming.svc.cluster.local:8081` in [`manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml). The adapter accepts HTTP/HTTPS bare origins without credentials, path, query, or fragment. No NetworkPolicy is added for this path: `streaming` has none (documented baseline exception) and a policy selecting the Flink pods would also isolate TaskManager↔JobManager RPC, the operator and the UI route; the explicit allow belongs with the `streaming` default-deny (#125 T-011/T-015). `platform-system` has no egress NetworkPolicy; adding one would require preserving GitHub, JWKS, audit DB, Kubernetes API, and `flink-cluster-rest.streaming.svc.cluster.local:8081` paths.

## 2. Expected Runtime-Generated State (Deviations from Git)

Certain cluster state is dynamically generated at runtime or defaulted by Kubernetes controllers. This state is expected to differ from Git and must not be flagged as unauthorized drift:

### A. Bootstrap and Workload Credentials
- **Zero-Secret Invariant**: In accordance with [SECURITY.md](../SECURITY.md), no plaintext passwords or secret keys are committed to Git. Helm values defaults contain only placeholder strings (`SET-AT-BOOTSTRAP`).
- **Bootstrap Generation**: [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh) generates random 16-byte hex tokens via `openssl rand -hex 16` and populates the root `beluga-credentials` Secret in the `platform-system` namespace.
- **Derived Namespace Secrets**: `01-argocd-bootstrap.sh` projects credentials into workload namespaces as unmanaged Secrets (`postgres-admin-credential`, `openfga-db-credential`, `openfga-authn-credential`, `keycloak-admin-credential`, `keycloak-db-credential`, `trino-keystore-password`, `ldap-admin-credential`, `ldap-reader-credential`, `trino-ldap-service-credential`, `keycloak-user-passwords`, `keycloak-client-secrets`,
  `keycloak-dbt-client-secret` (`iam` and `analytics` only), `keycloak-maintenance-client-secret` (`iam` and `analytics` only; key `maintenance`), `keycloak-flink-client-secret`, `keycloak-lakekeeper-admin-secret`, `superset-credential`, `apisix-admin-credential`, `victoria-metrics-admin-credential`, `trino-internal-shared-secret`, `seaweedfs-s3-credentials`, `postgres-backup-s3-credential`, `airflow-s3-log-credential`). Workload charts reference these via `secretKeyRef`. Flink's OAuth credential is currently substituted into generated SQL files in the submit Job's ephemeral volume; this deployment has no verified SQL/catalog Secret indirection, so the credential can be present in that Job's pod filesystem. Lakekeeper's non-revocable instance admin credential is limited to `iam` and `lakehouse`; human admins receive project roles after bootstrap. Because these Secrets are created outside ArgoCD, ArgoCD's `selfHeal` does not attempt to prune or revert them.
- **Manager audit DB (ADR-0009 rollout 3)**: [`gitops/charts/beluga-platform/templates/manager-db.yaml`](../gitops/charts/beluga-platform/templates/manager-db.yaml) declares the dedicated CNPG `Cluster` `manager-db` (`platform-system`, no backup section yet) and the `manager-db-migrate` hook Job that applies [`files/manager-db/migrations/*.sql`](../gitops/charts/beluga-platform/files/manager-db/migrations/) in lexical order as `manager_owner`. The role passwords live only in the bootstrap-created Secrets `manager-db-owner` / `manager-db-writer` (`kubernetes.io/basic-auth`, label `cnpg.io/reload`), created idempotently by `01-argocd-bootstrap.sh` (existing clusters: `--manager-db-secrets-only`). CNPG generates the CA Secret `manager-db-ca`; `manager-domain-api` connects as `manager_writer` over verified TLS. Contract check: `scripts/ci/check-manager-db.py`; live check: `tests/23-manager-audit-db.sh`.
- **Airflow remote task logs (D-AIRFLOW-RLOG-1)**: `airflow.remoteLogging` in [`values.yaml`](../gitops/charts/beluga-data/values.yaml) (on in every profile) sends finished task logs to `s3://airflow-logs/logs` on SeaweedFS. The key pair lives only in the bootstrap-created Secret `orchestration/airflow-s3-log-credential` (`access-key`, `secret-key`; kept as `seaweedfs-airflow-log-*` in `beluga-credentials` and merged into `storage/seaweedfs-s3-credentials` for the `airflow-log-service` identity), created idempotently by `01-argocd-bootstrap.sh` (existing clusters: `--airflow-log-secrets-only`); the Airflow container assembles connection `beluga_s3_logs` from it at start. Contract check: `tests/test_airflow_remote_logging.py`; live check: `tests/38-airflow-remote-logging.sh`; [runbook](runbooks/airflow-remote-logging.md).
- **Orchestration network policy (D-NP-ORCH-1/2, #125 T-011/T-015)**: [`07b-orchestration-network-policy.yaml`](../gitops/charts/beluga-data/templates/07b-orchestration-network-policy.yaml) puts `orchestration` under a namespace-wide default-deny (Ingress+Egress, sync-wave -2) after its allows (sync-wave -3): DNS to `kube-system` `kube-dns`; ingress to `app=airflow` on 8080 from `platform-system` `app=apisix` only; egress from `app=airflow` to `database` `postgres-main` 5432, `platform-system` `app=apisix` 443 (Keycloak through `sso.<baseDomain>`, the gateway hairpin) and, with `airflow.remoteLogging.enabled`, `storage` `app=seaweedfs` on the S3 port; a `CiliumNetworkPolicy` `toEntities: [kube-apiserver]` (6443/443) for the KubernetesPodOperator. The Airflow start installs its lock with `--no-index` (all pinned packages are already in the image), so there is no package-index allow. Contract check: `tests/test_orchestration_netpol.py`; live check: `tests/39-orchestration-netpol.sh`; [runbook](runbooks/orchestration-network-policy.md).
- **Alertmanager portal receiver (ADR-0011 D-ALERT-34)**: `observability.alertmanager.portal` in [`values.yaml`](../gitops/charts/beluga-platform/values.yaml) (on since the Manager image pin to main `2f3ed0d`) wires Alertmanager to the Manager intake. URL and bearer token live only in the bootstrap-created Secret `alertmanager-portal-receiver` (`url`, `token`; the token is kept as `alertmanager-portal-token` in `beluga-credentials`), created idempotently by `01-argocd-bootstrap.sh` (existing clusters: `--alert-receiver-secrets-only`). Alertmanager mounts both keys, `manager-domain-api` only `token`. Contract check: `scripts/ci/check-alerting-pipeline.py`, `tests/test_alertmanager_portal_receiver.py`; live check: `tests/31-alerting-pipeline.sh`; [runbook](runbooks/alertmanager-portal-receiver.md).
- **Manager GitHub writer and ArgoCD reader (ADR-0009 rollout 4)**: [`gitops/charts/beluga-platform/templates/manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml) gives `manager-domain-api` the ServiceAccount `manager-domain-api` (token not auto-mounted; a projected `kube-api` volume carries it), the get-only Role/RoleBinding `manager-argocd-app-reader` in `argocd` (`resourceNames` `beluga-platform`, `beluga-data`), and reads the GitHub App from the **owner-created** Secret `manager-github-app` (`app-id`, `installation-id`, `private-key.pem`; optional, never in Git, not created by bootstrap). Without the Secret the writer stays off (503 `GIT_WRITER_UNCONFIGURED`) and no reconciler runs. Creation command and ruleset guidance: [ADR-0009](../manager/docs/adr/0009-sso-change-requests-via-git-pr.md) Owner manual tasks; add it to the Kakao redeploy checklist ([`csp/kakao-cloud/README.md`](../csp/kakao-cloud/README.md)). Contract check: `scripts/ci/check-manager-github.py`; live check: `tests/25-manager-sso-github.sh`.

### B. Operator-Generated Secrets, Certificates, and Backup Configurations
- **cert-manager**: In [`gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml), [`gitops/charts/beluga-platform/templates/apisix-gateway.yaml`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml), [`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml), and [`gitops/charts/beluga-data/templates/06-trino.yaml`](../gitops/charts/beluga-data/templates/06-trino.yaml), `Certificate` custom resources trigger `cert-manager` to issue dynamic X.509 certificates and write TLS Secrets (`beluga-internal-ca-secret`, `apisix-gateway-tls-secret`, `openldap-tls-secret`, `trino-coordinator-tls-secret`). These Secret payloads (`tls.crt`, `tls.key`, `ca.crt`, `keystore.p12`) are generated at runtime by the PKI controller.
- **CloudNativePG (CNPG) & Backups (Issue #46)**: In [`gitops/charts/beluga-data/templates/02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml), the `Cluster` resource `postgres-main` manages its own internal credentials and certificates. CNPG automatically generates and rotates operational Secrets (`postgres-main-app`, `postgres-main-superuser`, `postgres-main-ca`, `postgres-main-server`) at runtime. Furthermore, `02-cnpg.yaml` declares a Barman Cloud Plugin `ObjectStore` (`postgres-main-backups`, D-BCP-3; it replaced the deprecated in-tree `spec.backup.barmanObjectStore`) targeting SeaweedFS S3 (`http://seaweedfs-s3.storage.svc.cluster.local:8333`) with a 30-day retention policy (`spec.retentionPolicy: "30d"`) and continuous WAL archiving (`wal.compression: gzip`) enabling Point-in-Time Recovery (PITR), the plugin as the Cluster's WAL archiver (`spec.plugins`), and a companion `ScheduledBackup` resource (`postgres-main-backup`, `method: plugin`) with a daily cron schedule (`0 0 2 * * *`) and `backupOwnerReference: self`.
  - **What this DOES cover**: Declarative backup schedule, retention policy, S3 credentials sourced via `secretKeyRef` (preventing plaintext leak), continuous WAL archiving for PITR, and fail-closed static validation via [`scripts/ci/check-postgres-backup-config.py`](../scripts/ci/check-postgres-backup-config.py).
  - **What this explicitly DOES NOT cover (Live Cluster Scope)**: SeaweedFS bucket immutability / WORM / S3 Object Lock (while SeaweedFS implements S3 Object Lock APIs, strict enforcement and compliance mode in deployment version 3.86 remains unverified in this repository without live cluster testing); restore-test verification evidence; and administrative privilege separation between backup operational roles and the Cluster's own credentials. These require an active cluster environment and are tracked as subsequent operational follow-ups under Issue #46.

### C. Kubernetes API Server Defaulting (Ignored Differences)
- **SeaweedFS StatefulSet `volumeClaimTemplates`**: The Kubernetes API server mutates `spec.volumeClaimTemplates` by injecting default fields (`apiVersion`, `kind`, `spec.volumeMode: Filesystem`, `status: {phase: Pending}`). Under ArgoCD Server-Side Apply (SSA), these API defaults previously produced permanent `OutOfSync` status and endless self-healing loops.
- **Explicit Exemption**: [`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml) declares `syncOptions: [- RespectIgnoreDifferences=true]` and filters these specific fields via `jqPathExpressions` under `ignoreDifferences`.

### D. Sync-Time Idempotent Mutation Jobs
ArgoCD sync hooks execute one-off mutating Jobs that configure downstream state using generated credentials:
- `db-roles-setup` ([`gitops/charts/beluga-data/templates/02c-db-roles.yaml`](../gitops/charts/beluga-data/templates/02c-db-roles.yaml)): Applies `db-roles.sql` to PostgreSQL upon each sync.
- `openldap-init` ([`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml)): Seeds LDAP service accounts and groups.
- `keycloak-clients` & `keycloak-users` ([`gitops/charts/beluga-platform/templates/keycloak.yaml`](../gitops/charts/beluga-platform/templates/keycloak.yaml)): Reconciles client secrets and user passwords via Keycloak REST API.
- `superset-dashboard-import` ([`gitops/charts/beluga-data/templates/08-superset.yaml`](../gitops/charts/beluga-data/templates/08-superset.yaml)): Synchronizes data sources and dashboards.
- `flink-sql-submit` ([`gitops/charts/beluga-data/templates/05-flink.yaml`](../gitops/charts/beluga-data/templates/05-flink.yaml)): Checks running Flink jobs via REST API before submission to ensure idempotent re-execution without duplicate running pipelines ([`tests/13-flink-sql-idempotent.sh`](../tests/13-flink-sql-idempotent.sh)).

Issue #404: full sync runs hooks, but hook resources are excluded from the ArgoCD
diff, so a hook-only commit previously left the app Synced and never triggered
auto-sync. Both charts now track each rendered hook's SHA-256 in the regular
`beluga-platform-hook-revision` (`platform-system`) / `beluga-data-hook-revision`
(`storage`) ConfigMap, including Kakao Applications. Named templates emit and hash
the same manifest; values, annotations and `.Files.Get` content participate.
Checksums use canonical JSON (`fromYaml | toJson`), ignoring YAML comments and
formatting. `scripts/ci/check-hook-revisions.py` checks every rendered hook across
profiles and tests sensitivity. Existing hook names, waves, delete policies and
Application sync policies stay unchanged. Never patch Application `operation`
while automated sync may be in flight: mixed partial sync skips hooks. Use refresh
only, then verify hook results; see the [CDC runbook](runbooks/cdc-slot-wal-retention.md).

---

## 3. How Existing Checks Detect Drift Today

Beluga employs a two-tier drift detection model: static preflight validation (offline, run via `make validate` in CI) and live runtime reconciliation (continuous, enforced by ArgoCD).

### Tier 1: Static Preflight Drift Checks (`make validate`)

| Check | Script / Tool | What It Proves & Drift Detected |
|---|---|---|
| **Version Drift** | [`scripts/ci/check-version-consistency.py`](../scripts/ci/check-version-consistency.py) | Renders `beluga-platform` and `beluga-data` charts, then scans all image tags. Fails if any deployed container image differs from the canonical version pinned in [`VERSIONS.md`](../VERSIONS.md). |
| **Policy Compiler Seam Drift** | [`tests/14-policy-compiler-seam.sh`](../tests/14-policy-compiler-seam.sh) | (1) Validates YAML syntax of [`policies/*.yaml`](../policies/).<br>(2) Verifies package declarations in [`gitops/charts/beluga-platform/files/opa/trino.rego`](../gitops/charts/beluga-platform/files/opa/trino.rego).<br>(3) When `manager/` and npm are present, recompiles `policies/` with `policyctl` and asserts 0 diff against committed `trino.rego`; outside CI it only warns and skips this step if they are missing, while CI (`CI=true` / `REQUIRE_POLICY_SEAM_LIVE=1`) fails closed.<br>(4) Verifies Keycloak group and realm-role mappings against LDAP seed LDIFs and init scripts in `openldap.yaml`.<br>(5) Asserts byte-level 0 diff between compiled `roles.sql` and the Generated Body in [`gitops/charts/beluga-data/files/db-roles.sql`](../gitops/charts/beluga-data/files/db-roles.sql).<br>(6) Rejects forbidden SQL patterns (`REVOKE`, `ALTER DEFAULT PRIVILEGES`) in the generated body to preserve default-deny invariants.<br>(7) Executes negative self-tests verifying that tampered rules or SQL trigger hard test failures.<br>(8) Pins the hand-maintained Prelude and Epilogue of `db-roles.sql` as exact normalized text (comment lines ignored; ADR-0013 E1 statements and the E2 cleanup block), so any added, removed or changed statement fails, whether a grant the compiler could generate, a widened E1 grant, or an `ALTER ROLE`/`EXECUTE`/`DROP OWNED`/`REVOKE` inside E2; with its own negative self-tests. |
| **YAML Syntax Integrity** | [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py) | Validates structural YAML syntax across `policies/` and `gitops/apps/`. |
| **License Compliance** | [`scripts/ci/check-license-policy.py`](../scripts/ci/check-license-policy.py) | Checks every component in `VERSIONS.md` against approved open-source license policies. |
| **License Change Review** | [`scripts/ci/check-license-change.py`](../scripts/ci/check-license-change.py) | With `--base-ref <git-ref>` or `--base-file <path>`, rejects changed/new license cells unless `license_change_reviews` in `policies/license-policy.yaml` records the exact component and new license with reviewer and rationale. `make validate` forwards `LICENSE_BASE_REF` when set (CI sets it to `origin/<base>` on pull requests); without it the comparison is reported as skipped. |
| **Plaintext Identity Leakage** | [`tests/11-identity-plaintext-preflight.sh`](../tests/11-identity-plaintext-preflight.sh) | Renders all templates and ensures no plaintext identity endpoints (e.g., non-TLS Keycloak or LDAP URLs) exist in deployed configurations. |
| **TLS Certificate Inventory** | [`scripts/ci/check-certificate-inventory.py`](../scripts/ci/check-certificate-inventory.py) | Parses rendered Certificate resources to verify certificate durations, renewal windows, and DNS names. |
| **CI Parity & Dependencies** | [`scripts/ci/check-ci-stage-parity.py`](../scripts/ci/check-ci-stage-parity.py)<br>[`scripts/ci/check-dependency-integrity.py`](../scripts/ci/check-dependency-integrity.py) | Asserts Makefile targets, GitHub Actions workflow steps, and documented CI stages remain in parity, and verifies pinned package hashes. |
| **Flink DDL Idempotency** | [`tests/13-flink-sql-idempotent.sh`](../tests/13-flink-sql-idempotent.sh) | Ensures Flink SQL files use safe idempotent DDL and unique `pipeline.name` identifiers. |
| **PostgreSQL Backup Configuration** | [`scripts/ci/check-postgres-backup-config.py`](../scripts/ci/check-postgres-backup-config.py) | Asserts that CNPG `postgres-main` archives through the Barman Cloud Plugin ObjectStore (no in-tree `spec.backup`, D-BCP-3) with S3 credentials via `secretKeyRef` (no plaintext leak), continuous WAL archiving for PITR, a valid retention duration (`30d`), and a companion `ScheduledBackup` with a valid daily cron schedule (`0 0 2 * * *`). |

### Tier 2: Live Cluster Reconciliation (ArgoCD `selfHeal`)

Live runtime drift is continuously detected and corrected by the ArgoCD GitOps engine:

1. **Automated Reconciliation**: Both [`gitops/apps/beluga-platform.yaml`](../gitops/apps/beluga-platform.yaml) and [`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml) configure:
   ```yaml
   syncPolicy:
     automated:
       prune: true
       selfHeal: true
     syncOptions:
       - CreateNamespace=true
       - ServerSideApply=true
   ```
2. **Self-Healing Behavior**: ArgoCD monitors Kubernetes API resources against the desired state at git `targetRevision: HEAD`. Every Application in `gitops/apps/` sets `selfHeal: true`, so an out-of-band change to a field ArgoCD compares (for example an imperative `kubectl edit` of a managed spec) is expected to surface as `OutOfSync` and be reverted to Git on the next reconciliation. This is configuration, not verified behaviour: fields excluded via `ignoreDifferences` or defaulted by the API server are not compared, reconciliation is periodic rather than instantaneous, and no test in this repository exercises it (`make drift-live` now reports such drift on demand, see section 4).
3. **Pruning**: Any resource removed from the chart templates in Git is automatically pruned from the cluster (`prune: true`).

---

## 4. Issue #39 Acceptance Status

| Acceptance Criterion | Status | Implementation Evidence |
|---|---|---|
| **Criterion 1**: Authoritative configuration sources are documented. | **Complete** | Documented in this file ([`docs/configuration-sources.md`](configuration-sources.md) / [`docs/configuration-sources-ko.md`](configuration-sources-ko.md)). |
| **Criterion 2**: Material drift is detected and reported. | **Met (on demand), for the Argo-tracked, repo-rendered workloads only** | `make drift-live` ([`scripts/ops/check-live-drift.py`](../scripts/ops/check-live-drift.py)) reads the live cluster with `kubectl get` only and reports: ArgoCD Application sync status and synced revision vs the expected revision, per-resource OutOfSync status, and per-container (by name, container vs initContainer) images of live Deployment/StatefulSet/DaemonSet/CronJob objects vs the images rendered from the repo charts using Git Application values for beluga-data, selected only by the allow-listed live beluga-root source path (default/full/Kakao); unknown roots are unauthorized and fall back to the default Git render. Only workloads that are both rendered by the repo charts and Argo-tracked are image-checked; the report counts them against the live total. A live Argo-tracked workload missing from the render fails (`undeclared`). **Not checked, and a drifted image there is NOT detected** (listed under `skipped` in the report): live workloads that the repo charts do not render and Argo does not track, i.e. operator-managed workloads (Strimzi/CNPG/Flink and similar operators), upstream manifests and add-ons installed outside these charts (for example ArgoCD, cert-manager, Cilium, CoreDNS). RBAC, NetworkPolicy, Service and ConfigMap/Secret contents are also not covered. The expected revision is `--expect-revision <sha>` or the local `origin/main`, which must equal `git ls-remote origin main` (stale or unverifiable: exit 2, no HEAD fallback); the report prints which ref/sha was used. It is not part of `make validate` (needs a cluster); its offline unit tests `tests/test_live_drift.py` are. Exit codes: 0 no unauthorized drift, 1 unauthorized drift, 2 cluster or input unreadable/malformed or revision unverifiable (fail closed; `DRIFT_ARGS=--skip-if-unreachable` opts into a skip of an unreachable cluster). `DRIFT_ARGS` is expanded unquoted: trusted operator input only. It is run on demand: nothing schedules it. |
| **Criterion 3**: Unauthorized live changes can be distinguished from expected generated state. | **Met (for the covered scope)** | Every finding is classified `expected` (reserved; no check currently emits it), `tolerated` (OutOfSync on a resource that matches one of the Application's own `spec.ignoreDifferences` rules, read from the app, section 2.C, matched by kind/group/name/namespace only: the rule's fields are NOT compared, so a difference in another field is also tolerated; or no sync status reported, i.e. sync-hook Jobs and generated objects, section 2.D; or an Application with no tracked resources) or `unauthorized` (anything else: not Synced, wrong revision, OutOfSync outside `ignoreDifferences`, image mismatch, missing app or workload). Progressing/Degraded health is reported separately as `health` findings and is not drift. |
| **Criterion 4**: Reconciliation procedure is repeatable. | Pending | **Owner decision**: whether unauthorized drift is only alerted on, healed by `selfHeal` (already enabled in every Application), or needs a break-glass procedure for deliberate live changes is not decided here. The drift check never writes to the cluster. |
| **Criterion 5**: Drift evidence is retained for operational review. | **Met (artifact only)** | `make drift-live DRIFT_ARGS='--out <file>'` writes a deterministic JSON report (expected revision, summary counts, every classified finding, skipped objects). Storing and reviewing it is manual: there is no scheduled run or retention location yet. |

## Manager catalog reader (issue #372)

[ADR-0010](adr/0010-manager-lakekeeper-read-identity.md): confidential service client
`manager-catalog-reader` maps to `oidc~svc-manager-catalog-reader`, warehouse `lake`,
`describe` only. No LDAP membership or shared Secret. All authenticated Manager users
see names/counts; no data, columns or storage locations. `managerCatalogReader.enabled`
must be set together in both charts (default true in both charts since the Manager image pin ea27200, D-MCAT-7). Sources: keycloak.yaml,
keycloak-clients.yaml, lakekeeper-bootstrap, manager.yaml and lakekeeper-ingress.
Bootstrap master key `client-secret-manager-catalog-reader` supplies only dedicated
`keycloak-manager-catalog-reader-secret/manager-catalog-reader` in iam/platform-system.
Rotate via authorized bootstrap, Keycloak sync and Manager restart; never print secrets.
Enter through `https://manager.<baseDomain>` with existing PKCE login. UI calls only domain-api.
Live check: `MANAGER_LAKEKEEPER_LIVE=1 bash tests/30-manager-lakekeeper-assets.sh`.
See ADR for unverified live behavior, image publication/rollout, rollback and revocation.

## Manager query history (ADR-0012)

[ADR-0012](adr/0012-manager-trino-query-history-identity.md): confidential service client
`manager-query-history` emits `preferred_username=svc-manager-query-history`, audience `trino`.
No LDAP entry, group or OPA grant: Trino `GET /v1/query` returns only its own queries, so no other
user's SQL reaches Manager. `managerQueryHistory.enabled` (beluga-platform) is true since the Manager
image pin d4ea6bf, the first build that understands `BELUGA_TRINO_TOKEN_ENDPOINT` (D-MQH-3). Sources: keycloak.yaml,
keycloak-clients.yaml and manager.yaml. Bootstrap master key `client-secret-manager-query-history`
supplies only dedicated `keycloak-manager-query-history-secret/manager-query-history` in
iam/platform-system. Rotate via authorized bootstrap, Keycloak sync and Manager restart; never print secrets.
Setting the toggle false removes the wiring but leaves the (grant-less) Keycloak client in an existing realm;
delete it on an authorized retirement.

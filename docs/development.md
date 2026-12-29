# Development Guide

English | [한국어](development-ko.md)

Local development and contribution instructions. See [CONTRIBUTING.md](../CONTRIBUTING.md)
for the contribution workflow and commit conventions; this document focuses on the
command surface and verification levels.

## Command surface

```text
make up         # boot the full cluster + GitOps bootstrap (bash scripts/up.sh)
make status     # VM and K8s pod status
make test       # tests/run-all.sh — real-state E2E verification (requires a live cluster)
make test-agent # tests/13-operations-agent-security.py — isolated agent policy/security
make lint       # shellcheck (scripts/, tests/, demo/) + helm lint
make validate   # static manifest/YAML validation — no cluster required
make validate-parallel # the same checks, VALIDATE_JOBS at a time (default: CPU count, max 4); used by CI
make dbt-check  # synthetic DuckDB build, Gold blocking, offline Trino parse (DBT_BIN selectable)
make down       # vagrant destroy -f
make clean      # remove .kube/ cache
```

## Verification levels

Distinguish three levels when reporting whether something works — see
[AGENTS.md](../AGENTS.md) for the evidence-first rule this backs:

1. **Static** (`make lint`, `make validate`, `make test-agent`) — shellcheck, `helm lint`,
   `helm template` render, YAML syntax, and isolated agent policy/security checks. Proves
   the manifests and policies are well-formed; proves nothing about runtime behavior.
   This is what CI runs on every PR and push
   ([.github/workflows/ci.yml](../.github/workflows/ci.yml),
   [.github/workflows/operations-agent-security.yml](../.github/workflows/operations-agent-security.yml)).
2. **Live E2E** (`make test`) — `tests/run-all.sh` runs numbered shell tests 01–34
   in numeric order. It mixes live checks with offline render checks (11, 13–15, 17–19, 21, 26).
   Tests 27/28 require manually supplied `DBT_RUN_ID` / `MAINT_RUN_ID`; 33 skips unless
   `PIPELINE_E2E=1` explicitly authorizes demo data writes; 34 skips unless `RESTORE_DRILL=1`
   authorizes creating and deleting a throwaway PostgreSQL restore target; 49 skips unless
   `NEW_TABLE_DENY=1` authorizes creating and dropping one scratch table in `iceberg.silver_shop`. A suite success with skips
   does not prove those paths. Tests 04/05 only check Running pods (Trino; Airflow/Superset).
   Real Trino row queries and DAG-load/import-error checks are pending a live-verified follow-up.
   Test 33 reads Kafka through `scripts/common/kafka_probe.py` in clickstream-gen on the SCRAM-over-TLS listener (needs the generator's KafkaUser; an ACL profile limits what it can read) and seeds customer alice@beluga.local.
   Live tests fail closed: set `EXPECTED_NODES=<n>` for non-reference clusters (default 4, e.g.
   `EXPECTED_NODES=1` for single-node colima/k3s); test 03 fails, not skips, when the
   `flink-cluster` FlinkDeployment exists without a Running JobManager or RUNNING job; test 10
   step 3 verifies the negative-trust check with `openssl s_client` against a public CA bundle
   (override with `PUBLIC_CA_BUNDLE`) because macOS curl consults the login keychain.
   Offline regression: `tests/test_live_test_portability.py`.
3. **Manual gateway/auth verification** — for auth and gateway changes, verify both
   direct component access and the documented user entry point (the APISIX gateway
   domain registry). See the 2026-08-25 `orch` entry in
   [docs/mistakes-log.md](mistakes-log.md) for why this distinction matters.

"Renders/lints successfully" and "actually works" are different claims. Do not conflate
them when reporting completion.

## Numbered suite

| Script | Purpose |
|---|---|
| `01-cluster-health.sh` | cluster health |
| `02-ingest-cdc.sh` | ingest cdc |
| `03-stream-iceberg.sh` | stream iceberg |
| `04-trino-query.sh` | Trino Running pod check |
| `05-airflow-dag.sh` | Airflow/Superset Running pod checks |
| `06-authz-defaults.sh` | authz defaults |
| `07-trino-authz-live.sh` | trino authz live |
| `08-apisix-admin-restrict.sh` | apisix admin restrict |
| `09-seaweedfs-authz-live.sh` | seaweedfs authz live |
| `10-tls-identity-boundary.sh` | tls identity boundary |
| `11-identity-plaintext-preflight.sh` | identity plaintext preflight |
| `12-gateway-route-consistency.sh` | gateway route consistency |
| `13-flink-sql-idempotent.sh` | flink sql idempotent |
| `14-policy-compiler-seam.sh` | policy compiler seam |
| `15-lakekeeper-authz-render.sh` | lakekeeper authz render |
| `16-lakehouse-netpol.sh` | lakehouse netpol |
| `17-flink-signer-token-exchange-render.sh` | flink signer token exchange render |
| `18-profile-validation.sh` | profile validation |
| `19-kakao-overlay-static.sh` | kakao overlay static |
| `20-gateway-sso.sh` | gateway sso |
| `21-openmetadata-auth-render.sh` | openmetadata auth render |
| `22-sso-login-e2e.sh` | sso login e2e |
| `23-manager-audit-db.sh` | manager audit db |
| `24-manager-sso-change.sh` | manager sso change |
| `25-manager-sso-github.sh` | manager sso github |
| `26-profile-gitops-static.sh` | profile gitops static |
| `27-dbt-medallion.sh` | dbt medallion |
| `28-iceberg-maintenance.sh` | iceberg maintenance |
| `29-cdc-slot-wal-retention.sh` | cdc slot wal retention |
| `30-manager-lakekeeper-assets.sh` | manager lakekeeper assets |
| `31-alerting-pipeline.sh` | alerting pipeline |
| `32-node-clock-sanity.sh` | node clock sanity |
| `33-pipeline-e2e.sh` | Opt-in CDC INSERT / UPDATE / DELETE through Kafka and Iceberg |
| `34-postgres-restore-verify.sh` | Opt-in (`RESTORE_DRILL=1`) PostgreSQL restore drill from the object-store backups into a throwaway namespace (D-DR-1) |
| `35-postgres-backup-copy-verify.sh` | Read-only check of the off-node copy of the PostgreSQL backups (D-DR-2) |
| `36-cluster-dns-upstream.sh` | Read-only check of the cluster DNS upstream (D-POD-DNS-3) |
| `37-cluster-dns-ha.sh` | Read-only check that CoreDNS replicas sit on distinct nodes (D-DNS-HA-1, D-CP-SOFT-1) |
| `38-airflow-remote-logging.sh` | Airflow remote task logging to SeaweedFS S3 (D-AIRFLOW-RLOG-1) |
| `39-orchestration-netpol.sh` | `orchestration` default-deny: required and denied flows (#125, D-NP-ORCH-1/2) |
| `40-analytics-netpol.sh` | `analytics` default-deny: required and denied flows (#125, D-NP-ANA-1/2) |
| `41-database-netpol.sh` | `database` default-deny: required and denied flows (#125, D-NP-DB-1) |
| `42-streaming-netpol.sh` | `streaming` default-deny: required and denied flows (#125, D-NP-STR-1) |
| `43-cert-manager-netpol.sh` | `cert-manager` default-deny: admission, issuance and denied flows (#125, D-NP-CM-1) |
| `44-argocd-netpol.sh` | `argocd` default-deny: GitOps sync, gateway, SSO and denied flows (#125, D-NP-ARGO-1) |
| `45-iam-netpol.sh` | `iam` default-deny: SSO, LDAP, authz and denied flows (#125, D-NP-IAM-1) |
| `46-platform-system-netpol.sh` | `platform-system` default-deny: every gateway host, SSO hairpin, manager, audit DB and denied flows (#125, D-NP-PS-1) |
| `47-storage-netpol.sh` | `storage` default-deny: one live probe per allow (SeaweedFS clients, hooks, backup follower, metrics, restore drill) and denied flows (#125 T-011) |
| `48-kafka-tls-negative.sh` | Kafka TLS/auth fails closed: the generator's SCRAM credentials work (control); plaintext on the TLS port, TLS without SASL, a wrong password, an unknown user, an untrusted CA and the retired 9092 are all rejected (#6) |
| `49-new-table-default-deny.sh` | Opt-in (`NEW_TABLE_DENY=1`): svc-dbt creates a scratch table in `iceberg.silver_shop` and reads it (control); analyst, engineer and admin get Access Denied on it until it is declared in `policies/catalog.yaml`; the EXIT trap drops it (#8, D-PII-7) |

Test 33 uses in-cluster access, isolates the supplied/repo kubeconfig, records pre-insert Kafka
partition offsets, and always attempts source marker cleanup on exit/signals. Kafka observation
has a 90s polling window; each Iceberg stage has 240s (30s checkpoint commits), with bounded
individual exec/query calls. Cleanup failure prints the marker for operator removal. Hard kill
or cluster loss can prevent cleanup. No live path in this change has been executed; static
checks and fixtures cannot establish deployed permissions, connectivity or CDC propagation.

## Trivy HIGH ratchet (#117)

SAST pins Trivy 0.70.0. To reproduce its HIGH baseline locally, run the same Helm render
commands as `.github/workflows/sast.yml`, then scan the rendered directory and pass the
JSON report to the blocking ratchet:

```bash
set -euo pipefail
rendered="$(mktemp -d)/rendered"
mkdir -p "$rendered/beluga-platform" "$rendered/beluga-data-lite" "$rendered/beluga-data-full" "$rendered/plain"
helm template beluga-platform gitops/charts/beluga-platform --namespace platform-system --output-dir "$rendered"
helm template beluga-data gitops/charts/beluga-data --namespace storage --set openmetadata.enabled=false --set trino.workerEnabled=false --output-dir "$rendered/beluga-data-lite"
helm template beluga-data gitops/charts/beluga-data --namespace storage -f gitops/values/sso.yaml -f gitops/values/profile-full.yaml --output-dir "$rendered/beluga-data-full"
cp gitops/apps/*.yaml "$rendered/plain/"
kubectl kustomize gitops/profiles/full > "$rendered/plain/profile-full.yaml"
trivy config --severity HIGH --format json --output /tmp/trivy-high.json "$rendered"
python3 scripts/ci/check-trivy-high-ratchet.py /tmp/trivy-high.json "$rendered"
```

The HIGH scan is blocking: rendered HIGH findings are 0 (#117 closed), so any new finding fails it.
The following ratchet step keeps the baseline empty: the checker freezes the (empty) baseline key
digest so YAML-only additions cannot pass.

The offline dependency gate in `make validate` can also be run with
`python3 scripts/ci/check-dependency-integrity.py`. It requires exact pins and SHA-256
hashes in `requirements-ci.txt` and checks literal pip installation commands in
`.github/workflows/*.yml`, `Makefile`, `scripts/`, and `tests/`. Installations must use
`--require-hashes -r <local-file>`; referenced requirements receive the same validation.
Only quiet flags are additionally accepted. Exceptions require an exact path/command
and a reason in the checker; there are currently none. The supported syntax is
deliberately narrow (single lines or backslash continuations, including quoted commands).
Dynamic command construction is outside this static check. Temporary positive and
negative fixtures run every time, covering missing/malformed hashes, unpinned versions,
source substitution, missing hash enforcement, versioned pip executables
(`pip3.12`, `/usr/bin/pip3`), `python -m pip`/`-mpip` module invocation, `.yaml` (not
just `.yml`) workflow files, and shell redirection (`>`, `>>`, `2>&1`, `2>/dev/null`,
`| tee`) after a compliant install. This preserves CI's pip hash check; it does not
download artifacts, prove their provenance, or exercise Flink JAR checksums.

The upstream artifact gate (`python3 scripts/ci/check-upstream-artifacts.py`, Issue #103)
requires every manifest that `scripts/gitops/01-argocd-bootstrap.sh` downloads to pass
`fetch_verified` (`scripts/common/verified-fetch.sh`) against the SHA-256 pinned in
`configs/upstream-artifacts.sha256`. A missing, duplicate, malformed, or mismatching pin and
a failed download abort the bootstrap before `kubectl apply`. The gate rejects new
`kubectl apply -f <URL>` and `curl | sh|kubectl` in `scripts/`; the k3s and Helm installer
scripts are the only allowlisted exceptions (reason recorded in the checker). Negative
fixtures run against the real helper through `file://` URLs. When bumping an upstream
version, review the new file and replace the pinned hash together with the URL.
Pinned URLs must reference tags or commits; branch-like refs (`main`, `master`, `HEAD`,
`latest`, `stable`, `release-*`) are rejected. Known gaps the static scan does not detect:
`wget ... | sh` and URLs built from variables (`kubectl apply -f "${URL}"`). Since D-UPS-9
`check-upstream-artifacts.py` rejects `helm repo add` and remote chart references in the
bootstrap scripts; image digest enforcement is a later #103 step.

Known limitation: `-r <file>` arguments are always resolved relative to the repository
root, not to the working directory the invoking shell would actually use (e.g. a script
that `cd`s first, a Makefile recipe's directory, or a workflow step's
`working-directory:`). Every current call in this repository runs from the repository
root, so this does not produce false positives/negatives today, but a new call that
`cd`s elsewhere before using a relative `-r` path would not be checked correctly. Keep
new pip install calls rooted at the repository root, or update the checker's docstring
and this paragraph if that changes.

## License change gate (#26)

`make validate` runs the fixture self-checks in `scripts/ci/check-license-change.py`. To
compare against a baseline, pass `--base-ref <git-ref>` (read with `git show`) or
`--base-file <path>`. With no base, the checker skips comparison and says so. Exceptions
belong in `license_change_reviews` in `policies/license-policy.yaml`, with the exact
component, new license, reviewer, and rationale. `make validate LICENSE_BASE_REF=<git-ref>` forwards the base to the checker; the CI
`validate` job fetches full history and sets it to `origin/<base branch>` on pull requests
(push runs have no base and skip comparison). Generate deterministic release artifacts with
`python3 scripts/generate_release_license_inventory.py --out <directory>`; it writes
`release-license-inventory.md` and `release-license-inventory.json` from the canonical
version, notice, and policy files.

## Declared resource sizing report (#40, static slice)

`make validate` runs `tests/test_sizing_report.py` and `python3 scripts/generate_sizing_report.py --check`.
The report renders both charts with `helm template` (no cluster) twice: the base render (32GB profile) and
the render with `openmetadata.enabled=true trino.workerEnabled=true`, which `scripts/common/env.sh` turns on
for profiles at or above its threshold (48 and 64GB). The VM capacity per profile is parsed from `env.sh`
(master + the Vagrantfile's worker count x worker size). Print it with
`python3 scripts/generate_sizing_report.py [--json]`, or write `sizing-report.{md,json}` with `--out <directory>`
(sorted, no timestamps; nothing is committed, like the certificate inventory). The release evidence bundle ships the same two files as `sizing-report.json` and `sizing-report.md` (#40): `build` generates them from the checkout and `evidence_bundle.py verify` regenerates them from the checkout and fails, naming the file, if either is missing, unlisted or not byte-identical (it needs Helm like the build; the files are declared-state only, see below).

It reports, per profile: declared `resources.requests/limits` (cpu, memory) summed per workload and per
namespace (Deployment/StatefulSet x replicas, CNPG `Cluster`, `KafkaNodePool`, `FlinkDeployment`; Jobs and
CronJobs are listed but not summed), requests and limits as a percentage of raw declared VM capacity, and
workloads or containers missing requests/limits (including the Kafka CR, whose operator-managed pods declare
none). `--check` exits 1 when a profile's summed requests exceed its capacity or one pod's requests exceed a
single worker VM; missing requests/limits and limits above capacity are reported, never failed.
When any summed workload declares no limit, the limits percentage is shown as `n/a` (JSON `null`) and the
namespace/total limits are marked `(partial)`, because a sum over only the declared limits would understate; the
Gaps column keeps naming the workloads. As for pods, CNPG `Cluster`, `KafkaNodePool` and the Kafka CR default
requests to limits when only limits are declared. Memory quantities accept plain bytes, decimals and the
`Ki..Ei` / `k..E` / `m` (milli-bytes, `500m` = 0.5 byte) suffixes; exponent forms (`1e3`) and unknown suffixes fail with an error naming the value and the workload.

It does NOT report measured CPU/memory/storage/network usage, utilization or headroom targets, minimum/recommended/
production sizing, or cost. Those need a live cluster or an owner decision, and no targets or prices are
invented here. The same holds for the report in the release evidence bundle: it is declared state only, not a statement about measured usage or headroom. Capacity is raw VM size, not allocatable (OS/k3s/ArgoCD/system pods are not subtracted).
Flink pods are assumed to have request == limit (operator default) and one JobManager plus one TaskManager; treat the Flink share as a lower bound, because the real TaskManager count follows the job parallelism and slots, which the chart does not declare.

Issue #403's disk storage declarations and supplied usage evidence are listed separately in
[Ephemeral storage bounds](ephemeral-storage-bounds.md). The security render gate checks disk
emptyDir sizeLimit and per-container ephemeral request/limit across default/full/SSO/full+SSO;
the CPU/memory generator above does not sum ephemeral capacity or assert nodefs headroom.

## Kubernetes security baseline gates (#125)

`make validate` runs the static half of the #125 baseline: `scripts/ci/check-networkpolicy-coverage.py`
(G7, every workload namespace needs a default-deny ingress and egress; the baseline ceiling is empty),
`scripts/ci/check-k8s-security-baseline.py` (G6, a fail-closed ratchet over the rendered charts: namespaces without
default-deny, runtime `securityContext` gaps, Pod Security labels, non-`ClusterIP` Services) with its offline tests
`tests/15-k8s-security-baseline-inventory.py` and `tests/test_bootstrap_namespace_labels.py`, the per-namespace
render tests `tests/test_<namespace>_netpol.py` and `tests/test_operator_workload_security_context.py`. The checker's
`--strict` mode (exit 1 on any remaining gap) is not part of `make validate`; that flip is the owner's decision
(`docs/change/125-k8s-security-baseline/TASKS.md` `T-020`). The live half is `tests/16` and `tests/39`-`tests/46`
in `make test` (`lakehouse` and the eight namespaces #125 put under default-deny); they need a synced cluster and prove nothing on a render.

## Certificate inventory gate (#47)

`make validate` runs `scripts/ci/check-certificate-inventory.py`, including its
built-in positive and negative fixtures. To save the generated inventory:

```bash
python3 scripts/ci/check-certificate-inventory.py > /tmp/certificate-inventory.json
```

The checker renders both charts with `KUBECONFIG=/dev/null` for each RAM profile (32/48/64),
plus 32GB variants enabling
`listenerTls` and `aclAuthorizer` separately. `openmetadata.enabled` / `trino.workerEnabled` use
the values that `scripts/gitops/01-argocd-bootstrap.sh` passes, so profile-only endpoints are checked too. Successful stdout is deterministic JSON containing every
Certificate's namespace, Secret, issuer, DNS/common name, requested lifetime,
renewal window and consuming resources. No certificate/key bytes are emitted.
The inventory is regenerated each run; there is no checked-in snapshot to drift.

The gate requires a unique cert-manager Certificate for each ApisixTls Secret,
Ingress TLS entry, terminating Gateway listener certificateRef, and workload TLS
Secret reference (ordinary/projected volumes, env and envFrom, including init
containers and embedded Pod specs). Issuers must exist in the combined render;
namespaced Issuers and Secrets must resolve in the correct namespace. Certificates
need DNS names or a common name, explicit positive `duration` and `renewBefore`,
and `renewBefore < duration`; declared endpoint hosts must be covered. Inline TLS
Secret data is forbidden, including recognizable certificate/key material hidden
in Opaque Secrets. Missing, duplicate, malformed and unsupported references fail.

The JSON's `inventory` list has one row per certificate with class, owner, purpose,
issuer, SANs, lifetime/renewal, consumers and expiry source.
[`policies/certificate-inventory.yaml`](../policies/certificate-inventory.yaml) declares
owner and purpose (a role from `policies/asset-lifecycle.yaml`, never a person) for every
rendered Certificate, and by hand the certificates outside the charts (Strimzi CAs, CNPG,
k3s, Cilium CA and Hubble, CNPG operator CA and webhook, cert-manager and MetalLB webhooks,
Barman Cloud plugin). The gate fails on a rendered Certificate
without owner/purpose, a missing or unknown field, an entry whose Certificate or
`declared_by` resource no longer renders, and a rendered CNPG `Cluster` or `Kafka` without
its CA/server entries, a missing entry of the fixed list `REQUIRED_DECLARED`, and
placeholder values. Completeness is enforced only for rendered Certificates, CNPG `Cluster`,
`Kafka` and that fixed list, so other operator certificates are not detected. Hand-declared values are reviewed text, not checked against
upstream defaults or a cluster.

Kafka listeners and the declared cluster/client CA ownership are listed separately.
TLS listeners using `brokerCertChainAndKey` are marked as externally supplied;
`generateCertificateAuthority: false` marks the relevant CA as externally supplied.
Otherwise, TLS listener certificates are classified as Strimzi cluster-CA signed.
For OAuth, each declared issuer, JWKS, introspection, or user-info URL must be HTTPS
without embedded credentials. Hostname verification cannot be disabled. Each
`tlsTrustedCertificates` reference must name `ca.crt` in a Secret managed by a
rendered Certificate. Its issuer must also issue a rendered Certificate covering
the URL host; the JSON records both references as consumers. This static issuer
and hostname comparison does not verify certificate bytes, the actual CA chain,
live expiry, Secret contents, or Keycloak reachability.

Unknown mounted/envFrom Secrets and unknown external env keys also fail. The
explicit `BOOTSTRAP_KEYS` list in `scripts/ci/certificate_endpoints.py` classifies
only the non-TLS credential keys created by `scripts/gitops/01-argocd-bootstrap.sh`;
TLS hints still require a Certificate. Review that list alongside bootstrap changes.
Gateway passthrough is rejected until route-to-backend certificate tracing exists.
Other controller-specific TLS sources need an explicit extractor and negative
fixtures before adoption; application code that fetches certificates dynamically
is outside this manifest gate.

The leaf schedules explicitly preserve cert-manager's 90-day lifetime and renewal
with one third remaining; the CA retains its existing one-year lifetime with the
same renewal fraction ([cert-manager documentation](https://cert-manager.io/docs/usage/certificate/)).
This is static evidence for #47's inventory and manifest-edit-free rotation
criteria, not closure of either production acceptance criterion. Production
profiles beyond this default render, operator-created certificates outside these
charts, actual expiry, renewal/reload, CA trust redistribution, expiry alerting and
invalid/expired-certificate behavior still need live evidence under #47.

`scripts/ci/mark-review-pass.py <PR> --sha <full-40-hex-sha>` posts the SHA-bound `independent-review` commit status for a PR's current head after an independent PASS review (procedural control; see `AGENTS.md`). Its decision logic is unit-tested by `tests/test_mark_review_pass.py` in `make validate`.

### CI stages and Makefile parity

Every CI workflow check step maps to a documented `Makefile` target or is explicitly listed below as a non-make stage with an explanatory reason. This parity is statically enforced by `scripts/ci/check-ci-stage-parity.py` during `make validate`.

| Workflow | Step / Stage | Makefile target | Type / Reason |
|---|---|---|---|
| `.github/workflows/dbt-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/dbt-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/dbt-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/dbt-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/dbt-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/dbt-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/dbt-image.yml` | `Download digests` | *(none)* | Non-make: collects only dbt platform digests |
| `.github/workflows/dbt-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/flink-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/flink-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/flink-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/flink-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/flink-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/flink-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/flink-image.yml` | `Download digests` | *(none)* | Non-make: collects only Flink platform digests |
| `.github/workflows/flink-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/debezium-connect-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/debezium-connect-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/debezium-connect-image.yml` | `Smoke test (uid 1000, read-only root, single-node Kafka)` | *(none)* | Non-make: runs the built image against a throwaway broker (needs Docker) |
| `.github/workflows/debezium-connect-image.yml` | `Check apk packages against the source manifest and licence texts` | *(none)* | Non-make: compares the built image's apk database and licence texts with the committed ones, on pull requests and on main publication (needs Docker) |
| `.github/workflows/debezium-connect-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/debezium-connect-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/debezium-connect-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/debezium-connect-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/debezium-connect-image.yml` | `Download digests` | *(none)* | Non-make: collects only Debezium Connect platform digests |
| `.github/workflows/debezium-connect-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/debezium-connect-pin.yml` | `Read the pinned image from the chart` | *(none)* | Non-make: extracts the one digest-pinned reference |
| `.github/workflows/debezium-connect-pin.yml` | `Smoke test the pinned digest` | *(none)* | Non-make: runs the published image against a throwaway broker (needs Docker) |
| `.github/workflows/debezium-connect-pin.yml` | `Check the pinned digest against the source manifest and licence texts` | *(none)* | Non-make: compares the pinned image's apk database and licence texts with the committed ones (needs Docker) |
| `.github/workflows/image-source-mirror.yml` | `Check the source selection of each image` | *(none)* | Non-make: offline check of the source lists and their selection |
| `.github/workflows/image-source-mirror.yml` | `Compare the source list with the pinned image` | *(none)* | Non-make: reads the pinned image from GHCR before its sources are published (main only) |
| `.github/workflows/image-source-mirror.yml` | `Download, verify and bundle the sources` | *(none)* | Non-make: downloads the package sources from upstream and verifies checksums (main only, network) |
| `.github/workflows/image-source-mirror.yml` | `Upload the bundle` | *(none)* | Non-make: hands the bundle and its checksum to the publish job (main only) |
| `.github/workflows/image-source-mirror.yml` | `Download the bundle` | *(none)* | Non-make: fetches that artifact in the only job that can write packages |
| `.github/workflows/image-source-mirror.yml` | `Verify the bundle checksum` | *(none)* | Non-make: checks the downloaded bundle before publishing |
| `.github/workflows/image-source-mirror.yml` | `Publish the bundle` | *(none)* | Non-make: pushes the source bundle to GHCR without replacing a different one (main only) |
| `.github/workflows/ci.yml` | `Set up Python for dbt` | *(none)* | Non-make: selects Python 3.12 for the dbt adapters |
| `.github/workflows/ci.yml` | `dbt fixture build and publication gate` | `dbt-check` | Makefile target |
| `.github/workflows/ci.yml` | `Install pinned Rust toolchain` | *(none)* | Non-make: rustup installs the exact toolchain pinned in `tools/rust-toolchain.toml` |
| `.github/workflows/ci.yml` | `Rust tools format, lint, test, dependency licenses and golden vector` | `tools-check` | Makefile target |
| `.github/workflows/ci.yml` | `shellcheck + helm lint` | `lint` | Makefile target |
| `.github/workflows/ci.yml` | `Column lineage impact summary` | `column-lineage-pr-impact` | Makefile target; pull requests only, informational job summary (issue #19) |
| `.github/workflows/ci.yml` | `helm template render + YAML syntax validation` | `validate-parallel` | Makefile target; the `validate` recipe, several checks at a time |
| `.github/workflows/ci.yml` | `Airflow lock offline install (pinned image, no network)` | `airflow-lock-offline` | Makefile target |
| `.github/workflows/research-evidence.yml` | `Set up Python` | *(none)* | Non-make: selects Python 3.12 for the validator |
| `.github/workflows/research-evidence.yml` | `Validate research evidence` | `research-check` | Makefile target |
| `.github/workflows/research-evidence.yml` | `Validate manager research evidence` | `research-check` | Makefile target, run with `working-directory: manager` against manager's own Makefile (D-MONO-4) |
| `.github/workflows/research-evidence-backfill.yml` | `Set up Python` | *(none)* | Non-make: selects Python 3.12 for the backfill and validator |
| `.github/workflows/research-evidence-backfill.yml` | `Backfill evidence from Actions history` | *(none)* | Non-make: runs the weekly backfill script that appends GitHub Actions run history to `research/evidence` (excluding this workflow's own runs) |
| `.github/workflows/research-evidence-backfill.yml` | `Validate research evidence` | *(none)* | Non-make: validates the backfill with `python3 scripts/research/check-research-evidence.py` before anything is committed |
| `.github/workflows/research-evidence-backfill.yml` | `Deliver changes` | *(none)* | Non-make: exits when nothing changed, otherwise (`EVIDENCE_DELIVERY=pr`) force-pushes the fixed bot branch and opens a PR if none is open |
| `.github/workflows/operations-agent-security.yml` | `Validate policy and fail-closed execution boundary` | `test-agent` | Makefile target |
| `.github/workflows/docs-check.yml` | `Verify bilingual pairs for root user-facing docs` | *(none)* | Non-make: inline shell verification of bilingual markdown pairs |
| `.github/workflows/docs-check.yml` | `Verify ADR pairs and index` | *(none)* | Non-make: inline shell verification of ADR index and pairing |
| `.github/workflows/sast.yml` | `Render Helm charts (every deployed values combination)` | *(none)* | Non-make: renders each chart+values combination gitops actually deploys via `helm template` before scanning (D21) |
| `.github/workflows/sast.yml` | `Trivy IaC misconfiguration scan — CRITICAL (blocking, rendered manifests)` | *(none)* | Non-make: runs Trivy IaC config scanner via aquasecurity/trivy-action |
| `.github/workflows/sast.yml` | `Trivy IaC misconfiguration scan — HIGH (blocking, rendered manifests)` | *(none)* | Non-make: runs Trivy IaC config scanner via aquasecurity/trivy-action |
| `.github/workflows/sast.yml` | `Trivy HIGH debt ratchet (blocking)` | *(none)* | Non-make: checks rendered HIGH findings against the shrinking #117 baseline |
| `.github/workflows/sast.yml` | `Summarize Trivy reports` | *(none)* | Non-make: prints the CRITICAL/HIGH JSON reports as readable log lines (`scripts/ci/trivy-json-summary.py`, informational, #31) |
| `.github/workflows/sast.yml` | `Upload Trivy config reports` | *(none)* | Non-make: uploads `trivy-critical.json` + `trivy-high.json` as artifact `sast-trivy-config` (90 days) for the release evidence (#31) |
| `.github/workflows/sast.yml` | `Trivy secret scan (full repo)` | *(none)* | Non-make: runs Trivy secret scanner via aquasecurity/trivy-action |
| `.github/workflows/sast.yml` | `Summarize Trivy report` | *(none)* | Non-make: prints the secret JSON report as readable log lines (informational, #31) |
| `.github/workflows/sast.yml` | `Upload Trivy secret report` | *(none)* | Non-make: uploads `trivy-secrets.json` as artifact `sast-trivy-secrets` (90 days) for the release evidence (#31) |
| `.github/workflows/supply-chain.yml` | `Dependency update automation present` | *(none)* | Non-make: static file existence assertion for .github/dependabot.yml |
| `.github/workflows/supply-chain.yml` | `Version single source of truth present` | *(none)* | Non-make: static file existence assertion for VERSIONS.md |
| `.github/workflows/supply-chain.yml` | `No floating/missing image tags in Helm charts` | *(none)* | Non-make: inline shell scan for floating/missing tags against allowlist |
| `.github/workflows/supply-chain.yml` | `GitHub Actions are pinned to a commit SHA` | *(none)* | Non-make: inline shell verification of 40-char git commit SHA pins |
| `.github/workflows/release.yml` | `Validate release tag name` | *(none)* | Non-make: strict vMAJOR.MINOR.PATCH tag-name regex before anything else runs (injection guard) |
| `.github/workflows/release.yml` | `Verify tagged commit is on main` | *(none)* | Non-make: git ancestry check that the tag commit is reachable from main |
| `.github/workflows/release.yml` | `Verify vulnerability scan checks passed for tagged commit` | *(none)* | Non-make: requires the sast.yml Trivy check runs to have succeeded on the tagged commit (fail-closed) |
| `.github/workflows/release.yml` | `Resolve previous release tag for license gate` | *(none)* | Non-make: resolves the previous tag used as LICENSE_BASE_REF |
| `.github/workflows/release.yml` | `Download Trivy reports of the verified SAST run` | *(none)* | Non-make: downloads the `sast-trivy-*` artifacts of the exact sast.yml run the gate verified (by its run id, #31) |
| `.github/workflows/release.yml` | `Check Trivy reports of the verified SAST run` | *(none)* | Non-make: `evidence_bundle.py check-sast`: exactly the three reports + identity, nothing that blocks in sast.yml, identity on the tagged commit (#31) |
| `.github/workflows/release.yml` | `Hand Trivy reports to the release job` | *(none)* | Non-make: re-uploads them as artifact `release-sast-evidence` of this run, so the release job needs no extra permission (#31) |
| `.github/workflows/release.yml` | `Download Trivy reports from the gate job` | *(none)* | Non-make: release job downloads `release-sast-evidence` into `sast-evidence/` before the bundle build (#31) |
| `.github/workflows/release.yml` | `shellcheck + helm lint` | `lint` | Makefile target |
| `.github/workflows/release.yml` | `helm template render + YAML syntax validation` | `validate` | Makefile target |
| `.github/workflows/release.yml` | `Build release evidence bundle` | `release-evidence` | Makefile target |
| `.github/workflows/release.yml` | `Verify release evidence bundle offline` | `release-evidence-verify` | Makefile target |
| `.github/workflows/release.yml` | `Attest build provenance` | *(none)* | Non-make: actions/attest-build-provenance attests SHA256SUMS subjects to the commit/workflow run |
| `.github/workflows/release.yml` | `Verify provenance attestation` | *(none)* | Non-make: gh attestation verify of each published artifact |
| `.github/workflows/release.yml` | `Publish GitHub release` | *(none)* | Non-make: gh release create of the verified evidence files |

### Release evidence (#100)

Pushing a `vX.Y.Z` tag runs [release.yml](../.github/workflows/release.yml). The `gate` job fails
(and the `release` job never starts) unless the tagged commit is on `main`, the `trivy-config` and
`trivy-secrets` check runs succeeded for it, and `make lint` / `make validate` pass (license gate
against the previous tag included). The `release` job runs `make release-evidence`, which builds
`sbom.cdx.json` (CycloneDX 1.5: `VERSIONS.md` components and the images in the rendered charts —
it does not scan image contents; `scripts/generate-sbom.sh` against a live cluster remains the
transitive-package source), `release-license-inventory.{json,md}`, `platform-asset-inventory.{json,md}` (the declared-state asset inventory of #42, built with the same generator functions as `docs/platform-asset-inventory.md`, rendered by the CI-pinned Helm v4.3.3; it adds no owner, EOL/support-date or retention-period data, which need decisions and external data), `sizing-report.{json,md}` (the declared requests/limits report of #40, built by `scripts/generate_sizing_report.py`, same Helm render; declared state only: no measured usage, headroom targets or cost), `certificate-inventory.{json,md}` (the certificate inventory of #47, same builder as the `make validate` gate; declared state only: no Secret or certificate data and no live expiry), `contracts.json` (#78: every contract file under `contracts/` — data contracts, the declared API contract of each `contracts/apis/<dir>/` and the intake run-record schema — with `path`, `kind`, `id` (ODCS `id`, API `info.title`, schema `$id`), `version` (`null` for the schema, which declares none) and the SHA-256 of the checkout's bytes, which are the committed ones in a clean checkout; `README.md` and `observed-*.json` fixtures are not contracts and are not listed; a symlink, any other file, an unreadable or unclassifiable contract or a duplicate id fails the build; it shows which versions the released commit holds, not that they were approved or tested), verbatim copies of the repository's
`NOTICE` and `LICENSE`, `THIRD-PARTY-LICENSES` (generated by `scripts/release/third_party_licenses.py` from the VERSIONS.md license column and the Manager npm production dependencies in `manager/package-lock.json`; license identifiers, not full texts), the security results of #31 (`trivy-critical.json`, `trivy-high.json`, `trivy-secrets.json`: the Trivy JSON reports of the sast.yml push run the gate verified for the tagged commit, copied byte for byte, plus `sast-identity.json` with that run's `run_id`, `run_attempt`, `head_sha` and `workflow`; the gate downloads them by run id with its existing `actions: read` and hands them to the release job as an artifact of the same run; the build and `verify` fail unless all four are present, each report is Trivy JSON `SchemaVersion` 2 carrying its own scan's `ArtifactName`/`ArtifactType` (`rendered`/`filesystem` for the config scans, which must have `Results`; `.`/`repository` or `filesystem` for the secret scan), so the files cannot be swapped, with no CRITICAL misconfiguration, no HIGH/CRITICAL secret and nothing the HIGH ratchet of `scripts/ci/check-trivy-high-ratchet.py` rejects, and `head_sha` equals the bundle commit; the dry run uses the zero-finding fixtures in `tests/fixtures/release/sast/`), `manifest.json` (schema v4: version, commit, `security_results` and `build`, the GitHub Actions run: repository, workflow ref, ref, sha, run id, run attempt, runner OS/arch, validated against the tag and commit) and `SHA256SUMS`; the SBOM carries `metadata.tools`, the same build identity minus the run attempt (`beluga:build-*`) and `beluga:image-digest` for every digest-pinned image; since D-UPS-27 (#103) it also binds every dependency lock file by SHA-256 (`lock-file:<path>`: the files the quarantine gate scans plus `scripts/ci/bootstrap-upstream-images.yaml` and `VERSIONS.md`) and lists every `VERSIONS.md` image pin as a container component with its digest as a SHA-256 hash (tag-only images marked `beluga:image-pinning: tag-only`, no hash); since #666 it also lists every image declared by a locked upstream artifact (`scripts/ci/bootstrap-upstream-images.yaml` minus `overridden_by` entries) as a container component or an annotation on the existing one, which is not evidence of deployment, and `verify` checks it against the checkout. Any license/SBOM/build-identity failure aborts before a bundle exists; `make release-evidence` therefore fails outside GitHub Actions, while `make release-evidence-dryrun` builds with `builder: local`. Every file of the bundle, `SHA256SUMS` included, is attested
with GitHub build provenance (`subject-path: dist/evidence/*`; digest -> workflow run -> commit) and attached to the release.
`make validate` runs `tests/test_release_evidence.py` (tamper/missing/extra/forged-manifest/failing-gate
negative tests, including shipped NOTICE/LICENSE tampering) and a dry-run build+verify with a placeholder identity.

Offline verification of a downloaded release needs no network but does need a checkout of this
repository's `scripts/`: `python3 scripts/release/evidence_bundle.py verify <dir>`
checks checksums, the manifest/SBOM commit match, that no unlisted files exist, and that the shipped
`NOTICE`/`LICENSE` are byte-identical to the checkout's, the asset inventory has the expected shape, its Markdown is exactly the generator's rendering of its JSON, and that Markdown is byte-identical to the checkout's committed `docs/platform-asset-inventory.md` (verified against the committed document, not regenerated: regenerating needs Helm at the CI pin and other versions may render differently; a stale inventory fails), `sizing-report.json` and `sizing-report.md` are byte-identical to their regeneration from the checkout (`--repo-root`'s `scripts/common/env.sh`, `Vagrantfile` and `gitops/charts`; needs `helm`, a stale or altered report fails and the error names the file), `certificate-inventory.json` and `certificate-inventory.md` likewise (also reading `policies/certificate-inventory.yaml` and `policies/asset-lifecycle.yaml`), the SBOM's `VERSIONS.md` component names equal the
checkout's `VERSIONS.md` rows, the SBOM's lock-file bindings and image pins equal their recomputation from the checkout (D-UPS-27; `contracts.json` equals its regeneration from `contracts/` byte for byte (#78; a missing, extra or altered entry fails); `--dependency-root <dir>` reads `contracts/`, the lock files, `images/flink/Dockerfile` and `configs/cluster.env` from another tree), the whole SBOM component list equals its regeneration from the checkout (#666; only which images the charts render is not recomputed), the manifest build identity is a well-formed GitHub Actions run of `release.yml` at the tag and commit (a `builder: local` bundle needs `--allow-local-build`) and equals the SBOM's `beluga:build-*` properties, and `THIRD-PARTY-LICENSES` equals its regeneration from the checkout — so run it from a checkout of the release tag (`--repo-root <dir>` points at another
checkout). `--repo-root` swaps only the data inputs, not the verifier: a bundle with a `beluga-release-evidence/v1`
manifest (v0.1.0, v0.2.0) must be verified with the `scripts/release/evidence_bundle.py` of that tag's own checkout, because
the current scripts accept only v4 and fail on it even with `--repo-root` pointing at that tag; the same holds for a `v2` bundle (releases before #31, no security results) and a `v3` bundle (v0.3.0, no certificate inventory): verify it from its own release commit. This proves
bundle-internal consistency only: an attacker who can replace the whole directory can replace `SHA256SUMS` too (a self-consistent forged inventory with valid sums and shape also passes `verify` unless it differs from the checkout's committed `docs/platform-asset-inventory.md`; only provenance binds it to the release). Authenticity comes from provenance, checked with network:
`gh attestation verify <file> --repo dasomel/beluga --signer-workflow dasomel/beluga/.github/workflows/release.yml
--source-ref refs/tags/<tag>` for every release asset, `SHA256SUMS` included (D-UPS-27; `make validate` runs `tests/test_release_evidence.py`, which calls `evidence_bundle.check_release_workflow()` to hold that shape: the offline verify, attest, attestation verify and publish steps consecutive with the publish last, no `if`/`continue-on-error` on them, attest `with` exactly `subject-path: dist/evidence/*`, no error suppression in the verify loop, `gh release create` publishing exactly `"$RELEASE_VERSION" dist/evidence/*`, no other release asset write anywhere in the workflow, and no job-level `container:` or `services:`, non-bash `shell:`, local or `docker://` action in the release job, only lower-case job and step keys, and (#31) exactly one `actions/download-artifact` step in the release job, with `with` exactly `name: release-sast-evidence` / `path: sast-evidence` (no `run-id` or token), before the one `make release-evidence` step, which precedes the offline verify; `evidence_bundle.py check-workflow` runs the same check by hand. It does not resolve deliberately obfuscated commands (`G=gh; $G release "up"load`, `eval`, base64) or inspect local actions and non-bash steps in the gate job; these limits are accepted (#666), and the review of a change that goes through `main` is the control, because `same-run` compares assets only when the release already exists ([details](upstream-artifact-verification.md)). The check is intentionally strict: a new release-job `env` key, a step after publish or `timeout-minutes` on the four guarded steps fails it, so a legitimate change updates the checker in the same PR). A re-run of the publish step keeps an existing release only if `evidence_bundle.py same-run` finds it came from the same workflow run (byte-identical except `build.run_attempt` in `manifest.json` and that file's `SHA256SUMS` line). Not yet covered: image-digest
attestation against a live cluster, and signing of the tag itself.

## OpenForge status

[.github/workflows/openforge-status.yml](../.github/workflows/openforge-status.yml)
publishes `.openforge/status.json` (the `openforge-project-status/v1` payload) to the
`dasomel/openforge` portfolio after CI succeeds on `main`, or on manual
`workflow_dispatch`. It requires the repository secret `OPENFORGE_STATUS_TOKEN`
(a narrowly-scoped token able to open a PR in `dasomel/openforge`); when the secret
is absent the workflow validates `.openforge/status.json` and logs a skip message
instead of failing. `.openforge/status.json`'s `revision` and `evidence.commit` fields
must be the verified SHA that CI actually ran against, not a later or unverified commit.
The workflow enforces this: `revision` must be a verified commit reachable from the
run's SHA (an ancestor of, or equal to, the checked-out commit); the job fails otherwise.

## Environment

- `configs/cluster.env` — committed, non-secret cluster topology (subnets, node IPs,
  domain registry). Edit directly for topology changes.
- `.env.example` — sanitized template for the optional shell-environment overrides
  `scripts/common/env.sh` honors (RAM-profile overrides, `KUBECONFIG` path). Never add
  real secrets here or anywhere in the repo.
- This host runs many concurrent Kubernetes sessions. Always create an isolated
  kubeconfig before touching the `beluga` context — see [AGENTS.md](../AGENTS.md).

## Before you start

Read, in order: [AGENTS.md](../AGENTS.md) ->
[README.md](../README.md) -> [VERSIONS.md](../VERSIONS.md) ->
[docs/mistakes-log.md](mistakes-log.md) -> the relevant architecture/spec document under
`docs/superpowers/` -> the issue/spec you are implementing.

## Beluga Flink image (#361)

`images/flink/Dockerfile` adds the four connectors declared in VERSIONS.md to the
pinned upstream Flink base at build time, with one fail-closed SHA-256 check.
The final user is `flink` (upstream UID 9999); no runtime download is added.
`.github/workflows/flink-image.yml` mirrors Manager Images: native amd64/arm64
PR builds never push; only main publishes platform indexes by digest, then merges
them as `ghcr.io/dasomel/beluga-flink:sha-<full commit SHA>`. Every job has a timeout,
all actions use the Manager workflow's SHA pins, and merged SLSA/SPDX attestations
must exist on both platforms before the summary prints “pin charts by this”.

This first PR only prepares publication. After main publishes, a second PR must
pin that merged index digest in VERSIONS.md and both Flink chart templates, remove
runtime connector downloads, and update deployed asset inventories and the upstream
Flink digest baseline as applicable. Verify existing non-root lib copy/emptyDir
behavior and live SQL data flow before declaring chart adoption complete.
`scripts/generate-sbom.sh` discovers running images dynamically; its list and the
rendered-manifest Trivy scanner need no speculative undeployed image entry.
The deployed platform asset inventories remain unchanged until that second PR.

## dbt Core offline CI (#95)

`make dbt-check` runs `scripts/ci/check-dbt-project.py`. Install the hashed
`requirements-dbt-ci.txt` (dbt Core, dbt-duckdb and dbt-trino) on Python 3.12. Both dbt
locks are Linux-targeted and marker-free, so the dependency gate is unchanged (D-DBT-8).
It checks valid DuckDB fixture builds, Gold skipping after an invalid status,
per-node run audit metadata for both outcomes, append-only repeat builds, preservation
of original test failures when audit INSERT fails, and offline parsing with the real
Trino adapter. This is local fixture evidence, not cluster evidence, and runs in its
own CI job outside `make validate`. See
[dbt/README](../dbt/README.md) for `DBT_BIN`, docs generation and Phase B scope.

# Security Control-to-Evidence Map

English | [한국어](security-control-evidence-map-ko.md)

A static, repository-derived map from security control areas to the script, test or workflow that verifies them, the Make target that runs it, and the evidence it leaves. It is a bounded first slice of [Issue #50](https://github.com/dasomel/beluga/issues/50) ("Define security baseline and control-to-evidence mapping"), not the full baseline.

> [!IMPORTANT]
> **What this map does not decide.** It assigns no control owners, does not declare which controls are mandatory for any deployment profile, and sets no targets, exceptions or expiry dates. Those are human decisions still open under #50. A status describes only whether an automated verifier exists in this repository; it is **not** a compliance claim, and most verifiers check rendered or declared state, not live behavior.

## Status meaning

- `implemented`: an automated verifier exists and runs in CI at the static tier. Runtime behavior is still unproven.
- `partial`: a verifier covers only part of the area, or only a live-cluster test (not run in CI) exists.
- `gap`: no automated verifier exists in this repository.

Currently 5 implemented, 14 partial, 4 gap.

## Controls

<!-- controls:start -->
| ID | Area | Verifier (script / test / workflow) | Make | Evidence artifact / where produced | Status |
|---|---|---|---|---|---|
| C01 | Identity bootstrap and plaintext endpoints | `scripts/ci/check-identity-bootstrap-ropc.py` `scripts/ci/check-gateway-sso.py` `tests/11-identity-plaintext-preflight.sh` | `validate` | Gate stdout and static test 11 in the `make validate` CI log (test 11 also runs in `make test`); tests/10-tls-identity-boundary.sh runs only under `make test`, needs a live cluster and leaves no stored artifact, so it is not cited as a verifier | partial |
| C02 | Access control (authorization defaults, policy compile seam) | `tests/06-authz-defaults.sh` `tests/07-trino-authz-live.sh` `tests/09-seaweedfs-authz-live.sh` `tests/14-policy-compiler-seam.sh` `tests/15-lakekeeper-authz-render.sh` | `test` | Test output only (static tests 14/15 also run in `make validate` and appear in its CI log; 06/07/09 are live-cluster only) | partial |
| C03 | TLS and certificates | `scripts/ci/check-certificate-inventory.py` `scripts/ci/check-kafka-listener-security.py` | `validate` | Certificate inventory JSON on stdout (docs/development.md, #47), not persisted; expiry, renewal and invalid-cert behavior have no verifier | partial |
| C04 | Network segmentation | `scripts/ci/check-networkpolicy-coverage.py` | `validate` | Coverage ratchet in CI log; tests/08-apisix-admin-restrict.sh, tests/16-lakehouse-netpol.sh, tests/39-orchestration-netpol.sh, tests/40-analytics-netpol.sh, tests/41-database-netpol.sh, tests/42-streaming-netpol.sh, tests/43-cert-manager-netpol.sh, tests/44-argocd-netpol.sh, tests/45-iam-netpol.sh, tests/46-platform-system-netpol.sh and tests/47-storage-netpol.sh (all enforcement checks) run only under `make test`, are live-cluster only and are not cited as verifiers | partial |
| C05 | Workload runtime hardening (Pod security posture) | `scripts/ci/check-k8s-security-baseline.py` `tests/15-k8s-security-baseline-inventory.py` | `validate` | Rendered baseline inventory (stdout, discarded by the Makefile) and its offline unit tests, both in the `make validate` CI log; namespace Pod Security labels are audit/warn only (#125 T-010 phase 1) and no namespace enforces yet; live admission warnings are not collected | partial |
| C06 | Gateway request limits (rate, body size) | `scripts/ci/check-apisix-route-rate-limit.py` `scripts/ci/check-apisix-request-size-limit.py` | `validate` | Static render ratchet in CI log; runtime enforcement not verified | implemented |
| C07 | Secrets handling | `scripts/ci/check-identity-bootstrap-ropc.py` `.github/workflows/sast.yml` | `validate` | Inline-secret and secret-derived log ratchets (bounded Python AST/shell token taint for print, stream writes, logging, echo/printf and cat here-strings; #386/#389) in CI log; Trivy secret scan result in the sast.yml Actions run. No rotation or external secret store verifier | partial |
| C08 | Data protection (schema standards) | `scripts/ci/check-data-standards.py` | `validate` | Gate output in CI log; data classification is checked statically only (registry vs `resources.yaml`, D-PII-1; PII propagation over declared lineage, D-PII-3); encryption at rest has no verifier | partial |
| C09 | Backup and recovery | `scripts/ci/check-postgres-backup-config.py`, `scripts/ci/check-seaweedfs-volume-limits.py`, `scripts/ci/check-seaweedfs-fsync.py` | `validate` | Static backup-config, SeaweedFS volume-limit and Flink fsync-prefix checks in CI log; restore drills and power-loss durability are not verified | partial |
| C10 | Logging and audit trail | none | none | None | gap |
| C11 | Vulnerability management | `scripts/ci/check-trivy-high-ratchet.py` `.github/workflows/sast.yml` | none | Trivy reports in the sast.yml Actions run; not run by any Make target | partial |
| C12 | Supply chain pinning (images, charts, dependencies, upstream artifacts) | `scripts/ci/check-pin-enforcement.py` `scripts/ci/check-image-tag-immutability.py` `scripts/ci/check-upstream-artifacts.py` `tests/test_dockerfile_verified_downloads.py` `scripts/ci/check-runtime-pylocks.py` `scripts/ci/check-dependency-integrity.py` `scripts/ci/check-version-consistency.py` `tests/test_pin_base_ref.py` `tests/test_image_digest_lock.py` `tests/test_dockerfile_base_lock.py` `tests/test_bootstrap_image_lock.py` `tests/test_build_override_lock.py` `.github/workflows/supply-chain.yml` | `validate` | Gate output in CI log; baselines in scripts/ci/*-baseline.yaml and configs/upstream-artifacts.sha256; deployed image digests must equal the VERSIONS.md pins (D-UPS-15) and every Dockerfile base (FROM, COPY --from, RUN --mount from) must equal its per-Dockerfile VERSIONS.md record, with Application forms the lock does not render (sourceHydrator, remote charts, ApplicationSet) rejected (D-UPS-16); every image in the bootstrap text under scripts/ and csp/ and in the live-test probes under tests/ (D-UPS-18; printf --overrides placeholders resolved; kubectl --image, kubectl/kustomize set image pairs, *IMAGE* defaults, heredocs, runtime commands, overlays incl. base64 Secret values, Kustomize images entries, JSON 6902 patch files and every kustomization patch file; unfollowed Kustomize fields such as replacements rejected) must equal its per-file VERSIONS.md record, and every locked upstream artifact has an image inventory tied to its SHA-256 in scripts/ci/bootstrap-upstream-images.yaml (D-UPS-17); a repository build invocation (shell/Makefile --build-arg, workflow build-args, Compose build.args) may pass an ARG a FROM expands only as its locked default, every file that parses as a Dockerfile is base-locked whatever its name and Dockerfile-shaped FROM lines inline in scanned shell/Makefile/YAML files fail closed; every recognised build's Dockerfile (-f/file:/dockerfile:/action containerfiles or <context>/Dockerfile) must resolve to a file the base lock scans (stdin, variable, remote or unscanned sources fail closed), build contexts, BUILDKIT_SYNTAX, --build-arg-file, dockerfile_inline and bake fail closed, and ONBUILD in a repository Dockerfile fails (D-UPS-18; ONBUILD inside base images, builds outside the repository, Dockerfiles assembled at run time and build invocations the parser does not recognise not covered); the 29 deployed tag-only images inside upstream artifacts (31 listed, 2 replaced by the Barman overlay) are inventoried, not pinned (owner decision D9); image bytes are not fetched | implemented |
| C13 | License and notice compliance | `scripts/ci/check-license-policy.py` `scripts/ci/check-license-change.py` `scripts/ci/check-notice-consistency.py` `tests/test_release_license_inventory.py` | `validate` | Gate output in CI log; release-license-inventory.{json,md} in the release bundle | implemented |
| C14 | Release evidence (SBOM, provenance, checksums) | `scripts/release/evidence_bundle.py` `.github/workflows/release.yml` | `release-evidence` `release-evidence-verify` | Regression test tests/test_release_evidence.py runs in `make validate`; bundle (sbom.cdx.json, license inventory, manifest.json, SHA256SUMS) built by the release workflow with build provenance; no security-control section and no gate on control status | partial |
| C15 | Platform asset inventory | `scripts/ci/check-platform-asset-inventory.py` | `validate` | docs/platform-asset-inventory.md drift check in CI log; declared state only | implemented |
| C16 | Operations agent execution boundary | `tests/13-operations-agent-security.py` `.github/workflows/operations-agent-security.yml` | `test-agent` | Test output and generated plan in the operations-agent-security.yml Actions run | implemented |
| C17 | Incident response | none | none | None | gap |
| C18 | Time-bounded exceptions register | none | none | Manual register docs/security-exceptions.md (#125 T-017): N/A controls and exceptions with owner, expiry or review trigger, evidence and status; most dates pending owner confirmation. No automated verifier checks it for missing fields or passed dates (only the Kafka listener baseline's review_by is enforced, under C03) | gap |
| C19 | Release readiness gated on control evidence | none | none | None; the release gate checks Trivy runs, lint and validate only | gap |
| C20 | External network dependency inventory (deployment boundary) | `scripts/ci/check-external-endpoints.py` `tests/test_external_endpoints.py` | `validate` | Gate output in CI log; docs/external-dependencies.md and scripts/ci/external-endpoints-baseline.yaml. Inventory of reached hosts only: no restricted-profile allowlist, no data-residency policy, no runtime egress enforcement | partial |
| C21 | Storage/CDC alerting and discovery RBAC | `scripts/ci/check-alerting-pipeline.py` | `validate` | Rendered rules/scrapes, known metric names, null receiver, RBAC and 25 rule/auth/wiring plus 32 network negative fixtures in CI log; host-clock stub tests run in validate; live tests 31/32 are separate | partial |
| C22 | CI build egress restriction (D-CI-EGRESS-1, #103) | `scripts/ci/check-harden-runner-policy.py` `tests/test_harden_runner_policy.py` | `validate` | Gate output in CI log; scripts/ci/harden-runner-baseline.yaml (empty). Static shape check only: allow-lists are derived statically (release.yml: from two audited release runs), run-time blocking is enforced by Harden-Runner in each job and first proven by those runs (release.yml: by the next release); allowed hosts and root steps (no `disable-sudo`) remain bypasses | partial |
| C23 | Platform time synchronization (D-TIME-1/2/3, #45) | `scripts/ci/check-time-sync.py` `tests/test_time_sync_policy.py` | `validate` | Gate output in CI log; approved sources and thresholds in configs/time-sync/policy.yaml (docs/time-synchronization.md). Static only: provisioning wiring, not node sync state; live gross-skew check is tests/32-node-clock-sanity.sh under `make test`; no per-node offset alert | partial |
<!-- controls:end -->

`make test` (live-cluster E2E) is listed where a live test exists; CI does not run it.

## Gate scripts out of scope

Every `scripts/ci/check-*.py` must be mapped above or listed here with a reason.

<!-- out-of-scope:start -->
| Script | Reason |
|---|---|
| `scripts/ci/check-ci-stage-parity.py` | Governs CI/Makefile/documentation parity, not a security control itself |
| `scripts/ci/check-run-all-completeness.py` | Test-runner completeness hygiene for tests/run-all.sh |
| `scripts/ci/check-hook-revisions.py` | Rendered ArgoCD hook revision coverage and checksum sensitivity (#404); deployment correctness, not a security control |
| `scripts/ci/check-rendered-shell-syntax.py` | Shell syntax correctness of rendered Jobs, not a security property |
| `scripts/ci/check-manager-db.py` | Render-contract check of the Manager audit DB wiring (ADR-0009 rollout 3); live enforcement is tests/23 |
| `scripts/ci/check-manager-github.py` | Render-contract check of the Manager GitHub writer and get-only ArgoCD reader wiring (ADR-0009 rollout 4, D-MSSO-15/16); live enforcement is tests/25 |
| `scripts/ci/check-api-contract-drift.py` | OpenAPI source-contract breaking-drift check (#78); data integration governance, not a security control |
| `scripts/ci/check-data-contracts.py` | ODCS data-contract drift check against Flink DDL (#91); data governance, not a security control |
| `scripts/ci/check-source-onboarding.py` | Shop CDC source manifest preflight against connector config (#71); onboarding governance, not a security control |
| `scripts/ci/check-column-lineage.py` | Static column-level lineage report freshness check (#88); lineage metadata, not a security control |
| `scripts/ci/check-dbt-project.py` | Synthetic dbt transformation builds and Gold blocking CI (#95); data transformation verification, not a security control |
| `scripts/ci/check-control-evidence-map.py` | Meta-gate that validates this map itself |
<!-- out-of-scope:end -->

## Enforcement

`python3 scripts/ci/check-control-evidence-map.py` runs in `make validate`. It fails closed when a referenced file or Make target does not exist, when a `check-*.py` gate is neither mapped nor out-of-scope with a reason, when a status is invalid, when a table lacks its header row or has a wrong column count or duplicate ID, when a verifier path is absolute, escapes the repository or is a symlink, when a `gap` row cites a verifier or Make target or another row cites no verifier, when a script or test verifier is not invoked by the recipe of every Make target its row claims (a row must claim only targets that run all its script/test verifiers; prerequisites, `$(MAKE)` calls and `tests/run-all.sh` are followed; backslash continuations are joined first, then `echo` text and `#` comments, including trailing ones, do not count; workflow verifiers are checked for existence only), or when the [Korean pair](security-control-evidence-map-ko.md) drifts in IDs, verifiers, Make targets, status or out-of-scope set. Regression tests: `tests/test_control_evidence_map.py`.

**Limitations.** The recipe check is textual, not a shell or Make evaluation: `if false; then …; fi`, heredoc bodies and `: bash …` lines in `tests/run-all.sh` are still counted as runs; multi-target rules, `$(VAR)` prerequisites and `$(MAKE) -f` are not parsed, so a Makefile edit that uses them can make the gate fail loudly (false FAIL) and must be reflected in the map.

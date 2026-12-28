# Immutable Audit and Evidence Retention (Proposal)

English | [한국어](audit-retention-ko.md)

Refs issue [#35](https://github.com/dasomel/beluga/issues/35) ("Enforce immutable audit and evidence retention for security events").

> **Status: PROPOSAL. Documentation only.** No manifest, script, `VERSIONS.md` entry or policy is changed by this
> document. Every statement about the repository carries a `file:line` read at commit `9f74c2b`. Every statement about
> the live cluster comes from a read-only `kubectl` command run on 2026-10-07 ([section 2.2](#22-live-state-measured-2026-10-07)) or is marked
> **not verified live**. External facts cite [Sources](#sources) (accessed 2026-10-07); where no official recommendation was found it says so.
> Retention periods are **owner decisions**: none is invented here.
>
> **Update 2026-12-27 ([ADR-0016](adr/0016-central-audit-log-store.md)):** this repository now deploys a central log store (VictoriaLogs, 90 days) for four sources: OPA decision logs, APISIX access log, Lakekeeper audit events and Keycloak (2.4). Checked live with `tests/55` on 2026-12-28; the 90-day expiry has not been observed. It has **no separate failure domain and no Object Lock** (D2, D3): a cluster administrator can change or delete the records. It is not tamper-resistant and not immutable audit evidence.

Related: [`docs/privileged-access-logging.md`](privileged-access-logging.md) (what is recorded, issue #44), [`docs/time-synchronization.md`](time-synchronization.md) (timestamps, issue #45),
[`docs/encryption-at-rest.md`](encryption-at-rest.md) (keys, issue #16), [`docs/data-lifecycle-policy.md`](data-lifecycle-policy.md) (Object Lock mechanics for the backup bucket, D10),
[`docs/security-control-evidence-map.md`](security-control-evidence-map.md) (C10, C14, C17).

## 1. Purpose and issue mapping

Issue #35 asks for retention classes and periods, separation of operational log access from audit-evidence administration, protection against routine modification or deletion, integrity verification, consistent time and correlation metadata,
coverage of authentication, authorization, gateway administration, data-access decisions, backup/restore and DR evidence, and an export/review procedure for an audit period.

## 2. Current state (verified)

### 2.1 What the repository defines

| Area | Fact | Source |
|---|---|---|
| Release evidence integrity (exists) | The release bundle (SBOM, license inventory, asset inventory, NOTICE, LICENSE, `manifest.json`) carries `SHA256SUMS` over every other file; offline `verify` recomputes checksums and fails closed on a missing, extra, altered or unparsable file | [`evidence_bundle.py:2-15`](../scripts/release/evidence_bundle.py#L2-L15) |
| Release evidence attestation (exists) | The release workflow attests build provenance over every bundle file, `SHA256SUMS` included (D-UPS-27), and verifies the attestation per published file | [`release.yml:203-223`](../.github/workflows/release.yml#L203-L223) |
| Scope of that mechanism | Release artifacts only. It does not cover runtime security events; the bundle builder has no timestamp field (see time document, 2.1) | [`evidence_bundle.py:2-15`](../scripts/release/evidence_bundle.py#L2-L15) |
| Research evidence records | `record-evidence.py` appends one schema-checked record per command; fixed scalar keys keep raw log structures out | [`record-evidence.py:1-3`](../scripts/research/record-evidence.py#L1-L3), [`:55`](../scripts/research/record-evidence.py#L55), [`:137`](../scripts/research/record-evidence.py#L137) |
| QA report | A release QA report requires evidence in five categories and records waivers with approval metadata | [`generate_release_qa_report.py:19-22`](../scripts/generate_release_qa_report.py#L19-L22) |
| Backup protection (static) | The CNPG backup gate checks the Barman Cloud Plugin ObjectStore and WAL-archiver entry (D-BCP-3), secret-referenced credentials, WAL compression, retention; it checks no immutability | [`check-postgres-backup-config.py:2-29`](../scripts/ci/check-postgres-backup-config.py#L2-L29) |
| Backup bucket | `beluga-postgres-backups`, `retentionPolicy: 30d` (ObjectStore `postgres-main-backups`), S3 identity `postgres-backup-service` with Read/Write/List/Tagging on that bucket (no `Admin`) | [`02-cnpg.yaml:192-215`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L192-L215), [`01-seaweedfs.yaml:34-38`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L34-L38) |
| Same storage system as lakehouse data | The backup bucket and `beluga-lake` are served by one SeaweedFS StatefulSet with one 5Gi PVC; identity `lakekeeper-service` has `Admin` only on `beluga-lake` | [`01-seaweedfs.yaml:15-36`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L15-L36), [`:185-191`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L185-L191) |
| Object Lock | Not configured. A repository document states that Object Lock enforcement in SeaweedFS was unverified for the version it names (3.86, while `VERSIONS.md` lists 4.41) | [`configuration-sources.md:47`](configuration-sources.md#L47), [`VERSIONS.md:32`](../VERSIONS.md#L32) |
| Audit sources | Corrected 2026-12-24: Keycloak realm `beluga` stores user and admin events, and OPA decision logs, Lakekeeper audit events and the gateway access log go to container stdout (2.4). No audit records are produced for Kubernetes API, PostgreSQL, ArgoCD or LDAP (see issue #44 document) | [`opa.yaml:10-11`](../gitops/charts/beluga-platform/templates/opa.yaml#L10-L11) |
| Log store | VictoriaLogs for the four sources of 2.4, 90 days (ADR-0016, 2026-12-27; checked live with `tests/55` on 2026-12-28, the 90-day expiry not observed). Before that: none | [`log-store.yaml`](../gitops/charts/beluga-platform/templates/log-store.yaml) |
| Evidence-map rows | C10 (logging and audit trail), C17 (incident response), C19 (release readiness gated on control evidence) are `gap`; C14 (release evidence) is `partial` (the map notes the bundle is built by the release workflow with build provenance, but there is no security-control section and no gate on control status) | [`security-control-evidence-map.md`](security-control-evidence-map.md) |

### 2.2 Live state (measured 2026-10-07)

| Measurement | Command | Result |
|---|---|---|
| Log collector / store | `kubectl get pods -A \| grep -E "prom\|graf\|loki\|alert\|fluent\|vector\|otel\|falco"` | no match |
| Backup objects | `kubectl get backup -n database` | `postgres-main-backup-20261005020000` and `...20261006020000` in phase `failed` ("instance manager was restarted during backup on pod postgres-main-1"); backup/restore evidence is currently incomplete on this cluster |
| Object Lock on SeaweedFS buckets | needs S3 credentials/API | **not verified live** |
| Existing retained audit history | none can exist: cluster age 3 days, API audit off, pgaudit not loaded (issue #44 document 2.2) | live |

### 2.3 Upstream facts used

- SeaweedFS S3 Object Lock: Governance mode "can be bypassed by users with proper permissions (`s3:BypassGovernanceRetention`)"; Compliance mode "cannot be bypassed by any user, including root/admin"; Object Lock must be enabled when the bucket is created and cannot be added later; versioning is enabled automatically and required [S1]. Behavior on version 4.41 is **not verified** (the page is unversioned).
- NIST SP 800-92 (log management guide): its abstract covers log management infrastructure and processes; **no retention period is stated** on the page read [S2]. No official retention figure was found for Beluga's context.
- Kubernetes audit backends (log file with rotation flags, webhook) are described in the issue #44 document ([`privileged-access-logging.md`](privileged-access-logging.md), sources S1 and S2 there).

### 2.4 Where the trace evidence lives today (#9, from the repository and upstream source)

| Source | Content | Retention mechanism | Who can read |
|---|---|---|---|
| Keycloak user events, realm `beluga` | login and other user events: time, client, user, session id, address | Keycloak database (`postgres-main`); realm `eventsExpiration` 2592000 s | realm administrators allowed to view events; anyone with database access to `keycloak` (superuser through `pods/exec`, holders of the database owner credential) |
| Keycloak admin events, realm `beluga` | administrative changes, without representations | same database; no expiry set by this repository | same as above |
| OPA decision logs | user, groups, operation, resource, result, query id | container stdout on the node (node rotation) and the central store, 90 days | root on the node; the k3s admin kubeconfig or another identity with `pods/log` in `iam` |
| APISIX access log | address, host, path without query string, status, request id | container stdout (node rotation) and the central store, 90 days | as above, `platform-system` |
| Lakekeeper audit events | service principal or user, action, resource, decision; contains PII | container stdout (node rotation) and the central store, 90 days | as above, `lakehouse` |

ArgoCD `role:admin`, which includes pod logs, is mapped to Keycloak `admins` (not verified live; [issue #44 document](privileged-access-logging.md) 2.1.2).

**Node log rotation is not a retention policy.** It deletes by size, its settings are not managed by this repository, and a replaced pod takes its node log with it. Since ADR-0016 (2026-12-27) OPA decision logs, the APISIX stdout access log, Lakekeeper audit lines and the Keycloak server log are copied to VictoriaLogs for 90 days; readers and queries are in the [runbook](runbooks/central-log-store.md). Above 16GiB of data the oldest days are dropped earlier. Successful Keycloak events now also reach stdout at `info`. **A separate domain and Object Lock are not provided.**

## 3. Gaps against the acceptance criteria

| Acceptance criterion | Status | Why |
|---|---|---|
| Security evidence retention policy documented | **Partial** | 90 days is decided for the four log sources in the central store (ADR-0016); no periods for the other evidence classes |
| Retained evidence cannot be altered through normal operator workflows | **Not met** | The log store has no Object Lock and shares the cluster and node with its operators; `/delete` is off, but the PVC can be deleted or edited. The backup bucket has no Object Lock either |
| Integrity verification can detect modification or loss | **Partial (release only)** | Checksums + attestation for the release bundle; nothing for runtime events |
| Time and correlation metadata consistent across sources | **Not met** | See time document: no time source, no convention beyond two tools; the gateway request id is not propagated to other sources (Trino queries join on the query id, see the issue #44 document 2.5) |
| Audit-period evidence package can be generated and verified | **Not met** | The release-bundle `verify` pattern exists; no runtime package |

## 4. Proposal (all items Proposed)

### 4.1 Evidence classes

| Class | Sources (from the issue) | Currently produced | Retention |
|---|---|---|---|
| E1 authentication | Keycloak login events, Kubernetes/ArgoCD/LDAP logins | Keycloak realm `beluga` yes (database, 2.4); Kubernetes/ArgoCD/LDAP no (issue #44 document) | **D1** |
| E2 authorization and data-access decisions | OPA decision logs, OpenFGA/Lakekeeper, Kafka authorizer | OPA and Lakekeeper to container stdout (2.4); OpenFGA and Kafka authorizer logs not assessed | **D1** |
| E3 administrative actions | Kubernetes API audit, APISIX admin, Keycloak admin events, pgaudit ROLE/DDL | Keycloak admin events yes (realm `beluga`); the others no or not established | **D1** |
| E4 backup/restore | CNPG `Backup` objects, restore drills | `Backup` objects exist (live, with failures); no drill record | **D1** |
| E5 DR exercise | exercise reports | none | **D1** |
| E6 release evidence | release bundle | yes, attested | already per GitHub release; **D1** for how long |

No official retention period was read; every period is **Owner decision D1**. The longest class sets the minimum capacity and Object Lock retention.

### 4.2 Protected storage design

- A dedicated audit bucket created with Object Lock enabled at creation [S1], with versioning (automatic) and default retention set per class; mode **Compliance** only after a disposable-cluster test, because Compliance cannot be bypassed even by admin [S1] (an error in retention length cannot be corrected). Governance is the reversible alternative (**D2**).
- Writer identity: write-only on that bucket, **no** `Admin`, no `BypassGovernanceRetention`. Reader/exporter identity: read-only. Retention/lock administrator: a third identity not held by lakehouse or platform operators. Mirrors the existing per-bucket identities (`01-seaweedfs.yaml:15-38`).
- Residual risk the lock does not cover: the audit bucket would sit in the same SeaweedFS instance and PVC as lakehouse data, so deleting the StatefulSet/PVC or the node volume destroys it regardless of Object Lock. **Proposed**: place audit evidence on a separate failure and administration domain (a second store or an external WORM-capable target; **D3**). Object Lock is an S3-API-level control only.

### 4.3 Integrity

Writer batches records into segments; each segment gets a SHA-256 and a manifest entry with sequence number and the previous manifest hash (hash chain), so modification (hash mismatch), loss (sequence gap or missing file) and reordering are detectable.
Manifests are signed with a key owned separately from the writer (key custody: encryption document D1). The release bundle's checksum-and-attestation approach [`evidence_bundle.py`, `release.yml:200-214`] is the model; `verify` must be offline and fail closed on missing, extra or altered files, as the release `verify` does.

### 4.4 Time and correlation

All records: UTC RFC 3339 `Z`, millisecond precision, source host, correlation id (time document 4.4, privileged-access document 4.1). Optional RFC 3161 token over each manifest hash (time document D5).

### 4.5 Separation of duties

Three roles: operators (routine logs only), audit writers (automated), audit administrators (retention settings, exports) with reviewers separate from administrators. Access to the audit store itself is recorded as E3.

### 4.6 Audit-period export and review

Package for a period: segments + chained manifests + signature + `SHA256SUMS` + a verification report (counts per class, gaps, unaudited-path list from the issue #44 report) + reviewer sign-off record. Procedure: (1) freeze the period boundary, (2) export read-only, (3) run offline verify, (4) reviewer signs, (5) the signed package is itself stored under retention.

## 5. Verification and test ideas

1. Object Lock (disposable cluster): create a bucket with Object Lock, write an object with a short retention, attempt delete and overwrite with the writer, the lakehouse admin and the root identity; assert all fail; for Governance assert the bypass permission is required [S1].
2. Tamper: alter one byte in a segment, delete one segment, swap two; assert `verify` fails for each with a distinct message.
3. Time/correlation: one request through the gateway produces records in E2 and E3 with the same correlation id and monotonic UTC times.
4. Package: generate a package for a fixture period; verify offline on a clean machine; extra and missing file negatives.
5. Privilege separation: the writer identity cannot list other buckets or change retention.
6. Failure: kill the collector for N minutes; assert a gap is detected in verification (not silently ignored).

## 6. Owner decisions remaining

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Retention period per evidence class; review frequency | **Partly decided 2026-12-27:** 90 days for the four log sources (ADR-0016). Other classes and review frequency: open, derive from the organization's compliance obligation |
| D2 | Object Lock mode: Compliance vs Governance | Governance during pilot, Compliance after the test in 5.1 |
| D3 | Audit store location: same SeaweedFS vs separate domain | Separate domain still recommended and **not provided**: the 2026-12-27 store is a PVC in the same cluster (ADR-0016) |
| D4 | Signing key owner and custody | Separate from writer; follow the encryption document D1/D3 |
| D5 | Log pipeline/store technology | **Decided 2026-12-27:** VictoriaLogs with Fluent Bit (ADR-0016) |
| D6 | Who is the reviewer and how often | Named role other than audit administrator |

## 7. Follow-up implementation tasks (ordered)

1. Prove SeaweedFS 4.41 Object Lock behavior on a disposable cluster (test 5.1); acceptance: recorded results, and an update to the stale `configuration-sources.md` statement.
2. Decide D1, D3, D5 and write them into this document.
3. Segment writer with hash-chained manifest and offline `verify` (test 5.2); acceptance: tamper fixtures fail.
4. Wire the E2/E3 sources from the issue #44 document into the writer; acceptance: test 5.3.
5. Package export and review procedure (5.4); acceptance: clean-machine verification.
6. Add a static gate that fails when a production render lacks the audit bucket Object Lock setting or the three identities.
7. Restore-drill record (E4/E5) format and a first recorded drill.

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | SeaweedFS wiki, S3 API FAQ (Object Lock, versioning): https://github.com/seaweedfs/seaweedfs/wiki/S3-API-FAQ |
| S2 | NIST SP 800-92, Guide to Computer Security Log Management (abstract page): https://csrc.nist.gov/pubs/sp/800/92/final |

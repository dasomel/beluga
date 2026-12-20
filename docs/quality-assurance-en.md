# Beluga Quality Assurance Plan

English | [한국어](quality-assurance-ko.md)

This plan defines quality reviews from requirements through post-release follow-up. It
uses existing repository checks and evidence; it does not replace CI, live-cluster tests,
security review, or the release owner's decision.

For the 0.2.0 live environment and test prerequisites, see the [Colima single-node guide](colima-single-node.md); four-node Vagrant reference re-validation is deferred.

The [release verification matrix](release-verification-matrix.md) lists which check verifies each QA category, with its scope, environment, pass criterion and evidence.

## Objectives and release criteria

| Objective | Measure | Release criterion |
|-----------|---------|-------------------|
| Requirements are verifiable | Acceptance criteria have an owner and evidence source | Every in-scope requirement is accepted or has a recorded exception |
| Changes are reviewed | Pull request review and required repository checks | All required CI checks pass on the exact release commit |
| Security and supply-chain risks are visible | SAST, dependency integrity, SBOM and provenance evidence | No unresolved critical finding without a current, named risk acceptance |
| Runtime behavior is evidenced | Relevant `tests/*.sh` results and environment | Required live checks pass, or an approved exception names the missing evidence |
| Findings are closed deliberately | Owner, severity, due date and closure evidence | No critical finding is silently carried into release |
| Release evidence is reproducible | Generated report records commit, check results and evidence references | Report is generated from a reviewed input file and retained with release records |

## Review lifecycle and ownership

| Phase | Review and cadence | Evidence owner | Reviewer |
|-------|-------------------|---------------|----------|
| Requirements and change scope | At issue/change-package acceptance and whenever acceptance criteria change | Issue or change owner | Product/platform owner |
| Architecture and security | Before implementation for security boundaries, runtime/toolchain changes, and cross-component changes | Design owner | Platform/security reviewer |
| Implementation | Every pull request; review source, manifests, docs and regression coverage | Author | A reviewer other than the author where repository controls permit |
| Verification | Every pull request and again for the exact release commit | Change owner | CI for automated checks; platform owner for live checks |
| Release readiness | Before each release or handover | Release owner | Platform/security/data owners for their evidence areas |
| Open quality findings | Monthly, and before any release | Finding owner | Quality/release owner |
| Lifecycle effectiveness | Quarterly and after a material incident | Quality owner | Platform owner |

The author records a durable evidence reference (CI run URL, test artifact, review, or
approved exception) and the commit it covers. A green static check is not evidence of
live-cluster behavior. Gateway/auth changes require both direct-service and documented
entry-path evidence, following [AGENTS.md](../AGENTS.md).

Escalate a newly discovered critical finding to the quality owner and accountable
platform/security owner immediately; notify the release owner within one business day.
Escalate any overdue critical or high finding to the quality owner and accountable
platform/security owner on the next business day. Escalate a medium or low finding that
is more than 30 calendar days overdue to the project owner. Only the named risk owner may
approve a due-date extension or risk acceptance; record the decision and new date in the
finding. An unresolved critical finding still blocks release readiness unless its
release-specific risk acceptance is current.

## Finding and corrective-action record

Track each finding as a GitHub issue or in the release QA input record. Each finding has
a unique ID, severity (`critical`, `high`, `medium`, or `low`), owner, due date, and one
of these states:

- `open`: corrective work remains; include the next action and due date.
- `accepted`: work remains under an explicit risk acceptance with approver, rationale,
  and expiry date. An expired acceptance does not authorize release.
- `closed`: include closure evidence and the person who verified closure.

Critical findings block release readiness unless the accountable risk owner explicitly
accepts the risk before the acceptance expiry. The acceptance must name the report and
exact candidate commit; the generator rejects an approval scoped to another candidate.
Risk acceptance cannot waive a failed required verification check. Re-open a finding if
closure evidence no longer applies to the report commit.

## Release and periodic QA report

Prepare a JSON evidence record from the actual checks for the candidate commit. The
input format and validation rules are implemented by
[`scripts/generate_release_qa_report.py`](../scripts/generate_release_qa_report.py).
The generator does not run checks or infer results: every check must include its result,
owner, and evidence reference. Keep the input with the release record so the output can
be regenerated.

The JSON record has a `report` object (`name`, `type`, 40-character lowercase `commit`,
`report_date`, `environment`, `owner`), a non-empty `checks` array (`name`, `category`,
`phase`, `result`, `owner`, `evidence`), and an optional `findings` array. `type` is
`release` or `periodic`; periodic reports also require `period_start` and `period_end`
dates. Every report must represent functional, security, data-quality, performance, and
operations evidence. If a category does not apply, include an approved `waived` check
scoped to this report name and commit. Check results are `pass`, `fail`, or `waived`; a
waiver requires an approver, rationale, expiry date, report name, and exact commit.
Finding records require `id`, `severity`, `status`, `owner`, `due_date`, and `summary`.
Closed findings also require `closure_evidence` and `verified_by`; accepted findings
require an explicit `risk_acceptance` with approver, rationale, expiry date, report name,
and exact commit.

```bash
python3 scripts/generate_release_qa_report.py \
  --input path/to/qa-evidence.json \
  --output path/to/qa-report.md
```

The report records the source commit, check results, finding states, active risk
acceptances, and a derived readiness status. A `NOT READY` result requires corrective
action or a valid risk acceptance; it is not a release approval. The release owner
reviews the report and records the final decision separately.

### Generating the release acceptance report from a live run

`make acceptance-report` (Issue #23) runs the live run-all checks against a commit and fills in the
JSON record for you:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml make acceptance-report RELEASE_REV=<40-hex sha> \
  ACCEPTANCE_OWNER=<name> ACCEPTANCE_ENV="<cluster description>" \
  PREFLIGHT_META=dist/preflight/drift-<sha12>-<UTC>.json.meta.json   # optional, but see below
```

Leaving out `PREFLIGHT_META` is allowed, but the run then always exits 1. `make:release-preflight`
is release-critical, so it is recorded as not run and counts as a `fail` check, however the tests
turn out.

It needs a clean checkout at `RELEASE_REV` and exits 2 otherwise. It runs each matrix entry that
`tests/run-all.sh` invokes and records the result: exit 0 is a pass; a non-zero exit or a timeout
is a fail (`ACCEPTANCE_TIMEOUT` seconds per test, default 1800). Opt-in entries without their flag
are recorded as `not-run` and do not become checks. A release-critical entry that was not run
(today only `make:release-preflight` without `PREFLIGHT_META`) becomes a `fail` check whose
evidence says why. It writes per-test logs, `results.json`, `qa-input.json` (one check per
executed entry, phase `release-acceptance`, evidence = `<log> sha256:<hex>`, plus a note when the
log has SKIP lines that must be checked against the matrix pass criterion) and `qa-report.md` to
`dist/acceptance/<sha12>-<UTC>/`. The report is rendered
by the generator above, so the generator decides readiness. The runner never writes waivers,
approvals or findings. A category with no executed check (today `performance`) leaves the report
`NOT READY`. Add an approved `waived` check or findings to `qa-input.json` and re-run the generator
when the release owner decides to. The script's own exit code is 0 when every release-critical
entry ran and passed, 1 when one failed or was not run, and 2 when the run is unverifiable.
Through `make` any failure is make's exit 2. The script's code is printed in its
`ACCEPTANCE ... (exit N)` line and in make's `Error N`. To rebuild
`qa-input.json` and `qa-report.md` from a recorded run without a cluster:

```bash
python3 scripts/release/acceptance_run.py --from-results dist/acceptance/<run>/results.json
```

`results.json` uses schema `beluga-acceptance-results/v2`. It records the preflight meta file's
path and sha256, and the drift report's sha256 when that file existed. `--from-results` still
reads v1 records, which have no drift report hash, and exits 2 on any other schema. If the
recorded meta file still exists, its sha256 must match, the stored fields must equal the file's,
and the verdict is derived again from the file with the same rule as the live run. A recorded
drift report hash is checked again if that file exists; if it is gone, the evidence says
`[drift report not available, not re-checked]`. Any mismatch exits 2, and so does a recorded
path that exists but is not a regular file (a directory, FIFO or device). If the meta file is
gone, only the stored fields are checked. The output and the preflight check's evidence then say
`preflight verified from stored fields only (meta file not available)`.

Run generator regression checks with:

```bash
make test-qa-report
```

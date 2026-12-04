# Releasing

English | [한국어](RELEASING-ko.md)

The first tagged release was `v0.1.0` (2026-10-15). This document defines the procedure
for cutting each release.

The 0.2.0 live evidence comes from the [Colima single-node lab](docs/colima-single-node.md); four-node Vagrant reference re-validation is deferred.

## Versioning

Beluga itself does not ship a versioned artifact (it is IaC that pulls upstream
component images at deploy time). When a release is cut, tag the repository state with
Semantic Versioning (`vMAJOR.MINOR.PATCH`) describing the platform definition, not any
single component.

Component/image versions are tracked independently in [VERSIONS.md](VERSIONS.md), which
remains the single source of truth regardless of repository tags.

## Release procedure

1. Ensure `main` is green: `make lint` and `make validate` pass in CI
   ([.github/workflows/ci.yml](.github/workflows/ci.yml)).
2. Generate and review the [release QA report](docs/quality-assurance-en.md) from the
   evidence for the exact candidate commit; record the final release decision separately.
3. Confirm `VERSIONS.md` reflects the actual deployed images (no drift between declared
   and `values.yaml`-referenced images).
4. Update [CHANGELOG.md](CHANGELOG.md) and [CHANGELOG-ko.md](CHANGELOG-ko.md), moving
   `[Unreleased]` entries under the new version heading.
5. Tag the commit: `git tag -a vX.Y.Z -m "vX.Y.Z"` and push the tag. This triggers
   [release.yml](.github/workflows/release.yml), which blocks on the vulnerability/license/SBOM
   gates and publishes the attested evidence bundle (see [docs/development.md](docs/development.md)).
   `sast.yml` uses `cancel-in-progress`, so a later push to `main` can cancel its run for the
   tagged commit; the gate then fails closed. Wait for SAST to finish (or re-run it on `main`)
   for the tagged commit, then re-run the failed `Release` workflow. Re-running is safe: an
   existing release is kept only if its assets come from the same workflow run (identical except
   the run attempt recorded in `manifest.json`); a release from a different run fails the job.
6. If the release changes deployed component versions, re-run
   `bash scripts/generate-sbom.sh` against a live cluster and archive the output
   alongside the release notes (see [NOTICE](NOTICE) for the SBOM process).

## Egress block on a release run

Both `release.yml` jobs run Harden-Runner in `egress-policy: block` (D-CI-EGRESS-1, #103). Their
allow-lists come from the audit logs of the v0.1.0 and v0.2.0 release runs, plus the Docker Hub
hosts that `make validate` now needs for the OPA image (details:
[docs/upstream-artifact-verification.md](docs/upstream-artifact-verification.md) section 3.5).
Release runs are rare, so a missing host shows up only at the next release: the step that needed it
fails, and the Harden-Runner post-step log of that job shows `domain not allowed: <host>`.

A tag runs the `release.yml` of the tagged commit, so re-running the failed workflow cannot pick
up a fix. Fallback:

1. Read the post-step log and note every `domain not allowed` host.
2. Open a PR to `main` that adds those hosts to that job's `allowed-endpoints` (exact `host:port`,
   no wildcard). If the cause is unclear, the PR instead sets that job's `egress-policy: block` back
   to `audit` (a one-line revert) and adds the job to `scripts/ci/harden-runner-baseline.yaml` with
   `allow: audit`, a reason and `issue: 103`, which G25 requires. Either PR needs the independent
   review like any other.
3. Release from the merged commit. The `gate` job and every other networked step of `release` run before
   `Publish GitHub release`, so a block in any of them leaves no release behind: delete the unpublished tag
   (`git push origin :refs/tags/vX.Y.Z`) and tag the fix commit with the same version, or tag the next
   patch version. If the block hit `Publish GitHub release` itself, a release may already exist
   without all its assets; check it with `gh release view vX.Y.Z` and delete a partial release
   (`gh release delete vX.Y.Z`, keeping the tag step above) before re-tagging, otherwise the re-run
   branch finds it, its assets differ from the new bundle and the release fails again.
   A block at or after `Attest build provenance` leaves the attestations already stored: they stay bound
   to `refs/tags/vX.Y.Z` and the old commit. Prefer tagging the next patch version in that case, so the
   reused tag ref does not carry attestations for two commits (byte-identical files such as `LICENSE`
   would verify against both).
4. After an `audit` fallback, read that run's post-step log, set the job back to `block` with the
   observed hosts and remove the baseline entry (the baseline should only shrink).

## Rollback

Because Beluga deploys nothing but declarative manifests pulled at apply time, rollback
is `git revert` on the offending commit followed by an ArgoCD sync — there is no
separate binary artifact to roll back. Cluster-side rollback specifics (PVC data loss
risk on `StatefulSet` recreation, ArgoCD `selfHeal` interaction) are documented per
incident in [docs/mistakes-log.md](docs/mistakes-log.md).

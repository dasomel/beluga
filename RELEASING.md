# Releasing

English | [한국어](RELEASING-ko.md)

The first tagged release was `v0.1.0` (2026-10-15). This document defines the procedure
for cutting each release.

The 0.3.0 live evidence comes from the four-node Vagrant reference, rebuilt from zero on 2026-12-28. The 0.2.0 evidence came from the [Colima single-node lab](docs/colima-single-node.md).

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
5. Immediately before tagging, run `make release-pull-check` on the commit to be tagged (needs
   network access to the public registries; it is not part of CI). It asks each registry whether
   every digest-pinned image reference in the tracked files still has its manifest: an upstream that
   re-pushes a tag can delete the superseded digest (#777). Only exit 0 passes. `MISSING` (HTTP 404)
   means the pin must be replaced before tagging; `UNCHECKED` (network, authentication, rate limit,
   server error or a pin the scan cannot resolve) is not a pass either: fix the cause and run it
   again. Record the date and the summary line. It checks the top-level manifest only, not platform
   child manifests or layer blobs, and a pass does not promise the digest stays available afterwards.
   The script reads the files in the working tree, so run it on a clean checkout of that commit
   (`git status --porcelain` prints nothing). `make` reports both failures (script exit 1 missing,
   exit 2 unchecked) as its own exit 2: read the summary line, or run
   `python3 scripts/release/pull_check.py` directly to get the script's exit code.
6. Tag the commit: `git tag -a vX.Y.Z -m "vX.Y.Z"` and push the tag. This triggers
   [release.yml](.github/workflows/release.yml), which blocks on the vulnerability/license/SBOM
   gates and publishes the attested evidence bundle (see [docs/development.md](docs/development.md)).
   `sast.yml` uses `cancel-in-progress`, so a later push to `main` can cancel its run for the
   tagged commit; the gate then fails closed. Wait for SAST to finish (or re-run it on `main`)
   for the tagged commit, then re-run the failed `Release` workflow. Re-running is safe: an
   existing release is kept only if its assets come from the same workflow run (identical except
   the run attempt recorded in `manifest.json`); a release from a different run fails the job.
   The bundle also carries the Trivy reports of that verified `sast.yml` run (#31), which the gate
   downloads as workflow artifacts. Those artifacts are kept for 90 days, so tagging a commit whose
   `sast.yml` push run is older than that fails closed at the download step. Re-run SAST for the
   commit first (GitHub allows re-running a run only within 30 days of it; for an older commit,
   tag a newer `main` commit instead), wait for it to succeed, then tag or re-run `Release`. Once a
   release is published, re-running SAST for its commit changes the recorded run attempt, so a
   later re-run of `Release` builds a different bundle and its publish check refuses it.
   Also, `make validate` compares data contracts with the current `origin/main`. Once `main` has gained a
   contract approval record (`policies/contract-approvals.json`, #91) that an older tag does not contain,
   re-running `Release` for that tag fails as "append-only". Do not edit or remove the record: tag a newer
   `main` commit as the next version. To only check the old commit locally, run
   `make validate CONTRACT_BASE_REF=HEAD` on it (this compares nothing with a base and publishes nothing).
7. If the release changes deployed component versions, re-run
   `bash scripts/generate-sbom.sh` against a live cluster and archive the output
   alongside the release notes (see [NOTICE](NOTICE) for the SBOM process).

## Egress block on a release run

Both `release.yml` jobs run Harden-Runner in `egress-policy: block` (D-CI-EGRESS-1, #103). Their
allow-lists come from the audit logs of the v0.1.0 and v0.2.0 release runs, plus the Docker Hub
hosts that `make validate` now needs for the OPA image and, in `gate`, `release-assets.githubusercontent.com`
for the exactly pinned Node download (D10, owner-approved 2026-12-14) (details:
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

## UI compatibility check

Manual, before tagging, because no automated browser check exists yet and the automated axe-core smoke (`manager/packages/web/src/a11y.axe.test.tsx`, run by `npm test`) runs under jsdom, which has no layout engine: color contrast, focus visibility and real-browser behavior still need this manual pass. Background and the confirmed baseline: [UI compatibility baseline](docs/ui-compatibility-baseline.md) (issue [#28](https://github.com/dasomel/beluga/issues/28)). Record each result as observed (who, browser version, date) or "not run"; do not tick a box that was not run.

1. Browser matrix: open Beluga Manager (`https://manager.<baseDomain>`) at a width of 1280 px or more in the last two stable versions of Chrome, Edge, Firefox and Safari; sign in, visit every main view, sign out.
2. Keyboard only: complete sign-in, navigation, a table, a dialog and the topology graph without a mouse; focus is always visible and never trapped.
3. Screen-reader smoke on the main views (for example VoiceOver on Safari, NVDA on Firefox): page titles, landmarks, table and status names are announced; status is never color only.
4. Zoom 200% (WCAG 2.2 SC 1.4.4 Resize Text; the stricter SC 1.4.10 Reflow at 320 CSS px is not part of this check): no clipped or overlapping content, no horizontal scroll for normal reading.
5. Light and dark theme (`beluga_theme` in localStorage): repeat the checks above for both.
6. Gateway entry points: `http://<name>.<baseDomain>` answers with a redirect to HTTPS, and an unauthenticated visit to a gateway-OIDC host (`flink`, `filer`, `catalog`) lands on the `sso` host.

## Rollback

Because Beluga deploys nothing but declarative manifests pulled at apply time, rollback
is `git revert` on the offending commit followed by an ArgoCD sync — there is no
separate binary artifact to roll back. Cluster-side rollback specifics (PVC data loss
risk on `StatefulSet` recreation, ArgoCD `selfHeal` interaction) are documented per
incident in [docs/mistakes-log.md](docs/mistakes-log.md).
A revert alone does not stop a compromised dependency from coming back; use the
[compromised dependency](#compromised-dependency) procedure below for that.

## Compromised dependency

When an advisory or registry notice says a version Beluga pins is compromised, yanked or
withdrawn (D-UPS-26, #103):

1. **Quarantine it.** On a `fix/` branch, add an entry to
   [`policies/quarantine.yaml`](policies/quarantine.yaml) (schema in the file header): `ecosystem`
   (`upstream-artifact`, `oci-image`, `pypi`, `npm`, `github-action`), the exact `name` and
   `version` and/or `digest`, `reason`, `source` (advisory URL or ID), `date`, `issue`.
   **Prefer the `sha256` digest whenever the advisory gives one** (upstream artifacts, images, PyPI
   distributions): a digest matches its hex in every scanned file whatever the spelling around it.
   Names and versions are matched after normalising only these spellings (#666): URLs by RFC 3986
   form (scheme/host case, default port, http/https, userinfo, unreserved `%`-escapes, trailing
   slash; an entry without a query matches any query); PyPI versions by PEP 440 (`1.0` ==
   `1.0.0`, `1.0RC1` == `1.0rc1`, local labels, `==1.0.*` pins) in every `==` clause of a
   specifier list; an action `owner/repo` also at every sub-path and reusable workflow; an image
   `name:tag` also after `docker://` and behind a mirror prefix that names the source registry
   (`mirror/docker.io/library/nginx:1.2`). **Not covered, so use a digest:** files under `docs/`,
   oversized binaries, URL dot segments, IDNA hosts, `%2F` and redirects to another host (such as
   `objects.githubusercontent.com`), YAML folded `uses: >-` values, image proxy paths without the source registry and tags split
   across YAML keys, PyPI `name @ url` references and ranges, references built at run time.
2. **See every pin.** `python3 scripts/ci/check-quarantine.py` (also in `make validate`) now fails
   and names each file and line that still pins the entry: lock lines, `VERSIONS.md` records,
   Dockerfile `FROM` and download hashes, chart values, requirements/pylock files,
   `manager/package-lock.json`, workflow `uses:`.
3. **Replace the pins.** Move each to a clean version or digest the usual way, never by editing
   the hash alone: `VERSIONS.md` and the rendered digests (D-UPS-15 to 18), the
   `configs/upstream-artifacts.sha256` line with a locally recomputed SHA-256, the Python locks
   regenerated (`scripts/ci/regenerate-runtime-pylocks.sh`, hashed `requirements*.txt`), `npm` in
   `manager/` (`npm install <pkg>@<clean>` so the lock changes), the action SHA. If no clean
   version exists, remove the dependency or revert the commit that introduced it (`git revert`,
   section above).
4. **Gate, review, merge.** `make lint` and `make validate` pass (the quarantine gate reports
   `0 matching pins`), CI is green, an independent reviewer posts `independent-review` on the
   head SHA, then merge.
5. **Roll out and verify.** ArgoCD syncs `main`; confirm the Applications are `Synced`/`Healthy`
   and the running pods use the new digest
   (`kubectl get pods -A -o jsonpath='{..imageID}'` must not show the quarantined digest). Images
   built from this repository (Manager, dbt, Flink) need a rebuild and the new digest pinned. Rotate
   credentials the compromised artifact could read (it ran in the cluster or on a runner) and note
   the incident in the release notes when a published release shipped it.

**Removing an entry:** keep entries; they stop the version from being pinned again. Remove one only
when its `source` withdraws the advisory, citing that in the PR, through the same review path.

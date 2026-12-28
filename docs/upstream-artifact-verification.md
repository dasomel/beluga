# Upstream Artifact Verification (Proposal)

English | [한국어](upstream-artifact-verification-ko.md)

Refs issue #103 ("[P0][Security][Supply Chain] Fail-Closed Build Dependency and Upstream Artifact Verification").

> **Status: PROPOSAL. Documentation only.** No workflow, script, chart, lock file, `VERSIONS.md` or policy is changed by this
> document. Every statement about the repository carries a `file:line` reference read at the commit this document was written
> against (`332b92c`). Statements about live state come from read-only `kubectl get` on 2026-10-07 and have no `file:line`; they
> must be re-verified. External facts cite a source `[S#]` (see [Sources](#sources), accessed 2026-10-07); where no official
> statement was found the text says so. Items marked **Proposed** or **Owner decision** have no basis in the repository and need
> owner approval first.

Builds on the gate inventory in [`security-gates.md`](security-gates.md): this document cites gate ids (G15, G16, G17, G19, G24)
rather than restating them, and does not contradict its findings (G15 verifies upstream manifests by SHA-256 but allow-lists two
unverified installers; there is no CVE scan of dependencies). Sibling proposals for the other issues named in #103 (#10, #100,
#37) are separate documents; this one owns the **inventory and verification of what is fetched**, plus cooling, egress,
quarantine and offline use.

The incident the issue cites (a compromised maintainer publishing a package that runs code during build) is taken from the
issue text; it was not re-verified here. The threat model is used only as stated: a fetched artifact is executable, untrusted
input.

## 0. Implemented on 2026-12-01 (first increment of #103)

This section supersedes the rows and statements below where they disagree; sections 1-6 keep the
2026-10-07 baseline for the record.

- **#757 version refresh (2026-12-21, owner-approved targets):** the pins described in this section moved to k3s
  `v1.36.7+k3s1` (installer and both binaries; `install.sh` is byte-identical to the v1.36.6+k3s1 one), Helm CLI
  `v4.3.3` (bootstrap tarballs and the CI `azure/setup-helm` pin, a major version: both charts render YAML-equal to
  v3.16.4), Vagrant box `0.3.7`, Cilium chart `1.20.5`, MetalLB chart `0.16.2`, Argo CD `install.yaml` `v3.6.4`,
  cert-manager `v1.21.3` and the DNS probe `busybox:1.38@sha256:850f8d5d...`. Every new lock entry was re-downloaded
  and its SHA-256 recomputed locally (boxes: catalog, release `BOX-SHA256SUMS` and GitHub asset digest agree), and the
  upstream image inventory (`scripts/ci/bootstrap-upstream-images.yaml`) was redone from the new bytes. The bullets
  below keep the versions of their own date.

- **D-UPS-2, Helm (row 4):** `scripts/cluster/03-cni-metallb.sh` installs Helm v3.16.4 from the exact
  release tarball for the node architecture (`amd64` or `arm64`) through `fetch_verified`; both tarballs
  are SHA-256 pinned in `configs/upstream-artifacts.sha256` (the upstream `.sha256sum` files and a local
  recomputation agreed). `get-helm-3` from the `main` branch is gone. An unknown architecture, a lock miss
  or a mismatch stops the bootstrap.
- **D-UPS-3, k3s (row 3):** `scripts/cluster/02-k8s-init.sh` fetches the k3s installer script from the
  `v1.36.6+k3s1` tag through `fetch_verified` (pinned) and runs it, instead of piping `get.k3s.io` to `sh`.
  The tagged script differs from what `get.k3s.io` served on 2026-12-01 only in SUSE/Fedora/CoreOS
  detection branches; the Ubuntu path is identical.
- **D-UPS-7, k3s binary (row 3), owner-approved recommended option 2026-12-01:** the binary is pinned to
  the exact release `v1.36.6+k3s1` instead of the channel `v1.36` (D16). `02-k8s-init.sh` fetches `k3s`
  (amd64) or `k3s-arm64` from the release through `fetch_verified` against a hash recorded in
  `configs/upstream-artifacts.sha256`, installs it to `/usr/local/bin/k3s`, and runs the pinned installer
  with `INSTALL_K3S_SKIP_DOWNLOAD=true`. With the channel or `INSTALL_K3S_VERSION` alone the installer
  would download the binary and check it only against `sha256sum-<arch>.txt` from the same release, so a
  replaced release would still pass. The recorded hashes equal the release checksum files and a local
  recomputation, and on 2026-12-01 `master-1` and `worker-1` (arm64) ran exactly the pinned `k3s-arm64`
  (`sha256sum /usr/local/bin/k3s`). **Upgrade procedure:** bump `K3S_VERSION` and the three literal URLs
  in `02-k8s-init.sh`, the three lock entries (installer, `k3s`, `k3s-arm64`; take each hash from the
  release's `sha256sum-<arch>.txt` and recompute it locally) and the two `VERSIONS.md` k3s rows together;
  the gate fails if they name different releases. Running nodes are not upgraded by this script.
- **D-UPS-4/5/6, CI gate (`scripts/ci/check-upstream-artifacts.py`, already in `make validate`):**
  - scans `scripts/**/*.sh` and `csp/**/*.sh` (Terraform directories excluded by repo-relative path)
    as logical lines, with backslash continuations joined;
  - rule `remote-exec`: `curl`/`wget` piped (through any filters, `sudo`, `env`, `VAR=value`) into a
    shell or into `python`/`perl`/`ruby`/`node` reading stdin; `<(curl ...)`; `$(curl ...)` under
    `sh -c`, `eval` or `source`; `kubectl ... -f URL`, `-f=URL`, `--filename URL`, `--filename=URL`;
  - rule `file-download`: `curl` writing to a file (`-o`, attached `-o/path`, `-O`, `--remote-name`,
    `--output`, `>`/`>>`), `wget` saving a file, either piped into an unpacker (`tar`, `unzip`, `tee`,
    ...). Output to `/dev/null` (connectivity probe) and loopback test traffic are allowed. A download
    is also allowed when every file it writes is checked against a literal hash in the same command
    with `sha256sum -c` (the Flink image pattern; in `Dockerfile*` only in the strict D-UPS-14 shape below).
    `fetch_verified` itself is the one implementation file exempt from this rule;
  - `Dockerfile*`: each `&&`/`;`/`|` segment of a `RUN` must use `--require-hashes` for a Python
    package install (comments do not count), `RUN` must not hit either rule above, and `ADD` from a
    URL needs `--checksum=sha256:<64 hex>`;
  - rule `k3s-binary` (D-UPS-7, no exception): a k3s install by channel, or any installer run without
    `INSTALL_K3S_SKIP_DOWNLOAD=true`, fails;
  - exceptions are keyed by (rule id, repo-relative file, line fragment), carry owner, reason and
    issue, and are accepted only for the rules in `EXCEPTABLE`, which is empty since D-UPS-7 removed the
    last one (the k3s channel). Self-tests check that the reverts to `curl -sfL https://get.k3s.io | ... sh -`
    and to a channel install both fail. Missing fields, an exception for another rule, or a stale
    exception fail the gate;
  - D-UPS-6: the k3s installer and Helm tarball URLs must be lock-pinned wherever they appear,
    including the Kakao egress probe, and the `VERSIONS.md` rows `Helm CLI (bootstrap)` and
    `k3s installer script` must equal the versions in the lock (one version each).
  Negative fixtures cover each rule and each bypass form above; the helper's existing fixtures cover
  hash mismatch, lock miss, malformed lock and download failure. The self-tests pass under Debian
  bookworm's and Ubuntu 24.04's `mawk`.
- **The gate is a line-based heuristic.** Known limits: a URL held in a variable and then executed or
  saved (`curl "$URL" -o f`, `bash "$INSTALLER"`), downloads inside other languages (Python
  `urllib`/`requests`, Node `fetch`), commands assembled at run time, and files outside
  `scripts/`, `csp/` and `Dockerfile*` (chart templates, workflows, Makefile) are not detected.
  Review remains the control for those.
- **Row 46:** `demo/clickstream-gen/requirements.txt` now carries both PyPI hashes of `kafka-python-ng`
  2.2.2 and the Dockerfile installs with `--require-hashes` (the image built on 2026-12-01).
- **D-UPS-1, helper portability:** `verified-fetch.sh` validated lock lines with an `{64}` repetition
  that old `mawk` (Debian bookworm's default `awk`) does not support, so it rejected every lock file
  there. This was the cause of the `check-upstream-artifacts.py` failure in the python:3.12-bookworm
  validation container. Ubuntu 24.04's `mawk` supports it, so CI on `ubuntu-latest` was not affected.
  It now uses `length()` plus a character class.

- **D-UPS-9, Helm chart archives (#103):** the Cilium 1.20.0, MetalLB 0.16.1 and Flink Kubernetes
  Operator 1.16.1 chart archives are pinned by exact URL and SHA-256 in `configs/upstream-artifacts.sha256`.
  Bootstrap fetches them with `fetch_verified` and installs local `.tgz` files; no Helm repository is added.
  `check-upstream-artifacts.py` enforces this in two layers: a token rule rejects `helm repo add`, `pull`/`fetch`,
  `--repo`, HTTP(S)/OCI chart URLs and `repo/chart` references, and an exact allowlist (`HELM_LINES`) requires every
  non-comment shell line that mentions the Helm binary (also after deleting whitespace, quotes and backslashes) to
  equal a reviewed line, with stale entries failing. It prevents unreviewed drift; deliberately hidden indirection
  (e.g. a binary name built at run time) is left to the independent review gate. The
  Flink install no longer swallows failure with `|| true`: the exact archive and idempotent
  `upgrade --install` make failure meaningful and retrying the bootstrap is safe. Apache publishes
  `.sha512` and `.asc` beside the Flink archive; the lock SHA-256 is the enforcement gate. Index digests
  for all three charts matched the locally computed archive SHA-256. Static checks do not verify live
  installation.

- **D-UPS-13, Vagrant box (#103, 2026-12-08):** `configs/cluster.env` is the single source of the box:
  `BOX_NAME` (`dasomel/ubuntu-26.04-xfs`), `BOX_VERSION` (exact, `0.3.6`) and `BOX_URL` (the kube-ready-box catalog
  `https://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json`). The Vagrantfile reads all three with no
  default and sets `config.vm.box`, `config.vm.box_version` (Vagrant reads `X.Y.Z` as `= X.Y.Z`) and
  `config.vm.box_url`; a missing key or a non-`X.Y.Z` version stops Vagrant. The SHA-256 of each provider's `.box`
  for that version (vmware_desktop arm64, virtualbox amd64) is in `configs/upstream-artifacts.sha256`; the catalog
  checksum, the release's `BOX-SHA256SUMS` and the GitHub asset digest agreed (the 2 GB files were not re-hashed
  locally). 0.3.6 is what the running Vagrant cluster uses: the `box_meta` of all four machines records
  `0.3.6`/`vmware_desktop`, so the pin changes nothing for existing VMs. The catalog's newest version is 0.3.7; moving
  to it is a separate design change.
  - *Why the catalog URL:* without `box_url` Vagrant resolves the name on Vagrant Cloud (HCP Vagrant), which only has
    `1.1.0` and `0.1.0` of this box (no checksums) and is being decommissioned (HashiCorp's
    [HCP Vagrant end-of-life page](https://developer.hashicorp.com/hcp/docs/vagrant/hcp-vagrant-eol); its published dates have changed over time, so none is relied on here).
    The pin does not depend on the shutdown date: 0.3.6 is not on Vagrant Cloud (checked 2026-12-08). The 0.3.x line is
    published in the kube-ready-box catalog, the source the host's installed boxes were added from.
  - *How the hash is enforced:* for a catalog URL Vagrant verifies the download against the catalog's checksum and
    ignores `box_download_checksum` (that applies to a direct `.box` URL, and a direct URL cannot take a
    `box_version`: Vagrant raises `BoxAddDirectVersion`). So `scripts/up.sh` runs
    `scripts/cluster/vagrant-box-pin.py preflight` before `vagrant up`: it reads `vagrant box list` and, unless the
    pinned version is installed for the provider **and** the host's architecture, runs `verify-catalog`, which fetches
    the catalog over HTTPS and stops unless its `BOX_VERSION` entry for that provider and architecture is exactly one
    entry with the locked URL and SHA-256. An existing host with the box installed for its architecture does not need
    the network for this.
  - *Host architecture (follow-up, 2026-12-08):* the helper derives it the way Vagrant 2.4 does for the default
    `box_architecture :auto` (`VAGRANT_HOST_ARCHITECTURE` if set, else the CPU name mapped to `amd64`/`i386`/`arm64`)
    and matches it against the `(arch, ...)` that `vagrant box list` prints. A box listed without an architecture, an
    unknown CPU name or a Python running under Rosetta counts as undetermined, and then the catalog is checked (fail
    closed). Before this follow-up the installed check matched name, version and provider only, so a 0.3.6 box
    installed for another architecture skipped the check while Vagrant downloaded the host's architecture.
  - *Which catalog entries are checked (decision, 2026-12-08):* only the entry for the host's (provider,
    architecture), and that architecture must be pinned in the lock. Vagrant 2.4 downloads the exact architecture
    match, so entries for other architectures are not what this host downloads: they are logged as ignored, not
    failed, and a catalog that later adds, say, an `i386` entry does not block an `arm64` host (an `amd64` entry on
    Apple Silicon is the exception below). When the host
    architecture is undetermined, every pinned architecture of the provider must match and an unpinned one fails.
    Alternative not chosen: keep rejecting the whole provider when the catalog offers any unpinned architecture
    (stricter, but it blocks hosts whose own architecture is pinned and verified, for an entry they never use; the
    one entry such a host could still use, `amd64` on Apple Silicon, is covered by the exception below).
    Exceptions (review follow-up): on Apple Silicon a Vagrant running under Rosetta beside a native Python would
    pick `amd64`, so on such a host an `amd64` entry the catalog offers must also be pinned and match (unless
    `VAGRANT_HOST_ARCHITECTURE` fixes Vagrant's choice). This runs only when the catalog is checked: a host whose own
    `arm64` box is already installed skips it, so a Rosetta Vagrant there that would download an offered `amd64` box
    is not caught (known limitation, kept so an installed host needs no network; set `VAGRANT_HOST_ARCHITECTURE` or run
    `verify-catalog` to cover it). A version entry that Vagrant (`Gem::Version`) treats as
    equal to `BOX_VERSION` but spells differently (`0.3.6.0`, ` 0.3.6 `, `0.03.6`) fails the check, because Vagrant
    could take it instead of the checked entry.
  - *Static gate (`make validate`):* `vagrant-box-pin.py check` and `tests/test_vagrant_box_pin.py` fail when the pin is
    incomplete or loose (constraint, range, two-part version), when the Vagrantfile sets a literal or extra box
    setting (`box_download_checksum`, `box_download_insecure`, a per-machine box, an `ENV` override), when the lock has
    no `.box` for the default provider or one for another version or box, or when the `VERSIONS.md` "Ubuntu Box" row
    disagrees. `check-upstream-artifacts.py` also ties that row to the locked `.box` version.
  - *Release SBOM:* `generate_sbom.py` emits one component per locked `.box` (name `dasomel/ubuntu-26.04-xfs`,
    version `0.3.6`, SHA-256, release download URL, `beluga:scope=host-install`, the provider, the architecture and
    the catalog URL). The default provider's file is `required`, the other `optional`. Generation fails when the box
    is unpinned. The box's own contents (OS packages) are not inventoried.
  - *Alternatives not chosen:* (a) `box_version` alone: a fresh host fails (Vagrant Cloud has no 0.3.6), or with a
    loose constraint ranks the old 1.1.0 above 0.3.x; (b) a direct `.box` URL plus `box_download_checksum`: Vagrant then
    enforces the repository hash itself, but the box is added as version `0`, `box_version` cannot be set, and the
    already installed 0.3.x boxes no longer match; (c) catalog checksum only, with no repository hash: whoever controls
    the catalog could change the box and its checksum together.
  - *Residual:* `vagrant-box-pin.py` and Vagrant each read the catalog, so a catalog swapped between the two reads is
    not caught. A bare `vagrant up` without `scripts/up.sh` relies on the exact version and the catalog checksum
    only. The catalog redirects to the project's own Pages domain (`cne.io.kr`).
  - *Upgrade or another box:* `BOX_NAME` stays overridable in `configs/cluster.env` but only together with the pin.
    Change `BOX_NAME`, `BOX_VERSION` and `BOX_URL` together, replace the `.box` lock lines with the new version's
    catalog checksums (compare them with the release's `BOX-SHA256SUMS`), and update the `VERSIONS.md` "Ubuntu Box"
    row. The gate fails until all of them agree. A version bump is a design change; existing VMs keep their box until
    they are recreated.

- **D-UPS-14, Flink jar substitution gate (#103, 2026-12-08):** the four Flink connector jars are no longer
  downloaded by the chart at pod start. `images/flink/Dockerfile` bakes them with `curl -fsSL -o /opt/flink/lib/<jar>
  <repo1.maven.org URL>` and checks them in the same `RUN`, under `set -eu`, with
  `printf '%s\n' '<sha256>  <path>' ... | sha256sum -c -`. The image build (`.github/workflows/flink-image.yml`, on pull
  requests and `main` pushes that touch `images/flink/**`) therefore fails on a hash mismatch at build time. Nothing in
  the always-on CI guaranteed that structure, though: an edit could add a download without a hash line, move or drop
  the check, or mask it with `|| true`, and only the path-filtered build would notice, or nothing would.
  - *Static gate (every PR, `make validate`):* `check-upstream-artifacts.py` passes every `Dockerfile*`, `dockerfile`,
    `dockerfile.*`, `*.Dockerfile`, `*.dockerfile`, `Containerfile*`, `containerfile` and `containerfile.*` (not
    `*.dockerignore`) to `scripts/ci/dockerfile_verified_downloads.py`.
    **Line and character rules:** the file is read as bytes and decoded as strict UTF-8 (invalid bytes fail; a leading
    UTF-8 BOM is dropped, as BuildKit does); lines are split on `\n` only, with one line-final `\r` dropped (CRLF is
    fine). Python and BuildKit disagree on other line breaks and on what counts as whitespace (BuildKit trims with Go's
    `unicode.IsSpace` when it decides that a line is blank or a comment), so every scanned Dockerfile fails on a control
    character other than tab, newline and a line-final `\r` (C0, DEL, C1), on any other Go whitespace character
    (U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000) and on U+FEFF other than the
    leading BOM, and a Dockerfile with a download `RUN` must be plain ASCII. Non-ASCII text such as Korean comments
    stays valid in Dockerfiles without a download. Every scanned Dockerfile also fails on the `escape` and `check`
    parser directives and on a `syntax` directive other than exactly `docker/dockerfile:1` (used by the two Manager
    images), found in the leading comment block with case-insensitive keys and blanks around `=` (any other `syntax`
    value, including another pinned `docker/dockerfile` version, is rejected by design; changing it is a reviewed edit
    of `ALLOWED_SYNTAX`); on a leading `//` directive line (BuildKit also reads `// syntax=`, also after a `#!` line)
    and on a file that is a JSON object with a `syntax` key (BuildKit's other syntax-detection form); and on an
    instruction keyword that is not plain ASCII (BuildKit lower-cases keywords with Go's `strings.ToLower`, which
    folds U+0130 to `i` and U+212A to `k`). The parser also trims with the full Go whitespace set, so it would
    still match BuildKit if that list were loosened. Under these rules the gate joins instructions as BuildKit does: a
    trailing backslash continues, the next line is appended with no separator, and blank and comment lines inside a
    continuation are skipped instead of ending it (the gate's own Dockerfile scan uses the same parser).
    A download `RUN` is a `RUN` that mentions `curl` or `wget`, also after removing quotes and backslashes (`c'u'rl`).
    Each download `RUN` must start with `set -e` (`-eu`, `-o errexit`) and never run `set +e`/`set +o errexit`; each
    download is `curl -f... -o <absolute path> <url>` or `wget -O <absolute path> <url>` with an `https` URL on
    `repo1.maven.org` (no userinfo, port, query or fragment) whose basename equals the output name; exactly one
    `printf '%s\n' ... | sha256sum -c -` pipeline follows all downloads and stands alone between `;` separators (no
    `&&` or `||` around it, no later pipe stage, no `--ignore-missing`; `pipefail` is not required because
    `sha256sum` is the last stage); every download has exactly one 64-hex line and every line names a download (no
    orphan, no duplicate, no file downloaded by two `RUN`s). Only `set`, `curl`, `wget`, `printf`, `sha256sum`,
    `mkdir`, `chown` and `chmod` may appear (only the last three after the check), so `true`, `:`, `exit`, `mv`, `cp`,
    redirections, `$`/backtick expansion, comments, heredocs and the exec form fail.
    **File allowlist:** a file with a download `RUN` may contain exactly one stage whose `FROM` is a literal
    `image@sha256:<64 hex>`, and otherwise only `ARG` (names in `ALLOWED_ARGS`, now `VCS_REF`, because a build
    argument is an environment variable of `RUN`, for example `PATH`), `LABEL`, `USER` and download `RUN`s. Any other
    instruction (`ENV`, `COPY`, `ADD`, `WORKDIR`, another `RUN`, `ONBUILD`, `SHELL`, `HEALTHCHECK`, `VOLUME`, ...), a
    second stage, a heredoc (`<<`) anywhere and a parser directive (`# syntax=`, `# escape=`, `# check=`) fail with a
    message that the gate must be extended in a reviewed change. For a file that passes the line and character
    rules, this leaves no instruction that could place a shim before the download (a fake `sha256sum`, a `PATH`
    change, a `.curlrc`, a jar copied in first) or write into `/opt/flink/lib` after it, however the path is spelled. For `Dockerfile*` this replaces the looser acceptance
    (every output has a hash line and `sha256sum -c` appears somewhere in the command); shell scripts keep their rule.
  - *Review follow-up (2026-12-08):* the first version of this gate (commit `bf810c2`) joined a whitespace-only line
    inside a continuation as the end of the instruction (BuildKit skips it, so `... | sha256sum -c - \` + blank line
    + `LABEL x=1 || true` passed the gate and built with the check masked), and it checked only instructions after the
    download through a blocklist of path spellings. The re-review of the fix (`4952f9a`) found that Python's
    `splitlines()`/`strip()` break and trim on characters BuildKit does not (lone `\r`, form feed, vertical tab,
    `\x1c`, U+2028, and `\x1f` before `#`), so `... | sha256sum -c - <sep>LABEL x=1 || true` again passed the gate
    while BuildKit joined it into the `RUN`. The gate now uses the line and character rules and the file allowlist
    above. The third review (`8501c7f`) found that the parser then trimmed only space and tab, while BuildKit trims with
    Go's `unicode.IsSpace`: in a Dockerfile without a download, a continuation line such as `\x0b# x`, `\u3000# x` or a
    line of only NBSP ended the `RUN` for the gate while BuildKit skipped it and joined the next line, hiding a
    `curl ... | sh` (or a jar download, so that the file was not even treated as a download file). The parser now
    trims with the Go set and those characters are rejected. The fourth review (`f72d3a6`) found that a Dockerfile
    without a download could still declare `` # escape=` ``, so BuildKit joined lines on a backtick while the gate joined
    on `\` and a `curl ... | sh` was hidden (also on `main`), and that a keyword such as `ONBU\u0130LD` is a real
    instruction to BuildKit; the directive and keyword rules above now apply to every scanned Dockerfile. Every repro
    from the four reviews is a negative fixture; the gate's self-test covers the blank-line, form-feed,
    ideographic-space and backtick-escape forms.
  - *Substitution test (offline, in `make validate`):* `tests/test_dockerfile_verified_downloads.py` extracts the hash
    list from the real Dockerfile, writes files with wrong bytes at those names under a temporary directory and runs the
    Dockerfile's own `printf ... | sha256sum -c -` pipeline (paths rewritten, under `sh`, when `sha256sum` exists) and a
    `hashlib` re-implementation: both fail, also for a missing file. With fixture jars whose hashes are injected into the
    Dockerfile text, the gate still passes and both checks pass; flipping one byte fails and names that jar. 76 negative
    fixtures in the rule table plus tests for line separators, control characters, encodings and quoted downloaders
    cover the rules above, including each repro from both independent reviews.
  - *One parser:* `generate_sbom.py` reads the Flink jar components through the same module (without the host
    allow-list, which is the gate's job), so the SBOM and the gate cannot read the Dockerfile differently. The SBOM
    components for the current Dockerfile are unchanged.
  - *Alternatives not chosen:* (a) build the Flink image on every PR (drop the path filter): it would compare the real
    bytes every time, but it downloads the base image and the jars on every PR, needs Maven and registry egress in
    every run, and still would not notice a later layer that replaces a verified jar after the check passed; (b) a
    separate checker script or workflow: the Dockerfile rules stay in the upstream-artifact gate that already owns
    `Dockerfile*`, so one place decides whether a `RUN` download is accepted.
  - *Residual:* this is a static check of the Dockerfile text; the bytes are compared only when the image is built (the
    path-filtered workflow). Image substitution (a different digest for the chart's pinned image) is covered by
    D-UPS-15 below; a new digest is adopted in a separate chart PR that also updates VERSIONS.md. A downloader whose
    name is assembled at run time (`c${x}url`) or a download from another language is not recognised as a download
    `RUN`, so a Dockerfile containing only such a download is outside this check (in a file with a recognised download
    `RUN`, it fails the allowlist). The host allow-list has one entry; a new host, instruction or `ARG` name is a
    reviewed edit of `ALLOWED_HOSTS`, `ALLOWED_INSTRUCTIONS` or `ALLOWED_ARGS`.
  One narrow exemption (#777): a `RUN` that is only `apk add --no-cache name=version-rN ...` is a signed package
  install, not a download, even when a package is named `curl`; any other flag, command or operator keeps the rule.

- **D-UPS-15, image digest substitution gate (#103, 2026-12-08):** a deployed image digest must now be the one
  recorded in `VERSIONS.md`, not only present.
  - *Gap closed:* before this, `check-pin-enforcement.py` checked that each deployed image had a well-formed digest,
    and `check-version-consistency.py` compared the rendered digest with `VERSIONS.md` only for rows whose image
    column carried `repo:tag@sha256:`. Eight rows (VictoriaMetrics, vmalert, Alertmanager, Grafana, Beluga Flink,
    Beluga dbt, Manager domain-api, Manager web) kept the digest only in the notes text, and the two dbt DAG
    references (`image="...@sha256:..."`) were not read by the version check at all. Replacing one of those digests
    with another well-formed digest in a chart value, a template or a DAG passed CI (reproduced for Grafana against
    `origin/main` before the change: `Pin enforcement OK`, no version-consistency error).
  - *Rule:* `check-pin-enforcement.py` (`make validate`, every PR) takes every image reference it already collects
    (both chart renders including the 48/64GB profile, plain GitOps manifests, Airflow DAG `image=` literals: 26
    references today, all digest-pinned) and requires each `repo:tag@digest` to equal a backticked
    `repo:tag@sha256:<64 hex>` pin in a `VERSIONS.md` table row. A digest that differs from the pin fails as a
    "digest substitution"; a digest-pinned image whose repo:tag has no pin fails as "not recorded"; one repo:tag with
    two recorded digests fails as ambiguous. The eight rows above now carry the digest in the image column (the notes
    no longer repeat it), so `check-version-consistency.py` also compares them for the rendered charts. That check
    now also reads the DAG kwarg form `image="..."` and skips comment lines; before, it saw only the dbt DAGs'
    tag-only comment (`# Deployment image: ...`, kept for that checker) and never the deployed literal.
  - *Every Application's values layering (review fix):* the fixed renders use chart defaults plus `--set` only, so an
    override in a values file that only some Applications load (`values-kakao.yaml`, `gitops/values/*`) was never
    rendered; the first review reproduced a substituted Grafana digest in `values-kakao.yaml` that the Kakao
    `beluga-platform` Application deploys and the gate passed. A second review then showed that reading fixed
    directories missed Applications: the Kakao root reads `gitops/apps` as a plain ArgoCD directory source (not through
    its Kustomization) and ArgoCD reads `.json` too, so a `gitops/apps/beluga-extra.yml` or a
    `csp/kakao-cloud/gitops/apps/beluga-extra.json` loading `ci/digest.yaml` passed. The gate now discovers what the
    root Applications actually deploy. It takes the app-of-apps root entries from the bootstrap scripts
    (`DEFAULT_APP_OF_APPS` in `scripts/gitops/01-argocd-bootstrap.sh`, `BELUGA_APP_OF_APPS` in `csp/*/scripts/*.sh`;
    today `gitops/apps/app-of-apps.yaml`, `gitops/profiles/full`, `csp/kakao-cloud/gitops/app-of-apps-kakao.yaml`) and
    reads each as the bootstrap does (a directory with `kubectl kustomize`, keeping the one root-labeled Application; a
    file as is). From every Application it follows each source: a `gitops/charts/<chart>` path is rendered with that
    source's own `helm.valueFiles` (and `parameters`, `values`, `valuesObject`) in order; any other path is read with
    ArgoCD semantics, `kubectl kustomize` when the directory has a kustomization and no explicit `directory:` block,
    otherwise directory semantics (`*.yaml`, `*.yml` and `*.json` are read; `*.jsonnet`, which ArgoCD would evaluate,
    fails closed unless excluded; `recurse`, `include`/`exclude` globs with `{a,b}` braces), and the Applications found
    there are followed in turn (other documents found there are scanned for
    images). 6 chart renders today (Vagrant default, Vagrant full profile, Kakao, each `beluga-platform` and
    `beluga-data`). It fails closed when: a root entry is missing or a directory entry has not exactly one root
    Application; fewer than 3 root entries or 6 renders result; a path source names another repository; a path source
    in this repository, at any level (root, child or nested), has a `targetRevision` other than `HEAD` (every one is
    `HEAD` today; another revision would deploy a tree the gate never rendered); a source,
    `helm` or `directory` option is not one the gate renders; a `valueFiles` entry is missing or outside the overlay set
    (`gitops/values/**` and the chart's own `values*.yaml`, so `ci/*.yaml` and any other chart file are rejected); an
    overlay in that set (other than a chart's `values.yaml`) is loaded by no Application; or a `*.yaml`, `*.yml`,
    `*.json` or `*.jsonnet` file under a directory some source reads is neither read by any source nor excluded by a
    directory source.
  - *Substitution test (`make validate`):* `tests/test_image_digest_lock.py` (a) passes on the repository; (b) for each
    of the 26 deployed references, changes the digest and expects a substitution error naming that image; (c) copies
    `gitops/` to a temporary directory, changes one digest in a chart value (Grafana, Trino), a chart template (one of
    the two Flink sites) and a DAG literal (dbt), runs the real collection path (helm render, plain manifests, DAG ast
    scan) and expects the gate to fail; (d) changes only the `VERSIONS.md` pin (Trino), removes a row's digest
    (Grafana) and adds a second digest for a deployed tag, and expects each to fail; (e) appends an image override to
    `values-kakao.yaml` (Grafana), `gitops/values/domain-kakao.yaml` and `gitops/values/shop-generator-lab.yaml` (Trino)
    and expects the override to be rendered and the gate to fail; (f) an overlay no Application loads, and a
    `valueFiles` entry that does not exist, fail; (g) the number of Application renders equals the number of in-repo
    chart sources of the discovered Applications, and the three root entries are found; (h) the second review's repros:
    an extra Application as `gitops/apps/beluga-extra.yml` (read only by the Kakao directory source) and as
    `csp/kakao-cloud/gitops/apps/beluga-extra.json`, each loading `ci/digest.yaml`, fails as outside the overlay set, and
    the same Applications with a `parameters` digest override are rendered and fail the lock; (i) a manifest in a
    subdirectory no source reads fails; (j) a 40-hex `targetRevision` on a root (`gitops/apps/app-of-apps.yaml`,
    `app-of-apps-kakao.yaml`) or a child (`beluga-platform.yaml`, default and Kakao) fails; (k) a `beluga-extra.jsonnet`
    in `gitops/apps` (read by the Kakao directory source) or in `csp/kakao-cloud/gitops/apps` fails.
  - *What it proves:* a deployed digest that was not reviewed into the single source of truth fails CI for every
    values layering the repository's Applications use, so a substitution in a chart value, template, DAG or any values
    overlay those Applications load can no longer be a values-only edit; changing a digest needs the same change in
    `VERSIONS.md`, which a reviewer sees. Limits: a root applied by a path the scripts do not name through
    `DEFAULT_APP_OF_APPS`/`BELUGA_APP_OF_APPS` (for example a hand-run `kubectl apply`) is not discovered; ArgoCD's glob
    matching is approximated with `fnmatch` plus `{a,b}` braces; for the read-or-excluded rule, Kustomize inputs are
    tracked through `resources` only (a file used by a generator or component is not in the read set, so it fails that
    rule rather than passing silently), while the Applications themselves come from the full `kubectl kustomize`
    output; Jsonnet is not evaluated (a `*.jsonnet` file a directory source would read fails, a `directory.jsonnet`
    option is rejected) and plugin sources are rejected as unsupported options (on a `gitops/charts/<chart>` path only
    since D-UPS-16, see below); values supplied outside Git (a
    live `argocd app set`, the bootstrap's pre-render) are not seen. *What it does not prove:* it does not fetch image bytes. CI does not pull the deployed images;
    the container runtime verifies pulled content against the digest (content addressing), which this repository
    does not test. It does not judge whether the digest in `VERSIONS.md` is the right one (that is review, plus the
    resolution evidence in section 3.2). Not covered here: the images the bootstrap scripts install outside the GitOps
    image inventory (the Barman Cloud plugin overlay, the images that upstream operator manifests bring in, and the
    then tag-only `busybox:1.36` DNS probe pod in `scripts/cluster/10-dnsmasq.sh`; see D-UPS-17 below). (Dockerfile
    `FROM` bases were checked here for digest presence only; D-UPS-16 below binds them to `VERSIONS.md`.)
  - *Alternatives not chosen:* (a) resolve each digest against its registry in CI (`crane digest` /
    `docker buildx imagetools inspect`): it would detect a tag that moved upstream, but needs registry egress for 26
    images in every run, new allow-list hosts and a new tool, and a moved tag is not a substitution in the repository;
    (b) pull every image by digest in CI: heavy (several GB) and proves the runtime's digest check, not the repository
    pin; (c) a separate digest lock file: `VERSIONS.md` is already the single source and already held most digests.

- **D-UPS-16, Dockerfile base lock and unrendered Application forms (#103, 2026-12-08):** two gaps that D-UPS-15
  listed are closed.
  - *Gap closed (bases):* `check-pin-enforcement.py` checked only that a Dockerfile `FROM` carried a literal
    `tag@sha256:` digest, in files named exactly `Dockerfile` under `images/`, `demo/` and `manager/packages/`.
    Replacing a base digest with another well-formed digest passed CI. `VERSIONS.md` held none of the five Dockerfiles'
    base digests (`python:3.12-slim` had only the GitOps manifests' digest, which differs from both Dockerfile digests).
  - *Rule (bases):* every Dockerfile the supply-chain gate scans (`check-upstream-artifacts.py` discovery:
    `Dockerfile*`, `dockerfile`, `dockerfile.*`, `*.Dockerfile`, `*.dockerfile`, `Containerfile*`, `containerfile`,
    `containerfile.*`, not `*.dockerignore`, anywhere outside `terraform`, `.terraform`, `node_modules`, `.git`,
    `.claude` at D-UPS-16; the base lock's discovery has changed since: D-UPS-18 dropped the `terraform` skip and added
    content-based detection, and D-UPS-19 replaced the directory skip list with Git's ignore rules, while
    `check-upstream-artifacts.py` itself still uses this list) is read with the BuildKit-faithful parser of `dockerfile_verified_downloads.py` (D-UPS-14), and its
    character, directive and keyword rules apply. Each external image it builds from, in `FROM`, `COPY --from=` and
    `RUN --mount=...,from=`, must be a literal `repo:tag@sha256:<64 hex>` equal to the one record for that Dockerfile in
    a `VERSIONS.md` table row, written as a backticked `<Dockerfile path> FROM <repo:tag@sha256:...>` token. The record
    is per Dockerfile because one mutable tag can be pinned to different digests in different files (`python:3.12-slim`:
    `images/dbt/Dockerfile` uses another digest than the GitOps manifests and `demo/clickstream-gen/Dockerfile`). Stage
    names (case-insensitive, earlier stages only), stage indexes in `COPY --from=` and `scratch` are internal. It fails
    on: a different digest ("base digest substitution"), including a digest recorded only for another Dockerfile; an
    unrecorded base; a tag-only, digest-only or unparsable base; a variable in `COPY --from=` or a mount `from=`; a
    `FROM` variable other than `$NAME`/`${NAME}` of a global `ARG` (declared before the first `FROM`) with a literal
    default (the resolved default must then pass the same rule); a `FROM` flag other than `--platform=`; a malformed
    record; two digests recorded for one tag in one Dockerfile; a record no Dockerfile uses (stale); fewer than 5
    Dockerfiles or 7 external bases. The deployed-image lock (D-UPS-15) does not read these tokens.
  - *Records added (no value changed):* the tokens sit in the notes column of the row of the image each Dockerfile
    builds, with the digests copied from the Dockerfiles: Beluga Flink (`images/flink/Dockerfile`,
    `flink:2.3.1-scala_2.12-java17`), Beluga dbt (`images/dbt/Dockerfile`, `python:3.12-slim`), Beluga Manager
    domain-api (`node:22-alpine`, build and runtime stages; superseded by #757: `node:26.15.1-alpine`), Beluga Manager
    web (`node:22-alpine` build, `nginx:1.31.9-alpine` runtime; superseded by #757: `node:26.15.1-alpine` and
    `nginx:1.31.11-alpine`) and Python (`demo/clickstream-gen/Dockerfile`, `python:3.12-slim`). No component
    row was added: a new row would be a new component for the license policy, the license-change review, `NOTICE` and
    the release SBOM (Node.js and nginx carry licenses the policy does not list), which is an owner decision, not part
    of this lock.
  - *Rule (Application forms):* every Application reachable from the root entries must use a form the gate renders:
    exactly one of `spec.source` and `spec.sources`, each source with a `path` in this repository; a
    `gitops/charts/<chart>` path may carry only `repoURL`, `targetRevision`, `path`, `helm`, any other path only
    `repoURL`, `targetRevision`, `path`, `directory`. `spec.sourceHydrator` (ArgoCD would deploy hydrated manifests from
    another branch or path), a remote `chart:` source (its images were never rendered), a source without `path`
    (ref-only, OCI), `plugin`, `kustomize`, `directory` or `ref` on a chart path (before, a chart path skipped the
    option check) and an `ApplicationSet` in a root entry or a read directory fail closed. None is used today.
  - *Tests (`make validate`):* `tests/test_dockerfile_base_lock.py` copies the five Dockerfiles and `VERSIONS.md` to a
    temporary root and runs the real scan: the repository passes with 7 bases in 5 Dockerfiles; each of the 7 `FROM`
    digests flipped fails naming that file and line; the demo digest in `images/dbt/Dockerfile` fails; a tag-only base
    fails; an `ARG` default equal to the record passes, a flipped default, an `ARG` without default and `${BASE:-x}`
    fail; a flipped or deleted `VERSIONS.md` record fails; a new `images/extra/Containerfile` fails as unrecorded; a
    record for a deleted Dockerfile fails as stale; `COPY --from=nginx:1.31.9-alpine` fails. `tests/test_image_digest_lock.py`
    adds `spec.sourceHydrator` on a child (default and Kakao) and on the Kakao root, a remote chart, a `plugin` option
    and `source` with `sources` on real Applications, and an `ApplicationSet` in `gitops/apps` and
    `csp/kakao-cloud/gitops/apps`; each fails. The gate's self-test covers the same rules on inline fixtures.
  - *What it proves:* changing a base digest in a Dockerfile needs the same change in `VERSIONS.md`, which a reviewer
    sees, and an Application form the gate does not render cannot be deployed past it. *What it does not prove:* it
    does not pull base images (BuildKit checks the pulled content against the digest when the image is built); a
    `--build-arg` override at build time is not seen (none of the 5 Dockerfiles uses an `ARG` in `FROM` today; D-UPS-18
    below checks the repository's build invocations); an `ONBUILD` trigger of a base image is not inspected (D-UPS-18
    rejects ONBUILD in the repository's own Dockerfiles); the records do not say whether a digest is the right one.
  - *Alternatives not chosen:* (a) one component row per base image: see above (license policy, `NOTICE`, SBOM); (b) a
    single pin per `repo:tag` shared with the deployed-image lock: `python:3.12-slim` is legitimately pinned to three
    digests, so it would force a version change, which this slice does not make; (c) a separate base lock file:
    `VERSIONS.md` stays the single source.

- **D-UPS-17, bootstrap image lock and upstream image inventory (#103, 2026-12-08):** closes the last gap D-UPS-15
  listed, the images the bootstrap and cluster scripts install outside the ArgoCD renders.
  - *Inventory (2026-12-08), repository text.* Images written in the bootstrap's own files under `scripts/` and `csp/`:

    | Where | Reference before | How it is used | State before | Pinning changes the version? |
    |---|---|---|---|---|
    | `scripts/cluster/10-dnsmasq.sh` | `busybox:1.36` | `kubectl run --image=` Pod DNS probe | tag-only | No: the `1.36` tag pinned to its current index digest |
    | `scripts/ops/seaweedfs-fsync-crash-test.sh` | `docker.io/chrislusf/seaweedfs:4.41` | `IMAGE` default of the `ctr run` lab harness | tag-only | No: the deployed SeaweedFS 4.41 digest |
    | `scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml` | `ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0@sha256:6404...` | Kustomize overlay on the plugin manifest | digest; `VERSIONS.md` held a bare `@sha256:` note | No |
    | `scripts/gitops/barman-cloud-plugin/sidecar-image.yaml` | `...plugin-barman-cloud-sidecar:v0.16.0@sha256:c669...` (base64 in a Secret) | sidecar the plugin injects | digest; bare `@sha256:` note | No |

  - *Inventory, inside SHA-256-locked upstream artifacts.* The bootstrap fetches these with `fetch_verified`
    (`configs/upstream-artifacts.sha256`). The lock fixes the bytes and so the references in them, but a tag-only
    reference does not fix the image behind it:

    | Artifact (how applied) | Images | Pinned? |
    |---|---|---|
    | Argo CD v3.5.0 `install.yaml` (`kubectl apply`) | `quay.io/argoproj/argocd:v3.5.0`, `ghcr.io/dexidp/dex:v2.45.0`, `public.ecr.aws/docker/library/redis:8.2.3-alpine` | tag-only |
    | cert-manager v1.21.1 (`kubectl apply`) | `quay.io/jetstack/cert-manager-{controller,cainjector,webhook,acmesolver}:v1.21.1` | tag-only |
    | CNPG 1.30.0 (`kubectl apply`) | `ghcr.io/cloudnative-pg/cloudnative-pg:1.30.0` (the PostgreSQL operand comes from each Cluster's digest-pinned `imageName`) | tag-only |
    | Barman Cloud plugin v0.16.0 (Kustomize overlay) | `plugin-barman-cloud:v0.16.0`, `plugin-barman-cloud-sidecar:v0.16.0` | replaced by the overlay's digests |
    | Strimzi 1.1.0 (`kubectl apply`) | `quay.io/strimzi/operator:1.1.0` (operator, entity operator), `quay.io/strimzi/kafka:1.1.0-kafka-4.3.0` (the brokers; 4.2.0 and 4.2.1 also listed), `kafka-bridge:1.0.0`, `kaniko-executor`, `buildah`, `maven-builder` `:1.1.0` | tag-only |
    | APISIX Ingress Controller 2.2.0, 12 CRDs from `config/crd/bases` (`kubectl apply --server-side`, #757) | none (the controller and its ADC sidecar are chart images, digest-pinned in VERSIONS.md) | - |
    | Cilium 1.20.0 chart (`helm upgrade --install`) | `cilium`, `operator-generic` `:v1.20.0`, `cilium-envoy:v1.37.5-...` | digest (chart values) |
    | MetalLB 0.16.1 chart (Vagrant only) | `quay.io/metallb/{controller,speaker}:v0.16.1`, `quay.io/metallb/frr-k8s:v0.0.25`, `quay.io/frrouting/frr:10.4.3` | tag-only |
    | Flink Kubernetes Operator 1.16.1 chart | `ghcr.io/apache/flink-kubernetes-operator:1c895a3` | tag-only (commit tag) |
    | k3s v1.36.6+k3s1 binary (amd64, arm64) | running: `rancher/mirrored-coredns-coredns:1.14.7`, `rancher/local-path-provisioner:v0.0.37`, `rancher/mirrored-library-busybox:1.37.0`, `rancher/mirrored-metrics-server:v0.9.0`, `rancher/mirrored-pause:3.10.2`; listed but disabled or unused: `klipper-helm`, `klipper-lb`, `traefik` | tag-only |
    | Helm CLI tarballs, k3s `install.sh`, Vagrant boxes | none pulled by the repository (the boxes are not inspected for preloaded images) | - |

    Every upstream manifest and chart is fetched by `fetch_verified`, which refuses at run time a URL that is not in
    the lock and a SHA-256 mismatch. Statically, `check-upstream-artifacts.py` matches literal URLs to the lock and
    `tests/test_cnpg_barman_plugin.py` the Barman URL (built from `BARMAN_CLOUD_PLUGIN_VERSION`); the seven APISIX CRD
    URLs built in a loop (`${APISIX_CRD_BASE}/${crd}.yaml`) had no static match and are now checked by
    `tests/test_bootstrap_image_lock.py`.
  - *Pinned (version unchanged):* `busybox:1.36` became
    `busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662`, the OCI index digest Docker
    Hub returned for the `1.36` tag on 2026-12-08 (`Docker-Content-Digest` of `GET /v2/library/busybox/manifests/1.36`;
    amd64, arm64 and other platforms). The fsync harness default became
    `docker.io/chrislusf/seaweedfs:4.41@sha256:43b768cd...`, the digest already deployed (the registry returned the same
    digest for `4.41` that day). The next bootstrap therefore pulls the content these tags pointed to when they were
    pinned, not whatever a tag points to later. ctr finds an image only under the exact name it was pulled with, so the
    harness needs `k3s ctr -n k8s.io images pull` of that name first (its preflight says so; the runbook notes it).
  - *Rule (bootstrap image lock):* `check-pin-enforcement.py` scans every `*.sh`, `*.bash`, `*.tftpl`, `*.yaml`,
    `*.yml` and `*.json` file, and every file named `Kustomization` (round-2 review fix), under `scripts/` and `csp/`
    except `scripts/ci/` (the gates and their fixtures). Shell
    lines (continuations joined, comment lines skipped): `--image=`/`--image `, an assignment to an upper-case name
    containing `IMAGE` (a literal; `${OVERRIDE:-<literal>}` was accepted until D-UPS-20), `image:`/`imageName:` lines (heredocs), `"image": "..."`
    JSON, `docker`/`podman`/`nerdctl`/`crictl`/`ctr` `run`/`pull`/`create` lines, and every `name=ref` pair (including
    `*=ref`) of `kubectl set image` and `kustomize edit set image` (review fix). YAML/JSON: `image`/`imageName`
    keys, env entries whose name contains `IMAGE`, and Secret/ConfigMap `data`/`stringData` keys containing `IMAGE`
    (Secret data base64-decoded, which covers the plugin sidecar). A YAML/JSON document that is a JSON 6902 operation
    list (every item has `op` and `path`) is read as operations in any scanned file, not only in a kustomization
    (round-2 review fix): an op whose `path` ends in `image`/`imageName` must carry a string reference, which is checked
    like any other; an `add`/`replace` on such a path without one fails closed (since D-UPS-20 every `copy`/`move`
    fails closed); any other op's `value`
    is walked like a manifest. Kustomizations (`kustomization.yaml`,
    `kustomization.yml`, `Kustomization`, or `kind: Kustomization`/`Component`; review fix): each `images:` entry is
    resolved to the reference Kustomize writes (`newName` or `name`, `newTag`, `digest`) and checked like any other
    reference, so an override is rejected unless it is a recorded `repo:tag@sha256` (a `newTag`-only override, the
    review's repro, fails as tag-only); inline `patches[].patch` bodies are walked (strategic merge) or read as JSON 6902
    operations whose `path` names an image; `replacements`, `helmCharts`, `helmGlobals`, `configurations`,
    `transformers`, `generators`, `components`, `vars`, `openapi`, `crds`, inline `patchesStrategicMerge` or
    `patchesJson6902` entries, a remote `resources` entry and an unknown `images` key fail closed because the gate does
    not follow them. Every patch file a kustomization names (`patches[].path`, a `patchesStrategicMerge` file entry,
    `patchesJson6902[].path`) is resolved against the kustomization's directory and must be one of the scanned YAML/JSON
    files, where its images are checked; a missing file, a file outside `scripts/` and `csp/`, or one with an extension
    the gate does not read (`.patch`, `.txt`) fails closed (round-2 review fix). Each reference must be a literal
    `repo:tag@sha256:<64 hex>` equal to the one record for that file, a backticked `<path> IMAGE <repo:tag@sha256:...>`
    token in a `VERSIONS.md` table row; where the same repository and tag also has a deployed pin (D-UPS-15; `docker.io/`
    and `docker.io/library/` normalised), the digests must agree. It fails on a tag-only, digest-only or untagged
    reference, a different digest, an unrecorded reference, two digests recorded for one tag in one file, a record no
    file uses (stale), a malformed record, a variable that is not a checked `*IMAGE*` assignment of the same file, a
    runtime command with no identifiable image, a templated or undecodable value, and fewer than 4 files or 4
    references. The records sit in the notes of the Kubernetes row (busybox: there is no busybox row, and adding one is
    a license-policy, `NOTICE` and SBOM decision), the SeaweedFS row (harness) and the CNPG Barman Cloud Plugin row (the
    two digests that were bare `@sha256:` notes, unchanged). The other `VERSIONS.md` readers (the deployed-image lock,
    the version consistency check, the asset inventory) do not read these tokens.
  - *Rule (upstream image inventory):* `scripts/ci/bootstrap-upstream-images.yaml` holds one entry per lock entry with
    the same SHA-256, the image list above (empty when none), a note and optionally `overridden_by`, the repository
    overlay directory that replaces every listed reference before it is applied (only the Barman plugin manifest; the
    directory must exist). The 31 tag-only references listed are therefore 29 deployed tag-only plus the 2 Barman
    references the overlay replaces with digests. A new, changed or removed lock entry fails
    until the images of the new content are inventoried again, so a new upstream artifact cannot bring images in
    unreviewed. The list is a reviewed record taken from the locked bytes (manifest image fields, env values and base64
    Secret values; `helm template` with the bootstrap's `--set` flags; the k3s release's `k3s-images.txt`); CI does not
    download or re-extract it.
  - *Tests (`make validate`):* `tests/test_bootstrap_image_lock.py` copies `scripts/`, `csp/` and `VERSIONS.md` to a
    temporary root and runs the real scan: the repository passes with exactly the four references above; the former
    `--image=busybox:1.36` fails as tag-only; each of the four digests flipped (the sidecar re-encoded in base64) fails as
    a substitution and each made tag-only fails; each record flipped, removed, doubled or made tag-only fails; a record
    for a deleted file is stale; a harness digest recorded consistently but different from the deployed SeaweedFS pin
    fails; new tag-only references in a `kubectl debug --image`, an `*IMAGE*` variable used by `--image`, a heredoc, an
    overlay patch, a `csp/` JSON manifest, a cloud-init `ctr images pull`, a `docker run` and a command substitution
    each fail. Review repros: appending `images: [{name: ghcr.io/cloudnative-pg/plugin-barman-cloud, newTag: v0.15.0}]`
    to the Barman `kustomization.yaml` fails as tag-only; the same override with the right digest fails as unrecorded
    and passes once recorded for the kustomization, while another digest or a `newName` fails; `replacements`,
    `helmCharts`, `components`, an inline `patchesJson6902` and an inline JSON patch setting `busybox:1.36` fail;
    `kubectl -n cnpg-system set image deployment/barman-cloud barman-cloud=busybox:1.36`, a second pair, `*=busybox:1.36`,
    a substituted digest and a `kustomize edit set image` to v0.15.0 in `scripts/common/barman-cloud-plugin.sh` each
    fail (all twelve pass on the first D-UPS-17 commit). Round-2 review repros: the Barman overlay renamed to
    `Kustomization` with the same `newTag: v0.15.0` override fails as tag-only (renamed without it, it passes); a
    `patches: - path: image-patch.yaml` file holding `- op: replace`, `path: /spec/template/spec/containers/0/image`,
    `value: busybox:1.36` fails as tag-only, the pinned value fails as unrecorded and passes once recorded for the
    patch file, a non-string value fails, and a JSON op list under `scripts/ops/` fails as tag-only; a patch file named
    `image.patch`, a missing one, one outside `scripts/`, a `patchesStrategicMerge` `image.txt` and a
    `patchesJson6902` `ops.patch` each fail closed (all pass, or are not exercised, on the second D-UPS-17 commit).
    Upstream: the repository inventory matches the lock; a changed, new or removed lock entry fails; the
    APISIX loop URLs are in the lock. The gate's self-test covers the same rules on inline fixtures.
  - *What it proves:* an image the repository's bootstrap text runs or applies cannot be tag-only or swapped for
    another digest without a visible `VERSIONS.md` change, and every upstream artifact's images are on a reviewed list
    tied to its SHA-256. *What it does not prove:* image bytes are not fetched (the runtime checks pulled content
    against the digest); an image name assembled at run time is caught only where a rule above sees a variable;
    Kustomize fields the gate does not follow are rejected rather than understood; until D-UPS-20 (below) a run-time
    environment override (`FSYNC_TEST_IMAGE`), Python under `scripts/`, a `kubectl patch` that sets an image through a
    JSON `value`, local Kustomize `resources` and JSON 6902 `copy`/`move` were not seen; the 29 deployed tag-only images inside upstream artifacts stay tag-only (31 listed, 2 replaced by
    the Barman overlay; owner decision D9 in section 5); the inventory is not re-extracted in CI. `tests/` probe pods were not scanned (four
    used the tag-only `curlimages/curl:8.21.0`: tests 08, 09, 12 and 16; closed by D-UPS-18 below).
  - *Alternatives not chosen:* (a) pin the upstream operator, chart and k3s images now (Kustomize overlays or
    `--set` digests on Argo CD, cert-manager, CNPG, Strimzi including its Kafka image map, MetalLB and the Flink
    operator; a k3s registry mirror or airgap image tarball): each changes how the bootstrap applies that component and
    needs live verification, so it is D9, not this slice; (b) a `VERSIONS.md` component row for busybox: a new component
    and license for the license policy, `NOTICE` and the SBOM; (c) re-extract the inventory in CI: needs network access
    to every upstream host.

- **D-UPS-18, build-time base overrides, ONBUILD and test probe pins (#103, 2026-12-08):** closes the three gaps
  D-UPS-16 and D-UPS-17 listed as not proved.
  - *Found (repository text, 2026-12-08):* (1) `ARG`-driven `FROM`: D-UPS-16 already resolves a global `ARG` default a
    `FROM` uses and requires it to equal the record, so that half was closed; no repository Dockerfile uses an `ARG` in
    `FROM` (the only global `ARG`s are `VCS_REF` in `images/dbt` and `images/flink`, used in labels). The override half
    was open: no gate read a build invocation. The repository builds images in 6 `docker/build-push-action` steps
    (`dbt-image.yml`, `flink-image.yml`, `manager-images.yml`, two each; 4 pass `build-args: VCS_REF=${{ github.sha }}`)
    and 2 Compose builds (`manager/compose.yaml`, no `args`); no shell or Makefile `--build-arg`, `--build-context`,
    bake file or bake command exists. (2) `ONBUILD`: none in the 5 Dockerfiles; only `images/flink/Dockerfile` was
    barred from it (the D-UPS-14 instruction allowlist), the other four were not checked. (3) Test probes: tests 08, 09
    and 12 ran `--image=curlimages/curl:8.21.0` and test 16 `PROBE_IMAGE="curlimages/curl:8.21.0"` (tag-only); tests
    39-47 already used `curlimages/curl:8.21.0@sha256:7c12af72...` but no gate compared it; test 13 holds the Beluga
    Flink pin in `FLINK_IMAGE`; test 34 copies the live source Cluster's `imageName` into its restore drill. No busybox
    or kubectl image is used under `tests/`.
  - *Pinned (version unchanged):* the four tag-only probes became
    `curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13`, the digest Docker
    Hub returned for the `8.21.0` tag on 2026-12-08 (`Docker-Content-Digest` of `HEAD /v2/curlimages/curl/manifests/8.21.0`
    with an anonymous pull token, `Content-Type: application/vnd.docker.distribution.manifest.list.v2+json`; platforms
    linux/386, amd64, arm64/v8, arm/v7, ppc64le). It is the digest already in the curl row's image column and in tests
    39-47.
  - *Rule (build overrides):* `scan_build_overrides` in `check-pin-enforcement.py` collects every global `ARG` a `FROM`
    expands in any scanned Dockerfile (the D-UPS-16 discovery) and scans every `*.sh`, `*.bash`, `*.tftpl`, `*.mk`,
    `Makefile`, `*.yaml`, `*.yml`, `*.json` and `*.hcl` file outside `.git`, `node_modules`, `.terraform` and `.claude`
    (workflow `run:` blocks are in the YAML text): `--build-arg NAME=VALUE` and `--build-arg NAME` (the value comes from
    the environment) on any logical shell line, every YAML mapping key `build-args` (one `NAME=VALUE` per line), and
    every Compose `services.*.build` mapping's `args` (mapping or list). An `ARG` a `FROM` expands may be passed only as a
    literal equal to its default in every Dockerfile that expands it; another value, a variable, `${{ }}` or an
    environment pass-through fails ("base override"), and so does a name that is not a literal. Because the gate does not
    follow them, `BUILDKIT_SYNTAX` (it replaces the `# syntax=` frontend image), `--build-context`, `build-contexts`,
    Compose `additional_contexts` (each can replace a `FROM` image by name), Compose `dockerfile_inline` and `x-bake`,
    `buildx bake`/`docker bake`, `docker/bake-action` and bake files (`docker-bake*.hcl|json`, `*.bake.hcl|json`) fail
    closed, as does an unparsable YAML file that mentions a build. `--build-arg-file` (podman, buildah) and other
    builders (`buildctl build`, kaniko `executor --dockerfile`, `img build`) fail closed too (review fix). Fewer than 8
    build invocations fails (coverage).
  - *Rule (Dockerfile source, review fix of the first D-UPS-18 commit):* the base lock only protects a build that reads
    a Dockerfile it scans, and the first commit did not check which file a build reads (a review repro built
    `file: images/dbt/build.txt`, a copy with a tag-only `FROM`, and a stdin heredoc, and both passed). Every build
    invocation's Dockerfile must now resolve to an existing file the D-UPS-16 base lock scans: `docker`, `podman`,
    `nerdctl` (`build`, `buildx build`, `image build`, `builder build`) and `buildah` (`bud`, `build`) commands on any
    logical shell line (workflow `run:` blocks included) take `-f`/`--file`/`-f<path>`/`--file=<path>`, else
    `<context>/Dockerfile`, tried relative to the repository root and the script's directory (every candidate that
    exists must be a scanned Dockerfile); `docker/build-push-action` takes `file`, else `<context>/Dockerfile`, relative
    to the repository root (no `context` is the repository's Git context), with `${{ matrix.X }}` expanded over the
    job's matrix list; Compose takes `dockerfile` (default `Dockerfile`) relative to `context` relative to the Compose
    file. A Dockerfile or context read from stdin (`-`, `-f -`, `-f-`, `--file -`, a heredoc or a pipe into `build -`),
    a remote context (URL, `git@`), an absolute path, a variable or an expression that is not a matrix list, a command
    without exactly one context, and a path that resolves to no file or to a file the base lock does not scan
    (`build.txt`) all fail closed. Today 10 sources resolve (dbt 2, Flink 2, Manager 4 through the matrix, Compose 2).
    Discovery also gains `*.containerfile`/`*.Containerfile` (`dockerfile_verified_downloads.is_dockerfile_name`, shared
    with `check-upstream-artifacts.py`), so such a file is base-locked wherever it sits.
  - *Rule (content-based base lock, second review fix):* recognising build invocations kept leaking (a re-review built a
    tag-only `images/dbt/build.txt` through `$(DOCKER) build`, `"${DOCKER:-docker}" build`, `$ENGINE build`,
    `/usr/bin/docker build`, `docker --tlscacert ca.pem build`, `podman --cgroup-manager cgroupfs build`,
    `docker build -qf`, `docker-buildx build` and `redhat-actions/buildah-build` `containerfiles:`, and all passed). The
    base lock no longer depends on that: every file outside `.git`, `node_modules`, `.terraform` and `.claude` (Git
    internals, vendored npm packages locked by D-UPS-12, the untracked provider cache, untracked agent worktrees;
    D-UPS-19 narrows this to Git-ignored paths) whose text parses as a Dockerfile is base-locked whatever its name. "Parses as a Dockerfile" means: read with the D-UPS-14
    parser (comments, blank lines and parser directives skipped, keywords in any case), the first instruction is `FROM`,
    or one or more `ARG` then `FROM`, and that `FROM` has the Dockerfile shape (optional `--` flags, one image word,
    optional `AS name`), so `from x import y` (Python) and SQL do not match. Such a file needs its
    `<path> FROM <pin>` record like any Dockerfile; `build.txt` with a tag-only `FROM` therefore fails however it is
    built. The `terraform` directory skip of D-UPS-16 is dropped. Inline Dockerfiles in scanned shell, Makefile and
    YAML/JSON files fail closed as well: a line that is a Dockerfile-shaped `FROM` (any case; heredoc bodies, block
    scalars) and an upper-case `FROM` right after a quote, a literal `\n` or `<<<` whose image word has `:`, `@` or `/`
    or is followed by a literal `\n` (one-line Dockerfile strings; SQL such as `'... FROM table WHERE ...'` does not
    match). The repository has no such line; the 5 Dockerfiles are still the only files that parse as Dockerfiles.
  - *Rule (invocation parsing, defence in depth, second review fix):* the command word of a shell build may be a path
    (`/usr/bin/docker`), `docker-buildx`, a Makefile recipe prefix (`@docker`), a variable resolved from the file's own
    assignments (`DOCKER ?= docker`, `ENGINE=docker`, `${DOCKER:-docker}`), or a word the gate cannot resolve (an
    unassigned variable, a command substitution), which is treated as a build tool when `build`/`bud` follows; wrapper
    commands (`sudo`, `env`, `timeout 60`, ...) and leading assignments are skipped. An unknown option before the
    subcommand may take the next word as its value, so `docker --tlscacert ca.pem build` is a build. Combined short
    options are read when only `q` precedes `f` (`-qf <file>`, `-qf<file>`); any other combination with `f` (`-tf`)
    fails closed. Any GitHub Action other than `docker/build-push-action` with a `containerfiles`, `containerfile`,
    `dockerfiles`, `dockerfile` or `file` input has each listed path resolved like `file:`; an image-builder action
    (`buildah`, `kaniko`, `podman`, `docker-build`, `image-build`, `build-image`, `buildpack` in its name) without such
    an input fails closed. Any YAML file with a `uses:` key or a Dockerfile/Containerfile mention is now parsed for this.
  - *Rule (ONBUILD):* an `ONBUILD` instruction in any scanned Dockerfile fails closed (read with the D-UPS-14 parser, so
    case and non-ASCII keyword tricks are covered). An `ONBUILD` trigger runs in a later build that uses the image as
    its base and can fetch or `COPY --from` an image that no base record covers.
  - *Rule (tests/ probes):* `tests/` is a third scan root of the D-UPS-17 bootstrap image lock, with the same file types,
    constructs and `<path> IMAGE <pin>` record format. Two constructs the live tests use were added: an `"image":"%s"`
    placeholder in a `printf` format (the `kubectl run --overrides` JSON of tests 39-47) is resolved to the printf
    argument at the same position, which must be a literal or a checked `*IMAGE*` assignment (no argument, an unchecked
    variable or no enclosing printf fails closed); an image field whose value copies the same field of another object
    (`"imageName": spec["imageName"]` in test 34's embedded Python) names no image and is skipped. 14 records were added,
    no component row: 13 `tests/... IMAGE curlimages/curl:8.21.0@sha256:7c12...` in the notes of the existing curl row
    and `tests/13-flink-sql-idempotent.sh IMAGE ghcr.io/dasomel/beluga-flink:...` in the Beluga Flink row (both equal the
    deployed pin, which the lock also checks). The coverage floor is now 18 files and 18 references.
  - *Tests (`make validate`):* `tests/test_build_override_lock.py` (15 tests in the first commit) copies `scripts/`, `csp/`, `tests/`,
    `images/`, `demo/`, `.github/`, `manager/` and the `Makefile` to a temporary root, makes the dbt Dockerfile take its
    base from `ARG BASE=<recorded pin>` (accepted), and runs the real scans: `BASE` passed with the demo's digest, as
    tag-only or as `${{ inputs.base }}` in the dbt workflow's `build-args` fails; the recorded value passes; `--build-arg`
    in a script (three spellings, including an environment pass-through), a `csp/` script and a `.mk` file fails; Compose
    `args` as a mapping and as a bare list entry fails; `BUILDKIT_SYNTAX`, `--build-context`, `buildx bake`, a
    `docker-bake.hcl`, `docker/bake-action`, `build-contexts`, Compose `dockerfile_inline` and `additional_contexts` fail;
    removing `.github/` fails coverage; an `ONBUILD` appended to each of the 5 Dockerfiles fails; each of the four former
    tag-only probes fails; a flipped test-45 digest, a new tag-only probe, a tag-only printf argument, an unchecked printf
    variable and a tag-only literal in test 34's Python fail. `tests/test_bootstrap_image_lock.py` now also copies
    `tests/` and expects the 18 references (each flipped, made tag-only, record flipped or removed). Run against the
    D-UPS-17 gate (origin/main `82c76c5` `check-pin-enforcement.py` and `VERSIONS.md`), the new file has 32 failures and
    2 errors (the new functions are missing); only the "no ONBUILD in the repository" fact and the "locked default passes"
    case pass there. The review fix adds 6 tests (21 in all): six stdin forms (heredoc, `-f -` with a heredoc, `-f-`,
    `--file -`, a pipe and a `<` redirect into `build -`), the dbt workflow's `file:` pointed at a tag-only
    `images/dbt/build.txt`, at `${{ inputs.dockerfile }}` and at a missing file, a script building a tag-only
    `images/dbt/app.containerfile`, `build.txt` or `"${DOCKERFILE}"`, a Compose `dockerfile: packages/web/build.txt`
    and `--build-arg-file` for buildah and podman each fail; a script building `images/dbt/Dockerfile` and
    `images/flink` passes. Against the first D-UPS-18 commit (`6306540`) these give 11 failures (every new case except the
    positive one). The second review fix adds 5 tests (26 in all): each of the nine re-review repros (P2, P3, P3b, P4,
    P5, P6, P11, P16, P14b) with a tag-only `images/dbt/build.txt` fails through the content-based lock, and with a
    `build.txt` that is not a Dockerfile fails at the invocation as an unscanned source; a Dockerfile-shaped file named
    `docs/recipes/notes.txt`, `scripts/ops/recipe` or `csp/kakao-cloud/terraform/image.tpl` fails as unrecorded; an
    inline heredoc, a `printf` one-liner and a workflow `run:` heredoc fail; a Markdown `FROM` code block, Python
    `from` imports and a quoted SQL `FROM` pass. Three earlier tests now expect the content-based error for `build.txt`.
    Against the second D-UPS-18 commit (`9fad053`) the file gives 27 failures: the 24 new repro, naming and inline
    subtests and the 3 changed `build.txt` assertions (only the no-false-positive test passes there). The gate's
    self-test covers the same rules on inline fixtures.
  - *What it proves:* every file in the repository (outside the four skipped directories; outside Git-ignored paths
    since D-UPS-19) that parses as a Dockerfile,
    whatever its name, has every external base equal to its `VERSIONS.md` record, so a build of any such file uses a
    locked base however the build is invoked; a Dockerfile-shaped `FROM` line or one-line Dockerfile string in a scanned
    shell, Makefile or YAML/JSON file fails; build invocations the gate recognises (above) read a scanned Dockerfile and
    cannot override a locked base through a build argument, a build context, a frontend override or a stdin Dockerfile;
    a repository Dockerfile cannot carry an `ONBUILD` trigger; and every live-test probe image is a digest equal to its
    per-file record. *What it does not prove:* a Dockerfile assembled at run time from pieces the rules above do not
    match (for example `echo "FR""OM x"`, base64, a file downloaded during the build job) is not seen, and a build
    invocation the parser does not recognise (a shell function or alias wrapping `docker`, a tool name outside the
    list) can still feed it to a builder; builds run outside the
    repository (a developer's shell, another CI) are not seen; Python, JavaScript and other languages are not parsed for
    build commands (none builds an image today); `ONBUILD` triggers inside the locked base images are not inspected (the
    base digests are fixed, so their triggers are fixed too, but nobody reviewed them); the test-34 copy rule is a
    documented trust limit: it skips any `<name>[...]["imageName"]` value and does not check where `<name>` comes from
    (an alias such as `env = os.environ; {"imageName": env["imageName"]}` passes), so a reviewer must check that the
    copied object is a deployed one (in test 34 it is the source CNPG Cluster read with `kubectl get -o json`, whose
    `imageName` D-UPS-15 digest-locks); shell paths are resolved without knowing the script's working directory (both
    the repository root and the script's directory are tried, and every existing candidate must be scanned); inside a
    recognised build, an option the gate does not know is assumed to take a value, which can swallow the context and
    then fails closed as "no identifiable context", but a misread can also pick the wrong positional as context when
    no `-f` is given (the content-based lock still applies to whatever Dockerfile is built); the rules are heuristics
    that may also fail closed on non-builds (an unresolvable command word followed by `build`, such as
    `"$PYTHON" -m build`; a `file:` input of a non-builder action; SQL on a line of its own reading `FROM t`); image bytes
    are not fetched.
  - *Alternatives not chosen:* (a) forbid `ARG` in `FROM` outright: D-UPS-16 already accepts a locked default, and the
    override check keeps that working; (b) compare a build argument only against the Dockerfile that invocation builds:
    workflow paths come from `${{ matrix }}`, so the gate compares against every Dockerfile that expands the name, which
    is stricter; (c) a `VERSIONS.md` row for the test probe image: the curl row already exists and its digest is the one
    the probes use.

- **D-UPS-19, content-lock detection escapes (#103, 2026-12-08):** closes the four Low notes of the D-UPS-18 review.
  Each was a file BuildKit would build as a Dockerfile that the content-based base lock did not scan.
  - *Gaps closed:* (1) a leading `# escape=` directive: with "# escape=`", the lines "FROM `" and
    "  python:3.12-slim" are one `FROM` to BuildKit, but detection joined lines only on a backslash and saw `FROM` with
    no image word; (2) a file that is not valid UTF-8 was skipped (BuildKit does not check the encoding); (3) a file
    over the 4 MiB detection cap was skipped unread; (4) every path under a directory named `node_modules`, `.terraform`,
    `.claude` or `.git` was skipped, so a committed `images/node_modules/build.txt` was not scanned.
  - *Rules (`check-pin-enforcement.py` `repo_files`, `file_is_dockerfile_content`):* (1) when the leading comment block
    has an `# escape=` directive (any case, blanks around `=`, leading blanks), detection also joins lines on a backtick,
    and the file is locked when either reading gives a Dockerfile; the base lock then rejects the directive itself
    (D-UPS-14 rule), so such a file always fails. (2) A file that is not valid UTF-8 is decoded with `surrogateescape`
    for detection; if it parses as a Dockerfile it is locked and the base lock fails it as "not valid UTF-8". (3) A file
    over the cap is judged by its first 4 MiB: a complete first non-`ARG` instruction decides; when the first non-`ARG`
    instruction could still be `ARG` or `FROM` but is cut off, or the region holds only comments, blank lines and `ARG`s,
    the file is treated as a Dockerfile (fail closed) and the base lock reads all of it. (4) The scanned file set is
    `git ls-files --cached --others --exclude-standard` (tracked files plus untracked files Git does not ignore), used by
    both the base lock and the build-invocation scan. Only Git-ignored paths are skipped: `manager/node_modules/`
    (`manager/.gitignore`), `.terraform/` (`csp/kakao-cloud/terraform/.gitignore`) and `.claude/` (root `.gitignore`)
    are skipped because they are ignored, `.git` is never listed, and a committed or force-added file under any such
    name is scanned. Under CI (`CI` or `GITHUB_ACTIONS` set) a repository root Git cannot list fails the gate. Outside
    CI, and for a root that is not the top of a Git work tree (test fixtures; a container that cannot see a worktree's
    Git directory), the gate walks the tree with the old four-name skip list and prints a note saying so.
  - *Tests (`make validate`):* `tests/test_content_lock_escapes.py` (7 tests) writes a tag-only `FROM` with no record:
    the escape repro and four variants (case and spacing, CRLF, a keyword split across a backtick continuation, after
    an `ARG`), three non-UTF-8 files, a file over the real cap and, with the cap lowered, files whose `FROM` comes after
    the cap (comments, `ARG`s, a continued `FROM`), and in a fresh Git repository a committed
    `images/node_modules/build.txt`, `x/.claude/build.txt`, `x/.terraform/build.txt`, a force-added file under an
    ignored directory and an untracked file under `untracked/node_modules/` each fail; an ignored, untracked
    `manager/node_modules/pkg/Dockerfile` is skipped; an unlistable repository root under CI raises. Large Markdown,
    SQL, PNG and binary files are not locked, and the real repository still has exactly the 5 Dockerfiles. Against the
    D-UPS-18 merge (`3dee9e7`) the file gives 14 failures (the size test stops at its first assertion); the two
    no-false-positive tests pass there. The gate's self-test covers the escape, encoding and truncation rules inline.
  - *What it proves:* among the files Git tracks or would add (and, for a run without Git outside CI, the walked tree
    minus the four names), every file whose text, under either escape character and whatever its encoding or size,
    starts with `FROM` (or `ARG`s then `FROM`) in Dockerfile shape is base-locked. *What it does not prove:* detection
    is a heuristic over the first instruction and has known false positives, each of which fails closed and needs the
    file changed or recorded: a Markdown file whose first line that is not a `#` heading (headings read as comments) is
    a paragraph like "From scratch" or "From docs:latest"; a `.txt` or other file starting "FROM t"; and, in scanned
    shell, Makefile and YAML/JSON files, a SQL `FROM` on a line of its own inside a heredoc or block scalar (the inline
    rule of D-UPS-18). Markdown stays content-detected because a builder can be pointed at any file (`docker build -f
    README.md .`); no Markdown file in the repository matches today. A Dockerfile assembled at run time, a build
    invocation the parser does not recognise, and builds outside the repository remain as listed under D-UPS-18. The
    local walk fallback keeps the old skip list, so a local run without Git can miss a committed file under one of the
    four names; CI cannot.
  - *Alternatives not chosen:* (a) honour only the backtick and fail closed on any other escape value: BuildKit accepts
    only backslash and backtick, so trying both covers every file it would build; (b) skip `*.md` from detection: a
    builder can read a Markdown file as a Dockerfile, so it was kept and its false positive disclosed; (c) read whole
    files of any size: the cap bounds CI time on large binaries, and the leading-region rule fails closed whenever the
    answer is not in that region.

- **D-UPS-20, bootstrap image lock follow-ups (#103, 2026-12-10):** closes the limits D-UPS-17 documented and the
  three Low notes of the D-UPS-19 review. Each is fail closed; no version, tag or digest changes and no `VERSIONS.md`
  row is added.
  - *Gaps closed:* (1) a `kubectl patch` that sets an image through a JSON 6902 `value`, or a Secret/ConfigMap
    `*IMAGE*` data key, was not read; (2) `IMAGE="${FSYNC_TEST_IMAGE:-<pin>}"` let an operator run another image with
    no repository change, and an image variable assigned inside `if`, after `||` or after its use was left to the
    environment; (3) Python under `scripts/` was not parsed; (4) a local Kustomize `resources` entry was not followed
    (a `- ../../../gitops/x.yaml` with a tag-only image passed) and a JSON 6902 `copy`/`move` of a whole container was
    not seen; (5) a submodule's files are not in Git's listing, a file with a leading third-party `# syntax=` frontend
    and a non-Dockerfile body was not content-detected, and `shlex.split` is quadratic on one long word (5.3 s for a
    1 MB `ARG` line on the author's machine).
  - *Rules (`check-pin-enforcement.py`):* (1) every `kubectl ... patch` on a scanned logical line (also inside
    `$( ... )`): the `-p`/`--patch` body is parsed as YAML/JSON; a `--type json` body must be a JSON 6902 op list read
    like a patch file, a merge/strategic body is walked like a manifest, and for a `secret`/`configmap`/`cm` target the
    body is read under that kind, so `*IMAGE*` data keys count (Secret data base64-decoded). A body the gate cannot read
    fails: `--patch-file` (a file or stdin), a variable, a command substitution, a heredoc, an unknown `--type`, a
    non-op-list JSON body. The one exception is how the bootstrap passes credentials off argv: a Secret/ConfigMap patch
    from stdin that `printf '<literal {...} format>'` pipes in on the same logical line, with no `image` on that line
    (the six such patches in `01-argocd-bootstrap.sh`). (2) An `*IMAGE*` variable may only take the value of a
    literal assignment the gate checks: `NAME="${OVERRIDE:-<literal>}"` and any `${X:-}`, `${X:=}`, `${X-}`, `${X=}`,
    `${X:+}`, `${X+}` of an upper-case name containing `IMAGE` fail; a `$NAME` use is checked only against an
    unconditional assignment (a statement of its own, optionally after `export`/`local`/`readonly`/`declare`; not
    inside `if`/`while`/`until`/`for`/`select`/`case` or a brace group, not after `&&`/`||`, not a `NAME=x cmd`
    prefix, not in a heredoc), and a use outside a function body must come after it. Python `os.environ`/`os.getenv`
    lookups of such a name fail. `scripts/ops/seaweedfs-fsync-crash-test.sh` now assigns the pin directly
    (`FSYNC_TEST_IMAGE` is no longer read; same digest). (3) Python under `scripts/` and `csp/` (not `scripts/ci/`, not
    the `tests/` gate tests) is read from its syntax tree: string constants (not docstrings) are scanned like shell
    text, a list whose first item is a command (`kubectl`, `docker`, `podman`, `nerdctl`, `crictl`, `ctr`,
    `kustomize`, `k3s`, `helm`, `sudo`) is joined into a shell line (a name becomes `${name}`, other expressions
    `$PYEXPR`), an upper-case `*IMAGE*` string constant is a checked reference, and `image`/`imageName` dict keys and
    keyword arguments must be a literal, a checked constant or the same field of another object (dict keys only when
    the dict is container-shaped). (4) Every local `resources` and legacy `bases` entry is resolved: a file or a
    directory's kustomization anywhere in the repository is scanned with the YAML rules (one outside `scripts/`,
    `csp/` and `tests/` needs its own `<path> IMAGE <pin>` record) and its own resources are followed in turn (its
    patch files must, as before, be scanned files under the scan roots); an
    entry outside the repository, a directory without a kustomization, an extension the gate does not read and a
    missing file fail. The only missing file accepted is the recorded upstream artifact an overlay is built on:
    `fetched_as: manifest.yaml` on the Barman entry of `scripts/ci/bootstrap-upstream-images.yaml` (needs
    `overridden_by`, a plain YAML name, and no such file in the repository). JSON 6902 `copy` and `move` fail whatever
    their paths. (5) A `.gitmodules` file, a gitlink (mode 160000) and an untracked nested repository fail the base
    lock; a leading `# syntax=`/`// syntax=` line other than `docker/dockerfile:1`, or a JSON object with a `syntax`
    key, makes a file Dockerfile-shaped (the base lock then rejects the directive); a global `ARG` and a scanned shell
    logical line longer than 64 KiB are not split and fail at once (the longest scanned line today is about 4 KiB).
  - *Design decision for (2):* forbid the override. Alternatives: (a) keep `${X:-<pin>}` and lock only the default
    (the D-UPS-17 state: the run-time image is whatever the caller exports, invisible to review); (b) allow an
    override only when the script itself refuses any value other than the pin (then the override can only ever equal
    the default, so it adds nothing but code the gate must understand); (c) allow an override that is digest-shaped
    (an attacker-chosen digest is still unreviewed). Testing another SeaweedFS image is therefore a reviewed change of
    the assignment and its `VERSIONS.md` record, like every other bootstrap image.
  - *Tests (`make validate`):* `tests/test_image_lock_followups.py` (35 tests): tag-only or unreadable `kubectl patch`
    bodies (JSON `value`, `--patch=`, YAML flow body, added container, Secret base64 and ConfigMap data, JSON op on
    `/data/SIDECAR_IMAGE`, `--patch-file`, stdin from `cat`/`echo`/a non-literal printf/a heredoc, `-p "$PATCH"`,
    `$(...)`, `-f` target, `copy` op, non-list JSON body); the fsync override and eleven shell override forms (a fake `fi` inside a multi-line string, a command prefix and a heredoc among them); Python
    environment lookups, command lists, shell strings, constants, manifests, dicts, keyword arguments and unverifiable
    variants; followed outside resources (file, directory, its `images:` and `replacements`), `bases`, unfollowable
    resources, the `fetched_as` record removed, `copy`/`move` patch files; a gitlink, `.gitmodules`, four frontend
    selectors and a 2 MB `ARG` and shell line (bounded under 5 s). Pinned and recorded variants pass, and the
    repository, its real printf Secret patches and unconditional assignments pass. Against the D-UPS-19 merge
    (`a808cfc`) the file now gives 129 failures and 37 errors (the errors: review Python cases, `a808cfc` has no
    Python scanner); the four no-false-positive tests pass there.
    `tests/test_bootstrap_image_lock.py` now reads Python files with the Python scanner.
  - *Review fixes (independent review of `ebf9959`):* (H1, shell) a line that continues a line ending in `&&`, `||`,
    `|` or `\`, a backgrounded (`&`) or piped assignment, and every function body (`f() { ... }`, `f() ( ... )`, also
    one-line) count as conditional, so an image variable assigned there or used in a function is not a checked
    assignment; after the literal, any other appearance of the name rebinds it and fails (`read`, `printf -v`,
    `for`/`select`, `mapfile`/`readarray`, `getopts`, `unset`, `let`, `+=`, `declare`/`typeset`/`export`/`local`
    without a literal or with a transforming flag such as `-l`/`-n`), and an `eval`, `source` or `.` after the first
    checked assignment (or in a function) fails. (H1, Python) an upper-case `*IMAGE*` name counts only when every
    binding of it is a module-level `NAME = "<literal>"` with the same literal; a computed value (`or`, conditional
    expression, call, `input()`), `+=`, unpacking, a for/with/walrus/except target, a parameter, `global`, an import,
    `del` or a literal nested in `if`/a function fails (`NAME = re.compile("<literal>")` is a pattern, not an image).
    (M1) on `kubectl ... patch` only known global and patch flags with their known arity are accepted; any other flag
    (`--profile none`, `--vmodule x=2`, `--log-flush-frequency 5s`, `--dry-run server`) before the subcommand or among
    the patch arguments, and a second body flag, fail closed. (M2) a line that names `patch` next to something
    kubectl-like (`$KUBECTL`, `${KUBECTL_BIN}`, a backtick or `sh -c` string), or a `patch` word followed by a patch
    body/type flag (an alias, a wrapper function), fails unless each such word is a parsed invocation. (M3) the printf
    Secret/ConfigMap exception decodes the format's simple escapes before the `image` test and rejects `\x`, `\u`,
    octal escapes, a JSON `\u` escape, `%b` and a backslash in a printf argument (the six bootstrap patches still
    pass). (M4, Python) a `+`/`%`/`.format()` string expression is scanned as one folded fragment (a non-literal part
    in an image position fails), bytes literals are scanned, list concatenation and a command name held in a
    module-level string constant (`KUBECTL = "kubectl"`) make a command list, `env`, `exec`, `nsenter`, `xargs`,
    `timeout`, `nice`, `nohup`, `doas` are command prefixes, an environment lookup with a computed key, `getattr(os,
    "environ")`, `from os import environ` and a lookup of an `*IMAGE*` name on any mapping (an environment copy) fail,
    and `c["image"] = ...`, `V1Container(name, image)` and a dict listed under `containers`/`initContainers` are image
    positions. (Low) a JSON 6902 op on `/env/N/value` (or an `/env/N/name` that names an image) fails closed, and a
    JSON object whose only `syntax` key is `docker/dockerfile:1` is the allowed form. `ReviewRegressionTests` (9
    tests, part of the 35 in the file) hold the reviewer inputs and neighbouring variants; against `ebf9959` they
    record 79 failures (the variants that already failed there are kept as regression cover).
  - *What it proves:* among `scripts/`, `csp/` and `tests/`, an image set through `kubectl patch`, a Python script or
    a local Kustomize resource is held to the same per-file record as any other bootstrap image, and an image variable
    cannot take its value from the environment through the forms above. *What it does not prove:* the shell block
    structure is a heuristic over logical lines (quoted text, also across lines, comments and heredoc bodies are masked
    before keywords are read; `eval`, `source`d files and aliases are not followed but fail once an image variable is
    checked); a use in a function body must, like any use, come after the top-level assignment in the file
    (a function defined earlier fails even when it is only called later); the M2 check counts `patch` words, so a patch invocation hidden without the
    word `patch` on its line (a word built from variables) is not seen; keys and values that the printf arguments of an
    allowed Secret/ConfigMap stdin patch fill in are not traced; Python images assembled by code these forms do not
    show (a computed key on a copy of the environment, a value read at run time; command lists built step by step and
    container dicts reached through a variable or `**` are closed by D-UPS-21 below) are not seen; the accepted `fetched_as` file is trusted to be the locked upstream artifact (`fetch_verified` checks its
    SHA-256 at bootstrap time) and its images are the inventoried list the overlay replaces; a `# syntax=docker/dockerfile:1`
    file with a non-Dockerfile body is not locked (the standard frontend cannot build it); image bytes are not fetched.
  - *Alternatives not chosen:* (a) fail every `kubectl patch` read from stdin: it would force the bootstrap to put
    credentials on argv; (b) scan every dict `image` key in Python: the asset inventory and SBOM generators build report
    rows with an `image` field from rendered charts; (c) reject every local resource outside `scripts/`, `csp/` and
    `tests/` instead of following it: following keeps a legitimate shared base usable and still checks its images.
- **D-UPS-21, Python command lists and container dicts (#103, 2026-12-14):** closes the two Medium follow-ups and the
  `xargs` Low note of the D-UPS-20 review (`2d0bc4a`). Each is fail closed; no version, tag or digest changes and no
  `VERSIONS.md` row is added. None of these forms exists in the repository today.
  - *Gaps closed:* (M1) with a checked `*IMAGE*` constant in the file, `cmd = ["kubectl"]; cmd += ["run", "p",
    "--image", sys.argv[1]]`, `cmd.extend([...])`, `cmd.append(sys.argv[1])` after a trailing `--image`, and a list
    spliced into a command (`["kubectl"] + args`, `["kubectl", *args]`) passed, because only a single literal was read
    as a command; (M2) `client.V1Container(**{"name": "p", "image": sys.argv[1]})`, and a dict held in a variable and
    placed under `containers` (`{"containers": [c]}`, `containers=[c]`, `spec["containers"].append(c)`), passed because
    the dict was not container-shaped; (L1) `echo "$1" | xargs -I{} kubectl patch deploy x -p {}` passed because `{}`
    parses as an empty mapping.
  - *Rules (`check-pin-enforcement.py`):* (M1) a name bound to a list or tuple literal (also an empty one, one with a `*` item kept as one opaque item, or an
    annotated `x: T = [...]`) is followed
    through the later statements of the same block: `x += [<literal list>]`, `x = x + [...]`, `x.append(e)`,
    `x.extend([...])` and `x.insert(<int>, e)` are folded onto it in order, and the folded list is scanned as one
    command line (so a non-literal in an image position fails as before); a splice of a name bound once and folded
    cleanly is replaced by its items. Any other change is unfoldable: `+=`/`extend` of a non-literal, a slice or item
    assignment, `del x[...]`, another list method, a change in a nested block (`if`/`for`/`while`/`try`/`with`) or
    another function, an alias (`y = x`, `x.copy()`, `list(x)`, `x[:]`) or a splice of a name bound more than once or
    changed unfoldably. An unfoldable change fails when the list's known strings hold an image flag (`--image`,
    `--image=...`) or a command name, unless every binding starts with `helm template`, `helm version`, `kubectl get` or
    `kubectl kustomize` (optional arguments appended to a render or a read; the asset inventory generator's
    `command.extend(extra_args)` is that form). A command list whose last item is a bare `--image` fails. (M2) a dict
    literal is an image position when it has both `name` and `image` keys, is unpacked with `**` into a call or a dict,
    is listed under a `containers`/`initContainers`/`ephemeralContainers` key or keyword (also `init_containers=`,
    `ephemeral_containers=`), is appended, inserted or extended into `x["containers"]` or `x.containers`, or is bound
    to a name used in any of those places. (L1) a `kubectl patch` run by `xargs` in the same simple command fails
    closed, whatever its body.
  - *Design decision for M1:* fold literal changes in statement order within one block and fail closed on the rest.
    Alternatives: (a) fail every change of a list that names a command: the asset inventory generator appends
    optional `helm template` arguments under an `if`, and a render or read cannot run an image; (b) a data-flow
    analysis across branches and functions: much more code for forms the repository does not use, with the same
    fail-closed answer where it gives up; (c) fail any list method call on any name: report generators build
    Markdown line lists with `append`/`extend` in loops.
  - *Tests (`make validate`):* `DUps21Tests` in `tests/test_image_lock_followups.py` (4 tests, 39 in the file): 23 M1
    forms (the three review inputs, `insert` of the command, an empty list, `x = x + [...]`, a tuple, `docker run`, a
    function body, non-literal `extend`/`+=`, a loop, a branch, slice and item assignment, a computed `insert` index,
    a trailing `--image`, `+` and `*` splices, an alias, a command-name constant, a starred item in the bound list, an
    annotated binding), 9 M2 forms, 3 `xargs` forms and the 15 review forms below fail; a fold onto a checked
    constant, the optional-`helm template` pattern, a conditional `kubectl get` flag, appends after an exempt head,
    report line lists, a report row and a container dict with a checked constant pass. Against the D-UPS-20 gate
    (`056bbae`, unchanged at `7be680c`) 47 of the 50 failing subtests fail (the three that already failed there, a
    computed `insert` index, an `imageName` dict and `xargs -I %`, are kept as regression cover); against `5d34191`
    (before the review fixes) all 15 review subtests fail.
  - *Review fixes (independent review of `5d34191`):* (Medium) the `helm template`/`kubectl get` exemption looked only
    at the initial head, so `cmd = ["kubectl", "get"]; cmd[1] = "run"; cmd.append(sys.argv[1])`, `cmd[1:] =
    sys.argv[1:]`, a nested `cmd.insert(1, "run")`, `del cmd[1]`/`remove`/`pop` followed by `extend`, and an alias
    changed through `c2[1] = "run"` passed: the exemption now holds only when every unfoldable change is a pure append
    (`+=`, `.append`, `.extend`, `.insert` at a literal index of 2 or more); any other change, an alias, a splice and a
    rebinding to a non-literal in the same function (`cmd = sys.argv[1:]`) revoke it. (Low) a walrus
    (`cmd := [...]`), a chained assignment (`cmd = base = [...]`), tuple unpacking (`cmd, y = [...], 1`) and an
    attribute target (`self.cmd = [...]`) now bind a list whose changes are attributed (never folded, so a change of
    one that names a command or `--image` fails), and a change that hands an `--image` literal to a list the gate does
    not track (a parameter, `self.x`) fails. (Low) `cmd[:]`, `list(cmd)` and `cmd.copy()` are resolved as `cmd` when
    spliced (`subprocess.run(cmd[:] + ["--image", x])` now fails).
  - *What it does not prove:* a list changed through another name the gate cannot see (passed to a function that
    mutates it, `getattr(x, "append")`, `operator.iadd`), a splice of a call result (a splice of a parameter, the
    command-wrapper form, is closed by D-UPS-22 below), a container dict built by `dict(...)`, a comprehension or a function return value and later
    applied, a container dict without a `name` key placed under `containers` through a second variable or call
    (`cs = [c]; {"containers": cs}`, `spec.setdefault("containers", []).append(c)`, `spec["containers"][0] = c`), and
    arguments appended to the allowed `helm template`/`kubectl get` heads (a `helm --set image=...` was outside the
    gate's claimed scope until D-UPS-25 below, which checks the value overrides a helm command line shows; arguments
    appended to a Python `helm template` head stay unseen). Changes are attributed to a list by name across the whole file (conservative:
    a same-named list in another function can only add failures); only a rebinding to a non-literal is limited to the
    function that binds the list.
- **D-UPS-22, Python command wrappers (#103, 2026-12-14):** closes the wrapper limit D-UPS-21 left open. Fail closed;
  no version, tag or digest changes and no `VERSIONS.md` row is added. No call in the repository was a bypass.
  - *Gap closed:* `def kubectl(*args, ...): return subprocess.check_output(["kubectl", "--request-timeout=30s",
    *args], ...)` in `scripts/common/live_checks.py` builds a command list from its parameter, so a call such as
    `kubectl("-n", "x", "run", "p", "--image", sys.argv[1])`, in the same file or in a file that imports it
    (`scripts/ops/pipeline_e2e.py` does: `from live_checks import kubectl`), was a function call, not a command list,
    and passed.
  - *Rule (`check-pin-enforcement.py`, `_py_wrappers`):* a function (module-level, nested or a method) that splices
    one of its own parameters into a command list is a wrapper: `[<head>, *p, <tail>]`, `[<head>] + p` (also
    `list(p)`, `tuple(p)`, `p[:]`, `p.copy()`), `x += p`/`x.extend(p)` onto a list bound once, and a `*args` used as a
    whole (`subprocess.run(args)`: the call's arguments are the whole command). The head must start with a
    `PY_COMMANDS` command (`["git", *args]` is no wrapper). Each call of a wrapper (same file by name or
    `self.`/`cls.`; another scanned file through `from M import f [as g]`, `import M [as a]` then `a.f(...)`,
    `from P import M`, or a relative import; a module name matches every scanned file under `scripts/`/`csp/` whose
    dotted path ends with it) is scanned as one command line: head, the call's arguments for the parameter (the
    positional arguments after the named ones for a vararg; the positional or keyword argument for a list
    parameter), tail. So a non-literal or unchecked image fails and a pinned literal or checked `*IMAGE*` constant
    passes, as in any command list. A `*x` argument whose list D-UPS-21 resolved is expanded; any other
    (`*sys.argv[1:]`) fails only when the known words before a `--` hold an image flag or an image-running subcommand
    (`run`, `create`, `debug`, `set`, `patch`, `pull`) of a known command. A call ending in a bare `--image` fails. A
    parameter spliced into another call (`kafka_probe(*args)` in `scripts/ops/pipeline_e2e.py` passes its arguments
    on to `kubectl`) or after a non-literal first item (`[exe, *args]`) is not modelled: a call of that wrapper fails
    when any argument is an image flag literal (`--image`, `--image=...`, also an f-string or an item of a list
    argument).
  - *Design decision:* map each wrapper to its literal head once (a per-file pre-pass over every scanned Python file,
    keyed by file and function name) and reuse the existing command-line checks at each call. Alternatives: (a) fail
    every wrapper definition: `live_checks.kubectl` is the shared live-test transport used by many reads and execs;
    (b) inter-procedural data flow (follow `kafka_probe` into `kubectl` and fold the heads): exact for pass-through
    wrappers, but a fixpoint over files for one form the repository uses only for `exec`; (c) treat an opaque `*x`
    at a call as always failing: `kafka_probe` itself calls `kubectl(..., "exec", ..., *args)`, a false positive on
    a command that cannot run an image.
  - *Tests (`make validate`):* `DUps22Tests` in `tests/test_image_lock_followups.py` (6 tests, 45 in the file): 23
    same-file forms (argv, a parameter, a tag-only literal and an f-string after `--image`, a bare trailing `--image`,
    opaque splices into `run`/`set image`/next to `--image`, `docker` and tuple heads, `["kubectl"] + list(args)`, a
    list parameter positional, by keyword and through a variable, a resolved `*a`, a head holding `run`, a
    command-name constant, a vararg used whole, a nested and a method wrapper, a pass-through wrapper with `--image`
    and with an f-string, a non-literal head), 10 import forms (`from live_checks import kubectl`,
    `from common.live_checks import ...`, aliased, aliased with an f-string, `import live_checks`, `import ... as lc`,
    a dotted module attribute, `from common import live_checks`, an opaque splice, the imported `kafka_probe`) and 2
    new-module forms (a relative import, a module attribute) fail; a pinned constant, a pinned literal, a pinned
    constant through a list parameter, the `live_checks` and `pipeline_e2e` call patterns, an opaque splice after
    `--`, an opaque `get`, a `git` wrapper and a `print`-style vararg pass, an imported wrapper with a pinned
    constant needs and then passes with its `VERSIONS.md` record, and the repository passes unchanged. Against the
    D-UPS-21 gate (`3edf235`) 32 of the 35 must-fail cases pass (the three f-string `--image=` forms already failed
    there because the f-string is scanned on its own; they stay as regression cover).
  - *What it does not prove:* a wrapper reached through another name (`run = kubectl`, `functools.partial`,
    `getattr`, a callback argument, `from M import *`), a lambda, a call through an instance attribute other than `self`/`cls`, a
    wrapper defined outside the scanned Python files (`scripts/ci/`, tests, installed packages), a fully opaque call
    (`kubectl(*sys.argv[1:])`: no known word names a subcommand or flag) and an opaque splice into a pass-through
    wrapper without an image flag literal (`kafka_probe(*sys.argv[1:])`). A module name is matched by path suffix,
    not by the importing script's real `sys.path` (conservative: an extra match only adds checks). Closed by D-UPS-23
    below: a starred list/tuple literal argument or item (`kubectl(*["run", ...])`), a pass-through to a call named
    after a command checked only for image flag literals (`kp("set", "image", "deploy/x", f"c={x}")`), and a vararg
    read through `list(args)` bound to a name or a slice.

- **D-UPS-23, starred literals and pass-through wrappers (#103, 2026-12-14):** closes the Medium and two Lows of the
  D-UPS-22 independent review. Fail closed; no version, tag or digest changes and no `VERSIONS.md` row is added. No
  call in the repository was a bypass.
  - *Gap closed:* a starred list/tuple literal was one opaque item, so `kubectl(*["run", "p", "--image", x])`,
    `kubectl(*["set", "image", "deploy/x", "c=nginx:latest"])` (a wrapper call) and
    `subprocess.run(["kubectl", *["run", "p", "--image", x]])` (a command list) passed. A wrapper that passes its
    parameter on (`def kp(*a): return kubectl("-n", "x", *a)`) was checked only for image flag literals, so
    `kp("set", "image", "deploy/x", f"c={x}")` passed; a vararg read through `rest = list(args)` or a slice
    (`args[0:]`) was not seen as the vararg.
  - *Rule (`check-pin-enforcement.py`, `_py_inline_starred`, `_py_wrappers`):* wherever a starred item is read (the
    items of a command list or `+` chain, a bound or folded list, a wrapper's own head, and a wrapper call's
    arguments), a starred list/tuple literal is replaced by its items, recursively; any other starred item keeps its
    D-UPS-21/22 handling. A parameter spliced into a call whose function name is a `PY_COMMANDS` command
    (`kubectl(...)`, `self.kubectl(...)`, `lc.docker(...)`) with no literal `--` before the splice is a wrapper of
    that command: head = the command name and the call's arguments before the splice, tail = the arguments after it,
    so its calls get the full command-line checks (a pinned constant now passes where D-UPS-22 failed any `--image`
    literal). A parameter spliced after a `--` or into any other call stays opaque as before. Inside a wrapper a
    whole copy or any slice of a parameter (`list(a)`, `tuple(a)`, `a.copy()`, `a[1:]`), or a name bound once in the
    function to one of those (`rest = list(args)`), is that parameter.
  - *Design decision:* inline the literal at the few places that read starred items (one helper) rather than
    resolving `*` generically, and model a pass-through only by its callee's name. Alternatives: (a) fail every
    starred literal: a legitimate form for read commands (`*["get", "pods"]`); (b) follow the callee into the other
    wrapper and fold its head (inter-procedural, across files): exact but a fixpoint for a form the repository does
    not use; (c) apply the image-running-subcommand rule to every opaque pass-through call: `def log(*a): print(*a)`
    is also a pass-through, and `log("run", x)` would be a false positive.
  - *Tests (`make validate`):* `DUps23Tests` in `tests/test_image_lock_followups.py` (2 tests, 47 in the file): 24
    must-fail forms (starred list/tuple/nested literal at a wrapper call, after a named positional and in a list
    parameter; starred list/tuple/tag/command in a command list, a `+` chain, a bound and a folded list and a wrapper
    head; a pass-through with `set image` and an f-string, a tag, `--image`, a starred list and an opaque splice into
    `run`; a vararg through `list(args)`, `tuple(args)` with `+`, `args[0:]` and a bound slice) and 11 must-pass forms
    (pinned literals and checked constants in starred lists, starred reads, a pass-through with a pinned constant and
    with a read, a pass-through after `--`, `list(args)` with a read, a `print`-style vararg through `list`). Against
    the D-UPS-22 gate (`1431568`) 16 of the 24 must-fail cases pass (the other 8 already failed there through a
    scanned constant or the opaque-splice rule; they stay as regression cover), and the pass-through with a pinned
    constant failed there.
  - *What it does not prove:* a pass-through to a function not named after a command (`def kp(*a): return
    run_kubectl(*a)`) is still checked only for image flag literals (D-UPS-22 rule); a pass-through's scanned line
    holds the outer call's own words, not the inner wrapper's head and tail (`kubectl -n x ...` without
    `--request-timeout=30s`; image checks are unaffected). Two spliced list parameters in one wrapper are each
    checked with the other as its literal words, not combined; an image held in a default argument value
    (`def k(image="nginx:latest")`), a call through `**{"args": [...]}` and a wrapper that joins its parameter into a
    shell string (`" ".join(args)`) are not modelled. A parameter alias is a name bound once; a parameter rebuilt in a
    loop or a comprehension is not one.
- **D-UPS-24, starred `list()` calls and vararg copies (#103, 2026-12-14):** closes the two Lows of the D-UPS-23
  independent review. Fail closed; no version, tag or digest changes and no `VERSIONS.md` row is added. No call in the
  repository was a bypass.
  - *Gap closed:* a starred call wrapping a literal stayed one opaque item, so `kubectl(*list(["run", "p", "--image",
    x]))`, `kubectl(*tuple([...]))`, `subprocess.run(["kubectl", *list([...])])` and `kubectl(*(w for w in [...]))`
    passed. Inside a wrapper `rest = [*args]` (or `(*args,)`, `[*args[1:]]`) then `subprocess.run(["kubectl",
    *rest])` passed for `k("run", "p", "--image", sys.argv[1])`, while `["kubectl"] + rest` failed: the list-literal
    path did not resolve `*rest` the way the `+` path did, and `[*args]` was not a parameter alias.
  - *Rule (`check-pin-enforcement.py`, `_py_literal_items`, `_py_inline_starred`, `_py_wrappers`):* a starred
    `list(<x>)`, `tuple(<x>)`, or identity comprehension `(w for w in <x>)` / `[w for w in <x>]`, where `<x>` is a
    list/tuple literal or again one of these forms, is inlined like a starred literal; any other starred call stays
    opaque as before (`sorted()`, a filtered or mapped comprehension). Inside a wrapper `[*p]` and `(*p,)` are `p`
    (with the D-UPS-23 copies and slices, so `[*args[1:]]` and `[*alias]` too), and a wrapper's list literal is read
    through `_PyLists.expand` like a `+` chain, so a starred name bound once to a list resolves to its items, except
    a name that is the function's own parameter or its alias (`_PyLists.resolved` is keyed by bare name file-wide, so
    `args = ['get']` in another function, at module level or in a class must not replace a wrapper's `*args`; this
    also closes a pre-existing bypass, `['kubectl'] + args` with a module-level `args = ['get']`).
  - *Design decision:* unwrap only identity forms whose items are statically the literal's items. Alternatives: (a)
    fail every starred call: `*sorted(x)` and similar reads are legitimate; (b) evaluate arbitrary comprehensions:
    a filter or mapping changes the items and would need an evaluator.
  - *Tests (`make validate`):* `DUps24Tests` in `tests/test_image_lock_followups.py` (4 tests, 51 in the file): 30
    must-fail forms (starred `list([...])`, `tuple([...])`, `list((...))`, nested `list(tuple(...))`, a generator and
    a list comprehension at a wrapper call, in a command list, a `+` chain, a bound list and a pass-through; a vararg
    through `[*args]`, `(*args,)`, `[*args[0:]]`, an alias of an alias, `list()` of an alias, a list parameter copy
    and `+ rest`; a wrapper parameter whose name the file binds to a list elsewhere: in another function, at module
    level as `[]` and `['get']`, after the call, as a class attribute, as a list parameter, in a bare and a `list()`
    `+` chain and as an alias) and 11 must-pass forms (pinned literals and checked constants through those forms,
    starred reads, `[*args]`/`(*args,)` with a read and a pinned constant, a same-name list elsewhere with a pinned
    constant, a `print`-style vararg through `[*a]`). Against the D-UPS-23 gate (`e4004c5`) 19 of the 30 must-fail
    cases pass; the other 11 (a starred `docker run` command, `+ rest`, `list(rest)` and 8 same-name cases) already
    failed there and stay as regression cover. 7 same-name cases passed the first D-UPS-24 commit (`1808f0a`), which
    resolved the name file-wide inside wrappers (independent review finding).
  - *What it does not prove:* a starred non-identity call (`*sorted([...])`, `*map(str, [...])`, `*(w for w in [...]
    if w)`), a set literal or set comprehension under `*` (`*{...}`, unordered), a comprehension with two generators
    (`*(w for x in [0] for w in [...])`) and, inside a wrapper, a parameter rebuilt by a comprehension (`[a for a in
    args]`, `*(a for a in args)`) stay opaque and pass when no known word before them is an image flag; the other
    D-UPS-23 limits are unchanged.

- **D-UPS-25, helm value overrides (#103, 2026-12-14):** closes the `helm --set image=...` limit D-UPS-21 left
  outside the gate's scope. Fail closed; no version, tag or digest changes and no `VERSIONS.md` row is added.
  - *Gap closed:* the gate pinned each chart's version (`check_shell_helm`) and the bootstrap image lock recorded the
    images each locked chart deploys (`bootstrap-upstream-images.yaml`, taken with the bootstrap's own `--set` flags),
    but a `helm install`, `helm upgrade` or `helm template` (the bootstrap pipes `helm template` into
    `kubectl apply`, so it is not only a render) can replace those images with `--set`, `--set-string`,
    `--set-literal`, `--set-file`, `--set-json`, `-f/--values <file>` or `--post-renderer`, and
    `--reuse-values`/`--reset-then-reuse-values` bring back overrides set on the cluster. None of these was read, so
    `helm upgrade --install cilium "${FETCH_DIR}/cilium-1.20.0.tgz" --version 1.20.0 --set image.tag=v2` passed (119
    of the 123 must-fail cases below pass the D-UPS-24 gate `298925b`).
  - *Rule (`check-pin-enforcement.py`, `helm_value_overrides`):* every `helm install|upgrade|template` on a logical
    line of the scanned shell text (heredoc bodies included), of the Python text rendered as shell lines (command
    lists and wrapper calls, D-UPS-20 to 24), and of every Makefile (`Makefile`, `makefile`, `GNUmakefile`, `*.mk`)
    and `*.sh` under `demo/` and `scripts/ci/` (the other files `check_shell_helm` reads; only these rules there) is
    parsed after global flags, up to the next `|`, `;`, `&&`, `||` or `&`, with helm v3.16.4's value flags (`-f`,
    `-fFILE`, `-f=FILE`, `--values=`, a short cluster such as `-if`). A key path is image-ish when a segment (lower
    case, `[n]` dropped) is `image`, `images`, `repository`, `registry`, `tag` or `digest` or contains `image`
    (`imageName`, `imageTag`, `imageRegistry`, `image.override`, `sidecarImage`, ...), unless a segment is
    `imagePullPolicy`, `pullPolicy`, `imagePullSecrets` or `pullSecrets`. (1) `--set`, `--set-string` (both split at
    unescaped commas outside `{}`) and `--set-literal`: an image-ish key needs a literal `repo:tag@sha256:<64 hex>`
    value, which joins the bootstrap image lock like a `--image=` (a `<file> IMAGE <ref>` record in `VERSIONS.md`,
    the deployed pin's digest where one exists); a non-literal key fails. (2) `--set-file` on an image-ish key,
    a non-literal `--set-json`, one that does not decode as JSON (each `key=<json>` pair is decoded, escapes
    included, and its scalars are checked like `--set` values under the key path), `--post-renderer`, `--post-renderer-args`,
    `--reuse-values` and `--reset-then-reuse-values` fail. (3) `-f/--values` (comma lists too): a relative path read
    from the repository root, or `${<NAME>ROOT}/...`, must be a repository file; it is read as YAML and every scalar
    under an image-ish key path is checked like a `--set` value, except that one equal to its deployed
    `VERSIONS.md` pin needs no per-file record (a chart's own `values.yaml` re-read by a render); stdin (`-`), a URL,
    a process substitution, an absolute or outside path, any other variable path, a missing file and unparsable YAML
    fail. (4) `"${NAME[@]}"`/`${NAME[*]}` is replaced by the words of every `NAME=(...)`/`NAME+=(...)` of the same
    file, all branches together; a name without one, bound any other way (`NAME[i]=`, `read -a`, ...), `"$@"`/`$*`
    and an unresolved Python splice (`*x`, rendered as `${PYSPLICE[@]}`) fail, except a splice into a Python
    `helm template` (the D-UPS-21 render exemption, kept). (5) When a command has more than two positionals (helm takes
    at most a release and a chart), every variable or command-substitution word among them fails, wherever it stands
    (a word holding an unescaped backtick substitution anywhere, quoted or not, counts as one; shell lines and Python command lists or wrapper calls; not Python string constants, whose holes are message
    text). (6) A helm command inside backticks or `$( ... )`/`<( ... )`, the script of `sh|bash|zsh|dash|ksh|ash -c`
    (also `-ec`, `-lc`, `-euo pipefail -c`, `--norc -c`, `-c -- '...'`), a `<<<` here-string and the words after `eval`
    are parsed as their own lines. (7) Backstop: a shell or Makefile line whose text (quoted strings included) holds
    more `helm [flags] install|upgrade|template` commands than were parsed as helm commands, directly or through (6),
    and that also holds an override flag word (`--set*`, `--values`, `--post-renderer`, `--post-renderer-args`,
    `--reuse-values`, `--reset-then-reuse-values`, or a single-dash short-flag word whose letters include `f`: `-f`, a
    glued `-f/tmp/v.yaml` or `-f-`, a bundle `-if`/`-fi`; `--force` and `-n` are not flag words) fails as "helm
    override in an unparsed shell string" (a string piped to a shell, `vagrant ssh -c '...'`, `ssh host "helm ..."`, a
    log message that spells out such a command). (8) A line whose text has a variable expansion or a command
    substitution as the command word of `install|upgrade|template` (`$HELM`, `"${HELM}"`, `${HELM:-helm}`, a Makefile
    `$(HELM)` or `$$(which helm)`, `$(which helm)`, `"$(command -v helm)"`, `` `which helm` ``, a positional or
    special parameter `$1`-`$9`, `${N}`, `$@`, `$*`; any variable name or substitution body), optionally followed by global flag words and their values (`-n ns`, `--debug`), and also an
    override flag word fails as "helm held in a variable"; without an override flag word the command is read as a
    literal `helm` one, so rules 4 and 5 apply to its words (`$HELM upgrade x c ${SETS}`, `"$@"`, an unresolved
    array splice fail). Keys are read as helm's strvals parser reads
    them: a backslash escapes any next character (`ima\ge` is `image`). Values-file
    references are reported separately and do not count toward the D-UPS-17 coverage minimums.
  - *Found (repository text, 2026-12-14):* the cilium, MetalLB and Flink operator lines and `tests/15` set no
    image-ish key; the two bootstrap renders read `gitops/values/sso.yaml`, `profile-full.yaml` and
    `shop-generator-lab.yaml` through `DATA_PROFILE_VALUES`/`PLATFORM_EXTRA_VALUES` (no image keys); `tests/19`
    re-reads `gitops/charts/beluga-platform/values.yaml`, whose four images equal their deployed pins. Two
    occurrences use a variable values path the rule cannot resolve: (a) `scripts/gitops/01-argocd-bootstrap.sh:857`
    (reported at the helm line 859) `PLATFORM_EXTRA_VALUES+=(-f "${BELUGA_PLATFORM_VALUES_EXTRA}")`, a values file
    named by the environment (`kakao-up.sh` passes `values-kakao.yaml`), applied with `kubectl apply`; (b)
    `tests/19-kakao-overlay-static.sh:131` `helm template gitops/charts/beluga-data -f "$1"`, a negative render of a
    temporary stale `sso.yaml` whose output is discarded. Lead decision: neither script changes (the Kakao path could
    not be executed to verify a change); both are reviewed exceptions with a compensating control (below).
  - *Exceptions (`scripts/ci/helm-values-exceptions.yaml`, `helm_values_exceptions`):* each entry names a repository
    `file`, the exact logical `line` that holds the `-f` word (whitespace collapsed; for an array word the
    `NAME+=(...)` line, not the helm line), the values `path` word, a `reason` and the `candidates` it may resolve
    to. An entry matches only that line in that file with that path; any other variable values path still fails,
    and an entry no scanned line matches (the line gone or changed) fails the gate as stale. Compensating control:
    every candidate must exist and is scanned with the same image-key rule as a literal `-f` file.
    `render_only: true` is allowed only under `tests/` with no candidates and additionally needs a `helm template`
    whose output that line does not pipe on (what a caller does with a function's output is not followed; it rests
    on review of the named test). Entries: (a) candidates `gitops/charts/beluga-platform/values-kakao.yaml`
    (what `kakao-up.sh` passes; no image keys today); (b) render-only, no candidates. The Kakao bootstrap itself was
    not executed for this change: the exception records the reviewed candidate, it does not prove what a Kakao node
    passes at run time.
  - *Design decision:* require the one form whose meaning does not depend on the chart: a full pinned reference,
    then reuse the D-UPS-17 per-file records. Alternatives: (a) accept a digest-only override (`*.digest=sha256:...`)
    as the brief suggested: it binds content but not to a `VERSIONS.md` record, so a later digest swap is invisible,
    and a chart may ignore a digest unless another key enables it (cilium `useDigest`), leaving a repository or tag
    override next to it unpinned; (b) assemble split `repository`/`tag`/`digest` keys into one reference: the same
    chart-semantics problem without rendering; (c) render each command with `helm template` and diff the images:
    exact, but needs the upstream archives in CI (the bootstrap fetches them at run time) and a renderer for every
    shell form; (d) exempt `helm template` as render-only: the bootstrap applies its output.
  - *Tests (`make validate`):* `tests/test_helm_override_lock.py` (16 tests): 83 shell, 5 Makefile and 15 Python
    must-fail forms (tag, repository, registry, digest-only, split, list and non-literal `--set*` values, a second
    pair, `--set=`, non-literal keys, `--set-file`, `--set-json`, `--post-renderer`, reuse flags, each `-f` source,
    values files with image keys, null and broken YAML, attached and clustered `-f`, arrays built, appended in a
    branch, nested, unassigned and rebound, `"$@"`, a variable or substitution after the chart, `helm template`
    piped to `kubectl`, `sudo`, a global flag, a heredoc; Makefile recipes with a literal, a make variable, `@`, a
    values variable and a post-renderer; Python command lists, a folded list, a shell string, wrapper calls and
    opaque splices; the review forms below) and 40 must-pass forms (the real cilium and Flink lines, pull policy and pull secrets, recorded
    pinned overrides, other keys, repository and `${BELUGA_ROOT}` values files, a deployed pin in a values file,
    literal arrays, renders to a file, the `make validate` render, Python renders with appended arguments, error
    messages); Makefile and `demo/` discovery through `scan_bootstrap_images`; `ExceptionTests` (6 tests): the two
    listed lines pass, while another variable, the listed variable on a changed line, the listed line in another
    file, a direct `helm -f` of the listed variable, the `tests/19` line piped to `kubectl`, with a redirection added
    or as an upgrade fail; an extra entry and a changed `tests/19` line fail as stale; a candidate with an unpinned
    or tag-only image and a missing candidate fail; six malformed entries fail (also an entry that is not render-only
    without candidates). Against the D-UPS-24 gate (`298925b`) 119 of the 123 must-fail cases pass (a `--set-json`
    naming a tag-only image, an unparsable line, a variable chart word and an unquoted `out=$(helm ...)` already
    failed) and all 42 must-pass cases pass.
  - *Review fixes (independent review of `4cda3e6`):* (M1) helm inside backticks, `sh -c`/`bash -c` scripts and
    `eval` was invisible; it is now parsed (rule 6). (M2) `--set-json 'controller={"im\u0061ge":"evil:1"}'` passed
    because the text was matched, not decoded; values are now decoded (rule 2). (Lows) a variable before the release
    or between release and chart, a bare trailing variable in a Python helm list or wrapper call (rule 5), and an
    exception that is not render-only without candidates now fail. 20 subtests cover these (17 shell, 3 Python);
    17 of them pass `4cda3e6` (three `--set-json` forms already failed on the text match).
  - *Review fixes (independent re-review of `c69bc9f`):* (N1) helm's strvals key parser treats `\x` as `x`, but only
    `\.` was unescaped, so `--set 'controller.ima\ge=evil:1'`, `ima\ge`, `re\pository`, `--set-string 'ta\g=evil'`
    and `--set-json 'controller.ima\ge="evil:1"'` set an image and passed; keys are now split and unescaped the way
    strvals does. (N2) shell strings were still invisible after `bash -euo pipefail -c`, `bash -o pipefail -c`,
    `bash --norc -c`, `bash -c -- '...'`, inside `$( ... )` (also in double quotes and line-leading) and in `<<<`
    here-strings; these are now parsed (rule 6), and the backstop (rule 7) fails the remaining forms instead of
    chasing each one: `echo '<helm ...>' | bash`, `vagrant ssh master -c '<helm ...>'`, `ssh node "<helm ...>"` and a
    Makefile recipe piping a string to `sh`. Fail-closed consequence: a log message that spells out a whole
    `helm upgrade ... --set ...` command now fails (the repository has none; messages that only mention helm or flags,
    such as the `make validate` echo and the Flink `...-helm.tgz` file name, pass). 20 must-fail subtests cover these
    (19 shell, 1 Makefile) and 3 must-pass forms the backstop must not trip; 19 of the 20 pass `c69bc9f` (the unquoted
    `out=$(helm ...)` already failed on the bootstrap text rules).
  - *Follow-up (#103, after `0ef31a3`):* the backstop's flag words missed a glued value (`-f/tmp/evil.yaml`), `-f-`,
    short-flag bundles with `f` (`-if FILE`, `-fi`), `--reset-then-reuse-values` and `--post-renderer-args`, so
    `echo 'helm upgrade x repo/c -f/tmp/evil.yaml' | bash` passed; rule 7 now matches them, and rule 8 fails helm held
    in a variable. Fail-closed consequence: on a line with an unparsed helm command, any single-dash word containing
    `f` (`rm -rf`) now trips the backstop, and a message that spells out `$HELM upgrade ... -f ...` fails (the
    repository has neither). 12 must-fail subtests (10 shell, 2 Makefile) and 4 must-pass forms (`--force -n` and
    `-ia` in a piped string, `$HELM` without overrides, `$HELM lint -f`) cover these, and the gate self-test gains 6
    must-fail and 1 must-pass check; all 12 must-fail subtests pass the `0ef31a3` gate and all 4 must-pass forms pass
    it. The suite now holds 112 shell, 8 Makefile and 15 Python must-fail forms and 34 shell, 4 Makefile and 8 Python
    must-pass forms.
  - *Follow-up (#103, after `3d951bb`):* rule 8 matched only `$(NAME)` and the backstop's helm text needs blank space
    straight after `helm`, so helm reached through a command substitution passed (`$(which helm) upgrade x c --set
    image.tag=v2`, `` `which helm` upgrade ... ``, `"$(command -v helm)" upgrade x c -f /tmp/v.yaml`,
    `$(type -P helm) install ...`), as did a variable word after a variable helm (`$HELM upgrade x c ${SETS}`) and a
    global flag before the subcommand (`$HELM -n ns upgrade ... --set image.tag=v2`). Rule 8 now takes any command
    substitution (`$( ... )` with one level of nested parentheses, or backticks, quoted or not, and a Makefile `$$`)
    as the command word, whatever it runs, skips global flag words and their values before the subcommand, and reads
    a command without override text as a literal helm command. Fail-closed consequence: a substitution that is not
    helm (`$(pick-tool) install ... -f x`) fails on a line with an override flag word (the repository has none); the
    file's literal arrays are now collected when it has such a command even if it never names `helm`. 14 must-fail
    subtests (12 shell, 2 Makefile) and 7 must-pass forms (`$HELM -n ns`, `$(which helm) --debug` and a Makefile
    `$(HELM) -n ns` without overrides, a substituted `helm template` to a file, release and chart variables,
    `` `which helm` version ``, a literal array after `$HELM`) cover these, and the gate self-test gains 4 must-fail
    and 1 must-pass check; all 14 must-fail subtests pass the `3d951bb` gate and all 7 must-pass forms pass it. The
    suite now holds 124 shell, 10 Makefile and 15 Python must-fail forms and 40 shell, 5 Makefile and 8 Python
    must-pass forms.
  - *Follow-up (#103, after `80f24f7`):* rule 5 read a word as variable only when it started with `$`, and shlex
    splits a backtick substitution at its blanks, so a backtick word after the chart passed (``helm upgrade x c
    `printf -- '--%s image.tag=v2' set` ``, also after `$(which helm)` through rule 8's literal re-read, quoted, inside
    a word, on a continuation line, in a Makefile recipe); rule 8's command word did not take a positional parameter
    (`"$1" upgrade x c --set image.tag=v2`, `${1} upgrade ...`, `$1 install ...`, `"$@"`, `$*`). Each unescaped
    backtick substitution outside single quotes is now rendered as one `` $`...` `` placeholder inside its word before
    tokenizing, and a word holding it is a variable word for rule 5 (helm inside the backticks is still parsed from the
    line's text by rule 6); rule 8 also takes `$1`-`$9`, `${N}`, `$@` and `$*` as the command word. 19 must-fail
    subtests (18 shell, 1 Makefile) and 4 must-pass forms (a backtick release with a chart only, a quoted `$1` without
    overrides, single-quoted and escaped backticks in a value) cover these, and the gate self-test gains 4 must-fail
    and 1 must-pass check. 12 of the 19 must-fail subtests (11 shell, 1 Makefile) pass the `80f24f7` gate; the other 7
    are regression tests for forms already closed but untested (`$(which helm) --kube-context=a upgrade ...`, line
    continuation with literal and substituted helm, `sudo`/`env` prefixes before `helm`, `$HELM` and
    `$(which helm)`); all 4 must-pass forms pass it. The suite now holds 142 shell, 11 Makefile and 15 Python must-fail
    forms and 44 shell, 5 Makefile and 8 Python must-pass forms.
  - *What it does not prove:* the images a chart renders from its own defaults (inventoried, D-UPS-17/D9); a scalar
    variable in a release or chart position, or holding a flag word placed where a value is expected; a non-literal
    value of a non-image key (helm splits `--set` values at commas after the shell expands them, so
    `--set "baseDomain=${BASE_DOMAIN}"` could add a key if the variable held one; the repository's two such values
    come from cluster configuration); a helm binary held in a variable or reached through a command substitution whose
    subcommand is not a literal word after the global flags (`$HELM "$SUB" ...`), or a substitution nested deeper than
    one level of parentheses (`$(a $(b $(c))) upgrade ...`) or a backtick nested in a backtick; rule 8's literal
    re-read parses the whole line again for each variable command word on it, so its cost is quadratic in their number
    on one pathological line (400 take about 1 s; the repository's lines hold at most one, so this is a speed limit,
    not a bypass); fail-closed side effect: any variable
    command word followed by flag words and `install` with `-f` on the line, such as `$PY -m pip install -f URL pkg`,
    fails as helm held in a variable (the repository has none); helm in Python outside
    a command list, wrapper call or string; arguments appended to a Python `helm template` head (D-UPS-21 render
    exemption) and, as for kubectl, a Python helm list extended after the fact (`+ get()`, `.append(t)`); a helm
    name the lexer does not see as `helm` (`he''lm`, an alias, `helm3`); a command string held in a variable
    (`sh -c "$CMD"`, `vagrant ssh -c "$CMD"`) or built by Python string concatenation
    (`os.system('helm upgrade ' + get())`), which neither the parser nor the backstop can read; a remote or `su -c`
    command string without an override flag word in its text (the backstop needs one); the pull-policy exclusion
    drops every key under a pull-policy or pull-secrets segment, so `--set image.pullPolicy.x=...` is not checked
    (helm would set a map there, not an image); a reassignment of an exception's variable inside the script, or reuse of an
    exception's array by another helm call (guarded by review of the exact listed line); the `${<NAME>ROOT}/`
    path heuristic (any variable ending in ROOT is taken as the repository root); values files are matched by YAML
    key paths, not by what the chart's templates read.

- **D-UPS-26, dependency quarantine list and compromised-dependency runbook (#103, 2026-12-14):** implements the
  quarantine part of section 3.6 and follow-up tasks 6 and 7. No version, tag or digest changes.
  - *Gap closed:* nothing stopped a version known to be yanked or compromised from being pinned, or pinned again
    after a revert; rollback was only "`git revert` plus an Argo CD sync" (`RELEASING.md`, Rollback), and there was no
    negative test for a yanked version (criteria 6 and 8 of #103).
  - *Rule (`scripts/ci/check-quarantine.py`, in `make validate`):* `policies/quarantine.yaml` is a reviewed list
    (empty at introduction) whose entries carry `ecosystem` (`upstream-artifact`, `oci-image`, `pypi`, `npm`,
    `github-action`), an exact `name`, `version` and/or `digest` (`sha256:<64 hex>`), `reason`, `source`, `date`
    (YYYY-MM-DD) and `issue`. The list fails validation on unknown keys or ecosystems, a missing or empty
    reason/source/date/issue, a bad digest/date/issue form, a range, wildcard or prefix in a name or version, an
    unquoted version YAML reads as a number, a field the ecosystem does not take (version on an upstream artifact,
    digest on npm or an action), a non-40-hex action ref, duplicate entries and duplicate YAML keys. The gate then
    fails on every exact match in a pinned input: an upstream artifact's URL or SHA-256 on a
    `configs/upstream-artifacts.sha256` line, or the URL/hash in any scanned file (Dockerfile verified downloads); an
    image digest anywhere in a scanned file (`VERSIONS.md` records, Dockerfile `FROM`, chart values and templates,
    bootstrap and test images) or a `<name>:<tag>` image reference (`docker.io/` and `library/` spellings are the
    same Docker Hub name); a PyPI `name==version` in requirements, constraints and pylock files (PEP 503 names,
    extras and markers ignored), inline in any scanned file (`pip install x==1.0`) or in a PEP 751
    `pylock*.toml`, or a distribution hash in a `--hash` line; an npm `packages` entry (path name or alias target)
    with that version in a `package-lock.json`/`npm-shrinkwrap.json` (lockfile v1 fails closed); a
    `uses: <name>@<sha>` in `.github/workflows` or an `action.yml`. Scanned files are everything Git tracks or does
    not ignore except prose Markdown (`*.md` other than `VERSIONS.md`), `docs/` and the list itself. The error names
    the entry, its reason and source, and each `file:line`. A built-in self-test turns one real pin per ecosystem
    (lock URL and hash, a `VERSIONS.md` image tag and digest, a PyPI pin, an npm package, an action SHA) into an
    entry that must fail and a one-character variant that must not; the gate also fails when the lock, PyPI, npm or
    workflow sources yield no pins (a moved file would make it match nothing).
  - *Runbook:* `RELEASING.md` "Compromised dependency" (bilingual): add the entry, let the gate list every pin,
    replace each pin by the D-UPS rules (`VERSIONS.md` and digests, recomputed lock hash, regenerated Python locks,
    `npm install`, action SHA) or revert, CI green, independent review on the head SHA, merge, Argo CD sync, then
    check the pods' `imageID` no longer shows the quarantined digest, rebuild repository images and rotate
    credentials the artifact could read. Entries are kept; one is removed only when its source withdraws the advisory.
  - *Design and alternatives:* exact matching only (since #666 exact after normalisation, see the matching
    follow-up below), so an entry can neither silently miss a pin through
    normalisation nor block unrelated versions through a range; a range or "all versions before X" would need
    per-ecosystem version semantics and is left to scanners. A separate file rather than a `VERSIONS.md` column
    because quarantined versions are by definition not in `VERSIONS.md` any more and the list must cover locks
    `VERSIONS.md` does not list (Python, npm, actions). `policies/` was chosen because the policy compiler reads named
    files only (`catalog`, `groups`, `resources`, `roles`, `logins`) and `license-policy.yaml` and
    `data-standards.yaml` already live there. Reusing `check-pin-enforcement.py` was rejected: it binds pins to
    their records, a different question, and importing it would tie this small gate to its module state; a plain
    exact search over the same Git listing is enough here. An OSV/advisory feed lookup was rejected for CI (network,
    non-reproducible results) and stays a scanner concern (Trivy, dependency review).
  - *Tests:* `tests/test_quarantine.py` (29 cases, in `make validate`): per ecosystem matching fixtures that fail
    (lock URL and hash, image digest and tag with Docker Hub spellings, PyPI in requirements with extras and
    markers, constraints, `pylock.toml` and an inline `pip install`, a `--hash` digest, npm by path, scope and alias,
    actions with a sub-path) and near misses that pass (other version, version or tag prefix, repository suffix,
    other registry, URL prefix, prose in `docs/` and `README.md`); schema failures; npm lockfile v1; the real
    repository passes; and the criterion-8 negative test, which quarantines a real pin of each ecosystem and shows
    the gate fails.
  - *Does not prove:* the gate does not discover compromises: it only enforces entries a person adds after an
    advisory, so its value depends on that being done promptly. Transitive dependencies are covered only as far as
    the scanned lock files list them: image contents, packages inside base images and upstream manifests, apt
    packages, the 29 tag-only images inside locked upstream artifacts (D9) and npm dependencies of other tools are
    not listed anywhere it reads. A tag split across YAML keys (`repository:` and `tag:`) matches only through its
    digest, so image entries should carry the digest. Rollback reproducibility is still bounded by the unpinned
    inputs (runner image, Node minor) and by images that no repository file enumerates; quarantine plus revert gives
    a reviewed, testable path, not a bit-identical rebuild.
  - *Matching follow-up (#666, 2026-12-14):* "exact" now means exact after normalising the spellings listed here;
    any other spelling can still evade a name/version entry, which is why the runbook recommends digests. Actions:
    an entry `owner/repo[/path]` also matches every path below it (composite sub-actions `owner/repo/sub@sha`,
    reusable workflows `owner/repo/.github/workflows/x.yml@sha`), owner/repo compared case-insensitively as GitHub
    does, `.`, empty and `..` path segments normalised; `uses:` is read in block style, in a flow mapping
    (`- { uses: ... }`) and under a quoted key (`"uses":`); an entry already covered by another with the same SHA
    prints a warning. PyPI: every `==`/`===` clause of a requirement's specifier list counts (`x>=1.0,==1.2.3`,
    `x (==1.2.3)`, `x[a, b]==1.2.3` inline, `\`-continued requirement lines joined exactly as pip's `join_lines` does: a comment line ends the logical
    line and continued lines join with no separator, so `x=\` + `=1.2.3` is `x==1.2.3`; inline pins in shell
    scripts and Dockerfiles are read with backslash-newlines removed as a shell does), and versions
    compare by PEP 440 normal form (`pep440_key`, a minimal implementation of `packaging.version.Version`
    equality, since `packaging` is not in `requirements-ci.txt`): `1.0` == `1.0.0.0` == `v1.0`, `1.0RC1` ==
    `1.0rc1`, `1.0-1`/`1.0-post1` == `1.0.post1`, `1.0.dev` == `1.0.dev0`. Local labels follow PEP 440: the pin
    `==1.0` admits the candidate `1.0+cpu`, so an entry `1.0+cpu` matches it; an entry `1.0` also matches a
    `==1.0+cpu` pin, a deliberate conservative over-match; two local labels must be equal. A `==1.0.*` prefix pin
    matches every entry version it admits; legacy non-PEP 440 strings stay exact (case-insensitive). Upstream URLs
    compare by RFC 3986 normal form (`canon_url`): scheme and host case, http/https, default ports, userinfo,
    fragment, trailing slash, percent-encoded unreserved characters and escape hex case; an entry without a query
    also matches the URL with any query (over-match), an entry with one only that query. Images: a `name:tag` entry
    also matches after `docker://` (a workflow `uses: docker://img:tag`) and behind a mirror prefix that names the
    source registry as a path segment (`mirror.example/docker.io/library/nginx:1.2`,
    `registry.local:5000/cache/quay.io/org/tool:v2`); a bare repository suffix is not matched, because then
    `quay.io/someone/nginx` would match Docker Hub `nginx`. Scanning: files up to 16 MiB are scanned as text even
    when they contain NUL bytes (one NUL can no longer hide a pin); above it a file with a NUL byte is skipped as
    binary, and an oversized text file or recognised manifest (dependency lock, workflow or `action.yml`,
    Dockerfile, `VERSIONS.md`) fails closed. Duplicate detection uses the same normal forms. The self-test also
    re-spells real pins (upper-case action name, `v`-prefixed upper-case PyPI version with an extra `.0`, upper-case
    host plus trailing slash on a lock URL, the `docker.io/library/` form of a Docker Hub image) and requires each
    to fail the gate. *Still not covered* (quarantine by digest): files under `docs/` and prose Markdown; oversized
    binaries; URL dot segments, IDNA host forms, reserved escapes (`%2F`) and redirects to another host
    (`objects.githubusercontent.com`); YAML folded or literal `uses: >-` values; image proxy paths without the source registry
    (`harbor.local/hub-proxy/library/nginx:1.2`) and tags split across YAML keys; PyPI `name @ url` direct
    references (digest only) and range clauses (`>=`, `~=`, `!=`); references built at run time. Tests:
    `tests/test_quarantine.py` (49 cases), with positive and negative fixtures for each item.

- **D-UPS-27, release provenance closure (#103 criterion 5, 2026-12-14):** links the attested release to the exact
  dependency set and attests the checksum manifest. No version, tag or digest changes.
  - *Gap closed:* `release.yml` attested with `subject-checksums: dist/evidence/SHA256SUMS`, so every listed file
    was a subject but `SHA256SUMS` itself was not. The SBOM listed the packages read from the locks, but nothing in it
    named the lock files themselves by hash, and the `VERSIONS.md` image pins were not SBOM components, so the
    provenance chain stopped at "this SBOM" rather than "this dependency set".
  - *SBOM (`scripts/release/generate_sbom.py`):* every dependency lock file is a `file` component
    `lock-file:<path>` with its SHA-256 (`beluga:source: dependency-lock`, `beluga:lock-kind`). The set is not a new
    list: it is the files the D-UPS-26 quarantine gate scans (`check-quarantine.py` `dependency_lock_files`, now
    shared: `configs/upstream-artifacts.sha256`, requirements, constraints, `.in` and pylock files,
    `pylock*.toml`, `package-lock.json`/`npm-shrinkwrap.json`; prose and `docs/` excluded), plus the two image locks
    of `check-pin-enforcement.py`: `scripts/ci/bootstrap-upstream-images.yaml` and `VERSIONS.md`. 21 files at this
    commit. Generation fails closed when the upstream, PyPI or npm class is empty or an image lock is missing. Every
    `VERSIONS.md` image pin is a `container` component `image-pin:<repo:tag@sha256:...>`
    (`beluga:source: VERSIONS.md#image-pins`) with the digest as its SHA-256 hash and the records that pin it
    (`deployed`, `<Dockerfile> FROM`, `<path> IMAGE`), read with the pin gate's own grammar
    (`VERSIONS_PIN`, `load_base_pins`, `load_image_records`): 34 digest pins at this commit. An image-column
    `repo:tag` that no record pins by digest (4 at this commit: the Strimzi, CNPG and Flink operators and
    `ldapium-ui`) is listed with `beluga:image-pinning: tag-only` and no hash; no digest is invented. Rendered chart
    images pinned by digest now also carry the digest as a SHA-256 hash. `validate_bom` requires at least one lock
    binding and one image pin, exactly one well-formed SHA-256 per lock binding, and for every container a hash that
    equals its digest (none for a tag-only reference).
  - *Verify (`scripts/release/evidence_bundle.py verify`):* recomputes both lists from the checkout of the release
    commit (`--repo-root`; `--dependency-root` only for a tree other than the checkout) and fails on any missing,
    extra or differing binding, naming the `bom-ref`. A tampered lock file, an added or removed lock file, a dropped
    or altered SBOM binding, a removed digest, a digest invented for a tag-only image and a substituted
    `VERSIONS.md` digest all fail.
  - *Attestation (`.github/workflows/release.yml`):* `subject-path: dist/evidence/*`, so `SHA256SUMS` and every other
    bundle file are subjects of one attestation. The offline verify before it already requires the directory to hold
    exactly `SHA256SUMS` and the files it lists, and the publish step uploads the same glob, so the attested set is
    the published set. `Verify provenance attestation` loops `gh attestation verify` over that glob (previously a
    list of patterns that left `SHA256SUMS` out). `evidence_bundle.py check_release_workflow` (and the
    `check-workflow` subcommand) holds this shape: one attest step, only `subject-path: dist/evidence/*`, after the
    offline verify, followed by the verify loop and the publish of the same glob. The action stays at the same pinned
    SHA; no new action.
  - *Design and alternatives:* a second attest step for `SHA256SUMS` alone was rejected because one attestation over
    the published glob keeps "attested = published" structural. Lock files are bound as file components rather than
    metadata properties so a standard CycloneDX reader sees the hashes. Image pins come from `VERSIONS.md`, not the
    render, because the pin gates already prove each rendered digest equals its `VERSIONS.md` record (D-UPS-15/16/17).
  - *Tests:* `tests/test_release_evidence.py` `ProvenanceClosureTests` (13 cases, in `make validate`): the real lock
    set equals the quarantine gate's list plus the two image locks with file SHA-256s; real image pins carry their
    digests and tag-only images none; a bundle verifies against a tree with copies of the locks and fails when one is
    tampered, added or removed; altered or dropped SBOM bindings, a removed digest, an invented digest and a
    substituted `VERSIONS.md` digest fail; no digest pin or a missing lock class fails generation; the real
    `release.yml` passes the workflow check and six variants (checksums file only, both inputs, a narrower glob, an
    explicit list without `SHA256SUMS`, a narrowed verify loop, no attestation) and an attest step moved before the
    offline verify fail. Follow-up (review of #659): the check now also proves that only that set is published and
    that nothing skips the checks. It reads the YAML and the run scripts as shell words (shlex; substitutions
    re-read) and fails on an extra `gh release create` positional or unknown flag (`--repo`), a second create, any
    `gh release upload|edit|delete`, writing or release `gh api` call, release or github-script action anywhere in
    the workflow, `if`/`continue-on-error`/other keys on the offline verify, attest, verify or publish step, an extra
    attest `with` key (`push-to-registry`), a verify script other than `set -euo pipefail` and the exact loop
    (`|| true`, `|| :`, `set +e`), any step between the offline verify and the publish other than attest and verify
    or after the publish, a publish-script command naming `dist` besides the publish and `same-run` or a `cd`, and
    `defaults`, a shell start-up hook in `env`, a `GITHUB_ENV`/`GITHUB_PATH` write in the release job or an extra
    job (38 negative cases). Second follow-up (review of #660): the release job also fails on a job-level
    `container:`, a step `shell:` other than `bash` and a local action (`uses: ./...`), because the check reads none
    of them (4 more negative cases; an explicit `shell: bash` passes). Third follow-up (review of #662): job and step
    keys must be lower-case in every job, because GitHub reads them case-insensitively and the check compares them
    exactly (`Container:`, `Uses:`, `If:`); the release job also fails on job-level `services:` and a Docker action
    (`uses: docker://...`); `uses:` values are stripped before every comparison, so `"  ./x"` is still a local
    action (10 more negative cases; a padded attest `uses:` still passes). Residual limits: deliberately obfuscated
    commands are not resolved (a command in a variable combined with a quoted fragment, such as
    `G=gh; $G release "up"load`, `eval`, base64, a script file); local actions and non-bash steps in the gate job are not
    inspected. The run-time `same-run` comparison runs only when the release already exists; it then fails the job if the
    assets differ from this run's bundle, but does not remove them (corrected 2026-12-28, see "Accepted static-gate
    limits" below; this text used to say that an extra asset is still blocked at publish). Strictness is intentional: a new
    release-job `env` key, a step after the publish step or `timeout-minutes` on one of the four guarded steps fails
    the check, and a legitimate change of that kind updates the checker in the same PR.
  - *First real run:* `v0.3.0`, 2026-12-28 (section 3.5).
  - *Does not prove:* the SBOM binds the lock files, not what the locks do not list (image contents, apt packages, the
    29 deployed tag-only images inside locked upstream artifacts, whose inventory file is bound only as a lock). The
    4 tag-only `VERSIONS.md` images stay tag-only (pinning them is an owner decision). Verify needs a Git checkout
    of the release commit: without Git the lock list falls back to a directory walk, which would also find
    untracked files and fail.
- **SBOM: images declared by locked upstream artifacts (#666, refs #103):**
  - *SBOM:* `generate_sbom.py` adds every image reference of `scripts/ci/bootstrap-upstream-images.yaml`, except those of
    entries with `overridden_by` (a reference another entry also declares stays), as a `container` component
    `upstream-image:<ref>`. A reference that already is a container component (rendered chart, else `VERSIONS.md` pin,
    matched by the exact string) is annotated instead of listed again. Both forms carry one `beluga:upstream-declared-by`
    per artifact URL and `beluga:upstream-declaration`: declared by a locked upstream artifact, **not** evidence that it
    is deployed (some references never run, for example the ACME solver or other Kafka versions of the operator's map).
    A tag-only reference is marked `beluga:image-pinning: tag-only` and has no hash (an annotated component keeps its
    own fields: tag-only is visible by the missing hash). The inventory must pass the D-UPS-17 rules against the upstream
    lock; a missing, empty or malformed inventory fails generation.
  - *Verify:* `evidence_bundle.py verify` regenerates the component list from the release checkout with the generator's own
    code and requires equality, one to one and field by field: a missing, extra or altered component or annotation
    fails, whatever `beluga:source` it claims or lacks (this covers the other non-chart components too). One exception:
    which images the charts render is not recomputed, so an added or dropped `image:<ref>` component that is otherwise
    exactly what the generator makes for that reference still passes (unchanged from before). Only the component list is
    covered, not other CycloneDX sections. A duplicate key in the inventory fails.
  - *Does not prove:* the inventory is a hand-reviewed record tied to each artifact's SHA-256; CI does not re-extract it
    from the artifact bytes. A tag-only reference does not fix the image content. No package-level contents of any image
    are listed and nothing here scans for vulnerabilities, so criterion 4 stays Partial. Images an operator or k3s pulls
    that the inventory does not name, and the Vagrant box contents, are not listed. First real use: the
    `v0.3.0` release run of 2026-12-28 (section 3.5).

- **D-UPS-28, explicit CI runner label and Node major (#103 criterion 1, 2026-12-14):** makes the floating CI
  runner label explicit and keeps Node on an explicit major. No component, chart or image changes.
  - *Gap closed:* 27 jobs (21 `runs-on: ubuntu-latest`, 6 matrix `runner: ubuntu-latest` amd64 legs) followed
    whatever OS release GitHub maps `ubuntu-latest` to. Nothing stopped a setup-node step from taking `lts/*`,
    `latest` or a range.
  - *Runner label:* every such job now names `ubuntu-26.04`, which is what `ubuntu-latest` resolved to in the latest
    `main` runs (`gh run view --log` "Runner Image": `Image: ubuntu-26.04`, `Version: 20261129.15.1`, Operating
    System Ubuntu 26.04.1 LTS, in `ci.yml` run 49218271331 and `manager-ci.yml` run 49206239636), so the OS release
    does not change. The ARM legs stay on `ubuntu-24.04-arm` and `operations-agent-security.yml` stays on
    `ubuntu-24.04`.
  - *Node (held to major 22, not exact):* the four `actions/setup-node` steps (`ci.yml` validate, `manager-ci.yml`
    audit and test, `release.yml` gate) keep `node-version: '22'`. Those runs found 22.23.5 in the toolcache, but
    the hosted toolcache keeps only the newest 22.* patch (22.24.0 reached `actions/node-versions` on 2026-12-09),
    so an exact pin would miss the cache after the next image rotation. setup-node would then download from
    `github.com`, which redirects to `release-assets.githubusercontent.com`, with `nodejs.org` as fallback; neither
    is on those four jobs' block-mode allow-lists, so the jobs would break about monthly unless
    `release-assets.githubusercontent.com:443` is allowed for them. That is a permission expansion and was not
    done: owner decision D10 in section 5. The Node patch therefore still floated within major 22. **Superseded
    by the D10 implementation (2026-12-14, below):** the four steps now pin `22.23.5` exactly.
  - *Gate (`check-harden-runner-policy.py`, G25, in `make validate`):* the per-job workflow walk now also fails a
    `runs-on` label `latest` or containing `-latest` anywhere (`ubuntu-latest`, `macos-latest-xlarge`; string,
    list or `labels:` of a mapping); a `${{ matrix.<path> }}` expression is resolved against the job's literal
    `strategy.matrix` (axis values and `include` entries) and every value must pass, while any other expression, a
    matrix taken from an expression or a path that resolves to nothing fails; a job without `runs-on` fails. Every
    `actions/setup-node` step (matched case-insensitively) needs an explicit major `N` or exact `N.N.N`
    `node-version`; `lts/*`, `latest`, `node`, `current`, `*`, `N.x`, `N.N`, ranges, a leading `v`, expressions
    and a missing version fail; `node-version-file` passes only for a repository file holding `N` or `N.N.N`
    (`package.json` fails), both inputs together fail and `check-latest: true` fails. The rules apply to every job,
    independent of the Harden-Runner baseline. Run against the `main` tree before this change it reports 27 errors
    (the runner labels). Follow-up (review of #661): the label rule fails closed. Any label containing `latest`
    fails (`latest-foo` too), and a label in a GitHub-hosted family (`ubuntu*`, `macos*`, `windows*`,
    case-insensitive) must be versioned (`ubuntu-NN.NN[-arm]`, `macos-NN[-...]`, `windows-NN[NN][-...]`), so
    `ubuntu-slim`, `ubuntu` and `macos-large` fail. A literal `runs-on` list that contains `self-hosted` skips the
    family rule (`[self-hosted, windows]`), and other custom labels are left alone. Third follow-up (review of #662):
    the skip also covers matrix-resolved labels in such a list (`[self-hosted, "${{ matrix.os }}"]`), which were
    still put through the family rule; the `latest` rule still applies to them (1 more test, 44 total).
  - *Tests:* `tests/test_harden_runner_policy.py` (17 new cases, 41 total, in `make validate`): floating labels as
    string, list and mapping (including `macos-latest-xlarge` and mixed case); explicit labels; a matrix leg and an
    `include` entry with `ubuntu-latest`; unresolvable expressions (`inputs`, missing matrix, `fromJSON` matrix,
    missing path); a missing `runs-on`; a baselined job still checked; majors and exact versions pass; 18 floating
    Node values; a missing version; `check-latest`; a case-variant `uses:`; both inputs; `node-version-file`
    contents and a path outside the repository.
  - *Does not prove:* the label pins the OS release, not the image: GitHub still rebuilds `ubuntu-26.04` about
    weekly (tools, toolcache, Buildx), so runs are not bit-identical; the Node patch changed with the image until
    the D10 implementation below. Evidence is static and local; the CI runs of the change itself are the first live
    proof that the pinned label resolves.

- **D10, exact Node pin in the four block-mode Node jobs (#664, #103 criterion 1, 2026-12-14):** owner decision D10
  (section 5) was approved on 2026-12-14: "allow the release-assets host for the Node jobs and pin exactly".
  - *Pin:* `ci.yml` validate, `manager-ci.yml` audit and test, and `release.yml` gate set `node-version: '22.23.5'`
    (was `'22'`). Selection: the newest 22.* release of `actions/node-versions` at least 14 days old (the repository's
    cooling convention). `22.24.0` was published there on 2026-12-09 (5 days old, rejected); `22.23.5` was published
    on 2026-11-12 (release `22.23.5-43134205651`, 32 days old). Its `versions-manifest.json` entry is `stable: true`
    and lists `linux` `x64` `node-22.23.5-linux-x64.tar.gz` (release asset digest
    `sha256:e3c4eb906eda92d4082838d873ed628eb2ed937243570b618e0ad7d8681c4e55`). `manager/package.json` `engines`
    (`^22.22.2 || ^24.15.0 || >=26.0.0`) accepts it. The Node patch no longer floats with the runner image; a bump is
    a deliberate change that follows the same rules.
  - *Egress (owner-approved widening):* `release-assets.githubusercontent.com:443` was added to the `allowed-endpoints`
    of exactly those four jobs (it was already allowed in `ci.yml` dbt and `release.yml` release). On a toolcache
    miss setup-node v7.1.0 (`official_builds.ts` at the pinned SHA) reads the manifest through `api.github.com`
    (already allowed) and downloads `github.com/actions/node-versions/releases/download/22.23.5-43134205651/...`,
    which answers `302` to `release-assets.githubusercontent.com` (checked with `curl -sI` on 2026-12-14). `nodejs.org`
    is **not** added: setup-node calls `downloadDirectlyFromNode()` only when the version is not in the manifest or
    the manifest lookup or download throws, which cannot happen for a manifest entry that downloads successfully. If
    that fallback ever runs, it is blocked and the job fails visibly. In `manager-ci.yml` test the host is now also
    reachable for the CycloneDX step's optional `libxmljs2` `prebuild-install`; that step still sets
    `npm_config_ignore_scripts=true`, and its `node-gyp` fallback still needs the blocked `nodejs.org` (section 3.5).
  - *Gate (G25):* `check-harden-runner-policy.py` requires an exact `N.N.N` in the four jobs (`EXACT_NODE_JOBS`; a
    major fails there, a listed job that is missing from its workflow or has no setup-node step fails; the workflow
    is matched by file stem, so a `.yaml` rename is still checked, and a missing workflow file or a job moved to
    another file fails closed, follow-up to the #672 review) and fails any
    job in `egress-policy: block` whose setup-node pins an exact version (directly or through `node-version-file`)
    without `release-assets.githubusercontent.com:443`, so a future exact pin cannot silently break on a toolcache
    miss. Other jobs may still use a major; an `audit` job does not need the host.
  - *Tests:* `tests/test_harden_runner_policy.py` (9 new cases, 53 total, in `make validate`): exact pin without the
    host fails, with it passes, a major needs no host, an exact pin in a baselined audit job passes, an exact
    `node-version-file` without the host fails; each D10 job fails with a major, passes exact with the host and fails
    exact without it; a D10 job without setup-node and a renamed D10 job fail; another job may keep a major; the
    repository's four jobs are exact and allow the host.
  - *Does not prove:* evidence is static and local plus the PR's own CI runs; whether a run took the cache or the
    download path is visible only in its setup-node log ("Found in cache" vs "Acquiring 22.23.5"). The runner image
    content behind the label still updates. A newer Node 22 patch with a security fix is not picked up until someone
    bumps the pin.
  - *Bump to `26.14.0` (#757, v0.3.0 version refresh, 2026-12-21):* the four steps moved from `'22.23.5'` to
    `'26.14.0'`, the same Node major as the Manager Dockerfile bases (`node:26.15.0-alpine`, D-UPS-16 records in
    `VERSIONS.md`). Selection by the same rule: `26.15.0` was published to `actions/node-versions` on 2026-12-09 (12
    days old, eligible 2026-12-23) and `26.15.1` on 2026-12-18, both rejected; `26.14.0` was published on 2026-12-01
    (release `26.14.0-46561881984`, 20 days old). Its `versions-manifest.json` entry is `stable: true` and lists `linux`
    `x64` `node-26.14.0-linux-x64.tar.gz` (release asset digest
    `sha256:604b265a41c787cb35d7cd28c1f172bf38cc4409c369917a48393f7d449fee5d`, recomputed with `shasum -a 256` on the
    downloaded tarball; the download URL answers `302` to `release-assets.githubusercontent.com`, checked 2026-12-21).
    `manager/package.json` `engines` (`^22.22.2 || ^24.15.0 || >=26.0.0`) accepts it unchanged. The allow-lists and
    G25 are unchanged; `tests/test_harden_runner_policy.py` reads the new pin from `release.yml`. CI then runs Node
    26.14.0 while the images build on 26.15.0: the CI pin follows the 14-day rule on `actions/node-versions`, the image
    tag is a security-fix exception recorded in section 3.4. The next CI pin bump aligns them.
  - *Bump to `26.15.1` (#757, 2026-12-23):* the four steps moved from `'26.14.0'` to `'26.15.1'`, the same release as the
    Manager Dockerfile bases. This is **not** the 14-day rule: `actions/node-versions` published `26.15.1` on 2026-12-18
    (release `26.15.1-50210310702`, 5 days old); it is a security-fix exception recorded in section 3.4. The manifest
    entry is `stable: true` and lists `linux` `x64` `node-26.15.1-linux-x64.tar.gz` (release asset digest
    `sha256:79366ecefb2fcb19866c9ce13e0af0a8d8ed5f8865898f804f624eeeadc50eb1`, recomputed with `shasum -a 256` on the
    downloaded tarball; the download URL answers `302` to `release-assets.githubusercontent.com`, checked 2026-12-23).
    `engines`, the allow-lists and G25 are unchanged.

**Accepted static-gate limits (#666, owner decision 2026-12-28).** These two groups are known and accepted. No more
static scanning is planned for them.

1. *Release workflow check (D-UPS-27, `check_release_workflow` in `scripts/release/evidence_bundle.py`).* It does not
   resolve deliberately obfuscated commands (`G=gh; $G release "up"load ...`, `eval` of decoded text, a script file), and
   it does not inspect local actions or non-bash steps in the `gate` job. Tried on 2026-12-28: such an upload added after
   the publish command, and such a `gh release create` in an earlier release-job step, both pass the check. The simple
   forms `gh release "up"load` and `G=gh; $G release upload` are caught. What remains:
   - Independent review covers a change that goes through `main`. It does not cover a tag pushed on an unmerged commit:
     the workflow runs from the tagged commit, so that commit can also drop the "tagged commit is on main" step. The
     repository has no tag ruleset (checked 2026-12-28; one account has write access). A tag ruleset is an owner item.
   - The `gate` job has a read-only `contents` token, so it cannot publish with it.
   - `same_run` compares assets only when the release already exists. If they differ, it fails the job but leaves the
     release published. It does not see an upload after the publish command unless the job is run again, and an earlier
     step of the same job could replace the comparison script itself.
   - Someone who checks a download with `gh attestation verify` can see a file that was only uploaded, because it has no
     provenance attestation. This does not help against a command that also attests its file: the release job holds the
     token for that.
2. *Command and Helm image scanners (D-UPS-21 to D-UPS-25).* They do not see an image reference in a command that is built
   at run time (each entry above lists the forms). The rendered-manifest checks cover only the renders the repository
   declares (the Argo CD Applications and the asset-inventory profiles). A value built at run time in a bootstrap
   `helm` command, for example `--set "${KV}"`, can still change the image of a chart installed that way, such as Cilium,
   MetalLB or the Flink operator. The review of the change is the control; nothing in the cluster rejects an image that is
   not pinned.

Decide again if a change cannot get an independent review, if the release workflow gets a new job or starts to run
scripts it does not run today, or if one of these forms is found in the repository. **Not accepted, still open:** the
packages inside images and the apt packages are missing from the SBOM (to be decided with the CVE gate, #31 and #100).

**Still not verified by repository code** (after D-UPS-8, D-UPS-9, D-UPS-10, D-UPS-13, D-UPS-15, D-UPS-16, D-UPS-17, D-UPS-18, D-UPS-19, D-UPS-20, D-UPS-21, D-UPS-22, D-UPS-23, D-UPS-24, D-UPS-25, D-UPS-26, D-UPS-27, D-UPS-28 and D10): whether a pinned version is compromised (the D-UPS-26 quarantine gate enforces only the entries people add) and dependencies no scanned lock lists, the bytes behind declared chart image, Dockerfile base and bootstrap image digests (the repository gates bind each deployed digest, each Dockerfile base digest and each bootstrap image digest to its `VERSIONS.md` record but do not fetch image bytes), the deployed tag-only images inside the SHA-256-locked upstream manifests, charts and k3s binary (`make validate` prints the current count; inventoried, not pinned: owner decision D9),
and apt packages (signed by the OS package
manager, not by this repository). The Vagrant box is pinned and checked against the lock by the `scripts/up.sh` preflight (D-UPS-13); Vagrant itself verifies the catalog checksum.

**Next steps (not in this increment):**
1. **D-CI-EGRESS-1 (CI egress):** every job, including the two tag-only `release.yml` jobs, now runs
   `step-security/harden-runner` as its first step with `egress-policy: block` and a `host:port` allow-list, enforced by
   `scripts/ci/check-harden-runner-policy.py` (G25 in [security-gates.md](security-gates.md)); the exception baseline is
   empty. The non-release lists were derived statically from each job's steps, scripts and Dockerfiles, because per-job
   StepSecurity insights were not available; the PR's own CI runs are their first live test. The `release.yml` lists come
   from the audit logs of the v0.1.0 and v0.2.0 release runs (section 3.5) and held in block mode on `v0.3.0` (2026-12-28).
2. **D-UPS-11 complete:** add the upstream SHA-256 lock, four Dockerfile-pinned Flink jars, runtime Python locks and hashed CI requirements to the release SBOM. `release.yml` used `subject-checksums` to attest the files listed in `SHA256SUMS`, including `sbom.cdx.json`; `SHA256SUMS` itself was not attested until D-UPS-27 (`subject-path: dist/evidence/*`). Image contents and installer-downloaded artifacts are still not enumerated.
3. **D-UPS-12 complete (#103):** the release SBOM also enumerates the Beluga Manager npm production dependencies from `manager/package-lock.json` (73 at this commit; the same selection as `THIRD-PARTY-LICENSES`: not `dev`, not `link`, not `@beluga-manager/*`) with `pkg:npm` purls, the lock's SHA-512 integrity as hex, the `registry.npmjs.org` tarball URL and `beluga:scope=manager-runtime`, and the dbt CI lock `requirements-dbt-ci.txt` (`beluga:scope=ci`). Purls lowercase the npm name; optional and `devOptional` packages get `scope: optional`. Generation fails closed on a missing or non-SHA-512 integrity, a non-canonical SRI base64 encoding, a missing version, an invalid package name, or a tarball not resolved from `https://registry.npmjs.org/`. npm dev dependencies and `requirements-research.txt` are not release inputs and stay out. The `cyclonedx-npm` SBOM that `manager-ci.yml` generates is a CI artifact, not part of the release evidence bundle.
4. **D-UPS-13 complete (#103):** the Vagrant box is pinned to an exact version with per-provider `.box` SHA-256 in the lock, a catalog preflight in `scripts/up.sh`, a static gate and a release SBOM component (see the D-UPS-13 bullet above).
5. **D-UPS-14 complete (#103):** the Flink image's verified-download `RUN` is held to a fail-closed shape on every PR, and
   an offline test substitutes the jars (see the D-UPS-14 bullet above).
6. **D-UPS-15 complete (#103):** every image digest the Applications reachable from the bootstrap's root entries deploy,
   under each Application's own `valueFiles`, must equal its `VERSIONS.md` pin; a substitution test covers chart values, templates, DAGs, values
   overlays (`values-kakao.yaml`, `gitops/values/*`) and `VERSIONS.md`. Bootstrap-installed images are covered by
   D-UPS-17; Dockerfile bases are covered by D-UPS-16.
7. **D-UPS-16 complete (#103):** every external base of the 5 Dockerfiles (7 references) must equal its per-Dockerfile
   record in `VERSIONS.md`, and Application forms the digest lock does not render (`spec.sourceHydrator`, remote
   charts, sources without `path`, plugin options, `ApplicationSet`) fail closed (see the D-UPS-16 bullet above).
8. **D-UPS-17 complete (#103):** the 4 image references in the bootstrap text (the `busybox:1.36` probe and the fsync
   harness pinned without a version change; the Barman plugin and sidecar digests moved into lock records) must equal
   their per-file `VERSIONS.md` records, and every SHA-256-locked upstream artifact has a reviewed image inventory tied
   to its SHA-256 (see the D-UPS-17 bullet above). Pinning the deployed tag-only images inside those artifacts is D9.
9. **D-UPS-18 complete (#103):** a repository build invocation can pass an `ARG` that a `FROM` expands only as its locked
   default (build contexts, `BUILDKIT_SYNTAX`, `--build-arg-file`, stdin and Compose-inline Dockerfiles and bake fail
   closed), every file that parses as a Dockerfile is base-locked whatever its name, inline Dockerfile lines fail
   closed, every recognised build must read a Dockerfile the base lock scans, `ONBUILD` in a repository
   Dockerfile fails, and `tests/` is scanned like the bootstrap: the four tag-only curl probes are pinned to the digest of
   the same tag and all 14 test files with an image are recorded per file (see the D-UPS-18 bullet above). `ONBUILD`
   triggers inside the locked base images are still not inspected.
10. **D-UPS-19 complete (#103):** the content-based lock honours a `# escape=` directive, detects non-UTF-8 and
   oversized files (fail closed when the first instruction is past the cap), and scans every path Git does not ignore,
   so a committed file under `node_modules`, `.terraform` or `.claude` is locked; known heuristic false positives are
   disclosed (see the D-UPS-19 bullet above).
11. **D-UPS-20 complete (#103):** `kubectl patch` bodies, Python under `scripts/` and `csp/` and local Kustomize
   resources are under the bootstrap image lock, image variables cannot be overridden from the environment (the fsync
   harness no longer reads `FSYNC_TEST_IMAGE`), JSON 6902 `copy`/`move` fail closed, and the base lock fails closed on
   submodules, third-party `# syntax=` frontends and overlong lines (see the D-UPS-20 bullet above).
12. **D-UPS-21 complete (#103):** Python command lists built step by step, container dicts reached through a variable,
   `**` or a `containers` append, and `xargs`-run `kubectl patch` are under the bootstrap image lock (see the D-UPS-21
   bullet above).
13. **D-UPS-22 complete (#103):** calls of Python command wrappers (`live_checks.kubectl(*args)` and the like, in the
   same file and through imports) are scanned as command lines (see the D-UPS-22 bullet above).
14. **D-UPS-23 complete (#103):** starred list/tuple literals are inlined, a pass-through to a call named after a
   command is scanned as that command, and a vararg copy or slice counts as the vararg (see the D-UPS-23 bullet
   above).
15. **D-UPS-24 complete (#103):** starred `list()`/`tuple()` calls and identity comprehensions over literals are
   inlined, and `[*p]`/`(*p,)` count as the parameter inside a wrapper (see the D-UPS-24 bullet above).
16. **D-UPS-25 (#103):** helm value overrides (`--set*`, `-f/--values`, `--post-renderer`, reuse flags) in the
   scanned shell, Makefile and Python text may set an image only to a recorded `repo:tag@sha256`; two variable values
   paths are reviewed exceptions whose candidate files are scanned (see the D-UPS-25 bullet above).
17. **D-UPS-26 (#103):** a reviewed quarantine list (`policies/quarantine.yaml`, empty) whose entries fail
   `make validate` while any upstream artifact, image, PyPI, npm or action pin still matches exactly, with a built-in
   self-test on real pins and the "Compromised dependency" runbook in `RELEASING.md` (see the D-UPS-26 bullet above).
18. **D-UPS-27 (#103):** the release SBOM binds every dependency lock file by SHA-256 and lists every `VERSIONS.md`
   image pin with its digest (tag-only ones marked, no hash), verify recomputes both from the checkout, and the
   attestation covers `SHA256SUMS` with every other asset (see the D-UPS-27 bullet above).
19. **D-UPS-28 (#103):** every CI job names an explicit runner label (`ubuntu-26.04` instead of `ubuntu-latest`) and
   every `actions/setup-node` step an explicit Node version; the Harden-Runner policy gate rejects any label
   containing `latest`, unversioned GitHub-hosted `ubuntu*`/`macos*`/`windows*` labels (such as `ubuntu-slim`) and
   Node values other than `N` or `N.N.N`. Since D10 (approved 2026-12-14) the four block-mode Node jobs pin
   `N.N.N` exactly (`26.15.1` since 2026-12-23) and allow `release-assets.githubusercontent.com:443` (see the D10 bullet above).
20. k3s: owner decision on an exact version (`INSTALL_K3S_VERSION`) with the binary hash in the lock,
   which would remove the last exception.

### D-UPS-8: hashed pod-start Python locks (2026-12-03)

The four chart pod-start installs use exact, hash-verified requirement files under
`gitops/charts/beluga-data/files/pylock/`, served from namespace-local `runtime-pylocks`
ConfigMaps mounted read-only at `/pylock`; each pod template hashes its lock so a lock change triggers a rollout. Airflow uses Python 3.14 and the official
Airflow 3.4.0 `constraints-3.14.txt`; Superset 6.1.0 uses Python 3.10; both generator
images use Python 3.14 (#757). `uv pip compile --generate-hashes --universal` records hashes
for all published artifacts, including platform-specific wheels. The generated files
include transitive dependencies. Superset and shop use `--no-deps` because their complete
closures are explicitly present in the lock, except `orjson`, which Superset's lock leaves out on purpose (D-DBT-20); Superset retains removal of SQLAlchemy,
greenlet and typing_extensions after installation. Regenerate with
`scripts/ci/regenerate-runtime-pylocks.sh` (requires uv 0.9.11 and network access); its
14-day `--exclude-newer` cutoff implements dependency cooling (for a security fix inside that window, add `--exclude-newer-package <package>=<date>` to the affected command for that run, so only that package passes the cutoff; D4). The Airflow constraints
file is committed alongside the source requirements for repeatability. Additional Airflow constraints pin the image's preinstalled Airflow 3.4.0 core and task SDK 1.4.0 so resolution cannot upgrade them.

`make validate` runs `scripts/ci/check-runtime-pylocks.py`. It recursively inspects every rendered pod spec, including operator CRDs, covering command/args, lifecycle hooks, exec probes and ephemeral containers, and validates each value profile separately so no profile borrows another profile's ConfigMap. Installer words are allowed only in explicitly listed containers, where the canonical install line must appear exactly once as its own shell command (preceded by start, whitespace or `;&|(`, followed by end, `;`, `&&`, `||`, `|` or `)`; a redirection is not a boundary because later words still reach the installer) and no other installer word may remain in the raw, continuation-joined or quote-stripped forms. It verifies the read-only lock mount (no `subPath`/`subPathExpr`, no shadowing mount after path normalization), ConfigMap keys and byte-for-byte lock contents, and rejects requirement options other than SHA-256 hashes (short `-X` options included). This prevents accidental or unreviewed drift to unpinned installs in rendered manifests. It is not a sandbox against deliberately obfuscated commands, such as runtime-decoded scripts; the independent review gate remains responsible for that threat. Native linux/arm64 dry-run installs succeeded against all four exact chart images; live pod rollout and runtime application behavior are not verified.

## 1. Current state (verified)

"Verified" below means: repository code compares the fetched bytes with a SHA-256 **recorded in this repository** and fails the
step on mismatch. It says nothing about whether the recorded hash itself was reviewed against an upstream signature.

### 1.1 What is fetched, and whether it is verified

| # | Phase | Artifact | Fetched by | Version selector | Verified by repo code? | Evidence |
|---|---|---|---|---|---|---|
| 1 | host-install | Vagrant box `dasomel/ubuntu-26.04-xfs` **Superseded 2026-12-08 (D-UPS-13, section 0).** | `vagrant up` (catalog `BOX_URL`) | exact `BOX_VERSION` 0.3.7 from `configs/cluster.env` | **Yes** when started by `scripts/up.sh` (catalog checked against the locked `.box` SHA-256, then Vagrant checks the download against the catalog checksum). A pinned box already installed for the provider and the host's architecture skips this check; it was verified only against the catalog checksum when it was added | [`configs/cluster.env`](../configs/cluster.env), [`Vagrantfile`](../Vagrantfile), [`vagrant-box-pin.py`](../scripts/cluster/vagrant-box-pin.py) |
| 2 | host-install | apt package `dnsmasq` | `apt-get install` | distribution default | Not by repo code (relies on the OS package manager; not examined) | [`10-dnsmasq.sh:47-48`](../scripts/cluster/10-dnsmasq.sh#L47-L48) |
| 3 | host-install | k3s installer script, then the k3s binary it downloads **Superseded 2026-12-01, see section 0.** | `curl -sfL https://get.k3s.io \| sh -` (server and agent) | release **channel** `v${K8S_VERSION}` (`1.36`), a moving minor line | **No** (allow-listed) | [`02-k8s-init.sh:32`](../scripts/cluster/02-k8s-init.sh#L32), [`:61`](../scripts/cluster/02-k8s-init.sh#L61), [`check-upstream-artifacts.py:29-30`](../scripts/ci/check-upstream-artifacts.py#L29-L30) |
| 4 | host-install | Helm installer script (`get-helm-3`, Helm `main` branch), only if `helm` is absent **Superseded 2026-12-01, see section 0.** | `curl -sfL ... \| bash` | branch `main` (mutable) | **No** (allow-listed) | [`03-cni-metallb.sh:15-17`](../scripts/cluster/03-cni-metallb.sh#L15-L17), [`check-upstream-artifacts.py:31-32`](../scripts/ci/check-upstream-artifacts.py#L31-L32) |
| 5 | host-install | Helm chart `cilium/cilium` | exact `.tgz` URL via `fetch_verified`, then local archive install | exact chart version 1.20.5 | **Yes**, fail-closed (archive SHA-256 in lock; index digest agrees) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`03-cni-metallb.sh`](../scripts/cluster/03-cni-metallb.sh) |
| 6 | host-install | Helm chart `metallb/metallb` | exact `.tgz` URL via `fetch_verified`, then local archive install | exact chart version 0.16.2 | **Yes**, fail-closed (archive SHA-256 in lock; index digest agrees) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`03-cni-metallb.sh`](../scripts/cluster/03-cni-metallb.sh) |
| 7-17 | deploy-bootstrap | 16 upstream manifests: Argo CD `install.yaml` v3.6.4, cert-manager v1.21.3, CloudNativePG v1.30.2, Strimzi 1.1.0, 12 APISIX Ingress Controller CRDs 2.2.0 (#757) | `fetch_verified` (curl, `--proto =https`, SHA-256 against the lock, temp file then `mv`) | exact tag in the URL (branch-like URL segments rejected by the lock loader) | **Yes**, fail-closed | [`configs/upstream-artifacts.sha256:3-13`](../configs/upstream-artifacts.sha256#L3-L13), [`verified-fetch.sh:17-42`](../scripts/common/verified-fetch.sh#L17-L42), [`01-argocd-bootstrap.sh:23`](../scripts/gitops/01-argocd-bootstrap.sh#L23), [`:299`](../scripts/gitops/01-argocd-bootstrap.sh#L299), [`:306`](../scripts/gitops/01-argocd-bootstrap.sh#L306), [`:313`](../scripts/gitops/01-argocd-bootstrap.sh#L313), [`:334`](../scripts/gitops/01-argocd-bootstrap.sh#L334) |
| 18 | deploy-bootstrap | Helm chart `flink-kubernetes-operator` 1.16.1 from `archive.apache.org` | exact `.tgz` URL via `fetch_verified`, then local archive install | exact chart version 1.16.1 | **Yes**, fail-closed (archive SHA-256 in lock; Apache `.sha512` and `.asc` also published) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh) |
| 19 | gitops-sync | This repository itself, synced by Argo CD | Argo CD Applications | `targetRevision: HEAD` (self-reference; excluded on purpose from the exact-version rule of the pin gate, and since D-UPS-15 required to be `HEAD` on every path source in this repository so the deployed tree is the one the digest lock renders) | n/a (own repo) | [`gitops/apps/beluga-data.yaml:9-10`](../gitops/apps/beluga-data.yaml#L9-L10), [`check-pin-enforcement.py:5-6`](../scripts/ci/check-pin-enforcement.py#L5-L6) |
| 20-38 | image-registry | **19 distinct container images** declared by the two charts (18 formerly tag-only repositories are now digest-pinned; the other image repositories already had digests) | kubelet pull | tag + OCI index digest | all 18 index digests resolved twice over HTTPS on 2026-12-03; etcd index digest `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39` confirmed | [`platform-asset-inventory.md:104`](platform-asset-inventory.md#L104), [`image-digest-baseline.yaml`](../scripts/ci/image-digest-baseline.yaml), [`check-pin-enforcement.py:40`](../scripts/ci/check-pin-enforcement.py#L40) |
| 39-42 | pod-runtime | 4 Flink jars from `repo1.maven.org` (Kafka SQL connector 3.4.0-1.20, iceberg-flink-runtime 1.7.1, iceberg-aws-bundle 1.7.1, flink-shaded-hadoop-2-uber 2.8.3-10.0); downloaded at **two** sites **Superseded: baked into `images/flink/Dockerfile` at image build (D-UPS-14, section 0).** | `curl` + `sha256sum -c` in an initContainer and in the SQL-submit job; script runs under `set -e` / `set -eu` | exact versions in the URL | **Yes**, fail-closed (hash recorded in the chart) | [`05-flink-operator.yaml:45-56`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L45-L56), [`14-flink-jobs.yaml:84`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L84), [`:98-108`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L98-L108) |
| 43 | pod-runtime | Airflow PyPI requirements and complete transitive closure | `pip install --no-index --require-hashes -r /pylock/airflow.txt` | exact versions + universal SHA-256 lock; offline, every pin already in the pinned image | **Yes**, static contract plus native linux/arm64 dry-run; `--network none` install in the pinned image, run in CI by `make airflow-lock-offline` (D-NP-ORCH-2) | D-UPS-8; `files/pylock/airflow.txt` |
| 44 | pod-runtime | Superset authlib, Trino, PostgreSQL driver and transitive closure, minus `orjson` (D-DBT-20) | `uv pip install --require-hashes --no-deps --requirement /pylock/superset.txt` | exact versions + universal SHA-256 lock | **Yes**, static contract plus native linux/arm64 dry-run | D-UPS-8; `files/pylock/superset.txt` |
| 45 | pod-runtime | Clickstream `kafka-python-ng` and shop `psycopg2-binary` requirements | `pip install --require-hashes` from `/pylock/clickstream.txt` and `/pylock/shop.txt` | exact versions + universal SHA-256 locks | **Yes**, static contract plus native linux/arm64 dry-run | D-UPS-8; `files/pylock/{clickstream,shop}.txt` |
| 46 | demo-build | `python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159` base image and `kafka-python-ng==2.2.2` (not deployed by the charts) **Superseded 2026-12-01, see section 0.** | `docker build` | tag / exact version, no hash | **No** | [`demo/clickstream-gen/Dockerfile:2,6`](../demo/clickstream-gen/Dockerfile#L2), [`requirements.txt`](../demo/clickstream-gen/requirements.txt) |

Rows 19 (this repository itself, synced by Argo CD) and 46 (a demo Dockerfile that the charts do not deploy) are listed for completeness and are not counted as fetched or deployed upstream artifacts. Row numbers 20-38 and 39-42 are artifact counts (19 images, 4 jars), not table rows. Totals from this table: **22 distinct
artifacts verified by repo code** (11 manifests + 4 jars + 3 Helm charts + 4 D-UPS-8 runtime Python locks); **not verified by repo code**: 2 install scripts (k3s, Helm) and what
they download, the bytes behind the 19 digest-pinned chart images and the apt package. (The Vagrant box is pinned and verified since D-UPS-13; these totals predate it.)

Images and downloads **brought in by the upstream manifests and charts above are not enumerated by any repository file**
([`external-dependencies.md`](external-dependencies.md), "Known limits"). One read-only observation of the running cluster on
2026-10-07 shows the size of that gap: 39 distinct image references in pod specs, of which 3 carry `@sha256` (all Cilium, from the
chart's own defaults) and 36 are tag-only; one pod spec image is `ghcr.io/apache/flink-kubernetes-operator:79d730b` (a commit-style
tag chosen by the upstream chart) while `VERSIONS.md` records `apache/flink-kubernetes-operator:1.15.0` (the cause was not
investigated). `public.ecr.aws/docker/library/redis:8.2.3-alpine` (Argo CD) appears live and nowhere in the charts. This is one
observation, not a stable fact.

### 1.2 CI and release build-time inputs

| Input | State | Evidence |
|---|---|---|
| GitHub Actions | All 37 `uses:` lines (8 distinct actions) pinned to 40-hex SHAs; checked by a grep gate (G16) | [`supply-chain.yml:100-112`](../.github/workflows/supply-chain.yml#L100-L112) |
| Python (CI) | `pyyaml==6.0.4` with three `--hash` values; `pip install --require-hashes` in `ci.yml` and twice in `release.yml`; a static checker rejects regressions (its own run prints `Dependency integrity OK: 1 pinned requirements; 7 protected installs`). The dbt CI lock [`requirements-dbt-ci.txt`](../requirements-dbt-ci.txt) is hashed and installed with `--require-hashes` in `ci.yml`; both CI locks are in the release SBOM with `beluga:scope=ci` (D-UPS-11, D-UPS-12) | [`requirements-ci.txt`](../requirements-ci.txt), [`ci.yml:142`](../.github/workflows/ci.yml#L142), [`release.yml:124`](../.github/workflows/release.yml#L124), [`:231`](../.github/workflows/release.yml#L231), [`check-dependency-integrity.py:1-9`](../scripts/ci/check-dependency-integrity.py#L1-L9) |
| Python (research lane) | 6 pinned and hashed packages, separate lock; not a release input, so not in the release SBOM | [`requirements-research.txt`](../requirements-research.txt), [`research-evidence.yml:36`](../.github/workflows/research-evidence.yml#L36) |
| Helm in CI | `v4.3.3` via `azure/setup-helm` (version pinned; the action's download verification was not examined) | [`ci.yml:29-32`](../.github/workflows/ci.yml#L29-L32) |
| Trivy | `v0.70.0` via `trivy-action` (SHA-pinned); Trivy's vulnerability/check databases are fetched at run time and are not pinned by this repository | [`sast.yml:108-111`](../.github/workflows/sast.yml#L108-L111), air-gap page [S6] |
| manager seam | `npm ci` in the in-repo `manager/` tree (D-MONO-2: no pinned external checkout; both workflows use the same tree); the lock file is `manager/package-lock.json`. Line references from the earlier pinned-checkout audit no longer apply. Production dependencies are in the release SBOM (`beluga:scope=manager-runtime`, D-UPS-12); dev dependencies are not. Type-only `devOptional` packages (e.g. `@types/*`, `csstype`) are included because the selection matches the license gate (`check-license-policy.mjs`), and are marked `scope: optional`. The `cyclonedx-npm` SBOM from `manager-ci.yml` is a CI artifact, not part of the release bundle | [`ci.yml`](../.github/workflows/ci.yml), [`release.yml`](../.github/workflows/release.yml) |
| Node | `node-version: '26.15.1'` (exact; the patch no longer floats with the runner toolcache) in all four `actions/setup-node` steps, whose jobs allow `release-assets.githubusercontent.com:443` for the download on a toolcache miss (D10, approved by the owner 2026-12-14); `check-harden-runner-policy.py` requires `N` or `N.N.N` everywhere (D-UPS-28) and an exact `N.N.N` plus that host in those four jobs (D10) | [`ci.yml:120`](../.github/workflows/ci.yml#L120), [`manager-ci.yml:123`](../.github/workflows/manager-ci.yml#L123), [`:173`](../.github/workflows/manager-ci.yml#L173), [`release.yml:156`](../.github/workflows/release.yml#L156) |
| Runner image | Explicit label `ubuntu-26.04` (was `ubuntu-latest`; ARM legs `ubuntu-24.04-arm`), no label containing `latest` and no unversioned GitHub-hosted `ubuntu*`/`macos*`/`windows*` label allowed (D-UPS-28). The hosted image behind the label still updates about weekly, so its content is not pinned | [`ci.yml:19`](../.github/workflows/ci.yml#L19) |
| Egress control | D-CI-EGRESS-1: every job in `.github/workflows/*.yml` starts with `step-security/harden-runner`; all jobs use `egress-policy: block` with a `host:port` allow-list (derived statically, except the two tag-only `release.yml` jobs, whose lists come from the audit logs of two release runs); [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) is empty; `check-harden-runner-policy.py` enforces the shape in `make validate` | [`ci.yml:24`](../.github/workflows/ci.yml#L24), [`release.yml:38`](../.github/workflows/release.yml#L38), [`:153`](../.github/workflows/release.yml#L153), [`sast.yml:22`](../.github/workflows/sast.yml#L22), [`supply-chain.yml:27`](../.github/workflows/supply-chain.yml#L27) |
| Update cooling | Dependabot `github-actions` (`/`), `npm` (`/manager`) and `docker` (Dockerfiles in `/demo/clickstream-gen`, `/manager/packages/domain-api`, `/manager/packages/web`, `/images/flink`; semver-major ignored, plus `python` semver-minor for `/demo/clickstream-gen`) and `pip` (since 2026-12-27), all weekly with `cooldown.default-days: 14`; no entry for `images/dbt/Dockerfile` or `helm`; security fixes come from Dependabot security updates or a manual PR (G17) | [`dependabot.yml:7-17`](../.github/dependabot.yml#L7-L17), [`:20-30`](../.github/dependabot.yml#L20-L30), [`:34-49`](../.github/dependabot.yml#L34-L49), [`:51-85`](../.github/dependabot.yml#L51-L85) |

### 1.3 How the existing verification behaves (what is already fail-closed)

- `verified-fetch.sh` rejects a missing/malformed/duplicated lock, an entry without the URL, a download failure and a hash
  mismatch, removes the temp file, and allows only `https` unless a test-only variable is set
  ([`verified-fetch.sh:17-42`](../scripts/common/verified-fetch.sh#L17-L42)).
- `check-upstream-artifacts.py` re-checks that behaviour with 7 negative `file://` fixtures (plus the valid-pin case) plus protocol-default tests
  ([`check-upstream-artifacts.py`](../scripts/ci/check-upstream-artifacts.py)), rejects `kubectl -f URL` and
  `curl | sh|bash|kubectl` in the scanned shell files unless allow-listed, and rejects lock URLs with
  `main|master|HEAD|latest|stable|release-*` segments.
  The current gate checks chart lock entries, rejects remote Helm chart references and requires every Helm line in
  the scanned scripts to match the reviewed `HELM_LINES` allowlist (D-UPS-9).
- Scope limits that follow from the code: the shell scan covers `scripts/**/*.sh` and `csp/**/*.sh`
  ([`scan_repo`](../scripts/ci/check-upstream-artifacts.py)); it does not inspect chart templates (so the Flink jar hashes and
  `pip install` lines in templates remain outside it), container images or workflows. D-UPS-9 adds checks against
  `helm repo add` and remote chart references in the scanned shell files, plus the exact `HELM_LINES` allowlist.
- Chart and image pinning is a separate ratchet (G15): shell Helm installs need an exact `--version`; images need a non-`latest`
  tag; a repository without a digest must be in `image-digest-baseline.yaml`, whose size may only shrink
  ([`check-pin-enforcement.py:3-14`](../scripts/ci/check-pin-enforcement.py#L3-L14), [`:40`](../scripts/ci/check-pin-enforcement.py#L40)).
  Mutable tag exceptions are now zero following the ldapium 0.2.0 promotion
  ([`check-image-tag-immutability.py:107`](../scripts/ci/check-image-tag-immutability.py#L107),
  [`.github/image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt)).
- Fail-open spots found while reading the bootstrap: `kubectl apply ... || true` after verified CNPG and Strimzi downloads
  ([`01-argocd-bootstrap.sh:307`](../scripts/gitops/01-argocd-bootstrap.sh#L307), [`:315`](../scripts/gitops/01-argocd-bootstrap.sh#L315));
  the Flink chart download and install now fail closed under D-UPS-9.

## 2. Gaps against the acceptance criteria of #103

| Acceptance criterion | Status | Why (section 1 rows) |
|---|---|---|
| All release inputs are immutable and auditable | **Partial** | Immutable and recorded: 11 manifests, 4 jars, 3 Helm chart archives, CI PyYAML, SHA-pinned actions, 4 runtime Python locks (D-UPS-8), and 18 chart image repositories newly pinned by digest (D-UPS-10). Since D-UPS-28 the CI runner label (`ubuntu-26.04`) is explicit and gated, and since D10 (approved by the owner 2026-12-14) Node is pinned exactly to `22.23.5` in the four block-mode Node jobs, which allow `release-assets.githubusercontent.com:443` for the download, so the Node patch no longer floats with the image. Not immutable: the hosted runner image content behind the pinned label (GitHub updates it about weekly). The Vagrant box is pinned to an exact version and `.box` SHA-256 (D-UPS-13) |
| Dependency integrity mismatch fails CI | **Partial** | Manifest mismatch is tested offline with fixtures (G15), and remote Helm chart references are rejected. Flink jars (D-UPS-14): a real hash mismatch fails the image build at build time on PRs that touch `images/flink/**` (Flink Image workflow, path-filtered); on every PR `make validate` holds the Dockerfile to the fail-closed shape (one hash line per download, `sha256sum -c` after the downloads in the same `set -e` `RUN`, not masked) and to a file allowlist (one digest-pinned stage with only `ARG`, `LABEL`, `USER` and verified-download `RUN`s, so nothing runs before or writes after the check), and an offline test substitutes the jars and shows the check fails. Images (D-UPS-15): on every PR, each of the 26 deployed image references, rendered with the own `valueFiles` of every Application reachable from the bootstrap's root entries (Vagrant default, full profile, Kakao, followed with ArgoCD's directory or Kustomize semantics), must carry exactly the digest pinned in `VERSIONS.md`, and a test substitutes a digest in a chart value, a template, a DAG, a values overlay (`values-kakao.yaml`, `gitops/values/*`) and `VERSIONS.md` and shows the gate fails. Dockerfile bases (D-UPS-16): each of the 7 external bases of the 5 Dockerfiles must equal its per-Dockerfile record in `VERSIONS.md`, and a test substitutes each digest and fails. Still open: image bytes are not fetched in CI (the runtime and BuildKit check them against the digest at pull), the Flink jar bytes are compared only by the path-filtered image build, and the images inside the locked upstream artifacts are inventoried but tag-only (owner decision D9). The Barman overlay and the `busybox` DNS probe are in the bootstrap image lock since D-UPS-17 |
| A malicious package or build script cannot use unrestricted CI egress | **Partial** | D-CI-EGRESS-1: every non-release job blocks egress outside its allow-list (G25). The lists are statically derived and are first proven by the jobs' own runs; the `release.yml` lists come from two audited release runs and held in block mode on the `v0.3.0` run (2026-12-28, no blocked host). An allowed host (for example `registry.npmjs.org` or `ghcr.io`) can still carry data out |
| Build-time dependency inventory is in the release SBOM | **Partial** | D-UPS-11 adds the upstream manifest/chart archive lock, four Flink jars, runtime Python locks and CI requirements; D-UPS-12 adds the Manager npm production dependencies (`manager/package-lock.json`) and the dbt CI lock. Still not enumerated: image contents/transitive packages, installer-downloaded artifacts, apt packages and the Vagrant box's contents (the box file itself is listed since D-UPS-13), and npm dev dependencies (`requirements-research.txt` is not a release input). Since D-UPS-27 every dependency lock file is also bound by SHA-256 and every `VERSIONS.md` image pin is a container component with its digest (4 tag-only images marked, no hash). Since #666 the images declared by the locked upstream artifacts are container components too (references only, tag-only ones without a hash; no package contents, no vulnerability coverage). |
| Provenance links source -> dependency set -> builder -> artifact digest | **Partial** | Since D-UPS-27 (section 0): one attestation (`subject-path: dist/evidence/*`) covers `SHA256SUMS` and every published asset, each verified with `gh attestation verify` against the release workflow and tag (builder, source); the attested SBOM binds every dependency lock file by SHA-256 and every `VERSIONS.md` image pin by digest, and `evidence_bundle.py verify` recomputes both from the release checkout (dependency set). Proven on a real tag by the `v0.3.0` run (2026-12-28, section 3.5). Still open: the 4 tag-only `VERSIONS.md` images and the tag-only images inside locked upstream artifacts have no digest; image contents are not enumerated. Baseline: subjects were the files listed in `SHA256SUMS` via `subject-checksums` (`SHA256SUMS` itself not attested), no dependency set |
| Compromised-package rollback is reproducible | **Partial** | Since D-UPS-26 (section 0): a reviewed quarantine list (`policies/quarantine.yaml`) fails `make validate` on every exact pin of a quarantined upstream artifact, image, PyPI or npm version or action SHA, and `RELEASING.md` "Compromised dependency" gives the procedure (quarantine, replace pins, review, sync, verify `imageID`, rotate credentials). Still open: the rebuild is not bit-identical (the hosted runner image content behind the pinned label, images no repository file enumerates; the runner label is explicit since D-UPS-28 and the Node version exact since D10), and entries depend on someone adding them. Baseline 2026-10-07: rollback was `git revert` plus an Argo CD sync ([`RELEASING.md:105-111`](../RELEASING.md#L105-L111)); no quarantine list, no procedure for yanked versions, images brought in by upstream manifests and charts are not enumerated or digest-pinned by the repository (the charts' own images are digest-pinned since D-UPS-10); runtime Python packages now use hash-verified locks (D-UPS-8) |
| Offline / air-gapped profile consumes only an approved bundle | **Not met** | No such profile exists; every phase in section 1 reaches the network. Evidence-bundle verification is offline, artifact acquisition is not |
| Negative tests: dependency substitution, yanked version, unexpected egress | **Partial** | Substitution for the manifest helper (7 negative fixtures), the Flink jars (D-UPS-14: wrong bytes, missing file, one flipped byte) and deployed image digests (D-UPS-15: each of 26 references, plus chart value, template, DAG, values overlay and `VERSIONS.md` edits through the real render of every Application) and Dockerfile base digests (D-UPS-16: each of 7 bases, an `ARG` default and a `VERSIONS.md` record edit). Yanked version (D-UPS-26): quarantining a real pin of each ecosystem fails the gate, in `tests/test_quarantine.py` and in the gate's built-in self-test on every `make validate`. Egress: D-CI-EGRESS-1 blocks it at run time; there is no fixture that shows a blocked call |

Requirements of the issue not tied to one criterion: "remove/flag `latest`" is met for charts (G16, G15); "dependency cooling"
exists for Actions only (G17); "integrate with #10, #31, #37, #100" is done here by citing gate ids and splitting ownership.

## 3. Proposal (all Proposed; owner approval needed)

### 3.1 One artifact lock, one acquisition path

- **Proposed:** treat `configs/upstream-artifacts.sha256` as the single lock for everything fetched as a file, and extend its
  schema only if needed (for example a name/purpose comment per line). Add: the 4 Flink jars (today hashes live in two chart
  templates and must be edited in both places), Helm chart archives for Cilium, MetalLB and the Flink operator (hash of the `.tgz`;
  `helm pull --version` then `helm install ./file.tgz`), and the k3s installer script at a **tagged commit URL** instead of
  `get.k3s.io`.
- **Proposed:** replace the two allow-listed `curl | sh` lines by `fetch_verified` of an installer at an immutable URL plus an
  exact-version selector. The name of the k3s installer's exact-version variable and whether the installer verifies the binary it
  downloads must be confirmed against the k3s documentation at implementation time: the air-gap page read for this document
  lists the binary, images tarball and install script and **does not mention checksums** [S5]. Helm: download a release tarball
  by exact version and verify its hash instead of `get-helm-3` from `main`.
- **Proposed:** add a `|| true` audit to the bootstrap: each `|| true` after a verified artifact needs a written reason or is
  removed.
- Upstream signatures: Helm documents provenance (`.prov`, `helm verify`, GnuPG signature, served next to the chart) [S4], Maven
  Central requires a `.asc` signature per file [S7], and Argo CD documents cosign keyless signatures and SLSA provenance for its
  release assets [S8]. For Strimzi the documentation page read (1.2.0) contains **no** statement about artifact signatures,
  SBOMs or cosign [S9]. Proposed rule: record the hash after reviewing, and where the upstream publishes a signature, verify it
  once at bump time (by the person updating the lock) and note that in the PR; whether CI should verify signatures on every run is
  an **Owner decision** (needs network access to key/transparency services).

### 3.2 Container images (summary; detail in the #10 proposal)

Before D-UPS-10, 18 chart image repositories were tag-only; all 18 are now pinned by OCI index digest. The 18 index digests were resolved twice over HTTPS on 2026-12-03 and include linux/amd64 and linux/arm64. Following the registry.k8s.io redirect for `etcd:3.5.31-0` returned HTTP 200 and digest `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39`. A read-only live comparison found that the other 17 newly pinned repositories match the running pod imageID; `python:3.12-slim` is the exception. That moving tag currently runs as `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`, while the current pin is `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`; a rollout will pull a newer 3.12 patch image. The baseline is empty and `BASELINE_CEILING = 0`; the gate rejects stale exceptions and unpinned rendered images. Kubernetes documents that digests are immutable while tags can be moved [S1].

### 3.3 Runtime package installs

Three pods install unpinned or hash-less packages at start. A hash-checked install needs every requirement pinned with `==` and
the whole closure listed, because pip's hash-checking mode requires pinned requirements [S2]. Options:

| Option | Closes | Cost |
|---|---|---|
| A. Ship a hashed requirements file per pod (ConfigMap) and run `pip install --require-hashes` | Substitution at PyPI; unpinned transitive upgrades | Closure must be regenerated per bump; Superset's `rm -rf` of core packages after install (the SQLAlchemy conflict) must be re-tested |
| B. Build derived images with the packages baked in | Runtime egress to PyPI | Contradicts the README statement that components are not built; needs a registry (#10) |
| C. Mirror packages in an approved bundle (offline profile) | Runtime egress | Needs the bundle process of section 3.6 |

**Owner decision:** A first (smallest change), B/C only with the offline profile. Recommendation: A.

### 3.4 Cooling and review of newly published versions

- Existing precedent: Dependabot cooldown of 14 days on every entry: Actions ([`dependabot.yml:16-17`](../.github/dependabot.yml#L16-L17)), `npm` in `/manager` ([`:29-30`](../.github/dependabot.yml#L29-L30)), `cargo` in `/tools` ([`:38-39`](../.github/dependabot.yml#L38-L39)) and the five `docker` Dockerfile directories ([`:48-49`](../.github/dependabot.yml#L48-L49), [`:65-66`](../.github/dependabot.yml#L65-L66), [`:77-78`](../.github/dependabot.yml#L77-L78), [`:89-90`](../.github/dependabot.yml#L89-L90), [`:101-102`](../.github/dependabot.yml#L101-L102)).
  GitHub documents `cooldown` for docker, helm, maven and pip among others; it applies to **version** updates only and security
  updates bypass it; semver-specific cooldowns are not supported for docker/helm [S3].
- **Proposed:** extend the cooling rule from the Dependabot-managed surfaces to the other version-bearing surfaces by policy: no bump to `VERSIONS.md`,
  a Helm chart version, a lock entry or a Flink jar version within N days of upstream publication. **A security fix does not
  wait** (owner decision 2026-12-25): it fixes an advisory (GHSA/CVE) that covers the version in use, or upstream marks the release as a security fix; severity and reachability are no reason to hold it. Only the wait is waived: take the smallest bump that contains the fix, and keep the digest/checksum pin, CI and independent review. N is an **Owner decision** (no official recommendation; the repository's only number is 14 days).
  Whether Dependabot can read the repository's chart `values.yaml`/`VERSIONS.md` image references must be tested; this document
  does not claim it can.
- **Recorded security-fix exceptions** (the record is written with the change and is not an approval step; each
  exception is recorded here and in the CHANGELOG entry of its change). N = 14 days (D4), cutoff for the v0.3.0 refresh
  2026-12-07:
  - `node:26.15.0-alpine` (**superseded on 2026-12-23** by the `26.15.1` entry below; Manager `domain-api` build and runtime, `web` build, `manager/compose.yaml` `mock-upstreams`;
    #757, recorded 2026-12-21, owner decision). Upstream Node.js 26.15.0 was released on 2026-12-09 and is a security
    release ([release notes](https://nodejs.org/en/blog/release/v26.15.0): "This is a security release";
    [advisory](https://nodejs.org/en/blog/vulnerability/december-2026-security-releases), 26.x, 24.x and 22.x lines). It
    fixes CVE-2026-143941, CVE-2026-143942, CVE-2026-143943, CVE-2026-143948 (High), CVE-2026-143884, CVE-2026-143936,
    CVE-2026-143937, CVE-2026-143938, CVE-2026-143940, CVE-2026-143946, CVE-2026-143947, CVE-2026-143949,
    CVE-2026-144275, CVE-2026-144276, CVE-2026-144277, CVE-2026-144283 (Medium) and CVE-2026-123873 (Low), and updates
    OpenSSL to 3.5.10. The Docker Hub tag was pushed on 2026-12-16 (5 days old at pin time); the newest cooled tag was
    `node:26.14.0-alpine` (pushed 2026-12-04), which carries these vulnerabilities.
  - `nginx:1.31.11-alpine` (Manager `web` runtime; #757, recorded 2026-12-21, owner decision). nginx 1.31.11 mainline
    (with 1.30.9 stable) was released on 2026-12-09 with six vulnerability fixes
    ([nginx.org news](https://nginx.org/), [security advisories](https://nginx.org/en/security_advisories.html), each
    "Not vulnerable: 1.31.11+, 1.30.9+", "Vulnerable: ...-1.31.10"): CVE-2026-137663 (use-after-free when discarding
    request body), CVE-2026-141128 (segmentation fault in TLS 1.3 keepalive connections), CVE-2026-141132 (buffer
    overflow with `underscores_in_headers`), CVE-2026-141133 (memory disclosure via `$document_root`), CVE-2026-141135
    (use-after-free in HTTP/3 with OCSP) and CVE-2026-141138 (buffer overflow in `ngx_http_mp4_module`). The Docker Hub
    tag was pushed on 2026-12-14 (7 days old at pin time); the previous pin 1.31.10 is in every vulnerable range.
  - `node:26.15.1-alpine` and CI `node-version: '26.15.1'` (the same files as the entry above, plus the four D10 jobs;
    #757, recorded 2026-12-23, decided under the owner's standing instruction of 2026-12-23 to take recommended options).
    CVE-2026-143945 (Critical, memory corruption in `JSON.parse()` on malformed input: process crash or remote code
    execution; [advisory](https://nodejs.org/en/blog/vulnerability/december-2026-json-parse-vulnerability)) affects Node.js 26 up to and
    including 26.15.0 and is fixed in 26.15.1; 22.x and 24.x are not affected. Node.js 26.15.1 was released on
    2026-12-17 ([release notes](https://nodejs.org/en/blog/release/v26.15.1)), the Docker Hub tag was pushed on
    2026-12-17 (6 days old at pin time) and `actions/node-versions` published it on 2026-12-18 (5 days old). No cooled
    version is an option on the 26 line: every release up to 26.15.0, including the previous pins 26.15.0 (images) and
    26.14.0 (CI), is affected. The domain-api parses token headers with `JSON.parse` before the signature check, so
    unauthenticated input reaches it. The 16 `domain-api` images published from Node
    26.15.0 (main commits `0c577302` to `b4cc412`) were never deployed and must not be pinned;
    `tests/test_manager_affected_images.py` rejects their digests. Before the pin moved to the `536a4da` build (26.15.1)
    the deployed build ran Node 22.23.5, which this CVE does not affect but which lacks the
    [9 December fixes](https://nodejs.org/en/blog/vulnerability/december-2026-security-releases) (22.24.0).
    `manager/tests/node-base-floor.test.ts` rejects a Node 26 image below 26.15.1 in the Manager Dockerfiles and
    `compose.yaml`.
  - Built and published for `26.15.1`: Manager Images run
    [51354729915](https://github.com/dasomel/beluga/actions/runs/51354729915) on main `536a4da`. Not proven by that:
    behaviour in the cluster.
  - `hono` 4.13.28 in `manager/` (#807, recorded 2026-12-27, D4). It was published on 2026-12-22 and merged on 2026-12-26 (UTC), four days later.
    [4.13.26](https://github.com/honojs/hono/releases/tag/v4.13.26) fixes GHSA-fchq-xxfc-3c5m, for which Dependabot had an
    alert open; [4.13.27](https://github.com/honojs/hono/releases/tag/v4.13.27) and
    [4.13.28](https://github.com/honojs/hono/releases/tag/v4.13.28) contain only security fixes. `domain-api` uses
    `validator('json')` through `@hono/zod-openapi`, but the reviews could not reproduce a validation bypass
    (GHSA-j3r2-rrfw-mq2r) on the old version; no other affected feature was found in use. Image: Manager Images run
    [51972246290](https://github.com/dasomel/beluga/actions/runs/51972246290) on main `08eb92b`.
  - `victoriametrics/victoria-logs:v1.57.0` (new component, #9/#35/#44, ADR-0016, recorded 2026-12-27). Released on
    2026-12-25. Its [release notes](https://github.com/VictoriaMetrics/VictoriaLogs/releases/tag/v1.57.0) mark a
    security fix (`SECURITY:` reject cross-origin browser requests at state-changing HTTP endpoints) that the newest
    cooled release, v1.56.0, lacks.

### 3.5 Egress restriction in CI

harden-runner offers an automatically created baseline that can be turned into a domain allow-list to block other outbound
traffic [S10]. **D-CI-EGRESS-1 status:** every job now blocks and G25 enforces the shape. The non-release allow-lists were
derived statically (per-job insights were not available); the two tag-only `release.yml` jobs follow below. The proposal at
the end of this section is kept as history.

**release.yml (2026-12-04).** Both jobs moved from `audit` to `block`; `harden-runner-baseline.yaml` is now empty. Evidence:
the Harden-Runner post-step logs of the only two release runs, v0.1.0 (run 38735534113) and v0.2.0 (run 43544000407), both
in `audit`, which list every `endpoint called` with host, port and process. The StepSecurity insights page was not used.
Runner-platform traffic (`results-receiver.actions.githubusercontent.com` by `Runner.Worker`,
`hosted-compute-*.githubapp.com`, `productionresultssa*.blob.core.windows.net`, the StepSecurity API) is left to
Harden-Runner's implicit endpoints, as in every other job.

| Job | Step (process) | Host:port | Evidence |
| --- | --- | --- | --- |
| `gate` | Checkout, Verify tagged commit is on main (`git-remote-http`) | `github.com:443` | both run logs |
| `gate` | Verify vulnerability scan checks (`gh api`) | `api.github.com:443` | both run logs |
| `gate` | Install Helm (`node`, `azure/setup-helm`) | `get.helm.sh:443` | both run logs |
| `gate` | Install PyYAML (`python3.12`, pip) | `pypi.org:443`, `files.pythonhosted.org:443` | v0.1.0 log (`pypi.org`); `files.pythonhosted.org` from ci.yml `validate`, same `requirements-ci.txt` install |
| `gate` | Install manager dependencies (`node`, `npm ci`) | `registry.npmjs.org:443` | both run logs |
| `gate` | `make validate`: `tests/test_trino_opa_policy.py` pulls `openpolicyagent/opa` (`dockerd`) | `registry-1.docker.io:443`, `auth.docker.io:443`, `production.cloudflare.docker.com:443`, `production.cloudfront.docker.com:443`, `docker-images-prod.6aa30f8b08e16409b46e0173d6de2f56.r2.cloudflarestorage.com:443`, `docker-images-prod.s3.dualstack.us-east-1.amazonaws.com:443` | not in either release log (the test is newer than v0.2.0); same Docker Hub set as ci.yml `validate`, whose block-mode `main` run 47172582595 called `registry-1.docker.io`, `auth.docker.io` and `production.cloudfront.docker.com` |
| `release` | Checkout, Publish (`git-remote-http`, `git ls-remote`) | `github.com:443` | both run logs |
| `release` | Install Helm (`node`) | `get.helm.sh:443` | both run logs |
| `release` | Install PyYAML (`python3.12`) | `pypi.org:443`, `files.pythonhosted.org:443` | v0.1.0 log |
| `release` | Attest build provenance (`node`) | `token.actions.githubusercontent.com:443`, `fulcio.sigstore.dev:443`, `rekor.sigstore.dev:443`, `api.github.com:443` | both run logs |
| `release` | Verify provenance attestation (`gh attestation verify`, once per file) | `tuf-repo-cdn.sigstore.dev:443`, `tuf-repo.github.com:443`, `api.github.com:443`, `tmaproduction.blob.core.windows.net:443` | both run logs |
| `release` | Publish GitHub release (`gh release create`) | `api.github.com:443`, `uploads.github.com:443` | both run logs |
| `release` | Publish GitHub release, re-run path (`gh release download`) | `release-assets.githubusercontent.com:443` | static: neither run took this path; the host serves GitHub release assets (ci.yml `dbt` calls it in block mode) |

Not listed: the attest action's OIDC token request goes to `run-actions-<shard>.actions.githubusercontent.com` (observed
`run-actions-2-azure-eastus` in both runs). The shard name can change and G25 rejects wildcards, so it is left to
Harden-Runner's implicit `*.actions.githubusercontent.com`, which already carries the results receiver in every block-mode
job. `objects.githubusercontent.com` (older release-asset host) is not listed either. **Risk:** release runs are rare, so a
missing host first fails the next release; the fallback (fix PR, or a one-line revert of that job to `audit` with a
baseline entry, then re-tag) is in [RELEASING.md](../RELEASING.md) "Egress block on a release run". The `gate` job and every
other networked step of `release` run before `Publish GitHub release`, so a block there publishes nothing. Evidence grade: release run
logs (audit mode) and the static G25 gate; block mode is proven by the `v0.3.0` run below.

**First block-mode release run (2026-12-28).** Tag `v0.3.0`, commit `f26ed774`, run 52199029468, attempt 1: both jobs passed
and neither Harden-Runner post-step log has a `domain not allowed` line. One attestation covers 17 subjects
(`subject-path: dist/evidence/*`); the job verified each file, and all 17 downloaded release assets verified again from
outside the run with `gh attestation verify --source-ref refs/tags/v0.3.0 --source-digest <commit>`. The bundle uses
manifest schema v3 with the build identity; its SBOM has 511 components. The re-run path (`gh release download`) was not
used. Evidence grade: release run logs and published assets.

**Non-fatal blocks on green runs (2026-12-04 review).** A blocked request does not always fail the job: a step that
tolerates the failure stays green and the block appears only in the Harden-Runner post-step log as
`domain not allowed: <host>`. The latest green `main` run of every workflow (CI, SAST, Supply chain, Docs & ADR check,
OpenForge status, Manager CI, Manager Images, dbt Image, Flink Image; plus one PR run each of Manager CI and the three image
workflows) was read for that line. Evidence grade: CI run logs and the static G25 gate; the changes below are proven only by
the next runs of those jobs.

| Job(s) | Blocked host | Cause | Decision |
| --- | --- | --- | --- |
| Manager Images, dbt Image, Flink Image `build`, `publish`, `merge` | `tuf-repo-cdn.sigstore.dev` | Buildx (observed v0.39.1, see the note below the table) default build policy verifies Docker-signed `moby/buildkit` (builder boot), `docker/dockerfile` and syft-scanner images through Sigstore; it refreshes the TUF trust root online and silently falls back to the root embedded in the binary, which fails once that root expires | Allowed `tuf-repo-cdn.sigstore.dev:443` in those nine jobs only (verification is a control we want current) |
| SAST `trivy-config`, `trivy-secrets` | `check.trivy.dev` | trivy update check and usage ping | Not allowed: job-level `TRIVY_SKIP_VERSION_CHECK` and `TRIVY_DISABLE_TELEMETRY` (trivy v0.70.0 skips the request only when both are set) |
| Manager CI `test` (step Generate CycloneDX SBOM) | `release-assets.githubusercontent.com`, `nodejs.org` | optional `libxmljs2` of the npx-fetched `@cyclonedx/cyclonedx-npm` runs `prebuild-install`, then a `node-gyp` header download; XML validation only, the SBOM is JSON | Not allowed: `npm_config_ignore_scripts=true` on that step (JSON validation still runs with ajv). Since D10 (2026-12-14) the job allows `release-assets.githubusercontent.com:443` for the setup-node download; the step keeps the scripts off and `nodejs.org` stays blocked |
| Manager CI `test` (step Run tests) | `api.test` | `App.auth.test.tsx` tests that did not stub `fetch` let the real fetch resolve the RFC 6761 test hostname | Not allowed: the test file now stubs a rejecting `fetch` before each test |
| Manager CI `test` | `md-hdd-*.blob.storage.azure.net` | not a job step: the Azure VM agent (python, also calling the WireServer `168.63.129.16`) of the hosted runner | Not allowed; expected runner-platform noise |

**Buildx version (follow-up to #561).** The cause above was observed with Buildx v0.39.1, the version the hosted runner shipped
on 2026-12-03 (`docker buildx version` in that day's dbt Image run). `docker/setup-buildx-action` is deliberately **not** given
a `version:` pin: with one set the action fetches a release JSON from `raw.githubusercontent.com` and a binary from the GitHub
release with no signature or checksum check (v4.4.1), which would widen these nine allow-lists for an unverified download. The
runner's preinstalled Buildx is used instead. Residual: a runner image update can change Buildx and its default build policy; if
it then calls another host, harden-runner blocks it and the post-step log shows `domain not allowed` (re-check after runner
image updates).

**D10 widening (2026-12-14, owner-approved).** `release-assets.githubusercontent.com:443` was added to four more
block-mode allow-lists: `ci.yml` validate, `manager-ci.yml` audit and test, `release.yml` gate. This widens egress for
those four jobs, with the owner's approval of D10 (section 5), so that setup-node can download the exactly pinned Node
(`26.15.1` since 2026-12-23) from `actions/node-versions` on a toolcache miss; no other job changed and `nodejs.org` is not allowed
(details and the setup-node code path in the D10 bullet of section 0). G25 fails any block-mode job that pins an exact
Node version without this host. Residual: the host serves every GitHub release asset, so those four jobs can now fetch
release assets of any repository, as `ci.yml` dbt and `release.yml` release already could.

- **Proposed:** step 1, keep `audit` and collect the endpoint set of each job (read the harden-runner insights per job); step 2,
  switch the `release.yml` jobs and `ci.yml` `validate` first to a blocking policy with that list (expected members include
  GitHub hosts, the PyPI hosts, the Helm/Trivy download hosts; the real list comes from step 1); step 3, remaining workflows.
- The release job must keep working when a re-run happens ([`RELEASING.md:45-56`](../RELEASING.md#L45-L56)); a blocked-endpoint
  failure must not look like a gate failure. **Owner decision:** blocking mode on `release.yml` only, or all workflows.
  Recommendation: release and validate first.
- Runtime pods: G7 requires default-deny egress per covered namespace; the pods in 3.3 still need PyPI today. Whether those egress
  rules exist and what they allow is **not verified in this document** and belongs in the implementation task.

### 3.6 Quarantine, rollback and the offline bundle

- **Implemented (D-UPS-26, section 0):** quarantine list, checker, negative fixtures and the rollback runbook; the
  proposal text below is kept for the record.
- **Proposed quarantine list:** a version-controlled file (for example `policies/quarantine.yaml`; design only) with artifact id,
  version or digest, reason, source (advisory or yank notice), date, issue. A checker fails if any entry matches an image
  reference, lock entry, chart version or pinned package in the repository. This gives "yanked/compromised version" a testable
  negative case.
- **Proposed rollback procedure** (documentation task): (1) add the entry to the quarantine list; (2) revert the bump commit
  (existing path, [`RELEASING.md:105-111`](../RELEASING.md#L105-L111)); (3) re-render, re-lock and re-run `make validate`; (4) if an
  affected release exists, record it in the release notes; (5) revoke or rotate credentials the compromised artifact could have
  read (it ran inside the cluster or the runner). Reproducibility is only as good as the pins: the remaining build/runtime gaps in section 1 (the hosted runner image content behind the pinned label and images brought in by upstream manifests that no repository file enumerates) remain, so the rollback target cannot yet be rebuilt identically.
- **Proposed offline bundle:** an "approved artifact set" directory = the lock file plus the artifacts it lists (manifests, chart
  archives, jars, installer, images exported by digest, Python wheels). A verification command checks every file against the lock
  with no network, in the style of the existing offline evidence verification ([`evidence_bundle.py:114-207`](../scripts/release/evidence_bundle.py#L114-L207)).
  K3s documents an air-gap path (images tarball, binary, installer, `INSTALL_K3S_SKIP_DOWNLOAD`) [S5]; Trivy documents running
  with pre-downloaded databases [S6]. The bundle's relation to the release evidence bundle is **additive**: evidence says what
  was released; the artifact bundle is what an offline install consumes. Scope for the first step: manifests, charts, jars and
  installer only; images are covered by the #10 proposal.

## 4. Verification and test ideas

| Test | Expected | Kind |
|---|---|---|
| Replace a pinned manifest, a chart `.tgz` and a jar with a same-named different file in a fixture | Each acquisition path exits non-zero and leaves no file | Offline fixture (extends the 7 existing negative cases) |
| ~~Render charts with a jar hash edited~~ Superseded by D-UPS-14: the jars are baked into `images/flink/Dockerfile`; edit a hash line, drop or mask the check, or substitute the jar bytes | The structure gate fails on a download without a hash line, an orphan line or a weakened check; the offline substitution test fails on wrong bytes; the image build fails on a real mismatch | Implemented: `check-upstream-artifacts.py` with `dockerfile_verified_downloads.py`, `tests/test_dockerfile_verified_downloads.py` |
| Add a `curl | sh` line anywhere under `scripts/` or an unpinned `pip install` in a template | CI fails; allow-list has 0 entries after 3.1 | Existing check, extended scope |
| Quarantine entry that matches a rendered image or lock URL | CI fails naming the entry | Implemented (D-UPS-26): `check-quarantine.py`, `tests/test_quarantine.py`; matches the repository's pinned text, not rendered output |
| Job that contacts an unlisted host with blocking egress | Job fails; the blocked endpoint is reported | Runner test on a throwaway branch |
| Offline bundle verify with one byte changed, one file missing, one extra file | Each fails | Offline fixture |
| Digest drift: same tag, different digest between two renders | Fails: the deployed digest differs from the `VERSIONS.md` pin | Implemented (D-UPS-15) for images deployed by the Applications reachable from the bootstrap's root entries, under each Application's `valueFiles` (`check-pin-enforcement.py` `evaluate_digest_lock`, `discover_applications`, `application_refs`; `tests/test_image_digest_lock.py`); bootstrap images in the repository's own text since D-UPS-17 (`scan_bootstrap_images`, `tests/test_bootstrap_image_lock.py`) and `tests/` probe images since D-UPS-18 (`tests/test_build_override_lock.py`); not for the tag-only images inside upstream artifacts (inventoried, D9), roots applied outside the scripts, or values set outside Git |

## 5. Owner decisions remaining

| # | Decision | Recommendation |
|---|---|---|
| D1 | Remove the two installer allow-list entries by `fetch_verified` of tagged installers plus exact-version selectors | Yes, first implementation task |
| D2 | **Approved by owner 2026-12-19 (recommended option).** Signature verification of upstream artifacts: at bump time only, or in CI on every run | Bump time (manual), CI later. CI verification stays a separate later decision |
| D3 | **Option A approved by owner 2026-12-19 (recommended option).** Runtime pip: option A, B or C of 3.3 | A now; B/C with the offline profile (D7 is not decided by this approval) |
| D4 | **N = 14 days approved by owner 2026-12-19 (recommended option). Security fixes do not wait: owner decision 2026-12-25 (3.4).** Cooling period N for non-Actions version bumps | No official number; start from the existing 14 days. The policy text and any Dependabot ecosystem additions are follow-up task 9 |
| D5 | Egress blocking scope (release only, or all workflows) | Release and validate first |
| D6 | Whether `|| true` after verified applies stays for CNPG/Strimzi/Flink operator | Remove unless a written reason exists |
| D7 | Whether an offline install profile is in scope now, and who maintains the bundle | **Deferred on 2026-12-27** under the owner's instruction to settle open decisions: out of scope while no offline or production environment exists; who maintains the bundle stays open. The earlier recommendation was to decide with the #10 and environment-profile owners. See also issue #15 and D8 of `image-provenance-sbom-policy.md` |
| D8 | ~~Pin the CI beluga-manager SHA to one value in `ci.yml` and `release.yml`~~ | Resolved by D-MONO-2: no pin remains |
| D9 | Pin the deployed tag-only images inside the locked upstream artifacts (`make validate` prints the current count; the Barman plugin references the repository overlay replaces with digests are not among them) (Argo CD, cert-manager, CNPG, Strimzi including the Kafka broker image map, MetalLB, Flink operator, k3s system images; D-UPS-17 inventory), and whether busybox gets its own `VERSIONS.md` row | **Accepted by owner 2026-12-27 (recommended option), not implemented for any component yet.** Per component at its next version bump: a digest overlay or `--set` digest, verified live on the cluster; busybox stays a notes record unless the license policy adds it |
| D10 | **Approved by owner 2026-12-14, implemented** (D10 bullet in section 0: `26.14.0` at the time, `26.15.1` since 2026-12-23, host added to the four jobs only, G25 enforces both). Pin Node exactly in the four block-mode Node jobs (`ci.yml` validate, `manager-ci.yml` audit and test, `release.yml` gate). (Rationale as of the decision date, when Node was held to major `22`; the pin is now `26.15.1`, #757.) The hosted toolcache keeps only the newest 22.* patch, so an exact pin misses the cache after an image rotation and setup-node downloads from `github.com` -> `release-assets.githubusercontent.com` (fallback `nodejs.org`), which those jobs do not allow; until then Node was held to major `22` (D-UPS-28) | Exact pin plus allowing `release-assets.githubusercontent.com:443` for the 4 Node jobs (already allowed in other jobs); bump the pin when the image rotates. Allowing that host in those jobs is an egress permission expansion and needs owner approval |

## 6. Follow-up implementation tasks (ordered, small)

1. Move the Flink jar hashes into the lock file and have both chart sites read them from one source. *Acceptance:* editing a hash
   in the lock changes both rendered scripts; `make validate` fails on a jar entry missing from the lock.
2. Extend `check-upstream-artifacts.py` to scan chart templates for `curl` downloads without a verification step and for unpinned
   `pip install`. *Acceptance:* the three current installs fail the check until fixed; fixtures cover pass and fail.
3. Replace the Helm installer with a hash-verified tarball and the k3s installer with a tagged, verified script; empty
   `UNVERIFIED_ALLOWLIST`. *Acceptance:* `check-upstream-artifacts.py` reports `0 allowlisted installer scripts`.
4. **D-UPS-9 complete:** lock the exact chart archive URLs and SHA-256 values, install only verified local archives, and reject `helm repo add` or remote chart references. *Acceptance:* the checker rejects both forms and each archive renders with `helm template`.
5. Hashed requirements files for Airflow, Superset and the clickstream generator (D3 = A). *Acceptance:* `pip install
   --require-hashes` succeeds in a clean container; removing a hash fails.
6. **D-UPS-26 complete:** `policies/quarantine.yaml` plus checker and negative fixtures (section 3.6).
7. **D-UPS-26 complete:** rollback runbook section in `RELEASING.md` (bilingual), "Compromised dependency".
8. harden-runner: collect baseline, then blocking policy for `release.yml` (D5). *Acceptance:* a job that curls an unlisted host
   fails on a throwaway branch.
9. Cooling policy text plus Dependabot ecosystem additions that a test PR proves work (D4).
10. Offline artifact bundle builder and verifier (D7; not started, deferred on 2026-12-27).

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | Kubernetes, Images (digests are immutable; tags can be moved): https://kubernetes.io/docs/concepts/containers/images/ |
| S2 | pip, Secure installs (hash-checking mode, requirements must be pinned): https://pip.pypa.io/en/stable/topics/secure-installs/ |
| S3 | GitHub, Dependabot options reference (`cooldown`): https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference |
| S4 | Helm, Provenance and Integrity: https://helm.sh/docs/topics/provenance/ |
| S5 | K3s, Air-Gap Install: https://docs.k3s.io/installation/airgap |
| S6 | Trivy, Air-gapped environment: https://trivy.dev/latest/docs/advanced/air-gap/ |
| S7 | Sonatype, Maven Central publishing requirements: https://central.sonatype.org/publish/requirements/ |
| S8 | Argo CD, Verification of Argo CD signatures / signed release assets: https://argo-cd.readthedocs.io/en/stable/operator-manual/signed-release-assets/ |
| S9 | Strimzi, Deploying and managing (1.2.0 page searched; no signature/SBOM/cosign statement found): https://strimzi.io/docs/operators/latest/deploying.html |
| S10 | step-security/harden-runner README (baseline-derived domain allow-list for blocking egress; the audit/block definitions are on https://docs.stepsecurity.io/harden-runner, not read): https://github.com/step-security/harden-runner |

Opt-in Shop CDC generator: the existing Python runtime installs `psycopg2-binary==2.9.13` from the D-UPS-8 SHA-256 lock at startup, with HTTPS egress to `pypi.org` and `files.pythonhosted.org`. Its unmeasured ephemeral bounds are request 32Mi / limit 384Mi, libraries 32Mi + tmp 128Mi. See [configuration and validation](shop-traffic-generator.md).

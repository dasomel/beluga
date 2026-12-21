# Beluga Manager: Rust Conversion Assessment (Proposal)

English | [한국어](manager-rust-conversion-assessment-ko.md)

> **Status: ASSESSMENT ONLY. Nothing is decided and nothing is implemented.** This document records a review
> of whether the TypeScript manager (`manager/`) should be converted to Rust. It changed no code, manifest,
> script, gate or `VERSIONS.md` value, and no prototype was built. Repository facts were read from `origin/main`
> at commit `9fd5cb2c` on 2026-12-21. The one runtime fact was read from the live Vagrant cluster with read-only
> `kubectl top` on the same day. Each statement carries an evidence tag: **[repo]** read from files in this
> repository, **[live]** measured on the cluster, **[local, uncommitted]** read from Rust crates that exist only as uncommitted files in local worktrees (no commit or remote branch, so not reviewable by others yet; some statements about review results and warnings come from the working session, not from files), **[general]** general engineering knowledge that was **not
> verified in this repository**.

## 1. Question and result

The question was whether to convert the manager to Rust. The assessment found **no sufficient driver for a full
conversion now**. The one component with a clear, cheap acceptance test is `policy-compiler`. `domain-api` needs a
named motive before it is worth the cost, and `web` stays TypeScript. These are recommendations for the owner, not
decisions (see [section 7](#7-owner-decisions-not-made)).

## 2. What is there today [repo]

| Package | Size (non-test source) | Notes |
|---|---|---|
| `domain-api` | about 10,600 lines | Hono + `@hono/zod-openapi` (ADR-0002); 26 `createRoute` definitions in 14 route files; 39 non-test files use `zod`; 55 test files; 9 direct dependencies (`hono`, `@hono/node-server`, `@hono/swagger-ui`, `@hono/zod-openapi`, `diff`, `jose`, `pg`, `yaml`, `zod`); a 91-line Kubernetes client on `node:http(s)` |
| `policy-compiler` | about 1,700 lines | CLI (`policyctl`); 12 test files; 2 direct dependencies (`yaml`, `zod`) |
| `web` | about 10,000 lines, plus about 6,600 lines of tests | React SPA; 50 test files, including the axe accessibility smoke |

Coupling that constrains any port:

- **The web imports domain-api types.** The web imports from `@beluga-manager/domain-api/schema` in 44 places, so
  the zod schemas are a shared contract between the two packages [repo].
- **The policy compiler feeds the API through a generator.** `manager/scripts/generate-overview-policy.ts` imports
  `compileAll` and `declarationSchema` from `policy-compiler` and the `PolicyProjection` type from `domain-api`, and
  writes `overviewPolicy.generated.ts` into `domain-api`. The compiler is therefore not independent of the API
  [repo]. The generator was not read in full.
- **The platform gates call the compiler.** `tests/14-policy-compiler-seam.sh` runs `npm run policyctl` and compares
  the output byte for byte with the committed generated files (`trino.rego`, the generated body of `db-roles.sql`).
  Outside CI the live recompile is skipped when `manager/` or npm is absent [repo].
- **The OpenAPI document has its own semantics.** A comment in `domain-api/src/app.ts` records that `app.doc()` emits 3.0-style
  `nullable: true` schemas, and the code works around this with `app.doc31()`; a different generator could change the
  contract in subtle ways [repo].

Measured resource use [live]: on 2026-12-21, `kubectl top` showed `manager-domain-api` at 1m CPU and 43 MiB, and
`manager-web` at 4 MiB. For scale, each Kafka broker used about 1.1 to 1.2 GiB, `cert-manager` 20 to 50 MiB and
Alertmanager 14 MiB. This is one sample on a lightly loaded development cluster, so it says nothing about behaviour
under load.

## 3. Strengths of converting

- **Smaller runtime image and attack surface.** A static binary removes Node, npm and a shell from the runtime image,
  and suits the air-gapped principle [general]. The size gain was not measured.
- **Types match the domain model.** Enums with exhaustive `match` and strict deserialization fit the health, outcome
  and degraded-state vocabulary. The Rust crates written for #44 and #77 got unknown-field and duplicate-key rejection
  almost for free, whereas the TS code has to ask for the same strictness in each zod schema [local, uncommitted].
- **No more Node major upgrades for the API.** The Node 22 to 26 move in the v0.3.0 refresh is an example of the
  recurring cost [repo].
- **A byte-for-byte acceptance test already exists for the compiler.** The committed generated files and test 14 tell
  immediately whether a port reproduces the output [repo].
- **The compiler could drop its npm dependency in the gates.** The seam check could run without Node and npm
  [general, follows from the point above].

## 4. Weaknesses of converting

- **The gain in resources is small.** 43 MiB for the API is already small, and the likely saving is tens of MiB on a
  cluster whose brokers use over a gigabyte each [live; the saving itself is an estimate, not measured].
- **One more language, and the old toolchain stays.** The web needs Node and npm either way, so the npm gates
  (`audit`, license, quarantine) remain, and the Rust toolchain and its gates are added on top. The platform already
  mixes Bash, Helm, Python and TypeScript [repo].
- **Cargo has weaker gates than npm.** `scripts/ci/check-quarantine.py` supports the ecosystems `upstream-artifact`,
  `oci-image`, `pypi`, `npm` and `github-action`, not cargo. npm has a vulnerability check
  (`check-dependency-vulnerabilities.mjs`) and a license check. The Rust crate in the uncommitted #77 worktree adds a
  license allow-list test and a Dependabot entry, but no vulnerability or quarantine gate. Whether Trivy scans
  `Cargo.lock` was not verified [repo].
- **The rewrite is large.** It means 26 route definitions, 39 files that use zod, 55 test files, the JWT and RBAC code
  and every upstream adapter. The web's 44 type imports would need a generation step from
  `/api/v1/openapi.json`, and the OpenAPI document would need a before-and-after comparison test [repo].
- **The Kubernetes client does not map cleanly.** Today it is 91 lines. In Rust it is either rewritten by hand or
  replaced by a large dependency such as `kube-rs` [repo for the current size; the alternatives are general
  knowledge].
- **The dependency count may not fall.** The `datagokr` crate alone locks 55 packages for an HTTP client and an XML
  parser. A web server with TLS, a database driver and JWT could lock more than the 9 direct dependencies of
  `domain-api` imply [local, uncommitted for 55; the rest general]. Only a prototype with `cargo tree` can answer this.
- **Upgrade work moves, it does not disappear.** The in-progress Rust crates already hit a minimum Rust version of
  1.88 required by dependencies, a `ring` deprecation warning that had to be silenced, and a cooling-rule violation
  in a freshly locked `Cargo.lock` [local, uncommitted].
- **Rust does not remove logic or privacy bugs.** The first review of the `access-log-chain` crate failed on error
  messages that repeated input values. Memory safety and types help, but independent review is still needed
  [local, uncommitted].
- **Owner familiarity is unknown.** Long-term maintenance cost depends on it, and nothing in the repository says.

## 5. Options

| Option | What it means | Main prerequisite | Assessment |
|---|---|---|---|
| A. Stay on TypeScript | Keep the stack, keep upgrading it | none | The default. No driver for change was found |
| B. Port `policy-compiler` only | A Rust `policyctl` that reproduces the generated files byte for byte | Decide how the overview-policy generator is handled (emit JSON for the TS generator, or port it) | The cheapest and best-checked first step, if the owner wants Rust in the gates |
| C. Port `domain-api` step by step | A new ADR superseding ADR-0002, then one adapter or route group at a time behind the same OpenAPI document | A named motive, a measured prototype, an OpenAPI comparison test and a type-generation step for the web | Only with a concrete driver |
| D. Port everything | All three packages | All of C, plus a decision about the web | Not recommended; the web gains nothing |

## 6. How to decide (not done)

No prototype was built. If the owner wants evidence, the smallest useful experiment is a vertical slice of
`domain-api`: the health route plus Keycloak JWT verification, built in a scratch directory outside the repository
tree. Compare it with the TypeScript version on:

1. number of locked packages (`cargo tree`) against the npm closure of the same routes;
2. runtime image size and resident memory under the same request load;
3. clean build time and incremental build time;
4. whether the OpenAPI document for those routes is identical to the current one;
5. how the unchanged web would consume the generated types.

If the numbers do not support the owner's stated motive (smaller image, supply chain, one language), option A stands.

## 7. Owner decisions (not made)

| ID | Decision | Notes |
|---|---|---|
| OD-RUST-1 | Is there a concrete motive for converting (image size, supply chain, language unification, something else)? | Without one, option A |
| OD-RUST-2 | Is Rust maintenance acceptable for the owner's long-term plans? | Familiarity is unknown |
| OD-RUST-3 | Approve option B? | It replaces the compiler the platform gates call. Needs a decision on the generator coupling in [section 2](#2-what-is-there-today-repo) |
| OD-RUST-4 | Approve a new ADR superseding ADR-0002 for option C? | A backend technology and public API change is a design change (`manager/AGENTS.md`) |
| OD-RUST-5 | Which Cargo gates are required first? | Vulnerability scan, quarantine ecosystem `cargo`, SBOM and license coverage for `Cargo.lock` |
| OD-RUST-6 | Timing | The assessment recommends finishing the v0.3.0 refresh on TypeScript first |

## 8. What this assessment did not do

It did not read the route handlers, the adapters or the tests beyond file counts, and it did not read the overview
policy generator in full. It built nothing, measured nothing except the one `kubectl top` sample, and checked no
crate version for the Rust alternatives it mentions. The statements tagged **[general]** are engineering knowledge, not
results from this repository.

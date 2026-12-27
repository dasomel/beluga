# ADR-0015: Governance and data-test results in the Manager catalog

English | [한국어](0015-manager-catalog-governance-and-quality-ko.md)

- Status: Accepted
- Date: 2026-12-25
- Owner: dasomel (owner decision 2026-12-25: show both in the Manager; allow one read grant)

## Context

The deployed Manager catalog reads names only ([ADR-0010](0010-manager-lakekeeper-read-identity.md) D-MCAT-6). Owner,
classification, freshness target, lineage and column descriptions exist in `policies/data-standards.yaml`, and dbt stores
each test result in `gold_shop.dbt_run_audit` ([ADR-0007](0007-dbt-core-transformation-layer.md)). OpenMetadata is disabled
for lack of memory in the 32 GB profile.

## Decisions

### D-DQC-1: Declared information is a build-time projection

The registry is compiled into the Manager API image and returned as `governance` with `basis: "declared"`. Every
authenticated Manager user sees it, including column names and descriptions of PII tables; it holds no row values and the
source file is already in the public repository. D-MCAT-6 still applies to live catalog metadata.
Cost: a registry change shows only after an image build. Escape hatch: a runtime reader of the registry.

### D-DQC-2: Test results use their own read identity

A dedicated service account reads `gold_shop.dbt_run_audit` and nothing else. The query-history identity
([ADR-0012](0012-manager-trino-query-history-identity.md)) keeps having no grant, so a leak of either credential does not
widen the other. The table holds test names, status and counts, not row values. Ships behind a chart toggle, off by
default until the Manager image that supports it is pinned.
Cost: one more client, LDAP user and group. Escape hatch: turn the toggle off, then retire the identity.

### D-DQC-3: "Passed" needs evidence

The state is `pass` only when every test expected from the dbt project is in the latest run, passed, and the run is
recent enough. Otherwise it is `fail` or `unknown` with a reason. An unreachable Trino gives `unknown` and never fails the
catalog page.
Cost: adding a dbt test shows `unknown` until the matching dbt and Manager images both run. Escape hatch: none intended.

## Consequences

OpenMetadata stays the option for search, glossary and sharing requests (#81, #85 stay open). Owner and classification
remain authoritative in Git; the Manager only displays them.

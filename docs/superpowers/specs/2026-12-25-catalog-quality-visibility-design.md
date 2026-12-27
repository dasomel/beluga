# Catalog and data-quality visibility in Beluga Manager

Owner approval: 2026-12-25 ("둘 다 승인": approach A, and the read grant for slice 2). Refs #81, #85.

## Why

dbt runs 13 data tests every day and stores the results, and `policies/data-standards.yaml` declares owner,
classification, freshness target and lineage. A person looking at a table in the Manager sees none of it: the deployed
catalog reader returns names only (ADR-0010 D-MCAT-6).

## Goal

For a table in the Data Catalog, show who owns it, what it is, where it comes from, what it feeds, and whether its last
data tests passed.

Non-goals: reading customer data, new quality rules or thresholds, sharing requests, search, OpenMetadata. #81 and #85
stay open. Must not happen: a missing, old or partial result shown as "passed", or a declared value shown as measured.

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Show existing declarations and dbt results in the Manager | No new server; we own a small API and UI |
| B | Enable OpenMetadata | Most features; disabled because the 32 GB profile has no memory for it |
| C | Grafana only | Smallest; cannot show owner, lineage and columns next to the table |

## Slice 1: declared information (no new permission)

- A build-time generator projects the registry into the API image, like `generate:overview-policy`; a drift test gates it.
- `GET /api/v1/data-assets/{id}` gains optional `governance` with `basis: "declared"`: owner, steward, classification,
  description, retention, freshness target, columns, and transitive upstream/downstream nodes with their distance.
- The field is absent when the table is not in the registry; the UI then says that nothing is declared.

## Slice 2: last test results (approved read grant)

- A new service identity reads one table, `gold_shop.dbt_run_audit`. It holds test names, status and counts, no row values.
- The generator also lists the dbt tests expected per table, from `dbt/models/**/schema.yml` and `dbt/tests/*.sql`.
- The detail gains optional `quality` with `basis: "measured"`: run time, revision, and one entry per expected test.
- State is `pass` only if every expected test is in the latest run with status `pass` and the run is within the freshness
  target plus a grace of half of it. A failing test gives `fail`. Missing, old or unreadable results give `unknown` with a reason.
- An unreachable Trino never fails the catalog page.

Decisions and permissions: [ADR-0015](../../adr/0015-manager-catalog-governance-and-quality.md).

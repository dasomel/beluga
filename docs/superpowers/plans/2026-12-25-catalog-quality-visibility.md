# Catalog and Data-Quality Visibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show declared governance and the last dbt test results for a table in the Manager Data Catalog.

**Architecture:** A build-time projection of repository files, joined to the asset detail by a `DataAssetSource` decorator. Slice 2 adds a Trino read of one audit table under its own identity.

**Tech Stack:** TypeScript, zod-openapi/Hono, React, vitest, Helm, OPA (generated).

**Spec:** [design](../specs/2026-12-25-catalog-quality-visibility-design.md), [ADR-0015](../../adr/0015-manager-catalog-governance-and-quality.md)

## Global Constraints

- `basis` is always `declared` or `measured`; never mix the two.
- `pass` needs positive evidence for every expected test; anything else is `fail` or `unknown`.
- The reader identity gets `select` on `gold_shop.dbt_run_audit` and nothing else.
- UI text exists in Korean and English. Generated files are never edited by hand.

## Review Focus

- A table with no registry entry (for example `dbt_run_audit`): says "nothing declared", no error. (Task 1, 2)
- The same table name in another catalog must not inherit the declaration. (Task 1)
- A latest run that contains only some expected tests: `unknown`. (Task 3)
- A run that stopped days ago with all tests passing: `unknown`, not `pass`. (Task 3)
- Trino down or slow: the detail page still opens. (Task 3)

### Task 1: Declared governance in the API (PR 1)

**Files:** create `manager/scripts/generate-data-standards.ts`, `manager/packages/domain-api/src/adapters/dataStandards.generated.ts`, `manager/packages/domain-api/src/adapters/declaredGovernance.ts`; modify `schema/dataAsset.ts`, `schema/index.ts`, `routes/dataAssets.ts`; test `manager/tests/data-standards-drift.test.ts`, `packages/domain-api/tests/declared-governance.test.ts`.

**Produces:** `DataAssetGovernance`; `declaredGovernance: Readonly<Record<string, DataAssetGovernance>>` keyed by `<catalog>.<schema>.<table>`; `withDeclaredGovernance(source: DataAssetSource, declared?): DataAssetSource`.

- [ ] Tests: generated module equals the generator output; lineage of `iceberg.gold_shop.daily_revenue` upstream includes `iceberg.silver_shop.orders` at distance 1 and `postgres.public.orders` at the greatest distance; an unknown parent id throws; another catalog gets no `governance`.
- [ ] Implement, run `npx vitest run`, commit.

### Task 2: Catalog UI (PR 1)

**Files:** create `manager/packages/web/src/components/AssetGovernancePanel.tsx` and its test; modify `views/DataCatalogView.tsx`, `i18n/translations.ts`.

- [ ] Tests: owner, classification, freshness, lineage steps and columns render; the "declared" label renders; a missing `governance` renders the empty message; both locales.
- [ ] Implement, `npm run typecheck && npx vitest run && npm run build`, commit.

### Task 3: Measured quality in the API and UI (PR 2)

**Files:** extend the generator with expected tests; create `adapters/upstream/trinoStatement.ts`, `adapters/upstream/dbtQuality.ts`; modify `adapters/upstream/config.ts`, `schema/dataAsset.ts`, the UI panel; tests beside each.

- [ ] Tests: pass, fail, missing test, stale run, no run, upstream error, `dbtQuality` never throws.
- [ ] Implement, commit.

### Task 4: Reader identity and grant (PR 2, high risk: separate opus review)

**Files:** `policies/{roles,groups,resources}.yaml` and regenerated artefacts, LDAP user, Keycloak client, bootstrap secret, chart toggle (default off), render tests, access inventory docs.

- [ ] Tests: OPA allows select on the audit table only; denies `lake.orders`, `lake.customers`, `gold_shop.daily_revenue`, and any write.
- [ ] Implement, commit.

### Task 5: Rollout (PR 3)

- [ ] Pin the new Manager images, turn the toggle on, check live: the API, the page, and a denied query under the reader identity.

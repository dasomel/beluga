# Architecture Decision Records (ADR)

English | [한국어](README-ko.md)

This directory records durable, cross-cutting architecture decisions made for the
Beluga project, per the
[OpenForge Decision Management Standard](https://github.com/dasomel/openforge/blob/main/docs/decision-management.md).
Day-to-day operational failures and their root causes belong in
[docs/mistakes-log.md](../mistakes-log.md), not here — ADRs record **why** a durable
choice was made; the mistakes log records **why something broke** and how it was fixed.

## Index

| ADR | Title | Status | Date |
|---|---|---|---|
| [ADR-0001](0001-vagrant-k3s-gitops-platform-architecture.md) | Vagrant + k3s + ArgoCD GitOps platform architecture | Accepted | 2026-08-09 |
| [ADR-0002](0002-bootstrap-time-random-credential-generation.md) | Bootstrap-time random credential generation | Accepted | 2026-08-10 |
| [ADR-0003](0003-beluga-data-platform-plane.md) | Beluga is the data-platform plane | Accepted | 2026-10-02 |
| [ADR-0004](0004-duckdb-complementary-analytics-engine.md) | DuckDB as a complementary lightweight analytics engine | Accepted | 2026-10-07 |
| [ADR-0005](0005-consolidate-beluga-manager-into-monorepo.md) | Consolidate beluga-manager into the beluga monorepo | Accepted | 2026-10-15 |
| [ADR-0006](0006-gateway-sso-oidc-architecture.md) | Unified SSO/OIDC Architecture via Keycloak and APISIX Gateway | Accepted | 2026-10-16 |
| [ADR-0007](0007-dbt-core-transformation-layer.md) | dbt Core as the governed SQL transformation layer | Accepted | 2026-11-10 |
| [ADR-0008](0008-iceberg-maintenance-service-identity.md) | Dedicated Iceberg maintenance service identity | Accepted | 2026-11-10 |
| [ADR-0010](0010-manager-lakekeeper-read-identity.md) | Manager Lakekeeper read identity | Accepted | 2026-11-12 |
| [ADR-0011](0011-alerting-vmalert-alertmanager.md) | vmalert and Alertmanager for storage/CDC alerts | Accepted | 2026-11-13 |
| [ADR-0012](0012-manager-trino-query-history-identity.md) | Manager Trino query-history identity | Accepted | 2026-11-28 |
| [ADR-0013](0013-postgres-db-roles-epilogue-ownership.md) | Ownership of the hand-maintained db-roles.sql epilogue | Accepted | 2026-12-04 |
| [ADR-0014](0014-kubernetes-security-baseline.md) | Kubernetes security baseline: per-namespace policy, Cilium CRDs and staging | Proposed | 2026-12-04 |
| [ADR-0015](0015-manager-catalog-governance-and-quality.md) | Governance and data-test results in the Manager catalog | Accepted | 2026-12-25 |
| [ADR-0016](0016-central-audit-log-store.md) | Central audit log store (VictoriaLogs and Fluent Bit) | Accepted | 2026-12-27 |
| [ADR-0017](0017-k3s-embedded-etcd.md) | Embedded etcd as the k3s datastore | Accepted | 2026-12-28 |

## When to add an ADR

Per the standard, evaluate a new ADR when a change affects architecture or a layer
boundary, changes trust/access/secret/release boundaries, or deliberately chooses among
credible alternatives with meaningful trade-offs. Routine implementation work fully
determined by an already-accepted decision does not need a new ADR.

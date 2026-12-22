# Source registration preflight — shop CDC (#71 slice)

`shop/shop-cdc.json` is the executable example for the existing PostgreSQL source.
JSON keeps the manifest readable with Python's standard library (the validator
also needs PyYAML from `requirements-ci.txt` to read the governance registry);
this is a scoped implementation of the registration proposal in
[source onboarding and intake](../docs/source-onboarding-and-intake.md), not its
complete schema or a new deployment input.

Run from the repository root (also run by `make validate`):

```sh
python3 scripts/ci/check-source-onboarding.py
python3 tests/test_source_onboarding.py
```

The manifest records source identity, owner, class/mode, database, topic prefix,
freshness/retention targets, source/table/column classifications and key fields.
Values follow [data standards](../docs/data-standards.md) (#33): `internal` or
`pii`; source/table classifications must cover their PII children. Duration
targets accept positive `PnD` or `PTnH/M/S` only.

### Registry parity

[`policies/data-standards.yaml`](../policies/data-standards.yaml) is the
authority; the manifest must agree with it. Every manifest table
`<schema>.<table>` needs the registry entry `postgres.<schema>.<table>` (the
prefix belongs to this PostgreSQL adapter), whose `source` is the checked DDL
file and whose `ddl_object` is that table. Preflight compares:

| Registry | Manifest |
|---|---|
| `metadata.owner` | `owner` (source level) |
| `metadata.steward` | `steward` (optional source level; compared only when declared) |
| `metadata.classification` | `tables.<name>.classification` |
| `metadata.retention`, `metadata.freshness` | `tables.<name>.retention`/`freshness` if declared, else the source-level value |
| `columns` names | `tables.<name>.columns` names (exact set) |
| `columns.<column>.classification` | the same column's value |

The source-level `retention` and `freshness` are the default targets for the
source's tables. A table that differs must say so in its own entry
(`public.cdc_heartbeat` declares `P1D` and `PT10S`). Durations are compared as
written. A missing, unreadable or malformed registry fails, and `version` must be
the integer `1`.

The reverse direction is checked too: a `postgres.*` registry entry whose `source`
is the checked DDL file must be declared by the manifest (and therefore captured
by `table.include.list`). Not covered: `postgres.*` entries naming another
`source`, and non-PostgreSQL entries (Iceberg datasets). The check says nothing about a runtime catalog or physical enforcement of either target.

Preflight reads the **actual** JSON heredoc and PUT connector name in
`gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml`. Tables and topic prefix
must match exactly (table order is ignored). Default Debezium record keys come
from inline primary keys in `gitops/charts/beluga-data/files/shop-schema.sql`;
the manifest must match those keys and classify every selected DDL column.
Missing files/fields, unknown fields/classifications, duplicate JSON keys, key overrides,
transforms and unsupported DDL/heredoc forms fail with exit 1. Exit 0 means a
static contract match. Registry mismatch cases are in
`tests/test_source_onboarding.py`. Bad-case fixtures apply mutations to the good manifest
or actual repository inputs; every case must exit 1 with its expected diagnostic.

The manifest contains no credentials. The existing registration Job obtains its
password from `postgres-admin-credential/password` via `PGPASSWORD`; its current
admin user and injection mechanism are unchanged and are not security-certified
by this check. Secrets must remain in the governed Kubernetes Secret path, never
in a registration manifest. This slice does not validate credential privileges,
rotation, or live connectivity.

Update the manifest with reviewed connector/DDL/registry changes and rerun preflight.
This adapter supports only shop PostgreSQL CDC; adding a source requires its own
adapter and fixtures. It does not create Bronze datasets, add ingestion metadata,
publish lineage (#19), enforce quality (#20) or PII lifecycle (#30), implement
replay/backfill, or complete the heterogeneous framework (#71). The existing
Silver-like pipeline remains as described in [Medallion architecture](../docs/medallion-architecture.md)
(#70); ownership here is visible in Git only.

# ADR-0010: Domain API Versioning — Breaking Changes Go to /api/v2

- **Status**: Accepted
- **Date**: 2026-12-28
- **Issue**: #251
- **Related**: [ADR-0002](0002-backend-api-technology.md) (Domain API, Hono + `@hono/zod-openapi`), [ADR-0004](0004-hierarchical-data-asset-api.md) D6 (replaced for future changes).
- **Decider**: dasomel

## Context

The Domain API had no written versioning policy and no comparison with a previous revision. A response field that no test and no caller reads could be removed without any check failing. ADR-0004 D6 allowed changing `/api/v1` in place, for the Data Asset API only.

## Decision Drivers

- A consumer of `/api/v1` must not break because the Manager was upgraded.
- The rule must be checked by a machine, not only written down.
- Additive work must stay cheap.

## Considered Options

- **A. Change `/api/v1` in place** and ship the API and the console together (ADR-0004 D6).
- **B. Breaking changes go to `/api/v2`**, enforced by a diff of a committed OpenAPI snapshot.

## Decision Outcome

Option B. The owner decided two points on 2026-12-28:

1. A breaking change goes to `/api/v2`.
2. A new enum value is compatible.

**Everything else in this ADR, including the rest of the rule tables, is a default chosen here, not an owner decision.**

This replaces the "change in place" allowance of ADR-0004 D6 for future changes. Changes already shipped under D6 stay as they are.

### Rules for consumers

- Consumers must tolerate unknown enum values in responses.
- A field is removed only in `/api/v2`. Before that, `deprecated: true` marks it in `/api/v1`.

### Mechanism

- [`openapi.v1.json`](../../packages/domain-api/openapi.v1.json) is the committed snapshot of `GET /api/v1/openapi.json`. Regenerate it with `npm run generate:openapi` in `manager/`; a vitest test fails when it is stale.
- `scripts/ci/check-domain-api-compat.py` (repository root, run by `make validate`) compares the snapshot with the one at the fork point of `API_CONTRACT_BASE_REF`, or of `origin/main` when that variable is empty. With `API_CONTRACT_REQUIRE_BASE=1` a missing base ref fails. Exit code 1 means breaking changes, 2 means the comparison could not be made (any Git error included). The snapshot counts as a first introduction only when Git proves it is absent at the base. A run with no base variable and no `origin/main` makes no comparison and says so.
- The generator's shapes are normalised first: an `allOf` around one member that only adds annotations or marks a referenced schema nullable is read as that member; `null` is judged separately from the other types and values; a one-value `enum` (how `z.literal` is written) is treated as `const`.
- Every path that exists at the base is checked, including `/api/v2` paths once they are in the snapshot. New paths are free.
- A schema used by both a request and a response must satisfy the rules of both directions.

### Breaking changes

| Where | Breaking |
|---|---|
| Any | Removed path or method; changed `operationId`; changed security requirements or security scheme |
| Response | Removed status, media type or property; required property made optional; changed `type` or `format`; `null` newly allowed; changed `const` or one-value `enum`; an `enum` with none of its old values left; new `oneOf`/`anyOf` branch, including an enum/`const` branch where the old schema had no enum/`const` value; removed `enum` keyword; removed or loosened constraint or `pattern`; `additionalProperties` opened |
| Request (parameters and bodies) | Removed parameter, body property, media type, body or `oneOf`/`anyOf` branch; new required parameter, property or body; optional made required; changed `type` or `format`; removed enum value; new `enum`/`const` restriction or changed `const` or one-value `enum`; `null` no longer allowed; tightened or new `minLength`, `maxLength`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `minItems`, `maxItems`, `pattern` or `additionalProperties` restriction |
| Any other keyword | A changed value is reported as `unrecognised schema change` (fail closed) |

### Compatible changes

| Where | Compatible |
|---|---|
| Any | New path or method; `description`, `title`, `example`, `summary`, `tags`, `deprecated`, `info` changes |
| Response | New status or media type; new property, optional or required; new enum value, also as a new `oneOf`/`anyOf` branch beside existing enum/`const` values; removed enum value while another old value remains; removed `oneOf`/`anyOf` branch; added or tightened constraint |
| Request | New optional parameter or property; new media type; new enum value or `oneOf`/`anyOf` branch; required made optional; loosened or removed constraint |

The checker has no acknowledgement switch. A change it rejects goes to `/api/v2`; if it is wrong about a change, the checker itself has to be changed in review.

### What the gate cannot see

- A change of behaviour or meaning with an unchanged schema (for example a different unit, sort order, default filter or validation done in code).
- Endpoints and responses that the OpenAPI document does not describe.
- Anything on a run without a base: a push to `main` compares the snapshot with itself, so the gate is effective on pull requests.

### Not decided

- How long `/api/v1` is supported after `/api/v2` exists.
- When `info.version` is raised.

## Consequences

- An intended breaking change, including a security tightening or a bug fix in the contract, needs `/api/v2` or a reviewed change to the gate.
- Every API change shows up as a snapshot diff in review.
- Gap: the web console does not yet tolerate unknown values everywhere. An unknown `HealthStatus` or event/alert severity selects no icon component, which by reading the code would break rendering, and no error boundary covers those views. Several labels would be empty.

## Open Questions

- The `/api/v1` support window (above).

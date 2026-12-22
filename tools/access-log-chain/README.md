# access-log-chain

Reference implementation of the Beluga privileged-access record format and its
tamper-evident SHA-256 hash chain (issue [#44](https://github.com/dasomel/beluga/issues/44)).
Library plus the CLI `access-log-chain`.

**Status:** reference implementation only. Nothing in the platform writes these
records yet: no Trino event listener, pgaudit, Kubernetes audit or Keycloak
listener feeds it. The open owner decisions are the log store (D4 of
[`docs/privileged-access-logging.md`](../../docs/privileged-access-logging.md), D3/D5 of
[`docs/audit-retention.md`](../../docs/audit-retention.md)), retention (privileged-access D1,
audit-retention D1) and the custody of a manifest signing key (audit-retention D4).

The record schema and chain are ported from `EgovAccessLogRecord` and
`EgovAccessLogIntegrityChainer` of
[dasomel/egovframe-boot-starter-access-log](https://github.com/dasomel/egovframe-boot-starter-access-log)
(Apache-2.0, read at `b9b83d4`), merged with section 4.1 of the privileged-access
document. The deviations are listed below.

## Record

One JSON object per line (JSONL); arrays are not accepted. Unknown fields and
duplicate keys are rejected.

| Field | Required | Meaning (접속기록) |
|---|---|---|
| `actor_id` | yes | who acted (처리자/접속자) |
| `auth_method` | yes | how the actor authenticated (`oidc`, `kubeconfig-client-cert`, ...) |
| `accessed_at` | yes | when (처리일시); exactly `YYYY-MM-DDTHH:MM:SS[.f]Z`: UTC, upper-case `T` and `Z`, 1 to 9 fractional digits, year 0001-9999; offsets (also `+00:00`), local times, invalid dates and leap seconds (`:60`) are rejected |
| `client_addr` | no | source address or host (접속지) |
| `target_system` | yes | system accessed (`trino`, `postgres`, `kubernetes`, `keycloak`, ...) |
| `target_object` | yes | object in that system (table, resource, realm, route) |
| `subject_id` | no | data subject (정보주체) or a dataset-level subject; for Trino it is coarse (a table or dataset), not a person |
| `task` | yes | purpose of the work (수행업무) |
| `action` | yes | the action (`SELECT`, `UPDATE_USER`, `get`, ...) |
| `outcome` | yes | `success`, `denied` or `error` |
| `correlation_id` | no | id propagated across gateway, application and database where possible |
| `prev_hash` | chained only | `record_hash` of the previous record; genesis is 64 zeros |
| `record_hash` | chained only | lowercase hex SHA-256 of the canonical encoding |

Required strings must be non-empty. An absent optional field is omitted or
`null`, never `""`. There is no dedicated payload field, but the string fields
are free text and their content is **not checked**: keeping request bodies, row
values, SQL bind parameters, Secret contents and data classified `pii` in
[`policies/data-standards.yaml`](../../policies/data-standards.yaml) out of them
is the producer's responsibility. `subject_id` is an identifier, ideally a
dataset or a pseudonymous key.

`actor_id` and `client_addr` are themselves personal data. They are part of the
hash, so erasing or rewriting them later breaks the chain.

## Canonical encoding and hash

```
record_hash = lowercase_hex(SHA-256(E("beluga-access-log-chain/v1") || E(prev_hash)
              || E(actor_id) || E(auth_method) || E(accessed_at) || E?(client_addr)
              || E(target_system) || E(target_object) || E?(subject_id) || E(task)
              || E(action) || E(outcome) || E?(correlation_id)))
E(s)        = 0x01 || u32 big-endian byte length of UTF-8(s) || UTF-8(s)
E?(absent)  = 0x00
```

Strings are hashed exactly as written (no Unicode normalisation, no timestamp
re-formatting). The chain hashes **field values, not file bytes**: JSON key order,
whitespace, escapes and line endings (CRLF) can change without breaking the
chain. Only the manifest `sha256` binds the exact bytes of a segment file.

The golden vector in [`tests/fixtures/golden/`](tests/fixtures/golden)
(`records.jsonl` → `chained.jsonl`, `manifest.json`, and `record0.canonical.hex`, the
encoded bytes of the first record) is checked by the Rust tests and,
independently of the Rust code, by the stdlib-only
[`tests/golden_check.py`](tests/golden_check.py)
(`python3 -I tools/access-log-chain/tests/golden_check.py`). Other readers
(TypeScript, Python) should reproduce it byte for byte.

## CLI

Run from `tools/`.

```bash
cargo run -p access-log-chain -- append   [--prev HASH] records.jsonl > segment.jsonl   # chain unchained records
cargo run -p access-log-chain -- manifest [--prev HASH] segment.jsonl > segment.manifest.json
cargo run -p access-log-chain -- verify   [--prev HASH] [--manifest segment.manifest.json] [--allow-empty] segment.jsonl
```

`-` reads stdin. `--prev` is the start anchor (default genesis): to continue a
chain, pass the previous segment's `last_record_hash`. `append` refuses records
that already carry hashes. An empty segment fails (`empty_segment`) unless
`verify --allow-empty` is given; `manifest` always refuses one. A line may hold at
most 65536 bytes (a trailing `\r` counts), and `append` rejects a record whose
chained line would be longer. `verify` prints a JSON report; on failure it names the first
broken 0-based `index` (and 1-based `line`), the JSON `column` where known, the
schema `field` where known, and a `reason`:

| reason | cause |
|---|---|
| `record_hash_mismatch` | the record was modified |
| `prev_hash_mismatch` | a record was deleted, inserted or reordered before this point, or the segment starts at the wrong anchor |
| `malformed` | not JSON, unknown/missing field, wrong type, duplicate key, blank line, not UTF-8, line over 65536 bytes, malformed manifest |
| `invalid_field` | empty string, bad timestamp, `outcome` not allowed, hash not 64 lowercase hex |
| `manifest_mismatch` (`index` null) | count, first/last hash, time range, file SHA-256 or format differs from the manifest (for example a truncated tail), or `--prev` contradicts the manifest |
| `empty_segment` (`index` null) | no records and no `--allow-empty` |

Exit codes: 0 ok, 1 record, segment or manifest failure, 2 usage or I/O error.

**Error output never repeats input values**, on stdout or stderr: `detail` is a
fixed message and `field` is only ever a schema field name. serde_json error
text is mapped to a category and never passed through, and an unknown key is
reported as "unknown field" without the key, because a key can itself hold
personal data. Tests feed a resident-registration-number-shaped value into every
error path and assert it never appears in the output.

The manifest (`beluga-access-log-segment-manifest/v1`) carries `start_prev_hash`,
`record_count`, `first_record_hash`, `last_record_hash`, `min_accessed_at`,
`max_accessed_at` (by instant, not record order) and the `sha256` of the segment
file. It is only partially aligned with the per-segment design of
`docs/audit-retention.md` section 4.3: there is no sequence number, no hash of the
previous manifest (manifest chaining) and no signature. Signing is out of scope
because signing-key custody is an owner decision (audit-retention D4).

## Limits

- **A wholesale rewrite is not detectable from the segment alone.** Whoever can
  rewrite the whole file can recompute every hash. Detection needs an external
  anchor: the manifest (or at least `last_record_hash`) stored where the writer
  cannot change it, or signed with a key the writer does not hold. Where it is
  stored and who holds that key are owner decisions (privileged-access D4,
  audit-retention D3, D4 and D5). The same holds for rewriting any suffix of a
  segment: without an anchor, records from any point on can be replaced and
  rehashed.
- **Whole segments are not tracked.** Deleting a segment together with its
  manifest, or swapping in another self-consistent pair, is not detected unless
  the reader checks anchors across segments (each `start_prev_hash` against the
  previous segment's `last_record_hash`, and the newest hash against a copy kept
  elsewhere). This crate does not do that.
- **A truncated tail is not detectable without the manifest.** `verify` without
  `--manifest` reports `tail_truncation_detectable: false`.
- **Byte-level changes that keep field values** (reformatting, CRLF) are only
  caught by the manifest `sha256`.
- **Single serialised writer.** Each record depends on the previous hash, so
  concurrent writers fork the chain. The Java starter reads `lastHash()` and
  inserts without a lock, which can fork under concurrency; a capture pipeline
  must serialise appends (one writer per chain, or one chain per source).
- Timestamps are not required to be monotonic: records are chained in write
  order, and clock skew is a time-synchronisation concern (#45).
- This proves integrity of what was written, not that every privileged action
  was captured; capture coverage is the job of the per-system mechanisms (4.2).

## Deviations from the Java starter

| Java (`EgovAccessLogIntegrityChainer`) | Here | Why |
|---|---|---|
| `SHA-256(previousHash + a\|b\|c...)` | length-prefixed, versioned encoding | the `\|` join is ambiguous: `subject_id="member-1\|회원정보", task="조회"` and `subject_id="member-1", task="회원정보\|조회"` produce the same string and hash (regression test `pipe_in_field_collides_under_java_join_but_not_here`) |
| `null` and `""` hash the same | absent is `0x00`, `""` is rejected | removes the second ambiguity |
| genesis `previousHash` is `null`/`""` | 64 zeros | every `prev_hash` has one shape |
| `Instant.toString()` (any instant) | RFC 3339 `Z` string validated and hashed as written | Beluga time rule (4.1, time document); no re-formatting step between writer and verifier |
| `SUCCESS`/`FAILURE` | `success`/`denied`/`error` | Beluga 4.1 separates authorisation denials from errors |
| `targetMethod` | `target_system` + `target_object` + `action` + `auth_method` + `correlation_id` | Beluga 4.1 fields; the platform logs systems, not Java methods |
| no verifier | `verify`, start anchors, segment manifest | the starter leaves verification to the caller |

## Development

The crate is a member of the `tools/` Cargo workspace (shared `Cargo.lock`, toolchain
pinned in `tools/rust-toolchain.toml`). From the repository root:

```bash
make tools-check   # fmt, clippy -D warnings, tests, dependency licence allow-list, golden check
python3 -I tools/access-log-chain/tests/golden_check.py   # independent golden-vector check alone
```

`make tools-check` runs in the CI job `tools`; it is not part of `make validate`.

Direct dependencies: `serde`, `serde_json`, `sha2`, `time` (parsing only), all
MIT OR Apache-2.0. The workspace licence gate
([`tools/datagokr/tests/dependency_licenses.rs`](../datagokr/tests/dependency_licenses.rs))
checks every package in `tools/Cargo.lock`.

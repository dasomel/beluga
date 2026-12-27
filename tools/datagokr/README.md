# datagokr

A Rust library and CLI for data.go.kr (공공데이터포털) Open APIs, for Issue #77 (external API
connector framework). It ports the response handling of
[dasomel/egovframe-boot-starter-opendata](https://github.com/dasomel/egovframe-boot-starter-opendata)
(Apache-2.0) and covers gaps in that starter and in `scripts/api_extract.py`.

Status: offline evidence only. No test calls data.go.kr. Live use waits on owner decisions; see
"Not done" below.

## What it does

| Area | Behaviour |
|---|---|
| Envelopes | JSON and XML. Reads `response.header.resultCode/resultMsg` and `response.body.numOfRows/pageNo/totalCount` (the `response` wrapper is optional). Also reads the XML `OpenAPI_ServiceResponse/cmmMsgHeader` service-error envelope (`returnReasonCode`, `returnAuthMsg`, `errMsg`), which the portal returns even when JSON was requested. |
| Items | Like `EgovOpenApiItemsNormalizer`: an `item` array, a single `item` object (the portal's single-result quirk), a bare `items` array, `""`, or missing. Stricter than Java: a non-empty string or an item that is not an object is quarantined. XML values are always strings. |
| XML safety | quick-xml without DTD support. A `DOCTYPE` is refused, so there is no XXE and no entity expansion. Only the five predefined entities and character references are resolved, and a character reference to a character XML 1.0 forbids (`&#0;`, other C0 controls, U+FFFE/U+FFFF) is refused (`xml_invalid_char`). The XML must be UTF-8, and nesting is capped at 64 levels. |
| Size limits | Per page: at most `--max-items-per-page` items (default 10,000; `too_many_items`), at most `max(500,000, 50 x items)` nodes (XML elements or JSON values) and `4 x items + 64` containers (JSON objects and arrays, XML elements with children); over a limit is `too_many_nodes`. Both are quarantined. JSON is pre-scanned and XML is counted while streaming, so the tree is never built for an oversized body. `--rows` must not exceed the item cap. |
| Classification | `src/result_code.rs` documents each code. Ok: `00`. Retryable: `04`, `05`, `22`, and HTTP 429 and 5xx. Quarantine: `03` NODATA, a missing result code, and any 2xx body that is not an envelope. Fail: all other codes, unknown codes, and other non-2xx statuses. `000` (sent by some newer data.go.kr APIs) is an unknown code and fails, as in Java. |
| Pagination | `PagePlan` computes `ceil(totalCount / numOfRows)` pages and fails with `max_pages_exceeded` when there are more pages than `--max-pages`. It never truncates. The plan uses the `numOfRows` the server reports on page 1 (when it differs from `--rows`, for example because the server caps the page size, that is logged, not quarantined). The run is quarantined when a later page reports another `numOfRows` (`num_of_rows_changed`), `totalCount` changes, a page echoes the wrong `pageNo`, a page has the wrong item count, or the final count does not match. |
| Rate limit | A token bucket (GCRA) with `--rate` requests per second and `--burst`, timed by an injected clock. |
| Retries and deadlines | Up to `--max-retries` retries (default 3), with exponential backoff from 200 ms (as in Java) and no jitter. `Retry-After` in seconds is a lower bound, and a value above 60 s stops the run. `--timeout-secs` bounds one attempt. `--deadline-secs` bounds the whole run, so each attempt gets at most the time that remains. A run never sleeps past the deadline. TLS errors are not retried. |
| Transport | ureq with rustls (ring provider) and the OS trust store (`rustls-native-certs`). It uses no OpenSSL (ring compiles its own C and assembly through `cc`; no CMake). It ignores `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY` (no proxy support; a proxy would be a new explicit option). It follows no redirects, does no gzip decoding, caps the body at `--max-body-bytes` (default 8 MiB) and requires `https`. Plain `http` is allowed only with `--allow-plaintext-loopback` and a loopback host, for the offline tests. |

## The service key

- The key is read from `--service-key-env NAME` (default `DATAGOKR_SERVICE_KEY`) or from
  `--service-key-file PATH`, for example a mounted Kubernetes Secret. Surrounding whitespace,
  such as a trailing newline, is trimmed. The key is never read from argv: `--service-key...`, a
  `--param` with a credential-like name, and an endpoint with a query string are all refused,
  and the error does not echo the value.
- The portal issues an "Encoding" key (`%2B %2F %3D`) and a "Decoding" key (`+ / =`).
  `--service-key-form auto|encoded|decoded` (default `auto`) treats a key that contains `%` as
  encoded. The key is stored decoded and percent-encoded exactly once on the wire. A key that is
  still encoded after one decode is refused as double-encoded. The portal reports a
  double-encoded key as code 30.
- `ServiceKey` has no `Display`, and its `Debug` prints `ServiceKey(REDACTED)`. Logged URLs carry
  `serviceKey=REDACTED`. Every log line, the summary and any quarantined body are also scrubbed.
  The scrubber matches the whole key where each character may appear as itself (the key's own
  letters are case-sensitive), as `%HH` with either hex case, double-encoded as `%25HH`, and
  additionally `/` as the JSON escape `\/` and `+` as a space; the spellings may be mixed.
  It does NOT recognise JSON `\uXXXX` escapes, HTML entities, triple encoding, other
  transformations or partial keys. Tests build these spellings by hand and check the error
  strings, the `Debug` output, the logged URLs, the CLI output and quarantined bodies.
- Zeroization covers only `ServiceKey`'s own decoded copy (wiped on drop); the temporary copies
  made while loading it from the environment or a file are wiped too. Not wiped: the wire URL
  strings built for each request, ureq's and rustls' request buffers, the process environment
  variable itself and anything the OS or allocator keeps. Treat process memory and core dumps
  as containing the key.

## CLI

```sh
export DATAGOKR_SERVICE_KEY=...            # or --service-key-file /var/run/secrets/datagokr/serviceKey
datagokr fetch --endpoint https://apis.data.go.kr/<org>/<service>/<operation> \
  --param _type=json --param <name>=<value> --rows 100 --max-pages 1000 \
  --timeout-secs 10 --deadline-secs 300 --rate 5 --quarantine-dir ./quarantine \
  --out items.ndjson
datagokr parse saved-response.json saved-error.xml --out items.ndjson   # offline
```

`fetch` writes one JSON object per line. The output goes to a temp file next to `<out>`, created
with `O_EXCL` (`create_new`) under an unpredictable name (`.<name>.<random>.partial`, so a planted
file or symlink cannot redirect the write), fsynced and renamed over `<out>` only after a complete
run; the directory is then fsynced where the platform allows it. A failed or quarantined run
removes the temp file and leaves no output. Quarantined bodies are written the same way. A summary JSON line
goes to stdout, and one redacted line per attempt goes to stderr. `parse` prints one summary
line per file and writes `--out` only when every file is Ok.

Exit codes: 0 complete, 1 failed, 2 usage or configuration error, 3 quarantined.

## Memory

Measured on macOS (release build, peak RSS, 2026-12-21) with `datagokr parse` and adversarial
bodies: 10,000 items x 48 fields (12.8 MB XML) 84 MiB; 10,000 x 48 fields JSON (4.6 MB) 70 MiB;
an 8 MiB JSON string 37 MiB; 200,000 tiny XML items and 1.1 M tiny JSON objects are refused early
at 16 and 13 MiB (before the limits, 200k XML items took about 300 MB and 1.1 M JSON objects about
800 MB). `fetch` holds one page at a time (bodies are capped at `--max-body-bytes`, 8 MiB). With
the default limits, give the runner pod a memory limit of at least 256 MiB (request 128 MiB);
raise it with `--max-items-per-page` or `--max-body-bytes`. `parse` keeps the items of all
files in memory and has no body cap, so use it on bounded saved responses.

## Dependency cooling (D4)

Every package in `tools/Cargo.lock` was published at least 14 days before the check. Checked
2026-12-21 against the crates.io API (`GET https://crates.io/api/v1/crates/<name>/<version>`,
field `version.created_at`, one request per second), cutoff: created before
2026-12-07T00:00:00Z. Youngest at the check: `serde_json` 1.0.156 (2026-12-06, 14.2 days);
oldest: `untrusted` 0.9.0 (2021-07-13). To meet the cutoff, `quick-xml` was lowered to 0.42.0
(direct requirement `0.42`) and `rustls` 0.23.48, `serde`/`serde_core`/`serde_derive` 1.0.228,
`serde_json` 1.0.156, `libc` 0.2.191, `cc` 1.13.0, `find-msvc-tools` 0.1.17 and `schannel` 0.1.30
were locked with `cargo update --precise`. Highest `rust-version` in the graph: 1.86, below the
pinned 1.100.1. The check is manual (it needs network access); repeat it whenever the lock changes.
Checked again on 2026-12-27 for the one package that changed: `rustls` 0.23.49 (2026-12-11, 15 days).

## Build and test

`make tools-check` runs from the repository root and in the CI `tools` job. It runs
`cargo fetch --locked`, `cargo fmt --check`, `cargo clippy --all-targets -D warnings` and
`cargo test --locked --offline`. The toolchain is pinned in `tools/rust-toolchain.toml`. The
tests include:

- unit tests for each module;
- fixture tests on `tests/fixtures/` (each fixture must be listed);
- CLI tests against an in-process HTTP server on 127.0.0.1;
- `tests/dependency_licenses.rs`, which reads `cargo metadata --locked --offline` and fails on
  any package, for any target, whose SPDX license cannot be satisfied with MIT, Apache-2.0
  (optionally WITH LLVM-exception), BSD-2/3-Clause, ISC or Unicode-3.0.

## Differences from the Java starter

- It handles XML, including the `OpenAPI_ServiceResponse` error envelope. Java parses JSON only.
- It retries HTTP 429 and 5xx. Java looks only at result codes.
- `03` NODATA is quarantined, not just failed. A missing result code is quarantined, not mapped
  to UNKNOWN. `21` (key temporarily disabled) is a named failure. Java maps it to UNKNOWN.
- When `totalCount` is missing, Java falls back to the item count. Here that fallback is used
  only when the page is clearly the last one (fewer items than `numOfRows`). Otherwise the run
  is quarantined.
- The backoff has no jitter (Reactor's default adds 50%). It is bounded by a run deadline and
  honours `Retry-After`.
- Items stay JSON objects. There is no typed item binding; NDJSON is the output contract.

## Not done (owner decisions)

- Egress: no NetworkPolicy allows `apis.data.go.kr`. Opening it is an egress change.
- The credential: there is no Secret, rotation or Vault wiring. The CLI only reads an env var
  or a file.
- The runner: there is no container image and no Airflow DAG or `KubernetesPodOperator` wiring
  (OD-INT-3).
- Bronze: nothing lands in Bronze, and no intake run record is written. The run-record contract
  (`contracts/intake/run-record.schema.json`) needs `received_count` committed on the platform
  and snapshot ids, which an extractor cannot know. Emitting run records is left to the runner
  that lands the data.
- A proxy option, if egress must go through one.
- TLS: ring has no post-quantum key exchange. rustls marks its provider deprecated for that
  reason. Moving to aws-lc-rs is a dependency decision.

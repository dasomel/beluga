# Evidence: #125 cold-start allowlist for the log scan of `tests/45` and `tests/46`, 2026-12-21

Linked Change Package: [`CHANGE.md`](CHANGE.md), tasks [`TASKS.md`](TASKS.md). Follows the 2026-12-15 post-outage
check on #125: `tests/46` stayed red because victoria-metrics-0's log still held scrape timeouts from the cold start
(2026-12-14T22:46-22:51Z), and restarting that stateful pod only to clear a test was not acceptable.

## Change

- `scripts/common/log-scan.sh` (`scan_pod_log`) reads `kubectl logs --all-containers --prefix --timestamps`. It uses
  no `--since` and no `--previous`, as before. Every network-failure match fails, before or after Ready, unless it is
  on `LOG_SCAN_COLD_START_ALLOWLIST`. Each allowlist entry is a pod-name regex (matched in full), a container and a
  message regex (matched from the start of the message after the kubelet timestamp), and adding one needs review and
  evidence. Today the list holds one entry: VictoriaMetrics scrape timeouts, pod `victoria-metrics-[0-9]+`. Its
  regex starts with VictoriaMetrics' own `<ts>\twarn\t...scrapework.go:N\tcannot scrape target` layout and lists
  only the `i/o timeout`, `context deadline exceeded` and `connection timed out` errors. Read-only check
  (07:06:51Z): all 23 real `cannot scrape target` lines of victoria-metrics-0 have that layout; none matches as is
  (22 `no route to host`, 1 `connection refused`), and the 22 match once their error text is replaced with
  `i/o timeout`.
- An allowlisted line is classified against its own container's `state.running.startedAt`, matched by the
  `[pod/<pod>/<container>]` prefix, plus the grace:
  - before that cutoff: `WARN` with a count and up to three samples;
  - at or after it, or without a readable timestamp: fail.
- Grace: `LOG_SCAN_READY_GRACE_DEFAULT` is 120 s, four scrape rounds at the 30 s interval.
  `BELUGA_LOG_READY_GRACE_SECONDS` overrides it with whole seconds, at most 600. A larger or non-numeric value fails.
- Strict mode: allowlisted lines fail too when:
  - any container has `restartCount` > 0 or no running `startedAt`;
  - the pod is not Ready, or its Ready time is missing or malformed;
  - the pod's Ready `lastTransitionTime` is later than the newest container start + grace (a readiness flap or a late
    container);
  - the container started less than the grace ago (the error says when to re-run).
- Pod readiness is a gate, not the anchor of the window. Taking the later of start + grace and Ready would let a slow
  sidecar, which delays Ready, widen every other container's window.
- Why only an allowlist (#690): Grafana's one-shot plugin-key fetch to grafana.com timed out at every start, before
  Ready, because that egress was not allowed. The allow probes only test declared paths, so for an undeclared path
  the log scan is the only detector. A generic pre-Ready warning window would have hidden it. An earlier draft of this
  change used such a window; the independent review rejected it.
- Kubelet timestamps carry the node zone offset (`+09:00` on the lab), while the API uses `Z`. They are compared as
  instants. Python's stderr is not parsed as classifier output.
- Scope:
  - `tests/45` and `tests/46` use the helper; they had the same whole-log grep. `tests/45` now also fails when
    `kubectl logs` fails (it was ignored).
  - `tests/44` already decides with Hubble drops and recurrence, and is unchanged.
  - `tests/16` reads only the last 10 minutes of Lakekeeper.
  - 39-43 and 47 scan no pod log.

## Live runs (Vagrant lab, isolated kubeconfig, `BELUGA_GATEWAY_IP=192.168.77.200`)

Every platform-system and iam pod had restarted on 2026-12-18, before this work and not by it. A read-only
`kubectl logs --timestamps` grep over those pods found 0 matches with each test's pattern, so the 2026-12-14
victoria-metrics-0 failure could not be reproduced.

| Run | Code | Window (UTC) | rc | Result |
| --- | --- | --- | --- | --- |
| `tests/46` before | main `af782933` | 2026-12-21 05:47:01-05:50:21 | 0 | 77 OK, 0 WARN, 0 ERROR |
| `tests/45` before | main `af782933` | 05:51:06-05:54:52 | 0 (by transcript) | 57 OK, 0 ERROR |
| `tests/46` after (allowlist) | this change | 06:39:29-06:42:48 | 0 | 77 OK, 0 WARN, 0 ERROR |
| `tests/45` after (allowlist) | this change | 06:42:48-06:46:34 | 0 | 57 OK, 0 WARN, 0 ERROR |
| `tests/46` after (anchored allowlist) | this change, final | 07:07:39-07:10:59 | 0 | 77 OK, 0 WARN, 0 ERROR |

No `purpose=tmp-netpol-check` pod remained afterwards.

At 06:39:23Z the helper was also run read-only against real pods, with patterns that match harmless lines. The
patterns are not real failures; they only exercise the classifier on real kubelet output:

| Pod | Pattern | Allowlist | Line time | Result |
| --- | --- | --- | --- | --- |
| victoria-metrics-0 | `cannot scrape target` | real | from 15:17Z; the errors are `no route to host`, not a listed timeout | not on the allowlist, rc 1 |
| grafana | `Starting Grafana` | real | 15:10:28Z, the container start, before Ready | not on the allowlist, rc 1 (the shape of #690) |
| victoria-metrics-0 | `build version` | temporary harmless entry, this check only | 00:10:50+09:00, the container start 15:10:50Z | `WARN`, rc 0 |
| victoria-metrics-0 | `cannot scrape target` | the same temporary entry | from 15:17Z | not listed, rc 1 |

## Evidence grade

- Unit (offline): `tests/test_pod_log_scan.py` has 22 tests. They use a stub kubectl and run under bash 5 and
  `/bin/bash` 3.2. They cover:
  - clean log; allowlisted warn with the count and three samples; the other listed timeout errors;
  - the #690 Grafana replay failing before Ready;
  - unlisted message, container or pod in the VictoriaMetrics shape; a look-alike pod (`victoria-metrics-evil-0`); the
    scrape text embedded later in a message;
  - late allowlisted line; persistent scrape failure;
  - restart, readiness flap and not-Ready or unknown-time pods being strict;
  - a slow sidecar not widening the main container's window;
  - a recently started container; UTC offsets; a failed `kubectl logs`;
  - the grace override, the 600 s cap and validation, including a leading zero;
  - forged python stderr; the allowlist regex against the real victoria-metrics-0 line format; wiring.
- Live cluster: both tests pass with this change (rc 0). The classifier's allowlist warn and its non-allowlisted fail
  ran on real kubelet output. A warn inside a full test run is not proven live, because no pod currently logs a
  matching line.
- The motivating case would most likely still fail under this design. The 2026-12-14 run of timeouts (22:46-22:51Z,
  about five minutes) is longer than the 120 s default unless `BELUGA_LOG_READY_GRACE_SECONDS` is overridden (capped
  at 600 s); the exact container start of that day is gone, because victoria-metrics-0 has restarted since. The single
  grafana scrape timeout at 01:11Z on 2026-12-15 is hours after the start, so it fails regardless; that is the safe
  direction. This change keeps a known cold-start pattern from failing only when it stays inside the window.

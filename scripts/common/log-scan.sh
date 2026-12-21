#!/usr/bin/env bash
# #125: scan of a pod's log for network failures (the "clean log under the deny" checks of tests/45, 46), with a
# reviewed allowlist of known cold-start patterns.
#
# Why: those tests read each pod's whole log since it started and failed on any timeout line. A cluster cold start
# leaves VictoriaMetrics scrape timeouts in its log while its targets are still starting; measured: victoria-metrics-0
# kept scrape timeouts from 2026-12-14T22:46-22:51Z and tests/46 stayed red until the pod restarted. Restarting a
# stateful live workload to clear a test is not acceptable.
#
# Why only an allowlist, not a generic start-up window: #690. Grafana fetched its plugin key from grafana.com once at
# every start, before Ready, and timed out under default-deny because that egress was not allowed. A generic
# "before Ready + grace only warns" rule would have hidden that real missing allow. The netpol tests' allow probes only
# test the paths the policies declare, so for an undeclared path this log scan is the only detector. Therefore every
# match FAILs, before or after Ready, unless it is on LOG_SCAN_COLD_START_ALLOWLIST below.
#
# Rule (scan_pod_log), each matching line classified by its kubelet timestamp (`kubectl logs --timestamps`; no
# --since, so the start-up window is shown; no --previous, as before):
#   not on the allowlist (pod-name regex + container + message regex) -> FAIL, as before;
#   allowlisted, before its own container's state.running.startedAt + grace -> WARN with the count and up to 3
#     samples; does not fail;
#   allowlisted, at/after that cutoff, or without a readable timestamp -> FAIL;
#   strict (every allowlisted line FAILs too, the old behaviour) when: the pod is not Ready or its Ready time is
#     unknown; any container has restartCount > 0 or no running startedAt; the pod's Ready lastTransitionTime is later
#     than the newest container startedAt + grace (a readiness flap or a late container);
#   the cutoff still in the future when the test runs -> FAIL ("re-run after <time>").
# Each container's window starts at its own startedAt (matched by the `[pod/<pod>/<container>]` prefix), so a slow
# sidecar does not widen the main container's window. Pod readiness is a gate, not the anchor: taking the later of
# startedAt + grace and Ready would let a slow sidecar (which delays Ready) widen every other container's window.
#
# Bash 3.2 compatible (the netpol tests run on a macOS host). Requires logging.sh to be sourced first, python3 on PATH.

# Grace after a container's start during which an allowlisted cold-start pattern only warns. VictoriaMetrics scrapes
# every 30s with a 10s timeout (gitops/charts/beluga-platform/files/observability/scrape.yml), so 120s covers four
# scrape rounds while targets restarted in the same rollout come up. Override with BELUGA_LOG_READY_GRACE_SECONDS
# (whole seconds, at most LOG_SCAN_READY_GRACE_MAX, e.g. after a whole-cluster cold start; a larger value fails).
LOG_SCAN_READY_GRACE_DEFAULT=120
LOG_SCAN_READY_GRACE_MAX=600

# Known cold-start patterns, one per line: <pod-name Python regex, matched in full> <container, exact> <Python regex
# matched from the start of the message after the kubelet timestamp (the application's own timestamp included)>. ADDING AN ENTRY NEEDS REVIEW AND EVIDENCE: the real log line, why it can only be a cold start and
# not a missing allow, and which probe or check proves the path works afterwards. Anything not listed fails (#690).
# - victoria-metrics: a scrape of a target that is not up yet times out (2026-12-14 cold start). Format read from
#   victoria-metrics-0's real log (2026-12-21): "<ts>\twarn\tVictoriaMetrics/lib/promscrape/scrapework.go:431\t
#   cannot scrape target \"<url>\" ({instance=...,job=...}) 1 out of 1 times during
#   -promscrape.suppressScrapeErrorsDelay=0s; the last error: ...". Only the timeout errors are listed; a scrape
#   that keeps failing after the window still fails, and tests/45 and 46 check the opa, grafana and manager-db jobs up.
LOG_SCAN_COLD_START_ALLOWLIST='victoria-metrics-[0-9]+ victoria-metrics [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z\twarn\tVictoriaMetrics/lib/promscrape/scrapework\.go:[0-9]+\tcannot scrape target "[^"]+" \(\{[^}]*\}\) [0-9]+ out of [0-9]+ times during -promscrape\.suppressScrapeErrorsDelay=[^;]*; the last error: .*(i/o timeout|context deadline exceeded|[Cc]onnection timed out)'

# argv: pod, Ready status, Ready lastTransitionTime, containers ("name=restartCount=startedAt;..."), grace, now (epoch
# seconds), allowlist. stdin: the matching lines. Prints "VERDICT<TAB>warn|fail<TAB><reason>", then the lines the
# verdict is about as "line<TAB><line>" (the failing lines, or the warned lines). Timestamps may carry Z or a UTC
# offset (the kubelet prints the node zone, +09:00 on the lab) and are compared as instants.
# shellcheck disable=SC2016  # Python source; the $ is a regex anchor, not a shell expansion
LOG_SCAN_CLASSIFIER='
import calendar, re, sys, time

RFC3339 = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|([+-])(\d{2}):(\d{2}))$")
PREFIX = re.compile(r"^\[pod/([^/\]]+)/([^\]]+)\] (\S+) ?(.*)$")

def epoch(ts):
    m = RFC3339.match(ts or "")
    if not m:
        raise ValueError(ts)
    secs = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
    if m.group(3) != "Z":
        offset = int(m.group(5)) * 3600 + int(m.group(6)) * 60
        secs -= offset if m.group(4) == "+" else -offset
    return secs

def iso(secs):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(secs))

def out(verdict, reason, lines):
    print("VERDICT\t" + verdict + "\t" + reason)
    for line in lines:
        print("line\t" + line)
    sys.exit(0)

pod, rstatus, rtime, cstr, grace, now, allow = sys.argv[1:8]
grace, now = int(grace), int(now)
rules = []
for entry in allow.splitlines():
    if entry.strip():
        podrx, container, rx = entry.strip().split(None, 2)
        rules.append((re.compile(podrx), container, re.compile(rx)))
hits = []
for line in sys.stdin.read().splitlines():
    if not line:
        continue
    m = PREFIX.match(line)
    container, ts, msg = (m.group(2), m.group(3), m.group(4)) if m else (None, None, line)
    listed = m is not None and any(p.fullmatch(pod) and container == c and r.match(msg) for p, c, r in rules)
    hits.append((line, container, ts, listed))
unlisted = [h[0] for h in hits if not h[3]]
if unlisted:
    out("fail", "not on the reviewed cold-start allowlist (scripts/common/log-scan.sh), so it fails before or after Ready", unlisted)
lines = [h[0] for h in hits]
if rstatus != "True" or not rtime:
    out("fail", "pod not Ready or Ready time unknown (Ready=" + (rstatus or "none") + "): strict, no allowlisted line is downgraded", lines)
started, restarts = {}, []
for item in cstr.split(";"):
    if not item:
        continue
    name, count, start = (item.split("=", 2) + ["", ""])[:3]
    if count not in ("", "0"):
        restarts.append(name + " restarted " + count + "x")
    try:
        started[name] = epoch(start)
    except ValueError:
        restarts.append(name + " has no running startedAt")
if restarts or not started:
    out("fail", "strict, no allowlisted line is downgraded: " + (", ".join(restarts) or "no container status"), lines)
try:
    ready = epoch(rtime)
except ValueError:
    out("fail", "Ready time " + rtime + " unreadable: strict", lines)
newest = max(started.values())
if ready > newest + grace:
    out("fail", "pod became Ready at " + iso(ready) + ", after the newest container start " + iso(newest) + " + " + str(grace) + "s (readiness flap or late container): strict", lines)
late, cutoffs = [], []
for line, container, ts, _ in hits:
    if container not in started:
        late.append(line)
        continue
    cutoff = started[container] + grace
    cutoffs.append(cutoff)
    try:
        if epoch(ts) >= cutoff:
            late.append(line)
    except ValueError:
        late.append(line)
if late:
    out("fail", "allowlisted pattern at or after its container start + " + str(grace) + "s", late)
if now < max(cutoffs):
    out("fail", "container started less than " + str(grace) + "s ago; a recurring failure cannot be told apart from a cold start yet; re-run after " + iso(max(cutoffs)), lines)
out("warn", "allowlisted cold-start pattern, all before each container start + " + str(grace) + "s and none since", lines)
'

# scan_pod_log <namespace> <pod> <extended-regex>
# Returns 0 for a clean log or one whose matches are all allowlisted cold-start lines inside their window (logged as
# WARN), 1 otherwise (logged as ERROR). On 0, LOG_SCAN_NOTE describes the result for the caller's success line.
# shellcheck disable=SC2034  # LOG_SCAN_NOTE is read by callers after scan_pod_log (tests/45, 46)
LOG_SCAN_NOTE=""
# shellcheck disable=SC2034  # LOG_SCAN_NOTE is read by callers after scan_pod_log (tests/45, 46)
scan_pod_log() {
  local ns="$1" pod="$2" pattern="$3"
  local grace="${BELUGA_LOG_READY_GRACE_SECONDS:-${LOG_SCAN_READY_GRACE_DEFAULT}}"
  local logs hits status conds classified verdict reason found n
  LOG_SCAN_NOTE=""
  if ! [[ "${grace}" =~ ^[0-9]{1,4}$ ]] || (( 10#${grace} > LOG_SCAN_READY_GRACE_MAX )); then
    log_error "BELUGA_LOG_READY_GRACE_SECONDS must be whole seconds, at most ${LOG_SCAN_READY_GRACE_MAX} (got '${grace}')"
    return 1
  fi
  grace=$((10#${grace}))
  if ! logs="$(kubectl -n "${ns}" logs "${pod}" --all-containers --prefix --timestamps 2>&1)"; then
    log_error "kubectl logs ${pod} failed; cannot prove a clean log: $(tail -c 200 <<<"${logs}")"
    return 1
  fi
  hits="$(grep -E "${pattern}" <<<"${logs}" || true)"
  if [[ -z "${hits}" ]]; then
    LOG_SCAN_NOTE="clean log"
    return 0
  fi
  if ! status="$(kubectl -n "${ns}" get pod "${pod}" \
      -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}|{.status.conditions[?(@.type=="Ready")].lastTransitionTime}|{range .status.containerStatuses[*]}{.name}={.restartCount}={.state.running.startedAt};{end}')"; then
    status="unreadable||"
  fi
  conds="${status#*|}"
  # python3's stderr stays on stderr; a classifier failure fails closed below.
  if ! classified="$(python3 -c "${LOG_SCAN_CLASSIFIER}" "${pod}" "${status%%|*}" "${conds%%|*}" "${conds#*|}" \
      "${grace}" "$(date -u +%s)" "${LOG_SCAN_COLD_START_ALLOWLIST}" <<<"${hits}")"; then
    classified=$'VERDICT\tfail\tclassifier failed (see stderr)'
  fi
  verdict="$(head -1 <<<"${classified}" | cut -f2)"
  reason="$(head -1 <<<"${classified}" | cut -f3-)"
  found="$(grep '^line' <<<"${classified}" | cut -f2- || true)"
  if [[ -z "${found}" ]]; then found="${hits}"; fi
  if [[ "${verdict}" != warn ]]; then
    log_error "${pod} logged network failures since it started (missing allow?): ${reason}:"$'\n'"$(tail -3 <<<"${found}")"
    return 1
  fi
  n="$(grep -c . <<<"${found}")"
  log_warn "${pod}: ${n} network-failure line(s), ${reason}; last up to 3:"$'\n'"$(tail -3 <<<"${found}")"
  LOG_SCAN_NOTE="no network failure except ${n} allowlisted cold-start line(s) (warned above)"
  return 0
}

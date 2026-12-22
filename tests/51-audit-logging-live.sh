#!/usr/bin/env bash
# LIVE ONLY, read-only (Issue #44): the two privileged-activity logging controls that are active.
#   1. Keycloak realm `beluga` stores user and admin events (expiry 30 days, admin-event details
#      off), read from the Keycloak database on its CNPG primary with psql inside BEGIN READ ONLY.
#      The cluster and database come from the live Keycloak KC_DB_URL. SKIP (not FAIL) for this
#      part only when the realm table lacks the event columns (Keycloak schema change).
#   2. OPA decision logging works now: the test port-forwards to Service iam/opa (kubelet
#      port-forward, not subject to NetworkPolicy; OPA has no API authn/authz, opa.yaml args) and
#      POSTs one read-only evaluation of the Trino policy path /v1/data/trino/allow (06-trino.yaml
#      opa.policy.uri) with a synthetic input: user `beluga-audit-probe`, no groups, operation
#      ExecuteQuery. It then requires the decision log line with the decision_id from that response
#      within AUDIT_OPA_PROBE_WAIT seconds (default 30). The evaluation writes nothing in OPA, Trino
#      or Keycloak; it adds that one decision log line to OPA stdout. The number of organic decision
#      lines in the last AUDIT_OPA_LOG_SINCE (default 6h) is printed as information only.
#      Only counts, the decision_id and timestamps are printed: real decision inputs carry identities.
# Static counterpart: scripts/ci/check-audit-logging-controls.py (make validate). Not checked here:
# the master realm (events off, out of scope, D5/D6), k3s API audit, PostgreSQL/pgaudit logging and
# the Trino event listener (documented gaps D2-D4 in docs/privileged-access-logging.md).
# No opt-in: nothing is written, restarted or deleted (only the probe decision is logged).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 51] privileged-activity logging: Keycloak realm events and OPA decision logs (read-only)..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
PF_PID=""
cleanup() {
  if [[ -n "${PF_PID}" ]]; then
    kill "${PF_PID}" 2>/dev/null || true
    wait "${PF_PID}" 2>/dev/null || true
  fi
  rm -rf "${CHECK_DIR}"
}
trap cleanup EXIT
# Same isolation as tests/33 and 50: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

REALM="beluga"
EXPECTED_EXPIRATION=2592000
SINCE="${AUDIT_OPA_LOG_SINCE:-6h}"
PROBE_WAIT="${AUDIT_OPA_PROBE_WAIT:-30}"
PROBE_USER="beluga-audit-probe"
FAILED=0

# ---- 1. Keycloak realm events (database) ----
db_url="$(kubectl -n iam get deployment keycloak \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="keycloak")].env[?(@.name=="KC_DB_URL")].value}')"
url_re='^jdbc:postgresql://([a-z0-9-]+)-rw\.([a-z0-9-]+)\.svc\.cluster\.local:[0-9]+/([A-Za-z0-9_]+)$'
if [[ ! "${db_url}" =~ ${url_re} ]]; then
  # Never print the URL itself, only whether it was set.
  if [[ -z "${db_url}" ]]; then
    log_error "[TEST 51] cannot derive the Keycloak CNPG cluster: KC_DB_URL is empty"
  else
    log_error "[TEST 51] cannot derive the Keycloak CNPG cluster: KC_DB_URL has an unexpected format"
  fi
  exit 1
fi
pg_cluster="${BASH_REMATCH[1]}"
pg_ns="${BASH_REMATCH[2]}"
kc_db="${BASH_REMATCH[3]}"
primary="$(kubectl -n "${pg_ns}" get cluster.postgresql.cnpg.io "${pg_cluster}" -o jsonpath='{.status.currentPrimary}')"
if [[ -z "${primary}" ]]; then
  log_error "[TEST 51] CNPG cluster ${pg_ns}/${pg_cluster} reports no currentPrimary"
  exit 1
fi
log_info "[TEST 51] Keycloak DB: ${pg_ns}/${pg_cluster} primary ${primary}, database ${kc_db}"

ro_psql() {
  kubectl -n "${pg_ns}" exec "${primary}" -c postgres -- \
    psql -X -q -v ON_ERROR_STOP=1 -U postgres -d "${kc_db}" -At \
    -c "BEGIN READ ONLY" -c "SET LOCAL statement_timeout = '20s'" -c "$1" -c "COMMIT"
}

columns="$(ro_psql "SELECT count(DISTINCT column_name) FROM information_schema.columns
  WHERE table_name = 'realm' AND column_name IN
  ('name', 'events_enabled', 'admin_events_enabled', 'admin_events_details_enabled', 'events_expiration')")"
if [[ "${columns}" != "5" ]]; then
  log_warn "SKIP: [TEST 51] Keycloak realm table lacks the event columns (found ${columns}/5); schema changed, update this test"
else
  row="$(ro_psql "SELECT events_enabled, admin_events_enabled, admin_events_details_enabled, events_expiration
    FROM realm WHERE name = '${REALM}'")"
  log_info "[TEST 51] realm ${REALM}: events|admin_events|admin_details|expiration = ${row:-<no row>}"
  if [[ "${row}" == "t|t|f|${EXPECTED_EXPIRATION}" ]]; then
    log_success "[TEST 51] realm ${REALM}: user events on, admin events on, admin-event details off, expiry ${EXPECTED_EXPIRATION}s"
  else
    log_error "[TEST 51] realm ${REALM}: expected t|t|f|${EXPECTED_EXPIRATION} (keycloak-clients reconcile, #49 C2)"
    FAILED=1
  fi
  master="$(ro_psql "SELECT events_enabled, admin_events_enabled FROM realm WHERE name = 'master'")"
  log_info "[TEST 51] realm master (out of scope, D5/D6): events|admin_events = ${master:-<no row>}"
fi

# ---- 2. OPA decision logs: one synthetic probe decision ----
kubectl -n iam port-forward service/opa :8181 > "${CHECK_DIR}/port-forward.log" 2>&1 &
PF_PID=$!
port=""
for _ in $(seq 1 30); do
  port="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9][0-9]*\) -> 8181$/\1/p' "${CHECK_DIR}/port-forward.log" | head -n 1)"
  [[ -n "${port}" ]] && break
  kill -0 "${PF_PID}" 2>/dev/null || break
  sleep 1
done
if [[ -z "${port}" ]]; then
  log_error "[TEST 51] port-forward to service iam/opa did not start"
  exit 1
fi
probe_input="{\"input\":{\"context\":{\"identity\":{\"user\":\"${PROBE_USER}\",\"groups\":[]},\"softwareStack\":{\"trinoVersion\":\"audit-probe\"}},\"action\":{\"operation\":\"ExecuteQuery\"}}}"
# --noproxy: the request goes to the local port-forward and must never be routed through an
# HTTP(S)_PROXY of the host. The body goes to a file and only the HTTP status is captured, so a
# transport failure, a non-200 answer (e.g. OPA API authentication enabled later) and a 200
# answer without decision_id each fail with their own message instead of a bare curl error.
set +e
http_status="$(curl -sS --noproxy '*' --max-time 10 -o "${CHECK_DIR}/probe-response.json" -w '%{http_code}' \
  -X POST -H 'Content-Type: application/json' \
  --data "${probe_input}" "http://127.0.0.1:${port}/v1/data/trino/allow" 2> "${CHECK_DIR}/probe-curl.err")"
curl_rc=$?
set -e
if [[ "${curl_rc}" -ne 0 ]]; then
  log_error "[TEST 51] OPA probe request failed (curl exit ${curl_rc}): $(head -c 300 "${CHECK_DIR}/probe-curl.err")"
  exit 1
fi
if [[ "${http_status}" != "200" ]]; then
  log_error "[TEST 51] OPA probe answered HTTP ${http_status}, expected 200 (OPA API authentication or policy path changed?)"
  exit 1
fi
decision_id="$(sed -n 's/.*"decision_id":"\([0-9a-f-]\{36\}\)".*/\1/p' "${CHECK_DIR}/probe-response.json")"
if [[ -z "${decision_id}" ]]; then
  log_error "[TEST 51] OPA probe answered HTTP 200 without a decision_id: decision logging is not active"
  exit 1
fi
kill "${PF_PID}" 2>/dev/null || true
wait "${PF_PID}" 2>/dev/null || true
PF_PID=""
log_info "[TEST 51] OPA probe as ${PROBE_USER} (ExecuteQuery on /v1/data/trino/allow): decision_id ${decision_id}"

found=0
deadline=$((SECONDS + PROBE_WAIT))
while :; do
  set +e
  matches="$(kubectl -n iam logs -l app=opa -c opa --since=5m --tail=-1 --max-log-requests=10 \
    | awk -v id="\"decision_id\":\"${decision_id}\"" -v user="\"user\":\"${PROBE_USER}\"" \
      '/"msg":"Decision Log"/ && index($0, id) && index($0, user) { n++ } END { print n + 0 }'; exit "${PIPESTATUS[0]}")"
  logs_rc=$?
  set -e
  if [[ "${logs_rc}" -ne 0 ]]; then
    log_error "[TEST 51] reading OPA logs failed (kubectl exit ${logs_rc})"
    exit 1
  fi
  if [[ "${matches}" -ge 1 ]]; then
    found=1
    break
  fi
  (( SECONDS >= deadline )) && break
  sleep 3
done
if [[ "${found}" -eq 1 ]]; then
  log_success "[TEST 51] OPA: decision log line for probe decision ${decision_id} found"
else
  log_error "[TEST 51] OPA: no decision log line for probe decision ${decision_id} within ${PROBE_WAIT}s (decision logging regressed)"
  FAILED=1
fi

# Informational only: organic decisions (Trino/Kafka authorization) in the window, probe excluded.
set +e
summary="$(kubectl -n iam logs -l app=opa -c opa --since="${SINCE}" --tail=-1 --max-log-requests=10 \
  | awk -v user="\"user\":\"${PROBE_USER}\"" '/"msg":"Decision Log"/ && !index($0, user) { n++; if (match($0, /"time":"[0-9T:.Z+-]+"/)) last = substr($0, RSTART + 8, RLENGTH - 9) }
         END { printf "%d %s\n", n, (last == "" ? "-" : last) }'; exit "${PIPESTATUS[0]}")"
logs_rc=$?
set -e
if [[ "${logs_rc}" -eq 0 ]]; then
  read -r decisions newest <<< "${summary}"
  log_info "[TEST 51] OPA (info): ${decisions} organic decision log lines in the last ${SINCE} (newest ${newest}); an OPA restart resets this count"
else
  log_warn "[TEST 51] OPA (info): organic decision count unavailable (kubectl exit ${logs_rc})"
fi

if [[ "${FAILED}" -ne 0 ]]; then
  exit 1
fi
log_success "[TEST 51] privileged-activity logging controls active"

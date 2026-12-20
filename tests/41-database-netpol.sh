#!/usr/bin/env bash
# LIVE: database namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-DB-1).
# Checks that 02d-database-network-policy.yaml is deployed and enforced by Cilium, and that postgres-main and its
# clients still work under it:
#   postgres-main started after default-deny-all (so the instance manager's API watch, the plugin sidecar and the
#     client connections were all opened under the deny), Cluster healthy, a WAL segment archived to SeaweedFS
#     after the pod started, the VictoriaMetrics cnpg scrape up;
#   from the postgres container: SeaweedFS S3, OpenLDAP 389 and the Kubernetes API connect; OpenLDAP 636,
#     Keycloak, Lakekeeper, the gateway host sso.<baseDomain> and an internet address are dropped;
#   clients: pg_stat_activity holds connections from every running client Deployment (Airflow, Lakekeeper, Keycloak,
#     OpenFGA, Debezium Connect, and OpenMetadata/shop-gen when deployed); Superset connects on demand; the last
#     runs of the Sync hook Jobs that use PostgreSQL (shop-seed, db-roles-setup, lakekeeper-migrate,
#     openmetadata-migration) succeeded after the deny was created;
#   ingress: a pod in `default` and an unlabeled pod in `database` reach none of 5432/8000/9187; the unlabeled pod
#     has no egress beyond DNS; a stand-in with the hook label app=db-roles-setup reaches 5432 and nothing else.
# Restart-aware: an instance pod older than the deny fails the run with the restart command (a single-instance
# restart is a short PostgreSQL outage, so this script never restarts it itself).
# Writes: three throwaway curl pods (label purpose=tmp-netpol-check; one in `default`, two in `database`) and a
# short-lived port-forward to VictoriaMetrics, all removed on exit. Reads no secret values; prints no credentials.
# BASE_DOMAIN: derived from the trino ApisixRoute; if BASE_DOMAIN is set it must match (AGENTS.md convention).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39, tests/40).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="database"
PROBE_IMAGE="curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13"
PG_HOST="postgres-main-rw.database.svc.cluster.local"
PROBES=("default db-netpol-default" "${NS} db-netpol-plain" "${NS} db-netpol-hook")
ARCHIVE_WAIT_SECONDS="${ARCHIVE_WAIT_SECONDS:-420}"
PF_PID=""

# The probe's PID 1 (sleep) ignores SIGTERM, so delete with a 1s grace and wait (see tests/16).
cleanup() {
  local entry
  if [[ -n "${PF_PID}" ]]; then kill "${PF_PID}" >/dev/null 2>&1 || true; fi
  for entry in "${PROBES[@]}"; do
    kubectl -n "${entry%% *}" delete pod "${entry##* }" --ignore-not-found \
      --grace-period=1 --wait=true --timeout=60s >/dev/null 2>&1 || true
  done
  rm -rf "${CHECK_DIR}"
}
trap cleanup EXIT

# probe <namespace> <name> [extra label]: throwaway curl pod with the Pod Security `restricted` fields
# (database warns at restricted). Only the hook stand-in carries an app label the allows select.
probe() {
  local ns="$1" name="$2" labels="purpose=tmp-netpol-check"
  if [[ -n "${3:-}" ]]; then labels="${labels},${3}"; fi
  kubectl -n "${ns}" delete pod "${name}" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n "${ns}" run "${name}" --restart=Never --labels="${labels}" \
    --image="${PROBE_IMAGE}" --overrides="$(printf '{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":100,"runAsGroup":101,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"%s","image":"%s","command":["sleep","300"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}' "${name}" "${PROBE_IMAGE}")" \
    >/dev/null
  kubectl -n "${ns}" wait --for=condition=Ready "pod/${name}" --timeout=90s >/dev/null
  wait_cilium_endpoint_ready "${ns}" "${name}"
}

# curl_exit <ns> <pod> <curl args...>: curl's exit code only (28 = timeout/dropped; anything else = the TCP
# connection was made, e.g. 52 when PostgreSQL closes an HTTP request).
curl_exit() {
  local ns="$1" pod="$2"; shift 2
  local rc=0
  kubectl -n "${ns}" exec "${pod}" -- curl -sk --max-time 6 -o /dev/null "$@" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

expect_blocked() { # <desc> <rc>
  if [[ "$2" -ne 28 ]]; then
    log_error "$1: must be blocked but connected or failed otherwise (curl exit=$2)"
    exit 1
  fi
  log_success "$1: blocked (timeout)."
}

expect_reached() { # <desc> <rc>
  if [[ "$2" -eq 28 ]]; then
    log_error "$1: must be reachable but timed out (dropped)"
    exit 1
  fi
  log_success "$1: reached (curl exit=$2)."
}

# psql_local <sql>: superuser psql over the instance's local socket (not a network flow).
psql_local() {
  kubectl -n "${NS}" exec "${PRIMARY}" -c postgres -- psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres -Atc "$1"
}

log_info "[TEST 41] database default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed..."
for np in default-deny-all allow-cluster-dns postgres-main-ingress postgres-main-egress database-hooks-egress; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "NetworkPolicy ${NS}/${np} not found"
    exit 1
  fi
done
if ! kubectl -n "${NS}" get ciliumnetworkpolicy postgres-main-kube-apiserver-egress >/dev/null 2>&1; then
  log_error "CiliumNetworkPolicy ${NS}/postgres-main-kube-apiserver-egress not found (cnpg.ciliumEntityEgress=false is unsupported under the deny)"
  exit 1
fi
log_success "5 NetworkPolicies + the kube-apiserver CiliumNetworkPolicy present."

HOST="$(kubectl -n analytics get apisixroute trino -o jsonpath='{.spec.http[0].match.hosts[0]}')"
ROUTE_DOMAIN="${HOST#trino.}"
if [[ -z "${HOST}" || "${ROUTE_DOMAIN}" == "${HOST}" ]]; then
  log_error "cannot derive baseDomain from ApisixRoute analytics/trino (host='${HOST}')"
  exit 1
fi
if [[ -n "${BASE_DOMAIN:-}" && "${BASE_DOMAIN}" != "${ROUTE_DOMAIN}" ]]; then
  log_error "BASE_DOMAIN=${BASE_DOMAIN} but the cluster's trino route uses ${ROUTE_DOMAIN}: wrong cluster?"
  exit 1
fi
BASE_DOMAIN="${ROUTE_DOMAIN}"
log_info "baseDomain from the trino route: ${BASE_DOMAIN}"

log_info "2. postgres-main healthy and started under the deny..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
PRIMARY="$(kubectl -n "${NS}" get cluster postgres-main -o jsonpath='{.status.currentPrimary}')"
if [[ -z "${PRIMARY}" ]]; then log_error "Cluster postgres-main has no currentPrimary"; exit 1; fi
kubectl -n "${NS}" wait --for=condition=Ready cluster/postgres-main --timeout=600s >/dev/null
for pod in $(kubectl -n "${NS}" get pods -l cnpg.io/cluster=postgres-main,cnpg.io/podRole=instance -o jsonpath='{.items[*].metadata.name}'); do
  started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
  # RFC 3339 UTC timestamps of the same form compare lexically.
  if [[ "${started}" < "${DENY_CREATED}" ]]; then
    log_error "instance ${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its API watch, sidecar and client connections predate the deny. Restart it (short PostgreSQL outage, single instance): 'kubectl -n ${NS} delete pod ${pod}' (CNPG recreates it on the same PVC), wait for the Cluster Ready, then re-run."
    exit 1
  fi
  log_success "instance ${pod} started ${started} (deny created ${DENY_CREATED})."
done
PRIMARY_START="$(kubectl -n "${NS}" get pod "${PRIMARY}" -o jsonpath='{.status.startTime}')"
if kubectl -n "${NS}" get deployment shop-gen >/dev/null 2>&1; then
  kubectl -n "${NS}" rollout status deployment/shop-gen --timeout=300s >/dev/null
  SHOP_POD="$(kubectl -n "${NS}" get pods -l app=shop-gen --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"
  started="$(kubectl -n "${NS}" get pod "${SHOP_POD}" -o jsonpath='{.status.startTime}')"
  if [[ "${started}" < "${DENY_CREATED}" ]]; then
    log_error "shop-gen pod ${SHOP_POD} started ${started}, before the deny: 'kubectl -n ${NS} rollout restart deployment/shop-gen' and re-run."
    exit 1
  fi
  log_success "shop-gen pod ${SHOP_POD} started ${started} (its package-index fetch ran under the deny)."
fi
for cond in Ready ContinuousArchiving; do
  status="$(kubectl -n "${NS}" get cluster postgres-main -o jsonpath="{.status.conditions[?(@.type==\"${cond}\")].status}")"
  if [[ "${status}" != "True" ]]; then
    log_error "Cluster postgres-main condition ${cond}=${status:-missing}"
    exit 1
  fi
done
log_success "Cluster postgres-main Ready, ContinuousArchiving=True."

log_info "3. A WAL segment archived to SeaweedFS after ${PRIMARY} started (archive_timeout, up to ${ARCHIVE_WAIT_SECONDS}s)..."
deadline=$((SECONDS + ARCHIVE_WAIT_SECONDS))
while :; do
  archived="$(psql_local "SELECT coalesce(to_char(last_archived_time AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), '') FROM pg_stat_archiver")"
  if [[ -n "${archived}" && ! "${archived}" < "${PRIMARY_START}" ]]; then break; fi
  if (( SECONDS >= deadline )); then
    log_error "no WAL archived since ${PRIMARY_START} (last ${archived:-never}): S3 egress or the barman-cloud sidecar is broken"
    psql_local "SELECT failed_count, last_failed_wal, last_failed_time FROM pg_stat_archiver" >&2 || true
    exit 1
  fi
  sleep 15
done
log_success "last WAL archived ${archived} (instance started ${PRIMARY_START})."

log_info "4. Required and denied egress from the postgres container..."
# pg_tcp <host> <port>: 0 connected, 124 timeout (dropped), anything else refused/unresolvable.
pg_tcp() {
  local rc=0
  kubectl -n "${NS}" exec "${PRIMARY}" -c postgres -- timeout 6 bash -c "exec 3<>/dev/tcp/$1/$2" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}
for target in "seaweedfs-s3.storage.svc.cluster.local 8333" "openldap.iam.svc.cluster.local 389" \
  "kubernetes.default.svc.cluster.local 443"; do
  read -r h port <<<"${target}"
  rc="$(pg_tcp "${h}" "${port}")"
  if [[ "${rc}" -ne 0 ]]; then log_error "postgres -> ${h}:${port}: not connected (rc=${rc}; 124 = dropped)"; exit 1; fi
  log_success "postgres -> ${h}:${port}: connected."
done
for target in "openldap.iam.svc.cluster.local 636" "keycloak.iam.svc.cluster.local 8080" \
  "lakekeeper.lakehouse.svc.cluster.local 8181" "sso.${BASE_DOMAIN} 443" "1.1.1.1 443"; do
  read -r h port <<<"${target}"
  rc="$(pg_tcp "${h}" "${port}")"
  if [[ "${rc}" -ne 124 ]]; then log_error "postgres -> ${h}:${port}: must be dropped (rc=${rc})"; exit 1; fi
  log_success "postgres -> ${h}:${port}: blocked (timeout)."
done

log_info "5. Clients connected to the restarted instance..."
REQUIRED=("orchestration/airflow-webserver" "lakehouse/lakekeeper" "iam/keycloak" "iam/openfga" "streaming/debezium-connect")
if kubectl -n governance get deployment openmetadata >/dev/null 2>&1; then REQUIRED+=("governance/openmetadata"); fi
if [[ -n "${SHOP_POD:-}" ]]; then REQUIRED+=("database/shop-gen"); fi
deadline=$((SECONDS + 180))
while :; do
  ADDRS="$(psql_local "SELECT DISTINCT host(client_addr) FROM pg_stat_activity WHERE client_addr IS NOT NULL")"
  # namespace/<deployment-ish name> per connected pod IP (pod name minus the ReplicaSet/pod hash suffixes).
  CONNECTED="$(kubectl get pods -A --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.status.podIP} {.metadata.namespace}/{.metadata.name}{"\n"}{end}' |
    awk -v addrs="${ADDRS//$'\n'/ }" 'BEGIN { n = split(addrs, a, " "); for (i = 1; i <= n; i++) want[a[i]] = 1 }
      ($1 in want) { print $2 }' | sed -E 's/-[a-z0-9]{6,10}-[a-z0-9]{5}$//' | sort -u)"
  missing=()
  for client in "${REQUIRED[@]}"; do
    if ! grep -qx "${client}" <<<"${CONNECTED}"; then missing+=("${client}"); fi
  done
  if [[ "${#missing[@]}" -eq 0 ]]; then break; fi
  if (( SECONDS >= deadline )); then
    log_error "no PostgreSQL connection from: ${missing[*]} (connected: ${CONNECTED//$'\n'/ })"
    exit 1
  fi
  sleep 10
done
log_success "connected clients: ${CONNECTED//$'\n'/ }"

kubectl -n analytics rollout status deployment/superset --timeout=600s >/dev/null
rc=0
kubectl -n analytics exec deploy/superset -c superset -- python3 -c "
import socket
socket.create_connection(('${PG_HOST}', 5432), timeout=6).close()
" >/dev/null 2>&1 || rc=$?
if [[ "${rc}" -ne 0 ]]; then log_error "Superset -> ${PG_HOST}:5432 failed (rc=${rc})"; exit 1; fi
log_success "Superset -> postgres-main:5432 connected."

for entry in "${NS} shop-seed" "${NS} db-roles-setup" "lakehouse lakekeeper-migrate" "governance openmetadata-migration"; do
  ns="${entry%% *}" job="${entry##* }"
  if ! kubectl -n "${ns}" get job "${job}" >/dev/null 2>&1; then
    if [[ "${job}" == openmetadata-migration ]] && ! kubectl -n governance get deployment openmetadata >/dev/null 2>&1; then
      continue
    fi
    log_error "hook Job ${ns}/${job} not found: run an ArgoCD sync of beluga-data and re-run"
    exit 1
  fi
  IFS='|' read -r succeeded completed <<<"$(kubectl -n "${ns}" get job "${job}" -o jsonpath='{.status.succeeded}|{.status.completionTime}')"
  if [[ "${succeeded:-0}" -lt 1 || -z "${completed:-}" || "${completed}" < "${DENY_CREATED}" ]]; then
    log_error "hook Job ${ns}/${job}: succeeded=${succeeded:-0} completed=${completed:-never}, not a successful run after the deny (${DENY_CREATED}): sync beluga-data and re-run"
    exit 1
  fi
  log_success "hook Job ${ns}/${job} succeeded at ${completed} (after the deny)."
done

log_info "6. VictoriaMetrics cnpg scrape of postgres-main..."
kubectl -n platform-system port-forward --address=127.0.0.1 svc/victoria-metrics :8428 >"${CHECK_DIR}/pf.log" 2>&1 &
PF_PID=$!
VM=""
for _ in $(seq 1 100); do
  port="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\).*/\1/p' "${CHECK_DIR}/pf.log" | head -1)"
  if [[ -n "${port}" ]]; then VM="http://127.0.0.1:${port}"; break; fi
  if ! kill -0 "${PF_PID}" 2>/dev/null; then break; fi
  sleep 0.2
done
if [[ -z "${VM}" ]]; then log_error "port-forward to platform-system/victoria-metrics failed"; exit 1; fi
rc=0
VM="${VM}" PRIMARY_START="${PRIMARY_START}" python3 - <<'PY' || rc=$?
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

base = os.environ["VM"]
start = datetime.datetime.strptime(os.environ["PRIMARY_START"], "%Y-%m-%dT%H:%M:%SZ").replace(
    tzinfo=datetime.timezone.utc).timestamp()


def query(expr):
    with urllib.request.urlopen(base + "/api/v1/query?" + urllib.parse.urlencode({"query": expr}), timeout=20) as r:
        body = json.load(r)
    return body["data"]["result"] if body.get("status") == "success" else []


up = query('up{job="cnpg",namespace="database"}')
ts = query('timestamp(up{job="cnpg",namespace="database"})')
if not up or not ts:
    sys.exit("FAIL: no cnpg scrape series for namespace database")
if any(float(s["value"][1]) != 1 for s in up):
    sys.exit("FAIL: cnpg scrape of postgres-main is down: " + json.dumps([s["metric"].get("pod") for s in up]))
newest = max(float(s["value"][1]) for s in ts)
if newest < start:
    sys.exit(f"FAIL: newest cnpg scrape {newest} predates the instance start {start}")
print(f"PASS: cnpg scrape up=1 on {len(up)} series, newest sample {datetime.datetime.fromtimestamp(newest, datetime.timezone.utc):%H:%M:%SZ}")
PY
if [[ "${rc}" -ne 0 ]]; then log_error "VictoriaMetrics -> postgres-main:9187 scrape check failed"; exit 1; fi
kill "${PF_PID}" >/dev/null 2>&1 || true
wait "${PF_PID}" 2>/dev/null || true
PF_PID=""
log_success "VictoriaMetrics scrapes postgres-main:9187 under the deny."

log_info "7. Ingress: only the listed callers reach postgres-main..."
POD_IP="$(kubectl -n "${NS}" get pod "${PRIMARY}" -o jsonpath='{.status.podIP}')"
probe default db-netpol-default
probe "${NS}" db-netpol-plain
probe "${NS}" db-netpol-hook app=db-roles-setup
for port in 5432 8000 9187; do
  expect_blocked "default -> ${PRIMARY}:${port}" "$(curl_exit default db-netpol-default "http://${POD_IP}:${port}/")"
  expect_blocked "unlabeled database pod -> ${PRIMARY}:${port}" "$(curl_exit "${NS}" db-netpol-plain "http://${POD_IP}:${port}/")"
done
expect_blocked "default -> ${PG_HOST}:5432" "$(curl_exit default db-netpol-default "http://${PG_HOST}:5432/")"
expect_blocked "unlabeled database pod -> seaweedfs-s3:8333" \
  "$(curl_exit "${NS}" db-netpol-plain http://seaweedfs-s3.storage.svc.cluster.local:8333/)"
expect_blocked "unlabeled database pod -> 1.1.1.1:443" "$(curl_exit "${NS}" db-netpol-plain https://1.1.1.1/)"
expect_reached "hook stand-in (app=db-roles-setup) -> ${PG_HOST}:5432" \
  "$(curl_exit "${NS}" db-netpol-hook "http://${PG_HOST}:5432/")"
expect_blocked "hook stand-in -> ${PRIMARY}:8000" "$(curl_exit "${NS}" db-netpol-hook "http://${POD_IP}:8000/")"
expect_blocked "hook stand-in -> seaweedfs-s3:8333" \
  "$(curl_exit "${NS}" db-netpol-hook http://seaweedfs-s3.storage.svc.cluster.local:8333/)"

log_success "[TEST 41] database default-deny is enforced and postgres-main, its backups, metrics and clients still work."

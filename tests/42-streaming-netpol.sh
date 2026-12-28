#!/usr/bin/env bash
# LIVE: streaming namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-STR-1).
# Checks that 03b-streaming-network-policy.yaml is deployed and enforced by Cilium, and that Kafka, both operators,
# Debezium, the clickstream generator and Flink still work under it:
#   every long-lived pod started after default-deny-all (so its API watches, Kafka sessions and catalog/S3
#     connections were opened under the deny); Kafka, its topics and the FlinkDeployment Ready; the shop-cdc
#     connector and the three beluga- Flink jobs RUNNING; the hook Jobs succeeded after the deny;
#   data moves: the clickstream topic and the Debezium heartbeat topic grow (end offsets read by
#     scripts/common/kafka_probe.py in clickstream-gen over its own listener, #613: no Kafka CLI JVM in a broker
#     pod), every Flink job completes a new checkpoint (S3, Lakekeeper,
#     Keycloak commit path), the VictoriaMetrics flink scrape is up;
#   egress from the JobManager, Debezium Connect, a broker and clickstream-gen: required destinations connect,
#     everything else (other namespaces' services, the gateway host sso.<baseDomain>, an internet address, the
#     API server where no CiliumNetworkPolicy grants it) is dropped; Connect and clickstream-gen reach Kafka only
#     on the SCRAM TLS listener while it is enabled (9092 dropped, D-KTLS-2/4); the JobManager too (9092 dropped, the
#     Flink SQL cutover D-KTLS-5b);
#   ingress: a pod in `default` and an unlabeled pod in `streaming` reach none of the Kafka internal ports
#     (9090/9091/8443), Connect 8083 or the JobManager (8081/6123/9249); the unlabeled pod has no egress beyond
#     DNS; a stand-in with the hook label app=debezium-register-shop reaches Connect 8083 and nothing else.
#   `default` -> the Kafka client listener (9095, or 9092 in the dev profile) is dropped: the listeners carry
#     networkPolicyPeers, so Strimzi's generated policy no longer admits any source (D-NP-STR-1 residual closed).
# Restart-aware: a pod older than the deny fails the run with its restart command (a broker roll makes RF=1
# partitions briefly unavailable, so this script never restarts anything itself).
# Writes: three throwaway curl pods (label purpose=tmp-netpol-check; one in `default`, two in `streaming`) and a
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
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39, tests/40, tests/41).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="streaming"
PROBE_IMAGE="curlimages/curl:8.23.0@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93"
BOOTSTRAP="beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local"
CONNECT="debezium-connect.streaming.svc.cluster.local"
PG_HOST="postgres-main-rw.database.svc.cluster.local"
S3_HOST="seaweedfs-s3.storage.svc.cluster.local"
LK_HOST="lakekeeper.lakehouse.svc.cluster.local"
KC_HOST="keycloak.iam.svc.cluster.local"
LDAP_HOST="openldap.iam.svc.cluster.local"
API_HOST="kubernetes.default.svc.cluster.local"
PROBES=("default str-netpol-default" "${NS} str-netpol-plain" "${NS} str-netpol-hook")
CHECKPOINT_WAIT_SECONDS="${CHECKPOINT_WAIT_SECONDS:-180}"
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
# (streaming audits at restricted). Only the hook stand-in carries an app label the allows select.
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

# curl_exit <ns> <pod> [-c container] <curl args...>: curl's exit code only (28 = timeout/dropped; anything else =
# the TCP connection was made, e.g. 52/56 when a non-HTTP port closes an HTTP request).
curl_exit() {
  local ns="$1" pod="$2"; shift 2
  local container=()
  if [[ "${1:-}" == "-c" ]]; then container=(-c "$2"); shift 2; fi
  local rc=0
  kubectl -n "${ns}" exec "${pod}" ${container[@]+"${container[@]}"} -- curl -sk --max-time 6 -o /dev/null "$@" >/dev/null 2>&1 || rc=$?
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

# bash_tcp <pod> <host> <port>: TCP connect from a broker (bash /dev/tcp; the Kafka image has no curl timeout
# semantics we rely on). 0 connected, 124 timeout (dropped), anything else refused/unresolvable.
bash_tcp() {
  local rc=0
  kubectl -n "${NS}" exec "$1" -c kafka -- timeout 6 bash -c "exec 3<>/dev/tcp/$2/$3" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

# py_tcp <host> <port>: TCP connect from clickstream-gen (python image, no curl). 0 connected, 3 timeout, else 4.
py_tcp() {
  local rc=0
  kubectl -n "${NS}" exec deploy/clickstream-gen -c producer -- python -c "
import socket, sys
try:
    socket.create_connection(('$1', $2), timeout=6).close()
except socket.timeout:
    sys.exit(3)
except OSError:
    sys.exit(4)
" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

# offset_sum <topic>: sum of the end offsets, read by scripts/common/kafka_probe.py inside clickstream-gen over its
# own Kafka listener (#613: never a Kafka CLI JVM in a broker's cgroup). Prints nothing and fails when the probe
# fails or prints a malformed line, so a missing topic or a broken path cannot pass as "0 -> 0".
offset_sum() {
  local out line s=0
  out="$(kubectl -n "${NS}" exec -i deploy/clickstream-gen -c producer -- python - end-offsets "$1" \
    < "${SCRIPT_DIR}/../scripts/common/kafka_probe.py")" || return 1
  while IFS= read -r line; do
    [[ "${line}" == "$1:"* && "${line##*:}" =~ ^[0-9]+$ ]] || return 1
    s=$((s + ${line##*:}))
  done <<<"${out}"
  echo "${s}"
}

log_info "[TEST 42] streaming default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed..."
for np in default-deny-all allow-cluster-dns kafka-ingress kafka-egress strimzi-operator-egress \
  kafka-entity-operator-egress debezium-connect-ingress debezium-connect-egress debezium-register-shop-egress \
  clickstream-gen-egress flink-cluster-ingress flink-cluster-egress flink-sql-submit-egress flink-operator-egress \
  strimzi-operator-metrics-ingress; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "NetworkPolicy ${NS}/${np} not found"
    exit 1
  fi
done
for cnp in strimzi-operator-kube-apiserver-egress kafka-entity-operator-kube-apiserver-egress kafka-broker-kube-apiserver-egress \
  flink-cluster-kube-apiserver-egress flink-operator-kube-apiserver-egress clickstream-gen-package-index-egress; do
  if ! kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" >/dev/null 2>&1; then
    log_error "CiliumNetworkPolicy ${NS}/${cnp} not found (the Cilium switches set to false are unsupported under the deny)"
    exit 1
  fi
done
log_success "14 NetworkPolicies + 6 CiliumNetworkPolicies present."
STRIMZI_NPS="$(kubectl -n "${NS}" get networkpolicy -l app.kubernetes.io/managed-by=strimzi-cluster-operator \
  -o jsonpath='{.items[*].metadata.name}')"
log_info "Strimzi-generated NetworkPolicies (additive, not in git): ${STRIMZI_NPS:-none}"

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

log_info "2. Long-lived pods started under the deny..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
# selector|restart command (none of these restarts happens here).
RESTARTS=(
  "strimzi.io/name=beluga-kafka-kafka|kubectl -n ${NS} annotate strimzipodset beluga-kafka-mixed strimzi.io/manual-rolling-update=true (Strimzi rolls one broker at a time; RF=1 partitions pause while their broker restarts)"
  "strimzi.io/name=beluga-kafka-entity-operator|kubectl -n ${NS} rollout restart deployment/beluga-kafka-entity-operator"
  "strimzi.io/kind=cluster-operator|kubectl -n ${NS} rollout restart deployment/strimzi-cluster-operator"
  "app.kubernetes.io/name=flink-kubernetes-operator|kubectl -n ${NS} rollout restart deployment/flink-kubernetes-operator"
  "app=debezium-connect|kubectl -n ${NS} rollout restart deployment/debezium-connect"
  "app=clickstream-gen|kubectl -n ${NS} rollout restart deployment/clickstream-gen"
  "app=flink-cluster|kubectl -n ${NS} delete pod -l app=flink-cluster (Kubernetes HA restores the jobs from their last checkpoint)"
)
stale=0
for entry in "${RESTARTS[@]}"; do
  selector="${entry%%|*}" restart="${entry#*|}"
  pods="$(kubectl -n "${NS}" get pods -l "${selector}" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.name} {.status.startTime}{"\n"}{end}')"
  if [[ -z "${pods}" ]]; then log_error "no Running pod for ${selector}"; exit 1; fi
  while read -r pod started; do
    # RFC 3339 UTC timestamps of the same form compare lexically.
    if [[ "${started}" < "${DENY_CREATED}" ]]; then
      log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}). Restart: ${restart}"
      stale=1
    else
      log_success "${pod} started ${started} (deny created ${DENY_CREATED})."
    fi
  done <<<"${pods}"
done
if [[ "${stale}" -ne 0 ]]; then
  log_error "restart the pods above, wait until they are Ready, then re-run"
  exit 1
fi

log_info "3. Kafka, topics, FlinkDeployment, connector, Flink jobs and hook Jobs healthy..."
kubectl -n "${NS}" wait --for=condition=Ready kafka/beluga-kafka --timeout=600s >/dev/null
kubectl -n "${NS}" wait --for=condition=Ready kafkatopic --all --timeout=300s >/dev/null
log_success "Kafka beluga-kafka and every KafkaTopic Ready (entity operator reconciles under the deny)."
IFS='|' read -r jm_status lifecycle <<<"$(kubectl -n "${NS}" get flinkdeployment flink-cluster \
  -o jsonpath='{.status.jobManagerDeploymentStatus}|{.status.lifecycleState}')"
if [[ "${jm_status}" != "READY" || "${lifecycle}" != "STABLE" ]]; then
  log_error "FlinkDeployment flink-cluster: jobManagerDeploymentStatus=${jm_status:-?} lifecycleState=${lifecycle:-?} (operator -> JobManager 8081 or API path)"
  exit 1
fi
log_success "FlinkDeployment flink-cluster READY/STABLE (Flink operator observes the JobManager under the deny)."
deadline=$((SECONDS + 300))
while :; do
  status="$(kubectl -n "${NS}" exec deploy/debezium-connect -- curl -s --max-time 10 \
    http://localhost:8083/connectors/shop-cdc/status 2>/dev/null || true)"
  if STATUS="${status}" python3 -c '
import json, os, sys
s = json.loads(os.environ["STATUS"])
ok = s["connector"]["state"] == "RUNNING" and s["tasks"] and all(t["state"] == "RUNNING" for t in s["tasks"])
sys.exit(0 if ok else 1)' 2>/dev/null; then break; fi
  if (( SECONDS >= deadline )); then log_error "connector shop-cdc not RUNNING: ${status:-no answer}"; exit 1; fi
  sleep 10
done
log_success "Debezium connector shop-cdc and its task RUNNING."
JM_POD="$(kubectl -n "${NS}" get pods -l app=flink-cluster,component=jobmanager --field-selector=status.phase=Running \
  -o jsonpath='{.items[0].metadata.name}')"
jm_rest() { kubectl -n "${NS}" exec "${JM_POD}" -c flink-main-container -- curl -s --max-time 10 "http://localhost:8081$1"; }
OVERVIEW="$(jm_rest /jobs/overview)"
JIDS="$(OVERVIEW="${OVERVIEW}" python3 -c '
import json, os, sys
jobs = {j["name"]: j for j in json.loads(os.environ["OVERVIEW"])["jobs"] if j["state"] == "RUNNING"}
want = ["beluga-events_sessionization", "beluga-cdc_orders", "beluga-cdc_customers"]
missing = [n for n in want if n not in jobs]
if missing:
    # stdout, so the message reaches JIDS and the log line below; stderr would leave JIDS empty.
    print("not RUNNING: " + ", ".join(missing))
    sys.exit(1)
print(" ".join(jobs[n]["jid"] for n in want))')" || { log_error "Flink jobs: ${JIDS:-overview unavailable}"; exit 1; }
log_success "three beluga- Flink jobs RUNNING."
for job in debezium-register-shop flink-sql-submit; do
  if ! kubectl -n "${NS}" get job "${job}" >/dev/null 2>&1; then
    log_error "hook Job ${NS}/${job} not found: run an ArgoCD sync of beluga-data and re-run"
    exit 1
  fi
  IFS='|' read -r succeeded completed <<<"$(kubectl -n "${NS}" get job "${job}" -o jsonpath='{.status.succeeded}|{.status.completionTime}')"
  if [[ "${succeeded:-0}" -lt 1 || -z "${completed:-}" || "${completed}" < "${DENY_CREATED}" ]]; then
    log_error "hook Job ${NS}/${job}: succeeded=${succeeded:-0} completed=${completed:-never}, not a successful run after the deny (${DENY_CREATED}): sync beluga-data and re-run"
    exit 1
  fi
  log_success "hook Job ${NS}/${job} succeeded at ${completed} (after the deny)."
done

log_info "4. Data moves: topics grow, every Flink job completes a new checkpoint..."
# Plain "key value" lines instead of associative arrays (macOS ships bash 3.2).
TOPICS=(events.clickstream __debezium-heartbeat.cdc.shop)
BEFORE=""
for topic in "${TOPICS[@]}"; do
  sum="$(offset_sum "${topic}")" || { log_error "end offsets of ${topic} unreadable (clickstream-gen Kafka probe)"; exit 1; }
  BEFORE="${BEFORE}${topic} ${sum}"$'\n'
done
checkpoints() { # <jid>: completed checkpoint count
  jm_rest "/jobs/$1/checkpoints" | python3 -c 'import json, sys; print(json.load(sys.stdin)["counts"]["completed"])'
}
CP=""
for jid in ${JIDS}; do CP="${CP}${jid} $(checkpoints "${jid}")"$'\n'; done
deadline=$((SECONDS + CHECKPOINT_WAIT_SECONDS))
pending="${JIDS}"
while [[ -n "${pending}" ]]; do
  next=""
  for jid in ${pending}; do
    start="$(awk -v k="${jid}" '$1 == k { print $2 }' <<<"${CP}")"
    if [[ "$(checkpoints "${jid}")" -le "${start}" ]]; then next="${next} ${jid}"; fi
  done
  pending="${next# }"
  if [[ -z "${pending}" ]]; then break; fi
  if (( SECONDS >= deadline )); then
    log_error "no new completed checkpoint within ${CHECKPOINT_WAIT_SECONDS}s for job(s): ${pending} (S3, Lakekeeper or Keycloak path)"
    exit 1
  fi
  sleep 15
done
log_success "every Flink job completed a new checkpoint (S3 state + Iceberg commit through Lakekeeper)."
for topic in "${TOPICS[@]}"; do
  before="$(awk -v k="${topic}" '$1 == k { print $2 }' <<<"${BEFORE}")"
  after="$(offset_sum "${topic}")" || { log_error "end offsets of ${topic} unreadable (clickstream-gen Kafka probe)"; exit 1; }
  if [[ "${after}" -le "${before}" ]]; then
    log_error "topic ${topic} did not grow (${before} -> ${after}): producer or broker 9092/9095 path"
    exit 1
  fi
  log_success "topic ${topic} grew ${before} -> ${after}."
done

log_info "5. Required and denied egress..."
# The SCRAM TLS listener port (D-KTLS-1); empty when strimzi.scramTlsListener.enabled=false.
TLS_PORT="$(kubectl -n "${NS}" get kafka beluga-kafka -o jsonpath='{.spec.kafka.listeners[?(@.name=="tls")].port}')"
# D-KTLS-5b: with the TLS listener the Flink jobs reach Kafka on it only (9092 dropped, checked below);
# without it (escape hatch) they use 9092.
JM_REACHED=("${S3_HOST}:8333" "${LK_HOST}:8181" "${API_HOST}:443")
JM_KAFKA_BLOCKED=()
if [[ -n "${TLS_PORT}" ]]; then
  JM_REACHED+=("${BOOTSTRAP}:${TLS_PORT}")
  JM_KAFKA_BLOCKED+=("${BOOTSTRAP}:9092")
else
  JM_REACHED+=("${BOOTSTRAP}:9092")
fi
for target in "${JM_REACHED[@]}"; do
  expect_reached "JobManager -> ${target}" "$(curl_exit "${NS}" "${JM_POD}" -c flink-main-container "http://${target}/")"
done
if kubectl -n "${NS}" get networkpolicy flink-cluster-egress -o jsonpath='{.spec.egress[*].to[*].podSelector.matchLabels.app}' | grep -qw keycloak; then
  expect_reached "JobManager -> ${KC_HOST}:8080" "$(curl_exit "${NS}" "${JM_POD}" -c flink-main-container "http://${KC_HOST}:8080/")"
fi
for target in ${JM_KAFKA_BLOCKED[@]+"${JM_KAFKA_BLOCKED[@]}"} "${PG_HOST}:5432" "${LDAP_HOST}:389" "${CONNECT}:8083" "sso.${BASE_DOMAIN}:443" "1.1.1.1:443"; do
  expect_blocked "JobManager -> ${target}" "$(curl_exit "${NS}" "${JM_POD}" -c flink-main-container "http://${target}/")"
done
# D-KTLS-4: with the TLS listener Connect reaches Kafka on it only and 9092 is dropped; without it, on 9092.
CONNECT_REACHED=("${PG_HOST}:5432")
CONNECT_BLOCKED=("${S3_HOST}:8333" "${LK_HOST}:8181" "${API_HOST}:443" "1.1.1.1:443")
if [[ -n "${TLS_PORT}" ]]; then
  CONNECT_REACHED+=("${BOOTSTRAP}:${TLS_PORT}")
  CONNECT_BLOCKED+=("${BOOTSTRAP}:9092")
else
  CONNECT_REACHED+=("${BOOTSTRAP}:9092")
fi
for target in "${CONNECT_REACHED[@]}"; do
  expect_reached "debezium-connect -> ${target}" "$(curl_exit "${NS}" deploy/debezium-connect "http://${target}/")"
done
for target in "${CONNECT_BLOCKED[@]}"; do
  expect_blocked "debezium-connect -> ${target}" "$(curl_exit "${NS}" deploy/debezium-connect "http://${target}/")"
done
# ${API_HOST} 443: kafka-broker-kube-apiserver-egress (D-NP-STREAM-API-1, the start-up Secret reads).
# broker -> broker 9092 exists only in the insecure dev profile (no TLS listener; D-KTLS-5c removed the plain listener
# and its rules everywhere else).
BROKER_REACHED=("beluga-kafka-mixed-1.beluga-kafka-kafka-brokers.streaming.svc 9090" "${API_HOST} 443")
if [[ -z "${TLS_PORT}" ]]; then BROKER_REACHED+=("beluga-kafka-mixed-1.beluga-kafka-kafka-brokers.streaming.svc 9092"); fi
for target in "${BROKER_REACHED[@]}"; do
  read -r h port <<<"${target}"
  rc="$(bash_tcp beluga-kafka-mixed-0 "${h}" "${port}")"
  if [[ "${rc}" -ne 0 ]]; then log_error "broker -> ${h}:${port}: not connected (rc=${rc}; 124 = dropped)"; exit 1; fi
  log_success "broker -> ${h}:${port}: connected."
done
for target in "${S3_HOST} 8333" "${PG_HOST} 5432" "1.1.1.1 443"; do
  read -r h port <<<"${target}"
  rc="$(bash_tcp beluga-kafka-mixed-0 "${h}" "${port}")"
  if [[ "${rc}" -ne 124 ]]; then log_error "broker -> ${h}:${port}: must be dropped (rc=${rc})"; exit 1; fi
  log_success "broker -> ${h}:${port}: blocked (timeout)."
done
if [[ -n "${TLS_PORT}" ]]; then
  for target in "${BOOTSTRAP} ${TLS_PORT}" "pypi.org 443"; do
    read -r h port <<<"${target}"
    rc="$(py_tcp "${h}" "${port}")"
    if [[ "${rc}" -ne 0 ]]; then log_error "clickstream-gen -> ${h}:${port}: not connected (rc=${rc}; 3 = dropped)"; exit 1; fi
    log_success "clickstream-gen -> ${h}:${port}: connected."
  done
  for target in "${BOOTSTRAP} 9092" "1.1.1.1 443" "${S3_HOST} 8333"; do
    read -r h port <<<"${target}"
    rc="$(py_tcp "${h}" "${port}")"
    if [[ "${rc}" -ne 3 ]]; then log_error "clickstream-gen -> ${h}:${port}: must be dropped (rc=${rc})"; exit 1; fi
    log_success "clickstream-gen -> ${h}:${port}: blocked (timeout)."
  done
fi

log_info "6. VictoriaMetrics flink scrape of the JobManager..."
JM_START="$(kubectl -n "${NS}" get pod "${JM_POD}" -o jsonpath='{.status.startTime}')"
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
VM="${VM}" JM_START="${JM_START}" python3 - <<'PY' || rc=$?
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

base = os.environ["VM"]
start = datetime.datetime.strptime(os.environ["JM_START"], "%Y-%m-%dT%H:%M:%SZ").replace(
    tzinfo=datetime.timezone.utc).timestamp()


def query(expr):
    with urllib.request.urlopen(base + "/api/v1/query?" + urllib.parse.urlencode({"query": expr}), timeout=20) as r:
        body = json.load(r)
    return body["data"]["result"] if body.get("status") == "success" else []


up = query('up{job="flink"}')
ts = query('timestamp(up{job="flink"})')
if not up or not ts:
    sys.exit("FAIL: no flink scrape series")
if any(float(s["value"][1]) != 1 for s in up):
    sys.exit("FAIL: flink scrape of the JobManager is down")
newest = max(float(s["value"][1]) for s in ts)
if newest < start:
    sys.exit(f"FAIL: newest flink scrape {newest} predates the JobManager start {start}")
print(f"PASS: flink scrape up=1, newest sample {datetime.datetime.fromtimestamp(newest, datetime.timezone.utc):%H:%M:%SZ}")
PY
if [[ "${rc}" -ne 0 ]]; then log_error "VictoriaMetrics -> flink-cluster:9249 scrape check failed"; exit 1; fi
kill "${PF_PID}" >/dev/null 2>&1 || true
wait "${PF_PID}" 2>/dev/null || true
PF_PID=""
log_success "VictoriaMetrics scrapes the JobManager:9249 under the deny."

log_info "7. Ingress: only the listed callers reach Kafka's internal ports, Connect and Flink..."
BROKER_IP="$(kubectl -n "${NS}" get pod beluga-kafka-mixed-0 -o jsonpath='{.status.podIP}')"
CONNECT_IP="$(kubectl -n "${NS}" get pods -l app=debezium-connect --field-selector=status.phase=Running -o jsonpath='{.items[0].status.podIP}')"
JM_IP="$(kubectl -n "${NS}" get pod "${JM_POD}" -o jsonpath='{.status.podIP}')"
probe default str-netpol-default
probe "${NS}" str-netpol-plain
probe "${NS}" str-netpol-hook app=debezium-register-shop
for target in "${BROKER_IP}:9090" "${BROKER_IP}:9091" "${BROKER_IP}:8443" "${CONNECT_IP}:8083" \
  "${JM_IP}:8081" "${JM_IP}:6123" "${JM_IP}:9249"; do
  expect_blocked "default -> ${target}" "$(curl_exit default str-netpol-default "http://${target}/")"
  expect_blocked "unlabeled streaming pod -> ${target}" "$(curl_exit "${NS}" str-netpol-plain "http://${target}/")"
done
expect_blocked "unlabeled streaming pod -> ${BOOTSTRAP}:9092" "$(curl_exit "${NS}" str-netpol-plain "http://${BOOTSTRAP}:9092/")"
expect_blocked "unlabeled streaming pod -> 1.1.1.1:443" "$(curl_exit "${NS}" str-netpol-plain https://1.1.1.1/)"
expect_reached "hook stand-in (app=debezium-register-shop) -> ${CONNECT}:8083" \
  "$(curl_exit "${NS}" str-netpol-hook "http://${CONNECT}:8083/")"
expect_blocked "hook stand-in -> ${BOOTSTRAP}:9092" "$(curl_exit "${NS}" str-netpol-hook "http://${BOOTSTRAP}:9092/")"
expect_blocked "hook stand-in -> ${JM_IP}:8081" "$(curl_exit "${NS}" str-netpol-hook "http://${JM_IP}:8081/")"
expect_blocked "hook stand-in -> 1.1.1.1:443" "$(curl_exit "${NS}" str-netpol-hook https://1.1.1.1/)"
# D-KTLS-5c: with the TLS listener there is no 9092 listener at all, so only the TLS port is probed.
if [[ -n "${TLS_PORT}" ]]; then CLIENT_PORTS=("${TLS_PORT}"); else CLIENT_PORTS=(9092); fi
for port in "${CLIENT_PORTS[@]}"; do
  expect_blocked "default -> broker ${port} (listener networkPolicyPeers)" "$(curl_exit default str-netpol-default "http://${BROKER_IP}:${port}/")"
done

log_success "[TEST 42] streaming default-deny is enforced and Kafka, the operators, CDC, the generator and Flink still work."

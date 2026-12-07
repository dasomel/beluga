#!/usr/bin/env bash
# Beluga E2E Test 02: Ingestion & Debezium CDC Pipeline Verification

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

log_info "[TEST 02] Verifying Strimzi Kafka & Debezium CDC Pipeline..."

KUBECONFIG_PATH="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ -f "${KUBECONFIG_PATH}" ]]; then
  export KUBECONFIG="${KUBECONFIG_PATH}"
fi

# #613: Kafka is read by scripts/common/kafka_probe.py run in the clickstream-gen pod (pure Python, its own
# 256Mi limit, the generator's listener and KafkaUser), never by a Kafka CLI exec'd into a broker: each CLI
# is a second JVM in the broker's 2Gi cgroup and one OOMKilled beluga-kafka-mixed-0 on 2026-12-07.
KAFKA_PROBE="${SCRIPT_DIR}/../scripts/common/kafka_probe.py"
kafka_probe() {
  kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - "$@" < "${KAFKA_PROBE}"
}

log_info "1. Checking Kafka cluster status in namespace streaming..."
KAFKA_PODS=$(kubectl get pods -n streaming -l app.kubernetes.io/name=kafka --no-headers 2>/dev/null | grep -c "Running" || true)
KAFKA_PODS=${KAFKA_PODS:-0}
log_info "Active Kafka broker pod(s): ${KAFKA_PODS}"

log_info "2. Checking Debezium Kafka Connect pod (독립 Deployment, D6)..."
CONNECT_PODS=$(kubectl get pods -n streaming -l app=debezium-connect --no-headers 2>/dev/null | grep -c "Running" || true)
CONNECT_PODS=${CONNECT_PODS:-0}
log_info "Active Debezium Connect pod(s): ${CONNECT_PODS}"

if [[ ${KAFKA_PODS} -ge 1 && ${CONNECT_PODS} -ge 1 ]]; then
  log_success "Strimzi Kafka & Debezium CDC ingestion infrastructure is operational."
else
  log_error "Ingestion pods verification FAILED (Kafka: ${KAFKA_PODS}, Connect: ${CONNECT_PODS})."
  exit 1
fi

# 2026-12-01 (#521 broker roll): the connector went UNASSIGNED while its task still reported RUNNING,
# the replication slot went inactive and the CDC topics stopped growing. The old check looked at the
# task state only and passed. Steps 3, 5 and 6 each fail on one of those signals.
log_info "3. Checking shop-cdc connector and task state (Connect REST 실조회)..."
# A rebalance (for example right after a broker or Connect restart) briefly reports UNASSIGNED;
# retry for up to CDC_STATUS_WAIT_SECONDS before calling it a stall.
STATUS_WAIT="${CDC_STATUS_WAIT_SECONDS:-90}"
STATUS_DEADLINE=$((SECONDS + STATUS_WAIT))
while :; do
  STATUS_JSON=$(kubectl -n streaming exec deploy/debezium-connect -- \
    curl -sf --max-time 10 http://localhost:8083/connectors/shop-cdc/status 2>/dev/null || true)
  if [[ -z "${STATUS_JSON}" ]]; then
    STATUS_PROBLEMS="status unavailable from the Connect REST API"
  else
    STATUS_PROBLEMS=$(printf '%s' "${STATUS_JSON}" | python3 -c '
import json, sys
s = json.load(sys.stdin)
problems = []
connector = s.get("connector") or {}
if connector.get("state") != "RUNNING":
    problems.append("connector state %s" % connector.get("state"))
tasks = s.get("tasks") or []
if not tasks:
    problems.append("no tasks")
for t in tasks:
    if t.get("state") != "RUNNING":
        problems.append("task %s state %s" % (t.get("id"), t.get("state")))
for w in [connector.get("worker_id")] + [t.get("worker_id") for t in tasks]:
    if not w or w.startswith("null:"):
        problems.append("worker id %s (REST advertised host unresolved, D-CDC-ADV-1)" % w)
        break
print("; ".join(problems))
' 2>&1 || echo "status JSON could not be parsed")
  fi
  [[ -z "${STATUS_PROBLEMS}" || ${SECONDS} -ge ${STATUS_DEADLINE} ]] && break
  log_info "shop-cdc not healthy yet (${STATUS_PROBLEMS}); retrying..."
  sleep 10
done
log_info "shop-cdc status: ${STATUS_JSON:-<none>}"
if [[ -n "${STATUS_PROBLEMS}" ]]; then
  log_error "shop-cdc is not healthy after ${STATUS_WAIT}s: ${STATUS_PROBLEMS}"
  exit 1
fi

# D-CDC-SECRET-1 (#609): the connector config holds the config-provider reference, not the DB password.
# Neither the Secret value nor the Connect responses are printed; only the verdict is logged.
log_info "3b. Checking shop-cdc config and tasks hold only the password reference (Connect REST 실조회)..."
# shellcheck disable=SC2016 # the literal config-provider reference, not a shell expansion
PW_REF='${dir:/pg-cdc:password}'
CONFIG_JSON=$(kubectl -n streaming exec deploy/debezium-connect -- \
  curl -sf --max-time 10 http://localhost:8083/connectors/shop-cdc/config 2>/dev/null || true)
TASKS_JSON=$(kubectl -n streaming exec deploy/debezium-connect -- \
  curl -sf --max-time 10 http://localhost:8083/connectors/shop-cdc/tasks 2>/dev/null || true)
DB_PASSWORD=$(kubectl -n streaming get secret postgres-admin-credential -o jsonpath='{.data.password}' 2>/dev/null \
  | base64 -d 2>/dev/null || true)
CONFIG_REF=$(printf '%s' "${CONFIG_JSON}" | python3 -c '
import json, sys
try:
    print("match" if json.load(sys.stdin).get("database.password") == sys.argv[1] else "mismatch")
except Exception:
    print("unparsable")
' "${PW_REF}" 2>/dev/null || echo "unparsable")
SECRET_PROBLEMS=""
[[ -n "${CONFIG_JSON}" ]] || SECRET_PROBLEMS+="config unavailable; "
[[ -n "${TASKS_JSON}" ]] || SECRET_PROBLEMS+="tasks unavailable; "
[[ -n "${DB_PASSWORD}" ]] || SECRET_PROBLEMS+="Secret streaming/postgres-admin-credential password unreadable; "
[[ "${CONFIG_REF}" == "match" ]] || SECRET_PROBLEMS+="config database.password is not the literal ${PW_REF} (${CONFIG_REF}); "
if [[ -n "${DB_PASSWORD}" ]]; then
  [[ "${CONFIG_JSON}" != *"${DB_PASSWORD}"* ]] || SECRET_PROBLEMS+="config contains the Secret value; "
  [[ "${TASKS_JSON}" != *"${DB_PASSWORD}"* ]] || SECRET_PROBLEMS+="tasks contain the Secret value; "
fi
unset DB_PASSWORD CONFIG_JSON TASKS_JSON
if [[ -n "${SECRET_PROBLEMS}" ]]; then
  log_error "shop-cdc password exposure check FAILED: ${SECRET_PROBLEMS}"
  exit 1
fi
log_success "shop-cdc config and tasks carry ${PW_REF}, not the DB password."

log_info "4. Checking CDC topics exist (Kafka metadata 실조회, clickstream-gen probe)..."
if ! CDC_TOPIC_LIST=$(kafka_probe topics cdc.shop.); then
  log_error "Kafka metadata unreadable through the clickstream-gen probe (pod down, listener or auth problem)."
  exit 1
fi
log_info "cdc.shop.* topics: $(tr '\n' ' ' <<<"${CDC_TOPIC_LIST}")"
MISSING_TOPICS=""
for topic in cdc.shop.public.orders cdc.shop.public.customers; do
  grep -qxF "${topic}" <<<"${CDC_TOPIC_LIST}" || MISSING_TOPICS+="${topic} "
done
if [[ -n "${MISSING_TOPICS}" ]]; then
  log_error "CDC topics missing from the Kafka cluster: ${MISSING_TOPICS}"
  exit 1
fi

log_info "5. Checking the PostgreSQL replication slot is active..."
PRIMARY=$(kubectl -n database get cluster postgres-main -o jsonpath='{.status.currentPrimary}' 2>/dev/null || true)
SLOT_ACTIVE=$(kubectl -n database exec "${PRIMARY:-postgres-main-1}" -c postgres -- \
  psql -X -U postgres -d shop -Atc \
  "SELECT active FROM pg_replication_slots WHERE slot_name = 'beluga_shop_slot'" 2>/dev/null || true)
log_info "beluga_shop_slot active: ${SLOT_ACTIVE:-<missing>}"
if [[ "${SLOT_ACTIVE}" != "t" ]]; then
  log_error "beluga_shop_slot is not active (Debezium is not reading WAL)."
  exit 1
fi

# Sum of both CDC topics' end offsets; fails (non-zero, no output) when the probe fails or a line is malformed.
cdc_end_offsets() {
  local out line total=0
  out=$(kafka_probe end-offsets cdc.shop.public.orders cdc.shop.public.customers) || return 1
  while IFS= read -r line; do
    [[ "${line}" =~ ^cdc\.shop\.public\.(orders|customers):[0-9]+:([0-9]+)$ ]] || return 1
    total=$((total + BASH_REMATCH[2]))
  done <<<"${out}"
  echo "${total}"
}

WINDOW="${CDC_PROGRESS_WINDOW_SECONDS:-45}"
log_info "6. Checking CDC end offsets advance over ${WINDOW}s while the shop generator writes..."
GEN_READY=$(kubectl -n database get deploy shop-gen -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)
if [[ "${GEN_READY:-0}" -lt 1 ]]; then
  log_warn "shop generator is not running (shop-gen ready replicas: ${GEN_READY:-0}); CDC progress not checked."
else
  BEFORE=$(cdc_end_offsets) || { log_error "CDC end offsets unreadable (clickstream-gen Kafka probe)."; exit 1; }
  sleep "${WINDOW}"
  AFTER=$(cdc_end_offsets) || { log_error "CDC end offsets unreadable (clickstream-gen Kafka probe)."; exit 1; }
  log_info "cdc.shop.public.{orders,customers} end offsets: ${BEFORE} -> ${AFTER}"
  if [[ "${AFTER}" -le "${BEFORE}" ]]; then
    log_error "CDC end offsets did not advance in ${WINDOW}s although the shop generator is writing (CDC stalled)."
    exit 1
  fi
fi
log_success "CDC pipeline verified end-to-end: connector and task RUNNING, slot active, topics present and advancing."

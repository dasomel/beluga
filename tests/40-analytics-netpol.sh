#!/usr/bin/env bash
# LIVE: analytics namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-ANA-1/2).
# Checks that 08b-analytics-network-policy.yaml is deployed and enforced by Cilium, and that every analytics pod
# still reaches what it needs:
#   Trino coordinator: Lakekeeper, SeaweedFS S3, OPA, OpenLDAP 389/636, Keycloak (only with the openfga rule),
#     the gateway host sso.<baseDomain> (JWKS) and its own internal HTTP port; denied: PostgreSQL, Superset,
#     the Kubernetes API, an internet address.
#   Trino worker (only when a trino-worker Deployment exists, trino.workerEnabled): the coordinator's discovery
#     port (Service trino:8080), Lakekeeper, SeaweedFS S3; denied: PostgreSQL.
#   Superset: PostgreSQL, Trino 8443, sso.<baseDomain> discovery through the gateway, pypi.org and
#     files.pythonhosted.org (Cilium FQDN allow); denied: Keycloak's in-cluster service, Lakekeeper,
#     github.com (an FQDN outside the allow), an internet address.
#   DAG task pod stand-in (label app=airflow-trino-task): Keycloak token endpoint and Trino 8443; denied: PostgreSQL.
#   Ingress: the gateway reaches Trino (/v1/info) and Superset (/health); a pod in `default` and an unlabeled pod
#     in `analytics` reach neither, and the unlabeled pod has no egress beyond DNS.
# It also requires the running Trino coordinator and Superset pods to be newer than default-deny-all, so their
# start (Superset's package install from the index, Trino's catalog/LDAP/OIDC start-up) happened under the deny.
# Writes: three throwaway curl pods (label purpose=tmp-netpol-check; one in `default`, two in `analytics`),
# deleted on exit. Reads no secret values; nothing sensitive is printed.
# BASE_DOMAIN: derived from the trino ApisixRoute; if BASE_DOMAIN is set it must match (AGENTS.md convention).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/28, tests/37, tests/39).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="analytics"
PROBE_IMAGE="curlimages/curl:8.23.0@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93"
TRINO_SVC="https://trino.analytics.svc.cluster.local:8443/v1/info"
SUPERSET_SVC="http://superset.analytics.svc.cluster.local:8088/health"
KEYCLOAK_TOKEN="http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token"
PG_URL="http://postgres-main-rw.database.svc.cluster.local:5432/"
PROBES=("default ana-netpol-default" "${NS} ana-netpol-plain" "${NS} ana-netpol-task")

# The probe's PID 1 (sleep) ignores SIGTERM, so delete with a 1s grace and wait (see tests/16).
cleanup() {
  local entry
  for entry in "${PROBES[@]}"; do
    kubectl -n "${entry%% *}" delete pod "${entry##* }" --ignore-not-found \
      --grace-period=1 --wait=true --timeout=60s >/dev/null 2>&1 || true
  done
  rm -rf "${CHECK_DIR}"
}
trap cleanup EXIT

# probe <namespace> <name> [extra label]: throwaway curl pod with the Pod Security `restricted` fields
# (analytics warns at restricted). Only the task stand-in carries an app label the allows select.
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

# curl_exit <ns> <pod> <curl args...>: curl's exit code only (28 = timeout/dropped, 0 = HTTP answered).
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

expect_reached() { # <desc> <rc>: any exit other than 28 (timeout) means the TCP connection was made
  if [[ "$2" -eq 28 ]]; then
    log_error "$1: must be reachable but timed out (dropped)"
    exit 1
  fi
  log_success "$1: reached (curl exit=$2)."
}

# newest_running <selector>: the name of a Running, not-terminating pod for the selector.
newest_running() {
  kubectl -n "${NS}" get pods -l "$1" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.metadata.name}{"\n"}{end}' | awk -F'|' '$1 == "" {print $2; exit}'
}

log_info "[TEST 40] analytics default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed..."
for np in default-deny-all allow-cluster-dns trino-ingress trino-egress superset-ingress superset-egress \
  superset-dashboard-import-egress airflow-trino-task-egress; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "NetworkPolicy ${NS}/${np} not found"
    exit 1
  fi
done
if ! kubectl -n "${NS}" get ciliumnetworkpolicy superset-package-index-egress >/dev/null 2>&1; then
  log_error "CiliumNetworkPolicy ${NS}/superset-package-index-egress not found"
  exit 1
fi
log_success "8 NetworkPolicies + 1 CiliumNetworkPolicy present."

HOST="$(kubectl -n "${NS}" get apisixroute trino -o jsonpath='{.spec.http[0].match.hosts[0]}')"
ROUTE_DOMAIN="${HOST#trino.}"
if [[ -z "${HOST}" || "${ROUTE_DOMAIN}" == "${HOST}" ]]; then
  log_error "cannot derive baseDomain from ApisixRoute ${NS}/trino (host='${HOST}')"
  exit 1
fi
if [[ -n "${BASE_DOMAIN:-}" && "${BASE_DOMAIN}" != "${ROUTE_DOMAIN}" ]]; then
  log_error "BASE_DOMAIN=${BASE_DOMAIN} but the cluster's trino route uses ${ROUTE_DOMAIN}: wrong cluster?"
  exit 1
fi
BASE_DOMAIN="${ROUTE_DOMAIN}"
SUPERSET_HOST="superset.${BASE_DOMAIN}"
log_info "baseDomain from the trino route: ${BASE_DOMAIN}"
KEYCLOAK_RULE="$(kubectl -n "${NS}" get networkpolicy trino-egress -o json | grep -c '"app": "keycloak"' || true)"

log_info "2. Trino and Superset Ready and started under the deny..."
kubectl -n "${NS}" rollout status deployment/trino-coordinator --timeout=600s >/dev/null
kubectl -n "${NS}" rollout status deployment/superset --timeout=900s >/dev/null
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
TRINO_POD="$(newest_running app=trino,role=coordinator)"
SUPERSET_POD="$(newest_running app=superset)"
for entry in "trino-coordinator ${TRINO_POD}" "superset ${SUPERSET_POD}"; do
  deploy="${entry%% *}" pod="${entry##* }"
  if [[ -z "${pod}" ]]; then log_error "no running ${deploy} pod"; exit 1; fi
  started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
  # RFC 3339 UTC timestamps of the same form compare lexically.
  if [[ "${started}" < "${DENY_CREATED}" ]]; then
    log_error "${deploy} pod ${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start path is unproven under the deny. Run 'kubectl -n ${NS} rollout restart deployment/${deploy}' and re-run."
    exit 1
  fi
  log_success "${deploy} pod ${pod} started ${started} (deny created ${DENY_CREATED})."
done

log_info "3. Required and denied egress from the Trino coordinator..."
# trino_tcp <pod> <host> <port>: 0 connected, 124 timeout (dropped), anything else refused/unresolvable.
trino_tcp() {
  local rc=0
  kubectl -n "${NS}" exec "$1" -c trino -- timeout 6 bash -c "exec 3<>/dev/tcp/$2/$3" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}
# expect_tcp <label> <pod> <connected|blocked> <host port>...
expect_tcp() {
  local label="$1" pod="$2" want="$3" target h port rc
  shift 3
  for target in "$@"; do
    read -r h port <<<"${target}"
    rc="$(trino_tcp "${pod}" "${h}" "${port}")"
    if [[ "${want}" == connected && "${rc}" -ne 0 ]]; then
      log_error "${label} -> ${target/ /:}: not connected (rc=${rc}; 124 = dropped)"; exit 1
    fi
    if [[ "${want}" == blocked && "${rc}" -ne 124 ]]; then
      log_error "${label} -> ${target/ /:}: must be dropped (rc=${rc})"; exit 1
    fi
    if [[ "${want}" == connected ]]; then log_success "${label} -> ${target/ /:}: connected."
    else log_success "${label} -> ${target/ /:}: blocked (timeout)."; fi
  done
}
REQUIRED=(
  "lakekeeper.lakehouse.svc.cluster.local 8181"
  "seaweedfs-s3.storage.svc.cluster.local 8333"
  "opa.iam.svc.cluster.local 8181"
  "openldap.iam.svc.cluster.local 389"
  "openldap.iam.svc.cluster.local 636"
  "sso.${BASE_DOMAIN} 443"
  "trino.analytics.svc.cluster.local 8080"
)
if [[ "${KEYCLOAK_RULE}" -gt 0 ]]; then REQUIRED+=("keycloak.iam.svc.cluster.local 8080"); fi
expect_tcp Trino "${TRINO_POD}" connected "${REQUIRED[@]}"
expect_tcp Trino "${TRINO_POD}" blocked "postgres-main-rw.database.svc.cluster.local 5432" \
  "superset.analytics.svc.cluster.local 8088" "kubernetes.default.svc.cluster.local 443" "1.1.1.1 443"

# trino.workerEnabled (profile-full): the worker loads the same catalog files and announces itself to the
# coordinator through the discovery URI http://trino:<port> (Service trino selects role=coordinator).
if kubectl -n "${NS}" get deployment trino-worker >/dev/null 2>&1; then
  log_info "3b. Required and denied egress from the Trino worker..."
  kubectl -n "${NS}" rollout status deployment/trino-worker --timeout=600s >/dev/null
  WORKER_POD="$(newest_running app=trino,role=worker)"
  if [[ -z "${WORKER_POD}" ]]; then log_error "no running trino-worker pod"; exit 1; fi
  expect_tcp "Trino worker" "${WORKER_POD}" connected "trino.analytics.svc.cluster.local 8080" \
    "lakekeeper.lakehouse.svc.cluster.local 8181" "seaweedfs-s3.storage.svc.cluster.local 8333"
  expect_tcp "Trino worker" "${WORKER_POD}" blocked "postgres-main-rw.database.svc.cluster.local 5432"
else
  log_info "3b. No trino-worker Deployment (trino.workerEnabled=false): worker checks skipped."
fi

log_info "4. Required and denied egress from the Superset pod..."
rc=0
kubectl -n "${NS}" exec -i "${SUPERSET_POD}" -c superset -- env BASE_DOMAIN="${BASE_DOMAIN}" python3 - <<'PY' || rc=$?
import os
import socket
import sys
import urllib.request

domain = os.environ["BASE_DOMAIN"]
failures = []


def check(desc, ok, detail=""):
    print(("PASS: " if ok else "FAIL: ") + desc + (f" ({detail})" if detail else ""))
    if not ok:
        failures.append(desc)


def tcp(host, port, timeout=6.0):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return "connected"
    except socket.timeout:
        return "timeout"
    except OSError as error:
        return type(error).__name__


for desc, host, port in (
    ("PostgreSQL", "postgres-main-rw.database.svc.cluster.local", 5432),
    ("Trino 8443", "trino.analytics.svc.cluster.local", 8443),
    ("pypi.org (FQDN allow)", "pypi.org", 443),
    ("files.pythonhosted.org (FQDN allow)", "files.pythonhosted.org", 443),
):
    result = tcp(host, port)
    check(f"Superset -> {desc}", result == "connected", result)

try:
    # REQUESTS_CA_BUNDLE/SSL_CERT_FILE point at the merged bundle with the internal CA (08-superset.yaml).
    with urllib.request.urlopen(f"https://sso.{domain}/realms/beluga/.well-known/openid-configuration", timeout=10) as r:
        check("Superset -> sso discovery through the gateway", r.status == 200, f"HTTP {r.status}")
except Exception as error:
    check("Superset -> sso discovery through the gateway", False, type(error).__name__)

for desc, host, port in (
    ("keycloak in-cluster (Superset uses the gateway host)", "keycloak.iam.svc.cluster.local", 8080),
    ("lakekeeper", "lakekeeper.lakehouse.svc.cluster.local", 8181),
    ("github.com (FQDN not in the allow)", "github.com", 443),
    ("internet 1.1.1.1:443", "1.1.1.1", 443),
):
    result = tcp(host, port)
    check(f"Superset -> {desc} blocked", result == "timeout", result)

sys.exit(1 if failures else 0)
PY
if [[ "${rc}" -ne 0 ]]; then
  log_error "Superset pod flow checks failed (see FAIL lines above)"
  exit 1
fi
log_success "Superset pod: required flows reached, unlisted flows blocked."

log_info "5. DAG task pod stand-in (app=airflow-trino-task)..."
# The stand-in only proves the policy; the real task pods get the label from the DAG files the running
# scheduler loaded (D-NP-ANA-3: subPath mounts, rolled by checksum/dags). Wait for the rollout first so
# deploy/airflow-webserver does not resolve to an old pod that still runs the previous DAG files.
kubectl -n orchestration rollout status deploy/airflow-webserver --timeout=300s >/dev/null
for dag in dbt_shop_medallion.py iceberg_maintenance.py; do
  if ! kubectl -n orchestration exec deploy/airflow-webserver -c airflow -- \
      grep -q 'airflow-trino-task' "/opt/airflow/dags/${dag}"; then
    log_error "running Airflow ${dag} lacks the app=airflow-trino-task label: restart airflow-webserver"
    exit 1
  fi
done
log_success "running Airflow DAGs label their task pods app=airflow-trino-task."
probe "${NS}" ana-netpol-task app=airflow-trino-task
expect_reached "task pod -> trino:8443" "$(curl_exit "${NS}" ana-netpol-task "${TRINO_SVC}")"
expect_reached "task pod -> keycloak token endpoint" "$(curl_exit "${NS}" ana-netpol-task -X POST "${KEYCLOAK_TOKEN}")"
expect_blocked "task pod -> postgres:5432" "$(curl_exit "${NS}" ana-netpol-task "${PG_URL}")"

log_info "6. Ingress: only the listed callers reach Trino and Superset..."
probe default ana-netpol-default
probe "${NS}" ana-netpol-plain
expect_blocked "default -> trino:8443" "$(curl_exit default ana-netpol-default "${TRINO_SVC}")"
expect_blocked "default -> superset:8088" "$(curl_exit default ana-netpol-default "${SUPERSET_SVC}")"
expect_blocked "unlabeled analytics pod -> trino:8443" "$(curl_exit "${NS}" ana-netpol-plain "${TRINO_SVC}")"
expect_blocked "unlabeled analytics pod -> superset:8088" "$(curl_exit "${NS}" ana-netpol-plain "${SUPERSET_SVC}")"
expect_blocked "unlabeled analytics pod -> keycloak:8080" "$(curl_exit "${NS}" ana-netpol-plain "${KEYCLOAK_TOKEN}")"
GW_SVC_IP="$(kubectl -n platform-system get svc apisix-gateway -o jsonpath='{.spec.clusterIP}')"
for entry in "${HOST} /v1/info" "${SUPERSET_HOST} /health"; do
  h="${entry%% *}" path="${entry##* }"
  code="$(kubectl -n default exec ana-netpol-default -- curl -sk --max-time 8 -o /dev/null -w '%{http_code}' \
    --resolve "${h}:443:${GW_SVC_IP}" "https://${h}${path}" 2>/dev/null || true)"
  if [[ "${code}" != "200" ]]; then
    log_error "gateway -> https://${h}${path} is not 200 (HTTP ${code:-none}): ingress apisix rule?"
    exit 1
  fi
  log_success "gateway (https://${h}) -> ${path} 200."
done

log_success "[TEST 40] analytics default-deny is enforced and Trino/Superset/DAG task flows still work."

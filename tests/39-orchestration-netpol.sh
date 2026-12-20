#!/usr/bin/env bash
# LIVE: orchestration namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-ORCH-1/2).
# Checks that 07b-orchestration-network-policy.yaml is deployed and enforced by Cilium, and that the Airflow
# pod still reaches every dependency it needs:
#   required (from the Airflow pod): cluster DNS, PostgreSQL (`airflow db check`), SeaweedFS S3 (only when
#     remote logging is on), the Kubernetes API (in-cluster client, as the KubernetesPodOperator uses it),
#     Keycloak through the gateway host sso.<baseDomain> (discovery document and JWKS, as authlib does);
#   denied: Airflow -> keycloak/openfga in-cluster services, Trino, an internet address; a pod in `default`
#     and an unlabeled pod in `orchestration` -> airflow:8080; the unlabeled pod -> PostgreSQL;
#   allowed ingress: the gateway -> Airflow (/api/v2/monitor/health through airflow.<baseDomain>).
# BASE_DOMAIN (default local.beluga.internal) names the domain; the live ApisixRoute host is cross-checked (warning).
# It also requires the running Airflow pod to be newer than default-deny-all, so its start (the offline
# --no-index install, migrations) happened under the deny.
# Writes: two throwaway curl pods (label purpose=tmp-netpol-check, one in `default`, one in `orchestration`),
# deleted on exit. Reads no secret values; nothing sensitive is printed.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/28, tests/37, tests/38).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="orchestration"
BASE_DOMAIN="${BASE_DOMAIN:-local.beluga.internal}"
PROBE_IMAGE="curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13"
AIRFLOW_SVC="http://airflow.orchestration.svc.cluster.local:8080/api/v2/monitor/health"
PROBES=("default orch-netpol-default" "${NS} orch-netpol-plain")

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

# probe <namespace> <name>: throwaway curl pod with the Pod Security `restricted` fields (orchestration warns
# at restricted). Never labeled app=airflow, so it is not selected by the Airflow allows.
probe() {
  local ns="$1" name="$2"
  kubectl -n "${ns}" delete pod "${name}" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n "${ns}" run "${name}" --restart=Never --labels="purpose=tmp-netpol-check" \
    --image="${PROBE_IMAGE}" --overrides="$(printf '{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":100,"runAsGroup":101,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"%s","image":"%s","command":["sleep","300"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}' "${name}" "${PROBE_IMAGE}")" \
    >/dev/null
  kubectl -n "${ns}" wait --for=condition=Ready "pod/${name}" --timeout=90s >/dev/null
  wait_cilium_endpoint_ready "${ns}" "${name}"
}

# curl_exit <ns> <pod> <curl args...>: curl's exit code only (28 = timeout/dropped, 0 = HTTP answered).
curl_exit() {
  local ns="$1" pod="$2"; shift 2
  local rc=0
  kubectl -n "${ns}" exec "${pod}" -- curl -s --max-time 6 -o /dev/null "$@" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

expect_blocked() { # <desc> <rc>
  if [[ "$2" -ne 28 ]]; then
    log_error "$1: must be blocked but connected or failed otherwise (curl exit=$2)"
    exit 1
  fi
  log_success "$1: blocked (timeout)."
}

log_info "[TEST 39] orchestration default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed..."
for np in default-deny-all allow-cluster-dns airflow-ingress airflow-egress; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "NetworkPolicy ${NS}/${np} not found"
    exit 1
  fi
done
if ! kubectl -n "${NS}" get ciliumnetworkpolicy airflow-kube-apiserver-egress >/dev/null 2>&1; then
  log_error "CiliumNetworkPolicy ${NS}/airflow-kube-apiserver-egress not found"
  exit 1
fi
log_success "4 NetworkPolicies + 1 CiliumNetworkPolicy present."

# Test scripts follow BASE_DOMAIN (AGENTS.md domain registry); the live route host is only cross-checked.
HOST="airflow.${BASE_DOMAIN}"
ROUTE_HOST="$(kubectl -n "${NS}" get apisixroute airflow -o jsonpath='{.spec.http[0].match.hosts[0]}' 2>/dev/null || true)"
if [[ "${ROUTE_HOST}" != "${HOST}" ]]; then
  log_warn "ApisixRoute ${NS}/airflow host is '${ROUTE_HOST:-none}', expected '${HOST}': set BASE_DOMAIN to the cluster's baseDomain (gateway and sso checks below use ${BASE_DOMAIN})."
fi
log_info "baseDomain: ${BASE_DOMAIN}"

log_info "2. Airflow Ready and started under the deny..."
kubectl -n "${NS}" rollout status deployment/airflow-webserver --timeout=600s >/dev/null
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
POD="$(kubectl -n "${NS}" get pods -l app=airflow --field-selector=status.phase=Running \
  -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.metadata.name}{"\n"}{end}' | awk -F'|' '$1 == "" {print $2; exit}')"
if [[ -z "${POD}" ]]; then log_error "no running Airflow pod"; exit 1; fi
POD_STARTED="$(kubectl -n "${NS}" get pod "${POD}" -o jsonpath='{.status.startTime}')"
# RFC 3339 UTC timestamps of the same form compare lexically.
if [[ "${POD_STARTED}" < "${DENY_CREATED}" ]]; then
  log_error "Airflow pod ${POD} started ${POD_STARTED}, before default-deny-all (${DENY_CREATED}): its start path is unproven under the deny. Run 'kubectl -n ${NS} rollout restart deployment/airflow-webserver' and re-run."
  exit 1
fi
log_success "pod ${POD} started ${POD_STARTED} (deny created ${DENY_CREATED})."

log_info "3. Required and denied egress from the Airflow pod..."
if ! kubectl -n "${NS}" exec "${POD}" -c airflow -- airflow db check >/dev/null 2>&1; then
  log_error "Airflow -> PostgreSQL: 'airflow db check' failed (airflow-egress database rule?)"
  exit 1
fi
log_success "Airflow -> PostgreSQL: airflow db check OK."

rc=0
kubectl -n "${NS}" exec -i "${POD}" -c airflow -- env BASE_DOMAIN="${BASE_DOMAIN}" python3 - <<'PY' || rc=$?
import os
import socket
import sys
import urllib.error
import urllib.request

import requests
from kubernetes import client, config

domain = os.environ["BASE_DOMAIN"]
failures = []


def check(desc, ok, detail=""):
    print(("PASS: " if ok else "FAIL: ") + desc + (f" ({detail})" if detail else ""))
    if not ok:
        failures.append(desc)


def tcp(host, port, timeout=5.0):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return "connected"
    except socket.timeout:
        return "timeout"
    except OSError as error:
        return type(error).__name__


for name in ("postgres-main-rw.database.svc.cluster.local", f"sso.{domain}"):
    try:
        check(f"DNS {name}", bool(socket.getaddrinfo(name, None)))
    except OSError as error:
        check(f"DNS {name}", False, type(error).__name__)

if os.environ.get("AIRFLOW__LOGGING__REMOTE_LOGGING") == "True":
    endpoint = os.environ["BELUGA_S3_LOG_ENDPOINT"]
    try:
        urllib.request.urlopen(endpoint + "/", timeout=8)
        check("Airflow -> SeaweedFS S3", True, "HTTP answered")
    except urllib.error.HTTPError as error:  # anonymous request: an HTTP error is still an answer
        check("Airflow -> SeaweedFS S3", True, f"HTTP {error.code}")
    except Exception as error:
        check("Airflow -> SeaweedFS S3", False, type(error).__name__)
else:
    print("SKIP: remote logging off, no S3 flow")

try:
    config.load_incluster_config()
    client.CoreV1Api().list_namespaced_pod("analytics", limit=1, _request_timeout=10)
    check("Airflow -> Kubernetes API (list pods in analytics, as the KubernetesPodOperator)", True)
except Exception as error:
    check("Airflow -> Kubernetes API", False, type(error).__name__)

try:
    discovery = requests.get(f"https://sso.{domain}/realms/beluga/.well-known/openid-configuration", timeout=10)
    check("Airflow -> sso discovery through the gateway", discovery.status_code == 200, f"HTTP {discovery.status_code}")
    jwks = requests.get(discovery.json()["jwks_uri"], timeout=10)
    check("Airflow -> sso JWKS through the gateway", jwks.status_code == 200, f"HTTP {jwks.status_code}")
except Exception as error:
    check("Airflow -> sso through the gateway", False, type(error).__name__)

for desc, host, port in (
    ("keycloak in-cluster (not allowed; Airflow uses the gateway host)", "keycloak.iam.svc.cluster.local", 8080),
    ("openfga", "openfga.iam.svc.cluster.local", 8081),
    ("trino (the DAG task pods call it, not this pod)", "trino.analytics.svc.cluster.local", 8443),
    ("internet 1.1.1.1:443", "1.1.1.1", 443),
):
    result = tcp(host, port)
    check(f"Airflow -> {desc} blocked", result == "timeout", result)

sys.exit(1 if failures else 0)
PY
if [[ "${rc}" -ne 0 ]]; then
  log_error "Airflow pod flow checks failed (see FAIL lines above)"
  exit 1
fi
log_success "Airflow pod: required flows reached, unlisted flows blocked."

log_info "4. Ingress: only the gateway reaches Airflow..."
probe default orch-netpol-default
probe "${NS}" orch-netpol-plain
expect_blocked "default -> airflow:8080" "$(curl_exit default orch-netpol-default "${AIRFLOW_SVC}")"
expect_blocked "unlabeled orchestration pod -> airflow:8080" "$(curl_exit "${NS}" orch-netpol-plain "${AIRFLOW_SVC}")"
expect_blocked "unlabeled orchestration pod -> postgres:5432" \
  "$(curl_exit "${NS}" orch-netpol-plain http://postgres-main-rw.database.svc.cluster.local:5432/)"
GW_SVC_IP="$(kubectl -n platform-system get svc apisix-gateway -o jsonpath='{.spec.clusterIP}')"
GW_CODE="$(kubectl -n default exec orch-netpol-default -- curl -sk --max-time 8 -o /dev/null -w '%{http_code}' \
  --resolve "${HOST}:443:${GW_SVC_IP}" "https://${HOST}/api/v2/monitor/health" 2>/dev/null || true)"
if [[ "${GW_CODE}" != "200" ]]; then
  log_error "gateway -> airflow /api/v2/monitor/health is not 200 (HTTP ${GW_CODE:-none}): airflow-ingress apisix rule?"
  exit 1
fi
log_success "gateway (https://${HOST}) -> airflow /api/v2/monitor/health 200."

log_success "[TEST 39] orchestration default-deny is enforced and Airflow's required flows still work."

#!/usr/bin/env bash
# LIVE: cert-manager namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-CM-1).
# Checks that beluga-platform cert-manager-network-policy.yaml is deployed and enforced by Cilium, and that the
# cert-manager controller, cainjector and webhook still work under it:
#   start-up under the deny: every cert-manager pod started after default-deny-all (so its API watches, leader
#     election and, for the webhook, the serving CA Secret read happened under the deny); both leader-election
#     Leases in kube-system are held by the current pods and renewed after they started; the webhook is Ready and
#     the cainjector has injected a caBundle into both webhook configurations;
#   admission (API server -> webhook 10250, the path no pod-based NetworkPolicy can admit): a server-side dry-run
#     apply of a valid Certificate is admitted, and a dry-run of an invalid one is rejected BY the webhook (its
#     validation message, not "failed calling webhook");
#   issuance: a throwaway Certificate from the selfsigned-bootstrap ClusterIssuer becomes Ready (controller API
#     writes end to end); every existing Certificate stays Ready;
#   the VictoriaMetrics cert-manager scrape is up on all three targets after the pods started;
#   ingress: a pod in `default` and an unlabeled pod in `cert-manager` reach none of the webhook (10250, 6080, 9402),
#     the controller (9402, 9403) or the cainjector (9402);
#   egress: the unlabeled pod has nothing beyond DNS (no API server, no internet); a stand-in with only
#     app.kubernetes.io/instance=cert-manager (no component label, so no Service selects it) reaches the API server
#     and nothing else (Keycloak, the gateway host sso.<baseDomain>, an internet address).
# Restart-aware: a pod older than the deny fails the run with its restart command (this script never restarts
# anything itself; a webhook restart briefly fails cert-manager object writes cluster-wide).
# Writes: three throwaway curl pods (label purpose=tmp-netpol-check; one in `default`, two in `cert-manager`), one
# throwaway Certificate and its Secret in `cert-manager` (same label), and a short-lived port-forward to
# VictoriaMetrics, all removed on exit. The two admission probes are server-side dry-runs (nothing persisted).
# Reads no secret values; prints no credentials.
# BASE_DOMAIN: derived from the trino ApisixRoute; if BASE_DOMAIN is set it must match (AGENTS.md convention).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/deny-restart.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39-42).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="cert-manager"
PROBE_IMAGE="curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13"
API_HOST="kubernetes.default.svc.cluster.local"
KC_HOST="keycloak.iam.svc.cluster.local"
WEBHOOK_SVC="cert-manager-webhook.cert-manager.svc.cluster.local"
TMP_CERT="tmp-netpol-check"
PROBES=("default cm-netpol-default" "${NS} cm-netpol-plain" "${NS} cm-netpol-standin")
# Restart order, webhook last: the single source shared with scripts/gitops/restart-predating-deny.sh (#737).
DEPLOYMENTS=("${DENY_RESTART_ORDER_CERT_MANAGER[@]#deployment/}")
ISSUE_WAIT_SECONDS="${ISSUE_WAIT_SECONDS:-120}"
PF_PID=""

# The probe's PID 1 (sleep) ignores SIGTERM, so delete with a 1s grace and wait (see tests/16).
cleanup() {
  local entry
  if [[ -n "${PF_PID}" ]]; then kill "${PF_PID}" >/dev/null 2>&1 || true; fi
  for entry in "${PROBES[@]}"; do
    kubectl -n "${entry%% *}" delete pod "${entry##* }" --ignore-not-found \
      --grace-period=1 --wait=true --timeout=60s >/dev/null 2>&1 || true
  done
  kubectl -n "${NS}" delete certificate "${TMP_CERT}" --ignore-not-found --wait=true --timeout=60s >/dev/null 2>&1 || true
  kubectl -n "${NS}" delete secret "${TMP_CERT}-tls" --ignore-not-found >/dev/null 2>&1 || true
  rm -rf "${CHECK_DIR}"
}
trap cleanup EXIT

# probe <namespace> <name> [extra label]: throwaway curl pod with the Pod Security `restricted` fields
# (cert-manager warns at restricted). Only the stand-in carries a label the allows select.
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
# connection was made or refused, e.g. 35 on a TLS port spoken to in plain HTTP).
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

# certificate <name> <with SAN: yes|no>: a Certificate manifest from the selfsigned-bootstrap ClusterIssuer.
certificate() {
  local san=""
  if [[ "$2" == yes ]]; then san="  dnsNames: [tmp-netpol-check.cert-manager.svc]"; fi
  cat <<EOF
apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  name: $1
  namespace: ${NS}
  labels:
    purpose: tmp-netpol-check
spec:
  secretName: $1-tls
  duration: 1h
  renewBefore: 30m
${san}
  issuerRef:
    name: selfsigned-bootstrap
    kind: ClusterIssuer
EOF
}

log_info "[TEST 43] cert-manager default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed..."
for np in default-deny-all allow-cluster-dns cert-manager-metrics-ingress; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "NetworkPolicy ${NS}/${np} not found"
    exit 1
  fi
done
for cnp in cert-manager-kube-apiserver-egress cert-manager-webhook-apiserver-ingress; do
  if ! kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" >/dev/null 2>&1; then
    log_error "CiliumNetworkPolicy ${NS}/${cnp} not found (certManager.ciliumEntityPolicies=false renders no deny either: partial or hand-edited deployment)"
    exit 1
  fi
done
log_success "3 NetworkPolicies + 2 CiliumNetworkPolicies present."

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

log_info "2. Every cert-manager pod started under the deny..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
NEWEST_START=""
for deploy in "${DEPLOYMENTS[@]}"; do
  kubectl -n "${NS}" rollout status "deployment/${deploy}" --timeout=180s >/dev/null
  selector="$(kubectl -n "${NS}" get deployment "${deploy}" -o jsonpath='{.spec.selector.matchLabels}' |
    python3 -c 'import json, sys; print(",".join(f"{k}={v}" for k, v in sorted(json.load(sys.stdin).items())))')"
  for pod in $(kubectl -n "${NS}" get pods -l "${selector}" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}'); do
    started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
    # RFC 3339 UTC timestamps of the same form compare lexically.
    if [[ "${started}" < "${DENY_CREATED}" ]]; then
      log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start-up API calls predate the deny. 'kubectl -n ${NS} rollout restart deployment/${deploy}' (restart the webhook last; cert-manager object writes fail while it has no Ready replica), wait for the rollout, then re-run (scripted: KUBECONFIG=<isolated> bash scripts/gitops/restart-predating-deny.sh ${NS})."
      exit 1
    fi
    if [[ "${started}" > "${NEWEST_START}" ]]; then NEWEST_START="${started}"; fi
    log_success "${pod} started ${started} (deny created ${DENY_CREATED})."
  done
done

log_info "3. Start-up API paths: leader election, CA injection..."
for lease in cert-manager-controller:cert-manager- cert-manager-cainjector-leader-election:cert-manager-cainjector-; do
  name="${lease%%:*}" prefix="${lease##*:}"
  IFS='|' read -r holder renewed <<<"$(kubectl -n kube-system get lease "${name}" -o jsonpath='{.spec.holderIdentity}|{.spec.renewTime}')"
  # renewTime has microseconds (2026-12-04T00:00:00.000000Z); compare its first 19 characters.
  if [[ "${holder}" != "${prefix}"* || "${renewed:0:19}Z" < "${DENY_CREATED}" ]]; then
    log_error "Lease kube-system/${name}: holder='${holder}' renewTime='${renewed}': not held or not renewed under the deny (API egress?)"
    exit 1
  fi
  pod="${holder%%_*}"
  pod="${pod%-external-cert-manager-controller}"
  if ! kubectl -n "${NS}" get pod "${pod}" >/dev/null 2>&1; then
    log_error "Lease kube-system/${name} is held by ${holder}, not a current pod: leader election stalled"
    exit 1
  fi
  log_success "Lease kube-system/${name} held by ${pod}, renewed ${renewed}."
done
for kind in validatingwebhookconfiguration mutatingwebhookconfiguration; do
  bundle="$(kubectl get "${kind}" cert-manager-webhook -o jsonpath='{.webhooks[0].clientConfig.caBundle}')"
  if [[ -z "${bundle}" ]]; then
    log_error "${kind}/cert-manager-webhook has no caBundle: the cainjector did not inject (API egress?)"
    exit 1
  fi
done
log_success "caBundle injected into both webhook configurations."

log_info "4. Admission: the API server reaches the webhook (10250)..."
rc=0
out="$(certificate tmp-netpol-dryrun yes | kubectl apply --dry-run=server -f - 2>&1)" || rc=$?
if [[ "${rc}" -ne 0 ]]; then
  log_error "server-side dry-run of a valid Certificate failed (webhook unreachable?): ${out}"
  exit 1
fi
log_success "valid Certificate admitted (server-side dry-run): ${out}"
rc=0
out="$(certificate tmp-netpol-dryrun no | kubectl apply --dry-run=server -f - 2>&1)" || rc=$?
if [[ "${rc}" -eq 0 ]]; then
  log_error "a Certificate without any subject/SAN was admitted: the validating webhook did not run"
  exit 1
fi
if grep -qi "failed calling webhook\|context deadline exceeded\|connection refused\|no endpoints" <<<"${out}" ||
  ! grep -q 'admission webhook "webhook.cert-manager.io" denied the request' <<<"${out}"; then
  log_error "invalid Certificate not rejected by the webhook itself: ${out}"
  exit 1
fi
log_success "invalid Certificate rejected by the webhook (admission reply received)."

log_info "5. Issuance: the controller signs a throwaway Certificate..."
certificate "${TMP_CERT}" yes | kubectl apply -f - >/dev/null
if ! kubectl -n "${NS}" wait --for=condition=Ready "certificate/${TMP_CERT}" --timeout="${ISSUE_WAIT_SECONDS}s" >/dev/null 2>&1; then
  log_error "Certificate ${NS}/${TMP_CERT} not Ready within ${ISSUE_WAIT_SECONDS}s (controller API path?)"
  kubectl -n "${NS}" describe certificate "${TMP_CERT}" >&2 || true
  exit 1
fi
log_success "Certificate ${NS}/${TMP_CERT} issued."
not_ready="$(kubectl get certificates -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' | awk '$2 != "True" { print $1 }')"
if [[ -n "${not_ready}" ]]; then
  log_error "Certificates not Ready: ${not_ready//$'\n'/ }"
  exit 1
fi
log_success "every Certificate in the cluster is Ready."

log_info "6. VictoriaMetrics cert-manager scrape..."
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
deadline=$((SECONDS + 90))
while :; do
  rc=0
  VM="${VM}" START="${NEWEST_START}" python3 - <<'PY' || rc=$?
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

base = os.environ["VM"]
start = datetime.datetime.strptime(os.environ["START"], "%Y-%m-%dT%H:%M:%SZ").replace(
    tzinfo=datetime.timezone.utc).timestamp()


def query(expr):
    with urllib.request.urlopen(base + "/api/v1/query?" + urllib.parse.urlencode({"query": expr}), timeout=20) as r:
        body = json.load(r)
    return body["data"]["result"] if body.get("status") == "success" else []


up = query('up{job="cert-manager"}')
ts = query('timestamp(up{job="cert-manager"})')
if len(up) != 3 or len(ts) != 3:
    sys.exit(f"FAIL: expected 3 cert-manager scrape series, got {len(up)}")
down = [s["metric"].get("instance") for s in up if float(s["value"][1]) != 1]
if down:
    sys.exit("FAIL: cert-manager scrape down: " + json.dumps(down))
oldest = min(float(s["value"][1]) for s in ts)
if oldest < start:
    sys.exit(f"FAIL: a cert-manager scrape sample ({oldest}) predates the newest pod start ({start})")
print("PASS: cert-manager scrape up=1 on 3 targets after the pods started")
PY
  if [[ "${rc}" -eq 0 ]]; then break; fi
  if (( SECONDS >= deadline )); then log_error "VictoriaMetrics -> cert-manager:9402 scrape check failed"; exit 1; fi
  sleep 15
done
kill "${PF_PID}" >/dev/null 2>&1 || true
wait "${PF_PID}" 2>/dev/null || true
PF_PID=""
log_success "VictoriaMetrics scrapes cert-manager:9402 under the deny."

log_info "7. Ingress: only the API server and VictoriaMetrics reach cert-manager..."
pod_ip() { kubectl -n "${NS}" get pods -l "app.kubernetes.io/instance=cert-manager,app.kubernetes.io/component=$1" \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].status.podIP}'; }
WEBHOOK_IP="$(pod_ip webhook)"
CONTROLLER_IP="$(pod_ip controller)"
CAINJECTOR_IP="$(pod_ip cainjector)"
probe default cm-netpol-default
probe "${NS}" cm-netpol-plain
probe "${NS}" cm-netpol-standin app.kubernetes.io/instance=cert-manager
for src in "default cm-netpol-default" "${NS} cm-netpol-plain"; do
  ns="${src%% *}" pod="${src##* }"
  for target in "${WEBHOOK_IP}:10250" "${WEBHOOK_IP}:6080" "${WEBHOOK_IP}:9402" "${CONTROLLER_IP}:9402" \
    "${CONTROLLER_IP}:9403" "${CAINJECTOR_IP}:9402"; do
    expect_blocked "${ns}/${pod} -> ${target}" "$(curl_exit "${ns}" "${pod}" "http://${target}/")"
  done
done
expect_blocked "default -> ${WEBHOOK_SVC}:443" "$(curl_exit default cm-netpol-default "https://${WEBHOOK_SVC}/")"

log_info "8. Egress: the unlabeled pod has DNS only, the stand-in the API server only..."
expect_blocked "unlabeled cert-manager pod -> ${API_HOST}:443" "$(curl_exit "${NS}" cm-netpol-plain "https://${API_HOST}/")"
expect_blocked "unlabeled cert-manager pod -> 1.1.1.1:443" "$(curl_exit "${NS}" cm-netpol-plain https://1.1.1.1/)"
expect_reached "stand-in (app.kubernetes.io/instance=cert-manager) -> ${API_HOST}:443" \
  "$(curl_exit "${NS}" cm-netpol-standin "https://${API_HOST}/version")"
expect_blocked "stand-in -> ${KC_HOST}:8080" "$(curl_exit "${NS}" cm-netpol-standin "http://${KC_HOST}:8080/")"
expect_blocked "stand-in -> sso.${BASE_DOMAIN}:443" "$(curl_exit "${NS}" cm-netpol-standin "https://sso.${BASE_DOMAIN}/")"
expect_blocked "stand-in -> 1.1.1.1:443" "$(curl_exit "${NS}" cm-netpol-standin https://1.1.1.1/)"
expect_blocked "stand-in -> ${WEBHOOK_IP}:10250" "$(curl_exit "${NS}" cm-netpol-standin "https://${WEBHOOK_IP}:10250/")"

log_success "[TEST 43] cert-manager default-deny is enforced; start-up, admission, issuance and metrics still work."

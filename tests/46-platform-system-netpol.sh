#!/usr/bin/env bash
# LIVE: platform-system namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-PS-1).
# Checks that beluga-platform platform-system-network-policy.yaml is deployed and enforced by Cilium, and that every
# gateway entry point, the SSO hairpin, the manager and the audit DB still work under it (APISIX is every
# *.<baseDomain> entry point; recovery is the kubectl break-glass in docs/runbooks/platform-system-network-policy.md):
#   deployment: the ten labelled policies (seven NetworkPolicies, three CiliumNetworkPolicies; apisix-etcd-ingress
#     left with etcd in #757) and the fourteen
#     older unlabelled pod-scoped policies are present, and nothing else is in platform-system;
#   start-up under the deny: every Deployment/StatefulSet pod and the manager-db instance started after
#     default-deny-all, all Ready, no API/upstream timeout logged since (see "Log scan" below); manager-db is
#     Ready and still
#     ContinuousArchiving; the latest internal-ca-distribution and manager-db-migrate hook Jobs ran after the deny and
#     succeeded;
#   gateway (the real user entry point, curl --resolve to BELUGA_GATEWAY_IP): every ApisixRoute host answers through
#     APISIX without a 502/503/504; HTTP 80 answers 301; the openid-connect routes redirect to
#     https://sso.<baseDomain>/realms/ (APISIX's discovery hairpin to itself); issuer discovery and JWKS; the manager
#     health API and SPA;
#   egress from real pods: APISIX -> its upstreams, not the API or the internet (no etcd since #757: APISIX runs
#     API-driven standalone and the ingress controller pushes its configuration to the admin API); manager-domain-api -> its
#     DB, Keycloak, Lakekeeper, Trino, Flink, the API, api.github.com and the issuer JWKS through the gateway, not
#     github.com, the internet or APISIX's 9080; manager-db -> SeaweedFS S3 and the API, not the internet; stand-ins
#     carrying the selected labels for the ingress controller, the two hooks and an unlabelled pod;
#   ingress: from `default` (a namespace without policies) APISIX 443/9080 are open (the public data plane), while
#     the admin API, the manager, Grafana, VictoriaMetrics and manager-db are dropped;
#   metrics: VictoriaMetrics' grafana and cnpg (manager-db) scrape jobs are up after VictoriaMetrics restarted.
# TCP probes follow the tests/45 rules (#586, #587): curl's telnet mode reports %{num_connects}. BLOCKED only when the
# connect timed out (curl rc 28) with 0 connects after a finished name lookup; CONNECTED only when connects >= 1 (rc 0,
# 28 for a server that never speaks first such as PostgreSQL, 52). A refusal (rc 7) is not a connection
# (Cilium rejects a Service with no ready backend). Anything else (exec failure rc 1, DNS failure rc 6, a slow or
# timed-out lookup) fails the run. Real pods without curl use bash /dev/tcp or Node's net.connect, the name resolved
# first and the connect timed inside the pod, with the same outcomes. A failed `kubectl logs` fails the run.
# Log scan (scripts/common/log-scan.sh): every matching log line fails the run, before or after Ready, unless it is on
# the helper's reviewed cold-start allowlist. Today that is only VictoriaMetrics' scrape timeouts (the 2026-12-14 cold
# start left them in victoria-metrics-0's log and kept this test red until a restart): those warn, with a count and
# samples, when they fall before their container's startedAt + BELUGA_LOG_READY_GRACE_SECONDS (default 120, at most
# 600), and fail after it, or always after a restart, a readiness flap or on a pod that is not Ready. Why no generic
# start-up window: #690, Grafana's one-shot plugin-key fetch to grafana.com timed out at every start, before Ready,
# under a real missing allow. The probes below only test declared paths, so for an undeclared path the log is the only
# detector; downgrading every start-up line would have hidden it.
# Restart-aware: a pod older than the deny fails the run with the restart order (this script never restarts anything).
# Writes: throwaway curl pods (label purpose=tmp-netpol-check) in default and platform-system, a short-lived
# port-forward to VictoriaMetrics and temp files; all removed on exit. Prints no credentials.
# BASE_DOMAIN: derived from the Keycloak ApisixRoute; if BASE_DOMAIN is set it must match. BELUGA_GATEWAY_IP: the
# gateway address for curl --resolve (default 127.0.0.1, as tests/20 and 22; 192.168.77.200 on Vagrant).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/log-scan.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39-45).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="platform-system"
SET_SELECTOR="beluga.internal/policy-set=platform-system-default-deny"
PROBE_IMAGE="curlimages/curl:8.23.0@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93"
GATEWAY_IP="${BELUGA_GATEWAY_IP:-127.0.0.1}"
API_HOST="kubernetes.default.svc.cluster.local"
ADMIN="apisix-admin.${NS}.svc.cluster.local"
GW="apisix-gateway.${NS}.svc.cluster.local"
MGR="manager-domain-api.${NS}.svc.cluster.local"
WEB="manager-web.${NS}.svc.cluster.local"
GRAFANA="grafana.${NS}.svc.cluster.local"
VMHOST="victoria-metrics.${NS}.svc.cluster.local"
MDB="manager-db-rw.${NS}.svc.cluster.local"
KC="keycloak.iam.svc.cluster.local"
S3="seaweedfs-s3.storage.svc.cluster.local"
LABELLED_NP=(allow-cluster-dns apisix-egress apisix-ingress-controller-egress
  manager-domain-api-egress manager-db-egress manager-db-migrate-egress cnpg-cert-expiry-egress default-deny-all)
LABELLED_CNP=(platform-system-kube-apiserver-egress manager-db-kube-apiserver-egress manager-domain-api-github-egress)
# manager-alert-intake-ingress is added in step 1 only when the Alertmanager portal receiver is on (see there).
OLDER_NP=(apisix-admin-restrict manager-ingress manager-db-ingress victoria-metrics-ingress victoria-metrics-egress
  grafana-ingress grafana-egress vmalert-ingress vmalert-egress alertmanager-ingress alertmanager-egress victoria-logs)
OLDER_CNP=(victoria-metrics-entity-egress)
# Restart order of the runbook: least critical first, the gateway last (the controller before the data plane: a new
# APISIX pod starts with an empty in-memory configuration and the controller pushes it once the pod is listed).
WORKLOADS=(deployment/manager-web deployment/manager-domain-api deployment/grafana deployment/alertmanager
  deployment/vmalert statefulset/victoria-metrics deployment/victoria-logs deployment/apisix-ingress-controller deployment/apisix)
PROBES=("default ps-netpol-default" "${NS} ps-netpol-plain" "${NS} ps-netpol-ctl" "${NS} ps-netpol-ca"
  "${NS} ps-netpol-mig")
PF_PID=""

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

# probe <namespace> <name> [extra labels]: throwaway curl pod with the Pod Security `restricted` fields. The extra
# labels borrow a selected app label only where no Service selects it (the controller, the hooks), as tests/12 does.
probe() {
  local ns="$1" name="$2" labels="purpose=tmp-netpol-check"
  if [[ -n "${3:-}" ]]; then labels="${labels},${3}"; fi
  kubectl -n "${ns}" delete pod "${name}" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n "${ns}" run "${name}" --restart=Never --labels="${labels}" \
    --image="${PROBE_IMAGE}" --overrides="$(printf '{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":100,"runAsGroup":101,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"%s","image":"%s","command":["sleep","300"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}' "${name}" "${PROBE_IMAGE}")" \
    >/dev/null
  kubectl -n "${ns}" wait --for=condition=Ready "pod/${name}" --timeout=90s >/dev/null
  wait_cilium_endpoint_ready "${ns}" "${name}"
}

# http_code <ns> <pod> <url>: the HTTP status (000 = no response), never a credential.
http_code() {
  local out
  out="$(kubectl -n "$1" exec "$2" -- curl -sk --max-time 6 -o /dev/null -w '%{http_code}' "$3" 2>/dev/null || true)"
  echo "${out:-000}"
}

# tcp_state <ns> <pod> <host> <port>: "connected" (connects >= 1), "refused" (rc 7), "dropped" or
# "failed:rc=<rc>,connects=<n>,lookup=<s>" (exec failure, DNS failure, anything else). Never classified by the exit
# code alone: a server that never speaks first (PostgreSQL, etcd, LDAP) makes curl's telnet mode time out (rc 28) after
# the connection was made, which num_connects tells apart. curl's --max-time runs inside the pod, so a slow exec start
# cannot eat into it; but it also covers the name lookup, and a lookup that times out is rc 28 with 0 connects too. So
# "dropped" also needs %{time_namelookup} to show a finished lookup (non-zero) that took under 1s, which leaves the
# connect at least 5s; a slow or timed-out lookup is "failed", never "dropped".
tcp_state() {
  local out rc=0 connects lookup
  out="$(kubectl -n "$1" exec "$2" -- curl -s -o /dev/null -w '\n%{num_connects} %{time_namelookup}' --max-time 6 "telnet://$3:$4" </dev/null 2>/dev/null)" || rc=$?
  read -r connects lookup <<<"$(tail -n 1 <<<"${out}")" || true
  connects="$(tr -dc '0-9' <<<"${connects:-}")"
  if [[ -n "${connects}" && "${connects}" -ge 1 ]]; then echo connected
  elif [[ "${rc}" -eq 7 ]]; then echo refused
  elif [[ "${rc}" -eq 28 && "${connects}" == 0 && "${lookup:-}" =~ ^0\.[0-9]+$ && "${lookup}" =~ [1-9] ]]; then echo dropped
  else echo "failed:rc=${rc},connects=${connects:-none},lookup=${lookup:-none}"; fi
}

# bash_tcp_state <ns> <pod> <container> <host> <port>: bash /dev/tcp from a real pod without curl (APISIX, PostgreSQL;
# both Debian images ship getent and coreutils `timeout`). Every timer runs inside the pod, after the shell has
# started: BASH_TCP prints "started", resolves the name with `timeout 5 getent ahostsv4` and prints "resolved <ip>",
# and only then times the connect to that address with `timeout 6`. "connected", "refused" (Connection refused),
# "dropped" (only the in-pod connect timeout 124 after a successful lookup) or "failed:<why>" (the remote shell never
# started, the lookup failed or timed out, anything else). A guard on this side kills an exec that has not finished
# in 30s and reports it as failed, never as dropped.
# shellcheck disable=SC2016 # expanded by the remote bash, not here
BASH_TCP='h="$1"; p="$2"; echo started
if [[ "${h}" =~ ^[0-9.]+$ ]]; then ip="${h}"; else read -r ip _ < <(timeout 5 getent ahostsv4 "${h}"); fi
if [[ -z "${ip:-}" ]]; then echo dns-failed; exit 0; fi
echo "resolved ${ip}"
rc=0; err="$(timeout 6 bash -c "exec 3<>/dev/tcp/${ip}/${p}" 2>&1)" || rc=$?
echo "result ${rc}"; echo "${err}"'
bash_tcp_state() {
  local pid waited=0 out
  out="$(mktemp "${CHECK_DIR}/bashtcp.XXXXXX")"
  kubectl -n "$1" exec "$2" -c "$3" -- bash -c "${BASH_TCP}" _ "$4" "$5" >"${out}" 2>&1 &
  pid=$!
  while kill -0 "${pid}" 2>/dev/null; do
    if (( waited >= 300 )); then
      kill "${pid}" >/dev/null 2>&1 || true; wait "${pid}" 2>/dev/null || true
      echo "failed:the exec did not finish in 30s ($(tr '\n' ' ' <"${out}" | head -c 80))"
      return
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "${pid}" 2>/dev/null || true
  bash_tcp_verdict "${out}"
}
bash_tcp_verdict() { # <BASH_TCP output file>
  local res
  if ! grep -qx started "$1"; then echo "failed:the remote shell never started: $(tr '\n' ' ' <"$1" | head -c 120)"; return; fi
  if ! grep -q '^resolved ' "$1"; then echo "failed:the name lookup failed or timed out in the pod"; return; fi
  res="$(sed -n 's/^result \([0-9][0-9]*\)$/\1/p' "$1")"
  case "${res}" in
    0) echo connected ;;
    124) echo dropped ;;
    "") echo "failed:no result: $(tr '\n' ' ' <"$1" | head -c 120)" ;;
    *) if grep -q 'Connection refused' "$1"; then echo refused
       else echo "failed:rc=${res}: $(grep -v -e '^started$' -e '^resolved ' -e '^result ' "$1" | tr '\n' ' ' | head -c 120)"; fi ;;
  esac
}

# node_tcp_state <host> <port>: TCP connect from manager-domain-api (Node.js image, no shell tools). The timers run in
# the Node process, so a slow exec start cannot count: dns.lookup first (5s guard, IPv4 as BASH_TCP), then
# net.connect to the resolved address with a 6s socket timeout that starts only after the lookup. The script prints
# its outcome and exits with a matching code; only "0:connected", "107:refused" and "124:dropped" are classified,
# anything else (a lookup error or timeout 103, an exec failure) is "failed".
NODE_TCP='const dns=require("dns"),net=require("net");const host=process.argv[1],port=Number(process.argv[2]);
let done=false;const out=(s,c)=>{if(done)return;done=true;process.stdout.write(s+"\n",()=>process.exit(c));};
const g=setTimeout(()=>out("dns-timeout",103),5000);
dns.lookup(host,{family:4},(e,addr)=>{clearTimeout(g);if(done)return;if(e){out("dns-failed "+e.code,103);return;}
const s=net.connect(port,addr);s.setTimeout(6000,()=>out("dropped",124));s.on("connect",()=>out("connected",0));
s.on("error",(x)=>out(x.code==="ECONNREFUSED"?"refused":"error "+x.code,x.code==="ECONNREFUSED"?107:102));});'
node_tcp_state() {
  local rc=0 out
  out="$(kubectl -n "${NS}" exec deploy/manager-domain-api -- node -e "${NODE_TCP}" "$1" "$2" 2>/dev/null)" || rc=$?
  node_tcp_verdict "${rc}" "${out}"
}
node_tcp_verdict() { # <exit code> <stdout>
  case "$1:$2" in
    0:connected) echo connected ;;
    107:refused) echo refused ;;
    124:dropped) echo dropped ;;
    *) echo "failed:rc=$1,out=$(tr '\n' ' ' <<<"$2" | head -c 80)" ;;
  esac
}

# expect_connected needs a TCP connection: "refused" is not enough, because Cilium's kube-proxy replacement rejects a
# Service with no ready backend at once, so a refusal says nothing about the policy or the peer. No probe here
# expects a refusal; one that did would need its own explicit check. expect_blocked accepts only "dropped". A
# "failed" result (exec, DNS or timer failure) fails either way.
expect_connected() { # <desc> <got>
  if [[ "$2" != connected ]]; then log_error "$1: expected a TCP connection, got $2"; exit 1; fi
  log_success "$1: connected."
}
expect_blocked() { # <desc> <got>
  if [[ "$2" != dropped ]]; then log_error "$1: expected dropped, got $2"; exit 1; fi
  log_success "$1: blocked (dropped)."
}

expect_http() { # <desc> <code>: any HTTP answer (the TCP path and the server work), not 000
  if [[ "$2" == 000 ]]; then log_error "$1: no HTTP answer (dropped?)"; exit 1; fi
  log_success "$1: HTTP $2."
}

gw_curl() { # <host> <curl args...> through the gateway entry point
  local host="$1"; shift
  curl -sS --cacert "${CHECK_DIR}/ca.crt" --max-time 20 --resolve "${host}:443:${GATEWAY_IP}" \
    --resolve "${host}:80:${GATEWAY_IP}" "$@"
}

newest_running() { # <ns> <selector>
  kubectl -n "$1" get pods -l "$2" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.metadata.name}{"\n"}{end}' | awk -F'|' '$1 == "" {print $2; exit}'
}

log_info "[TEST 46] platform-system default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed (the labelled set, the older pod-scoped set, nothing else)..."
for np in "${LABELLED_NP[@]}"; do
  if [[ "$(kubectl -n "${NS}" get networkpolicy "${np}" -o jsonpath='{.metadata.labels.beluga\.internal/policy-set}' 2>/dev/null)" != "platform-system-default-deny" ]]; then
    log_error "NetworkPolicy ${NS}/${np} missing or without the break-glass label (${SET_SELECTOR})"
    exit 1
  fi
done
for cnp in "${LABELLED_CNP[@]}"; do
  if [[ "$(kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" -o jsonpath='{.metadata.labels.beluga\.internal/policy-set}' 2>/dev/null)" != "platform-system-default-deny" ]]; then
    log_error "CiliumNetworkPolicy ${NS}/${cnp} missing or without the break-glass label"
    exit 1
  fi
  if [[ "$(kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" -o jsonpath='{.status.conditions[?(@.type=="Valid")].status}' 2>/dev/null)" == "False" ]]; then
    log_error "CiliumNetworkPolicy ${NS}/${cnp} is not Valid"
    exit 1
  fi
done
# manager-alert-intake-ingress renders only with observability.alertmanager.portal.enabled (D-ALERT-34), the same
# switch that mounts the alert-intake volume into manager-domain-api, so the live Deployment decides: with the volume
# the policy must exist (unlabelled, as the counts below check); without it the policy must not exist.
intake_vol="$(kubectl -n "${NS}" get deployment manager-domain-api -o jsonpath='{.spec.template.spec.volumes[?(@.name=="alert-intake")].name}')"
if [[ -n "${intake_vol}" ]]; then
  OLDER_NP+=(manager-alert-intake-ingress)
  log_info "Alertmanager portal receiver on (manager-domain-api mounts alert-intake): expecting manager-alert-intake-ingress."
elif kubectl -n "${NS}" get networkpolicy manager-alert-intake-ingress >/dev/null 2>&1; then
  log_error "manager-alert-intake-ingress exists but manager-domain-api has no alert-intake volume (portal receiver off): stale or hand-applied policy"
  exit 1
else
  log_info "Alertmanager portal receiver off: manager-alert-intake-ingress not expected."
fi
for np in "${OLDER_NP[@]}"; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then log_error "older NetworkPolicy ${np} missing"; exit 1; fi
done
for cnp in "${OLDER_CNP[@]}"; do
  if ! kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" >/dev/null 2>&1; then log_error "older CNP ${cnp} missing"; exit 1; fi
done
expected=$(( ${#LABELLED_NP[@]} + ${#LABELLED_CNP[@]} + ${#OLDER_NP[@]} + ${#OLDER_CNP[@]} ))
all="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -o name | wc -l | tr -d ' ')"
labelled="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -l "${SET_SELECTOR}" -o name | wc -l | tr -d ' ')"
if [[ "${all}" -ne "${expected}" || "${labelled}" -ne $(( ${#LABELLED_NP[@]} + ${#LABELLED_CNP[@]} )) ]]; then
  log_error "${all} policies in ${NS} (${labelled} labelled); expected ${expected} (untracked or hand-applied policy?)"
  kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy --show-labels >&2 || true
  exit 1
fi
log_success "${labelled} labelled and $(( all - labelled )) older policies, nothing else in ${NS}."

SSO_HOST="$(kubectl -n iam get apisixroute keycloak -o jsonpath='{.spec.http[0].match.hosts[0]}')"
ROUTE_DOMAIN="${SSO_HOST#sso.}"
if [[ -z "${SSO_HOST}" || "${ROUTE_DOMAIN}" == "${SSO_HOST}" ]]; then
  log_error "cannot derive baseDomain from ApisixRoute iam/keycloak (host='${SSO_HOST}')"
  exit 1
fi
if [[ -n "${BASE_DOMAIN:-}" && "${BASE_DOMAIN}" != "${ROUTE_DOMAIN}" ]]; then
  log_error "BASE_DOMAIN=${BASE_DOMAIN} but the cluster's Keycloak route uses ${ROUTE_DOMAIN}: wrong cluster?"
  exit 1
fi
BASE_DOMAIN="${ROUTE_DOMAIN}"
ISSUER="https://${SSO_HOST}/realms/beluga"
log_info "baseDomain from the Keycloak route: ${BASE_DOMAIN}; gateway ${GATEWAY_IP}"
kubectl get secret beluga-internal-ca-secret -n cert-manager -o jsonpath='{.data.ca\.crt}' | base64 -d > "${CHECK_DIR}/ca.crt"
if [[ ! -s "${CHECK_DIR}/ca.crt" ]]; then log_error "internal CA not readable from cert-manager/beluga-internal-ca-secret"; exit 1; fi

log_info "2. Every platform-system pod started under the deny (restart order: ${WORKLOADS[*]})..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
VM_START=""
check_started() { # <pod> <log pattern>
  local pod="$1" started
  started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
  # RFC 3339 UTC timestamps of the same form compare lexically.
  if [[ "${started}" < "${DENY_CREATED}" ]]; then
    log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start-up paths predate the deny. Restart in the runbook order, one at a time, waiting for each rollout, then re-run this test: $(printf "'kubectl -n ${NS} rollout restart %s' " "${WORKLOADS[@]}") and the manager-db instance (runbook)"
    exit 1
  fi
  # Every match fails except allowlisted cold-start patterns inside their window (scripts/common/log-scan.sh).
  if ! scan_pod_log "${NS}" "${pod}" "$2"; then exit 1; fi
  log_success "${pod} started ${started} (deny created ${DENY_CREATED}), ${LOG_SCAN_NOTE}."
  if [[ "${pod}" == victoria-metrics-* ]]; then VM_START="${started}"; fi
}
GENERIC='i/o timeout|context deadline exceeded|ETIMEDOUT|EAI_AGAIN|connection timed out|Connection timed out|No route to host'
# APISIX logs upstream timeouts of the applications themselves; only its DNS path is this namespace's (no etcd path
# since #757, the configuration arrives on the admin API).
APISIX_PAT='failed to query the DNS server'
for workload in "${WORKLOADS[@]}"; do
  kubectl -n "${NS}" rollout status "${workload}" --timeout=300s >/dev/null
  app="${workload#*/}"
  pattern="${GENERIC}"
  if [[ "${app}" == apisix ]]; then pattern="${APISIX_PAT}"; fi
  for pod in $(kubectl -n "${NS}" get pods -l "app=${app}" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}'); do
    check_started "${pod}" "${pattern}"
  done
done
MDB_POD="$(kubectl -n "${NS}" get cluster manager-db -o jsonpath='{.status.currentPrimary}')"
check_started "${MDB_POD}" 'i/o timeout|context deadline exceeded|connection timed out|Connection timed out'
conds="$(kubectl -n "${NS}" get cluster manager-db -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}')"
if [[ "${conds}" != *"Ready=True"* ]]; then log_error "manager-db not Ready under the deny: ${conds}"; exit 1; fi
if kubectl -n "${NS}" get objectstores.barmancloud.cnpg.io manager-db-backups >/dev/null 2>&1 && [[ "${conds}" != *"ContinuousArchiving=True"* ]]; then
  log_error "manager-db WAL archiving to SeaweedFS broken under the deny: ${conds}"
  exit 1
fi
log_success "manager-db Ready, conditions: ${conds% }."
not_ready="$(kubectl -n "${NS}" get pods -l 'app in (apisix,apisix-ingress-controller,manager-domain-api,manager-web,grafana,victoria-metrics,vmalert,alertmanager)' \
  -o jsonpath='{range .items[*]}{.metadata.name} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' | awk '$2 != "True" { print $1 }')"
if [[ -n "${not_ready}" ]]; then log_error "platform-system pods not Ready: ${not_ready//$'\n'/ }"; exit 1; fi
for job in internal-ca-distribution manager-db-migrate; do
  IFS='|' read -r created succeeded <<<"$(kubectl -n "${NS}" get job "${job}" -o jsonpath='{.metadata.creationTimestamp}|{.status.succeeded}' 2>/dev/null || true)"
  if [[ -z "${created}" || "${created}" < "${DENY_CREATED}" ]]; then
    log_error "Sync hook Job ${job} (created '${created}') predates the deny: let beluga-platform sync once more (the hooks run on every sync)"
    exit 1
  fi
  if [[ "${succeeded}" != "1" ]]; then
    log_error "Sync hook Job ${job} has not succeeded under the deny (succeeded='${succeeded}'): kubectl -n ${NS} logs job/${job}"
    exit 1
  fi
done
log_success "every pod Ready; internal-ca-distribution (API) and manager-db-migrate (DB) ran after the deny and succeeded."

log_info "3. Gateway entry points https://*.${BASE_DOMAIN} (the real user path)..."
disc="$(gw_curl "${SSO_HOST}" "${ISSUER}/.well-known/openid-configuration" || true)"
if ! grep -q "\"issuer\":\"${ISSUER}\"" <<<"${disc}"; then
  log_error "${ISSUER}/.well-known/openid-configuration through the gateway: ${disc:0:200}"
  exit 1
fi
jwks="$(gw_curl "${SSO_HOST}" "${ISSUER}/protocol/openid-connect/certs" || true)"
if ! grep -q '"keys"' <<<"${jwks}"; then log_error "JWKS through the gateway: ${jwks:0:200}"; exit 1; fi
log_success "issuer discovery and JWKS through the gateway (APISIX -> iam/keycloak 8080)."
while read -r route_ns host oidc; do
  [[ -z "${host}" ]] && continue
  read -r code location <<<"$(gw_curl "${host}" -o /dev/null -w '%{http_code} %{redirect_url}' "https://${host}/" || echo "000")"
  case "${code}" in
    000|502|503|504) log_error "https://${host}/ (route in ${route_ns}): HTTP ${code} (APISIX -> upstream dropped?)"; exit 1 ;;
  esac
  # Hubble never sampled APISIX's discovery hairpin to sso.<baseDomain>; this 302 to the issuer's authorize endpoint is
  # the proof that it works under the deny. APISIX builds that Location from the issuer discovery document, which it
  # fetches itself through the gateway and caches only in memory, and step 2 already required the APISIX pod to have
  # started after default-deny-all, so the discovery fetch behind this redirect ran under the policies.
  if [[ "${oidc}" == true && ( "${code}" != 302 || "${location}" != "${ISSUER}/protocol/openid-connect/auth"* ) ]]; then
    log_error "https://${host}/: openid-connect route must redirect to ${ISSUER} (discovery hairpin), got ${code} ${location:0:120}"
    exit 1
  fi
  http="$(gw_curl "${host}" -o /dev/null -w '%{http_code}' "http://${host}/" || echo 000)"
  if [[ "${http}" != 301 ]]; then log_error "http://${host}/ must answer 301, got ${http}"; exit 1; fi
  log_success "https://${host}/ -> HTTP ${code}${location:+ (${location%%\?*})}; http -> 301."
done < <(kubectl get apisixroute -A -o json | python3 -c '
import json, sys
seen = {}
for item in json.load(sys.stdin)["items"]:
    for http in item["spec"]["http"]:
        oidc = any(p.get("name") == "openid-connect" and p.get("enable", True) for p in http.get("plugins") or [])
        if "/*" not in (http.get("match") or {}).get("paths", []):
            continue
        for host in http["match"]["hosts"]:
            seen[host] = (item["metadata"]["namespace"], seen.get(host, ("", False))[1] or oidc)
for host, (ns, oidc) in sorted(seen.items()):
    print(ns, host, "true" if oidc else "false")')
MANAGER_HOST="manager.${BASE_DOMAIN}"
health="$(gw_curl "${MANAGER_HOST}" -o /dev/null -w '%{http_code}' "https://${MANAGER_HOST}/api/v1/health" || echo 000)"
if [[ "${health}" != 200 ]]; then log_error "https://${MANAGER_HOST}/api/v1/health: HTTP ${health}"; exit 1; fi
log_success "manager health API through the gateway: 200."

log_info "4. Egress from the real pods..."
APISIX_POD="$(newest_running "${NS}" app=apisix)"
expect_connected "apisix -> ${KC}:8080" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${KC}" 8080)"
expect_connected "apisix -> ${MGR}:8787" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${MGR}" 8787)"
expect_connected "apisix -> ${S3}:8333" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${S3}" 8333)"
expect_connected "apisix -> ${SSO_HOST}:443 (openid-connect hairpin)" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${SSO_HOST}" 443)"
expect_blocked "apisix -> ${API_HOST}:443" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${API_HOST}" 443)"
expect_blocked "apisix -> 1.1.1.1:443" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix 1.1.1.1 443)"
expect_blocked "apisix -> ${MDB}:5432" "$(bash_tcp_state "${NS}" "${APISIX_POD}" apisix "${MDB}" 5432)"

expect_connected "manager-domain-api -> ${MDB}:5432" "$(node_tcp_state "${MDB}" 5432)"
expect_connected "manager-domain-api -> ${KC}:8080" "$(node_tcp_state "${KC}" 8080)"
expect_connected "manager-domain-api -> lakekeeper.lakehouse.svc.cluster.local:8181" "$(node_tcp_state lakekeeper.lakehouse.svc.cluster.local 8181)"
expect_connected "manager-domain-api -> trino.analytics.svc.cluster.local:8443" "$(node_tcp_state trino.analytics.svc.cluster.local 8443)"
if kubectl -n streaming get svc flink-cluster-rest >/dev/null 2>&1; then
  expect_connected "manager-domain-api -> flink-cluster-rest.streaming.svc.cluster.local:8081" "$(node_tcp_state flink-cluster-rest.streaming.svc.cluster.local 8081)"
fi
expect_connected "manager-domain-api -> ${API_HOST}:443" "$(node_tcp_state "${API_HOST}" 443)"
expect_connected "manager-domain-api -> api.github.com:443 (FQDN allow)" "$(node_tcp_state api.github.com 443)"
expect_blocked "manager-domain-api -> github.com:443 (only api.github.com)" "$(node_tcp_state github.com 443)"
expect_blocked "manager-domain-api -> 1.1.1.1:443" "$(node_tcp_state 1.1.1.1 443)"
# APISIX admits 9080 from every source, so this drop is manager-domain-api's own egress.
expect_blocked "manager-domain-api -> ${GW}:80 (9080)" "$(node_tcp_state "${GW}" 80)"
jwks_code="$(kubectl -n "${NS}" exec deploy/manager-domain-api -- node -e \
  'fetch(process.argv[1],{signal:AbortSignal.timeout(8000)}).then(r=>console.log(r.status)).catch(()=>console.log("000"))' \
  "${ISSUER}/protocol/openid-connect/certs" 2>/dev/null || echo 000)"
if [[ "${jwks_code}" != 200 ]]; then log_error "manager-domain-api -> issuer JWKS through the gateway hairpin: ${jwks_code}"; exit 1; fi
log_success "manager-domain-api fetches the issuer JWKS through the gateway hairpin (TLS, internal CA): 200."

expect_connected "manager-db -> ${S3}:8333 (WAL archive)" "$(bash_tcp_state "${NS}" "${MDB_POD}" postgres "${S3}" 8333)"
expect_connected "manager-db -> ${API_HOST}:443" "$(bash_tcp_state "${NS}" "${MDB_POD}" postgres "${API_HOST}" 443)"
expect_blocked "manager-db -> 1.1.1.1:443" "$(bash_tcp_state "${NS}" "${MDB_POD}" postgres 1.1.1.1 443)"
expect_blocked "manager-db -> ${GW}:443" "$(bash_tcp_state "${NS}" "${MDB_POD}" postgres "${GW}" 443)"

log_info "5. Stand-ins carrying the selected labels, and an unlabelled pod..."
probe "${NS}" ps-netpol-ctl app=apisix-ingress-controller
probe "${NS}" ps-netpol-ca app=internal-ca-distribution
probe "${NS}" ps-netpol-mig app=manager-db-migrate
probe "${NS}" ps-netpol-plain
# The standalone admin API serves only /apisix/admin/configs (#757); without the key it answers 401, which is enough.
expect_http "controller stand-in -> ${ADMIN}:9180" "$(http_code "${NS}" ps-netpol-ctl "http://${ADMIN}:9180/apisix/admin/configs")"
expect_http "controller stand-in -> ${API_HOST}:443" "$(http_code "${NS}" ps-netpol-ctl "https://${API_HOST}/version")"
expect_blocked "controller stand-in -> ${GW}:80" "$(tcp_state "${NS}" ps-netpol-ctl "${GW}" 80)"
expect_http "internal-ca-distribution stand-in -> ${API_HOST}:443" "$(http_code "${NS}" ps-netpol-ca "https://${API_HOST}/version")"
# APISIX admits 443 from every source, so this drop is the stand-in's own egress.
expect_blocked "internal-ca-distribution stand-in -> ${GW}:443" "$(tcp_state "${NS}" ps-netpol-ca "${GW}" 443)"
expect_connected "manager-db-migrate stand-in -> ${MDB}:5432" "$(tcp_state "${NS}" ps-netpol-mig "${MDB}" 5432)"
expect_blocked "manager-db-migrate stand-in -> ${API_HOST}:443" "$(tcp_state "${NS}" ps-netpol-mig "${API_HOST}" 443)"
for target in "${API_HOST} 443" "${GW} 443" "${GW} 80" "${ADMIN} 9180" "${VMHOST} 8428" "${MDB} 5432" "${MGR} 8787" \
  "${KC} 8080" "1.1.1.1 443"; do
  read -r h p <<<"${target}"
  expect_blocked "unlabelled ${NS} pod -> ${h}:${p}" "$(tcp_state "${NS}" ps-netpol-plain "${h}" "${p}")"
done
# tcp_state reports a failed name lookup as failed:..., so every "dropped" above also proved allow-cluster-dns.
log_success "unlabelled ${NS} pod: DNS only (every name above resolved, every connection dropped)."

log_info "6. Ingress from a namespace without policies..."
probe default ps-netpol-default
expect_connected "default -> ${GW}:443 (public data plane)" "$(tcp_state default ps-netpol-default "${GW}" 443)"
expect_http "default -> ${GW}:80 (public data plane)" "$(http_code default ps-netpol-default "http://${GW}/")"
for target in "${ADMIN} 9180" "${MGR} 8787" "${WEB} 80" "${GRAFANA} 3000" "${VMHOST} 8428" "${MDB} 5432"; do
  read -r h p <<<"${target}"
  expect_blocked "default -> ${h}:${p}" "$(tcp_state default ps-netpol-default "${h}" "${p}")"
done

log_info "7. VictoriaMetrics grafana and manager-db scrapes..."
kubectl -n "${NS}" port-forward --address=127.0.0.1 svc/victoria-metrics :8428 >"${CHECK_DIR}/pf.log" 2>&1 &
PF_PID=$!
VM=""
for _ in $(seq 1 100); do
  port="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\).*/\1/p' "${CHECK_DIR}/pf.log" | head -1)"
  if [[ -n "${port}" ]]; then VM="http://127.0.0.1:${port}"; break; fi
  if ! kill -0 "${PF_PID}" 2>/dev/null; then break; fi
  sleep 0.2
done
if [[ -z "${VM}" ]]; then log_error "port-forward to ${NS}/victoria-metrics failed"; exit 1; fi
deadline=$((SECONDS + 90))
while :; do
  rc=0
  VM="${VM}" START="${VM_START}" python3 - <<'PY' || rc=$?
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


for expr in ('up{job="grafana"}', 'up{job="cnpg",cluster="manager-db"}'):
    up = query(expr)
    ts = query(f"timestamp({expr})")
    if len(up) != 1 or float(up[0]["value"][1]) != 1:
        sys.exit(f"FAIL: {expr} not up: {json.dumps(up)}")
    if float(ts[0]["value"][1]) < start:
        sys.exit(f"FAIL: {expr} sample predates the VictoriaMetrics restart")
print("PASS: grafana and manager-db scrapes up after VictoriaMetrics started")
PY
  if [[ "${rc}" -eq 0 ]]; then break; fi
  if (( SECONDS >= deadline )); then log_error "VictoriaMetrics in-namespace scrape check failed"; exit 1; fi
  sleep 15
done
log_success "VictoriaMetrics scrapes grafana and manager-db 9187 under the deny."

log_success "[TEST 46] platform-system default-deny is enforced; every gateway entry point, the SSO hairpin, the manager and the audit DB still work."

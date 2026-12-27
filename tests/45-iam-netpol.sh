#!/usr/bin/env bash
# LIVE: iam namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-IAM-1).
# Checks that beluga-platform iam-network-policy.yaml is deployed and enforced by Cilium, and that every SSO, LDAP,
# authorization and database path of the namespace still works under it (every platform login goes through this
# Keycloak; recovery is the kubectl break-glass in docs/runbooks/iam-network-policy.md):
#   deployment: the ten policies carry beluga.internal/policy-set=iam-default-deny and are the only NetworkPolicies
#     and CiliumNetworkPolicies in iam;
#   start-up under the deny: openldap, opa, openfga and keycloak started after default-deny-all (their start-up
#     paths ran under it: Keycloak's database and JGroups join, OpenFGA's wait-for-database and migrate init
#     containers), all Ready, no network failure logged since (see "Log scan" below); the latest Sync hooks ran
#     after the deny and completed;
#   database: Keycloak reaches postgres-main-rw 5432 and its /health/ready (database check) is UP; OpenFGA's init
#     containers (pg_isready, migrate) exited 0 under the deny;
#   gateway: https://sso.<baseDomain> discovery and JWKS; a password grant as beluga-analyst through the gateway
#     returns a token (Keycloak binds to OpenLDAP over LDAPS for the password check) and a wrong password is rejected
#     (400 invalid_grant, with no LDAP connection error in the Keycloak log: the response alone cannot tell a wrong
#     password from an outage); beluga-analyst is an LDAP federated user (user_entity.federation_link names an `ldap`
#     component), read with a read-only SELECT in the CNPG primary (#3). This test does not log in as the Keycloak
#     admin, so it no longer covers the master-realm token or the Admin REST API through the gateway;
#   legitimate clients, directly: Trino (Keycloak 8080, OPA 8181, OpenLDAP 389/636), the Flink JobManager and the
#     manager (Keycloak 8080), PostgreSQL (OpenLDAP 389); stand-ins carrying the selected labels for the DAG task pod,
#     the lakekeeper-bootstrap/migrate and flink-sql-submit Jobs and the iam hooks;
#   blocked: a pod in `default` and an unlabeled pod in `iam` reach no iam port (no TCP connection: a telnet:// probe
#     that connects to a silent server such as LDAP counts as connected, not as a timeout; a probe's DNS or exec
#     failure fails the run instead of counting as reached or blocked); the manager (a real pod in
#     a namespace without egress policy) reaches only Keycloak 8080; Keycloak reaches neither OpenLDAP 389, the API nor the
#     internet; the unlabeled iam pod's egress is DNS only;
#   metrics: the VictoriaMetrics opa job is up after OPA started.
# Log scan (scripts/common/log-scan.sh, as tests/46): every network-failure line in a pod's log fails the run,
# before or after Ready, unless it is on the helper's reviewed cold-start allowlist (today only VictoriaMetrics scrape
# timeouts, so nothing in iam is downgraded). Why no generic start-up window: #690, a one-shot start-up fetch over an
# undeclared path (Grafana to grafana.com) timed out at every start under a missing allow, and the probes below only
# test declared paths, so the log is the only detector for such a path. A failed `kubectl logs` now fails the run (it
# was ignored).
# Restart-aware: a pod older than the deny fails the run with the restart order (this script never restarts anything).
# Writes: throwaway curl pods (label purpose=tmp-netpol-check) in default, iam, analytics, lakehouse and streaming, a
# short-lived port-forward to VictoriaMetrics and temp files; all removed on exit. Reads the Trino client secret and
# the analyst password into 0600 temp files (as tests/07 and 22); prints no credentials.
# A password grant creates a short Keycloak session (as tests/07 and 22).
# BASE_DOMAIN: derived from the Keycloak ApisixRoute; if BASE_DOMAIN is set it must match. BELUGA_GATEWAY_IP: the
# gateway address for curl --resolve (default 127.0.0.1, as tests/20 and 22).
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
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39-44).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="iam"
SET_SELECTOR="beluga.internal/policy-set=iam-default-deny"
PROBE_IMAGE="curlimages/curl:8.23.0@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93"
GATEWAY_IP="${BELUGA_GATEWAY_IP:-127.0.0.1}"
API_HOST="kubernetes.default.svc.cluster.local"
KC="keycloak.iam.svc.cluster.local"
LDAP="openldap.iam.svc.cluster.local"
OPA="opa.iam.svc.cluster.local"
FGA="openfga.iam.svc.cluster.local"
PG="postgres-main-rw.database.svc.cluster.local"
POLICIES=(allow-cluster-dns keycloak-ingress keycloak-egress openldap-ingress opa-ingress openfga-ingress
  openfga-egress keycloak-hooks-egress openldap-hooks-egress default-deny-all)
HOOK_JOBS=(openldap-init keycloak-ldap-federation keycloak-group-mapper keycloak-role-migration keycloak-clients
  keycloak-users)
# Restart order of the runbook: the directory first (short LDAP outage, Recreate), then OPA and OpenFGA (rolling),
# Keycloak last (rolling: the new pod joins the old one over JGroups under the deny).
WORKLOADS=(deployment/openldap deployment/opa deployment/openfga deployment/keycloak)
PROBES=("default iam-netpol-default" "${NS} iam-netpol-plain" "${NS} iam-netpol-hook" "${NS} iam-netpol-ldapinit"
  "analytics iam-netpol-task" "lakehouse iam-netpol-lkboot" "lakehouse iam-netpol-lkmig" "streaming iam-netpol-sqlsub")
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
# labels are only ones no Service selects (Job/task labels), so a stand-in never joins a real Service.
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

# curl_exit <ns> <pod> <curl args...>: "<curl exit> <connects>" from a probe pod; curl_exit_in names the container
# (real pods). <connects> is curl's %{num_connects}, which curl writes on failure too: 1 once the TCP handshake
# completed, 0 if not (checked live with curlimages/curl 8.21.0 against openldap 389 from an allowed and a dropped pod,
# with Hubble); "-" when nothing was written (the exec itself failed). A probe that connects to a server that never
# speaks first (LDAP 389/636, JGroups 7800, PostgreSQL) ends in 28 like a dropped SYN, so only <connects> tells them
# apart. curl_verdict classifies the pair for expect_reached and expect_blocked.
curl_exit() {
  local ns="$1" pod="$2"; shift 2
  curl_exit_in "${ns}" "${pod}" "" "$@"
}

curl_exit_in() { # <ns> <pod> <container or ""> <curl args...>
  local ns="$1" pod="$2" container="$3"; shift 3
  local rc=0 connects
  local -a cflag=()
  if [[ -n "${container}" ]]; then cflag=(-c "${container}"); fi
  connects="$(kubectl -n "${ns}" exec "${pod}" ${cflag[@]+"${cflag[@]}"} -- \
    curl -sk --max-time 6 -o /dev/null -w '%{num_connects}' "$@" 2>/dev/null)" || rc=$?
  if [[ ! "${connects}" =~ ^[0-9]+$ ]]; then connects="-"; fi
  echo "${rc} ${connects}"
}

# curl_verdict "<rc> <connects>": "reached" (a TCP connection was made, or the peer refused it with rc 7: the SYN got
# through), "blocked" (rc 28 with no connection: dropped), or "error: <why>" for anything else (DNS failure, exec
# failure, no connection without a timeout), which proves neither.
curl_verdict() {
  local rc="${1%% *}" connects="${1##* }"
  if [[ "${connects}" =~ ^[1-9] || "${rc}" == 7 ]]; then echo reached; return; fi
  if [[ "${rc}" == 28 && "${connects}" == 0 ]]; then echo blocked; return; fi
  case "${rc}" in
    6) echo "error: probe error rc=6 (DNS: could not resolve the host)" ;;
    1) echo "error: rc=1 with no connection (exec failure?)" ;;
    *) echo "error: probe error rc=${rc} with no connection" ;;
  esac
}

# tcp_exit <ns> <pod> <container> <host> <port>: bash /dev/tcp from a real pod whose image has bash and coreutils
# (Trino, PostgreSQL). 0 = connected, 124 = timeout (dropped), anything else = refused, DNS error or exec failure.
# Only expect_connected (0 and nothing else) reads it.
tcp_exit() {
  local ns="$1" pod="$2" container="$3" host="$4" port="$5" rc=0
  kubectl -n "${ns}" exec "${pod}" -c "${container}" -- timeout 6 bash -c "exec 3<>/dev/tcp/${host}/${port}" \
    >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

# kc_tcp_exit <host> <port>: the same from the Keycloak pod, with the timeout on this side (the Keycloak image is
# not guaranteed to ship coreutils `timeout`). 0 = connected; 124 = the remote shell started and made no connection
# within 8s (dropped); 125 = the remote shell never started within 8s (the exec itself hung: not a drop); anything else
# = refused, DNS error (bash /dev/tcp fails fast with 1) or exec failure.
kc_tcp_exit() {
  local rc=0 pid waited=0 out="${CHECK_DIR}/kc_tcp.out"
  : > "${out}"
  kubectl -n "${NS}" exec "${KC_POD}" -c keycloak -- bash -c "echo started; exec 3<>/dev/tcp/$1/$2" >"${out}" 2>/dev/null &
  pid=$!
  while kill -0 "${pid}" 2>/dev/null; do
    if (( waited >= 80 )); then
      kill "${pid}" >/dev/null 2>&1 || true; wait "${pid}" 2>/dev/null || true
      if grep -qx started "${out}"; then echo 124; else echo 125; fi
      return
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "${pid}" || rc=$?
  echo "${rc}"
}

# node_tcp_exit <host> <port>: TCP connect from the manager domain-api (Node.js image, no shell tools). 0 = connected,
# 124 = Node's own 6s socket timeout (dropped: only the running script exits 124), 2 = socket error (refused, DNS),
# anything else = exec failure.
node_tcp_exit() {
  local rc=0
  kubectl -n platform-system exec deploy/manager-domain-api -- node -e \
    'const s=require("net").connect(Number(process.argv[2]),process.argv[1]);s.setTimeout(6000,()=>process.exit(124));s.on("connect",()=>process.exit(0));s.on("error",()=>process.exit(2));' \
    "$1" "$2" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

# expect_blocked <desc> <curl_exit result>, or <desc> <rc> <timeout code> for the tcp helpers (124: only that code is a
# drop; 0, 125, refused, DNS or exec failures fail the run).
expect_blocked() {
  local verdict
  if [[ -n "${3:-}" ]]; then
    if [[ "$2" != "$3" ]]; then
      log_error "$1: must be blocked (exit $3 = no connection before the timeout) but got exit=$2 (0 = connected, 125 = the exec hung, else refused, DNS or exec failure)"
      exit 1
    fi
  else
    verdict="$(curl_verdict "$2")"
    if [[ "${verdict}" != blocked ]]; then
      log_error "$1: must be blocked but ${verdict} (rc connects: $2)"
      exit 1
    fi
  fi
  log_success "$1: blocked (no TCP connection before the timeout)."
}

expect_reached() { # <desc> <curl_exit result>: a connection or a refusal; a drop, DNS or exec failure fails the run
  local verdict
  verdict="$(curl_verdict "$2")"
  case "${verdict}" in
    reached) log_success "$1: reached (rc connects: $2; 28 after a connection = the server sends nothing first)." ;;
    blocked) log_error "$1: must be reachable but no TCP connection before the timeout (dropped)"; exit 1 ;;
    *) log_error "$1: must be reachable but ${verdict} (rc connects: $2)"; exit 1 ;;
  esac
}

expect_connected() { # <desc> <rc>: /dev/tcp must connect (0), not merely avoid a timeout
  if [[ "$2" -ne 0 ]]; then
    log_error "$1: must connect but failed (exit=$2; 124 = dropped)"
    exit 1
  fi
  log_success "$1: connected."
}

gw_curl() { # <curl args...> through the gateway entry point
  curl -sS --cacert "${CHECK_DIR}/ca.crt" --max-time 20 --resolve "${SSO_HOST}:443:${GATEWAY_IP}" "$@"
}

newest_running() { # <ns> <selector>
  kubectl -n "$1" get pods -l "$2" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.metadata.name}{"\n"}{end}' | awk -F'|' '$1 == "" {print $2; exit}'
}

# beluga-analyst must be federated from LDAP, or a password grant would not exercise the LDAP bind path. Read from the
# Keycloak database (read-only session, local peer auth in the CNPG pod: no password anywhere). Run it after a grant:
# Keycloak imports the LDAP user on first lookup.
require_ldap_federated() {
  local primary provider
  if ! primary="$(kubectl -n database get cluster postgres-main -o jsonpath='{.status.currentPrimary}')" ||
      [[ -z "${primary}" ]]; then
    log_error "no current primary for the CNPG cluster database/postgres-main"
    exit 1
  fi
  if ! provider="$(kubectl -n database exec "${primary}" -c postgres -- \
      env PGOPTIONS='-c default_transaction_read_only=on' psql -X -U postgres -d keycloak -v ON_ERROR_STOP=1 -Atc \
      "SELECT c.provider_id FROM user_entity u JOIN realm r ON r.id = u.realm_id JOIN component c ON c.id = u.federation_link WHERE r.name = 'beluga' AND u.username = 'beluga-analyst'")"; then
    log_error "cannot read user_entity.federation_link from database keycloak on ${primary}"
    exit 1
  fi
  if [[ "${provider}" != ldap ]]; then
    log_error "beluga-analyst (realm beluga) federation provider: expected 'ldap', actual '${provider:-no row or no federation_link}': not an LDAP user, so a login would not exercise the LDAP bind path"
    exit 1
  fi
  log_success "beluga-analyst is federated from LDAP (user_entity.federation_link)."
}

log_info "[TEST 45] iam default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed (and nothing else in iam)..."
for np in "${POLICIES[@]}"; do
  if [[ "$(kubectl -n "${NS}" get networkpolicy "${np}" -o jsonpath='{.metadata.labels.beluga\.internal/policy-set}' 2>/dev/null)" != "iam-default-deny" ]]; then
    log_error "NetworkPolicy ${NS}/${np} missing or without the break-glass label (${SET_SELECTOR})"
    exit 1
  fi
done
all="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -o name | wc -l | tr -d ' ')"
labelled="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -l "${SET_SELECTOR}" -o name | wc -l | tr -d ' ')"
if [[ "${all}" -ne "${#POLICIES[@]}" || "${labelled}" -ne "${#POLICIES[@]}" ]]; then
  log_error "${all} policies in ${NS}, ${labelled} labeled; expected exactly the ${#POLICIES[@]} labeled ones (untracked or hand-applied policy?)"
  kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy --show-labels >&2 || true
  exit 1
fi
log_success "${#POLICIES[@]} labeled NetworkPolicies, no other policy in ${NS}."

SSO_HOST="$(kubectl -n "${NS}" get apisixroute keycloak -o jsonpath='{.spec.http[0].match.hosts[0]}')"
ROUTE_DOMAIN="${SSO_HOST#sso.}"
if [[ -z "${SSO_HOST}" || "${ROUTE_DOMAIN}" == "${SSO_HOST}" ]]; then
  log_error "cannot derive baseDomain from ApisixRoute ${NS}/keycloak (host='${SSO_HOST}')"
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

log_info "2. Every iam pod started under the deny (restart order: ${WORKLOADS[*]})..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
OPA_START=""
for workload in "${WORKLOADS[@]}"; do
  kubectl -n "${NS}" rollout status "${workload}" --timeout=300s >/dev/null
  app="${workload#*/}"
  for pod in $(kubectl -n "${NS}" get pods -l "app=${app}" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}'); do
    started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
    # RFC 3339 UTC timestamps of the same form compare lexically.
    if [[ "${started}" < "${DENY_CREATED}" ]]; then
      log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start-up paths predate the deny. Restart in the runbook order, one at a time, waiting for each rollout and re-running this test: $(printf "'kubectl -n ${NS} rollout restart %s' " "${WORKLOADS[@]}")"
      exit 1
    fi
    if [[ "${app}" == opa ]]; then OPA_START="${started}"; fi
    # A network failure in a pod's log since it started is a missing allow (Cilium drops, so it times out); only
    # allowlisted cold-start patterns may warn instead (scripts/common/log-scan.sh).
    if ! scan_pod_log "${NS}" "${pod}" 'i/o timeout|no such host|context deadline exceeded|connection timed out|Connection timed out|SocketTimeoutException|ConnectException|No route to host'; then
      exit 1
    fi
    log_success "${pod} started ${started} (deny created ${DENY_CREATED}), ${LOG_SCAN_NOTE}."
  done
done
not_ready="$(kubectl -n "${NS}" get pods -l 'app in (keycloak,openldap,opa,openfga)' -o jsonpath='{range .items[*]}{.metadata.name} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' | awk '$2 != "True" { print $1 }')"
if [[ -n "${not_ready}" ]]; then
  log_error "iam pods not Ready: ${not_ready//$'\n'/ }"
  exit 1
fi
for job in "${HOOK_JOBS[@]}"; do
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
log_success "keycloak, openldap, opa and openfga Ready; the ${#HOOK_JOBS[@]} Sync hooks ran after the deny and succeeded."

log_info "3. Databases under the deny..."
KC_POD="$(newest_running "${NS}" app=keycloak)"
FGA_POD="$(newest_running "${NS}" app=openfga)"
expect_connected "keycloak -> ${PG}:5432" "$(kc_tcp_exit "${PG}" 5432)"
ready="$(kubectl -n "${NS}" exec "${KC_POD}" -c keycloak -- bash -c \
  'exec 3<>/dev/tcp/127.0.0.1/9000 && printf "GET /health/ready HTTP/1.0\r\nHost: localhost\r\n\r\n" >&3 && cat <&3' 2>/dev/null || true)"
if ! grep -q '"status": *"UP"' <<<"${ready}"; then
  log_error "Keycloak /health/ready is not UP (database check): ${ready:0:300}"
  exit 1
fi
log_success "Keycloak /health/ready UP (database check)."
kc_init="$(kubectl -n "${NS}" get pod "${KC_POD}" -o jsonpath='{range .status.initContainerStatuses[*]}{.name}={.state.terminated.exitCode} {end}')"
if [[ "${kc_init}" != *"wait-for-database=0"* ]]; then
  log_error "Keycloak wait-for-database did not exit 0 under the deny (pg_isready to postgres-main): ${kc_init}"
  exit 1
fi
log_success "Keycloak init container ran pg_isready against ${PG} under the deny (${kc_init% })."
init_exit="$(kubectl -n "${NS}" get pod "${FGA_POD}" -o jsonpath='{range .status.initContainerStatuses[*]}{.name}={.state.terminated.exitCode} {end}')"
if [[ "${init_exit}" != *"wait-for-database=0"* || "${init_exit}" != *"migrate=0"* ]]; then
  log_error "OpenFGA init containers did not both exit 0 under the deny (pg_isready to postgres-main, migrate): ${init_exit}"
  exit 1
fi
log_success "OpenFGA init containers ran pg_isready and migrate against ${PG} under the deny (${init_exit% })."

log_info "4. Gateway entry point https://${SSO_HOST} and the LDAP bind path..."
disc="$(gw_curl "${ISSUER}/.well-known/openid-configuration" || true)"
if ! grep -q "\"issuer\":\"${ISSUER}\"" <<<"${disc}"; then
  log_error "${ISSUER}/.well-known/openid-configuration through the gateway: ${disc:0:200}"
  exit 1
fi
jwks="$(gw_curl "${ISSUER}/protocol/openid-connect/certs" || true)"
if ! grep -q '"keys"' <<<"${jwks}"; then
  log_error "${ISSUER}/protocol/openid-connect/certs through the gateway: ${jwks:0:200}"
  exit 1
fi
log_success "issuer discovery and JWKS through the gateway."
umask_old="$(umask)"; umask 077
kubectl -n "${NS}" get secret keycloak-client-secrets -o jsonpath='{.data.trino}' | base64 -d > "${CHECK_DIR}/trino.secret"
kubectl -n platform-system get secret beluga-credentials -o jsonpath='{.data.user-password-analyst}' | base64 -d > "${CHECK_DIR}/analyst.pass"
printf 'not-the-password' > "${CHECK_DIR}/wrong.pass"
umask "${umask_old}"
for f in trino.secret analyst.pass; do
  if [[ ! -s "${CHECK_DIR}/${f}" ]]; then log_error "credential ${f} not readable"; exit 1; fi
done
grant() { # <password file> -> HTTP status and body (the password grant, as tests/07)
  gw_curl -o "${CHECK_DIR}/grant.json" -w '%{http_code}' -d grant_type=password -d client_id=trino \
    --data-urlencode "client_secret@${CHECK_DIR}/trino.secret" -d username=beluga-analyst \
    --data-urlencode "password@$1" -d scope=openid "${ISSUER}/protocol/openid-connect/token" || true
}
GRANT_T0="${SECONDS}"
code="$(grant "${CHECK_DIR}/analyst.pass")"
if [[ "${code}" != "200" ]] || ! grep -q '"access_token"' "${CHECK_DIR}/grant.json"; then
  log_error "password grant as beluga-analyst through the gateway: HTTP ${code} (Keycloak -> OpenLDAP 636 bind?)"
  exit 1
fi
require_ldap_federated
# A wrong password on the password grant is HTTP 400 invalid_grant "Invalid user credentials" (RFC 6749 5.2; Keycloak
# 26.7.1 directgrant ValidatePassword). The response cannot tell a wrong password from an LDAP outage at the bind:
# LDAPOperationManager.authenticate wraps any non-authentication NamingException (CommunicationException, an LDAPS
# connect timeout) into AuthenticationException, which LDAPStorageProvider.validPassword turns into "invalid", so an
# unreachable OpenLDAP also gives 400 invalid_grant and the event error invalid_user_credentials. Two things separate
# them: the valid grant just above returned 200 (the bind path works), and Keycloak logs that wrap at ERROR as
# "Unexpected exception when validating password of DN", which must not appear for these grants. (An outage at the
# user lookup before the bind fails differently, not as invalid_grant.)
code="$(grant "${CHECK_DIR}/wrong.pass")"
if [[ "${code}" != "400" ]] || ! grep -q '"error": *"invalid_grant"' "${CHECK_DIR}/grant.json" ||
    ! grep -q 'Invalid user credentials' "${CHECK_DIR}/grant.json"; then
  log_error "a wrong password must be rejected by LDAP (400 invalid_grant, Invalid user credentials), got HTTP ${code}: $(head -c 200 "${CHECK_DIR}/grant.json")"
  exit 1
fi
# Read the log first and fail if the read fails: an empty read must not pass as "no LDAP error". The patterns are the
# ERROR-level LDAP failures of Keycloak 26.7.1 (federation/ldap: LDAPOperationManager, LDAPIdentityStore,
# LDAPContextManager, LDAPStorageProvider): the bind wrap above; "Could not query server using DN" and "... with
# paginated query" (the user lookup before the bind); "Querying of LDAP failed" and "Failed to query LDAP" (the lookup's
# ModelException and the paginated lookup, as they surface in the log); "Could not negotiate TLS" (StartTLS); and the
# javax.naming CommunicationException / ServiceUnavailableException of their stack traces. "LDAP Connection TimeOut"
# (a RuntimeException at the bind) is logged only at DEBUG, so it matches only with DEBUG logging on.
if ! kubectl -n "${NS}" logs -l app=keycloak -c keycloak --tail=-1 --prefix --since="$((SECONDS - GRANT_T0 + 30))s" \
    >"${CHECK_DIR}/kc-grant.log" 2>"${CHECK_DIR}/kc-grant.err"; then
  log_error "cannot read the Keycloak log for the grants, so an LDAP connection failure cannot be ruled out: $(head -c 300 "${CHECK_DIR}/kc-grant.err")"
  exit 1
fi
ldap_fail="$(grep -E 'Unexpected exception when validating password|Could not query server (using DN|with paginated query)|Querying of LDAP failed|Failed to query LDAP|Could not negotiate TLS|LDAP Query failed|CommunicationException|ServiceUnavailableException|LDAP Connection TimeOut' \
  "${CHECK_DIR}/kc-grant.log" | tail -3 || true)"
if [[ -n "${ldap_fail}" ]]; then
  log_error "Keycloak logged an LDAP connection failure during the grants (the wrong-password rejection is not an LDAP answer):"$'\n'"${ldap_fail}"
  exit 1
fi
log_success "LDAP-federated password grant through the gateway: valid 200, wrong 400 invalid_grant with no LDAP connection error in the Keycloak log (Keycloak -> OpenLDAP LDAPS bind)."

log_info "5. Legitimate clients reach iam directly..."
TRINO_POD="$(newest_running analytics app=trino,role=coordinator)"
for target in "${KC} 8080" "${OPA} 8181" "${LDAP} 389" "${LDAP} 636"; do
  read -r h p <<<"${target}"
  expect_connected "analytics/trino -> ${h}:${p}" "$(tcp_exit analytics "${TRINO_POD}" trino "${h}" "${p}")"
done
PRIMARY="$(kubectl -n database get cluster postgres-main -o jsonpath='{.status.currentPrimary}')"
expect_connected "database/postgres-main -> ${LDAP}:389 (pg_hba ldap)" "$(tcp_exit database "${PRIMARY}" postgres "${LDAP}" 389)"
JM_POD="$(newest_running streaming app=flink-cluster,component=jobmanager)"
if [[ -n "${JM_POD}" ]] && kubectl -n streaming get networkpolicy flink-cluster-egress \
    -o jsonpath='{.spec.egress[*].to[*].podSelector.matchLabels.app}' | grep -qw keycloak; then
  expect_reached "streaming/flink JobManager -> ${KC}:8080" \
    "$(curl_exit_in streaming "${JM_POD}" flink-main-container "http://${KC}:8080/realms/beluga")"
else
  log_info "no JobManager or no Keycloak egress in flink-cluster-egress (lakekeeper.openfga.enabled=false): skipped."
fi
expect_connected "platform-system/manager-domain-api -> ${KC}:8080" "$(node_tcp_exit "${KC}" 8080)"
expect_connected "${NS}/keycloak -> ${LDAP}:636 (LDAPS federation)" "$(kc_tcp_exit "${LDAP}" 636)"
probe analytics iam-netpol-task app=airflow-trino-task
probe lakehouse iam-netpol-lkboot app=lakekeeper-bootstrap
probe lakehouse iam-netpol-lkmig app=lakekeeper-migrate
probe streaming iam-netpol-sqlsub app=flink-sql-submit
probe "${NS}" iam-netpol-hook app=keycloak-users
probe "${NS}" iam-netpol-ldapinit app=openldap-init
expect_reached "analytics DAG task stand-in -> keycloak token endpoint" \
  "$(curl_exit analytics iam-netpol-task -X POST "http://${KC}:8080/realms/beluga/protocol/openid-connect/token")"
expect_reached "lakehouse lakekeeper-bootstrap stand-in -> ${KC}:8080" "$(curl_exit lakehouse iam-netpol-lkboot "http://${KC}:8080/realms/beluga")"
expect_reached "lakehouse lakekeeper-migrate stand-in -> ${FGA}:8081" "$(curl_exit lakehouse iam-netpol-lkmig "http://${FGA}:8081/")"
if kubectl -n streaming get networkpolicy flink-sql-submit-egress \
    -o jsonpath='{.spec.egress[*].to[*].podSelector.matchLabels.app}' | grep -qw keycloak; then
  expect_reached "streaming flink-sql-submit stand-in -> ${KC}:8080" "$(curl_exit streaming iam-netpol-sqlsub "http://${KC}:8080/realms/beluga")"
fi
expect_reached "iam hook stand-in (keycloak-users) -> ${KC}:8080" "$(curl_exit "${NS}" iam-netpol-hook "http://${KC}:8080/realms/beluga")"
expect_blocked "iam hook stand-in (keycloak-users) -> ${LDAP}:389" "$(curl_exit "${NS}" iam-netpol-hook "telnet://${LDAP}:389")"
expect_reached "iam openldap-init stand-in -> ${LDAP}:389" "$(curl_exit "${NS}" iam-netpol-ldapinit "telnet://${LDAP}:389")"
expect_blocked "iam openldap-init stand-in -> ${KC}:8080" "$(curl_exit "${NS}" iam-netpol-ldapinit "http://${KC}:8080/")"

log_info "6. Unlisted callers and unlisted egress are blocked..."
pod_ip() { kubectl -n "${NS}" get pods -l "app=$1" --field-selector=status.phase=Running -o jsonpath='{.items[0].status.podIP}'; }
KC_IP="$(pod_ip keycloak)"; LDAP_IP="$(pod_ip openldap)"; OPA_IP="$(pod_ip opa)"; FGA_IP="$(pod_ip openfga)"
probe default iam-netpol-default
probe "${NS}" iam-netpol-plain
for src in "default iam-netpol-default" "${NS} iam-netpol-plain"; do
  ns="${src%% *}" pod="${src##* }"
  for target in "http://${KC_IP}:8080/" "http://${KC_IP}:9000/health" "telnet://${KC_IP}:7800" \
    "telnet://${LDAP_IP}:389" "telnet://${LDAP_IP}:636" "http://${OPA_IP}:8181/health" \
    "http://${FGA_IP}:8081/" "http://${FGA_IP}:8080/healthz"; do
    expect_blocked "${ns}/${pod} -> ${target}" "$(curl_exit "${ns}" "${pod}" "${target}")"
  done
done
expect_blocked "unlabeled iam pod -> ${API_HOST}:443" "$(curl_exit "${NS}" iam-netpol-plain "https://${API_HOST}/")"
expect_blocked "unlabeled iam pod -> ${SSO_HOST}:443" "$(curl_exit "${NS}" iam-netpol-plain "https://${SSO_HOST}/")"
expect_blocked "unlabeled iam pod -> 1.1.1.1:443" "$(curl_exit "${NS}" iam-netpol-plain https://1.1.1.1/)"
expect_blocked "unlabeled iam pod -> ${PG}:5432" "$(curl_exit "${NS}" iam-netpol-plain "telnet://${PG}:5432")"
# The manager runs in platform-system, which has no egress policy yet: these drops are the iam ingress side alone.
expect_blocked "platform-system/manager-domain-api -> ${LDAP}:389" "$(node_tcp_exit "${LDAP}" 389)" 124
expect_blocked "platform-system/manager-domain-api -> ${OPA}:8181" "$(node_tcp_exit "${OPA}" 8181)" 124
expect_blocked "platform-system/manager-domain-api -> ${FGA}:8081" "$(node_tcp_exit "${FGA}" 8081)" 124
expect_blocked "keycloak -> ${LDAP}:389 (federation is LDAPS only)" "$(kc_tcp_exit "${LDAP}" 389)" 124
expect_blocked "keycloak -> ${API_HOST}:443" "$(kc_tcp_exit "${API_HOST}" 443)" 124
expect_blocked "keycloak -> 1.1.1.1:443" "$(kc_tcp_exit 1.1.1.1 443)" 124
expect_blocked "keycloak -> ${SSO_HOST}:443 (no self-call through the gateway)" "$(kc_tcp_exit "${SSO_HOST}" 443)" 124

log_info "7. VictoriaMetrics opa scrape..."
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
  VM="${VM}" START="${OPA_START}" python3 - <<'PY' || rc=$?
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


up = query('up{job="opa"}')
ts = query('timestamp(up{job="opa"})')
if len(up) != 1 or float(up[0]["value"][1]) != 1:
    sys.exit(f"FAIL: opa scrape not up: {json.dumps(up)}")
if float(ts[0]["value"][1]) < start:
    sys.exit("FAIL: opa scrape sample predates the OPA pod start")
print("PASS: the opa scrape job is up after OPA started")
PY
  if [[ "${rc}" -eq 0 ]]; then break; fi
  if (( SECONDS >= deadline )); then log_error "VictoriaMetrics -> opa 8181 scrape check failed"; exit 1; fi
  sleep 15
done
log_success "VictoriaMetrics scrapes opa 8181 under the deny."

log_success "[TEST 45] iam default-deny is enforced; SSO, LDAP, OPA, OpenFGA, the databases and metrics still work."

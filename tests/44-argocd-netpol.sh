#!/usr/bin/env bash
# LIVE: argocd namespace default-deny NetworkPolicy enforcement (#125 T-011/T-015, D-NP-ARGO-1).
# Checks that beluga-platform argocd-network-policy.yaml is deployed and enforced by Cilium, and that GitOps itself
# still works under it (this namespace runs the ArgoCD that syncs the policy; recovery is the kubectl break-glass in
# docs/runbooks/argocd-network-policy.md):
#   deployment: the Beluga policy set (label beluga.internal/policy-set=argocd-default-deny) and the seven untracked
#     upstream argocd-*-network-policy objects are all present;
#   start-up under the deny: every ArgoCD pod started after default-deny-all (API informers, redis's secret-init
#     Secret read, dex/notifications/appset informers ran under the deny), all Ready; a network timeout or DNS
#     failure in a pod's log fails the run when Hubble shows a policy drop for that pod or the failure recurs within
#     NET_FAIL_WINDOW (default 5m), and is only a warning otherwise (an old one-off upstream/API timeout);
#   GitHub: the repo-server runs `git ls-remote` against the tracked repository and a Go (helm) fetch of a missing
#     file on github.com gets an HTTP status;
#   sync end to end: a refresh of beluga-root, beluga-platform and beluga-data reconciles after the request and each
#     reaches Synced/Healthy at the repository HEAD the repo-server just read (every revisions[] entry for a
#     multi-source Application such as the Kakao beluga-root), with no ComparisonError;
#   gateway: https://argocd.<baseDomain> serves the UI, /api/version, /api/v1/settings (OIDC issuer
#     sso.<baseDomain>) and 401 for an anonymous /api/v1/applications;
#   SSO: the issuer's /.well-known/openid-configuration through the gateway; /auth/login redirects to the issuer's
#     authorize endpoint (the server fetched discovery under the deny); a full authorization-code login as the
#     platform admin returns the argocd.token cookie, userinfo and applications (token exchange and JWKS from the
#     server, through the gateway hairpin). SKIP_ARGOCD_SSO_LOGIN=1 skips only the login step;
#   egress from the real pods (bash /dev/tcp): each reaches what it needs and nothing else (github.com only from
#     the repo-server, the API never from the repo-server, sso.<baseDomain> only from the server, no internet);
#   ingress: a pod in `default` reaches none of redis 6379, repo-server 8081 or dex 5556/5557 (in-namespace ingress
#     from an unlabeled argocd pod is not tested: that pod's own egress deny would drop it regardless);
#   egress of an unlabeled pod in `argocd`: DNS only (names resolve, the API, github.com, 1.1.1.1 and the gateway are
#     dropped);
#   the VictoriaMetrics argocd scrape jobs are up after the pods started.
# Residual, reported not asserted: the upstream policies still admit any source to argocd-server 8080 and any
# namespace to the metrics, appset 7000/8080 and dex 5558 ports (NetworkPolicies are additive).
# Restart-aware: a pod older than the deny fails the run with the restart order (this script never restarts
# anything itself).
# Writes: the argocd.argoproj.io/refresh annotation on the three Applications (ArgoCD removes it), two throwaway curl
# pods (label purpose=tmp-netpol-check; one in `default`, one in `argocd`), a short-lived port-forward to
# VictoriaMetrics, temp files; all removed on exit. Reads the Keycloak admin password into a 0600 temp file for the
# login (as tests/22); prints no credentials. On a log match it reads Hubble drops with `hubble observe` in the
# Cilium agent of the pod's node (read-only exec).
# BASE_DOMAIN: derived from the argocd ApisixRoute; if BASE_DOMAIN is set it must match. BELUGA_GATEWAY_IP: the
# gateway address for curl --resolve (default 127.0.0.1, as tests/20 and 22).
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
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39-43).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="argocd"
SET_SELECTOR="beluga.internal/policy-set=argocd-default-deny"
PROBE_IMAGE="curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13"
GATEWAY_IP="${BELUGA_GATEWAY_IP:-127.0.0.1}"
API_HOST="kubernetes.default.svc.cluster.local"
KC_HOST="keycloak.iam.svc.cluster.local"
REDIS="argocd-redis.argocd.svc.cluster.local"
REPO="argocd-repo-server.argocd.svc.cluster.local"
DEX="argocd-dex-server.argocd.svc.cluster.local"
APPS=(beluga-root beluga-platform beluga-data)
SYNC_WAIT_SECONDS="${SYNC_WAIT_SECONDS:-600}"
PROBES=("default argocd-netpol-default" "${NS} argocd-netpol-plain")
BELUGA_NPS=(allow-cluster-dns beluga-argocd-server-ingress beluga-argocd-repo-server-ingress beluga-argocd-redis-ingress
  beluga-argocd-application-controller-ingress beluga-argocd-notifications-controller-ingress
  beluga-argocd-server-egress beluga-argocd-application-controller-egress beluga-argocd-repo-server-egress
  beluga-argocd-repo-client-egress default-deny-all)
BELUGA_CNPS=(beluga-argocd-kube-apiserver-egress beluga-argocd-repo-server-github-egress)
UPSTREAM_NPS=(argocd-application-controller-network-policy argocd-applicationset-controller-network-policy
  argocd-dex-server-network-policy argocd-notifications-controller-network-policy argocd-redis-network-policy
  argocd-repo-server-network-policy argocd-server-network-policy)
# Restart order of the runbook: non-critical first, the GitOps path (redis, repo-server, controller) last. Single
# source shared with scripts/gitops/restart-predating-deny.sh (#737).
WORKLOADS=("${DENY_RESTART_ORDER_ARGOCD[@]}")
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

# probe <namespace> <name>: throwaway curl pod with the Pod Security `restricted` fields and no label the allows
# select (it must not join an ArgoCD Service either).
probe() {
  local ns="$1" name="$2"
  kubectl -n "${ns}" delete pod "${name}" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n "${ns}" run "${name}" --restart=Never --labels="purpose=tmp-netpol-check" \
    --image="${PROBE_IMAGE}" --overrides="$(printf '{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":100,"runAsGroup":101,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"%s","image":"%s","command":["sleep","300"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}' "${name}" "${PROBE_IMAGE}")" \
    >/dev/null
  kubectl -n "${ns}" wait --for=condition=Ready "pod/${name}" --timeout=90s >/dev/null
  wait_cilium_endpoint_ready "${ns}" "${name}"
}

# curl_exit <ns> <pod> <curl args...>: curl's exit code only (28 = timeout/dropped; anything else = the TCP
# connection was made or refused).
curl_exit() {
  local ns="$1" pod="$2"; shift 2
  local rc=0
  kubectl -n "${ns}" exec "${pod}" -- curl -sk --max-time 6 -o /dev/null "$@" >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

# tcp_exit <pod> <container> <host> <port>: TCP connect from a real ArgoCD pod with bash's /dev/tcp (the ArgoCD
# image has bash and coreutils, no curl). 0 = connected, 124 = timeout (dropped), anything else = refused/DNS error.
tcp_exit() {
  local pod="$1" container="$2" host="$3" port="$4" rc=0
  kubectl -n "${NS}" exec "${pod}" -c "${container}" -- timeout 6 bash -c "exec 3<>/dev/tcp/${host}/${port}" \
    >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

expect_blocked() { # <desc> <rc> [timeout code, default 28 (curl)]
  if [[ "$2" -ne "${3:-28}" ]]; then
    log_error "$1: must be blocked but connected or failed otherwise (exit=$2)"
    exit 1
  fi
  log_success "$1: blocked (timeout)."
}

expect_reached() { # <desc> <rc> [timeout code, default 28 (curl)]
  if [[ "$2" -eq "${3:-28}" ]]; then
    log_error "$1: must be reachable but timed out (dropped)"
    exit 1
  fi
  log_success "$1: reached (exit=$2)."
}

expect_connected() { # <desc> <rc>: /dev/tcp must connect (0), not merely avoid a timeout
  if [[ "$2" -ne 0 ]]; then
    log_error "$1: must connect but failed (exit=$2; 124 = dropped)"
    exit 1
  fi
  log_success "$1: connected."
}

gw_curl() { # <host> <curl args...>
  local host="$1"; shift
  curl -sS --cacert "${CHECK_DIR}/ca.crt" --max-time 20 --resolve "${host}:443:${GATEWAY_IP}" \
    --resolve "${SSO_HOST}:443:${GATEWAY_IP}" "$@"
}

NET_FAIL_RE='i/o timeout|no such host|context deadline exceeded|connection timed out'
NET_FAIL_WINDOW="${NET_FAIL_WINDOW:-5m}"

# check_log_hits <pod> <hits>: the pod logged a network failure since it started. Fail when Hubble shows a policy
# drop for the pod in the last NET_FAIL_WINDOW or the failure recurs in that window; otherwise it is an old one-off
# (an upstream or API timeout) and only a warning. The agent's local Hubble ring buffer (4095 flows) covers only
# the last minute or two on a busy node, so the drop check sees current drops, not old ones. Drops caused by this
# test's or tests/36's own denial probes run just before can also match; re-run if the drops listed are those.
check_log_hits() {
  local pod="$1" hits="$2" node agent drops recent
  node="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.spec.nodeName}')"
  agent="$(kubectl -n kube-system get pods -l k8s-app=cilium --field-selector "spec.nodeName=${node}" \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
  drops=""
  if [[ -n "${agent}" ]]; then
    drops="$(kubectl -n kube-system exec "${agent}" -c cilium-agent -- hubble observe --pod "${NS}/${pod}" \
      --verdict DROPPED --since "${NET_FAIL_WINDOW}" -o compact 2>/dev/null | tail -5 || true)"
  fi
  recent="$(kubectl -n "${NS}" logs "${pod}" --all-containers --prefix --since="${NET_FAIL_WINDOW}" 2>/dev/null |
    grep -E "${NET_FAIL_RE}" | tail -3 || true)"
  if [[ -n "${drops}" || -n "${recent}" ]]; then
    log_error "${pod} logged network failures (missing allow?):"$'\n'"${hits}"
    if [[ -n "${recent}" ]]; then log_error "still recurring in the last ${NET_FAIL_WINDOW}:"$'\n'"${recent}"; fi
    if [[ -n "${drops}" ]]; then log_error "Hubble policy drops for ${pod} in the last ${NET_FAIL_WINDOW}:"$'\n'"${drops}"; fi
    log_error "triage: kubectl -n kube-system exec ${agent:-<cilium agent on ${node}>} -c cilium-agent -- hubble observe --namespace ${NS} --verdict DROPPED"
    exit 1
  fi
  if [[ -z "${agent}" ]]; then
    log_warn "${pod}: no Cilium agent found on ${node} for a Hubble check"
  fi
  log_warn "${pod} logged network failures earlier, but none in the last ${NET_FAIL_WINDOW} and no Hubble drop for it (one-off upstream/API timeout, not a missing allow):"$'\n'"${hits}"
}

log_info "[TEST 44] argocd default-deny NetworkPolicy enforcement..."

log_info "1. Policies deployed (Beluga set and the untracked upstream set)..."
for np in "${BELUGA_NPS[@]}"; do
  if [[ "$(kubectl -n "${NS}" get networkpolicy "${np}" -o jsonpath='{.metadata.labels.beluga\.internal/policy-set}' 2>/dev/null)" != "argocd-default-deny" ]]; then
    log_error "NetworkPolicy ${NS}/${np} missing or without the break-glass label (${SET_SELECTOR})"
    exit 1
  fi
done
for cnp in "${BELUGA_CNPS[@]}"; do
  if [[ "$(kubectl -n "${NS}" get ciliumnetworkpolicy "${cnp}" -o jsonpath='{.metadata.labels.beluga\.internal/policy-set}' 2>/dev/null)" != "argocd-default-deny" ]]; then
    log_error "CiliumNetworkPolicy ${NS}/${cnp} missing or unlabeled (argocd.ciliumPolicies=false renders no deny either: partial or hand-edited deployment)"
    exit 1
  fi
done
for np in "${UPSTREAM_NPS[@]}"; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then
    log_error "upstream NetworkPolicy ${NS}/${np} is gone (deleted with --all?): restore it from the pinned install.yaml (runbook 'Restoring the upstream policies')"
    exit 1
  fi
done
count="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -l "${SET_SELECTOR}" -o name | wc -l | tr -d ' ')"
if [[ "${count}" -ne $(( ${#BELUGA_NPS[@]} + ${#BELUGA_CNPS[@]} )) ]]; then
  log_error "${count} objects carry ${SET_SELECTOR}; expected $(( ${#BELUGA_NPS[@]} + ${#BELUGA_CNPS[@]} ))"
  exit 1
fi
log_success "${#BELUGA_NPS[@]} NetworkPolicies + ${#BELUGA_CNPS[@]} CiliumNetworkPolicies (labeled) + ${#UPSTREAM_NPS[@]} upstream policies present."

ARGOCD_HOST="$(kubectl -n platform-system get apisixroute argocd -o jsonpath='{.spec.http[0].match.hosts[0]}')"
ROUTE_DOMAIN="${ARGOCD_HOST#argocd.}"
if [[ -z "${ARGOCD_HOST}" || "${ROUTE_DOMAIN}" == "${ARGOCD_HOST}" ]]; then
  log_error "cannot derive baseDomain from ApisixRoute platform-system/argocd (host='${ARGOCD_HOST}')"
  exit 1
fi
if [[ -n "${BASE_DOMAIN:-}" && "${BASE_DOMAIN}" != "${ROUTE_DOMAIN}" ]]; then
  log_error "BASE_DOMAIN=${BASE_DOMAIN} but the cluster's argocd route uses ${ROUTE_DOMAIN}: wrong cluster?"
  exit 1
fi
BASE_DOMAIN="${ROUTE_DOMAIN}"
SSO_HOST="sso.${BASE_DOMAIN}"
ISSUER="https://${SSO_HOST}/realms/beluga"
log_info "baseDomain from the argocd route: ${BASE_DOMAIN}; gateway ${GATEWAY_IP}"
kubectl get secret beluga-internal-ca-secret -n cert-manager -o jsonpath='{.data.ca\.crt}' | base64 -d > "${CHECK_DIR}/ca.crt"
if [[ ! -s "${CHECK_DIR}/ca.crt" ]]; then log_error "internal CA not readable from cert-manager/beluga-internal-ca-secret"; exit 1; fi

log_info "2. Every ArgoCD pod started under the deny (restart order: ${WORKLOADS[*]})..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
NEWEST_START=""
for workload in "${WORKLOADS[@]}"; do
  kubectl -n "${NS}" rollout status "${workload}" --timeout=180s >/dev/null
  component="${workload#*/}"
  for pod in $(kubectl -n "${NS}" get pods -l "app.kubernetes.io/name=${component}" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}'); do
    started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
    # RFC 3339 UTC timestamps of the same form compare lexically.
    if [[ "${started}" < "${DENY_CREATED}" ]]; then
      log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start-up paths predate the deny. Restart in the runbook order, one at a time, waiting for each rollout and re-running this test: $(printf "'kubectl -n ${NS} rollout restart %s' " "${WORKLOADS[@]}")(scripted: KUBECONFIG=<isolated> bash scripts/gitops/restart-predating-deny.sh ${NS})"
      exit 1
    fi
    if [[ "${started}" > "${NEWEST_START}" ]]; then NEWEST_START="${started}"; fi
    # A network failure in a pod's log since it started may be a missing allow (Cilium drops, so it times out), but
    # the same words also come from GitHub or API slowness. Decide with Hubble and recurrence (check_log_hits).
    hits="$(kubectl -n "${NS}" logs "${pod}" --all-containers --prefix 2>/dev/null | grep -E "${NET_FAIL_RE}" | tail -3 || true)"
    if [[ -n "${hits}" ]]; then
      check_log_hits "${pod}" "${hits}"
    else
      log_success "${pod} started ${started} (deny created ${DENY_CREATED}), no network failure in its log."
    fi
  done
done
not_ready="$(kubectl -n "${NS}" get pods -o jsonpath='{range .items[*]}{.metadata.name} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' | awk '$2 != "True" { print $1 }')"
if [[ -n "${not_ready}" ]]; then
  log_error "ArgoCD pods not Ready: ${not_ready//$'\n'/ }"
  exit 1
fi
log_success "every ArgoCD pod is Ready (redis's secret-init read its Secret through the API)."

log_info "3. The repo-server fetches from GitHub..."
REPO_POD="$(kubectl -n "${NS}" get pods -l app.kubernetes.io/name=argocd-repo-server --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"
CTRL_POD="$(kubectl -n "${NS}" get pods -l app.kubernetes.io/name=argocd-application-controller --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"
SERVER_POD="$(kubectl -n "${NS}" get pods -l app.kubernetes.io/name=argocd-server --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"
REPO_URL="$(kubectl -n "${NS}" get application beluga-platform -o jsonpath='{.spec.source.repoURL}')"
if [[ ! "${REPO_URL}" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git$ ]]; then
  log_error "beluga-platform repoURL '${REPO_URL}' is not a github.com HTTPS URL: the FQDN allow does not cover it"
  exit 1
fi
head_sha() {
  kubectl -n "${NS}" exec "${REPO_POD}" -c argocd-repo-server -- timeout 30 git ls-remote "${REPO_URL}" HEAD |
    awk '{print $1}'
}
HEAD_SHA="$(head_sha || true)"
if [[ ! "${HEAD_SHA}" =~ ^[0-9a-f]{40}$ ]]; then
  log_error "git ls-remote ${REPO_URL} from the repo-server failed (github.com egress or DNS proxy?)"
  exit 1
fi
log_success "repo-server git ls-remote ${REPO_URL} HEAD = ${HEAD_SHA}."
out="$(kubectl -n "${NS}" exec "${REPO_POD}" -c argocd-repo-server -- timeout 30 \
  helm pull "https://github.com/beluga-netpol-probe/missing.tgz" --destination /tmp 2>&1 || true)"
out="$(printf '%s' "${out}" | tr '\n' ' ')"
if ! printf '%s' "${out}" | grep -Eq 'failed to fetch .* [1-5][0-9][0-9] '; then
  log_error "Go (helm) fetch from github.com did not get an HTTP status: ${out}"
  exit 1
fi
log_success "Go (helm) fetch from github.com got an HTTP status (Go resolver through the DNS proxy, TCP 443 allowed)."

log_info "4. A refresh reconciles every Application at HEAD (controller -> repo-server -> GitHub, controller -> API)..."
REQUESTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
for app in "${APPS[@]}"; do
  kubectl -n "${NS}" annotate application "${app}" argocd.argoproj.io/refresh=normal --overwrite >/dev/null
done
deadline=$((SECONDS + SYNC_WAIT_SECONDS))
for app in "${APPS[@]}"; do
  while :; do
    # A multi-source Application (Kakao beluga-root, csp/kakao-cloud/gitops/app-of-apps-kakao.yaml: two paths of
    # this repository at HEAD) leaves .status.sync.revision empty and reports one entry per source in revisions[].
    IFS='|' read -r reconciled sync revision revisions sources health conditions <<<"$(kubectl -n "${NS}" get application "${app}" \
      -o jsonpath='{.status.reconciledAt}|{.status.sync.status}|{.status.sync.revision}|{.status.sync.revisions[*]}|{.spec.sources[*].repoURL}|{.status.health.status}|{.status.conditions[*].type}')"
    at_head=0
    if [[ -n "${sources}" ]]; then
      revision="${revisions}"
      if [[ -n "${revisions}" ]]; then
        at_head=1
        for rev in ${revisions}; do
          if [[ "${rev}" != "${HEAD_SHA}" ]]; then at_head=0; fi
        done
      fi
    elif [[ "${revision}" == "${HEAD_SHA}" ]]; then
      at_head=1
    fi
    if [[ ! "${reconciled}" < "${REQUESTED}" && "${sync}" == "Synced" && "${at_head}" -eq 1 &&
      "${health}" == "Healthy" && "${conditions}" != *ComparisonError* ]]; then
      log_success "${app}: reconciled ${reconciled} (refresh requested ${REQUESTED}), Synced/Healthy at ${HEAD_SHA}."
      break
    fi
    if (( SECONDS >= deadline )); then
      log_error "${app}: reconciledAt=${reconciled} sync=${sync} revision=${revision} health=${health} conditions='${conditions}' (want Synced/Healthy at ${HEAD_SHA}, reconciled after ${REQUESTED})"
      kubectl -n "${NS}" get application "${app}" -o jsonpath='{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}' >&2 || true
      exit 1
    fi
    sleep 10
    # A merge during the wait moves HEAD; follow it (auto-sync then needs one more round).
    new_head="$(head_sha || true)"
    if [[ "${new_head}" =~ ^[0-9a-f]{40}$ ]]; then HEAD_SHA="${new_head}"; fi
  done
done

log_info "5. Gateway entry point https://${ARGOCD_HOST}..."
ui="$(gw_curl "${ARGOCD_HOST}" "https://${ARGOCD_HOST}/" || true)"
if ! grep -q '<title>Argo CD</title>' <<<"${ui}"; then
  log_error "https://${ARGOCD_HOST}/ did not serve the Argo CD UI through the gateway"
  exit 1
fi
version="$(gw_curl "${ARGOCD_HOST}" "https://${ARGOCD_HOST}/api/version" || true)"
if ! grep -q '"Version"' <<<"${version}"; then
  log_error "https://${ARGOCD_HOST}/api/version: ${version}"
  exit 1
fi
settings="$(gw_curl "${ARGOCD_HOST}" "https://${ARGOCD_HOST}/api/v1/settings" || true)"
if ! grep -q '"oidcConfig"' <<<"${settings}" || ! grep -q "\"issuer\":\"${ISSUER}\"" <<<"${settings}"; then
  log_error "https://${ARGOCD_HOST}/api/v1/settings has no oidcConfig with issuer ${ISSUER}"
  exit 1
fi
anon="$(gw_curl "${ARGOCD_HOST}" -o /dev/null -w '%{http_code}' "https://${ARGOCD_HOST}/api/v1/applications" || true)"
if [[ "${anon}" != "401" ]]; then
  log_error "anonymous /api/v1/applications returned ${anon}, want 401"
  exit 1
fi
log_success "UI, /api/version, /api/v1/settings (issuer ${ISSUER}) and anonymous 401 through the gateway."

log_info "6. SSO: discovery, the server's own issuer access, a full login..."
disc="$(gw_curl "${SSO_HOST}" "${ISSUER}/.well-known/openid-configuration" || true)"
if ! grep -q "\"issuer\":\"${ISSUER}\"" <<<"${disc}"; then
  log_error "${ISSUER}/.well-known/openid-configuration through the gateway: ${disc:0:200}"
  exit 1
fi
log_success "issuer discovery document through the gateway."
location="$(gw_curl "${ARGOCD_HOST}" -o /dev/null -w '%{http_code} %{redirect_url}' "https://${ARGOCD_HOST}/auth/login" || true)"
if [[ "${location}" != "303 ${ISSUER}/protocol/openid-connect/auth?"* ]]; then
  log_error "/auth/login: '${location%%\?*}' (want 303 to ${ISSUER}/protocol/openid-connect/auth; the server resolves the issuer's discovery itself, through the gateway hairpin)"
  exit 1
fi
log_success "/auth/login redirects to the issuer's authorize endpoint (server-side discovery under the deny)."
if [[ "${SKIP_ARGOCD_SSO_LOGIN:-0}" == "1" ]]; then
  log_warn "SKIP_ARGOCD_SSO_LOGIN=1: the authorization-code login (token exchange, JWKS) is not checked here; run tests/22."
else
  PASS_FILE="${CHECK_DIR}/admin.pass"
  (umask 077 && kubectl get secret -n iam keycloak-user-passwords -o jsonpath='{.data.admin}' | base64 -d > "${PASS_FILE}")
  if [[ ! -s "${PASS_FILE}" ]]; then log_error "admin password not readable from iam/keycloak-user-passwords"; exit 1; fi
  jar="${CHECK_DIR}/argocd.jar"
  form="$(gw_curl "${ARGOCD_HOST}" -c "${jar}" -b "${jar}" -L "https://${ARGOCD_HOST}/auth/login" || true)"
  action="$(printf '%s' "${form}" | grep -o 'action="[^"]*"' | head -n1 | cut -d'"' -f2 | sed 's/&amp;/\&/g')"
  # Post the password only to the Keycloak login action of this realm (as tests/22).
  if [[ "${action}" != "${ISSUER}/login-actions/"* ]]; then
    log_error "Keycloak login form not found behind /auth/login (action='${action%%\?*}')"
    exit 1
  fi
  gw_curl "${ARGOCD_HOST}" -c "${jar}" -b "${jar}" -d "username=beluga-admin" --data-urlencode "password@${PASS_FILE}" \
    -d "credentialId=" -L "${action}" >/dev/null 2>&1 || true
  if ! grep -q "argocd.token" "${jar}"; then
    log_error "no argocd.token cookie after /auth/callback: the server's token exchange with ${ISSUER} failed (server -> gateway 443?)"
    exit 1
  fi
  userinfo="$(gw_curl "${ARGOCD_HOST}" -b "${jar}" "https://${ARGOCD_HOST}/api/v1/session/userinfo" || true)"
  apps_code="$(gw_curl "${ARGOCD_HOST}" -b "${jar}" -o /dev/null -w '%{http_code}' "https://${ARGOCD_HOST}/api/v1/applications" || true)"
  if ! grep -q '"loggedIn":true' <<<"${userinfo}" || [[ "${apps_code}" != "200" ]]; then
    log_error "after login: userinfo loggedIn=$(grep -c '"loggedIn":true' <<<"${userinfo}"), /api/v1/applications ${apps_code}"
    exit 1
  fi
  log_success "authorization-code login: argocd.token issued, userinfo loggedIn, /api/v1/applications 200."
fi

log_info "7. Egress from the real pods (bash /dev/tcp; 124 = dropped)..."
expect_connected "server -> redis 6379" "$(tcp_exit "${SERVER_POD}" argocd-server "${REDIS}" 6379)"
expect_connected "server -> repo-server 8081" "$(tcp_exit "${SERVER_POD}" argocd-server "${REPO}" 8081)"
expect_connected "server -> ${SSO_HOST}:443 (gateway hairpin)" "$(tcp_exit "${SERVER_POD}" argocd-server "${SSO_HOST}" 443)"
expect_connected "server -> API ${API_HOST}:443" "$(tcp_exit "${SERVER_POD}" argocd-server "${API_HOST}" 443)"
expect_blocked "server -> github.com:443" "$(tcp_exit "${SERVER_POD}" argocd-server github.com 443)" 124
expect_blocked "server -> 1.1.1.1:443" "$(tcp_exit "${SERVER_POD}" argocd-server 1.1.1.1 443)" 124
expect_blocked "server -> ${KC_HOST}:8080" "$(tcp_exit "${SERVER_POD}" argocd-server "${KC_HOST}" 8080)" 124
expect_blocked "server -> dex 5556 (dex not configured)" "$(tcp_exit "${SERVER_POD}" argocd-server "${DEX}" 5556)" 124
expect_connected "repo-server -> github.com:443" "$(tcp_exit "${REPO_POD}" argocd-repo-server github.com 443)"
expect_connected "repo-server -> redis 6379" "$(tcp_exit "${REPO_POD}" argocd-repo-server "${REDIS}" 6379)"
expect_blocked "repo-server -> API ${API_HOST}:443" "$(tcp_exit "${REPO_POD}" argocd-repo-server "${API_HOST}" 443)" 124
expect_blocked "repo-server -> quay.io:443 (only github.com)" "$(tcp_exit "${REPO_POD}" argocd-repo-server quay.io 443)" 124
expect_blocked "repo-server -> 1.1.1.1:443" "$(tcp_exit "${REPO_POD}" argocd-repo-server 1.1.1.1 443)" 124
expect_blocked "repo-server -> ${SSO_HOST}:443" "$(tcp_exit "${REPO_POD}" argocd-repo-server "${SSO_HOST}" 443)" 124
expect_connected "controller -> API ${API_HOST}:443" "$(tcp_exit "${CTRL_POD}" argocd-application-controller "${API_HOST}" 443)"
expect_connected "controller -> repo-server 8081" "$(tcp_exit "${CTRL_POD}" argocd-application-controller "${REPO}" 8081)"
expect_connected "controller -> redis 6379" "$(tcp_exit "${CTRL_POD}" argocd-application-controller "${REDIS}" 6379)"
expect_blocked "controller -> github.com:443" "$(tcp_exit "${CTRL_POD}" argocd-application-controller github.com 443)" 124
expect_blocked "controller -> 1.1.1.1:443" "$(tcp_exit "${CTRL_POD}" argocd-application-controller 1.1.1.1 443)" 124

log_info "8. Ingress from an unlisted namespace, egress of an unlabeled argocd pod..."
pod_ip() { kubectl -n "${NS}" get pods -l "app.kubernetes.io/name=$1" --field-selector=status.phase=Running -o jsonpath='{.items[0].status.podIP}'; }
REDIS_IP="$(pod_ip argocd-redis)"
REPO_IP="$(pod_ip argocd-repo-server)"
DEX_IP="$(pod_ip argocd-dex-server)"
probe default argocd-netpol-default
probe "${NS}" argocd-netpol-plain
# The ingress proof is the `default` pod only (no policy there limits its egress). The unlabeled argocd pod cannot
# test ingress: its own egress is DNS only, so it would time out on any target whatever the target's ingress allows.
for target in "${REDIS_IP}:6379" "${REPO_IP}:8081" "${DEX_IP}:5556" "${DEX_IP}:5557"; do
  expect_blocked "default/argocd-netpol-default -> ${target} (ingress)" "$(curl_exit default argocd-netpol-default "http://${target}/")"
done
# DNS-only egress: each name below must resolve (curl exit 28 = timeout after the lookup, not 6 = unresolved) and
# its connection be dropped. Step 7 showed the allowed argocd pods reach the API, github.com and the gateway, so
# the drop here is this pod's own egress deny.
expect_blocked "unlabeled argocd pod -> ${API_HOST}:443" "$(curl_exit "${NS}" argocd-netpol-plain "https://${API_HOST}/")"
expect_blocked "unlabeled argocd pod -> github.com:443" "$(curl_exit "${NS}" argocd-netpol-plain https://github.com/)"
expect_blocked "unlabeled argocd pod -> 1.1.1.1:443" "$(curl_exit "${NS}" argocd-netpol-plain https://1.1.1.1/)"
expect_blocked "unlabeled argocd pod -> ${SSO_HOST}:443" "$(curl_exit "${NS}" argocd-netpol-plain "https://${SSO_HOST}/")"
log_info "residual (upstream policies, not asserted): argocd-server 8080 accepts any source; the metrics ports, appset 7000/8080 and dex 5558 accept any namespace."

log_info "9. VictoriaMetrics argocd scrape..."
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
jobs = ["argocd-application-controller", "argocd-server", "argocd-repo-server", "argocd-notifications-controller"]


def query(expr):
    with urllib.request.urlopen(base + "/api/v1/query?" + urllib.parse.urlencode({"query": expr}), timeout=20) as r:
        body = json.load(r)
    return body["data"]["result"] if body.get("status") == "success" else []


for job in jobs:
    up = query(f'up{{job="{job}"}}')
    ts = query(f'timestamp(up{{job="{job}"}})')
    if len(up) != 1 or float(up[0]["value"][1]) != 1:
        sys.exit(f"FAIL: {job} scrape not up: {json.dumps(up)}")
    if float(ts[0]["value"][1]) < start:
        sys.exit(f"FAIL: {job} scrape sample predates the newest pod start")
print("PASS: the four argocd scrape jobs are up after the pods started")
PY
  if [[ "${rc}" -eq 0 ]]; then break; fi
  if (( SECONDS >= deadline )); then log_error "VictoriaMetrics -> argocd metrics scrape check failed"; exit 1; fi
  sleep 15
done
log_success "VictoriaMetrics scrapes argocd 8082/8083/8084/9001 under the deny."

log_success "[TEST 44] argocd default-deny is enforced; sync, GitHub fetch, gateway, SSO and metrics still work."

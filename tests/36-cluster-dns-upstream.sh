#!/usr/bin/env bash
# LIVE, read-only (one `kubectl exec` that downloads nothing). Cluster DNS upstream (D-POD-DNS-3).
#
# Regression check for the 2026-12-01/02 outage: CoreDNS forwarded to the VMware NAT DNS, which
# answers EDNS queries with a bogus OPT record, so Go programs (ArgoCD repo-server) failed every
# external lookup with "no such host" while glibc tools worked.
#
# 1. A Go-resolver lookup through CoreDNS works: in argocd-repo-server, `helm pull` of a missing
#    chart on each DNS_PROBE_HOSTS host must fail with an HTTP error, never a DNS error
#    ("no such host", "server misbehaving", "lookup ... on ...:53"). Go sends EDNS, so this is the
#    path that broke; a glibc `nslookup` would pass while ArgoCD fails.
# 2. When the Beluga pod resolv.conf is expected (D-POD-DNS-1; default: the API server is MASTER_IP
#    from configs/cluster.env, i.e. the Vagrant reference cluster; override EXPECT_POD_DNS_DROPIN=1/0):
#    every node's kubelet resolvConf is /etc/beluga/k3s-resolv.conf, and the CoreDNS Corefile still
#    has k3s's `forward . /etc/resolv.conf` (a hand edit is reverted by the next k3s server start, so
#    it must not be what keeps DNS working). Otherwise both are reported only.
# The node-level checks (EDNS `dig` through CoreDNS from every node, CoreDNS pod resolv.conf) need
# node access and are in `scripts/cluster/apply-pod-dns.sh --verify`.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

RESOLV="/etc/beluga/k3s-resolv.conf"
# github.com only: under the argocd default-deny (D-NP-ARGO-1) the repo-server reaches no other internet host, so a
# helm pull elsewhere would hang on TCP after a successful lookup. Other hosts via DNS_PROBE_HOSTS on a cluster
# without that policy.
PROBE_HOSTS="${DNS_PROBE_HOSTS:-github.com}"
fail=0

log_info "[TEST 36] Cluster DNS upstream: Go (EDNS) lookups through CoreDNS (D-POD-DNS-3)"

# 1. Go-resolver probe from ArgoCD repo-server.
REPO_POD="$(kubectl -n argocd get pods -l app.kubernetes.io/name=argocd-repo-server \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [[ -z "${REPO_POD}" ]]; then
  log_error "no Running argocd-repo-server pod in namespace argocd"
  exit 1
fi
# shellcheck disable=SC2016  # expanded by the pod's shell
if kubectl -n argocd exec "${REPO_POD}" -c argocd-repo-server -- sh -c 'test -n "${HTTPS_PROXY:-}${https_proxy:-}"' 2>/dev/null; then
  log_warn "repo-server has an HTTPS proxy: helm resolves through the proxy, so step 1 proves less here"
fi
for host in ${PROBE_HOSTS}; do
  [[ "${host}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { log_error "invalid probe host '${host}'"; exit 1; }
  out="$(kubectl -n argocd exec "${REPO_POD}" -c argocd-repo-server -- \
    helm pull "https://${host}/beluga-dns-probe/missing.tgz" --destination /tmp 2>&1 || true)"
  out="$(printf '%s' "${out}" | tr '\n' ' ')"
  # Go prefixes every resolver error with "lookup <name>[ on <server>:53]: " (no such host, server
  # misbehaving, read udp ... i/o timeout). A TCP "dial tcp <ip>:443: i/o timeout" is not DNS and
  # falls through to the "unexpected" branch below (still a failure, reported as such).
  if printf '%s' "${out}" | grep -Eq "lookup ${host//./\\.}( on [^ ]+:53)?: "; then
    log_error "Go DNS lookup of ${host} through CoreDNS failed: ${out}"
    fail=1
  elif printf '%s' "${out}" | grep -Eq 'failed to fetch .* [1-5][0-9][0-9] '; then
    log_success "Go lookup of ${host} resolved (helm got an HTTP status: $(printf '%s' "${out}" | grep -Eo ' : [1-5][0-9]{2}( [A-Z][a-z]+)*' | head -1 | sed 's/^ : //'))"
  else
    log_error "unexpected helm output for ${host} (not an HTTP status): ${out}"
    fail=1
  fi
done

# 2. Kubelet resolv.conf and k3s-managed Corefile.
SERVER_HOST="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' | sed -E 's#^https?://##; s#:[0-9]+$##')"
MASTER_IP_REF="$(awk -F'"' '/^MASTER_IP=/{print $2; exit}' "${SCRIPT_DIR}/../configs/cluster.env")"
EXPECT="${EXPECT_POD_DNS_DROPIN:-auto}"
if [[ "${EXPECT}" == "auto" ]]; then
  EXPECT=0
  [[ -n "${MASTER_IP_REF}" && "${SERVER_HOST}" == "${MASTER_IP_REF}" ]] && EXPECT=1
fi
log_info "Beluga pod resolv.conf expected: ${EXPECT} (API server ${SERVER_HOST}; EXPECT_POD_DNS_DROPIN overrides)"

for node in $(kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}'); do
  resolv="$(kubectl get --raw "/api/v1/nodes/${node}/proxy/configz" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["kubeletconfig"].get("resolvConf", ""))')"
  if [[ "${resolv}" == "${RESOLV}" ]]; then
    log_success "${node}: kubelet resolvConf ${resolv}"
  elif [[ "${EXPECT}" == "1" ]]; then
    log_error "${node}: kubelet resolvConf ${resolv}, want ${RESOLV} (scripts/cluster/apply-pod-dns.sh)"
    fail=1
  else
    log_info "${node}: kubelet resolvConf ${resolv} (not checked on this cluster)"
  fi
done

FORWARD="$(kubectl -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}' | { grep -E '^[[:space:]]*forward ' || true; } | head -1 | xargs)"
if [[ "${FORWARD}" == "forward . /etc/resolv.conf" ]]; then
  log_success "CoreDNS Corefile is k3s-managed: ${FORWARD}"
elif [[ "${EXPECT}" == "1" ]]; then
  log_error "CoreDNS Corefile forward line was edited ('${FORWARD}'); the next k3s server start reverts it. Use the kubelet resolv.conf (D-POD-DNS-1) instead"
  fail=1
else
  log_info "CoreDNS Corefile forward line: ${FORWARD} (not checked on this cluster)"
fi

if (( fail )); then
  log_error "[TEST 36] FAILED"
  exit 1
fi
log_success "[TEST 36] Cluster DNS upstream verified"

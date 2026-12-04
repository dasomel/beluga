#!/usr/bin/env bash
# LIVE, read-only (one `kubectl exec` per probe host that downloads nothing; it creates and removes an empty git
# repository under the pod's /tmp). Cluster DNS upstream (D-POD-DNS-3).
#
# Regression check for the 2026-12-01/02 outage: CoreDNS forwarded to the VMware NAT DNS, which
# answers EDNS queries with a bogus OPT record, so Go programs (ArgoCD repo-server) failed every
# external lookup with "no such host" while glibc tools worked.
#
# 1. A Go-resolver lookup through CoreDNS works for each DNS_PROBE_HOSTS host (default github.com ghcr.io quay.io).
#    The probe runs in argocd-server, not the repo-server: under the argocd default-deny (D-NP-ARGO-1) only the
#    repo-server's DNS goes through the Cilium L7 DNS proxy, which parses and re-packs every answer and so could
#    hide a bogus OPT record from the pod. argocd-server (same image) has plain allow-cluster-dns, so its queries
#    and CoreDNS's answers pass unmodified; the test fails if a CiliumNetworkPolicy with a DNS rule ever selects it.
#    The Go program is git-lfs (`git lfs locks` against https://<host>/, GODEBUG=netdns=go+1 forces and reports the
#    Go resolver, which sends EDNS; a glibc `nslookup` would pass while ArgoCD fails) with a 4 s lfs.dialtimeout.
#    The server has no internet egress under the deny, so a successful lookup ends in "dial tcp <ip>:443: i/o
#    timeout" (or "connection refused", or an HTTP answer where egress is open): all count as resolution success.
#    A Go resolver error ("lookup <host>[ on <server>:53]: no such host | server misbehaving | read udp ... i/o
#    timeout") is the failure. (`helm pull` is not used: helm 4 sets no dial timeout, so a dropped dial ends only
#    at its 120 s client timeout, with no address in the error to show that the lookup succeeded.)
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
PROBE_HOSTS="${DNS_PROBE_HOSTS:-github.com ghcr.io quay.io}"
fail=0

log_info "[TEST 36] Cluster DNS upstream: Go (EDNS) lookups through CoreDNS (D-POD-DNS-3)"

# 1. Go-resolver probe from argocd-server, whose DNS does not pass the Cilium DNS proxy.
PROBE_POD="$(kubectl -n argocd get pods -l app.kubernetes.io/name=argocd-server \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [[ -z "${PROBE_POD}" ]]; then
  log_error "no Running argocd-server pod in namespace argocd"
  exit 1
fi
# The premise: no CiliumNetworkPolicy with an L7 DNS rule selects argocd-server (an empty endpointSelector selects
# every pod). The CRD may be absent (no Cilium): then nothing is proxied.
proxied="$(kubectl -n argocd get ciliumnetworkpolicies -o json 2>/dev/null | python3 -c '
import json, sys
try:
    items = json.load(sys.stdin)["items"]
except ValueError:
    items = []
for cnp in items:
    sel = cnp["spec"].get("endpointSelector", {})
    labels = sel.get("matchLabels", {})
    if sel.get("matchExpressions") or labels.get("k8s:app.kubernetes.io/name", labels.get("app.kubernetes.io/name", "argocd-server")) == "argocd-server":
        if any("dns" in (p.get("rules") or {}) for r in cnp["spec"].get("egress", []) for p in r.get("toPorts", [])):
            print(cnp["metadata"]["name"])
' || true)"
if [[ -n "${proxied}" ]]; then
  log_error "CiliumNetworkPolicy ${proxied//$'\n'/ } puts ${PROBE_POD}'s DNS through the Cilium DNS proxy: step 1 no longer sees CoreDNS's raw answers; move the probe to an unproxied pod"
  fail=1
else
  log_info "probe pod ${PROBE_POD}: no CiliumNetworkPolicy DNS rule selects it (plain allow-cluster-dns, no DNS proxy)"
fi
# shellcheck disable=SC2016  # expanded by the pod's shell; $1 is the host
if kubectl -n argocd exec "${PROBE_POD}" -c argocd-server -- sh -c 'test -n "${HTTPS_PROXY:-}${https_proxy:-}"' 2>/dev/null; then
  log_warn "argocd-server has an HTTPS proxy: git-lfs resolves through the proxy, so step 1 proves less here"
fi
# shellcheck disable=SC2016  # expanded by the pod's shell; $1 is the host
LFS_PROBE='d="$(mktemp -d)" && cd "${d}" && git init -q && GODEBUG=netdns=go+1 git -c "lfs.url=https://$1/beluga-dns-probe/missing" -c lfs.dialtimeout=4 lfs locks 2>&1; cd / && rm -rf "${d}"'
for host in ${PROBE_HOSTS}; do
  [[ "${host}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { log_error "invalid probe host '${host}'"; exit 1; }
  out="$(kubectl -n argocd exec "${PROBE_POD}" -c argocd-server -- timeout 60 sh -c "${LFS_PROBE}" probe "${host}" 2>&1 || true)"
  out="$(printf '%s' "${out}" | tr '\n' ' ')"
  if ! printf '%s' "${out}" | grep -q 'using the Go DNS resolver'; then
    log_error "git-lfs in ${PROBE_POD} did not report the Go resolver (GODEBUG=netdns=go+1): ${out}"
    fail=1
  # Go prefixes every resolver error with "lookup <name>[ on <server>:53]: " (no such host, server
  # misbehaving, read udp ... i/o timeout).
  elif printf '%s' "${out}" | grep -Eq "lookup ${host//./\\.}\\.?( on [^ ]+:53)?: "; then
    log_error "Go DNS lookup of ${host} through CoreDNS failed: ${out}"
    fail=1
  # Resolved: the dial got an address (dropped by the deny or refused), or an HTTP answer came back.
  elif printf '%s' "${out}" | grep -Eq 'dial tcp [^ ]+:443: (i/o timeout|connect: connection refused)'; then
    log_success "Go lookup of ${host} resolved: $(printf '%s' "${out}" | grep -Eo 'dial tcp [^ ]+:443: (i/o timeout|connect: connection refused)' | head -1)"
  elif printf '%s' "${out}" | grep -q 'Error while retrieving locks: '; then
    log_success "Go lookup of ${host} resolved (HTTP answer): ${out}"
  else
    log_error "unexpected git-lfs output for ${host} (neither a resolved dial nor an HTTP answer): ${out}"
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

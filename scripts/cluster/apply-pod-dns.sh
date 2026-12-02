#!/usr/bin/env bash
# D-POD-DNS-1/2 live procedure for an existing cluster: give every node's kubelet the Beluga-managed
# resolv.conf (scripts/cluster/k3s-pod-dns.sh), recreate CoreDNS so its pod uses it, and leave the
# CoreDNS ConfigMap to k3s (this also removes a hand-edited Corefile such as the 2026-12-02 hotfix).
#
# Modes:
#   (none)    plan: current kubelet resolv.conf per node and an EDNS preflight of every upstream
#             from every node (read-only)
#   --apply   change the nodes one at a time, workers first, then the control plane
#   --verify  read-only checks of the end state (also run at the end of --apply)
# Safety:
#  - refuses to run without an explicit KUBECONFIG (shared machine, see AGENTS.md);
#  - the upstream list is resolved by the same helper and configs/cluster.env value the bootstrap
#    uses; "auto" means Vagrant only, so on another provider it does nothing unless
#    K3S_POD_UPSTREAM_DNS names a list;
#  - preflight: from every node, `dig +edns=0` for DNS_PROBE_NAME against every upstream must return an
#    A record and no OPT record in the answer section (the VMware NAT DNS fails this). Any failure
#    stops the run before anything is changed;
#  - after each k3s restart it polls the kubelet's configz until resolvConf is the Beluga file.
# Order and disruption: k3s units use KillMode=process, so restarts leave containers running; while
# master-1 restarts the API is unavailable for about 30-60 s. The master restart re-applies k3s's
# CoreDNS manifest (k3s does that at every server start), which returns the Corefile to
# `forward . /etc/resolv.conf`; CoreDNS is therefore recreated once after the workers (so the pod
# that reads that line no longer has the NAT DNS) and once at the end (so its resolv.conf is the
# Beluga file whichever node it lands on). Each CoreDNS rollout (one replica) can drop cluster DNS
# for a few seconds.
#
# Usage: KUBECONFIG=<isolated> scripts/cluster/apply-pod-dns.sh [--apply|--verify]
# Env: NODE_EXEC (default "vagrant ssh"), REMOTE_ROOT (default /vagrant; /opt/beluga on Kakao),
#      WAIT_SECONDS (default 300), DNS_PROBE_NAME (default github.com).
# Rollback per node: `sudo bash <REMOTE_ROOT>/scripts/cluster/k3s-pod-dns.sh --remove`, restart
# k3s-agent (workers) or k3s (master), then `kubectl -n kube-system rollout restart deployment coredns`.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HELPER="${ROOT}/scripts/cluster/k3s-pod-dns.sh"
MODE="plan"
case "${1:-}" in
  "") ;;
  --apply) MODE="apply" ;;
  --verify) MODE="verify" ;;
  *) echo "usage: $0 [--apply|--verify]" >&2; exit 2 ;;
esac
NODE_EXEC="${NODE_EXEC:-vagrant ssh}"
REMOTE_ROOT="${REMOTE_ROOT:-/vagrant}"
WAIT_SECONDS="${WAIT_SECONDS:-300}"
PROBE_NAME="${DNS_PROBE_NAME:-github.com}"
RESOLV="/etc/beluga/k3s-resolv.conf"
COREDNS_MANIFEST="/var/lib/rancher/k3s/server/manifests/coredns.yaml"

if [[ -z "${KUBECONFIG:-}" ]]; then
  echo "KUBECONFIG is not set; use the isolated kubeconfig (AGENTS.md: /tmp/beluga-kubeconfig.yaml)" >&2
  exit 2
fi
[[ "${PROBE_NAME}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { echo "invalid DNS_PROBE_NAME" >&2; exit 2; }
echo "context: $(kubectl config current-context)  server: $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"

# Same value the bootstrap uses (configs/cluster.env; empty means auto).
# shellcheck source=/dev/null
source "${ROOT}/configs/cluster.env"
if [[ "${REMOTE_ROOT}" == "/vagrant" ]]; then
  NODE_SRC="/vagrant"; MARKER="${ROOT}/Vagrantfile"
else
  NODE_SRC="${REMOTE_ROOT}"; MARKER="/nonexistent"
fi
UPSTREAMS="$(BELUGA_SRC="${NODE_SRC}" BELUGA_VAGRANT_MARKER="${MARKER}" MASTER_IP="${MASTER_IP:-}" \
  K3S_POD_UPSTREAM_DNS="${K3S_POD_UPSTREAM_DNS:-auto}" bash "${HELPER}" --upstreams)"
echo "pod upstream DNS for this provider: ${UPSTREAMS}"
if [[ "${UPSTREAMS}" == "off" ]]; then
  echo "nothing to do: K3S_POD_UPSTREAM_DNS resolves to off here (auto is Vagrant only); k3s keeps its own detection"
  exit 0
fi

WORKERS=$(kubectl get nodes -l '!node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}')
MASTERS=$(kubectl get nodes -l 'node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}')
DNS_IP=$(kubectl -n kube-system get svc kube-dns -o jsonpath='{.spec.clusterIP}')

remote() {
  local node="$1"; shift
  # shellcheck disable=SC2086  # NODE_EXEC is a command plus arguments
  ${NODE_EXEC} "${node}" -c "$*" </dev/null | tr -d '\r'
}

# Prints "OK <ip>" or "BAD <ip> <answer>" per target. An answer passes only with an A record and no
# OPT pseudo-record in the answer section (the VMware NAT DNS returns ". 5 CLASS1232 OPT ...").
edns_probe() {
  local node="$1"; shift
  remote "${node}" "command -v dig >/dev/null || { echo 'BAD dig-missing (install dnsutils)'; exit 0; };
for ip in $*; do
  a=\$(dig +time=3 +tries=2 +edns=0 +noall +answer ${PROBE_NAME} A @\$ip 2>&1)
  if printf '%s\n' \"\$a\" | grep -q OPT || ! printf '%s\n' \"\$a\" | grep -qE '[[:space:]]IN[[:space:]]+A[[:space:]]'; then
    echo \"BAD \$ip \$(printf '%s' \"\$a\" | tr '\n' ' ')\"
  else
    echo \"OK \$ip\"
  fi
done"
}

# probe_result OUTPUT IP: succeeds only when OUTPUT (from edns_probe) has exactly one result line for
# IP and that line is OK. Prints the line, or why there is none: no line means the node was not
# reached (NODE_EXEC failed) or dig did not run, which must fail rather than pass vacuously.
probe_result() {
  local out="$1" ip="$2" lines count
  lines="$(printf '%s\n' "${out}" | awk -v ip="${ip}" '($1 == "OK" || $1 == "BAD") && $2 == ip')"
  count="$(printf '%s' "${lines}" | grep -c . || true)"
  if [[ "${count}" != "1" ]]; then
    if printf '%s\n' "${out}" | grep -q '^BAD dig-missing'; then
      echo "BAD ${ip} dig missing on the node (install dnsutils)"
    else
      echo "BAD ${ip} expected one result line, got ${count} (node unreachable via NODE_EXEC?)"
    fi
    return 1
  fi
  echo "${lines}"
  [[ "${lines}" == OK* ]]
}

kubelet_resolv() {
  kubectl get --raw "/api/v1/nodes/$1/proxy/configz" 2>/dev/null |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["kubeletconfig"].get("resolvConf", ""))' 2>/dev/null || true
}

corefile_k3s_managed() {
  kubectl -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}' |
    grep -Eq '^[[:space:]]*forward \. /etc/resolv\.conf[[:space:]]*$'
}

restart_coredns() {
  echo "== recreating CoreDNS ($1)"
  kubectl -n kube-system rollout restart deployment coredns
  kubectl -n kube-system rollout status deployment coredns --timeout=180s
}

verify() {
  local rc=0 node servers line out seen dns_nodes result
  for node in ${WORKERS} ${MASTERS}; do
    servers="$(kubelet_resolv "${node}")"
    if [[ "${servers}" == "${RESOLV}" ]]; then echo "ok   ${node}: kubelet resolvConf ${servers}"
    else echo "FAIL ${node}: kubelet resolvConf '${servers}', want ${RESOLV}"; rc=1; fi
  done
  if corefile_k3s_managed; then echo "ok   CoreDNS Corefile is k3s-managed (forward . /etc/resolv.conf)"
  else echo "FAIL CoreDNS Corefile forward line is not k3s's (hand edit left; a k3s restart would revert it)"; rc=1; fi
  dns_nodes="$(kubectl -n kube-system get pods -l k8s-app=kube-dns -o jsonpath='{range .items[*]}{.spec.nodeName}{" "}{end}' | tr ' ' '\n' | sort -u | xargs)"
  if [[ -z "${dns_nodes}" ]]; then echo "FAIL no CoreDNS pod (k8s-app=kube-dns) found"; rc=1; fi
  for node in ${dns_nodes}; do
    # Capture first: an unreachable node yields no lines, which must fail rather than pass vacuously.
    out="$(remote "${node}" "for id in \$(sudo k3s crictl pods --name coredns --state ready -q); do sudo awk '/^nameserver/ {printf \"%s \", \$2}' /var/lib/rancher/k3s/agent/containerd/io.containerd.grpc.v1.cri/sandboxes/\$id/resolv.conf; echo; done")" || out=""
    seen=0
    while IFS= read -r line; do
      line="$(echo "${line}" | xargs)"
      [[ -n "${line}" ]] || continue
      seen=1
      if [[ "${line}" == "${UPSTREAMS}" ]]; then echo "ok   CoreDNS pod on ${node}: resolv.conf nameservers ${line}"
      else echo "FAIL CoreDNS pod on ${node}: resolv.conf nameservers '${line}', want '${UPSTREAMS}'"; rc=1; fi
    done <<< "${out}"
    if (( seen == 0 )); then
      echo "FAIL CoreDNS pod on ${node}: no sandbox resolv.conf read (node unreachable via NODE_EXEC, or no ready CoreDNS sandbox)"
      rc=1
    fi
  done
  for node in ${WORKERS} ${MASTERS}; do
    out="$(edns_probe "${node}" "${DNS_IP}")" || out=""
    if result="$(probe_result "${out}" "${DNS_IP}")"; then
      echo "ok   ${node}: EDNS lookup of ${PROBE_NAME} through CoreDNS ${DNS_IP}"
    else
      echo "FAIL ${node}: EDNS lookup through CoreDNS: ${result}"; rc=1
    fi
  done
  if ! bash "${ROOT}/tests/36-cluster-dns-upstream.sh"; then rc=1; fi
  return "${rc}"
}

if [[ "${MODE}" == "verify" ]]; then
  verify
  exit $?
fi

PLAN=""
bad=0
for node in ${WORKERS} ${MASTERS}; do
  role="worker"
  case " ${MASTERS} " in *" ${node} "*) role="master" ;; esac
  PLAN+="${node} ${role}"$'\n'
  echo "${node} (${role}): kubelet resolvConf now '$(kubelet_resolv "${node}")' -> ${RESOLV}"
  # Capture first: an unreachable node yields no lines, which must fail rather than pass vacuously.
  out="$(edns_probe "${node}" "${UPSTREAMS}")" || out=""
  for ip in ${UPSTREAMS}; do
    result="$(probe_result "${out}" "${ip}")" || bad=1
    echo "  preflight ${result}"
  done
done
if (( bad )); then
  echo "refusing: an upstream failed the EDNS preflight from at least one node (fix K3S_POD_UPSTREAM_DNS)" >&2
  exit 4
fi
if [[ "${MODE}" == "plan" ]]; then
  echo "plan only; rerun with --apply to change the nodes (workers first, then the control plane)"
  exit 0
fi

apply_node() {
  local node="$1" role="$2" service="k3s-agent" deadline
  [[ "${role}" == "master" ]] && service="k3s"
  echo "== ${node}: writing ${RESOLV} and the k3s drop-in, restarting ${service}"
  remote "${node}" "sudo env BELUGA_SRC=${NODE_SRC} K3S_POD_UPSTREAM_DNS='${UPSTREAMS}' bash ${REMOTE_ROOT}/scripts/cluster/k3s-pod-dns.sh && sudo systemctl restart ${service}"
  deadline=$(( SECONDS + WAIT_SECONDS ))
  until [[ "$(kubelet_resolv "${node}")" == "${RESOLV}" ]]; do
    if (( SECONDS > deadline )); then
      echo "${node}: kubelet resolvConf did not change within ${WAIT_SECONDS}s; stopping (rollback: k3s-pod-dns.sh --remove and restart ${service})" >&2
      exit 5
    fi
    sleep 5
  done
  kubectl wait --for=condition=Ready "node/${node}" --timeout=120s >/dev/null
  echo "${node}: kubelet resolvConf ${RESOLV}"
}

while read -r node role; do
  [[ -n "${node}" && "${role}" == "worker" ]] && apply_node "${node}" worker
done <<< "${PLAN}"
restart_coredns "off the NAT DNS before the control-plane restart re-applies the k3s Corefile"
while read -r node role; do
  [[ -n "${node}" && "${role}" == "master" ]] && apply_node "${node}" master
done <<< "${PLAN}"

# k3s re-applies its CoreDNS manifest when the server starts. If the Corefile still carries a hand
# edit (e.g. no server restart happened), make the deploy controller re-apply it: clear the Addon's
# checksum and touch the manifest (it compares checksums only for files whose mtime changed).
if ! corefile_k3s_managed; then
  first_master="${MASTERS%% *}"
  echo "== Corefile still hand-edited; asking k3s to re-apply ${COREDNS_MANIFEST}"
  kubectl -n kube-system patch addon coredns --type=merge -p '{"spec":{"checksum":""}}'
  remote "${first_master}" "sudo touch ${COREDNS_MANIFEST}"
  deadline=$(( SECONDS + WAIT_SECONDS ))
  until corefile_k3s_managed; do
    if (( SECONDS > deadline )); then
      echo "Corefile was not re-applied within ${WAIT_SECONDS}s (fallback: sudo systemctl restart k3s on ${first_master})" >&2
      exit 6
    fi
    sleep 5
  done
fi
echo "CoreDNS Corefile is k3s-managed again"
restart_coredns "so its resolv.conf is ${RESOLV}"
verify
echo "done"

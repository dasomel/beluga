#!/usr/bin/env bash
# D-DNS-HA-1 / D-CP-SOFT-1: apply the CoreDNS replica floor and control-plane soft taint.
# Host-side for Vagrant/Colima k3s. Kakao is identified from the selected kubeconfig context.
# Usage: KUBECONFIG=<isolated> scripts/cluster/apply-coredns-ha.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
if [[ -z "${KUBECONFIG:-}" ]]; then
  echo "KUBECONFIG is not set; provide the isolated kubeconfig" >&2
  exit 2
fi

# shellcheck source=/dev/null
source "${ROOT}/configs/cluster.env"
COREDNS_REPLICAS="${COREDNS_REPLICAS:-2}"
CONTROL_PLANE_PREFER_NO_SCHEDULE="${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}"
[[ "${COREDNS_REPLICAS}" =~ ^[1-9][0-9]*$ ]] || { echo "COREDNS_REPLICAS must be an integer >= 1" >&2; exit 2; }
case "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" in true|false) ;; *) echo "CONTROL_PLANE_PREFER_NO_SCHEDULE must be true or false" >&2; exit 2 ;; esac

# Follow tests/36's kubeconfig-side provider check: inspect the selected context/server, never the
# host checkout path (Colima commonly runs from /opt/beluga too).
context="$(kubectl config current-context)"
server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
provider_identity="$(printf '%s %s' "${context}" "${server}" | tr '[:upper:]' '[:lower:]')"
server_host="$(printf '%s' "${server}" | sed -E 's#^https?://##; s#:[0-9]+$##')"
if [[ "${provider_identity}" == *kakao* || ( -n "${server_host}" && "${server_host}" != "${MASTER_IP}" && "${server_host}" != "localhost" && "${server_host}" != "127.0.0.1" && "${server_host}" != "::1" ) ]]; then
  echo "skip: Kakao provider (selected kubeconfig context/server)"
  exit 0
fi
echo "context: ${context}  server: ${server}"

# The k3s CoreDNS template spreads replicas by hostname with whenUnsatisfiable=DoNotSchedule, so a
# replica beyond the number of Ready schedulable nodes would stay Pending (single-node Colima).
ready_nodes="$(kubectl get nodes -o jsonpath='{range .items[*]}{.spec.unschedulable}|{range .status.conditions[?(@.type=="Ready")]}{.status}{end}{"\n"}{end}' | awk -F'|' '$1 != "true" && $2 == "True"' | wc -l | tr -d ' ')"
[[ "${ready_nodes}" =~ ^[1-9][0-9]*$ ]] || { echo "no Ready schedulable nodes" >&2; exit 1; }
target="${COREDNS_REPLICAS}"
if (( target > ready_nodes )); then target="${ready_nodes}"; fi
echo "scaling kube-system/coredns to ${target} replicas (COREDNS_REPLICAS=${COREDNS_REPLICAS}, Ready schedulable nodes=${ready_nodes})"
# Measured for k3s v1.36.6+k3s1: its applied addon manifest omits spec.replicas, so this
# user-managed field survives addon reconciliation (which reapplies only fields it owns).
if [[ "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" == "true" ]]; then
  masters="$(kubectl get nodes -l node-role.kubernetes.io/control-plane -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
  [[ -n "${masters}" ]] || { echo "no control-plane nodes found" >&2; exit 1; }
  while IFS= read -r node; do
    [[ -n "${node}" ]] || continue
    # This is intentionally soft: it ranks workers ahead, but DaemonSets, untolerated pods, and
    # local-path PV pods such as beluga-kafka-mixed-1 still run where their constraints require.
    kubectl taint nodes "${node}" node-role.kubernetes.io/control-plane:PreferNoSchedule --overwrite
  done <<< "${masters}"
fi
kubectl -n kube-system scale deployment coredns --replicas="${target}"
kubectl -n kube-system rollout status deployment coredns --timeout=180s
echo "CoreDNS HA and control-plane preference applied"

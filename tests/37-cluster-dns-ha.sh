#!/usr/bin/env bash
# LIVE, read-only: CoreDNS has ready replicas on distinct schedulable nodes (D-DNS-HA-1),
# and control-plane nodes carry the configured soft scheduling preference (D-CP-SOFT-1).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
if [[ -z "${KUBECONFIG:-}" ]]; then log_error "KUBECONFIG is not set"; exit 2; fi
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../configs/cluster.env"
COREDNS_REPLICAS="${COREDNS_REPLICAS:-2}"
CONTROL_PLANE_PREFER_NO_SCHEDULE="${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}"
[[ "${COREDNS_REPLICAS}" =~ ^[1-9][0-9]*$ ]] || { log_error "invalid COREDNS_REPLICAS"; exit 2; }
case "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" in true|false) ;; *) log_error "invalid CONTROL_PLANE_PREFER_NO_SCHEDULE"; exit 2 ;; esac
context="$(kubectl config current-context)"; server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
provider_identity="$(printf '%s %s' "${context}" "${server}" | tr '[:upper:]' '[:lower:]')"
server_host="$(printf '%s' "${server}" | sed -E 's#^https?://##; s#:[0-9]+$##')"
MASTER_IP_REF="$(awk -F'"' '/^MASTER_IP=/{print $2; exit}' "${SCRIPT_DIR}/../configs/cluster.env")"
if [[ "${provider_identity}" == *kakao* || ( -n "${server_host}" && "${server_host}" != "${MASTER_IP_REF}" && "${server_host}" != "localhost" && "${server_host}" != "127.0.0.1" && "${server_host}" != "::1" ) ]]; then log_info "[TEST 37] Kakao provider; skipped"; exit 0; fi

python3 - "${COREDNS_REPLICAS}" "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" <<'PY'
import json, subprocess, sys

minimum = int(sys.argv[1])
check_taint = sys.argv[2] == "true"
def get(*args):
    return json.loads(subprocess.check_output(["kubectl", *args, "-o", "json"], text=True))

nodes = get("get", "nodes").get("items") or []
if not nodes:
    raise SystemExit("FAIL no nodes found")
ready_schedulable = {
    n["metadata"]["name"] for n in nodes
    if not n.get("spec", {}).get("unschedulable", False)
    and any(c.get("type") == "Ready" and c.get("status") == "True" for c in ((n.get("status") or {}).get("conditions") or []))
}
required = min(minimum, len(ready_schedulable))
if required < 1:
    raise SystemExit("FAIL no Ready schedulable nodes")
deployments = get("get", "deployment", "coredns", "-n", "kube-system")
if (deployments.get("spec") or {}).get("replicas", 0) < required:
    raise SystemExit(f"FAIL deployment/coredns spec.replicas is below required {required}")
slices = get("get", "endpointslices", "-n", "kube-system", "-l", "kubernetes.io/service-name=kube-dns").get("items") or []
ready_nodes = {
    ep.get("nodeName") for sl in slices for ep in (sl.get("endpoints") or [])
    if (ep.get("conditions") or {}).get("ready") is True and ep.get("nodeName") in ready_schedulable
}
if len(ready_nodes) < required:
    raise SystemExit(f"FAIL kube-dns has {len(ready_nodes)} ready endpoints on distinct Ready schedulable nodes; need {required}")
print(f"PASS kube-dns has {len(ready_nodes)} ready endpoints on distinct nodes; need {required}")
if check_taint:
    masters = [n for n in nodes if "node-role.kubernetes.io/control-plane" in ((n.get("metadata") or {}).get("labels") or {})]
    if not masters:
        raise SystemExit("FAIL no control-plane nodes found")
    for node in masters:
        taints = (node.get("spec") or {}).get("taints") or []
        if not any(t.get("key") == "node-role.kubernetes.io/control-plane" and t.get("effect") == "PreferNoSchedule" for t in taints):
            raise SystemExit(f"FAIL {node['metadata']['name']} lacks control-plane PreferNoSchedule taint")
    print(f"PASS all {len(masters)} control-plane nodes have PreferNoSchedule taint")
else:
    print("INFO control-plane PreferNoSchedule check disabled")
PY

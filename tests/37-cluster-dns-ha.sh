#!/usr/bin/env bash
# LIVE, read-only: CoreDNS has ready replicas on distinct schedulable nodes (D-DNS-HA-1),
# and control-plane nodes carry the configured soft scheduling preference (D-CP-SOFT-1).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../configs/cluster.env"
COREDNS_REPLICAS="${COREDNS_REPLICAS:-2}"
CONTROL_PLANE_PREFER_NO_SCHEDULE="${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}"
[[ "${COREDNS_REPLICAS}" =~ ^[1-9][0-9]*$ ]] || { log_error "invalid COREDNS_REPLICAS"; exit 2; }
case "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" in true|false) ;; *) log_error "invalid CONTROL_PLANE_PREFER_NO_SCHEDULE"; exit 2 ;; esac
server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
server_host="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlsplit(sys.argv[1]).hostname or "")' "${server}")"
if [[ "${server_host}" != "${MASTER_IP}" && "${COREDNS_HA_ENABLE:-0}" != "1" ]]; then log_info "[TEST 37] non-Vagrant provider without COREDNS_HA_ENABLE=1; skipped"; exit 0; fi

python3 - "${COREDNS_REPLICAS}" "${CONTROL_PLANE_PREFER_NO_SCHEDULE}" <<'PY'
import json, subprocess, sys

minimum = int(sys.argv[1])
check_taint = sys.argv[2] == "true"
def get(*args):
    return json.loads(subprocess.check_output(["kubectl", *args, "-o", "json"], text=True)) or {}

nodes = [n or {} for n in (get("get", "nodes").get("items") or [])]
if not nodes:
    raise SystemExit("FAIL no nodes found")
ready_schedulable = {
    (n.get("metadata") or {}).get("name") for n in nodes
    if not (n.get("spec") or {}).get("unschedulable", False)
    and any((c or {}).get("type") == "Ready" and (c or {}).get("status") == "True" for c in ((n.get("status") or {}).get("conditions") or []))
}
required = min(minimum, len(ready_schedulable))
if required < 1:
    raise SystemExit("FAIL no Ready schedulable nodes")
deployments = get("get", "deployment", "coredns", "-n", "kube-system")
if ((deployments.get("spec") or {}).get("replicas") or 0) < required:
    raise SystemExit(f"FAIL deployment/coredns spec.replicas is below required {required}")
slices = [sl or {} for sl in (get("get", "endpointslices", "-n", "kube-system", "-l", "kubernetes.io/service-name=kube-dns").get("items") or [])]
ready_nodes = {
    (ep or {}).get("nodeName") for sl in slices for ep in (sl.get("endpoints") or [])
    if (((ep or {}).get("conditions") or {}).get("ready") is True and (ep or {}).get("nodeName") in ready_schedulable)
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
        if not any((t or {}).get("key") == "node-role.kubernetes.io/control-plane" and (t or {}).get("effect") == "PreferNoSchedule" for t in taints):
            raise SystemExit(f"FAIL {(node.get('metadata') or {}).get('name', 'unknown')} lacks control-plane PreferNoSchedule taint")
    print(f"PASS all {len(masters)} control-plane nodes have PreferNoSchedule taint")
else:
    print("INFO control-plane PreferNoSchedule check disabled")
PY

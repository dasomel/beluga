#!/usr/bin/env bash
# D-NODE-RES-1 live procedure for an existing cluster: write the kubelet reservation drop-in on each
# node and restart that node's k3s service, one node at a time, workers first.
#
# Safety:
#  - refuses to run without an explicit KUBECONFIG (shared machine, see AGENTS.md);
#  - fit check: for every node, the memory requests of its running pods must fit in the allocatable
#    memory the reservation leaves (computed by k3s-kubelet-reserve.sh from the node's capacity and
#    the same configs/cluster.env overrides); any node that does not fit stops the run before
#    anything is changed;
#  - plan only by default; `--apply` makes changes;
#  - after each restart it waits until the kubelet's configz shows the memory eviction threshold
#    and the node's allocatable equals the expected value (a plain Ready wait returns at once,
#    because the node never leaves Ready during a k3s restart).
# k3s units use KillMode=process, so restarting the service leaves the containers running; the
# API server is unavailable for about 30-60 s while master-1 restarts.
#
# Usage: KUBECONFIG=<isolated> scripts/cluster/apply-kubelet-reserve.sh [--apply]
# Env: NODE_EXEC (default "vagrant ssh"), REMOTE_ROOT (default /vagrant; /opt/beluga on Kakao),
#      WAIT_SECONDS (default 300).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HELPER="${ROOT}/scripts/cluster/k3s-kubelet-reserve.sh"
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1
NODE_EXEC="${NODE_EXEC:-vagrant ssh}"
REMOTE_ROOT="${REMOTE_ROOT:-/vagrant}"
WAIT_SECONDS="${WAIT_SECONDS:-300}"

if [[ -z "${KUBECONFIG:-}" ]]; then
  echo "KUBECONFIG is not set; use the isolated kubeconfig (AGENTS.md: /tmp/beluga-kubeconfig.yaml)" >&2
  exit 2
fi
echo "context: $(kubectl config current-context)  server: $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"

# Same overrides the bootstrap uses.
# shellcheck source=/dev/null
source "${ROOT}/configs/cluster.env"
OVERRIDES=""
for name in K3S_MASTER_KUBE_RESERVED_MEMORY K3S_MASTER_SYSTEM_RESERVED_MEMORY \
            K3S_WORKER_KUBE_RESERVED_MEMORY K3S_WORKER_SYSTEM_RESERVED_MEMORY K3S_EVICTION_MEMORY_AVAILABLE; do
  if [[ -n "${!name:-}" ]]; then
    export "${name?}"
    OVERRIDES+="${name}=${!name} "
  fi
done

capacity_mib() { kubectl get node "$1" -o jsonpath='{.status.capacity.memory}' | sed 's/Ki$//' | awk '{print int($1/1024)}'; }
allocatable_mib() { kubectl get node "$1" -o jsonpath='{.status.allocatable.memory}' | sed 's/Ki$//' | awk '{print int($1/1024)}'; }
requests_mib() {
  kubectl get pods -A --field-selector "spec.nodeName=$1,status.phase!=Succeeded,status.phase!=Failed" -o json |
    python3 -c '
import json, re, sys
units = {"Ki": 1/1024, "Mi": 1, "Gi": 1024, "": 1/1048576, "M": 1000000/1048576, "G": 1000000000/1048576}
def mib(v):
    m = re.fullmatch(r"(\d+)([KMG]i?|)", v or "0")
    return int(m.group(1)) * units[m.group(2)] if m else 0
total = 0
for pod in json.load(sys.stdin)["items"]:
    spec = pod["spec"]
    main = sum(mib(c.get("resources", {}).get("requests", {}).get("memory")) for c in spec["containers"])
    init = max([mib(c.get("resources", {}).get("requests", {}).get("memory")) for c in spec.get("initContainers", [])] or [0])
    total += max(main, init)
print(int(total))'
}

# Plain loops and a text plan (macOS ships bash 3.2: no mapfile, no associative arrays).
WORKERS=$(kubectl get nodes -l '!node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}')
MASTERS=$(kubectl get nodes -l 'node-role.kubernetes.io/control-plane' -o jsonpath='{range .items[*]}{.metadata.name}{" "}{end}')

PLAN=""
unfit=0
for node in ${WORKERS} ${MASTERS}; do
  role="worker"
  case " ${MASTERS} " in *" ${node} "*) role="master" ;; esac
  cap=$(capacity_mib "${node}")
  expected=$(K3S_NODE_MEMTOTAL_MIB="${cap}" bash "${HELPER}" --expected-allocatable "${role}")
  req=$(requests_mib "${node}")
  PLAN+="${node} ${role} ${expected}"$'\n'
  status="fits"
  if (( req > expected )); then status="DOES NOT FIT"; unfit=1; fi
  echo "${node} (${role}): capacity ${cap}Mi, allocatable now $(allocatable_mib "${node}")Mi -> ${expected}Mi, pod requests ${req}Mi: ${status}"
done
if (( unfit )); then
  echo "refusing: pod requests on at least one node exceed the allocatable memory the reservation leaves" >&2
  exit 4
fi
if (( APPLY == 0 )); then
  echo "plan only; rerun with --apply to change the nodes (workers first, then the control plane)"
  exit 0
fi

while read -r node role expected; do
  [[ -n "${node}" ]] || continue
  service="k3s-agent"; [[ "${role}" == "master" ]] && service="k3s"
  echo "== ${node}: writing the drop-in and restarting ${service}"
  # shellcheck disable=SC2086  # NODE_EXEC is a command plus arguments
  ${NODE_EXEC} "${node}" -c "sudo env ${OVERRIDES} bash ${REMOTE_ROOT}/scripts/cluster/k3s-kubelet-reserve.sh ${role} && sudo systemctl restart ${service}" </dev/null
  deadline=$(( SECONDS + WAIT_SECONDS ))
  until [[ "$(allocatable_mib "${node}" 2>/dev/null || echo 0)" == "${expected}" ]] &&
        kubectl get --raw "/api/v1/nodes/${node}/proxy/configz" 2>/dev/null | grep -q 'memory.available'; do
    if (( SECONDS > deadline )); then
      echo "${node}: allocatable/configz did not change within ${WAIT_SECONDS}s; stopping (rollback: remove /etc/rancher/k3s/config.yaml.d/50-beluga-kubelet-reserve.yaml and restart ${service})" >&2
      exit 5
    fi
    sleep 5
  done
  kubectl wait --for=condition=Ready "node/${node}" --timeout=120s >/dev/null
  echo "${node}: allocatable $(allocatable_mib "${node}")Mi, memory eviction active"
done <<< "${PLAN}"
echo "done"

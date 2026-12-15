#!/usr/bin/env bash
# D-NODE-RES-1: kubelet memory reservation and memory eviction for k3s nodes.
#
# Why: k3s runs the API server, controller manager, scheduler, datastore and kubelet in one
# k3s-server process (measured 1.6 GiB RSS on a 6 GiB master-1, 2026-12-01). Without kube-reserved /
# system-reserved the node's allocatable memory equals its capacity, so the scheduler treats that
# memory as free and keeps placing pods there. k3s also passes its own
# `eviction-hard=imagefs.available<5%,nodefs.available<5%`, which drops the kubelet's default
# `memory.available` threshold, so the kubelet never evicts on memory and the kernel OOM killer
# acts instead (2026-11-30 and 2026-12-01: MetalLB speaker/frr, Alertmanager and JVMs killed on
# master-1).
#
# Sizing (by the node's own memory, so every RAM profile, Kakao and Colima get a fitting value):
#   master, MemTotal >= 5120 MiB (profile 64, Kakao 8 GiB): kube 1536Mi, system 512Mi
#   master, smaller (profile 48 4 GiB VM, profile 32 5 GiB VM: MemTotal ~4377 MiB): kube 768Mi,  system 256Mi
#   worker, MemTotal >= 10240 MiB:                        kube 512Mi,  system 512Mi
#   worker, smaller:                                      kube 512Mi,  system 256Mi
#   every node: eviction-hard memory.available<300Mi (k3s's nodefs/imagefs thresholds kept)
# K3S_{MASTER,WORKER}_{KUBE,SYSTEM}_RESERVED_MEMORY and K3S_EVICTION_MEMORY_AVAILABLE override.
#
# Usage:
#   k3s-kubelet-reserve.sh master|worker                  write the k3s drop-in (no k3s restart)
#   k3s-kubelet-reserve.sh --expected-allocatable ROLE    print the allocatable MiB it would leave
#   K3S_KUBELET_RESERVE_PRINT=1 k3s-kubelet-reserve.sh ROLE   print the drop-in instead of writing it
# K3S_NODE_MEMTOTAL_MIB replaces /proc/meminfo (the host-side live procedure passes the node's
# capacity from the API; tests use it too).
# Cost: less allocatable memory per node. Escape hatch: delete the drop-in and restart k3s.
set -euo pipefail

MODE="write"
if [[ "${1:-}" == "--expected-allocatable" ]]; then
  MODE="allocatable"
  shift
fi
ROLE="${1:-}"
DROPIN_DIR="${K3S_CONFIG_DROPIN_DIR:-/etc/rancher/k3s/config.yaml.d}"
DROPIN="${DROPIN_DIR}/50-beluga-kubelet-reserve.yaml"

if [[ -n "${K3S_NODE_MEMTOTAL_MIB:-}" ]]; then
  MEMTOTAL_MIB="${K3S_NODE_MEMTOTAL_MIB}"
else
  MEMTOTAL_MIB=$(( $(awk '/^MemTotal:/ {print $2}' /proc/meminfo) / 1024 ))
fi
[[ "${MEMTOTAL_MIB}" =~ ^[1-9][0-9]*$ ]] || { echo "invalid node memory: ${MEMTOTAL_MIB}" >&2; exit 2; }

case "${ROLE}" in
  master)
    if (( MEMTOTAL_MIB >= 5120 )); then kube_default=1536Mi; system_default=512Mi
    else kube_default=768Mi; system_default=256Mi; fi
    KUBE_RESERVED="${K3S_MASTER_KUBE_RESERVED_MEMORY:-${kube_default}}"
    SYSTEM_RESERVED="${K3S_MASTER_SYSTEM_RESERVED_MEMORY:-${system_default}}"
    ;;
  worker)
    if (( MEMTOTAL_MIB >= 10240 )); then system_default=512Mi; else system_default=256Mi; fi
    KUBE_RESERVED="${K3S_WORKER_KUBE_RESERVED_MEMORY:-512Mi}"
    SYSTEM_RESERVED="${K3S_WORKER_SYSTEM_RESERVED_MEMORY:-${system_default}}"
    ;;
  *)
    echo "usage: $0 [--expected-allocatable] master|worker" >&2
    exit 2
    ;;
esac
EVICTION_MEMORY="${K3S_EVICTION_MEMORY_AVAILABLE:-300Mi}"

to_mib() {
  case "$1" in
    *Gi) echo $(( ${1%Gi} * 1024 )) ;;
    *Mi) echo "${1%Mi}" ;;
  esac
}
for value in "${KUBE_RESERVED}" "${SYSTEM_RESERVED}" "${EVICTION_MEMORY}"; do
  [[ "${value}" =~ ^[1-9][0-9]*(Mi|Gi)$ ]] || { echo "invalid memory quantity: ${value}" >&2; exit 2; }
done

ALLOCATABLE_MIB=$(( MEMTOTAL_MIB - $(to_mib "${KUBE_RESERVED}") - $(to_mib "${SYSTEM_RESERVED}") - $(to_mib "${EVICTION_MEMORY}") ))
# Never leave a node with less than half its memory for pods.
if (( ALLOCATABLE_MIB * 2 < MEMTOTAL_MIB )); then
  echo "reservation leaves ${ALLOCATABLE_MIB}Mi of ${MEMTOTAL_MIB}Mi for pods (below half); refusing" >&2
  exit 3
fi

if [[ "${MODE}" == "allocatable" ]]; then
  echo "${ALLOCATABLE_MIB}"
  exit 0
fi

render() {
  cat <<EOF
# Managed by scripts/cluster/k3s-kubelet-reserve.sh (D-NODE-RES-1). Role: ${ROLE}, node memory ${MEMTOTAL_MIB}Mi.
kubelet-arg+:
  - "kube-reserved=memory=${KUBE_RESERVED}"
  - "system-reserved=memory=${SYSTEM_RESERVED}"
  - "eviction-hard=memory.available<${EVICTION_MEMORY},nodefs.available<5%,imagefs.available<5%"
EOF
}

if [[ "${K3S_KUBELET_RESERVE_PRINT:-0}" == "1" ]]; then
  render
  exit 0
fi

sudo mkdir -p "${DROPIN_DIR}"
render | sudo tee "${DROPIN}.tmp" >/dev/null
sudo chmod 0644 "${DROPIN}.tmp"
sudo mv "${DROPIN}.tmp" "${DROPIN}"
echo "wrote ${DROPIN} (${ROLE}: kube-reserved=${KUBE_RESERVED}, system-reserved=${SYSTEM_RESERVED}, eviction memory.available<${EVICTION_MEMORY}, allocatable about ${ALLOCATABLE_MIB}Mi)"

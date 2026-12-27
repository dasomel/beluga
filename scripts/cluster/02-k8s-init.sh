#!/usr/bin/env bash
# Beluga K8s Initialization Script (K3s v1.36 base with Cilium CNI)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/env.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/verified-fetch.sh"

NODE_ENV_FILE="/etc/beluga/node.env"
if [[ -f "${NODE_ENV_FILE}" ]]; then
  # shellcheck source=/dev/null
  source "${NODE_ENV_FILE}"
else
  log_error "/etc/beluga/node.env not found. Run this script inside a Vagrant node."
  exit 1
fi

# D-KAKAO-5: 소스/토큰 인계 디렉터리. Vagrant는 /vagrant 동기화 폴더(기본값, 동작 불변),
# 클라우드는 kakao-up.sh 가 레포를 /opt/beluga 로 rsync 하므로 BELUGA_SRC=/opt/beluga.
BELUGA_SRC="${BELUGA_SRC:-/vagrant}"

log_info "Initializing Kubernetes node (${NODE_NAME}, Role: ${ROLE}, IP: ${NODE_IP})..."

# D-CP-ETCD-1 (#872, ADR-0017): the API state of a new cluster lives in embedded etcd, which syncs every commit
# before it answers. The k3s default (SQLite through kine, synchronous=NORMAL) can lose its last commits on a power loss.
# k3s converts an existing SQLite datastore when it starts with --cluster-init, with no documented way back, so a server
# that already has one stops here, before anything is installed. The value comes from configs/cluster.env on the node:
# a variable set for `make up` on the host does not reach this script.
K3S_DATASTORE="${K3S_DATASTORE:-etcd}"
K3S_DB_DIR="${K3S_DB_DIR:-/var/lib/rancher/k3s/server/db}"
case "${K3S_DATASTORE}" in
  etcd | sqlite) ;;
  *) log_error "K3S_DATASTORE must be etcd or sqlite"; exit 2 ;;
esac
if [[ "${ROLE}" == "master" && "${K3S_DATASTORE}" == "etcd" ]] \
  && sudo test -e "${K3S_DB_DIR}/state.db" && ! sudo test -e "${K3S_DB_DIR}/etcd/member/wal"; then
  log_error "This server runs on SQLite (${K3S_DB_DIR}/state.db) and would be converted to etcd for good. To keep it, set K3S_DATASTORE=sqlite in configs/cluster.env; to convert it, see docs/adr/0017-k3s-embedded-etcd.md."
  exit 3
fi

# Cilium provides kube-proxy replacement via eBPF. Disable K3s ServiceLB, Flannel,
# and kube-proxy so there is a single Service datapath instead of competing implementations.
# K3s uses its server-side component flag to disable kube-proxy. With kube-proxy absent,
# use the cluster egress selector so the API server can still reach service endpoints.
# D-UPS-3 (#103): the k3s installer script comes from a release tag, SHA-256 pinned in
# configs/upstream-artifacts.sha256, instead of piping get.k3s.io (mutable) to sh.
# D-UPS-7 (#103, owner-approved recommended option 2026-12-01): the k3s binary is pinned to the exact
# release K3S_VERSION and fetched here with fetch_verified against a hash recorded in this repo, then
# installed with INSTALL_K3S_SKIP_DOWNLOAD=true. With a channel (the old D16 form) or
# INSTALL_K3S_VERSION alone, the installer would check the binary only against the checksum file of
# the same release it downloads, so a replaced release would still pass. Fail-closed: an architecture
# other than amd64/arm64, a lock miss, a download failure or a hash mismatch stops before anything is
# installed. Upgrade, all in one change: the tag in K3S_VERSION and in the three literal URLs below,
# their three entries in configs/upstream-artifacts.sha256, the Kakao egress probe URL in
# csp/kakao-cloud/scripts/kakao-up.sh, and the VERSIONS.md rows "Kubernetes" (vX.Y.Z (k3s <tag>)),
# "k3s installer script" and "k3s binary". scripts/ci/check-upstream-artifacts.py fails if any of these
# disagree with the lock.
K3S_VERSION="v1.36.7+k3s1"
case "$(uname -m)" in
  x86_64 | amd64) K3S_BINARY_URL="https://github.com/k3s-io/k3s/releases/download/v1.36.7+k3s1/k3s" ;;
  aarch64 | arm64) K3S_BINARY_URL="https://github.com/k3s-io/k3s/releases/download/v1.36.7+k3s1/k3s-arm64" ;;
  *) log_error "Unsupported architecture for the pinned k3s binary: $(uname -m)"; exit 1 ;;
esac
K3S_INSTALLER="$(mktemp)"
K3S_BINARY="$(mktemp)"
trap 'rm -f "${K3S_INSTALLER}" "${K3S_BINARY}"' EXIT
if ! fetch_verified https://raw.githubusercontent.com/k3s-io/k3s/v1.36.7+k3s1/install.sh "${K3S_INSTALLER}"; then
  log_error "k3s installer download failed verification."
  exit 1
fi
# The binary is ~75 MB; allow more than the default per-download time limit.
if ! FETCH_MAX_TIME=900 fetch_verified "${K3S_BINARY_URL}" "${K3S_BINARY}"; then
  log_error "k3s binary download failed verification."
  exit 1
fi
sudo install -m 0755 "${K3S_BINARY}" /usr/local/bin/k3s

K3S_EXEC_FLAGS="--flannel-backend=none --disable-network-policy --disable=traefik --disable=servicelb --disable-kube-proxy --egress-selector-mode=cluster --node-ip=${NODE_IP}"

# D-CP-SOFT-1: PreferNoSchedule lowers the scheduler score without blocking DaemonSets or pods
# without tolerations. Local-path PV pods (for example beluga-kafka-mixed-1) remain on their node.
case "${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}" in
  true|false) ;;
  *) log_error "CONTROL_PLANE_PREFER_NO_SCHEDULE must be true or false"; exit 2 ;;
esac
# kakao-up.sh sets BELUGA_SRC=/opt/beluga on Kakao nodes; Colima does not run this bootstrap.
if [[ "${ROLE}" == "master" && "${BELUGA_SRC:-/vagrant}" != "/opt/beluga" && "${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}" == "true" ]]; then
  K3S_EXEC_FLAGS+=" --node-taint=node-role.kubernetes.io/control-plane:PreferNoSchedule"
fi

if [[ "${ROLE}" == "master" && "${K3S_DATASTORE}" == "etcd" ]]; then
  K3S_EXEC_FLAGS+=" --cluster-init" # D-CP-ETCD-1
fi

# D-NODE-RES-1: reserve kubelet memory and restore a memory eviction threshold before k3s starts,
# so allocatable excludes k3s itself and the kubelet evicts before the kernel OOM-kills system pods.
# SCRIPT_DIR was overwritten by env.sh (it points at scripts/common), so use BELUGA_ROOT.
# Sizing follows the node's own memory; configs/cluster.env may override it (exported here).
RESERVE_ROLE="worker"
[[ "${ROLE}" == "master" ]] && RESERVE_ROLE="master"
export K3S_MASTER_KUBE_RESERVED_MEMORY K3S_MASTER_SYSTEM_RESERVED_MEMORY \
  K3S_WORKER_KUBE_RESERVED_MEMORY K3S_WORKER_SYSTEM_RESERVED_MEMORY K3S_EVICTION_MEMORY_AVAILABLE
bash "${BELUGA_ROOT}/scripts/cluster/k3s-kubelet-reserve.sh" "${RESERVE_ROLE}"

# D-POD-DNS-1: on Vagrant nodes give the kubelet (and so CoreDNS's `forward . /etc/resolv.conf`) a
# Beluga-managed resolv.conf instead of the VMware NAT DNS, which breaks EDNS (Go lookups fail with
# "no such host"). Written before k3s starts, so CoreDNS is created with it. Kakao (BELUGA_SRC
# /opt/beluga) and Colima get nothing unless K3S_POD_UPSTREAM_DNS names a list.
BELUGA_SRC="${BELUGA_SRC}" MASTER_IP="${MASTER_IP}" K3S_POD_UPSTREAM_DNS="${K3S_POD_UPSTREAM_DNS:-auto}" \
  bash "${BELUGA_ROOT}/scripts/cluster/k3s-pod-dns.sh"

if [[ "${ROLE}" == "master" ]]; then
  log_info "Installing K3s Control Plane on master..."
  # D-UPS-7: 정확한 버전 고정 — 채널 설치는 재현 불가 드리프트(1.36.3이 소리 없이 설치된 실측 사례)
  INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_VERSION="${K3S_VERSION}" K3S_NODE_NAME="${NODE_NAME}" INSTALL_K3S_EXEC="${K3S_EXEC_FLAGS}" sh "${K3S_INSTALLER}"

  sudo mkdir -p ~/.kube
  sudo cp /etc/rancher/k3s/k3s.yaml ~/.kube/config
  sudo chown "$(id -u)":"$(id -g)" ~/.kube/config
  chmod 600 ~/.kube/config

  # Copy kubeconfig for host access if mounted
  if [[ -d "${BELUGA_SRC}" ]]; then
    mkdir -p "${BELUGA_SRC}/.kube"
    # D-KAKAO-11: 클러스터 관리자 kubeconfig/조인 토큰은 클라우드(BELUGA_SRC != /vagrant)에서만
    # 0600으로 쓴다. Vagrant는 호스트(macOS)가 동기화 폴더에서 이 파일을 읽어야 하므로 기존 권한 유지.
    if [[ "${BELUGA_SRC}" != "/vagrant" ]]; then
      (umask 077; sed "s/127.0.0.1/${MASTER_IP}/g" /etc/rancher/k3s/k3s.yaml > "${BELUGA_SRC}/.kube/config")
    else
      sed "s/127.0.0.1/${MASTER_IP}/g" /etc/rancher/k3s/k3s.yaml > "${BELUGA_SRC}/.kube/config"
    fi
  fi

  # Store K3s join token
  K3S_TOKEN=$(sudo cat /var/lib/rancher/k3s/server/node-token)
  if [[ -d "${BELUGA_SRC}" ]]; then
    if [[ "${BELUGA_SRC}" != "/vagrant" ]]; then
      (umask 077; echo "${K3S_TOKEN}" > "${BELUGA_SRC}/.kube/node-token")
    else
      echo "${K3S_TOKEN}" > "${BELUGA_SRC}/.kube/node-token"
    fi
  fi

  log_success "Master node ${NODE_NAME} initialized."
else
  log_info "Joining worker node ${NODE_NAME} to master (${MASTER_IP})..."
  if [[ -f "${BELUGA_SRC}/.kube/node-token" ]]; then
    K3S_TOKEN=$(cat "${BELUGA_SRC}/.kube/node-token")
  else
    log_error "K3s node-token not found in ${BELUGA_SRC}/.kube/node-token"
    exit 1
  fi

  INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_VERSION="${K3S_VERSION}" K3S_URL="https://${MASTER_IP}:6443" K3S_TOKEN="${K3S_TOKEN}" K3S_NODE_NAME="${NODE_NAME}" INSTALL_K3S_EXEC="--node-ip=${NODE_IP}" sh "${K3S_INSTALLER}"
  log_success "Worker node ${NODE_NAME} joined."
fi

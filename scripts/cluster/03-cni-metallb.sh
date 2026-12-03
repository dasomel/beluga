#!/usr/bin/env bash
# Beluga Cilium CNI & MetalLB Installation Script
# D11: 인그레스는 APISIX 게이트웨이(beluga-platform 차트)가 담당 — ingress-nginx 미사용

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/env.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/wait.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/limitrange.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/verified-fetch.sh"

FETCH_DIR="$(mktemp -d)"
trap 'rm -rf "${FETCH_DIR}"' EXIT

log_info "Installing Helm if not present..."

# D-UPS-2 (#103): the exact Helm release tarball for this node's architecture, SHA-256 pinned in
# configs/upstream-artifacts.sha256 — instead of piping get-helm-3 from Helm's main branch to bash.
# Fail-closed: an unknown architecture, a lock miss or a hash mismatch stops the bootstrap.
# Cost: a Helm bump means a new lock entry per architecture. Escape hatch: preinstall helm.
# Literal URLs (not built from variables) so check-upstream-artifacts.py can match them to the lock.
install_helm() {
  local arch url tmp
  case "$(uname -m)" in
    x86_64 | amd64) arch="amd64"; url="https://get.helm.sh/helm-v3.16.4-linux-amd64.tar.gz" ;;
    aarch64 | arm64) arch="arm64"; url="https://get.helm.sh/helm-v3.16.4-linux-arm64.tar.gz" ;;
    *) log_error "Unsupported architecture for the pinned Helm tarball: $(uname -m)"; return 1 ;;
  esac
  tmp="$(mktemp -d)"
  if ! fetch_verified "${url}" "${tmp}/helm.tar.gz" \
    || ! tar -xzf "${tmp}/helm.tar.gz" -C "${tmp}" "linux-${arch}/helm" \
    || ! install -m 0755 "${tmp}/linux-${arch}/helm" /usr/local/bin/helm; then
    rm -rf "${tmp}"; return 1
  fi
  rm -rf "${tmp}"
}

if ! command -v helm &>/dev/null; then
  install_helm || { log_error "Helm install failed (verified download)."; exit 1; }
fi

log_info "Deploying Cilium CNI (${CILIUM_VERSION:-1.20.0})..."
fetch_verified https://helm.cilium.io/cilium-1.20.0.tgz "${FETCH_DIR}/cilium-1.20.0.tgz"
helm upgrade --install cilium "${FETCH_DIR}/cilium-1.20.0.tgz" \
  --namespace kube-system \
  --version 1.20.0 \
  --set ipam.mode=kubernetes \
  --set kubeProxyReplacement=true \
  --set k8sServiceHost="${MASTER_IP}" \
  --set k8sServicePort=6443

log_info "Waiting for Cilium CNI daemonset readiness..."
# D-WAIT-1: no CNI means nothing after this step can work — stop here.
wait_rollout kube-system daemonset/cilium 180 || exit 1

# D-KAKAO-7: BELUGA_LB_MODE=metallb(기본, Vagrant) | nodeport(클라우드). nodeport는 CSP NLB가
# 워커 NodePort로 전달하므로 MetalLB를 설치하지 않는다(VPC에서는 L2 ARP 광고가 불가능).
BELUGA_LB_MODE="${BELUGA_LB_MODE:-metallb}"
# MetalLB L2 광고 인터페이스. 기본값은 기존 Vagrant(VMware) 고정 이름 그대로다.
METALLB_INTERFACE="${METALLB_INTERFACE:-enp26s0}"

case "${BELUGA_LB_MODE}" in
  metallb) ;;
  nodeport) ;;
  *)
    log_error "invalid BELUGA_LB_MODE='${BELUGA_LB_MODE}' — allowed values: metallb, nodeport"
    exit 1
    ;;
esac

if [[ "${BELUGA_LB_MODE}" == "nodeport" ]]; then
  log_success "Cilium CNI configured; BELUGA_LB_MODE=nodeport — skipping MetalLB (gateway is exposed via NodePort behind the CSP load balancer)."
  exit 0
fi

log_info "Deploying MetalLB (${METALLB_VERSION:-0.16.1})..."
# D-ES-LR-3 (#408): speaker·frr-k8s 파드가 만들어지기 전에 ephemeral-storage 기본값을 건다.
# kube-system(Cilium)은 의도적으로 제외한다(docs/ephemeral-storage-bounds.md).
ensure_infra_namespace metallb-system
apply_infra_limitrange metallb-system
fetch_verified https://github.com/metallb/metallb/releases/download/metallb-chart-0.16.1/metallb-0.16.1.tgz "${FETCH_DIR}/metallb-0.16.1.tgz"
helm upgrade --install metallb "${FETCH_DIR}/metallb-0.16.1.tgz" \
  --namespace metallb-system \
  --create-namespace \
  --version 0.16.1

log_info "Waiting for MetalLB controller & speaker readiness..."
wait_rollout metallb-system deployment/metallb-controller 180 || exit 1
wait_rollout metallb-system daemonset/metallb-speaker 180 || exit 1

log_info "Configuring MetalLB IPAddressPool (${METALLB_IP_RANGE})..."
RETRY_COUNT=0
MAX_RETRIES=30
until cat <<EOF | kubectl apply -f -
apiVersion: metallb.io/v1beta1
kind: IPAddressPool
metadata:
  name: beluga-pool
  namespace: metallb-system
spec:
  addresses:
  - ${METALLB_IP_RANGE}
---
apiVersion: metallb.io/v1beta1
kind: L2Advertisement
metadata:
  name: beluga-l2
  namespace: metallb-system
spec:
  ipAddressPools:
  - beluga-pool
  # private_network 인터페이스로 한정 — 없으면 speaker가 노드의 NAT 인터페이스에서도
  # VIP를 ARP 광고해 호스트(macOS)에서 동일 IP가 두 브릿지에 걸쳐 충돌함(실측,
  # docs/mistakes-log.md 2026-09-22). Vagrantfile이 모든 노드에 동일 pcislotnumber
  # (ethernet0=160/ethernet1=256)를 고정하므로 인터페이스명은 노드마다 enp26s0로 동일
  # (METALLB_INTERFACE 기본값).
  interfaces:
  - ${METALLB_INTERFACE}
EOF
do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [[ ${RETRY_COUNT} -ge ${MAX_RETRIES} ]]; then
    log_error "Failed to apply MetalLB IPAddressPool after ${MAX_RETRIES} attempts."
    exit 1
  fi
  log_warn "MetalLB webhook not ready yet, retrying in 5 seconds (${RETRY_COUNT}/${MAX_RETRIES})..."
  sleep 5
done

log_success "Cilium CNI & MetalLB configured successfully."

#!/usr/bin/env bash
# Beluga Platform Bootstrap Entrypoint (up.sh)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BELUGA_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common/env.sh"
validate_gitops_profile || exit 1

log_info "=========================================================="
log_info " Starting Beluga Data Platform Cluster Provisioning"
log_info " Subnet: ${SUBNET_PREFIX}.x | Master: ${MASTER_IP}"
log_info " Host RAM Profile Detected -> Worker RAM: ${WORKER_MEMORY} MB"
log_info "=========================================================="

cd "${BELUGA_ROOT}"

# Paths below use BELUGA_ROOT: sourcing common/env.sh overwrites SCRIPT_DIR with scripts/common.
# D-UPS-13 (#103): the box is pinned (configs/cluster.env BOX_NAME/BOX_VERSION/BOX_URL, .box SHA-256 in
# configs/upstream-artifacts.sha256). Before Vagrant downloads it, check that the catalog's checksum for the
# pinned version and this host's architecture is the locked one (Vagrant then verifies the download against
# that checksum). The helper skips the catalog only when `vagrant box list` shows the pinned version installed
# for the provider AND the architecture Vagrant would pick on this host; otherwise (including an undetermined
# architecture or a failing `vagrant box list`) it verifies the catalog.
box_provider="${VAGRANT_PROVIDER:-vmware_desktop}"
if ! { vagrant box list 2>/dev/null || true; } | python3 "${BELUGA_ROOT}/scripts/cluster/vagrant-box-pin.py" preflight --provider "${box_provider}"; then
  log_error "Vagrant box catalog does not match the pinned SHA-256 — refusing to download (docs/upstream-artifact-verification.md, D-UPS-13)"
  exit 1
fi

log_info "1/5 Launching Vagrant VMs (Provider: ${VAGRANT_PROVIDER:-vmware_desktop})..."
MASTER_MEMORY="${MASTER_MEMORY}" MASTER_CPUS="${MASTER_CPUS}" WORKER_MEMORY="${WORKER_MEMORY}" WORKER_CPUS="${WORKER_CPUS}" vagrant up --provider="${VAGRANT_PROVIDER:-vmware_desktop}"

if [[ -n "${KUBE_READY_BOX_EVIDENCE_FILE:-}" && -f "${KUBE_READY_BOX_EVIDENCE_FILE}" ]]; then
  if ! python3 -c "
import json, sys
try:
    with open(sys.argv[1], encoding='utf-8') as f:
        data = json.load(f)
except (OSError, json.JSONDecodeError) as exc:
    print(f'  - unreadable/invalid JSON: {exc}')
    sys.exit(1)
if data.get('ready') is not True:
    findings = data.get('findings') or ['no findings[] provided']
    for item in findings:
        print(f'  - {item}')
    sys.exit(1)
" "${KUBE_READY_BOX_EVIDENCE_FILE}"; then
    log_warn "kube-ready-box readiness evidence reports not-ready (or malformed) — continuing anyway, see docs/cross-oss-integration-contracts.md"
  else
    log_info "kube-ready-box readiness evidence: ready=true"
  fi
else
  log_info "kube-ready-box readiness evidence not configured — skipping (see docs/cross-oss-integration-contracts.md)"
fi

log_info "2/5 Running Node Preparation & K8s Initialization..."
vagrant ssh master-1 -c "sudo BELUGA_TIME_ENV=vagrant bash /vagrant/scripts/cluster/01-node-prep.sh && sudo bash /vagrant/scripts/cluster/02-k8s-init.sh"
for worker in worker-1 worker-2 worker-3; do
  vagrant ssh "${worker}" -c "sudo BELUGA_TIME_ENV=vagrant bash /vagrant/scripts/cluster/01-node-prep.sh && sudo bash /vagrant/scripts/cluster/02-k8s-init.sh"
done

log_info "3/5 Installing CNI (Cilium) & LoadBalancer (MetalLB)..."
vagrant ssh master-1 -c "sudo bash /vagrant/scripts/cluster/03-cni-metallb.sh"
# D-DNS-HA-1 / D-CP-SOFT-1: after k3s and Cilium are ready, apply CoreDNS replicas and soft taint.
# Run on master-1 with k3s's own admin kubeconfig, independent of any host kubeconfig state. The
# bootstrap also writes /vagrant/.kube/config, but that copy can hold a stale CA from an earlier cluster.
vagrant ssh master-1 -c "sudo KUBECONFIG=/etc/rancher/k3s/k3s.yaml COREDNS_HA_ENABLE=1 bash /vagrant/scripts/cluster/apply-coredns-ha.sh"

log_info "4/5 Configuring Local DNS Infrastructure (dnsmasq & worker DNS)..."
vagrant ssh master-1 -c "sudo bash /vagrant/scripts/cluster/10-dnsmasq.sh"
for worker in worker-1 worker-2 worker-3; do
  vagrant ssh "${worker}" -c "sudo bash /vagrant/scripts/cluster/10-worker-dns.sh"
done

log_info "5/5 Bootstrapping ArgoCD & GitOps Applications..."
vagrant ssh master-1 -c "sudo ENABLE_OPENMETADATA=${ENABLE_OPENMETADATA:-false} TRINO_WORKER_ENABLED=${TRINO_WORKER_ENABLED:-false} bash /vagrant/scripts/gitops/01-argocd-bootstrap.sh"

log_success "=========================================================="
log_success " Beluga Data Platform Provisioning Complete!"
log_success " Host DNS Setup Options (Choose one for macOS / Host):"
log_success "  Option A (Recommended for macOS): /etc/resolver configuration"
log_success "    sudo mkdir -p /etc/resolver"
log_success "    echo 'nameserver 192.168.77.10' | sudo tee /etc/resolver/local.beluga.internal"
log_success "  Option B: /etc/hosts entry (Modular block management)
    bash scripts/hosts.sh --apply
    (또는 ON/OFF 토글: bash scripts/hosts.sh --on / --off)"
log_success ""
log_success " Access URLs (via *.local.beluga.internal on unified HTTPS port 443; HTTP 80 redirects to HTTPS):"
log_success " - Trino UI:       https://trino.local.beluga.internal"
log_success " - Airflow UI:     https://airflow.local.beluga.internal"
log_success " - Superset UI:    https://superset.local.beluga.internal"
log_success " - Lakekeeper:     https://catalog.local.beluga.internal"
log_success " - SeaweedFS S3:   https://s3.local.beluga.internal"
log_success " - ArgoCD UI:      https://argocd.local.beluga.internal"
log_success " - Keycloak SSO:   https://sso.local.beluga.internal"
log_success " - Metadata:       https://metadata.local.beluga.internal"
log_success "=========================================================="


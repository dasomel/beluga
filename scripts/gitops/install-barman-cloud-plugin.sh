#!/usr/bin/env bash
# D-BCP-1 (#5): install the CNPG Barman Cloud Plugin on a cluster that was bootstrapped before the
# bootstrap installed it. Run this BEFORE syncing a chart revision that uses the plugin: the ObjectStore
# CRD and the plugin service must exist first, or the beluga-platform sync fails on the unknown kind.
# Idempotent. It touches only cnpg-system (plugin Deployment, Service, RBAC, certificates, the
# ObjectStore CRD); it does not restart CNPG or any PostgreSQL pod.
#
# Usage: KUBECONFIG=<isolated kubeconfig> bash scripts/gitops/install-barman-cloud-plugin.sh
# KUBECONFIG is required: on a shared machine the default ~/.kube/config current-context can
# point at another cluster (AGENTS.md, isolated kubeconfig rule).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/verified-fetch.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/barman-cloud-plugin.sh"

if [[ -z "${KUBECONFIG:-}" ]]; then
  log_error "KUBECONFIG is not set. Refusing to use the shared default kubeconfig; export an isolated one first (AGENTS.md: 'kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml')."
  exit 2
fi
if ! context="$(kubectl config current-context 2>/dev/null)" || [[ -z "${context}" ]]; then
  log_error "KUBECONFIG=${KUBECONFIG} has no current context."
  exit 2
fi
server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null || true)"
log_info "Target cluster: context=${context} server=${server:-unknown} (KUBECONFIG=${KUBECONFIG})"

operator_image="$(kubectl -n cnpg-system get deployment cnpg-controller-manager -o jsonpath='{.spec.template.spec.containers[0].image}')"
case "${operator_image}" in
  *:1.30.*|*:1.3[1-9].*) ;;
  *) log_error "CNPG operator image ${operator_image:-<none>} is not 1.30 or newer; the plugin requires CNPG >= 1.30."; exit 1 ;;
esac
if ! kubectl get crd certificates.cert-manager.io >/dev/null 2>&1; then
  log_error "cert-manager is not installed; the plugin manifest needs it for its mTLS certificates."
  exit 1
fi

install_barman_cloud_plugin
log_success "Barman Cloud Plugin ${BARMAN_CLOUD_PLUGIN_VERSION} is installed and ready in cnpg-system."

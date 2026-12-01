#!/usr/bin/env bash
# D-BCP-1 (#5): install the CloudNativePG Barman Cloud Plugin, the replacement for CNPG's in-tree Barman
# Cloud backup support (deprecated, removed in a coming CNPG release). Like the CNPG operator itself it is
# installed by the bootstrap, not by ArgoCD: it lives in cnpg-system next to the operator, and the
# ObjectStore CRD must exist before the charts that use it are synced.
# The upstream manifest is fetched with fetch_verified (SHA-256 in configs/upstream-artifacts.sha256),
# then the overlay in scripts/gitops/barman-cloud-plugin/ pins both images by digest and bounds the
# plugin pod. Requires cert-manager (the manifest issues the plugin's mTLS certificates) and CNPG >= 1.30.
# Cost: bootstrap-owned objects without ArgoCD self-heal. Escape hatch: delete the plugin Deployment;
# Clusters that reference the plugin then stop archiving until it is back.
#
# Requires logging.sh and verified-fetch.sh to be sourced first.

BARMAN_CLOUD_PLUGIN_VERSION="v0.16.0"
BARMAN_CLOUD_PLUGIN_MANIFEST_URL="https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/${BARMAN_CLOUD_PLUGIN_VERSION}/manifest.yaml"
BARMAN_CLOUD_PLUGIN_OVERLAY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../gitops/barman-cloud-plugin" && pwd)"

# install_barman_cloud_plugin: idempotent; returns non-zero on any failure (fail closed).
install_barman_cloud_plugin() {
  local work rc=0
  work="$(mktemp -d)" || return 1
  cp "${BARMAN_CLOUD_PLUGIN_OVERLAY_DIR}"/*.yaml "${work}/" || { rm -rf "${work}"; return 1; }
  if ! fetch_verified "${BARMAN_CLOUD_PLUGIN_MANIFEST_URL}" "${work}/manifest.yaml"; then
    rm -rf "${work}"
    return 1
  fi
  log_info "Applying Barman Cloud Plugin ${BARMAN_CLOUD_PLUGIN_VERSION} (digest-pinned overlay)..."
  kubectl apply --server-side -k "${work}" || rc=$?
  rm -rf "${work}"
  [[ ${rc} -eq 0 ]] || return "${rc}"
  kubectl -n cnpg-system rollout status deployment/barman-cloud --timeout=180s
}

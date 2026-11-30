#!/usr/bin/env bash
# D-ES-LR-3 (#408): apply the infrastructure-namespace ephemeral-storage LimitRanges to a cluster
# that was installed before the bootstrap applied them. Idempotent. It creates or updates only
# the LimitRange objects in namespaces that already exist; it never creates a namespace and
# never restarts a pod. Running pods keep their admitted spec, so follow the restart order in
# docs/ephemeral-storage-bounds.md afterwards.
#
# Usage: KUBECONFIG=<isolated kubeconfig> bash scripts/gitops/apply-infra-limitranges.sh
# KUBECONFIG is required: on a shared machine the default ~/.kube/config current-context can
# point at another cluster (AGENTS.md, isolated kubeconfig rule).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/limitrange.sh"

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

for entry in "${BELUGA_INFRA_LIMITRANGES[@]}"; do
  ns="${entry%% *}"
  if kubectl get namespace "${ns}" >/dev/null 2>&1; then
    apply_infra_limitrange "${ns}"
  else
    log_warn "Namespace ${ns} does not exist on this cluster; skipping its LimitRange"
  fi
done

log_success "Infrastructure LimitRanges applied. Existing pods take the defaults at their next replacement."

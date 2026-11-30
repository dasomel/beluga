#!/usr/bin/env bash
# D-ES-LR-3 (#408): apply the infrastructure-namespace ephemeral-storage LimitRanges to a cluster
# that was installed before the bootstrap applied them. Idempotent. It creates or updates only
# the LimitRange objects in namespaces that already exist; it never creates a namespace and
# never restarts a pod. Running pods keep their admitted spec, so follow the restart order in
# docs/ephemeral-storage-bounds.md afterwards.
#
# Usage: KUBECONFIG=<isolated kubeconfig> bash scripts/gitops/apply-infra-limitranges.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/limitrange.sh"

for entry in "${BELUGA_INFRA_LIMITRANGES[@]}"; do
  ns="${entry%% *}"
  if kubectl get namespace "${ns}" >/dev/null 2>&1; then
    apply_infra_limitrange "${ns}"
  else
    log_warn "Namespace ${ns} does not exist on this cluster; skipping its LimitRange"
  fi
done

log_success "Infrastructure LimitRanges applied. Existing pods take the defaults at their next replacement."

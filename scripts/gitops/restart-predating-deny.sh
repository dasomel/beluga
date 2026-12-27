#!/usr/bin/env bash
# D-NP-RESTART-1 (#737): restart, in the runbook order and one at a time, only the workloads of a namespace whose
# Running pods started before its default-deny-all NetworkPolicy, so their start-up connections run under the deny
# (what tests/43-cert-manager-netpol.sh and tests/44-argocd-netpol.sh check). Idempotent: a second run restarts
# nothing. The bootstrap (scripts/gitops/01-argocd-bootstrap.sh) runs the same function after it applies
# beluga-platform; this is the operator entry point for an existing cluster (the runbooks' "Rollout and restart
# order" step). Logic and the ordered lists: scripts/common/deny-restart.sh.
#
# Usage: KUBECONFIG=<isolated kubeconfig> bash scripts/gitops/restart-predating-deny.sh <cert-manager|argocd|streaming>...
#   Namespaces run in the order given; cert-manager before argocd (the argocd restart needs no cert-manager write,
#   but a failed webhook restart is easier to see before the GitOps controller moves).
# Env: DENY_WAIT_SECONDS (120), DENY_ROLLOUT_TIMEOUT_SECONDS (180), DENY_SETTLE_SECONDS (10), DENY_POLL_INTERVAL (5).
# KUBECONFIG is required: on a shared machine the default ~/.kube/config current-context can point at another
# cluster (AGENTS.md, isolated kubeconfig rule). This script never writes any kubeconfig.
# Exit: 0 all listed workloads run post-deny pods; 1 a timeout or kubectl failure; 2 usage or kubeconfig error.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/deny-restart.sh"

if (( $# == 0 )); then
  log_error "usage: $(basename "$0") <cert-manager|argocd|streaming>..."
  exit 2
fi
for ns in "$@"; do
  if ! deny_restart_order "${ns}" >/dev/null; then
    log_error "unknown namespace '${ns}' (known: cert-manager, argocd, streaming)"
    exit 2
  fi
done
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

for ns in "$@"; do
  restart_predating_deny "${ns}" || exit 1
done

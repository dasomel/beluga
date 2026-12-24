#!/usr/bin/env bash
# LIVE ONLY, read-only (Issue #47): compares the internal CA in Secret cert-manager/beluga-internal-ca-secret
# (tls.crt and ca.crt by jsonpath only; tls.key is never read) with every ConfigMap beluga-internal-ca
# and with argocd-cm oidc.config rootCA, and requires the container that reads the CA in every long-running
# consumer pod (init truststore builder or main container) to have started after the CA's notBefore. Missing or unreadable objects fail. No opt-in: nothing is written or restarted.
# Not covered: a container started after the renewal but before the ConfigMap refresh (restart after refresh).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 52] internal CA trust freshness (read-only)..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/33 and 50: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
if python3 "${SCRIPT_DIR}/../scripts/ops/ca_trust_freshness.py"; then
  log_success "[TEST 52] every CA copy is current and every consumer read the CA after it was issued"
else
  log_error "[TEST 52] stale or unreadable CA trust (see FAIL lines; certificate-lifecycle.md 3.2)"
  exit 1
fi

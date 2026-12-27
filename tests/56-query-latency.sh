#!/usr/bin/env bash
# LIVE ONLY, read-only (Issue #23): latency of a few SELECTs as beluga-analyst through the gateway,
# judged against configs/query-latency-thresholds.json by scripts/ops/query_latency_live.py. A
# regression bound for the Vagrant lab profile, not an SLO. Sequential queries, about one minute.
# Exit 0 pass, 1 limit exceeded or query failed, 2 cannot measure.
# Optional: BASE_DOMAIN, BELUGA_GATEWAY_IP.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 56] query latency bounds (read-only)..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/51: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw \
  > "${CHECK_DIR}/kubeconfig" || { log_error "[TEST 56] cannot read the kubeconfig"; exit 2; }
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
python3 "${SCRIPT_DIR}/../scripts/ops/query_latency_live.py"
log_success "[TEST 56] query latency within limits"

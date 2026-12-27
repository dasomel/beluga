#!/usr/bin/env bash
# LIVE ONLY, read-only (#9, #35, #44, ADR-0016): the central log store holds a recent record of each audit source
# (OPA decision logs, APISIX access log, Lakekeeper audit events, Keycloak events), no APISIX error-log record,
# a collector is Ready on every node and retention is 90d. Prints counts and timestamps, never log lines.
# A source with no activity in the window FAILS: run tests/54 first, or widen LOG_STORE_WINDOW (default 24h).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 55] central audit log store (read-only)..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/54: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
python3 "${SCRIPT_DIR}/../scripts/ops/log_store_check.py"
log_success "[TEST 55] central audit log store verified"

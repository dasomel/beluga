#!/usr/bin/env bash
# LIVE ONLY (#9, #35, #44, ADR-0016): after one beluga-analyst login and one read-only query through the gateway,
# the central log store must hold a newer record of each audit source (OPA decision logs, APISIX access log,
# Lakekeeper audit events, a successful Keycloak LOGIN), no APISIX error-log record, a collector Ready on every
# node and 90d retention. Changes nothing in the cluster. Prints counts and timestamps, never log lines.
# Vagrant: export BELUGA_GATEWAY_IP=192.168.77.200. LOG_STORE_WAIT (default 90s) bounds the wait for records.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 55] central audit log store ..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/54: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
python3 "${SCRIPT_DIR}/../scripts/ops/log_store_check.py"
log_success "[TEST 55] central audit log store verified"

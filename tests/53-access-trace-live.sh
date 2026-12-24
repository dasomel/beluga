#!/usr/bin/env bash
# LIVE ONLY, read-only (Issue #9): one allowed and one denied Trino query as beluga-analyst, traced
# across the Keycloak login event (psql, BEGIN READ ONLY), the Trino query id, OPA decision logs and
# the APISIX access log; Lakekeeper audit events are time-window context only, not linked to the user.
# A missing link, a restarted pod or a rotated log FAILS. The report (ids, user, group, action,
# resource, result, time) is printed by scripts/ops/access_trace_live.py; raw logs and secrets stay
# in its memory. Optional: BASE_DOMAIN, BELUGA_GATEWAY_IP, TRACE_LOG_WAIT (seconds, default 20).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 53] access trace across Keycloak, Trino, OPA and APISIX (read-only)..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/51: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
python3 "${SCRIPT_DIR}/../scripts/ops/access_trace_live.py"
log_success "[TEST 53] access trace complete"

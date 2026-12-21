#!/usr/bin/env bash
# LIVE ONLY, read-only (Issue #82): reconcile shop-cdc public.orders keys (psql exec on the CNPG
# primary inside BEGIN READ ONLY) with iceberg.lake.orders keys (Trino as beluga-analyst through
# the gateway) and judge one cdc run record with scripts/intake_reconcile.py.
# Exit codes pass through: 0 matched, 1 any other verdict (pending included), 2 cannot judge.
# No opt-in: nothing is written, restarted or deleted.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
log_info "[TEST 50] intake live reconciliation: shop-cdc public.orders vs iceberg.lake.orders..."
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
# Same isolation as tests/33: copy even an explicitly supplied config before accessing the cluster.
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
export PYTHONPATH="${SCRIPT_DIR}/../scripts/common${PYTHONPATH:+:${PYTHONPATH}}"
rc=0
python3 "${SCRIPT_DIR}/../scripts/ops/intake_reconcile_live.py" || rc=$?
if [[ "${rc}" -eq 0 ]]; then
  log_success "[TEST 50] matched: iceberg.lake.orders keys equal the source keys"
else
  log_error "[TEST 50] not matched (exit ${rc}: 1 = verdict other than matched, 2 = cannot judge)"
fi
exit "${rc}"

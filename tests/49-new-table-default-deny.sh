#!/usr/bin/env bash
# LIVE ONLY, mutating (issue #8): "Analyst access to sensitive data cannot be reintroduced by a new
# table without an explicit policy." svc-dbt (transformers, schema-wide CreateTable/Insert/Select/Drop
# on silver_shop) creates one uniquely named scratch table in iceberg.silver_shop, proves it can read
# it (positive control), then beluga-analyst, beluga-engineer and beluga-admin must each get Access
# Denied (PERMISSION_DENIED naming the table) because policies/catalog.yaml does not declare it.
# The EXIT trap drops the scratch table as svc-dbt and verifies it is gone.
#
# D-PII-7: explicit opt-in like the other lake-writing tests (33, 34): it writes to the dbt-owned
# silver_shop schema and needs that schema to exist (created by a dbt_shop_medallion run).
# Cost: not on the default release path; escape hatch: NEW_TABLE_DENY=1.
# Logic and secret handling: scripts/ops/new_table_deny_probe.py (secrets never on argv).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
if [[ "${NEW_TABLE_DENY:-}" != "1" ]]; then
  log_warn "SKIP: set NEW_TABLE_DENY=1 to create, probe and drop one scratch table in iceberg.silver_shop"
  exit 0
fi
export BASE_DOMAIN="${BASE_DOMAIN:-local.beluga.internal}"
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
PROBE_PY="${SCRIPT_DIR}/../scripts/ops/new_table_deny_probe.py"
# Unique per run: epoch seconds + 8 random hex digits; the probe refuses any other name shape.
PROBE_TABLE="zz_probe_new_table_$(date +%s)_$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
PROBE_MARKER="${CHECK_DIR}/create-attempted"
export PROBE_TABLE PROBE_MARKER
CHILD_PID=""
cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  if [[ -n "${CHILD_PID}" ]]; then
    wait "${CHILD_PID}" 2>/dev/null || true
  fi
  # Drop only what this run attempted to create (the marker is written before CREATE TABLE).
  if [[ -f "${PROBE_MARKER}" ]]; then
    if python3 "${PROBE_PY}" drop; then
      log_success "scratch table iceberg.silver_shop.${PROBE_TABLE} dropped"
    else
      log_error "MANUAL CLEANUP REQUIRED: iceberg.silver_shop.${PROBE_TABLE} may still exist; drop it as svc-dbt"
      rc=1
    fi
  fi
  rm -rf "${CHECK_DIR}"
  exit "${rc}"
}
terminate() {
  if [[ -n "${CHILD_PID}" ]]; then
    kill -TERM "${CHILD_PID}" 2>/dev/null || true
  fi
  exit 143
}
trap cleanup EXIT
trap terminate TERM INT
# Isolate even an explicitly supplied kubeconfig (shared-machine rule, AGENTS.md).
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten --raw > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
export PYTHONPATH="${SCRIPT_DIR}/../scripts/common${PYTHONPATH:+:${PYTHONPATH}}"
log_info "[TEST 49] LIVE new-table default deny: iceberg.silver_shop.${PROBE_TABLE}..."
python3 "${PROBE_PY}" run &
CHILD_PID=$!
wait "${CHILD_PID}"
CHILD_PID=""
log_success "[TEST 49] undeclared new table is denied to analyst, engineer and admin."

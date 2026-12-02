#!/usr/bin/env bash
# Beluga Complete Test Suite Runner

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

log_info "=========================================================="
log_info " Running Beluga Data Platform Test Suite"
log_info "=========================================================="

bash "${SCRIPT_DIR}/01-cluster-health.sh"
bash "${SCRIPT_DIR}/02-ingest-cdc.sh"
bash "${SCRIPT_DIR}/03-stream-iceberg.sh"
bash "${SCRIPT_DIR}/04-trino-query.sh"
bash "${SCRIPT_DIR}/05-airflow-dag.sh"
bash "${SCRIPT_DIR}/06-authz-defaults.sh"
bash "${SCRIPT_DIR}/07-trino-authz-live.sh"
bash "${SCRIPT_DIR}/08-apisix-admin-restrict.sh"
bash "${SCRIPT_DIR}/09-seaweedfs-authz-live.sh"
bash "${SCRIPT_DIR}/10-tls-identity-boundary.sh"
bash "${SCRIPT_DIR}/11-identity-plaintext-preflight.sh"
bash "${SCRIPT_DIR}/12-gateway-route-consistency.sh"
bash "${SCRIPT_DIR}/13-flink-sql-idempotent.sh"
bash "${SCRIPT_DIR}/14-policy-compiler-seam.sh"
bash "${SCRIPT_DIR}/15-lakekeeper-authz-render.sh"
bash "${SCRIPT_DIR}/16-lakehouse-netpol.sh"
bash "${SCRIPT_DIR}/17-flink-signer-token-exchange-render.sh"
bash "${SCRIPT_DIR}/18-profile-validation.sh"
bash "${SCRIPT_DIR}/19-kakao-overlay-static.sh"
bash "${SCRIPT_DIR}/20-gateway-sso.sh"
bash "${SCRIPT_DIR}/21-openmetadata-auth-render.sh"
bash "${SCRIPT_DIR}/22-sso-login-e2e.sh"
bash "${SCRIPT_DIR}/23-manager-audit-db.sh"
bash "${SCRIPT_DIR}/24-manager-sso-change.sh"
bash "${SCRIPT_DIR}/25-manager-sso-github.sh"
bash "${SCRIPT_DIR}/26-profile-gitops-static.sh"
bash "${SCRIPT_DIR}/27-dbt-medallion.sh"
bash "${SCRIPT_DIR}/28-iceberg-maintenance.sh"
bash "${SCRIPT_DIR}/29-cdc-slot-wal-retention.sh"
bash "${SCRIPT_DIR}/30-manager-lakekeeper-assets.sh"
bash "${SCRIPT_DIR}/31-alerting-pipeline.sh"
bash "${SCRIPT_DIR}/32-node-clock-sanity.sh"
bash "${SCRIPT_DIR}/33-pipeline-e2e.sh"
bash "${SCRIPT_DIR}/34-postgres-restore-verify.sh"
bash "${SCRIPT_DIR}/35-postgres-backup-copy-verify.sh"
bash "${SCRIPT_DIR}/36-cluster-dns-upstream.sh"


log_success "=========================================================="
log_success " All Beluga E2E Test Suite Executed Successfully!"
log_success "=========================================================="

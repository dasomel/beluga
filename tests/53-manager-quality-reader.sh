#!/usr/bin/env bash
# LIVE, read-only (ADR-0015 D-DQC-2): the Manager's quality reader can select gold_shop.dbt_run_audit and nothing
# else. The queries run in the Manager pod, so this also proves its Keycloak and Trino network path. What a user
# sees through the gateway is checked by tests/30-manager-lakekeeper-assets.sh.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
CHECK_DIR="$(mktemp -d)"
trap 'rm -rf "${CHECK_DIR}"' EXIT
(umask 077 && kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig")
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

enabled="$(kubectl -n platform-system get deployment manager-domain-api \
  -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="BELUGA_DBT_QUALITY_ENABLED")].value}')"
if [[ "${enabled}" != "true" ]]; then
  log_warn "SKIP: managerQualityReader.enabled is false, the identity is not deployed"
  exit 0
fi
log_info "[TEST 53] Manager quality reader: one readable table..."
# The secret stays in the pod: it is read from the container's environment and never printed.
kubectl -n platform-system exec deployment/manager-domain-api -- node -e '
const AUDIT = "iceberg.gold_shop.dbt_run_audit";
const DENIED = [
  "SELECT 1 FROM iceberg.gold_shop.daily_revenue LIMIT 1", "SELECT 1 FROM iceberg.silver_shop.orders LIMIT 1",
  "SELECT 1 FROM iceberg.lake.orders LIMIT 1", "SELECT 1 FROM iceberg.lake.customers LIMIT 1",
  "SELECT 1 FROM iceberg.lake.events_enriched LIMIT 1", "SELECT 1 FROM iceberg.information_schema.tables LIMIT 1",
  "SHOW TABLES FROM iceberg.gold_shop", "DELETE FROM " + AUDIT + " WHERE false",
];
(async () => {
  const env = process.env;
  const signal = () => AbortSignal.timeout(30000);
  const token = await fetch(env.BELUGA_DBT_QUALITY_TOKEN_ENDPOINT, { method: "POST", redirect: "error", signal: signal(),
    body: new URLSearchParams({ grant_type: "client_credentials", scope: "openid",
      client_id: env.BELUGA_DBT_QUALITY_CLIENT_ID, client_secret: env.BELUGA_DBT_QUALITY_CLIENT_SECRET }) });
  if (!token.ok) throw new Error("token exchange failed: HTTP " + token.status);
  const headers = { Authorization: "Bearer " + (await token.json()).access_token };
  const query = async (sql) => {
    let response = await fetch(env.BELUGA_DBT_QUALITY_BASE_URL + "/v1/statement", { method: "POST", body: sql, headers, redirect: "error", signal: signal() });
    const rows = [];
    for (let page = 0; page < 1000; page++) {
      if (!response.ok) throw new Error("Trino HTTP " + response.status);
      const body = await response.json();
      if (body.error) return { error: body.error.errorName };
      rows.push(...(body.data ?? []));
      if (!body.nextUri) return { rows };
      response = await fetch(env.BELUGA_DBT_QUALITY_BASE_URL + new URL(body.nextUri).pathname, { headers, redirect: "error", signal: signal() });
    }
    throw new Error("too many pages");
  };
  const user = await query("SELECT current_user");
  if (user.rows?.[0]?.[0] !== "svc-manager-quality-reader") throw new Error("unexpected Trino user: " + JSON.stringify(user));
  const audit = await query("SELECT count(*) FROM " + AUDIT);
  if (!(audit.rows?.[0]?.[0] > 0)) throw new Error("audit table not readable or empty: " + JSON.stringify(audit));
  console.log("PASS: svc-manager-quality-reader reads " + AUDIT + " (" + audit.rows[0][0] + " rows)");
  for (const sql of DENIED) {
    const result = await query(sql);
    if (result.error !== "PERMISSION_DENIED") throw new Error("expected PERMISSION_DENIED for: " + sql + "; got " + JSON.stringify(result));
    console.log("PASS: denied: " + sql);
  }
})().catch((error) => { console.error("FAIL: " + error.message); process.exit(1); });'
log_success "Manager quality reader checks passed."

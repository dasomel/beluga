#!/usr/bin/env bash
# LIVE, creates and deletes a throwaway restore target (D-DR-1, issue #5).
#
# Recovers a scratch CNPG Cluster from the postgres-main object-store backups (base backup +
# archived WAL) into its own namespace, checks every database's schema and the shop data against
# the running primary, records the restore time (RTO evidence) and the recovery-point lag (RPO
# evidence), and always deletes what it created.
#
# Never touches postgres-main, its backups, its ScheduledBackup or any object in a production
# namespace: it only reads them. The restore target has no `backup` section, so it cannot write to
# the backup bucket. Its pods reach SeaweedFS through the chart's seaweedfs-restore-drill-ingress.
#
# Env: RESTORE_TIMEOUT_SECONDS (default 1200), RPO_MAX_SECONDS (default 900, three times the
#      5-minute archive_timeout), MAX_NODE_MEM_PERCENT (default 80).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

# Same isolation as the other live tests: never trust the shared current-context.
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

SOURCE_NS=database
SOURCE=postgres-main
# Names come from the chart values, which also render the matching S3 ingress allowance.
VALUES="${SCRIPT_DIR}/../gitops/charts/beluga-data/values.yaml"
DRILL_NS="$(awk '/^  restoreDrill:/{f=1;next} f&&/^    namespace:/{print $2;exit}' "${VALUES}")"
DRILL="$(awk '/^  restoreDrill:/{f=1;next} f&&/^    clusterName:/{print $2;exit}' "${VALUES}")"
TIMEOUT="${RESTORE_TIMEOUT_SECONDS:-1200}"
RPO_MAX="${RPO_MAX_SECONDS:-900}"
MEM_MAX="${MAX_NODE_MEM_PERCENT:-80}"
CREATED=no

cleanup() {
  local rc=$?
  set +e
  if [[ "${CREATED}" == yes ]]; then
    log_info "Cleanup: deleting namespace ${DRILL_NS} (restore target, its PVC and copied Secret)..."
    kubectl --request-timeout=30s delete namespace "${DRILL_NS}" --wait=true --timeout=300s >/dev/null 2>&1
    if kubectl --request-timeout=30s get namespace "${DRILL_NS}" >/dev/null 2>&1; then
      log_error "Cleanup incomplete: namespace ${DRILL_NS} still exists; delete it by hand."
      rc=1
    elif kubectl --request-timeout=30s get pv -o jsonpath='{range .items[*]}{.spec.claimRef.namespace}{"\n"}{end}' | grep -qx "${DRILL_NS}"; then
      log_warn "A PersistentVolume still references ${DRILL_NS}; local-path deletes it asynchronously."
    else
      log_info "Cleanup done: namespace ${DRILL_NS} and its volume are gone."
    fi
  fi
  rm -rf "${CHECK_DIR}"
  exit "${rc}"
}
trap cleanup EXIT

log_info "[TEST 34] LIVE PostgreSQL restore drill: ${SOURCE_NS}/${SOURCE} backups -> ${DRILL_NS}/${DRILL}"

# --- Safety by construction -------------------------------------------------------------------
[[ -n "${DRILL_NS}" && -n "${DRILL}" ]] || { log_error "cnpg.restoreDrill names not found in ${VALUES}"; exit 1; }
if [[ "${DRILL_NS}" == "${SOURCE_NS}" || "${DRILL}" == "${SOURCE}" ]]; then
  log_error "Refusing: the restore target must not reuse the production namespace or cluster name."
  exit 1
fi
if kubectl --request-timeout=30s get namespace "${DRILL_NS}" >/dev/null 2>&1; then
  log_error "Refusing: namespace ${DRILL_NS} already exists (a previous drill or something else). Inspect and delete it first."
  exit 1
fi
if ! kubectl --request-timeout=30s -n storage get networkpolicy seaweedfs-restore-drill-ingress >/dev/null 2>&1; then
  log_error "NetworkPolicy storage/seaweedfs-restore-drill-ingress is missing; the drill could not reach the backups (cnpg.restoreDrill.enabled)."
  exit 1
fi

# Node memory guard: a recovery instance must not push a node into System OOM (2026-11-30, #516).
if ! kubectl top nodes --no-headers > "${CHECK_DIR}/top" 2>/dev/null; then
  log_error "kubectl top nodes failed; refusing to start without a memory reading."
  exit 1
fi
if awk -v max="${MEM_MAX}" '{gsub("%","",$5); if ($5+0 > max) {print; bad=1}} END{exit !bad}' "${CHECK_DIR}/top"; then
  log_error "A node is above ${MEM_MAX}% memory (line above); refusing to start the drill."
  exit 1
fi

# --- Read the source (read-only) ---------------------------------------------------------------
kubectl --request-timeout=30s -n "${SOURCE_NS}" get cluster.postgresql.cnpg.io "${SOURCE}" -o json > "${CHECK_DIR}/source.json"
PRIMARY="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["status"]["currentPrimary"])' "${CHECK_DIR}/source.json")"
python3 - "${CHECK_DIR}/source.json" <<'PY'
import json
import sys

status = json.load(open(sys.argv[1]))["status"]
conditions = {c["type"]: c["status"] for c in status.get("conditions", [])}
print(f"source: lastSuccessfulBackup={status.get('lastSuccessfulBackup')} "
      f"firstRecoverabilityPoint={status.get('firstRecoverabilityPoint')} "
      f"ContinuousArchiving={conditions.get('ContinuousArchiving')}")
if not status.get("firstRecoverabilityPoint"):
    sys.exit("source has no recoverability point (no completed base backup)")
if conditions.get("ContinuousArchiving") != "True":
    sys.exit("source WAL archiving is not working; a restore would stop at the last archived WAL")
PY

psql_source() {  # psql_source <db> <sql>
  kubectl --request-timeout=60s -n "${SOURCE_NS}" exec "${PRIMARY}" -c postgres -- psql -U postgres -d "$1" -AtXc "$2"
}
psql_drill() {
  kubectl --request-timeout=60s -n "${DRILL_NS}" exec "${DRILL}-1" -c postgres -- psql -U postgres -d "$1" -AtXc "$2"
}
TABLES_SQL="select table_schema||'.'||table_name from information_schema.tables where table_schema not in ('pg_catalog','information_schema') order by 1"

DATABASES="$(psql_source postgres "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1")"
T0="$(psql_source postgres "select extract(epoch from now())::bigint")"
for db in ${DATABASES}; do
  psql_source "${db}" "${TABLES_SQL}" > "${CHECK_DIR}/source-${db}.tables"
done
SRC_ORDERS="$(psql_source shop "select count(*)||' '||coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders")"
log_info "Source at T0=$(date -u -r "${T0}" +%FT%TZ 2>/dev/null || date -u -d "@${T0}" +%FT%TZ): databases: $(echo "${DATABASES}" | tr '\n' ' ')| shop.orders rows/max(updated_at epoch): ${SRC_ORDERS}"

# --- Create the restore target ------------------------------------------------------------------
kubectl --request-timeout=30s create namespace "${DRILL_NS}" >/dev/null
CREATED=yes
# Copy the backup credential without printing it.
kubectl --request-timeout=30s -n "${SOURCE_NS}" get secret postgres-backup-s3-credential -o json |
  python3 -c '
import json, sys
s = json.load(sys.stdin)
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": s.get("type", "Opaque"),
                  "metadata": {"name": "postgres-backup-s3-credential", "namespace": sys.argv[1]},
                  "data": s["data"]}))' "${DRILL_NS}" |
  kubectl --request-timeout=30s apply -f - >/dev/null

python3 - "${CHECK_DIR}/source.json" "${DRILL_NS}" "${DRILL}" > "${CHECK_DIR}/drill.json" <<'PY'
import json
import sys

source = json.load(open(sys.argv[1]))
spec = source["spec"]
store = spec["backup"]["barmanObjectStore"]
drill = {
    "apiVersion": "postgresql.cnpg.io/v1",
    "kind": "Cluster",
    "metadata": {"name": sys.argv[3], "namespace": sys.argv[2],
                 "labels": {"app.kubernetes.io/part-of": "beluga-restore-drill"}},
    "spec": {
        "instances": 1,
        "imageName": spec["imageName"],
        # Recovery replays WAL as a hot standby, which needs these settings >= the source's.
        "postgresql": {"parameters": spec.get("postgresql", {}).get("parameters", {})},
        "storage": {"size": spec["storage"]["size"]},
        "resources": {"requests": {"memory": "256Mi", "cpu": "100m", "ephemeral-storage": "64Mi"},
                      "limits": {"memory": "1Gi", "cpu": "1000m", "ephemeral-storage": "1280Mi"}},
        # Never on the memory-tight control-plane node (#516).
        "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [
                {"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}]}]}}},
        "bootstrap": {"recovery": {"source": "origin"}},
        # Read-only use of the source's object store; no `backup` section, so nothing is written back.
        "externalClusters": [{"name": "origin", "barmanObjectStore": {
            "serverName": source["metadata"]["name"],
            "destinationPath": store["destinationPath"],
            "endpointURL": store["endpointURL"],
            "s3Credentials": store["s3Credentials"],
            "wal": {"maxParallel": 4}}}],
    },
}
print(json.dumps(drill))
PY
CREATE_TS="$(date +%s)"
kubectl --request-timeout=30s apply -f "${CHECK_DIR}/drill.json" >/dev/null
log_info "Restore target created; waiting up to ${TIMEOUT}s for it to become healthy..."

phase=""
while :; do
  phase="$(kubectl --request-timeout=30s -n "${DRILL_NS}" get cluster.postgresql.cnpg.io "${DRILL}" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
  [[ "${phase}" == "Cluster in healthy state" ]] && break
  if (( $(date +%s) - CREATE_TS > TIMEOUT )); then
    log_error "Restore did not become healthy within ${TIMEOUT}s (last phase: ${phase:-none})."
    kubectl -n "${DRILL_NS}" get pods -o wide || true
    kubectl -n "${DRILL_NS}" get events --sort-by=.lastTimestamp | tail -15 || true
    for pod in $(kubectl -n "${DRILL_NS}" get pods -o name 2>/dev/null); do
      kubectl -n "${DRILL_NS}" logs "${pod}" --all-containers --tail=20 2>/dev/null | cut -c1-300 || true
    done
    exit 1
  fi
  sleep 10
done
READY_TS="$(date +%s)"
RTO=$((READY_TS - CREATE_TS))
NODE="$(kubectl -n "${DRILL_NS}" get pod "${DRILL}-1" -o jsonpath='{.spec.nodeName}')"
log_info "Restore target healthy after ${RTO}s on ${NODE}."

# --- Verify --------------------------------------------------------------------------------------
fail=0
for db in ${DATABASES}; do
  if ! psql_drill "${db}" "${TABLES_SQL}" > "${CHECK_DIR}/drill-${db}.tables" 2>"${CHECK_DIR}/err"; then
    log_error "${db}: database missing or unreadable in the restore: $(head -c 200 "${CHECK_DIR}/err")"
    fail=1
    continue
  fi
  missing="$(comm -23 "${CHECK_DIR}/source-${db}.tables" "${CHECK_DIR}/drill-${db}.tables" | head -5 | tr '\n' ' ')"
  if [[ -n "${missing}" ]]; then
    log_error "${db}: tables present in the source but missing in the restore: ${missing}"
    fail=1
  else
    log_info "${db}: all $(wc -l < "${CHECK_DIR}/source-${db}.tables" | tr -d ' ') source tables present."
  fi
done

read -r DRILL_ROWS DRILL_MAX <<<"$(psql_drill shop "select count(*)||' '||coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders")"
DRILL_CUSTOMERS="$(psql_drill shop "select count(*) from public.customers")"
log_info "Restore shop: orders=${DRILL_ROWS} customers=${DRILL_CUSTOMERS} (source at T0: orders/max ${SRC_ORDERS})"
if (( DRILL_ROWS == 0 || DRILL_CUSTOMERS == 0 )); then
  log_error "shop.orders or shop.customers is empty in the restore."
  fail=1
fi
# RPO evidence: how far the newest restored write lags the source's clock at T0. Meaningful while
# the shop generator writes every few seconds (D-SHOP-15); otherwise it only bounds the lag.
RPO=$((T0 - DRILL_MAX))
if (( DRILL_MAX == 0 )); then
  log_warn "No updated_at in the restore; recovery-point lag not measurable."
elif (( RPO > RPO_MAX )); then
  log_error "Recovery-point lag ${RPO}s exceeds ${RPO_MAX}s."
  fail=1
fi

echo "RESULT restore_seconds=${RTO} recovery_point_lag_seconds=${RPO} node=${NODE} databases=$(echo "${DATABASES}" | wc -w | tr -d ' ') shop_orders=${DRILL_ROWS} shop_customers=${DRILL_CUSTOMERS}"
if (( fail )); then
  log_error "PostgreSQL restore drill FAILED."
  exit 1
fi
log_success "PostgreSQL restore drill passed: restored in ${RTO}s, recovery-point lag ${RPO}s."

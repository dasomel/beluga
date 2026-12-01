#!/usr/bin/env bash
# LIVE ONLY, mutating: explicit opt-in (RESTORE_DRILL=1), like test 33. Creates and deletes a
# throwaway restore target (D-DR-1, issue #5).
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
# It needs a worker node: the restore target avoids the control-plane node (#516), so it cannot
# run on a single-node cluster such as Colima.
#
# Env: RESTORE_DRILL=1 (required), RESTORE_TIMEOUT_SECONDS (default 1200), RPO_MAX_SECONDS
#      (default 900, three times the 5-minute archive_timeout), MAX_NODE_MEM_PERCENT (default 80).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

if [[ "${RESTORE_DRILL:-}" != "1" ]]; then
  log_warn "SKIP [TEST 34]: set RESTORE_DRILL=1 to create and delete a throwaway PostgreSQL restore target"
  exit 0
fi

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
# The restore can only reach the end of the archived WAL, so the recovery point is judged against
# the source's last archived WAL time (A0), not against "now": an idle source is not a failure.
A0="$(psql_source postgres "select coalesce(extract(epoch from last_archived_time)::bigint,0) from pg_stat_archiver")"
# Newest shop write already covered by archived WAL at A0 (a lower bound: later updates/deletes
# can only lower it). The restored data must reach it.
M0="$(psql_source shop "select coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders where updated_at <= to_timestamp(${A0})")"
# Newest shop write overall, and how many WAL segments the archiver is behind the current one
# (one is normal: the segment being written; archive_timeout closes it within 5 minutes).
N0="$(psql_source shop "select coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders")"
# WAL file name = timeline(8) + log(8) + segment(8) hex; with 16 MB segments, segment < 0x100.
SEGNO="('x'||substr(f,9,8))::bit(32)::bigint*256 + ('x'||substr(f,17,8))::bit(32)::bigint"
# last_archived_wal can also be a timeline history file (00000002.history) right after a timeline
# switch, or a backup label (<segment>.<offset>.backup). Only a name that starts with a 24-hex
# segment is used (its first 24 characters); otherwise the distance is unknown (-1) and only
# reported, instead of failing on a cast error.
wal_segments_behind() {
  psql_source postgres "select coalesce((select ${SEGNO} from (select pg_walfile_name(pg_current_wal_lsn()) f) c) - (select ${SEGNO} from (select left(last_archived_wal, 24) f from pg_stat_archiver where last_archived_wal ~ '^[0-9A-F]{24}') a), -1)"
}
BEHIND="$(wal_segments_behind)"
# Just after a segment switch the archiver can briefly read 2 behind while the previous segment is
# still being archived; read once more after a short wait before judging.
if (( BEHIND > 1 )); then
  sleep 15
  BEHIND="$(wal_segments_behind)"
fi
if (( BEHIND < 0 )); then
  log_warn "last archived WAL is not a segment name (timeline history or none); segments-behind not judged."
fi
log_info "Source at T0=${T0} (epoch): databases: $(echo "${DATABASES}" | tr '\n' ' ')| last archived WAL at ${A0} ($((T0 - A0))s before T0) | newest archived shop write ${M0}"
if (( A0 == 0 )); then
  log_error "pg_stat_archiver has no last_archived_time; WAL archiving has not produced a segment."
  exit 1
fi

# --- Create the restore target ------------------------------------------------------------------
kubectl --request-timeout=30s create namespace "${DRILL_NS}" >/dev/null
CREATED=yes
# Copy the backup credential without printing it, with `create` so no last-applied annotation keeps
# a second copy of the data. It is the read/write backup identity: the repo has no read-only one for
# this bucket (follow-up in docs/ha-dr-objectives.md); the restore target has no backup section.
kubectl --request-timeout=30s -n "${SOURCE_NS}" get secret postgres-backup-s3-credential -o json |
  python3 -c '
import json, sys
s = json.load(sys.stdin)
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": s.get("type", "Opaque"),
                  "metadata": {"name": "postgres-backup-s3-credential", "namespace": sys.argv[1]},
                  "data": s["data"]}))' "${DRILL_NS}" |
  kubectl --request-timeout=30s create -f - >/dev/null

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
  missing="$(comm -23 "${CHECK_DIR}/source-${db}.tables" "${CHECK_DIR}/drill-${db}.tables" | awk 'NR<=5' | tr '\n' ' ')"
  if [[ -n "${missing}" ]]; then
    log_error "${db}: tables present in the source but missing in the restore: ${missing}"
    fail=1
  else
    log_info "${db}: all $(wc -l < "${CHECK_DIR}/source-${db}.tables" | tr -d ' ') source tables present."
  fi
done

read -r DRILL_ROWS DRILL_MAX <<<"$(psql_drill shop "select count(*)||' '||coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders")"
log_info "Restore shop.orders: rows=${DRILL_ROWS} newest write=${DRILL_MAX} (epoch)"
if (( DRILL_ROWS == 0 )); then
  log_error "shop.orders is empty in the restore."
  fail=1
fi
# The restore must reach the archived point: the newest write archived at A0 is present.
if (( DRILL_MAX + 60 < M0 )); then
  log_error "Restore stops $((M0 - DRILL_MAX))s short of the source's archived WAL (newest archived write missing)."
  fail=1
fi
# shop.customers is insert-only (the generator never deletes customers), so its count as of the
# recovered point is exact on both sides: rows created at least 60 s before the newest restored write.
CUT=$((DRILL_MAX - 60))
SRC_CUST="$(psql_source shop "select count(*) from public.customers where created_at <= to_timestamp(${CUT})")"
DRILL_CUST="$(psql_drill shop "select count(*) from public.customers where created_at <= to_timestamp(${CUT})")"
if [[ "${SRC_CUST}" != "${DRILL_CUST}" || "${DRILL_CUST}" == 0 ]]; then
  log_error "shop.customers created before the recovered point: source ${SRC_CUST}, restore ${DRILL_CUST}."
  fail=1
else
  log_info "shop.customers created before the recovered point: ${DRILL_CUST} on both sides."
fi
# RPO evidence: data at risk is what was not yet archived. With writes newer than the last archive,
# ARCHIVE_AGE = T0 - A0 bounds the loss; on an idle source PostgreSQL does not switch WAL, so an old
# A0 is not a failure. OBSERVED (T0 minus the newest restored write) is reported, not judged.
ARCHIVE_AGE=$((T0 - A0))
OBSERVED=$((T0 - DRILL_MAX))
if (( N0 > A0 && ARCHIVE_AGE > RPO_MAX )); then
  log_error "Writes newer than the last archived WAL, which is ${ARCHIVE_AGE}s old (> ${RPO_MAX}s): they would be lost."
  fail=1
fi
if (( BEHIND > 1 )); then
  log_error "WAL archiving is ${BEHIND} segments behind the current one."
  fail=1
fi

echo "RESULT restore_seconds=${RTO} archive_age_seconds=${ARCHIVE_AGE} wal_segments_behind=${BEHIND} observed_lag_seconds=${OBSERVED} node=${NODE} databases=$(echo "${DATABASES}" | wc -w | tr -d ' ') shop_orders=${DRILL_ROWS} shop_customers_as_of=${DRILL_CUST}"
if (( fail )); then
  log_error "PostgreSQL restore drill FAILED."
  exit 1
fi
log_success "PostgreSQL restore drill passed: restored in ${RTO}s; last archived WAL ${ARCHIVE_AGE}s old at T0; newest restored write ${OBSERVED}s before T0."

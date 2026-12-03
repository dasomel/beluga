#!/usr/bin/env bash
# LIVE ONLY, mutating: explicit opt-in (RESTORE_DRILL=1), like test 33. Creates and deletes a
# throwaway restore target (D-DR-1, issue #5).
#
# Recovers a scratch CNPG Cluster from the source's object-store backups (base backup + archived
# WAL) into its own namespace, checks every database's schema (and, when the source has the shop
# database, the shop data) against the running primary, records the restore time (RTO evidence) and
# the recovery-point lag (RPO evidence), and always deletes what it created.
#
# Backup mechanism (D-BCP-6): the source is read as it is declared. With the Barman Cloud Plugin as
# WAL archiver (postgres-main since D-BCP-3, manager-db since D-BCP-2) the drill copies the source's
# ObjectStore configuration into a drill-namespace ObjectStore and recovers through
# externalClusters[].plugin with the source's server name; the recovery point comes from that
# ObjectStore's status.serverRecoveryWindow, because the plugin leaves the Cluster's
# firstRecoverabilityPoint empty. With in-tree spec.backup.barmanObjectStore (a rollback of D-BCP-3)
# it recovers through externalClusters[].barmanObjectStore as before.
#
# Never touches the source Cluster, its ObjectStore, its backups, its ScheduledBackup or any object
# in a production namespace: it only reads them. The restore target has no `backup` section and no
# `plugins` entry, so it does not archive and cannot write to the backup bucket. Its pods reach
# SeaweedFS through the chart's seaweedfs-restore-drill-ingress.
#
# It needs a worker node: the restore target avoids the control-plane node (#516), so it cannot
# run on a single-node cluster such as Colima.
#
# Env: RESTORE_DRILL=1 (required), RESTORE_SOURCE (default database/postgres-main; also
#      platform-system/manager-db, T8), RESTORE_TIMEOUT_SECONDS (default 1200), RPO_MAX_SECONDS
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

# Only the two backed-up clusters: the drill's S3 allowance and resource sizes assume them.
SOURCE_REF="${RESTORE_SOURCE:-database/postgres-main}"
case "${SOURCE_REF}" in
  database/postgres-main|platform-system/manager-db) ;;
  *) log_error "RESTORE_SOURCE must be database/postgres-main or platform-system/manager-db, got ${SOURCE_REF}"
     rm -rf "${CHECK_DIR}"; exit 1 ;;
esac
SOURCE_NS="${SOURCE_REF%%/*}"
SOURCE="${SOURCE_REF#*/}"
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
# Only the nodes the restore instance may land on count: it never runs on the control-plane node
# (affinity below), and since D-NODE-RES-1 `kubectl top` reports the control plane against its
# reduced allocatable, so it shows above 100% in normal operation.
if ! kubectl --request-timeout=30s get nodes -l '!node-role.kubernetes.io/control-plane' \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' > "${CHECK_DIR}/workers" 2>/dev/null \
    || [[ ! -s "${CHECK_DIR}/workers" ]]; then
  log_error "No non-control-plane node found; the restore target needs a worker node."
  exit 1
fi
if ! awk -v max="${MEM_MAX}" 'FILENAME==ARGV[1] {if ($1 != "") {worker[$1]=1; count++} next} ($1 in worker) {pct=$5; if (pct !~ /^[0-9]+(\.[0-9]+)?%$/) {print "unparseable memory metric for worker " $1 ": " $0 > "/dev/stderr"; bad=1; next} seen[$1]=1; sub("%","",pct); if (pct+0 > max) {print; bad=1}} END{for (node in worker) if (!(node in seen)) {print "missing memory metric for worker " node > "/dev/stderr"; bad=1} if (!count) {print "worker list is empty" > "/dev/stderr"; bad=1} exit bad}' \
    "${CHECK_DIR}/workers" "${CHECK_DIR}/top"; then
  log_error "Worker memory metrics are missing or a worker is above ${MEM_MAX}%; refusing to start the drill."
  exit 1
fi

# --- Read the source (read-only) ---------------------------------------------------------------
kubectl --request-timeout=30s -n "${SOURCE_NS}" get cluster.postgresql.cnpg.io "${SOURCE}" -o json > "${CHECK_DIR}/source.json"
PRIMARY="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["status"]["currentPrimary"])' "${CHECK_DIR}/source.json")"
# Which mechanism archives the source (D-BCP-6): the plugin's ObjectStore name, or "-" for in-tree.
STORE_NAME="$(python3 - "${CHECK_DIR}/source.json" <<'PY'
import json
import sys

spec = json.load(open(sys.argv[1]))["spec"]
plugins = [p for p in spec.get("plugins") or [] if p.get("name") == "barman-cloud.cloudnative-pg.io"
           and p.get("enabled", True) and p.get("isWALArchiver")]
if plugins:
    print(plugins[0]["parameters"]["barmanObjectName"])
elif spec.get("backup", {}).get("barmanObjectStore"):
    print("-")
else:
    sys.exit("source has neither a Barman Cloud Plugin WAL archiver nor in-tree barmanObjectStore")
PY
)"
if [[ "${STORE_NAME}" == "-" ]]; then
  echo '{}' > "${CHECK_DIR}/store.json"
else
  kubectl --request-timeout=30s -n "${SOURCE_NS}" get objectstores.barmancloud.cnpg.io "${STORE_NAME}" -o json > "${CHECK_DIR}/store.json"
fi
python3 - "${CHECK_DIR}/source.json" "${CHECK_DIR}/store.json" <<'PY'
import json
import sys

source = json.load(open(sys.argv[1]))
status = source["status"]
conditions = {c["type"]: c["status"] for c in status.get("conditions", [])}
store = json.load(open(sys.argv[2]))
if store:
    # The plugin records the recovery window per server name in its ObjectStore, not in the Cluster.
    plugin = next(p for p in source["spec"]["plugins"] if p.get("name") == "barman-cloud.cloudnative-pg.io")
    server = plugin.get("parameters", {}).get("serverName", source["metadata"]["name"])
    window = store.get("status", {}).get("serverRecoveryWindow", {}).get(server, {})
    mode, first, last = f"plugin ObjectStore {store['metadata']['name']} server {server}", \
        window.get("firstRecoverabilityPoint"), window.get("lastSuccessfulBackupTime")
else:
    mode, first, last = "in-tree barmanObjectStore", status.get("firstRecoverabilityPoint"), status.get("lastSuccessfulBackup")
print(f"source ({mode}): lastSuccessfulBackup={last} firstRecoverabilityPoint={first} "
      f"ContinuousArchiving={conditions.get('ContinuousArchiving')}")
if not first:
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
# The data checks below need the shop generator's tables (postgres-main). Other sources (manager-db)
# get the schema, archive-distance and restore-time checks only.
HAS_SHOP=no
if grep -qx shop <<<"${DATABASES}"; then HAS_SHOP=yes; fi
M0=0
N0=0
if [[ "${HAS_SHOP}" == yes ]]; then
  # Newest shop write already covered by archived WAL at A0 (a lower bound: later updates/deletes
  # can only lower it). The restored data must reach it.
  M0="$(psql_source shop "select coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders where updated_at <= to_timestamp(${A0})")"
  # Newest shop write overall (judges the RPO below).
  N0="$(psql_source shop "select coalesce(extract(epoch from max(updated_at))::bigint,0) from public.orders")"
fi
# How many WAL segments the archiver is behind the current one (one is normal: the segment being
# written; archive_timeout closes it within 5 minutes).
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
log_info "Source ${SOURCE_NS}/${SOURCE} at T0=${T0} (epoch): databases: $(echo "${DATABASES}" | tr '\n' ' ')| last archived WAL at ${A0} ($((T0 - A0))s before T0) | newest archived shop write ${M0} (shop checks: ${HAS_SHOP})"
if (( A0 == 0 )); then
  log_error "pg_stat_archiver has no last_archived_time; WAL archiving has not produced a segment."
  exit 1
fi

# --- Create the restore target ------------------------------------------------------------------
python3 - "${CHECK_DIR}/source.json" "${CHECK_DIR}/store.json" "${DRILL_NS}" "${DRILL}" > "${CHECK_DIR}/drill.json" <<'PY'
import json
import sys

source = json.load(open(sys.argv[1]))
source_store = json.load(open(sys.argv[2]))
drill_ns, drill_name = sys.argv[3], sys.argv[4]
spec = source["spec"]
PLUGIN = "barman-cloud.cloudnative-pg.io"
if source_store:
    # D-BCP-6: plugin source. The recovery reads a drill-namespace copy of the source's ObjectStore
    # configuration (an ObjectStore is namespaced and the drill Cluster's sidecar may only read its
    # own namespace). No retentionPolicy on the copy, and the drill Cluster has no spec.plugins, so
    # nothing archives or prunes; the server name selects the source's catalogue.
    plugin = next(p for p in spec["plugins"] if p.get("name") == PLUGIN)
    server = plugin.get("parameters", {}).get("serverName", source["metadata"]["name"])
    conf = json.loads(json.dumps(source_store["spec"]["configuration"]))
    conf.setdefault("wal", {})["maxParallel"] = 4
    copy_name = f"{drill_name}-origin"
    store_copy = {
        "apiVersion": "barmancloud.cnpg.io/v1",
        "kind": "ObjectStore",
        "metadata": {"name": copy_name, "namespace": drill_ns,
                     "labels": {"app.kubernetes.io/part-of": "beluga-restore-drill"}},
        "spec": {"configuration": conf},
    }
    sidecar = source_store["spec"].get("instanceSidecarConfiguration", {}).get("resources")
    if sidecar:
        store_copy["spec"]["instanceSidecarConfiguration"] = {"resources": sidecar}
    origin = {"name": "origin", "plugin": {"name": PLUGIN, "parameters": {
        "barmanObjectName": copy_name, "serverName": server}}}
else:
    store = spec["backup"]["barmanObjectStore"]
    conf = store
    store_copy = None
    origin = {"name": "origin", "barmanObjectStore": {
        "serverName": store.get("serverName", source["metadata"]["name"]),
        "destinationPath": store["destinationPath"],
        "endpointURL": store["endpointURL"],
        "s3Credentials": store["s3Credentials"],
        "wal": {"maxParallel": 4}}}
creds = conf["s3Credentials"]
drill = {
    "apiVersion": "postgresql.cnpg.io/v1",
    "kind": "Cluster",
    "metadata": {"name": drill_name, "namespace": drill_ns,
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
        # Read-only use of the source's object store; no `backup` section and no `plugins` entry,
        # so nothing is written back.
        "externalClusters": [origin],
    },
}
items = ([store_copy] if store_copy else []) + [drill]
secrets = {creds[k]["name"] for k in ("accessKeyId", "secretAccessKey")}
# A custom S3 CA (none today: SeaweedFS is plain http) is a Secret reference too; copy it as well.
if conf.get("endpointCA", {}).get("name"):
    secrets.add(conf["endpointCA"]["name"])
secrets = sorted(secrets)
print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items, "secrets": secrets}))
PY
kubectl --request-timeout=30s create namespace "${DRILL_NS}" >/dev/null
CREATED=yes
# Copy the backup credential(s) the configuration names, without printing them, with `create` so no
# last-applied annotation keeps a second copy of the data. It is the read/write backup identity: the
# repo has no read-only one for these buckets (T9 in docs/ha-dr-objectives.md); the restore target
# does not archive.
for secret in $(python3 -c 'import json,sys; print(" ".join(json.load(open(sys.argv[1]))["secrets"]))' "${CHECK_DIR}/drill.json"); do
  kubectl --request-timeout=30s -n "${SOURCE_NS}" get secret "${secret}" -o json |
    python3 -c '
import json, sys
s = json.load(sys.stdin)
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": s.get("type", "Opaque"),
                  "metadata": {"name": s["metadata"]["name"], "namespace": sys.argv[1]},
                  "data": s["data"]}))' "${DRILL_NS}" |
    kubectl --request-timeout=30s create -f - >/dev/null
done
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); d.pop("secrets"); json.dump(d, open(sys.argv[1], "w"))' "${CHECK_DIR}/drill.json"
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
# Plugin v0.16.0 injects its sidecar into a recovery-only cluster while status.currentPrimary is
# still empty, and CNPG then recreates the instance pod without it after bootstrap; the phase can
# read healthy in between. Wait (within the same budget, so RTO includes it) until the instance pod
# has no plugin-barman-cloud container and is Ready, so psql never lands on a pod being replaced.
while :; do
  pod_state="$(kubectl --request-timeout=30s -n "${DRILL_NS}" get pod "${DRILL}-1" -o jsonpath='{.spec.initContainers[*].name} {.spec.containers[*].name}|{.status.conditions[?(@.type=="Ready")].status}|{.metadata.deletionTimestamp}' 2>/dev/null || true)"
  if [[ -n "${pod_state}" && "${pod_state}" != *plugin-barman-cloud* && "${pod_state}" == *"|True|" ]]; then
    break
  fi
  if (( $(date +%s) - CREATE_TS > TIMEOUT )); then
    log_error "Restore pod ${DRILL}-1 not settled within ${TIMEOUT}s (containers|Ready|deleting: ${pod_state:-none})."
    exit 1
  fi
  sleep 5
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

DRILL_ROWS=n/a
DRILL_CUST=n/a
OBSERVED=n/a
if [[ "${HAS_SHOP}" == yes ]]; then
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
  OBSERVED=$((T0 - DRILL_MAX))
else
  log_warn "Source has no shop database: data checks skipped (schema and archive checks only)."
fi
# RPO evidence: data at risk is what was not yet archived. With writes newer than the last archive,
# ARCHIVE_AGE = T0 - A0 bounds the loss; on an idle source PostgreSQL does not switch WAL, so an old
# A0 is not a failure. OBSERVED (T0 minus the newest restored write) is reported, not judged.
ARCHIVE_AGE=$((T0 - A0))
if (( N0 > A0 && ARCHIVE_AGE > RPO_MAX )); then
  log_error "Writes newer than the last archived WAL, which is ${ARCHIVE_AGE}s old (> ${RPO_MAX}s): they would be lost."
  fail=1
fi
if (( BEHIND > 1 )); then
  log_error "WAL archiving is ${BEHIND} segments behind the current one."
  fail=1
fi

echo "RESULT source=${SOURCE_NS}/${SOURCE} backup=${STORE_NAME/#-/in-tree} restore_seconds=${RTO} archive_age_seconds=${ARCHIVE_AGE} wal_segments_behind=${BEHIND} observed_lag_seconds=${OBSERVED} node=${NODE} databases=$(echo "${DATABASES}" | wc -w | tr -d ' ') shop_orders=${DRILL_ROWS} shop_customers_as_of=${DRILL_CUST}"
if (( fail )); then
  log_error "PostgreSQL restore drill FAILED."
  exit 1
fi
log_success "PostgreSQL restore drill passed: restored in ${RTO}s; last archived WAL ${ARCHIVE_AGE}s old at T0; newest restored write ${OBSERVED}s before T0."

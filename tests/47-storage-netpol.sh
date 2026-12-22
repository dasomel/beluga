#!/usr/bin/env bash
# LIVE: storage namespace default-deny NetworkPolicy enforcement, one probe per allow (#125 T-011).
# storage has been default-deny (Ingress + Egress) since #125 (beluga-data 01-seaweedfs.yaml); its allows were exercised
# only indirectly by data-path tests (tests/09, 34, 35, 38). This test probes every allow and the deny directly:
#   deployment: exactly the expected NetworkPolicies (and no CiliumNetworkPolicy) in storage;
#   start-up under the deny: seaweedfs, seaweedfs-backup-copy and seaweedfs-backup-sync started after
#     default-deny-all and are Ready; the postgres-backup-bucket and seaweedfs-flink-fsync Sync hook Jobs ran after it
#     and succeeded;
#   allow-cluster-dns: an unlabeled storage pod resolves cluster names and reaches CoreDNS on TCP 53, nothing else of
#     CoreDNS (9153) and no outside resolver;
#   default-deny-all: an unlabeled storage pod reaches neither SeaweedFS, the API nor the internet; a pod in `default`
#     (a namespace without policies, so only storage's ingress side decides) reaches no storage port, even when it
#     carries a selected app label (app=trino), so the namespace selector is enforced;
#   seaweedfs-data-plane-restrict: every listed client reaches S3 8333 (real pods: Trino, the Flink JobManager,
#     postgres-main, APISIX, manager-db, Airflow; stand-ins for the flink-sql-submit and lakekeeper-bootstrap Jobs and
#     for lakekeeper, whose distroless image has no shell); Trino gets an HTTP answer from the S3 gateway. The rule also
#     admits all of them on the filer 8888, but only APISIX reaches it: every other listed client's own egress policy
#     (trino-egress, flink-cluster-egress, flink-sql-submit-egress, lakekeeper-egress, lakekeeper-bootstrap-egress,
#     postgres-main-egress) allows only S3 8333, so their 8888 probe is dropped on the client's egress side;
#   postgres-backup-bucket-egress: a stand-in of the hook reaches S3 8333 and an authenticated GET ?location
#     of beluga-postgres-backups with the provisioner identity returns 200 (the data path, read-only), but not the filer,
#     the master, the backup copy or the internet;
#   seaweedfs-flink-fsync-egress/-ingress: a stand-in of the hook reaches the master 9333/19333 and the filer
#     8888/18888 (GET /cluster/status answers 200), but not S3 8333, the backup copy or the internet;
#   seaweedfs-backup-sync-egress/-ingress and seaweedfs-backup-copy-ingress: the real follower reaches the primary and
#     the copy filer 8888/18888, but not S3 8333, the master 9333 or the internet; the hook stand-ins do not reach the
#     copy;
#   seaweedfs-backup-sync-metrics-ingress: VictoriaMetrics (real pod) reads every follower metrics port and its
#     seaweedfs-backup-sync scrape is up; an unlabeled storage pod does not reach those ports;
#   seaweedfs-restore-drill-ingress: in a throwaway beluga-restore-drill namespace, a pod labeled
#     cnpg.io/cluster=restore-drill reaches S3 8333 but not the filer, and a pod with another cluster label does not
#     reach S3 (SKIP, with the reason, when the namespace already exists: a drill is running and must not be disturbed).
# Probe classification (as tests/45-46): curl's %{num_connects} decides, never the exit code alone. "connected" only
# when connects >= 1 (a server that never speaks first, e.g. gRPC or CoreDNS over TCP, makes telnet:// end in 28 after
# the connection was made); "dropped" only when rc = 28 with 0 connects and a finished name lookup; a refusal, a DNS
# failure, an exec failure or anything else fails the run. Real pods without curl use bash /dev/tcp with in-pod timers
# (tests/46 bash_tcp_state).
# Restart-aware: a pod older than the deny fails the run (this script never restarts anything).
# Writes: throwaway curl pods (label purpose=tmp-netpol-check) in default, storage, streaming and lakehouse, and, only
# when it does not exist, the namespace beluga-restore-drill (the same name tests/34 creates and deletes) with two
# pods; all removed on exit. The lakekeeper stand-in carries app=lakekeeper, which the lakekeeper Service selects, so
# it has a readiness probe that always fails: it never becomes a ready endpoint (checked before use). The
# postgres-backup-bucket stand-in gets the postgres-backup-provisioner credential as the hook does (env secretKeyRef)
# and writes its 0600 netrc inside the pod; the host reads only the Secret's key names, never a value (#738).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/39-46).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS="storage"
PROBE_IMAGE="curlimages/curl:8.23.0@sha256:3fb7e13e5d179a845c97d78204f3f1064d1907037f26a3ebf91710571151fd93"
API_HOST="kubernetes.default.svc.cluster.local"
S3="seaweedfs-s3.${NS}.svc.cluster.local"
ADMIN="seaweedfs-admin.${NS}.svc.cluster.local"
COPY="seaweedfs-backup-copy.${NS}.svc.cluster.local"
SYNC_METRICS="seaweedfs-backup-sync-metrics.${NS}.svc.cluster.local"
DRILL_NS="beluga-restore-drill"
DRILL_CLUSTER="restore-drill"
BACKUP_BUCKET="beluga-postgres-backups"
POLICIES=(allow-cluster-dns default-deny-all postgres-backup-bucket-egress seaweedfs-backup-copy-ingress
  seaweedfs-backup-sync-egress seaweedfs-backup-sync-ingress seaweedfs-backup-sync-metrics-ingress
  seaweedfs-data-plane-restrict seaweedfs-flink-fsync-egress seaweedfs-flink-fsync-ingress)
# Rendered only with cnpg.restoreDrill.enabled (step 1 decides from the live set).
OPTIONAL_POLICIES=(seaweedfs-restore-drill-ingress)
HOOK_JOBS=(postgres-backup-bucket seaweedfs-flink-fsync)
WORKLOADS=(statefulset/seaweedfs statefulset/seaweedfs-backup-copy deployment/seaweedfs-backup-sync)
PROBES=("default st-netpol-default" "default st-netpol-trino-label" "${NS} st-netpol-plain" "${NS} st-netpol-bucket"
  "${NS} st-netpol-fsync" "streaming st-netpol-sqlsub" "lakehouse st-netpol-lkboot" "lakehouse st-netpol-lk")
DRILL_CREATED=""
SKIPS=()

cleanup() {
  local entry
  for entry in "${PROBES[@]}"; do
    kubectl -n "${entry%% *}" delete pod "${entry##* }" --ignore-not-found \
      --grace-period=1 --wait=true --timeout=60s >/dev/null 2>&1 || true
  done
  if [[ -n "${DRILL_CREATED}" ]]; then
    kubectl delete namespace "${DRILL_NS}" --ignore-not-found --wait=true --timeout=120s >/dev/null 2>&1 || true
  fi
  rm -rf "${CHECK_DIR}"
}
trap cleanup EXIT

# probe <namespace> <name> [extra labels] [notready] [env JSON]: throwaway curl pod with the Pod Security `restricted`
# fields. The optional env JSON is the container's "env" array (the bucket stand-in's secretKeyRef credential, as the
# hook gets it), so a credential never passes through the host, argv or stdin.
# Extra labels borrow a selected label only where no Service selects it (Job labels, the drill cluster label), with
# one exception: the lakekeeper stand-in carries app=lakekeeper, which the lakekeeper Service selects, so it is
# created with "notready". With "notready" the pod gets a readiness probe that always fails, so a Service selecting
# its label never routes to it; the caller then waits for Running instead of Ready and checks the EndpointSlices
# itself.
probe() {
  local ns="$1" name="$2" labels="purpose=tmp-netpol-check" extra=""
  if [[ -n "${3:-}" ]]; then labels="${labels},${3}"; fi
  if [[ "${4:-}" == notready ]]; then extra=',"readinessProbe":{"exec":{"command":["false"]},"periodSeconds":30}'; fi
  if [[ -n "${5:-}" ]]; then extra="${extra},\"env\":${5}"; fi
  kubectl -n "${ns}" delete pod "${name}" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n "${ns}" run "${name}" --restart=Never --labels="${labels}" \
    --image="${PROBE_IMAGE}" --overrides="$(printf '{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":100,"runAsGroup":101,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"%s","image":"%s","command":["sleep","600"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}%s}]}}' "${name}" "${PROBE_IMAGE}" "${extra}")" \
    >/dev/null
  if [[ "${4:-}" == notready ]]; then
    kubectl -n "${ns}" wait --for=jsonpath='{.status.phase}'=Running "pod/${name}" --timeout=90s >/dev/null
  else
    kubectl -n "${ns}" wait --for=condition=Ready "pod/${name}" --timeout=90s >/dev/null
  fi
  wait_cilium_endpoint_ready "${ns}" "${name}"
}

# tcp_state <ns> <pod> <container or ""> <host> <port>: curl telnet:// from a pod with curl (probe pods, the
# SeaweedFS follower, Trino, the Flink JobManager, Airflow). "connected" (connects >= 1), "refused" (rc 7), "dropped"
# or "failed:rc=<rc>,connects=<n>,lookup=<s>". Never classified by the exit code alone: a server that never speaks
# first makes curl's telnet mode time out (rc 28) after the connection was made, which %{num_connects} tells apart.
# curl's --max-time runs inside the pod, so a slow exec start cannot eat into it; it also covers the name lookup, so
# "dropped" for a name also needs %{time_namelookup} to show a finished lookup under 1s (tests/46). An IP literal
# needs no lookup.
tcp_state() {
  local ns="$1" pod="$2" container="$3" host="$4" port="$5" out rc=0 connects lookup
  local -a cflag=()
  if [[ -n "${container}" ]]; then cflag=(-c "${container}"); fi
  out="$(kubectl -n "${ns}" exec "${pod}" ${cflag[@]+"${cflag[@]}"} -- curl -s -o /dev/null \
    -w '\n%{num_connects} %{time_namelookup}' --max-time 6 "telnet://${host}:${port}" </dev/null 2>/dev/null)" || rc=$?
  # curl rc 1 = unsupported protocol: the Trino 484 image's curl 8.23.0 is built without telnet (Protocols: file ftp ftps
  # http https ipfs ipns; #757 live check). Repeat the probe as http://, which still opens the TCP connection and
  # reports it in %{num_connects}; the classification below is unchanged.
  if [[ "${rc}" -eq 1 ]]; then
    rc=0
    out="$(kubectl -n "${ns}" exec "${pod}" ${cflag[@]+"${cflag[@]}"} -- curl -s -o /dev/null \
      -w '\n%{num_connects} %{time_namelookup}' --max-time 6 "http://${host}:${port}/" </dev/null 2>/dev/null)" || rc=$?
  fi
  read -r connects lookup <<<"$(tail -n 1 <<<"${out}")" || true
  connects="$(tr -dc '0-9' <<<"${connects:-}")"
  if [[ -n "${connects}" && "${connects}" -ge 1 ]]; then echo connected
  elif [[ "${rc}" -eq 7 ]]; then echo refused
  elif [[ "${rc}" -eq 28 && "${connects}" == 0 ]] &&
      { [[ "${host}" =~ ^[0-9.]+$ ]] || [[ "${lookup:-}" =~ ^0\.[0-9]+$ && "${lookup}" =~ [1-9] ]]; }; then echo dropped
  else echo "failed:rc=${rc},connects=${connects:-none},lookup=${lookup:-none}"; fi
}

# bash_tcp_state <ns> <pod> <container> <host> <port>: bash /dev/tcp from a real pod without curl (PostgreSQL, APISIX;
# their images ship getent and coreutils `timeout`), exactly as tests/46: the remote shell prints "started", resolves
# with `timeout 5 getent ahostsv4`, prints "resolved <ip>", then times the connect with `timeout 6`. Only the in-pod
# connect timeout 124 after a successful lookup is "dropped"; a host-side guard kills an exec still running after 30s
# and reports it as failed.
# shellcheck disable=SC2016 # expanded by the remote bash, not here
BASH_TCP='h="$1"; p="$2"; echo started
if [[ "${h}" =~ ^[0-9.]+$ ]]; then ip="${h}"; else read -r ip _ < <(timeout 5 getent ahostsv4 "${h}"); fi
if [[ -z "${ip:-}" ]]; then echo dns-failed; exit 0; fi
echo "resolved ${ip}"
rc=0; err="$(timeout 6 bash -c "exec 3<>/dev/tcp/${ip}/${p}" 2>&1)" || rc=$?
echo "result ${rc}"; echo "${err}"'
bash_tcp_state() {
  local pid waited=0 out res
  out="$(mktemp "${CHECK_DIR}/bashtcp.XXXXXX")"
  kubectl -n "$1" exec "$2" -c "$3" -- bash -c "${BASH_TCP}" _ "$4" "$5" >"${out}" 2>&1 &
  pid=$!
  while kill -0 "${pid}" 2>/dev/null; do
    if (( waited >= 300 )); then
      kill "${pid}" >/dev/null 2>&1 || true; wait "${pid}" 2>/dev/null || true
      echo "failed:the exec did not finish in 30s"
      return
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "${pid}" 2>/dev/null || true
  if ! grep -qx started "${out}"; then echo "failed:the remote shell never started: $(tr '\n' ' ' <"${out}" | head -c 120)"; return; fi
  if ! grep -q '^resolved ' "${out}"; then echo "failed:the name lookup failed or timed out in the pod"; return; fi
  res="$(sed -n 's/^result \([0-9][0-9]*\)$/\1/p' "${out}")"
  case "${res}" in
    0) echo connected ;;
    124) echo dropped ;;
    "") echo "failed:no result: $(tr '\n' ' ' <"${out}" | head -c 120)" ;;
    *) if grep -q 'Connection refused' "${out}"; then echo refused
       else echo "failed:rc=${res}: $(grep -v -e '^started$' -e '^resolved ' -e '^result ' "${out}" | tr '\n' ' ' | head -c 120)"; fi ;;
  esac
}

# expect_connected needs a TCP connection: a refusal is not enough (Cilium rejects a Service without a ready backend
# at once, which says nothing about the policy). expect_blocked accepts only "dropped". "failed" fails either way.
expect_connected() { # <desc> <got>
  if [[ "$2" != connected ]]; then log_error "$1: expected a TCP connection, got $2"; exit 1; fi
  log_success "PASS $1: connected."
}
expect_blocked() { # <desc> <got>
  if [[ "$2" != dropped ]]; then log_error "$1: expected dropped (no TCP connection before the timeout), got $2"; exit 1; fi
  log_success "PASS $1: blocked (dropped)."
}

# http_code <ns> <pod> <container or ""> <curl args...>: the HTTP status (000 = no answer), never a body.
http_code() {
  local ns="$1" pod="$2" container="$3" out
  shift 3
  local -a cflag=()
  if [[ -n "${container}" ]]; then cflag=(-c "${container}"); fi
  out="$(kubectl -n "${ns}" exec "${pod}" ${cflag[@]+"${cflag[@]}"} -- curl -s --max-time 8 -o /dev/null \
    -w '%{http_code}' "$@" </dev/null 2>/dev/null || true)"
  echo "${out:-000}"
}

newest_running() { # <ns> <selector>
  kubectl -n "$1" get pods -l "$2" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.metadata.name}{"\n"}{end}' | awk -F'|' '$1 == "" {print $2; exit}'
}

pod_ip() { # <ns> <pod>
  kubectl -n "$1" get pod "$2" -o jsonpath='{.status.podIP}'
}

log_info "[TEST 47] storage default-deny NetworkPolicy enforcement, one probe per allow..."

log_info "1. Policies deployed (and nothing else in ${NS})..."
for np in "${POLICIES[@]}"; do
  if ! kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then log_error "NetworkPolicy ${NS}/${np} missing"; exit 1; fi
done
expected=("${POLICIES[@]}")
for np in "${OPTIONAL_POLICIES[@]}"; do
  if kubectl -n "${NS}" get networkpolicy "${np}" >/dev/null 2>&1; then expected+=("${np}"); fi
done
live="$(kubectl -n "${NS}" get networkpolicy,ciliumnetworkpolicy -o name | sed 's#^.*/##' | sort | tr '\n' ' ')"
want="$(printf '%s\n' "${expected[@]}" | sort | tr '\n' ' ')"
if [[ "${live}" != "${want}" ]]; then
  log_error "policies in ${NS}: [${live% }], expected [${want% }] (untracked or hand-applied policy, or a missing one?)"
  exit 1
fi
log_success "PASS ${#expected[@]} NetworkPolicies, no other policy in ${NS}."
DRILL_POLICY=no
if [[ " ${want} " == *" seaweedfs-restore-drill-ingress "* ]]; then DRILL_POLICY=yes; fi
DRILL_NS_LIVE="$(kubectl -n "${NS}" get networkpolicy seaweedfs-restore-drill-ingress \
  -o jsonpath='{.spec.ingress[0].from[0].namespaceSelector.matchLabels.kubernetes\.io/metadata\.name}' 2>/dev/null || true)"
if [[ "${DRILL_POLICY}" == yes && "${DRILL_NS_LIVE}" != "${DRILL_NS}" ]]; then
  log_error "seaweedfs-restore-drill-ingress selects namespace '${DRILL_NS_LIVE}', expected ${DRILL_NS} (cnpg.restoreDrill.namespace changed?)"
  exit 1
fi

log_info "2. Every storage pod started under the deny; the hooks ran after it..."
DENY_CREATED="$(kubectl -n "${NS}" get networkpolicy default-deny-all -o jsonpath='{.metadata.creationTimestamp}')"
for workload in "${WORKLOADS[@]}"; do
  kubectl -n "${NS}" rollout status "${workload}" --timeout=300s >/dev/null
  app="${workload#*/}"
  for pod in $(kubectl -n "${NS}" get pods -l "app=${app}" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}'); do
    started="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.startTime}')"
    ready="$(kubectl -n "${NS}" get pod "${pod}" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')"
    # RFC 3339 UTC timestamps of the same form compare lexically.
    if [[ "${started}" < "${DENY_CREATED}" ]]; then
      log_error "${pod} started ${started}, before default-deny-all (${DENY_CREATED}): its start-up paths predate the deny; restart it (kubectl -n ${NS} rollout restart ${workload}) and re-run"
      exit 1
    fi
    if [[ "${ready}" != True ]]; then log_error "${pod} is not Ready"; exit 1; fi
    log_success "PASS ${pod} started ${started} (deny ${DENY_CREATED}) and is Ready."
  done
done
for job in "${HOOK_JOBS[@]}"; do
  IFS='|' read -r created succeeded <<<"$(kubectl -n "${NS}" get job "${job}" -o jsonpath='{.metadata.creationTimestamp}|{.status.succeeded}' 2>/dev/null || true)"
  if [[ -z "${created}" || "${created}" < "${DENY_CREATED}" ]]; then
    log_error "Sync hook Job ${job} (created '${created}') predates the deny or is missing: let beluga-data sync once more"
    exit 1
  fi
  if [[ "${succeeded}" != 1 ]]; then log_error "Sync hook Job ${job} has not succeeded (succeeded='${succeeded}')"; exit 1; fi
  log_success "PASS hook Job ${job} created ${created} (after the deny) and succeeded under it."
done

SW_POD="$(newest_running "${NS}" app=seaweedfs)"
COPY_POD="$(newest_running "${NS}" app=seaweedfs-backup-copy)"
SYNC_POD="$(newest_running "${NS}" app=seaweedfs-backup-sync)"
SW_IP="$(pod_ip "${NS}" "${SW_POD}")"; COPY_IP="$(pod_ip "${NS}" "${COPY_POD}")"; SYNC_IP="$(pod_ip "${NS}" "${SYNC_POD}")"
SYNC_PORTS="$(kubectl -n "${NS}" get svc seaweedfs-backup-sync-metrics -o jsonpath='{.spec.ports[*].port}')"
if [[ -z "${SW_IP}" || -z "${COPY_IP}" || -z "${SYNC_IP}" || -z "${SYNC_PORTS}" ]]; then
  log_error "cannot read the storage pod IPs or the follower metrics ports"
  exit 1
fi
DNS_IP="$(kubectl -n kube-system get pods -l k8s-app=kube-dns --field-selector=status.phase=Running -o jsonpath='{.items[0].status.podIP}')"

log_info "3. allow-cluster-dns and default-deny-all (egress) from an unlabeled storage pod..."
probe "${NS}" st-netpol-plain
# "dropped" for a name needs a finished lookup (tcp_state), so the drop of a cluster name also proves DNS works.
expect_blocked "unlabeled storage pod -> ${S3}:8333 (resolved via allow-cluster-dns, then denied)" \
  "$(tcp_state "${NS}" st-netpol-plain "" "${S3}" 8333)"
expect_connected "unlabeled storage pod -> CoreDNS ${DNS_IP}:53/TCP (allow-cluster-dns)" "$(tcp_state "${NS}" st-netpol-plain "" "${DNS_IP}" 53)"
expect_blocked "unlabeled storage pod -> CoreDNS ${DNS_IP}:9153 (only port 53 is allowed)" "$(tcp_state "${NS}" st-netpol-plain "" "${DNS_IP}" 9153)"
expect_blocked "unlabeled storage pod -> 1.1.1.1:53/TCP (no outside resolver)" "$(tcp_state "${NS}" st-netpol-plain "" 1.1.1.1 53)"
expect_blocked "unlabeled storage pod -> ${API_HOST}:443" "$(tcp_state "${NS}" st-netpol-plain "" "${API_HOST}" 443)"
expect_blocked "unlabeled storage pod -> 1.1.1.1:443" "$(tcp_state "${NS}" st-netpol-plain "" 1.1.1.1 443)"
expect_blocked "unlabeled storage pod -> ${ADMIN}:9333" "$(tcp_state "${NS}" st-netpol-plain "" "${ADMIN}" 9333)"
expect_blocked "unlabeled storage pod -> ${COPY}:8888" "$(tcp_state "${NS}" st-netpol-plain "" "${COPY}" 8888)"
for port in ${SYNC_PORTS}; do
  expect_blocked "unlabeled storage pod -> ${SYNC_METRICS}:${port}" "$(tcp_state "${NS}" st-netpol-plain "" "${SYNC_METRICS}" "${port}")"
done

log_info "4. default-deny-all (ingress): a pod in default (no policies there) reaches no storage port..."
probe default st-netpol-default
probe default st-netpol-trino-label app=trino
for port in 8333 8888 18888 9333 19333 8080 18080; do
  expect_blocked "default pod -> seaweedfs ${SW_IP}:${port}" "$(tcp_state default st-netpol-default "" "${SW_IP}" "${port}")"
done
for port in 8888 18888; do
  expect_blocked "default pod -> seaweedfs-backup-copy ${COPY_IP}:${port}" "$(tcp_state default st-netpol-default "" "${COPY_IP}" "${port}")"
done
for port in ${SYNC_PORTS}; do
  expect_blocked "default pod -> seaweedfs-backup-sync ${SYNC_IP}:${port} (metrics)" "$(tcp_state default st-netpol-default "" "${SYNC_IP}" "${port}")"
done
expect_blocked "default pod labeled app=trino -> seaweedfs ${SW_IP}:8333 (namespace selector)" \
  "$(tcp_state default st-netpol-trino-label "" "${SW_IP}" 8333)"

log_info "5. seaweedfs-data-plane-restrict: every listed client reaches S3 8333; only APISIX reaches the filer 8888..."
# The rule admits every client below on 8888 too (storage ingress side), but each one's own egress policy in its
# namespace allows storage/seaweedfs on 8333 only, so their 8888 probes are dropped on the client's egress side;
# APISIX's apisix-egress (platform-system) is the only client egress that also lists 8888.
TRINO_POD="$(newest_running analytics app=trino,role=coordinator)"
JM_POD="$(newest_running streaming app=flink-cluster,component=jobmanager)"
PG_POD="$(kubectl -n database get cluster postgres-main -o jsonpath='{.status.currentPrimary}')"
APISIX_POD="$(newest_running platform-system app=apisix)"
MDB_POD="$(kubectl -n platform-system get cluster manager-db -o jsonpath='{.status.currentPrimary}')"
AIRFLOW_POD="$(newest_running orchestration app=airflow)"
for v in TRINO_POD JM_POD PG_POD APISIX_POD MDB_POD; do
  if [[ -z "${!v}" ]]; then log_error "no running pod for ${v}"; exit 1; fi
done
expect_connected "analytics/trino -> ${S3}:8333" "$(tcp_state analytics "${TRINO_POD}" trino "${S3}" 8333)"
code="$(http_code analytics "${TRINO_POD}" trino "http://${S3}:8333/")"
if [[ ! "${code}" =~ ^[2-5][0-9][0-9]$ ]]; then log_error "analytics/trino -> S3 gateway: no HTTP answer (${code})"; exit 1; fi
log_success "PASS analytics/trino -> S3 gateway answers HTTP ${code} (unsigned request; the S3 service itself, not only TCP)."
expect_blocked "analytics/trino -> ${S3}:8888 (client egress: trino-egress allows seaweedfs 8333 only)" \
  "$(tcp_state analytics "${TRINO_POD}" trino "${S3}" 8888)"
expect_connected "streaming/flink JobManager -> ${S3}:8333" "$(tcp_state streaming "${JM_POD}" flink-main-container "${S3}" 8333)"
expect_blocked "streaming/flink JobManager -> ${S3}:8888 (client egress: flink-cluster-egress allows seaweedfs 8333 only)" \
  "$(tcp_state streaming "${JM_POD}" flink-main-container "${S3}" 8888)"
expect_connected "database/postgres-main (${PG_POD}) -> ${S3}:8333 (WAL archive)" "$(bash_tcp_state database "${PG_POD}" postgres "${S3}" 8333)"
expect_blocked "database/postgres-main (${PG_POD}) -> ${S3}:8888 (client egress: postgres-main-egress allows seaweedfs 8333 only)" \
  "$(bash_tcp_state database "${PG_POD}" postgres "${S3}" 8888)"
expect_connected "platform-system/apisix -> ${S3}:8333" "$(bash_tcp_state platform-system "${APISIX_POD}" apisix "${S3}" 8333)"
expect_connected "platform-system/apisix -> ${S3}:8888 (filer route)" "$(bash_tcp_state platform-system "${APISIX_POD}" apisix "${S3}" 8888)"
expect_connected "platform-system/manager-db (${MDB_POD}) -> ${S3}:8333" "$(bash_tcp_state platform-system "${MDB_POD}" postgres "${S3}" 8333)"
# manager-db and Airflow have an S3-only ingress rule; their own egress also allows only 8333, so these two drops
# are the conjunction of both sides (the ingress side alone is shown from default in step 4).
expect_blocked "platform-system/manager-db -> ${S3}:8888" "$(bash_tcp_state platform-system "${MDB_POD}" postgres "${S3}" 8888)"
if [[ "$(kubectl -n "${NS}" get networkpolicy seaweedfs-data-plane-restrict -o jsonpath='{.spec.ingress[*].from[*].namespaceSelector.matchLabels.kubernetes\.io/metadata\.name}')" == *orchestration* ]]; then
  if [[ -z "${AIRFLOW_POD}" ]]; then log_error "the Airflow S3 rule is rendered but no Airflow pod runs"; exit 1; fi
  expect_connected "orchestration/airflow -> ${S3}:8333 (remote logs)" "$(tcp_state orchestration "${AIRFLOW_POD}" airflow "${S3}" 8333)"
  expect_blocked "orchestration/airflow -> ${S3}:8888" "$(tcp_state orchestration "${AIRFLOW_POD}" airflow "${S3}" 8888)"
else
  SKIPS+=("airflow S3 rule: airflow.remoteLogging.enabled=false, the rule is not rendered")
  log_warn "SKIP orchestration/airflow -> S3: airflow.remoteLogging.enabled=false (rule not rendered)."
fi
# Stand-ins for Job pods (no Service selects these labels).
probe streaming st-netpol-sqlsub app=flink-sql-submit
probe lakehouse st-netpol-lkboot app=lakekeeper-bootstrap
expect_connected "streaming flink-sql-submit stand-in -> ${S3}:8333" "$(tcp_state streaming st-netpol-sqlsub "" "${S3}" 8333)"
expect_connected "lakehouse lakekeeper-bootstrap stand-in -> ${S3}:8333" "$(tcp_state lakehouse st-netpol-lkboot "" "${S3}" 8333)"
expect_blocked "streaming flink-sql-submit stand-in -> ${S3}:8888 (client egress: flink-sql-submit-egress allows seaweedfs 8333 only)" \
  "$(tcp_state streaming st-netpol-sqlsub "" "${S3}" 8888)"
expect_blocked "lakehouse lakekeeper-bootstrap stand-in -> ${S3}:8888 (client egress: lakekeeper-bootstrap-egress allows seaweedfs 8333 only)" \
  "$(tcp_state lakehouse st-netpol-lkboot "" "${S3}" 8888)"
# lakekeeper: the real pod is distroless (no shell to exec). The stand-in carries app=lakekeeper, which the lakekeeper
# Service selects, so it never becomes Ready (readiness probe `false`) and must not appear as a ready endpoint.
probe lakehouse st-netpol-lk app=lakekeeper notready
LK_IP="$(pod_ip lakehouse st-netpol-lk)"
if kubectl -n lakehouse get endpointslices -l kubernetes.io/service-name=lakekeeper \
    -o jsonpath='{range .items[*].endpoints[?(@.conditions.ready==true)]}{.addresses[0]}{"\n"}{end}' | grep -qx "${LK_IP}"; then
  log_error "the lakekeeper stand-in ${LK_IP} is a ready endpoint of the lakekeeper Service: aborting"
  exit 1
fi
expect_connected "lakehouse lakekeeper stand-in (not a ready endpoint) -> ${S3}:8333" "$(tcp_state lakehouse st-netpol-lk "" "${S3}" 8333)"
expect_blocked "lakehouse lakekeeper stand-in -> ${S3}:8888 (client egress: lakekeeper-egress allows seaweedfs 8333 only)" \
  "$(tcp_state lakehouse st-netpol-lk "" "${S3}" 8888)"
kubectl -n lakehouse delete pod st-netpol-lk --grace-period=1 --wait=true --timeout=60s >/dev/null 2>&1 || true

log_info "6. postgres-backup-bucket-egress: the hook's path, with an authenticated read-only S3 request..."
# The stand-in gets the provisioner credential exactly as the hook does (02a-postgres-backup-bucket.yaml: env
# S3_ACCESS_KEY/S3_SECRET_KEY from secretKeyRef) and builds its 0600 netrc inside the pod, so the credential never
# passes through the host, argv or stdin (#738: a netrc piped in over `kubectl exec -i` could arrive empty with exit
# 0, and the request then went out unsigned -> 403 AccessDenied). The host checks only that both keys exist and are
# non-empty (key names only, never a value), so a missing key fails here instead of as a CreateContainerConfigError
# readiness timeout.
BUCKET_CRED="postgres-backup-provisioner-credential"
# shellcheck disable=SC2016 # a kubectl go-template, not shell expansion
cred_keys="$(kubectl -n "${NS}" get secret "${BUCKET_CRED}" \
  -o go-template='{{range $k, $v := .data}}{{if $v}}{{$k}}{{"\n"}}{{end}}{{end}}' 2>/dev/null || true)"
for key in access-key secret-key; do
  if ! grep -qx -- "${key}" <<<"${cred_keys}"; then
    log_error "${NS}/${BUCKET_CRED} is missing or has no non-empty '${key}' (the postgres-backup-bucket hook needs it)"
    exit 1
  fi
done
BUCKET_ENV="$(printf '[{"name":"S3_ACCESS_KEY","valueFrom":{"secretKeyRef":{"name":"%s","key":"access-key"}}},{"name":"S3_SECRET_KEY","valueFrom":{"secretKeyRef":{"name":"%s","key":"secret-key"}}}]' "${BUCKET_CRED}" "${BUCKET_CRED}")"
probe "${NS}" st-netpol-bucket app=postgres-backup-bucket "" "${BUCKET_ENV}"
expect_connected "postgres-backup-bucket stand-in -> ${S3}:8333" "$(tcp_state "${NS}" st-netpol-bucket "" "${S3}" 8333)"
# printf is a shell builtin in the stand-in, so the values are on no process argv; the check prints only a verdict.
# shellcheck disable=SC2016 # expanded by the remote sh, not here
netrc_state="$(kubectl -n "${NS}" exec st-netpol-bucket -- sh -c 'umask 077
printf "machine %s\nlogin %s\npassword %s\n" "$1" "${S3_ACCESS_KEY:-}" "${S3_SECRET_KEY:-}" > /tmp/s3.netrc
if [ "$(grep -c "^login [^[:space:]]" /tmp/s3.netrc)" = 1 ] && [ "$(grep -c "^password [^[:space:]]" /tmp/s3.netrc)" = 1 ]; then
  echo netrc-ok
else
  echo netrc-incomplete
fi' _ "${S3}" </dev/null 2>/dev/null || true)"
if [[ -z "${netrc_state}" ]]; then
  # No verdict at all: the exec itself failed (transport error, container restarting), not the credential.
  log_error "could not exec into ${NS}/st-netpol-bucket to build /tmp/s3.netrc (no verdict printed); re-run, and check the pod with 'kubectl -n ${NS} describe pod st-netpol-bucket'"
  exit 1
fi
if [[ "${netrc_state}" != netrc-ok ]]; then
  log_error "credential not delivered to the stand-in: ${NS}/${BUCKET_CRED} did not yield exactly one non-empty login and password line in /tmp/s3.netrc (got '${netrc_state}')"
  exit 1
fi
# GET ?location is a read-only bucket call that the provisioner's Admin:<bucket> covers; the body is kept in the
# stand-in so a refusal can be reported by its S3 error code (never a credential).
code="$(kubectl -n "${NS}" exec st-netpol-bucket -- curl -s --max-time 8 -o /tmp/s3.body -w '%{http_code}' \
  --netrc-file /tmp/s3.netrc --aws-sigv4 "aws:amz:us-east-1:s3" "http://${S3}:8333/${BACKUP_BUCKET}?location=" \
  </dev/null 2>/dev/null || true)"
if [[ "${code}" != 200 ]] || ! kubectl -n "${NS}" exec st-netpol-bucket -- grep -q LocationConstraint /tmp/s3.body; then
  s3err="$(kubectl -n "${NS}" exec st-netpol-bucket -- sed -n 's#.*<Code>\([A-Za-z]*\)</Code>.*#\1#p' /tmp/s3.body 2>/dev/null || true)"
  # Measured (#738): unsigned or empty-netrc requests -> AccessDenied; unknown key -> InvalidAccessKeyId; right key
  # with a wrong or missing secret -> SignatureDoesNotMatch. SeaweedFS renders its identities at pod start.
  case "${s3err}" in
    AccessDenied) s3why="request reached S3 unsigned or the identity lacks the permission" ;;
    SignatureDoesNotMatch) s3why="secret mismatch with the S3 identity config (rendered at seaweedfs pod start; Secret changed since?)" ;;
    InvalidAccessKeyId) s3why="access key not in the S3 identity config" ;;
    "") s3why="no S3 error code in the answer" ;;
    *) s3why="unclassified S3 error" ;;
  esac
  log_error "signed GET /${BACKUP_BUCKET}?location from the postgres-backup-bucket stand-in: HTTP ${code} ${s3err} (want 200): ${s3why}"
  exit 1
fi
log_success "PASS postgres-backup-bucket stand-in: signed GET /${BACKUP_BUCKET}?location = 200 (S3 data path under the deny)."
expect_blocked "postgres-backup-bucket stand-in -> ${S3}:8888 (filer)" "$(tcp_state "${NS}" st-netpol-bucket "" "${S3}" 8888)"
expect_blocked "postgres-backup-bucket stand-in -> ${ADMIN}:9333 (master)" "$(tcp_state "${NS}" st-netpol-bucket "" "${ADMIN}" 9333)"
expect_blocked "postgres-backup-bucket stand-in -> ${COPY}:8888" "$(tcp_state "${NS}" st-netpol-bucket "" "${COPY}" 8888)"
expect_blocked "postgres-backup-bucket stand-in -> 1.1.1.1:443" "$(tcp_state "${NS}" st-netpol-bucket "" 1.1.1.1 443)"
kubectl -n "${NS}" exec st-netpol-bucket -- rm -f /tmp/s3.netrc /tmp/s3.body >/dev/null 2>&1 || true

log_info "7. seaweedfs-flink-fsync-egress/-ingress: the hook's weed shell ports..."
probe "${NS}" st-netpol-fsync app=seaweedfs-flink-fsync
for port in 9333 19333 8888 18888; do
  expect_connected "seaweedfs-flink-fsync stand-in -> ${ADMIN}:${port}" "$(tcp_state "${NS}" st-netpol-fsync "" "${ADMIN}" "${port}")"
done
code="$(http_code "${NS}" st-netpol-fsync "" "http://${ADMIN}:9333/cluster/status")"
if [[ "${code}" != 200 ]]; then log_error "seaweedfs-flink-fsync stand-in -> master /cluster/status: HTTP ${code}"; exit 1; fi
log_success "PASS seaweedfs-flink-fsync stand-in -> master /cluster/status = 200."
expect_blocked "seaweedfs-flink-fsync stand-in -> ${S3}:8333" "$(tcp_state "${NS}" st-netpol-fsync "" "${S3}" 8333)"
expect_blocked "seaweedfs-flink-fsync stand-in -> ${COPY}:8888" "$(tcp_state "${NS}" st-netpol-fsync "" "${COPY}" 8888)"
expect_blocked "seaweedfs-flink-fsync stand-in -> 1.1.1.1:443" "$(tcp_state "${NS}" st-netpol-fsync "" 1.1.1.1 443)"

log_info "8. seaweedfs-backup-sync-egress/-ingress and seaweedfs-backup-copy-ingress: the real follower ${SYNC_POD}..."
for target in "${ADMIN} 8888" "${ADMIN} 18888" "${COPY} 8888" "${COPY} 18888"; do
  read -r h p <<<"${target}"
  expect_connected "follower ${SYNC_POD} -> ${h}:${p}" "$(tcp_state "${NS}" "${SYNC_POD}" filer-sync "${h}" "${p}")"
done
expect_blocked "follower -> ${S3}:8333" "$(tcp_state "${NS}" "${SYNC_POD}" filer-sync "${S3}" 8333)"
expect_blocked "follower -> ${ADMIN}:9333 (master)" "$(tcp_state "${NS}" "${SYNC_POD}" filer-sync "${ADMIN}" 9333)"
expect_blocked "follower -> 1.1.1.1:443" "$(tcp_state "${NS}" "${SYNC_POD}" filer-sync 1.1.1.1 443)"

log_info "9. seaweedfs-backup-sync-metrics-ingress: VictoriaMetrics reads the follower metrics..."
VM_POD="$(newest_running platform-system app=victoria-metrics)"
if [[ -z "${VM_POD}" ]]; then log_error "no running VictoriaMetrics pod"; exit 1; fi
for port in ${SYNC_PORTS}; do
  body="$(kubectl -n platform-system exec "${VM_POD}" -c victoria-metrics -- \
    timeout 10 wget -q -T 6 -O - "http://${SYNC_METRICS}:${port}/metrics" 2>/dev/null || true)"
  if ! grep -q '^SeaweedFS_filerSync' <<<"${body}"; then
    log_error "platform-system/victoria-metrics -> ${SYNC_METRICS}:${port}/metrics: no SeaweedFS_filerSync metrics (dropped?)"
    exit 1
  fi
  log_success "PASS platform-system/victoria-metrics -> ${SYNC_METRICS}:${port}/metrics (SeaweedFS_filerSync series)."
done
up="$(kubectl -n platform-system exec "${VM_POD}" -c victoria-metrics -- \
  timeout 10 wget -q -T 6 -O - 'http://127.0.0.1:8428/api/v1/query?query=min(up%7Bjob%3D%22seaweedfs-backup-sync%22%7D)' 2>/dev/null || true)"
if ! grep -q '"value":\[[0-9.]*,"1"\]' <<<"${up}"; then
  log_error "VictoriaMetrics min(up{job=\"seaweedfs-backup-sync\"}) is not 1: ${up:0:200}"
  exit 1
fi
log_success "PASS VictoriaMetrics scrape job seaweedfs-backup-sync is up on every target."

log_info "10. seaweedfs-restore-drill-ingress..."
if [[ "${DRILL_POLICY}" != yes ]]; then
  SKIPS+=("restore drill: cnpg.restoreDrill.enabled=false, the policy is not rendered")
  log_warn "SKIP restore-drill ingress: the policy is not rendered (cnpg.restoreDrill.enabled=false)."
elif kubectl get namespace "${DRILL_NS}" >/dev/null 2>&1; then
  SKIPS+=("restore drill: namespace ${DRILL_NS} exists (a drill is running or left over); not disturbed")
  log_warn "SKIP restore-drill ingress: namespace ${DRILL_NS} already exists (tests/34 running or left over); not touched."
else
  kubectl create namespace "${DRILL_NS}" >/dev/null
  DRILL_CREATED=yes
  kubectl label namespace "${DRILL_NS}" purpose=tmp-netpol-check >/dev/null
  PROBES+=("${DRILL_NS} st-netpol-drill" "${DRILL_NS} st-netpol-drill-other")
  probe "${DRILL_NS}" st-netpol-drill "cnpg.io/cluster=${DRILL_CLUSTER}"
  probe "${DRILL_NS}" st-netpol-drill-other "cnpg.io/cluster=${DRILL_CLUSTER}-other"
  expect_connected "${DRILL_NS} pod cnpg.io/cluster=${DRILL_CLUSTER} -> ${S3}:8333" "$(tcp_state "${DRILL_NS}" st-netpol-drill "" "${S3}" 8333)"
  expect_blocked "${DRILL_NS} pod cnpg.io/cluster=${DRILL_CLUSTER} -> ${S3}:8888 (S3 only)" "$(tcp_state "${DRILL_NS}" st-netpol-drill "" "${S3}" 8888)"
  expect_blocked "${DRILL_NS} pod cnpg.io/cluster=${DRILL_CLUSTER}-other -> ${S3}:8333 (cluster label)" \
    "$(tcp_state "${DRILL_NS}" st-netpol-drill-other "" "${S3}" 8333)"
fi

if (( ${#SKIPS[@]} > 0 )); then
  log_warn "skipped: $(printf '%s; ' "${SKIPS[@]}")"
fi
log_success "[TEST 47] storage default-deny is enforced; every allow was probed live (${#SKIPS[@]} skipped)."

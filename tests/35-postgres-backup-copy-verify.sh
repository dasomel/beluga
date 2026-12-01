#!/usr/bin/env bash
# LIVE, read-only. Verifies the off-node copy of the PostgreSQL backups (D-DR-2, issue #5 D4).
#
# 1. The copy (StatefulSet seaweedfs-backup-copy) and its follower (Deployment
#    seaweedfs-backup-sync) are ready.
# 2. The copy runs on a different node than the primary SeaweedFS and every postgres-main pod, and
#    not on the control-plane node: otherwise it is not a second failure domain.
# 3. Every object in each followed bucket (seaweedfs.backupCopy.path and extraPaths, D-BCP-4) that is
#    older than COPY_LAG_MAX_SECONDS on the primary exists on the copy with the same size (and the
#    same MD5 where the filer records one).
# 4. Per bucket and per backed-up server (postgres-main, manager-db), the largest file of the oldest
#    base backup present on both sides has identical, non-empty content (streamed MD5; one retry when
#    a retention delete is in flight).
# The main path must hold backups; an extra path that has none yet on the primary (manager-db before
# its first backup) is reported and skipped, not failed.
#
# Restorability: the copy is a byte-identical replica of the bucket that tests/34 restores from.
# A restore straight from the copy is not exercised here (see docs/ha-dr-objectives.md, D-DR-2).
#
# Skips when seaweedfs.backupCopy is disabled (no StatefulSet), e.g. on a single-node lab.
# Env: COPY_LAG_MAX_SECONDS (default 300: objects younger than this may still be in flight).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"

NS=storage
VALUES="${SCRIPT_DIR}/../gitops/charts/beluga-data/values.yaml"
BUCKET_PATH="$(awk '/^  backupCopy:/{f=1;next} f&&/^    path:/{print $2;exit}' "${VALUES}")"
# extraPaths: the "      - /buckets/..." items under "    extraPaths:" inside backupCopy.
# (a read loop, not mapfile: macOS ships bash 3.2)
EXTRA_PATHS=()
while IFS= read -r p; do
  [[ -n "${p}" ]] && EXTRA_PATHS+=("${p}")
done < <(awk '/^  backupCopy:/{f=1;next} f&&/^  [^ ]/{exit} f&&/^    extraPaths:/{e=1;next} e&&/^      - /{print $2;next} e&&/^    [^ -]/{e=0}' "${VALUES}")
FILER_PORT="$(awk '/^seaweedfs:/{f=1;next} f&&/^  filerPort:/{print $2;exit}' "${VALUES}")"
LAG_MAX="${COPY_LAG_MAX_SECONDS:-300}"

log_info "[TEST 35] Off-node PostgreSQL backup copy (D-DR-2, D-BCP-4): ${BUCKET_PATH} ${EXTRA_PATHS[*]+${EXTRA_PATHS[*]}}"

if ! kubectl -n "${NS}" get statefulset seaweedfs-backup-copy >/dev/null 2>&1; then
  log_warn "SKIP [TEST 35]: StatefulSet ${NS}/seaweedfs-backup-copy not found (seaweedfs.backupCopy.enabled=false?)"
  exit 0
fi

log_info "1. Checking that the copy and the follower are ready..."
kubectl -n "${NS}" rollout status statefulset/seaweedfs-backup-copy --timeout=120s >/dev/null
kubectl -n "${NS}" rollout status deployment/seaweedfs-backup-sync --timeout=120s >/dev/null
log_success "Copy and follower are ready."

log_info "2. Checking placement (second failure domain)..."
COPY_NODE="$(kubectl -n "${NS}" get pod -l app=seaweedfs-backup-copy -o jsonpath='{.items[0].spec.nodeName}')"
PRIMARY_NODE="$(kubectl -n "${NS}" get pod -l app=seaweedfs -o jsonpath='{.items[0].spec.nodeName}')"
PG_NODES="$(kubectl -n database get pod -l cnpg.io/cluster=postgres-main -o jsonpath='{range .items[*]}{.spec.nodeName}{"\n"}{end}')"
if [[ -z "${COPY_NODE}" || -z "${PRIMARY_NODE}" || -z "${PG_NODES}" ]]; then
  # No postgres-main pod would make the node comparison below pass vacuously.
  log_error "Could not read pod placement (copy='${COPY_NODE}', primary='${PRIMARY_NODE}', postgres-main='${PG_NODES//$'\n'/ }')."
  exit 1
fi
if [[ "${COPY_NODE}" == "${PRIMARY_NODE}" ]] || grep -qx "${COPY_NODE}" <<<"${PG_NODES}"; then
  log_error "The copy runs on ${COPY_NODE}, which also hosts the primary SeaweedFS (${PRIMARY_NODE}) or postgres-main (${PG_NODES//$'\n'/ })."
  exit 1
fi
if kubectl get node "${COPY_NODE}" -o jsonpath='{.metadata.labels}' | grep -q 'node-role.kubernetes.io/control-plane'; then
  log_error "The copy runs on the control-plane node ${COPY_NODE}."
  exit 1
fi
log_success "Copy on ${COPY_NODE}; primary SeaweedFS on ${PRIMARY_NODE}; postgres-main on ${PG_NODES//$'\n'/ }."

log_info "3. Comparing each followed bucket on both filers (objects older than ${LAG_MAX}s must match)..."
for entry in "${BUCKET_PATH}:1" ${EXTRA_PATHS[@]+"${EXTRA_PATHS[@]/%/:0}"}; do
  bucket_path="${entry%:*}"
  required="${entry##*:}"
  log_info "   ${bucket_path}"
  rc=0
python3 - "${NS}" "${bucket_path}" "${FILER_PORT}" "${LAG_MAX}" "${required}" <<'PY' || rc=$?
import json
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import quote

ns, root, port, lag_max, required = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5] == "1"
DIR_BIT = 1 << 31


def fetch(host, path):
    """GET a filer URL from inside the follower pod (the only pod allowed to reach both filers)."""
    cmd = ["kubectl", "-n", ns, "exec", "deploy/seaweedfs-backup-sync", "-c", "filer-sync", "--",
           "wget", "-qO-", "--header=Accept: application/json", f"http://{host}:{port}{path}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        # The bucket directory itself does not exist (yet) on that filer: wget reports 404.
        if "404" in out.stderr and path.startswith(quote(root) + "/?"):
            return '{"Entries": []}'
        raise subprocess.CalledProcessError(out.returncode, cmd, out.stdout, out.stderr)
    return out.stdout


def walk(host):
    files, todo = {}, [root]
    while todo:
        d = todo.pop()
        last = ""
        while True:
            url = quote(d) + "/?limit=1000" + (f"&lastFileName={quote(last)}" if last else "")
            page = json.loads(fetch(host, url))
            for e in page.get("Entries") or []:
                if e["Mode"] & DIR_BIT:
                    todo.append(e["FullPath"])
                else:
                    files[e["FullPath"]] = (e["FileSize"], e.get("Md5"), e["Mtime"])
            if not page.get("ShouldDisplayLoadMore"):
                break
            last = page["LastFileName"]
    return files


def age(mtime):
    """Seconds since a filer Mtime such as 2026-11-28T02:00:17.641463874Z (any fraction length)."""
    base = mtime.rstrip("Z").split(".")[0]
    ts = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds()


a = walk("seaweedfs-admin")
b = walk("seaweedfs-backup-copy")
settled = {p: v for p, v in a.items() if age(v[2]) > lag_max}
missing = [p for p in settled if p not in b]
differ = [p for p in settled if p in b and (b[p][0] != a[p][0] or (a[p][1] and b[p][1] and a[p][1] != b[p][1]))]
extra = [p for p in b if p not in a]
newest_a = min((age(v[2]) for v in a.values()), default=None)
newest_b = min((age(v[2]) for v in b.values()), default=None)
print(f"primary: {len(a)} objects, {sum(v[0] for v in a.values())} bytes; copy: {len(b)} objects, "
      f"{sum(v[0] for v in b.values())} bytes; settled (> {lag_max}s): {len(settled)}")
print(f"newest object age: primary {newest_a and round(newest_a)}s, copy {newest_b and round(newest_b)}s")
if extra:
    print(f"note: {len(extra)} object(s) on the copy are no longer on the primary (delete still in flight?)")
for label, items in (("missing on the copy", missing), ("different on the copy", differ)):
    for p in items[:10]:
        print(f"{label}: {p}")
if not settled:
    print(f"no settled object on the primary under {root}: nothing to compare")
    sys.exit(1 if required else 3)
if missing or differ:
    sys.exit(1)
PY
  case "${rc}" in
    0) log_success "Every settled object under ${bucket_path} on the primary is on the copy with the same size." ;;
    3) log_warn "No settled object under ${bucket_path} on the primary yet (no backup taken); skipped." ;;
    *) exit 1 ;;
  esac
done

log_info "4. Streaming each server's oldest common base backup's largest file from both filers and comparing MD5..."
# Runs in the follower pod (the only pod allowed to reach both filers). pipefail: a failed download must
# not turn into the MD5 of empty input.
in_follower() { kubectl -n "${NS}" exec deploy/seaweedfs-backup-sync -c filer-sync -- sh -c "set -o pipefail; $1"; }
list_json() { in_follower "wget -qO- --header='Accept: application/json' 'http://$1:${FILER_PORT}$2/?limit=1000'"; }
EMPTY_MD5=d41d8cd98f00b204e9800998ecf8427e
compare_base_backups() {
  local bucket_path="$1" required="$2" servers server obj file sum_a sum_b attempt verified checked=0
  servers="$(list_json seaweedfs-backup-copy "${bucket_path}" 2>/dev/null \
    | python3 -c 'import json,sys; d=sys.stdin.read().strip(); [print(x["FullPath"]) for x in (json.loads(d) if d else {}).get("Entries") or [] if x["Mode"] & (1<<31)]' || true)"
  for server in ${servers}; do
    verified=""
    for attempt in 1 2; do
      # The oldest base backup present on both sides: retention may be deleting the oldest one on
      # the primary while the copy still has it (the delete is in flight), which is not a copy failure.
      list_json seaweedfs-admin "${server}/base" > "${CHECK_DIR}/base-a.json" 2>/dev/null || : > "${CHECK_DIR}/base-a.json"
      list_json seaweedfs-backup-copy "${server}/base" > "${CHECK_DIR}/base-b.json" 2>/dev/null || : > "${CHECK_DIR}/base-b.json"
      # Empty files are tolerated above (bucket not there yet); a parse failure is reported.
      if ! obj="$(python3 -c '
import json, sys
def names(f):
    d = open(f).read().strip()
    return {e["FullPath"] for e in (json.loads(d) if d else {}).get("Entries") or []}
common = sorted(names(sys.argv[1]) & names(sys.argv[2]))
print(common[0] if common else "")
' "${CHECK_DIR}/base-a.json" "${CHECK_DIR}/base-b.json")"; then
        log_error "Could not parse the base backup listings of ${server}."
        return 1
      fi
      [[ -n "${obj}" ]] || break
      # A failed listing or unparsable reply must fail loudly, not abort silently under set -e.
      if ! file="$(list_json seaweedfs-backup-copy "${obj}" \
        | python3 -c 'import json,sys; e=[x for x in json.load(sys.stdin).get("Entries") or [] if not x["Mode"] & (1<<31)]; print(max(e, key=lambda x: x["FileSize"])["FullPath"] if e else "")')"; then
        log_error "Could not list ${obj} on the copy (filer request or JSON parse failed)."
        return 1
      fi
      if [[ -z "${file}" ]]; then
        log_error "No file in ${obj} on the copy."
        return 1
      fi
      if sum_a="$(in_follower "wget -qO- 'http://seaweedfs-admin:${FILER_PORT}${file}' | md5sum" | cut -d' ' -f1)" &&
         sum_b="$(in_follower "wget -qO- 'http://seaweedfs-backup-copy:${FILER_PORT}${file}' | md5sum" | cut -d' ' -f1)"; then
        verified=1
        break
      fi
      log_warn "Reading ${file} failed (attempt ${attempt}); a retention delete may be in flight, listing again..."
      sleep 5
    done
    [[ -n "${obj}" ]] || continue
    if [[ -z "${verified}" ]]; then
      log_error "Could not read ${file} from both filers."
      return 1
    fi
    if [[ -z "${sum_a}" || "${sum_a}" == "${EMPTY_MD5}" || "${sum_a}" != "${sum_b}" ]]; then
      log_error "Content differs or is empty for ${file}: primary ${sum_a:-none}, copy ${sum_b:-none}."
      return 1
    fi
    log_success "Oldest common base backup's largest file ${file} has identical content on both (md5 ${sum_a})."
    checked=$((checked + 1))
  done
  if [[ "${checked}" -eq 0 ]]; then
    if [[ "${required}" == "1" ]]; then
      log_error "No base backup directory under ${bucket_path} present on both the primary and the copy."
      return 1
    fi
    log_warn "No base backup under ${bucket_path} on both sides yet; skipped."
  fi
}
compare_base_backups "${BUCKET_PATH}" 1
for bucket_path in ${EXTRA_PATHS[@]+"${EXTRA_PATHS[@]}"}; do
  compare_base_backups "${bucket_path}" 0
done
log_success "[TEST 35] Off-node backup copy verified."

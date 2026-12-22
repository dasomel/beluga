#!/usr/bin/env bash
# Scratch crash test for the SeaweedFS per-path fsync rule (#412, D-FSYNC-1).
#
# Question: once SeaweedFS answers 200 to an S3 PUT, is the object still readable after the
# page cache is lost? Measured on 2026-11-30 with SeaweedFS 4.41: no, with or without the rule
# (docs/runbooks/flink-ha-broken-checkpoint.md has the numbers). The default cycles therefore
# exit 1 by design until a configuration that keeps acknowledged PUTs exists.
#
# Method (the xfstests dm-flakey technique): a throwaway SeaweedFS runs on an XFS filesystem
# that sits on a device-mapper device over a loop file. After a batch of PUTs the device is
# switched to `flakey ... drop_writes` (every later write is silently discarded), SeaweedFS is
# SIGKILLed and the filesystem is unmounted. Whatever was only in the page cache is gone, exactly
# as after a power cut, and whatever was fsynced stays. The device is switched back, the
# filesystem is mounted again, SeaweedFS restarts and every object is read back.
#
# Every cycle starts from a fresh filesystem and a fresh SeaweedFS, so cycles cannot influence each
# other (an fsync of one needle flushes the whole volume file, and a crashed instance is not a
# clean starting point). FSYNC_TEST_CYCLES lists them, in order:
#   control        no fsync rule, default filer store (leveldb2)
#   fsync          `fs.configure -locationPrefix=<prefix> -fsync` (the #429 rule), leveldb2
#   syncattr       no rule; `chattr +S` on the data directory before SeaweedFS starts, so every
#                  file created there (.dat, .idx, the filer's leveldb) is written synchronously
#   fsync-syncattr both
#
# Per object the result is one of: ok, entry_lost (the filer entry is gone but the needle is still
# readable on the volume server by the file id recorded before the crash), needle_lost (entry
# present, data missing or wrong), both_lost. `earlier_synced_ok` says whether an object that was
# written and `sync`ed before the batch is still readable: losing it means the crash also damaged
# data that was already on disk (it shares volume files with the batch).
# The harness checks itself in every cycle with two plain files written next to the data just
# before the crash: the one written with fsync must survive and the one without must not.
#
# Blast radius: one loop file, one device-mapper device, one host-network containerd container
# bound to 127.0.0.1 on ports the platform does not use. It never touches the platform's
# SeaweedFS, its PVC or any pod. Run as root on a lab node (not through kubectl):
#   sudo bash seaweedfs-fsync-crash-test.sh            # run the cycles, then clean up
#   sudo bash seaweedfs-fsync-crash-test.sh --cleanup  # only remove leftovers of a failed run
# FSYNC_TEST_STRACE=1 attaches strace to the scratch SeaweedFS during each batch and reports how
# many fsync/fdatasync calls it made (`fsync_calls` in the RESULT line).
# Exit: 0 PASS (every non-control cycle kept everything and the control lost something),
#       1 FAIL (a non-control cycle lost an acknowledged object),
#       2 INCONCLUSIVE (the control lost nothing, or the harness self-check failed),
#       3 setup/usage error.
set -euo pipefail

# D-UPS-17 (#103): the deployed SeaweedFS pin (VERSIONS.md), fully qualified for ctr. ctr stores and matches the
# image under exactly this name, so pull it with that name first (the preflight below says how).
# D-UPS-20: not overridable from the environment (FSYNC_TEST_IMAGE is no longer read); testing another image is a
# reviewed change of this line and its VERSIONS.md record.
IMAGE="docker.io/chrislusf/seaweedfs:4.57@sha256:ac75168c58bd25cb9a01ae7e41647373c53a20894ed5696f3aa2d17f12a29e6f"
WORKDIR="${FSYNC_TEST_WORKDIR:-/var/tmp/beluga-fsync-crash-test}"
OBJECTS="${FSYNC_TEST_OBJECTS:-20}"
OBJECT_BYTES="${FSYNC_TEST_OBJECT_BYTES:-6640}"   # size of the HA handle lost in #412
CYCLES="${FSYNC_TEST_CYCLES:-control fsync}"
STRACE="${FSYNC_TEST_STRACE:-0}"
DIAG="${FSYNC_TEST_DIAG:-0}"
SETTLE_SECONDS="${FSYNC_TEST_SETTLE_SECONDS:-60}"
FRESH_BUCKET="${FSYNC_TEST_FRESH_BUCKET:-0}"
DM_NAME="beluga-fsync-crash-test"
CONTAINER="beluga-fsync-crash-test"
BUCKET="scratch"
BATCH_BUCKET="${BUCKET}"
# The chart's init container commands (gitops/charts/beluga-data/templates/01-seaweedfs.yaml);
# tests/test_seaweedfs_sync_writes.py pins that both copies stay identical.
# shellcheck disable=SC2016  # expanded by sh inside the container, not here
SYNC_DIR_CMD='set -eu; chattr +S /data; lsattr -d /data | awk "\$1 ~ /S/ { ok = 1 } END { exit !ok }"'
# shellcheck disable=SC2016  # expanded by sh inside the container, not here
SYNC_FILES_CMD='set -eu; find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -exec chattr +S {} +; foreign=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) ! -user 1000 -print); [ -z "$foreign" ]; total=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -print | wc -l); flagged=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -exec lsattr -d {} + | awk "\$1 ~ /S/" | wc -l); [ "$total" -eq "$flagged" ]; echo "sync attribute set on $flagged/$total entries"'
S3_PORT=28333
MASTER_PORT=29333
VOLUME_PORT=28080
FILER_PORT=28888
S3="http://127.0.0.1:${S3_PORT}"
FILER="http://127.0.0.1:${FILER_PORT}"
VOLUME="http://127.0.0.1:${VOLUME_PORT}"
IMG="${WORKDIR}/disk.img"
MNT="${WORKDIR}/mnt"
PAYLOADS="${WORKDIR}/payloads"
MARKER="${WORKDIR}/.beluga-fsync-crash-test"
CTR=(k3s ctr -n k8s.io)

log() { printf '[fsync-crash-test] %s\n' "$*"; }
die() { log "ERROR: $*"; exit 3; }

stop_weed() {
  "${CTR[@]}" task kill -s SIGKILL "${CONTAINER}" >/dev/null 2>&1 || true
  local _
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    "${CTR[@]}" task ls 2>/dev/null | awk -v c="${CONTAINER}" '$1==c && $3=="RUNNING"{found=1} END{exit !found}' || break
    sleep 0.5
  done
  "${CTR[@]}" task delete "${CONTAINER}" >/dev/null 2>&1 || true
  "${CTR[@]}" container delete "${CONTAINER}" >/dev/null 2>&1 || true
}

check_workdir() {
  # The work directory is unmounted and removed recursively, so it must be a scratch path.
  case "${WORKDIR}" in
    *..*|*//*) die "FSYNC_TEST_WORKDIR must not contain '..' or '//'" ;;
    /var/tmp/?*|/tmp/?*) ;;
    *) die "FSYNC_TEST_WORKDIR must be under /var/tmp or /tmp" ;;
  esac
}

teardown_stack() {
  stop_weed
  # Only a directory this script created (it carries the marker) is unmounted or emptied.
  if [[ -f "${MARKER}" ]] && mountpoint -q "${MNT}"; then umount "${MNT}"; fi
  if dmsetup info "${DM_NAME}" >/dev/null 2>&1; then dmsetup remove "${DM_NAME}"; fi
  if [[ -f "${MARKER}" && -f "${IMG}" ]]; then
    local loop
    for loop in $(losetup -j "${IMG}" | cut -d: -f1); do losetup -d "${loop}"; done
    rm -f "${IMG}"
  fi
}

cleanup() {
  set +e
  teardown_stack
  if [[ -f "${MARKER}" ]]; then
    rm -rf "${WORKDIR}"
  elif [[ -e "${WORKDIR}" ]]; then
    log "not removing ${WORKDIR}: it has no marker file from this script"
  fi
  set -e
}

preflight() {
  [[ "$(id -u)" == 0 ]] || die "run as root"
  local tool
  for tool in k3s dmsetup losetup blockdev mkfs.xfs chattr curl sha256sum mountpoint python3 ss; do
    command -v "${tool}" >/dev/null || die "missing tool: ${tool}"
  done
  if [[ "${STRACE}" == 1 ]]; then command -v strace >/dev/null || die "missing tool: strace"; fi
  modprobe dm_flakey || die "dm_flakey kernel module not available"
  "${CTR[@]}" images ls -q | grep -qx "${IMAGE}" || die "image ${IMAGE} not present on this node (k3s ctr -n k8s.io images pull ${IMAGE})"
  dmsetup info "${DM_NAME}" >/dev/null 2>&1 && die "device ${DM_NAME} exists; run --cleanup first"
  [[ -e "${WORKDIR}" ]] && die "${WORKDIR} exists; run --cleanup first"
  local port
  for port in "${S3_PORT}" "${MASTER_PORT}" "${VOLUME_PORT}" "${FILER_PORT}" \
              $((MASTER_PORT + 10000)) $((VOLUME_PORT + 10000)) $((FILER_PORT + 10000)); do
    if ss -ltn | awk '{print $4}' | grep -q ":${port}\$"; then die "port ${port} is in use"; fi
  done
}

table() {  # table linear|drop
  if [[ "$1" == linear ]]; then
    echo "0 ${SECTORS} linear ${LOOP} 0"
  else
    # up interval 0, down interval 1: always "down"; drop_writes discards writes without errors.
    echo "0 ${SECTORS} flakey ${LOOP} 0 0 1 1 drop_writes"
  fi
}

switch_table() {
  # --nolockfs --noflush: a normal suspend freezes the filesystem, which would flush the dirty
  # pages this test needs to lose.
  dmsetup suspend --nolockfs --noflush "${DM_NAME}"
  table "$1" | dmsetup load "${DM_NAME}"
  dmsetup resume "${DM_NAME}"
}

start_weed() {
  WEED_STARTS=$((${WEED_STARTS:-0} + 1))
  WEED_LOG="${WORKDIR}/weed-${WEED_STARTS}.log"
  "${CTR[@]}" run -d --net-host --log-uri "file://${WEED_LOG}" ${WEED_USER:+--user "${WEED_USER}"} \
    --mount "type=bind,src=${MNT},dst=/data,options=rbind:rw" \
    "${IMAGE}" "${CONTAINER}" \
    weed server -dir=/data -ip=127.0.0.1 -ip.bind=127.0.0.1 \
    -master.port="${MASTER_PORT}" -volume.port="${VOLUME_PORT}" \
    -filer -filer.port="${FILER_PORT}" -s3 -s3.port="${S3_PORT}" \
    -master.volumeSizeLimitMB=64 -volume.max=16 >/dev/null
  local _
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null --max-time 2 "${S3}/" 2>/dev/null; then return 0; fi
    sleep 1
  done
  die "scratch SeaweedFS did not answer on ${S3}"
}

weed_shell() {
  "${CTR[@]}" task exec --exec-id "shell-$$-${RANDOM}" "${CONTAINER}" \
    sh -c "printf '%s\n' \"\$1\" | weed shell -master=127.0.0.1:${MASTER_PORT} -filer=127.0.0.1:${FILER_PORT}" sh "$1"
}

build_stack() {  # build_stack <syncattr yes|no> <mount options or "">
  mkdir -p "${MNT}" "${PAYLOADS}"
  truncate -s 2G "${IMG}"
  LOOP="$(losetup -f --show "${IMG}")"
  SECTORS="$(blockdev --getsz "${LOOP}")"
  table linear | dmsetup create "${DM_NAME}"
  mkfs.xfs -q "/dev/mapper/${DM_NAME}"
  MOUNT_OPTS="$2"
  mount ${MOUNT_OPTS:+-o "${MOUNT_OPTS}"} "/dev/mapper/${DM_NAME}" "${MNT}"
  mkdir "${MNT}/harness"
  chmod 0777 "${MNT}"   # like the platform PVC root: owned by root, writable by the SeaweedFS uid
  if [[ "$1" == yes ]]; then chattr +S "${MNT}"; fi
  start_weed
  [[ "$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "${S3}/${BUCKET}")" == 200 ]] || die "bucket create failed"
}

first_fid() {  # first chunk file id of an object, from the filer's entry metadata; empty if none
  curl -sS --max-time 20 "${FILER}/buckets/${BATCH_BUCKET}/$1?metadata=true" 2>/dev/null |
    python3 -c 'import json,sys
try:
    chunks = json.load(sys.stdin).get("chunks") or []
    print(chunks[0].get("file_id", "") if chunks else "")
except (ValueError, AttributeError):
    print("")'
}

put_batch() {  # put_batch <prefix>; every PUT must be acknowledged with 200; sets PUT_MS FSYNC_CALLS
  local prefix="$1" i code started pid tracer=""
  FSYNC_CALLS=na
  if [[ "${STRACE}" == 1 ]]; then
    pid="$("${CTR[@]}" task ls | awk -v c="${CONTAINER}" '$1==c{print $2}')"
    strace -f -qq -e trace=fsync,fdatasync,pwrite64 -o "${WORKDIR}/strace.log" -p "${pid}" &
    tracer=$!
    sleep 1
  fi
  for i in $(seq 1 "${OBJECTS}"); do
    head -c "${OBJECT_BYTES}" /dev/urandom > "${PAYLOADS}/${prefix}-${i}"
  done
  started="$(date +%s%N)"
  for i in $(seq 1 "${OBJECTS}"); do
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 300 -T "${PAYLOADS}/${prefix}-${i}" "${S3}/${BATCH_BUCKET}/${prefix}/obj-${i}")"
    [[ "${code}" == 200 ]] || die "PUT ${prefix}/obj-${i} answered ${code}"
  done
  PUT_MS=$(( ($(date +%s%N) - started) / 1000000 / OBJECTS ))
  if [[ -n "${tracer}" ]]; then
    sleep 1
    kill "${tracer}" 2>/dev/null || true
    wait "${tracer}" 2>/dev/null || true
    # pwrite64 is traced only to prove the tracer saw the process: no writes means no evidence.
    if grep -q 'pwrite64(' "${WORKDIR}/strace.log"; then
      FSYNC_CALLS="$(grep -cE 'f(data)?sync\(' "${WORKDIR}/strace.log" || true)"
    else
      FSYNC_CALLS="tracer-saw-no-writes"
    fi
  fi
  # Reads only: remember where each needle is, to tell a lost entry from a lost needle later.
  for i in $(seq 1 "${OBJECTS}"); do
    first_fid "${prefix}/obj-${i}" > "${PAYLOADS}/${prefix}-${i}.fid"
  done
}

crash() {  # sets HARNESS_OK
  # Self-check files live in their own directory, created before any chattr, so they never carry
  # the sync attribute.
  dd if=/etc/services of="${MNT}/harness/fsynced" conv=fsync status=none
  cp /etc/services "${MNT}/harness/unsynced"
  switch_table drop
  stop_weed
  umount "${MNT}"
  switch_table linear
  mount ${MOUNT_OPTS:+-o "${MOUNT_OPTS}"} "/dev/mapper/${DM_NAME}" "${MNT}"   # XFS log recovery runs here
  HARNESS_OK=no
  if cmp -s /etc/services "${MNT}/harness/fsynced"; then
    if [[ -n "${MOUNT_OPTS}" ]]; then
      # On a sync mount every write is synchronous, so the "unsynced" file must survive too; the
      # crash simulation itself is vouched for by the control cycle of the same run.
      if cmp -s /etc/services "${MNT}/harness/unsynced"; then HARNESS_OK=yes; fi
    elif ! cmp -s /etc/services "${MNT}/harness/unsynced"; then
      HARNESS_OK=yes
    fi
  fi
  start_weed
}

matches() {  # matches <url> <payload file>: 200 and identical content
  local code
  : > "${WORKDIR}/read"
  code="$(curl -sS -o "${WORKDIR}/read" -w '%{http_code}' --max-time 300 "$1" 2>/dev/null || true)"
  [[ "${code}" == 200 && "$(sha256sum < "${WORKDIR}/read")" == "$(sha256sum < "$2")" ]]
}

verify_batch() {  # sets OK ENTRY_LOST NEEDLE_LOST BOTH_LOST
  local prefix="$1" i fid entry needle
  OK=0; ENTRY_LOST=0; NEEDLE_LOST=0; BOTH_LOST=0
  for i in $(seq 1 "${OBJECTS}"); do
    if matches "${S3}/${BATCH_BUCKET}/${prefix}/obj-${i}" "${PAYLOADS}/${prefix}-${i}"; then OK=$((OK + 1)); continue; fi
    entry=no; needle=no
    if [[ -n "$(first_fid "${prefix}/obj-${i}")" ]]; then entry=yes; fi
    fid="$(cat "${PAYLOADS}/${prefix}-${i}.fid")"
    if [[ -n "${fid}" ]] && matches "${VOLUME}/${fid}" "${PAYLOADS}/${prefix}-${i}"; then needle=yes; fi
    if [[ "${entry}" == no && "${needle}" == yes ]]; then ENTRY_LOST=$((ENTRY_LOST + 1))
    elif [[ "${entry}" == yes ]]; then NEEDLE_LOST=$((NEEDLE_LOST + 1))
    else BOTH_LOST=$((BOTH_LOST + 1))
    fi
  done
}

run_cycle() {  # run_cycle <name>; sets CYCLE_LOST HARNESS_OK
  local name="$1" syncattr=no rule=no mountopts=""
  WEED_USER=""
  # The platform runs SeaweedFS as uid 1000 on a root-owned data directory.
  if [[ "${name}" == latesyncattr ]]; then WEED_USER="1000:1000"; fi
  if [[ "${name}" == syncattr || "${name}" == fsync-syncattr ]]; then syncattr=yes; fi
  if [[ "${name}" == fsync* ]]; then rule=yes; fi
  if [[ "${name}" == mountsync ]]; then mountopts="sync,dirsync"; fi
  build_stack "${syncattr}" "${mountopts}"
  if [[ "${rule}" == yes ]]; then
    weed_shell "fs.configure -locationPrefix=/buckets/${BUCKET}/${name}/ -fsync -apply" >/dev/null
    local attempt visible=no
    for attempt in 1 2 3 4 5; do
      if weed_shell "fs.configure" | grep -q '"fsync": true'; then visible=yes; break; fi
      sleep 1
    done
    [[ "${visible}" == yes ]] || die "fsync rule not visible in fs.configure after ${attempt} attempts"
  fi
  # Bucket, volume allocation, rule and one object reach disk first: only the batch is at risk.
  head -c "${OBJECT_BYTES}" /dev/urandom > "${PAYLOADS}/${name}-warmup"
  curl -fsS -o /dev/null -T "${PAYLOADS}/${name}-warmup" "${S3}/${BUCKET}/${name}/warmup"
  sync
  if [[ "${name}" == latesyncattr ]]; then
    # The platform case: data already exists, then the attribute is applied recursively with the
    # image's own chattr (what the chart's init container runs) and SeaweedFS starts again.
    stop_weed
    # Same two steps and identities as the chart's init containers (D-FSYNC-4):
    # 1. sync-data-dir: root with no capability, flags the root-owned data directory itself;
    # 2. sync-data-files: uid 1000 with no capabilities, flags everything inside (it owns it all).
    # ctr has no "drop ALL", so every containerd default capability except the kept one is dropped.
    local cap drops=() dropall=()
    for cap in CHOWN DAC_OVERRIDE FSETID MKNOD NET_RAW SETGID SETUID SETFCAP SETPCAP NET_BIND_SERVICE SYS_CHROOT KILL AUDIT_WRITE; do
      drops+=(--cap-drop "CAP_${cap}")
    done
    dropall=("${drops[@]}" --cap-drop CAP_FOWNER)
    # The harness directory is created by this script as root; hand it to the SeaweedFS uid so the
    # chart's unprivileged step runs unchanged, and clear its flag again below.
    chown -R 1000:1000 "${MNT}/harness"
    "${CTR[@]}" run --rm --user 0:0 "${dropall[@]}" \
      --mount "type=bind,src=${MNT},dst=/data,options=rbind:rw" \
      "${IMAGE}" "${CONTAINER}-chattr-dir" sh -c "${SYNC_DIR_CMD}" || die "sync-data-dir step failed in the image"
    "${CTR[@]}" run --rm --user 1000:1000 "${dropall[@]}" \
      --mount "type=bind,src=${MNT},dst=/data,options=rbind:rw" \
      "${IMAGE}" "${CONTAINER}-chattr-files" sh -c "${SYNC_FILES_CMD}" || die "sync-data-files step failed in the image"
    # The self-check directory must stay unflagged, or its "unsynced" file would be kept.
    chattr -R -S "${MNT}/harness"
    lsattr -d "${MNT}" | grep -q 'S' || die "sync attribute not set on the data directory"
    if lsattr -R "${MNT}" 2>/dev/null | grep -E '^[-A-Za-z]+ ' | grep -v '/harness' | awk '{print $1}' | grep -qv 'S'; then
      die "sync attribute missing on an existing file after chattr -R"
    fi
    syncattr=yes
    start_weed
    local waited=0
    until matches "${S3}/${BUCKET}/${name}/warmup" "${PAYLOADS}/${name}-warmup"; do
      waited=$((waited + 1)); (( waited <= SETTLE_SECONDS )) || die "warm-up object unreadable after the attribute restart"
      sleep 1
    done
  fi
  BATCH_BUCKET="${BUCKET}"
  if [[ "${FRESH_BUCKET}" == 1 ]]; then
    # The batch goes to a bucket created after the sync, so its volume files (.dat/.idx/.vif) and
    # its filer entries are created inside the window that the crash discards.
    BATCH_BUCKET="fresh"
    [[ "$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "${S3}/${BATCH_BUCKET}")" == 200 ]] || die "fresh bucket create failed"
  fi
  put_batch "${name}"
  crash
  # The S3 port answers before the volume server has re-registered its volumes with the master,
  # and a read in that window fails with "volume N not found" although the data is on disk.
  # Give the earlier, synced object up to SETTLE_SECONDS to become readable before judging.
  local earlier=no settle=0
  while (( settle <= SETTLE_SECONDS )); do
    if matches "${S3}/${BUCKET}/${name}/warmup" "${PAYLOADS}/${name}-warmup"; then earlier=yes; break; fi
    sleep 1; settle=$((settle + 1))
  done
  verify_batch "${name}"
  CYCLE_LOST=$((OBJECTS - OK))
  if [[ "${earlier}" == no ]]; then CYCLE_LOST=$((CYCLE_LOST + 1)); fi
  if [[ "${DIAG}" == 1 && "${CYCLE_LOST}" -gt 0 ]]; then
    log "DIAG files after restart:"; find "${MNT}" -maxdepth 2 -type f -printf '%s %p\n' | sort -k2 | sed 's/^/[diag] /' | head -60
    log "DIAG weed log after restart (${WEED_LOG}):"; grep -iE 'error|fail|corrupt|cannot|panic|fatal|warn|recover|load' "${WEED_LOG}" | tail -40 | sed 's/^/[diag] /'
  fi
  log "RESULT cycle=${name} rule=${rule} syncattr=${syncattr} mount_opts=${mountopts:-default} objects=${OBJECTS} ok=${OK} entry_lost=${ENTRY_LOST} needle_lost=${NEEDLE_LOST} both_lost=${BOTH_LOST} earlier_synced_ok=${earlier} settle_s=${settle} fresh_bucket=${FRESH_BUCKET} object_bytes=${OBJECT_BYTES} harness_ok=${HARNESS_OK} put_ms_avg=${PUT_MS} fsync_calls=${FSYNC_CALLS}"
  teardown_stack
  rm -rf "${PAYLOADS}"
}

main() {
  if [[ "${1:-}" == "--cleanup" ]]; then
    [[ "$(id -u)" == 0 ]] || die "run as root"
    check_workdir
    cleanup; log "cleaned up"; exit 0
  fi
  [[ $# -eq 0 ]] || die "usage: $0 [--cleanup]"
  local cycle
  for cycle in ${CYCLES}; do
    case "${cycle}" in control|fsync|syncattr|fsync-syncattr|latesyncattr|mountsync) ;; *) die "unknown cycle: ${cycle}" ;; esac
  done
  check_workdir
  preflight
  mkdir -p "${WORKDIR}"
  : > "${MARKER}"
  trap cleanup EXIT
  log "node=$(hostname) kernel=$(uname -r) image=${IMAGE} cycles='${CYCLES}'"
  local control_lost=0 rule_lost=0 harness_bad=0 controls=0 rules=0
  for cycle in ${CYCLES}; do
    run_cycle "${cycle}"
    if [[ "${HARNESS_OK}" != yes ]]; then harness_bad=1; fi
    if [[ "${cycle}" == control ]]; then controls=$((controls + 1)); control_lost=$((control_lost + CYCLE_LOST))
    else rules=$((rules + 1)); rule_lost=$((rule_lost + CYCLE_LOST))
    fi
  done
  if (( harness_bad )); then
    log "INCONCLUSIVE: the harness self-check failed (fsynced file lost or unsynced file kept), so the crash simulation is not trustworthy"
    exit 2
  fi
  if (( rule_lost > 0 )); then
    log "FAIL: ${rule_lost} acknowledged object(s) were lost in the non-control cycle(s); see the RESULT lines"
    exit 1
  fi
  if (( rules == 0 )); then
    log "INCONCLUSIVE: only control cycles ran (lost ${control_lost})"
    exit 2
  fi
  if (( controls == 0 || control_lost == 0 )); then
    log "INCONCLUSIVE: no control cycle lost anything, so these runs do not show that the configuration made the difference"
    exit 2
  fi
  log "PASS: control cycle(s) lost ${control_lost}, non-control cycle(s) lost 0 over ${rules} cycle(s)"
}

main "$@"

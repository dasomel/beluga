#!/usr/bin/env bash
# Scratch crash test for the SeaweedFS per-path fsync rule (#412, D-FSYNC-1).
#
# Question: once SeaweedFS answers 200 to an S3 PUT, is the object still readable after the
# page cache is lost? Without the rule the #412 incidents say no; with it the answer should be yes.
#
# Method (the xfstests dm-flakey technique): a throwaway SeaweedFS runs on an XFS filesystem
# that sits on a device-mapper device over a loop file. After a batch of PUTs the device is
# switched to `flakey ... drop_writes` (every later write is silently discarded), SeaweedFS is
# SIGKILLed and the filesystem is unmounted. Whatever was only in the page cache is gone, exactly
# as after a power cut, and whatever was fsynced stays. The device is switched back, the
# filesystem is mounted again, SeaweedFS restarts and every object is read back.
#
# Cycle 1 (control): no fsync rule. Cycle 2: `fs.configure -locationPrefix=<prefix> -fsync`.
# The cycles are separate on purpose: an fsync of one needle flushes the whole volume file, so
# mixing both prefixes in one batch would also persist the control objects.
#
# Blast radius: one loop file, one device-mapper device, one host-network containerd container
# bound to 127.0.0.1 on ports the platform does not use. It never touches the platform's
# SeaweedFS, its PVC or any pod. Run as root on a lab node (not through kubectl):
#   sudo bash seaweedfs-fsync-crash-test.sh            # run both cycles, then clean up
#   sudo bash seaweedfs-fsync-crash-test.sh --cleanup  # only remove leftovers of a failed run
# Exit: 0 PASS, 1 FAIL (an fsynced object was lost), 2 INCONCLUSIVE (control lost nothing),
#       3 setup/usage error.
set -euo pipefail

IMAGE="${FSYNC_TEST_IMAGE:-docker.io/chrislusf/seaweedfs:4.41}"
WORKDIR="${FSYNC_TEST_WORKDIR:-/var/tmp/beluga-fsync-crash-test}"
OBJECTS="${FSYNC_TEST_OBJECTS:-20}"
OBJECT_BYTES="${FSYNC_TEST_OBJECT_BYTES:-6640}"   # size of the HA handle lost in #412
DM_NAME="beluga-fsync-crash-test"
CONTAINER="beluga-fsync-crash-test"
BUCKET="scratch"
S3_PORT=28333
MASTER_PORT=29333
VOLUME_PORT=28080
FILER_PORT=28888
S3="http://127.0.0.1:${S3_PORT}"
IMG="${WORKDIR}/disk.img"
MNT="${WORKDIR}/mnt"
PAYLOADS="${WORKDIR}/payloads"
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

cleanup() {
  set +e
  stop_weed
  mountpoint -q "${MNT}" && umount "${MNT}"
  dmsetup info "${DM_NAME}" >/dev/null 2>&1 && dmsetup remove "${DM_NAME}"
  if [[ -f "${IMG}" ]]; then
    local loop
    for loop in $(losetup -j "${IMG}" | cut -d: -f1); do losetup -d "${loop}"; done
  fi
  rm -rf "${WORKDIR}"
  set -e
}

preflight() {
  [[ "$(id -u)" == 0 ]] || die "run as root"
  local tool
  for tool in k3s dmsetup losetup blockdev mkfs.xfs curl sha256sum mountpoint; do
    command -v "${tool}" >/dev/null || die "missing tool: ${tool}"
  done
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
  "${CTR[@]}" run -d --net-host \
    --mount "type=bind,src=${MNT},dst=/data,options=rbind:rw" \
    "${IMAGE}" "${CONTAINER}" \
    weed server -dir=/data -ip=127.0.0.1 -ip.bind=127.0.0.1 \
    -master.port="${MASTER_PORT}" -volume.port="${VOLUME_PORT}" \
    -filer -filer.port="${FILER_PORT}" -s3 -s3.port="${S3_PORT}" \
    -master.volumeSizeLimitMB=64 -volume.max=16 >/dev/null
  local _
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null --max-time 2 "${S3}/"; then return 0; fi
    sleep 1
  done
  die "scratch SeaweedFS did not answer on ${S3}"
}

weed_shell() {
  "${CTR[@]}" task exec --exec-id "shell-$$-${RANDOM}" "${CONTAINER}" \
    sh -c "printf '%s\n' \"\$1\" | weed shell -master=127.0.0.1:${MASTER_PORT} -filer=127.0.0.1:${FILER_PORT}" sh "$1"
}

put_batch() {  # put_batch <prefix>; every PUT must be acknowledged with 200
  local prefix="$1" i code
  for i in $(seq 1 "${OBJECTS}"); do
    head -c "${OBJECT_BYTES}" /dev/urandom > "${PAYLOADS}/${prefix}-${i}"
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 -T "${PAYLOADS}/${prefix}-${i}" "${S3}/${BUCKET}/${prefix}/obj-${i}")"
    [[ "${code}" == 200 ]] || die "PUT ${prefix}/obj-${i} answered ${code}"
  done
}

crash() {
  switch_table drop
  stop_weed
  umount "${MNT}"
  switch_table linear
  mount "/dev/mapper/${DM_NAME}" "${MNT}"   # XFS log recovery runs here
  start_weed
}

verify_batch() {  # verify_batch <prefix>; sets OK LOST_404 LOST_SHORT LOST_OTHER
  local prefix="$1" i code want got
  OK=0; LOST_404=0; LOST_SHORT=0; LOST_OTHER=0
  for i in $(seq 1 "${OBJECTS}"); do
    code="$(curl -sS -o "${WORKDIR}/read" -w '%{http_code}' --max-time 20 "${S3}/${BUCKET}/${prefix}/obj-${i}" || true)"
    want="$(sha256sum < "${PAYLOADS}/${prefix}-${i}")"
    got="$(sha256sum < "${WORKDIR}/read" 2>/dev/null || true)"
    if [[ "${code}" == 200 && "${want}" == "${got}" ]]; then OK=$((OK + 1))
    elif [[ "${code}" == 404 ]]; then LOST_404=$((LOST_404 + 1))
    elif [[ "$(stat -c %s "${WORKDIR}/read" 2>/dev/null || echo 0)" -lt "${OBJECT_BYTES}" ]]; then LOST_SHORT=$((LOST_SHORT + 1))
    else LOST_OTHER=$((LOST_OTHER + 1))
    fi
  done
  log "${prefix}: ok=${OK} lost_404=${LOST_404} lost_short_or_error=${LOST_SHORT} lost_other=${LOST_OTHER} of ${OBJECTS}"
}

main() {
  if [[ "${1:-}" == "--cleanup" ]]; then
    [[ "$(id -u)" == 0 ]] || die "run as root"
    cleanup; log "cleaned up"; exit 0
  fi
  [[ $# -eq 0 ]] || die "usage: $0 [--cleanup]"
  preflight
  trap cleanup EXIT
  mkdir -p "${MNT}" "${PAYLOADS}"
  truncate -s 2G "${IMG}"
  LOOP="$(losetup -f --show "${IMG}")"
  SECTORS="$(blockdev --getsz "${LOOP}")"
  table linear | dmsetup create "${DM_NAME}"
  mkfs.xfs -q "/dev/mapper/${DM_NAME}"
  mount "/dev/mapper/${DM_NAME}" "${MNT}"
  start_weed
  [[ "$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "${S3}/${BUCKET}")" == 200 ]] || die "bucket create failed"
  # Let the bucket and volume allocation reach disk so that only the PUT batch is at risk.
  curl -fsS -o /dev/null -T /etc/hostname "${S3}/${BUCKET}/warmup/obj"
  sync

  log "cycle 1 (control): ${OBJECTS} PUTs without an fsync rule, then page-cache loss"
  put_batch control
  crash
  verify_batch control
  local control_lost=$((OBJECTS - OK))

  log "cycle 2: fs.configure -fsync on /buckets/${BUCKET}/fsync/, ${OBJECTS} PUTs, then page-cache loss"
  weed_shell "fs.configure -locationPrefix=/buckets/${BUCKET}/fsync/ -fsync -apply" >/dev/null
  weed_shell "fs.configure" | grep -q '"fsync": true' || die "fsync rule not visible in fs.configure"
  curl -fsS -o /dev/null -T /etc/hostname "${S3}/${BUCKET}/fsync/warmup"
  sync
  put_batch fsync
  crash
  verify_batch fsync
  local fsync_lost=$((OBJECTS - OK))

  if (( fsync_lost > 0 )); then
    log "FAIL: ${fsync_lost} acknowledged object(s) under the fsync prefix were lost"
    exit 1
  fi
  if (( control_lost == 0 )); then
    log "INCONCLUSIVE: the control lost nothing, so this run does not show that the rule made the difference"
    exit 2
  fi
  log "PASS: control lost ${control_lost}/${OBJECTS}, fsync prefix lost 0/${OBJECTS}"
}

main "$@"

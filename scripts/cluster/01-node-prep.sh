#!/usr/bin/env bash
# Beluga Node Preparation Script

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"

log_info "Preparing node kernel and OS dependencies..."

# Disable swap
sudo swapoff -a || true
sudo sed -i '/swap/d' /etc/fstab || true

# Load kernel modules
cat <<EOF | sudo tee /etc/modules-load.d/k8s.conf
overlay
br_netfilter
EOF

sudo modprobe overlay || true
sudo modprobe br_netfilter || true

# Sysctl settings
cat <<EOF | sudo tee /etc/sysctl.d/k8s.conf
net.bridge.bridge-nf-call-iptables  = 1
net.bridge.bridge-nf-call-ip6tables = 1
net.ipv4.ip_forward                 = 1
fs.inotify.max_user_watches         = 524288
fs.inotify.max_user_instances       = 8192
EOF

sudo sysctl --system > /dev/null 2>&1 || true

# Ubuntu 26.04 apparmor ships kernel.apparmor_restrict_unprivileged_unconfined=1
# (/usr/lib/sysctl.d/10-apparmor.conf). runc writes `exec cri-containerd.apparmor.d`
# while still root, then drops to the container's capability set (no CAP_MAC_OVERRIDE)
# before execve — the kernel then converts the transition into a stack
# (`cri-containerd.apparmor.d//&unconfined`, audit: "change_profile unprivileged
# unconfined converted to stacking"). containerd's profile only allows signals to
# peer=cri-containerd.apparmor.d, so processes in the same container cannot signal
# each other (postgres: "could not signal for checkpoint: Permission denied").
# Reproduced on boxes 0.3.1 and 0.3.5 — not a box regression. Must be set before
# k3s/containerd starts any container; already-running containers keep the stacked label.
# Cost: unprivileged unconfined host processes may change_profile again (pre-26.04
# behavior). Containers stay confined by the intended profile; userns restriction is
# untouched. The 20- prefix overrides 10-apparmor.conf, as that file recommends.
AA_UNCONFINED_KEY=/proc/sys/kernel/apparmor_restrict_unprivileged_unconfined
if [ -e "${AA_UNCONFINED_KEY}" ]; then
  echo "kernel.apparmor_restrict_unprivileged_unconfined = 0" | sudo tee /etc/sysctl.d/20-apparmor.conf > /dev/null
  sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_unconfined=0
  actual="$(cat "${AA_UNCONFINED_KEY}")"
  if [ "${actual}" != "0" ]; then
    log_error "kernel.apparmor_restrict_unprivileged_unconfined is ${actual}, expected 0 — containers would get stacked AppArmor labels and lose intra-container signals."
    exit 1
  fi
  log_info "AppArmor: restrict_unprivileged_unconfined=0 (verified)."
fi

# D-TIME-1/2 (#45): add this environment's approved sources to chrony
# (configs/time-sync/policy.yaml, docs/time-synchronization.md). The caller names the environment
# (up.sh: vagrant, kakao-up.sh: kakao). Fail closed: an unknown environment, a missing sources file,
# a chrony.conf without `sourcedir /etc/chrony/sources.d` (the file would be ignored) or an inactive
# chrony stop provisioning. The first sync is only reported: tests/32-node-clock-sanity.sh is the live gate.
# The approved sources are ADDED, not exclusive. Other files in sources.d stay: the box's kr-ntp.sources
# and Ubuntu 26.04's ubuntu-ntp-pools.sources (`pool {1..4}.ntp.ubuntu.com iburst maxsources 1 nts prefer`).
# Because of `prefer`, chrony selects those NTS pools while they are reachable, so on Vagrant the
# approved pools are only a fallback. On Kakao the public pools are unreachable (no NAT) and our `prefer`
# endpoint is selected. Making the list exclusive is open decision D-TIME-5.
# Cost: one apt install where chrony is missing.
# Escape hatch: BELUGA_TIME_ENV picks another configs/time-sync/<env>.sources after a policy change.
TIME_ENV="${BELUGA_TIME_ENV:-}"
case "${TIME_ENV}" in
  vagrant|kakao) ;;
  *)
    log_error "BELUGA_TIME_ENV must be vagrant or kakao (got '${TIME_ENV}'); see docs/time-synchronization.md"
    exit 1
    ;;
esac
TIME_SOURCES_FILE="${SCRIPT_DIR}/../../configs/time-sync/${TIME_ENV}.sources"
if [ ! -f "${TIME_SOURCES_FILE}" ]; then
  log_error "Time sources file ${TIME_SOURCES_FILE} is missing."
  exit 1
fi
if ! command -v chronyd > /dev/null 2>&1; then
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq chrony > /dev/null
fi
if ! grep -Eq '^[[:space:]]*sourcedir[[:space:]]+/etc/chrony/sources\.d/?[[:space:]]*$' /etc/chrony/chrony.conf; then
  log_error "/etc/chrony/chrony.conf does not read /etc/chrony/sources.d; the Beluga time sources would be ignored."
  exit 1
fi
sudo install -d -m 0755 /etc/chrony/sources.d
sudo install -m 0644 "${TIME_SOURCES_FILE}" /etc/chrony/sources.d/beluga.sources
sudo systemctl enable --now chrony
sudo chronyc reload sources > /dev/null 2>&1 || sudo systemctl restart chrony
if ! systemctl is-active --quiet chrony; then
  log_error "chrony is not active after configuration."
  exit 1
fi
if chronyc waitsync 6 0 0 5 > /dev/null 2>&1; then
  log_info "Time sync: chrony synchronized (sources: ${TIME_ENV})."
else
  log_warn "Time sync: chrony configured for ${TIME_ENV} but not yet synchronized after 30s; check 'chronyc sources' and run tests/32-node-clock-sanity.sh."
fi

log_success "Node preparation completed successfully."

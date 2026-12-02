#!/usr/bin/env bash
# D-POD-DNS-1: Beluga-managed upstream resolvers for the kubelet (k3s `resolv-conf`).
#
# Why: k3s's CoreDNS forwards everything outside cluster.local to `/etc/resolv.conf` of its own pod,
# and the kubelet fills that file from the node's resolv.conf (k3s picks /etc/resolv.conf or
# /run/systemd/resolve/resolv.conf). On the Vagrant/VMware nodes that is the VMware NAT DNS proxy
# (192.168.219.2, vmnet-natd), which answers EDNS queries with a bogus OPT record in the ANSWER
# section. glibc does not send EDNS and works; Go programs do, and fail with "no such host"
# (2026-12-01/02: ArgoCD repo-server could not resolve github.com for about 23 h). The same file is
# used by every hostNetwork pod (Cilium, MetalLB) and every dnsPolicy=Default pod.
# Editing the CoreDNS ConfigMap does not last: k3s re-applies its CoreDNS addon manifest on every
# k3s server start (pkg/deploy, force on startup), which reverted the bootstrap's Corefile edit at
# 2026-12-01T15:10:55Z. k3s's own `resolv-conf` option survives restarts and fresh bootstraps.
#
# What it writes (only when this node gets a list, see below):
#   /etc/beluga/k3s-resolv.conf                              nameserver lines, nothing else
#   /etc/rancher/k3s/config.yaml.d/40-beluga-pod-dns.yaml    resolv-conf: /etc/beluga/k3s-resolv.conf
# k3s reads it at the next start of k3s/k3s-agent; existing pods keep the resolv.conf they were
# created with, so CoreDNS must be recreated afterwards (apply-pod-dns.sh does both).
#
# Which upstreams (K3S_POD_UPSTREAM_DNS):
#   auto (default)  Vagrant node (BELUGA_SRC=/vagrant and the synced Vagrantfile present):
#                   "${MASTER_IP} 8.8.8.8 1.1.1.1" (master-1 dnsmasq, then two public resolvers
#                   from different operators, reached through the VM NAT like dnsmasq's own upstreams).
#                   CoreDNS's forward health-checks them, so no single one is a point of failure.
#                   Any other node (Kakao: BELUGA_SRC=/opt/beluga, Colima): off, k3s auto-detection
#                   stays, so cloud nodes keep their VPC DNS.
#   off             write nothing
#   "IP [IP [IP]]"  this list on any provider (1-3 entries, the kubelet's limit; no loopback,
#                   link-local, multicast or unspecified address, which k3s would reject too)
#
# Usage:
#   k3s-pod-dns.sh              write both files (no k3s restart)
#   k3s-pod-dns.sh --upstreams  print the resolved list, or "off"
#   k3s-pod-dns.sh --print      print both files instead of writing them
#   k3s-pod-dns.sh --remove     delete both files (rollback; restart k3s and CoreDNS afterwards)
# Paths: K3S_CONFIG_DROPIN_DIR, BELUGA_POD_RESOLV_CONF; Vagrant marker: BELUGA_VAGRANT_MARKER.
# Cost: the Vagrant nodes' pods no longer use the VM's DHCP DNS (needs outbound UDP/TCP 53 to the
# public resolvers, as dnsmasq on master-1 already does). Escape hatch: K3S_POD_UPSTREAM_DNS=off
# or another list in configs/cluster.env, or --remove.
set -euo pipefail

MODE="write"
case "${1:-}" in
  "") ;;
  --upstreams) MODE="upstreams" ;;
  --print) MODE="print" ;;
  --remove) MODE="remove" ;;
  *) echo "usage: $0 [--upstreams|--print|--remove]" >&2; exit 2 ;;
esac

DROPIN_DIR="${K3S_CONFIG_DROPIN_DIR:-/etc/rancher/k3s/config.yaml.d}"
DROPIN="${DROPIN_DIR}/40-beluga-pod-dns.yaml"
RESOLV="${BELUGA_POD_RESOLV_CONF:-/etc/beluga/k3s-resolv.conf}"
SUDO="sudo"
[[ "$(id -u)" == "0" || "${K3S_POD_DNS_NO_SUDO:-0}" == "1" ]] && SUDO=""

if [[ "${MODE}" == "remove" ]]; then
  ${SUDO} rm -f "${DROPIN}" "${RESOLV}"
  echo "removed ${DROPIN} and ${RESOLV}; restart k3s/k3s-agent, then: kubectl -n kube-system rollout restart deployment coredns"
  exit 0
fi

is_vagrant_node() {
  [[ "${BELUGA_SRC:-/vagrant}" == "/vagrant" && -f "${BELUGA_VAGRANT_MARKER:-/vagrant/Vagrantfile}" ]]
}

valid_resolver() {
  local ip="$1" a b c d
  if [[ "${ip}" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
    a=${BASH_REMATCH[1]} b=${BASH_REMATCH[2]} c=${BASH_REMATCH[3]} d=${BASH_REMATCH[4]}
    for octet in "${a}" "${b}" "${c}" "${d}"; do
      [[ "${octet}" =~ ^(0|[1-9][0-9]*)$ ]] && (( octet <= 255 )) || return 1
    done
    (( a != 0 && a != 127 && a < 224 )) || return 1
    [[ "${a}.${b}" != "169.254" ]] || return 1
    return 0
  fi
  # IPv6: global unicast only (2000::/3), like k3s's isValidNameserver. Full syntax check: 1-4 hex
  # digits per group, at most one "::", 8 groups without "::" or at most 7 with it.
  [[ "${ip}" =~ ^[23][0-9a-fA-F]{0,3}: ]] || return 1
  [[ "${ip}" =~ ^[0-9a-fA-F:]+$ && "${ip}" != *:::* ]] || return 1
  local rest="${ip//::/}" groups=() group
  (( ${#ip} - ${#rest} <= 2 )) || return 1            # more than one "::"
  [[ "${ip}" != :* || "${ip}" == ::* ]] || return 1    # leading single ":"
  [[ "${ip}" != *: || "${ip}" == *:: ]] || return 1    # trailing single ":"
  IFS=':' read -r -a groups <<< "${ip//::/:x:}"
  local n=0
  for group in "${groups[@]}"; do
    [[ -z "${group}" || "${group}" == "x" ]] && continue
    [[ "${group}" =~ ^[0-9a-fA-F]{1,4}$ ]] || return 1
    n=$((n + 1))
  done
  if [[ "${ip}" == *::* ]]; then (( n <= 7 )); else (( n == 8 )); fi
}

REQUESTED="${K3S_POD_UPSTREAM_DNS:-auto}"
case "${REQUESTED}" in
  auto)
    if is_vagrant_node; then
      UPSTREAMS="${MASTER_IP:-192.168.77.10} 8.8.8.8 1.1.1.1"
    else
      UPSTREAMS="off"
    fi
    ;;
  off) UPSTREAMS="off" ;;
  *) UPSTREAMS="${REQUESTED}" ;;
esac

if [[ "${UPSTREAMS}" != "off" ]]; then
  count=0
  seen=" "
  for ip in ${UPSTREAMS}; do
    if ! valid_resolver "${ip}"; then
      echo "invalid upstream resolver '${ip}' (need a unicast IPv4/IPv6 address, not loopback/link-local)" >&2
      exit 2
    fi
    case "${seen}" in *" ${ip} "*) echo "duplicate upstream resolver '${ip}'" >&2; exit 2 ;; esac
    seen+="${ip} "
    count=$((count + 1))
  done
  if (( count < 1 || count > 3 )); then
    echo "need 1-3 upstream resolvers (the kubelet uses at most 3), got ${count}: ${UPSTREAMS}" >&2
    exit 2
  fi
  UPSTREAMS="$(echo "${UPSTREAMS}" | xargs)"
fi

if [[ "${MODE}" == "upstreams" ]]; then
  echo "${UPSTREAMS}"
  exit 0
fi
if [[ "${UPSTREAMS}" == "off" ]]; then
  echo "pod upstream DNS: off (K3S_POD_UPSTREAM_DNS=${REQUESTED}); k3s keeps its own resolv.conf detection"
  exit 0
fi

render_resolv() {
  echo "# Managed by scripts/cluster/k3s-pod-dns.sh (D-POD-DNS-1). kubelet resolv.conf: CoreDNS upstreams,"
  echo "# hostNetwork and dnsPolicy=Default pods. Do not add the VMware NAT DNS (bogus EDNS answers)."
  for ip in ${UPSTREAMS}; do
    echo "nameserver ${ip}"
  done
}
render_dropin() {
  echo "# Managed by scripts/cluster/k3s-pod-dns.sh (D-POD-DNS-1)."
  echo "resolv-conf: ${RESOLV}"
}

if [[ "${MODE}" == "print" ]]; then
  echo "--- ${RESOLV}"
  render_resolv
  echo "--- ${DROPIN}"
  render_dropin
  exit 0
fi

${SUDO} mkdir -p "$(dirname "${RESOLV}")" "${DROPIN_DIR}"
render_resolv | ${SUDO} tee "${RESOLV}.tmp" >/dev/null
${SUDO} chmod 0644 "${RESOLV}.tmp"
${SUDO} mv "${RESOLV}.tmp" "${RESOLV}"
render_dropin | ${SUDO} tee "${DROPIN}.tmp" >/dev/null
${SUDO} chmod 0644 "${DROPIN}.tmp"
${SUDO} mv "${DROPIN}.tmp" "${DROPIN}"
echo "wrote ${RESOLV} (${UPSTREAMS}) and ${DROPIN}; takes effect at the next k3s start"

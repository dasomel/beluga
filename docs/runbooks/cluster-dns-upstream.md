# Cluster DNS upstream: CoreDNS off the VMware NAT DNS

English | [한국어](cluster-dns-upstream-ko.md)

Decisions D-POD-DNS-1, D-POD-DNS-2, D-POD-DNS-3 (2026-12-02). Applies to the Vagrant provider.
Kakao and Colima are unchanged unless `K3S_POD_UPSTREAM_DNS` is set.

Follow-up decisions D-DNS-HA-1 and D-CP-SOFT-1 (#548, 2026-12-03) add the CoreDNS replica floor and
control-plane soft scheduling preference for Vagrant/Colima k3s. The live procedure runs automatically
when the kubeconfig server host equals `MASTER_IP`; other providers require `COREDNS_HA_ENABLE=1`.
Kakao never sets that opt-in. Colima sets it in the runbook, including when its kubeconfig points
directly at the VM IP; its loopback tunnel is otherwise skipped just like Kakao.

## Symptom

- ArgoCD Applications show `ComparisonError` with
  `lookup github.com on 10.43.0.10:53: no such host`. Every GitOps sync stops.
- Programs that use glibc (`curl`, `git`, `nslookup` on the node or in a pod) still resolve the same
  name. Go programs (ArgoCD, helm, controllers) fail.

**First check:** query the upstream with and without EDNS from a node:

```bash
dig github.com @<upstream>            # EDNS on (dig's default, like Go)
dig +noedns github.com @<upstream>    # EDNS off (like glibc)
```

If the first answer has `. 5 CLASS1232 OPT ...` in the ANSWER section (dig may also warn
"malformed message packet") and the second returns an A record, the upstream breaks EDNS. The
VMware Fusion NAT DNS proxy (`192.168.219.2`, vmnet-natd) does this. Restarting vmnet-natd or
changing host DNS (Tailscale) did not fix it on 2026-12-02.

## Cause (2026-12-01 15:14Z to 2026-12-02 about 14:00Z, about 23 h)

1. k3s's CoreDNS forwards external names with `forward . /etc/resolv.conf`. That file in the
   CoreDNS pod comes from the kubelet's `resolvConf`, which k3s takes from the node: on the Vagrant
   workers `/run/systemd/resolve/resolv.conf`, whose servers include the VMware NAT DNS. The running
   CoreDNS pod (worker-2, created 2026-11-27) had only `nameserver 192.168.219.2`.
2. Until 2026-12-01 the bootstrap's `10-dnsmasq.sh` had rewritten that Corefile line to
   `forward . 8.8.8.8 8.8.4.4`. k3s owns that ConfigMap and re-applies its CoreDNS manifest at every
   k3s server start (deploy controller, forced on startup). The k3s restart on master-1 for
   D-NODE-RES-1 did so at 2026-12-01T15:10:55Z (`managedFields`: `deploy@master-1`), the Corefile went
   back to `/etc/resolv.conf`, and Go lookups failed from 15:14Z.
3. Live hotfix 2026-12-02 13:59Z: Corefile edited to `forward . 192.168.77.10 /etc/resolv.conf { policy sequential }`.
   It is lost at the next k3s server start, like the bootstrap edit.

## Fix

**D-POD-DNS-1, kubelet `resolv-conf` (chosen).** `scripts/cluster/k3s-pod-dns.sh` writes
`/etc/beluga/k3s-resolv.conf` (`nameserver` lines only) and the k3s drop-in
`/etc/rancher/k3s/config.yaml.d/40-beluga-pod-dns.yaml` (`resolv-conf: /etc/beluga/k3s-resolv.conf`).
`resolv-conf` is a k3s agent and server option (`--resolv-conf`, `K3S_RESOLV_CONF`); k3s v1.36.6+k3s1
passes it to the kubelet's `resolvConf` and skips its own detection (`locateOrGenerateResolvConf`).
Upstreams on Vagrant: `${MASTER_IP} 8.8.8.8 1.1.1.1`, that is master-1 dnsmasq (which forwards to
8.8.8.8/8.8.4.4) and two public resolvers from different operators, reached through the VM NAT the
same way dnsmasq already reaches its upstreams. CoreDNS's `forward` spreads queries over them and
stops using one that fails its health check, so master-1 is not a single point of failure.
The same file serves every hostNetwork pod (Cilium, MetalLB, both Go) and every `dnsPolicy: Default`
pod, which a CoreDNS-only change would leave on the NAT DNS.

- Bootstrap: `02-k8s-init.sh` runs the helper before k3s is installed, so CoreDNS starts with it.
- Gate: `K3S_POD_UPSTREAM_DNS` (`configs/cluster.env`, commented). `auto` (default) acts only on a
  Vagrant node (`BELUGA_SRC=/vagrant` and the synced Vagrantfile present). Kakao runs with
  `BELUGA_SRC=/opt/beluga` and keeps its VPC DNS; Colima keeps k3s's detection. `off` disables; a
  list of 1-3 addresses forces it on any provider.
- Survives k3s restarts and upgrades: the config file is not k3s-managed.

**D-POD-DNS-2, the Corefile stays k3s-managed.** `10-dnsmasq.sh` no longer rewrites the Corefile
when the drop-in exists (Kakao and Colima keep the old rewrite). The `local.beluga.internal` server
block in `coredns-custom` (`beluga.server`) is unchanged.

**D-POD-DNS-3, regression test.** `tests/36-cluster-dns-upstream.sh` (live, in `tests/run-all.sh`)
runs a Go program (`git lfs locks` with `GODEBUG=netdns=go+1`) against github.com, ghcr.io and quay.io
(`DNS_PROBE_HOSTS` overrides) inside argocd-server, the ArgoCD image pod whose DNS does not pass the
Cilium DNS proxy that the argocd default-deny (D-NP-ARGO-1) puts in front of the repo-server; the
proxy re-packs answers and could hide a malformed one. That is a Go lookup with EDNS through CoreDNS:
it must resolve (under the deny the server has no internet egress, so `dial tcp <ip>:443: i/o timeout`
counts as resolved; elsewhere an HTTP answer does), never `no such host` or `server misbehaving`. On the Vagrant reference cluster it also requires every node's kubelet `resolvConf`
to be the Beluga file and the Corefile to have k3s's `forward . /etc/resolv.conf`. The offline
`tests/test_pod_dns_upstream.py` (in `make validate`) covers the helper, the gate, the bootstrap
order and the apply script's refusals.

> **Until `apply-pod-dns.sh --apply` has run on the live Vagrant cluster, `tests/36` (and so
> `make test` / `tests/run-all.sh`) fails there by design:** the kubelets still use the k3s-detected
> resolv.conf and the Corefile carries the 2026-12-02 hand edit. The Go lookups in its first step
> pass in the meantime because of that hotfix.

### Rejected

- **`coredns-custom` `*.override` with its own `forward .`** (k3s documents `*.override` imports into
  the `.:53` block and `*.server` as extra blocks). CoreDNS 1.14.7 does accept a second `forward` in a
  block and chains them, so an override placed before k3s's line would win. Rejected: it fixes only
  CoreDNS (Cilium, MetalLB and `dnsPolicy: Default` pods keep the NAT DNS), it relies on forward
  chaining that the k3s docs do not describe (their example forwards one subzone), and k3s's
  `forward . /etc/resolv.conf` would remain a NAT-DNS fallback.
- **Editing the `coredns` ConfigMap** (the old bootstrap rewrite, the hotfix): reverted at every k3s
  server start, which caused this incident.
- **Disabling k3s's CoreDNS (`--disable=coredns`) and deploying our own:** takes over a component k3s
  maintains and upgrades, for no gain over the kubelet file.
- **Changing the nodes' systemd-resolved DNS:** changes host DNS for everything on the VM; the
  kubelet file limits the change to pods.

## Live procedure (existing cluster, operator with node access)

### Pod DNS upstream procedure (D-POD-DNS-1/2/3)

```bash
cd <repository root>   # Vagrant: the directory with the Vagrantfile
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh           # plan + EDNS preflight (read-only)
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh --apply   # change nodes
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh --verify  # read-only end-state check
```

What `--apply` does, in order:

1. Preflight (also in plan mode): from every node, `dig +edns=0 github.com @<upstream>` for every
   upstream must return an A record and no OPT record in the answer. Any failure stops the run before
   a change. Measured 2026-12-02 (plan mode): 192.168.77.10, 8.8.8.8 and 1.1.1.1 pass from all four
   nodes; `K3S_POD_UPSTREAM_DNS="192.168.219.2 8.8.8.8"` is refused (`BAD 192.168.219.2 ... CLASS1232 OPT`).
2. Workers one at a time: write both files, `systemctl restart k3s-agent`, wait until the kubelet
   `configz` shows `resolvConf: /etc/beluga/k3s-resolv.conf`.
3. Recreate CoreDNS, so the pod that will read `forward . /etc/resolv.conf` no longer has the NAT DNS.
4. master-1: same as 2 with `k3s`. This k3s server start re-applies k3s's CoreDNS manifest, which
   removes the hotfix (Corefile back to `forward . /etc/resolv.conf`). If the Corefile is still
   hand-edited afterwards, the script clears the `coredns` Addon checksum and touches
   `/var/lib/rancher/k3s/server/manifests/coredns.yaml` on master-1 so k3s re-applies it within 15 s
   (the deploy controller compares checksums only for files whose mtime changed).
5. Recreate CoreDNS again, so its resolv.conf is the Beluga file whichever node it lands on.
6. Verify: kubelet `resolvConf` on every node, k3s-managed Corefile, CoreDNS pod sandbox
   `resolv.conf` (`/var/lib/rancher/k3s/agent/containerd/io.containerd.grpc.v1.cri/sandboxes/<id>/resolv.conf`)
   equals the upstream list, `dig +edns=0 github.com @10.43.0.10` from every node, then `tests/36`.

**Expected disruption:** k3s units use `KillMode=process`, so restarts keep containers running.
The API server is unavailable for about 30-60 s while master-1 restarts (ArgoCD and controllers
retry). Each of the two CoreDNS rollouts (one replica) can drop cluster DNS for a few seconds.

**Rollback per node:** `sudo bash /vagrant/scripts/cluster/k3s-pod-dns.sh --remove`, restart
`k3s-agent` (workers) or `k3s` (master), then `kubectl -n kube-system rollout restart deployment coredns`.
Without the drop-in the workers go back to the NAT DNS, so reapply a Corefile hotfix only as a
stopgap (it is lost at the next k3s server start).

`NODE_EXEC` (default `vagrant ssh`) and `REMOTE_ROOT` (default `/vagrant`) work as in
`apply-kubelet-reserve.sh`. Run `vagrant` from the repository root, or set `VAGRANT_CWD` to it.
On another provider `auto` resolves to off and the script does nothing.

### CoreDNS HA and control-plane soft avoidance (D-DNS-HA-1, D-CP-SOFT-1)

Vagrant bootstrap applies CoreDNS HA after Cilium is ready in `scripts/up.sh`, on master-1 against
`https://127.0.0.1:6443`, and passes `COREDNS_HA_ENABLE=1` because the bootstrap is Vagrant by
construction. Colima uses this manual live procedure with `COREDNS_HA_ENABLE=1`. For an existing Vagrant or Colima k3s cluster, set `KUBECONFIG` to an isolated kubeconfig and run:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-coredns-ha.sh        # Vagrant: MASTER_IP auto-detected
KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/37-cluster-dns-ha.sh
KUBECONFIG=/tmp/colima-kubeconfig.yaml COREDNS_HA_ENABLE=1 scripts/cluster/apply-coredns-ha.sh # Colima
KUBECONFIG=/tmp/colima-kubeconfig.yaml COREDNS_HA_ENABLE=1 bash tests/37-cluster-dns-ha.sh
```

`COREDNS_REPLICAS` defaults to 2 and must be an integer >= 1. The script scales `kube-system/coredns`
to that count, capped at the number of Ready schedulable nodes (the k3s CoreDNS template spreads by
hostname with `DoNotSchedule`, so single-node Colima gets 1), and waits for rollout. This survives k3s v1.36.6+k3s1 addon reconciliation because the measured
applied addon manifest does not own `spec.replicas`; persistence across a k3s restart is inferred from
that manifest and was not observed live. A Colima kubeconfig that points directly at the VM IP also
needs `COREDNS_HA_ENABLE=1`. `CONTROL_PLANE_PREFER_NO_SCHEDULE` defaults to true. `PreferNoSchedule` only lowers scheduler preference: it does not block DaemonSets or pods
without tolerations, and local-path PV pods such as `beluga-kafka-mixed-1` remain on their node.
Set the variable to false to disable the taint. Bootstrap sets the server flag for new clusters;
the live procedure applies the taint idempotently to existing control-plane nodes.

`tests/37` requires at least `min(COREDNS_REPLICAS, Ready schedulable nodes)` ready kube-dns
EndpointSlice endpoints on distinct nodes and, when enabled, the soft taint on every control-plane
node. It is a live read-only check.

## Evidence grades

- Static: `make lint`, `make validate` (includes `tests/test_pod_dns_upstream.py` and `tests/test_cluster_dns_ha.py`).
- Live, read-only, 2026-12-02 before the change: `apply-pod-dns.sh` plan (EDNS preflight above);
  `--verify` and `tests/36` fail as expected on the hotfixed cluster (kubelet `resolvConf` not the
  Beluga file, Corefile hand-edited, CoreDNS pod resolv.conf `192.168.219.2`), while the Go lookups
  in step 1 of `tests/36` pass thanks to the hotfix.
- After `--apply`: `--verify` must pass; record the result in the PR.

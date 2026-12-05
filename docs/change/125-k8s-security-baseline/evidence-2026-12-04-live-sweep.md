# Evidence: #125 live read-only sweep, 2026-12-04

Linked Change Package: [`CHANGE.md`](CHANGE.md), tasks [`TASKS.md`](TASKS.md) (`T-004`, `T-010`, `T-011`,
`T-016`, `T-021`, `T-022`, `T-025`, `T-028`).

- Environment: Vagrant lab, 4 nodes (`master-1`, `worker-1`..`worker-3`), Ubuntu 26.04.1 LTS, kernel
  `7.0.0-44-generic` (arm64), k3s `v1.36.6+k3s1`, containerd `2.3.7-k3s1.36`, Cilium `1.20.0`.
  `beluga-root`, `beluga-platform` and `beluga-data` were Synced/Healthy at `403d56c` (main).
- Window: 2026-12-04 09:11-09:14 UTC.
- Access: isolated kubeconfig from the repository-local `.kube/config`. The run used only reads
  (`kubectl get`, `kubectl exec` of `cat`/`grep`, `cilium-dbg status` and `hubble observe` inside the running
  Cilium agents, bash `/dev/tcp` connects from the running OpenMetadata pod) and `--dry-run=server`
  requests. It created no object, changed no label, started no debug or privileged pod and opened no node shell.
- Evidence grade: **live cluster, read-only**. It does not prove anything that needs a host shell
  (`aa-status`, host firewall state), and it records no enforcement change.

## 1. Nodes and Cilium (`T-004`)

`kubectl get nodes -o json`:

| Node | Role / taint | InternalIP | Pod CIDR | k3s arguments (security-relevant) |
|---|---|---|---|---|
| `master-1` | control-plane, `node-role.kubernetes.io/control-plane:PreferNoSchedule` | 192.168.77.10 | 10.42.0.0/24 | `server --flannel-backend none --disable-network-policy --disable traefik --disable servicelb --disable-kube-proxy --egress-selector-mode cluster` |
| `worker-1` | worker | 192.168.77.21 | 10.42.1.0/24 | `agent --node-ip 192.168.77.21` |
| `worker-2` | worker | 192.168.77.22 | 10.42.3.0/24 | `agent --node-ip 192.168.77.22` |
| `worker-3` | worker | 192.168.77.23 | 10.42.4.0/24 | `agent --node-ip 192.168.77.23` |

All four nodes also pass `--resolv-conf /etc/beluga/k3s-resolv.conf` and the kubelet memory reservations and
eviction thresholds. This confirms that k3s's own network-policy controller and kube-proxy are off, so Cilium
is the only NetworkPolicy enforcer (`T-003`).

`kubectl -n kube-system get cm cilium-config -o yaml` (selected keys):

| Key | Value |
|---|---|
| `kube-proxy-replacement` | `true` |
| `routing-mode` / `tunnel-protocol` | `tunnel` / `vxlan` |
| `enable-policy` | `default` |
| `enable-k8s-networkpolicy` | `true` |
| `enable-l7-proxy` / `external-envoy-proxy` | `true` / `true` |
| `dnsproxy-enable-transparent-mode` | `true` |
| `tofqdns-dns-reject-response-code` | `refused` |
| `enable-host-firewall` | `false` |
| `enable-hubble` | `true` (agent only; `hubble-listen-address :4244`, TLS) |
| `bpf-lb-sock` | `false` |
| `identity-allocation-mode` | `crd` |
| `enable-ipv6` | `false` |
| `enable-wireguard` / `enable-ipsec` | not set |

`cilium-dbg status` in each of the four agents gave the same result: `Cilium: Ok 1.20.0 (v1.20.0-450c5314)`,
`KubeProxyReplacement: True`, `Host firewall: Disabled`, `Routing: Network: Tunnel [vxlan] Host: Legacy`,
`Masquerading: IPTables`, `Encryption: Disabled`, `Hubble: Ok` (ring buffer 4095 flows, metrics disabled).
The cluster has no Hubble Relay Deployment.

Correction to the earlier static notes: "no Hubble" in `TASKS.md` (`T-004`, `T-018`) is true of
`scripts/cluster/03-cni-metallb.sh`, which sets no Hubble value. The Cilium 1.20 chart default still runs the
in-agent Hubble server, so `hubble observe` inside each agent works (every per-namespace inventory on
2026-12-03/04 used it). Hubble Relay, Hubble UI, Hubble metrics and `hostFirewall` are not enabled.
Socket-level load balancing is off (`bpf-lb-sock: false`), which matters for the VIP-hairpin discussion in
`CHANGE.md`.

## 2. Effective securityContext of running pods (`T-004`, `T-022`)

From `kubectl get pods -A -o json`, Running pods only, 157 containers (init and main). Each cell is the effective
value (container field, otherwise the pod field). A container is counted as "restricted" when all four hold:
non-root (`runAsNonRoot: true`, or `runAsUser` > 0, and `runAsUser` not 0), `allowPrivilegeEscalation: false`,
`capabilities.drop` contains `ALL`, and seccomp `RuntimeDefault` or `Localhost`.

| Namespace | Containers | Restricted | Restricted + read-only root | `privileged: true` |
|---|---|---|---|---|
| `analytics` | 6 | 6 | 6 | 0 |
| `argocd` | 10 | 10 | 10 | 0 |
| `cert-manager` | 3 | 3 | 3 | 0 |
| `cnpg-system` | 2 | 2 | 2 | 0 |
| `database` | 4 | 4 | 4 | 0 |
| `governance` | 5 | 0 | 0 | 0 |
| `iam` | 7 | 7 | 7 | 0 |
| `lakehouse` | 1 | 1 | 1 | 0 |
| `orchestration` | 3 | 3 | 3 | 0 |
| `platform-system` | 14 | 14 | 14 | 0 |
| `storage` | 9 | 7 | 7 | 0 |
| `streaming` | 13 | 11 | 8 | 0 |
| `kube-system` | 38 | 0 | 0 | 4 |
| `metallb-system` | 42 | 0 | 0 | 0 |

Every non-restricted container outside `kube-system` and `metallb-system`:

| Pod / container | Missing | Registered as |
|---|---|---|
| `storage/seaweedfs-0`, `storage/seaweedfs-backup-copy-0` init `sync-data-dir` | non-root (`runAsUser: 0`) | `SE-009` |
| `governance/openmetadata-*` (`reseed-security-config`, `build-truststore`, `openmetadata`), `governance/opensearch-*` (`copy-opensearch-config`, `opensearch`) | non-root only (the other three fields and read-only root are set) | not registered; `T-012` remainder (the live lab runs OpenMetadata although the default render does not) |
| `streaming/strimzi-cluster-operator-*` | all four | bootstrap-installed operator; `SE-010` |
| `streaming/flink-kubernetes-operator-*` | no escalation, drop ALL, seccomp (runs as a non-zero UID) | bootstrap-installed operator; `SE-010` |

Restricted but without a read-only root: `streaming/flink-cluster-*` (JobManager) and both
`flink-cluster-taskmanager-1-*` `flink-main-container`, the Flink residual that `T-013` leaves to the owner.

Operator-managed workloads named by `T-013`/`AC-005`, after the #590 rollout (brokers created 05:45-05:47 UTC,
JobManager 05:45 UTC):

| Pod / container | Non-root | No escalation | Drop ALL | RuntimeDefault | Read-only root |
|---|---|---|---|---|---|
| `database/postgres-main-1` `bootstrap-controller` (init), `plugin-barman-cloud` (init), `postgres` (CNPG) | yes | yes | yes | yes | yes |
| `platform-system/manager-db-1`, same three containers (CNPG) | yes | yes | yes | yes | yes |
| `streaming/beluga-kafka-mixed-0/1/2` `kafka` (Strimzi) | yes | yes | yes | yes | yes |
| `streaming/beluga-kafka-entity-operator-*` `topic-operator`, `user-operator` (Strimzi) | yes | yes | yes | yes | yes |
| `streaming/flink-cluster-*` `ha-handle-guard` (init) | yes | yes | yes | yes | yes |
| `streaming/flink-cluster-*` and `flink-cluster-taskmanager-1-*` `flink-main-container` (FlinkDeployment) | yes | yes | yes | yes | **no** (owner exception pending) |

No KPO pod was running in the window. The restricted KPO pod was checked live in the 14:30 KST run
(`TASKS.md` `T-013`) and again in `scheduled__2026-12-04T06:30:00+00:00` (#125 comment, `tests/28` rc=0).

AppArmor fields: 125 containers leave `appArmorProfile` unset (runtime default). The 32 with
`appArmorProfile.type: Unconfined` are all in `kube-system`: 28 in the four `cilium` agent pods and 4 in the
`cilium-envoy` pods (upstream Cilium chart, `SE-005`). The four `privileged: true` containers are the `cilium`
agents' `mount-bpf-fs` init containers. `grep -rn Unconfined gitops/` returns nothing (exit 1).

## 3. Per-node AppArmor, container side (`T-016`, `T-025`, `AC-007`)

One running Beluga container per node, read through `kubectl exec` (no debug pod, no node shell):
`/proc/1/attr/current`, `/proc/1/attr/apparmor/current`, `/sys/module/apparmor/parameters/enabled` and the
`Uid`/`CapEff`/`NoNewPrivs`/`Seccomp` lines of `/proc/1/status`.

| Node | Pod / container | `/proc/1/attr/current` | AppArmor enabled | UID | CapEff | NoNewPrivs | Seccomp |
|---|---|---|---|---|---|---|---|
| `master-1` | `streaming/beluga-kafka-mixed-1` `kafka` | `cri-containerd.apparmor.d (enforce)` | `Y` | 1001 | `0000000000000000` | 1 | 2 (filter) |
| `worker-1` | `iam/keycloak-*` `keycloak` | `cri-containerd.apparmor.d (enforce)` | `Y` | 1000 | `0000000000000000` | 1 | 2 |
| `worker-2` | `database/postgres-main-1` `postgres` | `cri-containerd.apparmor.d (enforce)` | `Y` | 26 | `0000000000000000` | 1 | 2 |
| `worker-3` | `analytics/trino-coordinator-*` `trino` | `cri-containerd.apparmor.d (enforce)` | `Y` | 1000 | `0000000000000000` | 1 | 2 |

This settles the open question in `AC-007`: the runtime-default profile on Ubuntu 26.04 + k3s containerd is
`cri-containerd.apparmor.d`, in enforce mode, on every node. Unlike the 2026-11-27 finding
(`cri-containerd.apparmor.d//&unconfined`, `docs/mistakes-log.md`), the label is no longer stacked.

**Not collected:** `aa-status --json` (count of loaded and enforce-mode profiles per node) and the
ufw/nftables/firewalld state (`AC-009`). Both need a root shell on the node (`vagrant ssh` + `sudo`, or a
privileged `kubectl debug node` pod). This sweep was limited to reads through the API, so it did neither.

## 4. Pod Security negative probe (`T-028`, `AC-012`)

Live labels: the ten chart namespaces carry `audit=restricted` and `warn=restricted`, except `storage` and
`streaming` (`warn=baseline`). No namespace carries `enforce`. `argocd`, `cnpg-system`, `kube-system`,
`metallb-system` and `default` carry no Pod Security label.

`kubectl apply --dry-run=server` of a Pod with no `securityContext` (`registry.k8s.io/pause:3.10`, one
container) at 09:11 UTC:

| Namespace | Result |
|---|---|
| `analytics`, `cert-manager`, `database`, `governance`, `iam`, `lakehouse`, `orchestration`, `platform-system` | admitted, with `Warning: would violate PodSecurity "restricted:latest": allowPrivilegeEscalation != false, unrestricted capabilities, runAsNonRoot != true, seccompProfile` |
| `storage`, `streaming` (`warn=baseline`) | admitted, no warning (such a pod satisfies `baseline`) |
| `argocd`, `cnpg-system`, `kube-system`, `metallb-system`, `default` (no labels) | admitted, no warning |

No rejection is possible until a namespace enforces. The probe has to be repeated after `T-010` adds `enforce`.

`kubectl label --dry-run=server --overwrite ns <ns> pod-security.kubernetes.io/enforce=<level>`, 09:11 UTC:

| Namespace | `enforce=restricted` | `enforce=baseline` |
|---|---|---|
| `analytics`, `cert-manager`, `database`, `iam`, `lakehouse`, `orchestration`, `platform-system` | no violation | no violation |
| `argocd`, `cnpg-system` | no violation | no violation |
| `governance` | `openmetadata-*` (and 2 other pods): `runAsNonRoot != true` | no violation |
| `storage` | `seaweedfs-0` (and 1 other pod): `runAsNonRoot != true, runAsUser=0` | no violation |
| `streaming` | `flink-kubernetes-operator-*` (and 1 other pod): `allowPrivilegeEscalation != false, unrestricted capabilities, runAsNonRoot != true, seccompProfile` | no violation |
| `kube-system` | `cilium` (4 pods), `cilium-envoy` (4), `cilium-operator` (2), `coredns` (2), `local-path-provisioner`, `metrics-server` | `cilium`: forbidden AppArmor profile, non-default capabilities, host namespaces, hostPath, hostPort, probe/lifecycle host, privileged, seLinuxOptions, seccompProfile; `cilium-envoy`: the same without privileged and seccomp; `cilium-operator`: host namespaces, hostPort, probe/lifecycle host |
| `metallb-system` | `metallb-controller`, `metallb-frr-k8s` (4), `metallb-frr-k8s-statuscleaner`, `metallb-speaker` (4) | `metallb-frr-k8s` (and 7 other pods): non-default capabilities, host namespaces, hostPort, probe/lifecycle host; `statuscleaner`: host namespaces, hostPort |

Compared with the T-013 dump earlier the same day (9 violating pods in `streaming`), only the two
bootstrap-installed operators still violate `restricted` there after #590. `argocd` and `cnpg-system` would
already pass `restricted`. `kube-system` and `metallb-system` violate even `baseline`, as `REQ-013` expects
(`enforce=privileged`, `SE-005`/`SE-006`).

## 5. governance default-deny, required and denied flows (`T-011`, `T-021`)

`governance` (OpenMetadata, enabled in this lab) has no numbered live NetworkPolicy test. Read-only checks:

- Hubble ring buffers on all four agents (`hubble observe --namespace governance --last 4095`, 09:10-09:13
  UTC): 425 flows, all `FORWARDED`, only OpenMetadata to `database/postgres-main` 5432, to
  `governance/opensearch` 9200 and to CoreDNS 53. 0 `DROPPED`.
- Gateway to OpenMetadata (`openmetadata-allow-apisix`): `curl --resolve
  metadata.local.beluga.internal:443:192.168.77.200` from the host returned 200 for `/`,
  `/api/v1/system/version` (`1.13.3`) and `/api/v1/system/config/auth`. Hubble shows
  `platform-system/apisix-*` to `governance/openmetadata-*:8585` with `policy-verdict:L3-L4 EGRESS ALLOWED` and
  `INGRESS ALLOWED`.
- From the running `openmetadata` container, bash `/dev/tcp` connects with a 5 s timeout (09:13:42 UTC):

| Target | Result | Hubble |
|---|---|---|
| `sso.local.beluga.internal:443` (gateway hairpin) | connected | — |
| `postgres-main-rw.database.svc.cluster.local:5432` | connected | — |
| `opensearch.governance.svc.cluster.local:9200` | connected | — |
| `keycloak.iam.svc.cluster.local:8080` | timed out | `Policy denied DROPPED`, `EGRESS DENIED` (SYN) |
| `trino.analytics.svc.cluster.local:8443` | timed out | `Policy denied DROPPED`, `EGRESS DENIED` (SYN) |
| `1.1.1.1:443` | timed out | `Policy denied DROPPED`, `EGRESS DENIED` (`world`) |
| `pypi.org:443` | timed out | `Policy denied DROPPED`, `EGRESS DENIED` (`world`) |

This answers the governance question in `T-011`: the OpenMetadata allow set has no internet egress, and the
running server needs none (Ready for 26 h under the deny, no drop in its steady-state flows). Ingress
denial into `governance` from an unlisted caller was not probed: that would need a new probe pod.

## Not done in this sweep (owner or scheduled)

- `T-016`/`T-025`/`AC-007`/`AC-009`: `aa-status --json` and the host firewall state per node. Both need a root
  shell on the node.
- `T-018`/`T-026`/`AC-010`: Hubble/`hostFirewall` audit and the 24 h host-policy audit (maintenance window).
- `T-027`/`AC-011`: the rollback drill on `lakehouse` under selfHeal.
- `T-010`/`T-028`: any `enforce` label, and so any admission rejection.
- `T-021`/`T-011` (storage): this sweep did not run `tests/09-seaweedfs-authz-live.sh` (it creates a throwaway
  probe pod in `default`). The lead ran it afterwards: main `403d56c`, 2026-12-04 09:40:11-09:40:34Z, rc=0
  ([#125 comment](https://github.com/dasomel/beluga/issues/125#issuecomment-7407666055)). It proves the denied path and authz (unauthenticated and forged S3
  requests 403, `default` blocked from the S3/filer ports, bucket-scoped identities, fsync on `flink-system`). The
  allow paths into SeaweedFS are exercised only indirectly by data-path tests (`tests/07`, `tests/27`, Flink
  checkpoints after #590, manager-db's ObjectStore); no dedicated per-allow probe exists for `storage`.

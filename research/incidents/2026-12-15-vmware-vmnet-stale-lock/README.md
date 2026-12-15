# Incident Report: Cluster down after VMware Fusion vmnet stopped (stale networking lock)

English | [한국어](README-ko.md)

## Summary

**Measured:** From 2026-12-09 00:40:12 KST until 2026-12-15 ~08:00 KST all four Vagrant VMs (master-1, worker-1..3) were powered off and the API `192.168.77.10:6443` was unreachable. Live work (#605, #665, #11, #47, #6) was blocked.

**Measured:** Each VM's `vmware.log` ends with `Caught signal 15` at 2026-12-08T15:40:12Z (00:40:12 KST), all four at the same instant, right after VNET `MACVNetPortVirtApiPrimaryIfaceChanged ... primary if: en0` events. A lock `/Library/Preferences/VMware Fusion/networking.lck/M52222.lck` carried the stamp 2026-12-08T15:40:14Z; its owner pid 52222 no longer existed. With it present, `vagrant up` stopped at "Verifying vmnet devices are healthy" and no `vmnet*` interface existed.

**Not established:** What sent SIGTERM. The host did not sleep or shut down at that time (pmset: HID activity 00:39:03, `caffeinate` pid 68067 exited 00:39:50; next clamshell sleep Dec 9 20:12; reboots Dec 10). **Inferred:** a host network (primary interface en0) change made Fusion tear down vmnet and its VMs; the stale lock then kept vmnet from restarting. Unproven.

## Recovery (owner ran the privileged step)

1. Owner ran `sudo rm -rf "/Library/Preferences/VMware Fusion/networking.lck"`, `vmnet-cli --configure`, `vmnet-cli --start`. vmnet3 (192.168.77.0) came up; DHCP on vmnet1/8 and NAT on vmnet8 reported "Failed to start" (operator terminal output, not in raw/). **Inferred:** the cluster does not depend on them, because the VMs booted and run on vmnet3; not verified further.
2. `vagrant up <node> --no-provision` for master-1 (raw/02), then workers one by one (raw/08). No provisioning, no lock files in VM directories removed, no VM destroyed.
3. Verified: 4 nodes Ready (k3s v1.36.6; node object age 17d, see raw/07), after about 7 min no pod outside Running/Completed, ArgoCD beluga-root/platform/data Synced+Healthy, `tests/01-13,16,18` pass (raw/03); evidence files raw/04 (vmware.log), raw/05 (pmset, memory), raw/06 (lock, operator-observed before deletion), raw/07 (cluster state). `tests/14,15,17,19` fail on the host only because PyYAML is missing (known host gap).

## Risk still open

- `configs/cluster.env` is `BELUGA_PROFILE=64` (VM RAM 6+3x12 = 42 GiB) on a 32 GiB host. Free memory fell from 67% to 38% after all four started; no swap used at the time. Owner decision whether to keep this profile.
- No alert fires when all VMs are off; detection was manual.

## Prevention

If `vagrant up` fails with "vmnet devices are failing to start" and no `vmnet*` interface exists, check for a stale `networking.lck/*.lck` whose pid is dead before suspecting colliding networks; clearing it needs root.

## Follow-up: profile lowered to 32 (owner decision, 2026-12-15)

**Measured:** After the restore, master-1 ran at 104-108% of allocatable memory and worker-3 at 84-88%, which blocked the DR drill (`tests/34` refuses above 80%). Owner approved profile 32.
**Done (live):** `kubectl apply -f gitops/apps/app-of-apps.yaml` moved the root from `gitops/profiles/full` to the 32 GB shape (OpenMetadata, OpenSearch and the Trino worker pods were pruned; the `opensearch-data` PVC is kept, ArgoCD shows it as pending prune). All VMs were halted and reloaded at master 4096 MB / workers 8192 MB (`vagrant reload --no-provision`, `MASTER_MEMORY`/`WORKER_MEMORY` env), then `scripts/cluster/apply-kubelet-reserve.sh --apply` resized the kubelet reservations (the 6 GiB-era reservation left master-1 only about 1 GiB allocatable and Kafka `mixed-1` Pending).
**Result:** 4 nodes Ready, no SystemOOM events; `tests/02,03,04,20,31` pass. `tests/01` fails: one Flink TaskManager (2 Gi request) stays Pending (worker-3 has about 1.5 Gi free), so the Flink job is RECONCILING with one TaskManager. Whether the 32 shape should run two TaskManagers is an open owner decision.

**Still open after the change:** `kubectl top nodes` shows master-1 at about 118% of its allocatable memory (2437Mi used of 2054Mi; capacity 3.4 GiB, the 4 GiB VM leaves little). "No SystemOOM" is true but the memory pressure is not solved there; the pinned Kafka broker and control plane share it. The live root switch was a direct `kubectl apply` (not a push plus ArgoCD sync) and a data-affecting change under the owner's approval: the retained `opensearch-data` PV has reclaim policy Delete, so it survives only until someone prunes that PVC. Kakao's override file (`BELUGA_PROFILE=64`) now combines with the profile-32 memory values in `cluster.env`; no consumer of those two variables was found under `csp/`, but the pairing is inconsistent.

## Second outage: host reboot, stale disk locks (2026-12-16)

**Measured:** The host rebooted at 00:02 KST (`last reboot`, `uptime` 2 min) and all four VMs were down; `/tmp` was cleared (isolated kubeconfig had to be regenerated). `vagrant up master-1 --no-provision` failed: vmware.log `DISKLIB ... Cannot open disk ... Directory not empty`, `Module 'Disk' power on failed`. Each VM directory held `disk-cl1.vmdk.lck/M<pid>.lck` stamped 2026-12-15 13:48 whose owner pids (56669, 20846, 21696, 41639) were dead; `vmrun list` showed 0 running VMs.
**Done:** removed only those four lock directories (no vmdk touched), then `vagrant up --no-provision` for each node. Nothing was destroyed or reprovisioned. The cause of the host reboot is not established here.
**Result:** 4 nodes Ready, ArgoCD Synced/Healthy except the intentionally pending `opensearch-data` PVC prune, Flink 3 jobs RUNNING on one TaskManager, no non-Running pods; `tests/01,02,03,04,20,31,46` rc=0 (46 passes now because every pod restarted after the apisix, victoria-metrics and host restarts).

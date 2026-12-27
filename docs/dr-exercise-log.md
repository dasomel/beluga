# DR Exercise Log

English | [한국어](dr-exercise-log-ko.md)

Retained history of recovery exercises for issue [#32](https://github.com/dasomel/beluga/issues/32) (acceptance:
recovery exercise history kept as operations evidence; deviations produce tracked corrective actions). Targets and
scenarios: [HA and DR objectives](ha-dr-objectives.md). Evidence grade for every row is **live cluster** (Vagrant,
VMware Fusion), recorded as observed; a scenario that was not run is listed as such, never ticked.

## 1. How to add an entry

One row per exercise: date, scenario, how it ran (script or procedure and the commit), measured values (actual RTO,
recovery-point lag), result, and the corrective actions it produced (issue or PR numbers). Deviations that are not yet
fixed go to section 4 with an owner. Repeat a scenario after a material architecture change of the component it covers.
**Cadence: Proposed** (not decided by the owner): once per release tag for the scenarios with a script, and after any change
to the backup path, the storage layout or the bootstrap order.

## 2. Exercises

| Date (KST) | Scenario | Procedure | Actual RTO | Recovery point | Result |
|---|---|---|---|---|---|
| 2026-12-01 | PostgreSQL restore (`postgres-main`) | `tests/34-postgres-restore-verify.sh`, 4 runs | per run in [ha-dr-objectives](ha-dr-objectives.md) section 2.4 | lag 55-190 s | passed 4 of 4 |
| 2026-12-19 | PostgreSQL restore (`postgres-main`) | `RESTORE_DRILL=1 tests/34-postgres-restore-verify.sh` on main `4dc40d7` | 82 s | newest restored write 58 s before T0, last archived WAL 54 s old (budget 900 s) | passed: 7 databases, all source tables present, `shop.orders` 1001 rows, `shop.customers` 100 on both sides; drill namespace deleted |
| 2026-12-19 | PostgreSQL restore (`platform-system/manager-db`) | same script, `RESTORE_SOURCE=platform-system/manager-db` | 51 s | last archived WAL 303 s old (budget 900 s); write time not available | passed: 1 database, tables present; drill namespace deleted |
| 2026-12-19 | Off-node copy of the PostgreSQL backups (read-only) | `tests/35-postgres-backup-copy-verify.sh` on main `d8fe4ff` (after the rebuild) | n/a (no restore) | n/a | passed: the copy (`seaweedfs-backup-copy-0`) runs on worker-1, the primary SeaweedFS and postgres-main on worker-3; every settled object of both backup buckets is on the copy with the same size; the oldest common base backup's largest file has identical MD5 on both (postgres-main and manager-db). A restore straight from the copy is not exercised |
| 2026-12-19 | SSO login baseline (read-only, not a recovery) | `tests/22-sso-login-e2e.sh` on main `4f54a2b` with `BELUGA_GATEWAY_IP=192.168.77.200` | n/a | n/a | passed: Manager login, `groups` contains `/admins`, a tampered token answered 401; the identity [runbook](runbooks/identity-recovery.md) baseline |
| 2026-12-18/19 | Whole-platform rebuild from git: VM destroy, then `make up` (`scripts/up.sh`), run twice | clean bootstrap, ArgoCD syncs `beluga-root`, `beluga-platform`, `beluga-data` | not timed as an RTO | n/a (no data restored; a rebuild, not a recovery) | second run: 4 nodes Ready, 0 non-Running pods, the three Applications Synced and Healthy, live tests 01-13, 16, 18, 20, 31, 44, 46 passed; the first run found the defects in section 3 |

## 3. Deviations found and corrective actions

| Found by | Deviation | Corrective action |
|---|---|---|
| rebuild run 1 | `up.sh` could not find the box-pin helper after `env.sh` overwrote `SCRIPT_DIR` | [#699](https://github.com/dasomel/beluga/pull/699) |
| rebuild run 1 | the Keycloak LDAP-federation and group-mapper Job waits ran before the `beluga-data` chart was applied | [#700](https://github.com/dasomel/beluga/pull/700) |
| rebuild run 1 | scheduling deadlock: a stateful PV pinned to a full worker, a Flink TaskManager that fit no worker, stateless pods holding the memory | [#702](https://github.com/dasomel/beluga/pull/702) (PriorityClass `beluga-stateful-data`) |
| rebuild run 2 | the federation Job wait (180 s) was shorter than the real duration | [#703](https://github.com/dasomel/beluga/pull/703) (600 s) |
| rebuild, after | Airflow LocalExecutor grew to 32 idle workers and was OOMKilled | [#705](https://github.com/dasomel/beluga/pull/705) (bounded pool); closed [#704](https://github.com/dasomel/beluga/issues/704) after an 8 h measurement |

## 4. Open deviations (no corrective action finished)

- The PostgreSQL backups have an off-node copy verified by object sizes and a base-backup MD5 (row of 2026-12-19; design in [ha-dr-objectives](ha-dr-objectives.md)
  section 2.5), but the primary SeaweedFS and postgres-main still share a node, no restore was run from the copy, and a node-loss
  exercise is **not run** (destructive; needs owner approval).
- Kafka broker loss has a runbook ([kafka-broker-loss](runbooks/kafka-broker-loss.md), written from the chart and live reads) but no
  drill: topics are RF=1, so a lost broker volume loses data, and a drill needs owner approval (it deletes broker data).
- Identity (Keycloak, OpenLDAP) recovery has a runbook ([identity-recovery](runbooks/identity-recovery.md)) but no drill; neither the
  directory nor the credential Secrets are backed up, and a drill deletes identity data (owner approval).
- Object-storage (SeaweedFS) recovery has a runbook ([seaweedfs-recovery](runbooks/seaweedfs-recovery.md)) but no drill: `beluga-lake` has no copy, and the
  restore of the backup buckets from the off-node copy was never run (T10); a drill deletes the primary's data (owner approval).
- GitOps-state recovery (kubeconfig, ArgoCD, credentials) has a runbook ([gitops-state-recovery](runbooks/gitops-state-recovery.md)) but no drill; it
  records that nothing is copied off the host, so losing the cluster or host loses all data and credentials. Whether to keep an off-host
  copy is still open (owner decision).
- Control-plane node loss has a runbook ([control-plane-loss](runbooks/control-plane-loss.md)) but no drill: the datastore is embedded etcd on `master-1`,
  its snapshots are on the same disk and no copy exists elsewhere, so losing that disk loses the whole API state (owner decision whether to keep a recovery point).
- Not exercised yet: GitOps-state recovery without the original `.kube`/credentials, and recovery-time measurement of a
  whole-platform rebuild. Each needs a runbook and a measured entry here before [#32](https://github.com/dasomel/beluga/issues/32) can close.

# Kafka broker loss

English | [한국어](kafka-broker-loss-ko.md)

Part of the recovery scenarios of [issue #32](https://github.com/dasomel/beluga/issues/32); results go to
[dr-exercise-log](../dr-exercise-log.md). **Status: written from the chart and from live reads on 2026-12-19. No broker
volume or node loss has been exercised.** Every step below says whether it was observed or is only a procedure.

## What the cluster looks like (read 2026-12-19)

| Fact | Value | Source |
|---|---|---|
| Brokers | `beluga-kafka-mixed-0..2`, each controller+broker (KRaft) | `kubectl -n streaming get pods -l strimzi.io/cluster=beluga-kafka` |
| Data volume | one 5Gi `local-path` PVC per broker, `deleteClaim: false` on the node pool, PV reclaim policy `Delete`, pinned to the node it was created on | `03-strimzi-kafka.yaml`, `kubectl get pv` |
| Placement | at that read one broker per node (worker-2, worker-3, worker-1). **Nothing enforces it**: the node pool has no anti-affinity or topology spread, so a rebuild can put two brokers on one node | read from the cluster; no rule in the chart |
| Replication | the five declared `KafkaTopic`s have RF=1 and 1 partition; the internal offsets/transaction topics and the Debezium Connect storage topics are RF=1 too, but their partition counts are not set in the chart, so they can spread over all three brokers | `03-source-topics.yaml`, `03-cdc-heartbeat-topics.yaml` |
| Quorum | 3 controllers; losing one keeps the quorum (2 of 3), losing two does not | KRaft majority rule |
| Listener | clients use the SCRAM-SHA-512 TLS listener 9095 | [#6](https://github.com/dasomel/beluga/issues/6) |

Because RF=1, a broker's partitions exist only on its own volume. Losing the volume loses those partitions' data.

## Scenarios

| # | Failure | Data | Availability | Status |
|---|---|---|---|---|
| A | A broker pod restarts (rollout, eviction, OOM), volume intact | kept | that broker's partitions are unavailable until it is back | rolling restarts on 2026-12-19 took about 1 minute per broker (observed during the #711 and #713 rollouts, not a dedicated drill) |
| B | One broker's volume or node is lost | that broker's partitions are **lost** | the other two brokers and the quorum stay up | **not exercised** |
| C | Two brokers' volumes or nodes are lost at once | their partitions are lost | the controller quorum is lost, the cluster is unavailable | **not exercised**; out of scope here, escalate to the owner |

## Detect

Read-only; isolate the kubeconfig first (see `AGENTS.md`).

```bash
kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.conditions}'
kubectl -n streaming get pods -l strimzi.io/cluster=beluga-kafka -o wide
kubectl -n streaming get kafkatopic
tests/02-ingest-cdc.sh       # PostgreSQL change reaches Kafka through Debezium
tests/03-stream-iceberg.sh   # Kafka to Flink to an Iceberg table, queried through Trino
tests/48-kafka-tls-negative.sh  # the TLS listener still rejects what it must
```

Do not run the Kafka JVM CLIs (`kafka-topics.sh` and similar) inside a broker: that has OOM-killed a 2Gi broker before.
Use the `KafkaTopic` resources, or `scripts/common/kafka_probe.py` streamed into the `clickstream-gen` pod (its modes are `topics`, `end-offsets`, `consume`, `topic-configs` and `placement`).

## A. Broker pod restart, volume intact

1. Wait. The pod keeps its PVC and rejoins. Check `Kafka` `Ready` and that the pod is `Running`.
2. Flink sources should resume from committed group offsets, and Debezium from its stored offsets, so nothing is
   replayed from scratch (expected from the job configuration; not observed for a broker restart). Run `tests/02` and `tests/03` once the broker is back.
3. If a broker does not return within a few minutes, read `kubectl -n streaming describe pod <broker>` and the PVC
   (`kubectl -n streaming get pvc`) before doing anything else. A pod stuck `Pending` usually means its PV's node is
   down or full, which is scenario B.

## A2. All VMs lose power at once

Observed on 2026-12-22 (#867). All VMs stopped without a shutdown. After the boot, the newest CDC events and
Debezium's newest stored offset were missing from Kafka, and `shop-cdc` took a new snapshot (`snapshot.mode:
when_needed`; events with `op: r`). A snapshot reports only rows that exist. An order deleted about 20 seconds before
it got no delete event and stayed in Iceberg. Every delete between the last stored event and the new snapshot is at
risk, including those after the boot.

Inferred, because the logs of that time are gone: Kafka had acknowledged records that the OS had not written to disk,
while PostgreSQL kept the newer slot position, so Debezium could not resume from its older offset.

Since D-KFSYNC-1 the brokers flush every append before the acknowledgement (`log.flush.interval.messages: 1`). In
one power cut of all four lab VMs (2026-12-27) the three topics checked lost no record, and Debezium resumed from its
stored offset without a new snapshot. It does not cover a lost volume (scenario B) or a lost replication slot.

After any power loss, and after **every** new snapshot of `shop-cdc`, run `tests/50`. `persistent_extra` lists the
rows that the snapshot could not remove. Confirm that each key is absent in PostgreSQL. Then remove it from
`iceberg.lake.orders` as an approved change, because the Flink job never will. `lake.customers` has the same exposure
and no such test.

## B. One broker's volume or node is lost

**Procedure only, not exercised.** Decide first what is lost: which topics had their single partition on that broker.
Read the mapping from the broker's own metadata, not from a broker shell:

```bash
kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - placement <topic>... < scripts/common/kafka_probe.py
```

Each line is `<topic>:<partition>:leader=<id>:replicas=<ids>:isr=<ids>`. The broker id is the node id of the pod
`beluga-kafka-mixed-<id>` (Strimzi names the pod after the node id; `kafkanodepool` `status.nodeIds` was `[0,1,2]`).
Read live on 2026-12-19 (RF=1, so leader = the only replica):

| Topic | Broker |
|---|---|
| `events.clickstream`, `__debezium-heartbeat.cdc.shop` | 0 |
| `cdc.shop.public.orders`, `cdc.shop.public.customers` | 2 |
| `cdc.shop.public.cdc_heartbeat` | 1 |
| `__consumer_offsets` (50 partitions: 16, 17 and 17 on brokers 0, 1, 2), `debezium-cluster-offsets` (25: 8, 8, 9), `debezium-cluster-status` (5: 1, 2, 2), `debezium-cluster-configs` (1 on broker 0) | spread over all three |

So each broker loss takes some data topics, and part of the connector and consumer-group offsets as well. This table is
a snapshot: the placement is chosen by Kafka and can change after a rebuild.

What is replayable, from the chart:

| Data | Replayable? | Basis |
|---|---|---|
| `cdc.shop.public.orders`, `cdc.shop.public.customers`, `cdc.shop.public.cdc_heartbeat` | from PostgreSQL, **except deletes** (A2) | Debezium `shop-cdc` uses `snapshot.mode: when_needed` and replication slot `beluga_shop_slot` |
| `events.clickstream` | **no** | synthetic generator output, produced once; lost records are not regenerated |
| Iceberg tables in SeaweedFS | already durable | Flink commits on checkpoints (30 s), independent of broker volumes |
| Connector offsets and consumer group offsets | **lost with their broker** if they lived there | internal topics are RF=1 as well |

Steps, each to be confirmed on a throwaway cluster before relying on it:

1. Stop making it worse: do not delete the `Kafka` or `KafkaNodePool` resources and do not remove PVCs of the healthy
   brokers.
2. Restore a node or volume for the lost broker (Kubernetes side). Whether Strimzi brings a broker back cleanly on an
   empty volume with the same node ID is **not verified here**; check the Strimzi documentation for the installed version
   (1.1.0) and test it before the first real loss.
3. After the broker is back, check which topics lost data and how Debezium and the Flink sources behave. Two outcomes
   need care: a Debezium re-snapshot with `when_needed` leaves rows deleted in the gap behind (seen in A2, run
   `tests/50`), and it is **unverified** whether the Flink sources fall back to `earliest` and write duplicates into the Iceberg tables.
4. Run `tests/02`, `tests/03` and `tests/48`, then compare Iceberg row counts against PostgreSQL for the
   CDC tables.

## Open questions this runbook cannot answer yet

- RTO and RPO for Kafka are not defined ([ha-dr-objectives](../ha-dr-objectives.md), D6 is a proposal, not a decision).
- Whether a scenario B drill is acceptable on the shared lab: it deletes a broker's data and pauses the pipeline, so it
  needs owner approval.
- Making brokers spread across nodes (anti-affinity) and raising RF to 3 with `min.insync.replicas` 2 would turn
  scenario B from data loss into a restart; that is the HA profile in [ha-dr-objectives](../ha-dr-objectives.md).

# Kafka TLS listener migration (#6)

English | [한국어](kafka-tls-migration-ko.md)

## Scope

Issue #6 asks for authenticated TLS on every production Kafka listener. Moving every client at
once would stop CDC and the Flink jobs together, so the work goes in steps: an additive
TLS listener first, then one client at a time, then the plaintext listener goes away.

## Decisions

- **D-KTLS-1: internal TLS listener `tls` on port 9095, SCRAM-SHA-512 authentication.** It sits
  next to the plaintext `plain` listener (9092) and stays when `strimzi.oauthListener` replaces
  9092 with the OAuth listener (9093).
  - **Why SCRAM:** one KafkaUser Secret (a password) works for the Python client, Kafka Connect
    and the Flink Kafka connector. It needs neither Keycloak (the D20 OAuth listener) nor a
    keystore per client (mTLS).
  - **Certificates:** the Strimzi cluster CA issues and renews the broker certificates. Their SANs
    include the bootstrap service FQDN (`beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local`)
    and each broker's address (checked live on 2026-12-01). Clients verify against `ca.crt` from
    `beluga-kafka-cluster-ca-cert`. Every current client runs in `streaming`, so no CA copy to
    another namespace is needed yet.
  - **Authorization:** cluster authorization stays off by default, so an authenticated user can
    reach every topic. ACLs come with D18 (simple) or D14 (OPA).
  - **Escape hatch:** `strimzi.scramTlsListener.enabled: false`.
- **D-KTLS-2: the clickstream generator moves first.** It is synthetic data, so a broken connection
  costs nothing but demo events. It gets the KafkaUser `clickstream-gen` (SCRAM-SHA-512). It gets
  an ACL (Write and Describe on `events.clickstream`) only where cluster authorization is on: a
  KafkaUser that asks for ACLs on a cluster without an authorizer never becomes Ready. The
  producer refuses to start when SASL_SSL is set without a user, password or CA file; it never
  falls back to plaintext.
- **D-KTLS-3: plaintext debt has an owner and a review-by date.**
  `scripts/ci/check-kafka-listener-security.py` (in `make validate`) already fails on any
  listener that is not TLS with supported authentication, except frozen entries. Each frozen
  entry now names an owner and a review-by date (2027-03-31), and the gate fails once the date
  has passed. The gate also pins the exact set of clients still on 9092. A client that moves
  must be removed from that set, and a new client on 9092 fails the gate.
- **D-KTLS-4: Debezium Connect moves second.** The worker connects to
  `beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local:9095` as the KafkaUser `debezium-connect`
  (SCRAM-SHA-512). `CONNECT_*` (the worker: its storage-topic clients and the shared admin client),
  `CONNECT_PRODUCER_*` (the source tasks' producer) and `CONNECT_CONSUMER_*` (any future sink task) each
  set `SASL_SSL`, `SCRAM-SHA-512`, the JAAS config from the Secret key `sasl.jaas.config` and a PEM
  truststore at `/kafka-ca/ca.crt` (only `ca.crt` of `beluga-kafka-cluster-ca-cert`, read-only).
  - **Why no `CONNECT_ADMIN_*`:** the image entrypoint (`quay.io/debezium/connect:3.6.1.Final`,
    `/docker-entrypoint.sh`) prints every `CONNECT_*` value at start-up except the names in its
    `SENSITIVE_PROPERTIES`. That list masks `CONNECT_SASL_JAAS_CONFIG`,
    `CONNECT_PRODUCER_SASL_JAAS_CONFIG` and `CONNECT_CONSUMER_SASL_JAAS_CONFIG`, but not
    `CONNECT_ADMIN_SASL_JAAS_CONFIG`. An admin override is not needed either: in connect-runtime
    4.3.0, `ConnectDistributed` builds the `SharedTopicAdmin` from `new HashMap<>(config.originals())`,
    the worker-level settings (checked in the bytecode).
  - **ACLs** (only where cluster authorization is on, as for D-KTLS-2): Read, Write, Describe,
    DescribeConfigs and Create on `debezium-cluster-configs`, `debezium-cluster-offsets` and
    `debezium-cluster-status` (the worker creates them and checks their cleanup policy); Write,
    Describe and Create on the prefixes `cdc.shop.` and `__debezium-heartbeat.` (the broker
    auto-creates new CDC topics on the first produce); Read on the group `debezium-cluster`.
  - **NetworkPolicy:** while the listener is on, Connect's Kafka egress and its broker ingress are
    9095 only, and 9092 is dropped for Connect (`tests/42`).
  - **CA renewal:** a PEM truststore is read once, at start-up. When Strimzi renews the cluster CA
    (the current one expires 2027-11-27), restart Connect after the renewal
    (`kubectl -n streaming rollout restart deployment/debezium-connect`) and run `tests/02` and
    `tests/29`. Whether the clickstream generator's client re-reads its CA file was not checked;
    restart it too.
  - **Cost:** the change restarts Connect once (no broker roll); CDC pauses for the start-up (about a
    minute) and resumes from the committed offsets, the replication slot keeping the WAL.
  - **Escape hatch:** `strimzi.scramTlsListener.enabled: false` (KafkaUser removed, Connect and its
    NetworkPolicies back on 9092).

## Clients and order

| Order | Client | Where it connects | Status |
|---|---|---|---|
| 1 | Clickstream generator (`Deployment/streaming/clickstream-gen`) | `KAFKA_BOOTSTRAP` env | Moved (D-KTLS-2) |
| 2 | Debezium Connect (`Deployment/streaming/debezium-connect`, CDC from PostgreSQL) | `BOOTSTRAP_SERVERS` env; `CONNECT_*`, `CONNECT_PRODUCER_*`, `CONNECT_CONSUMER_*` security settings | Moved in the chart (D-KTLS-4); live rollout pending until the ArgoCD sync and `tests/02`, `tests/29`, `tests/42` pass (CDC pauses while the single worker restarts) |
| 3 | Flink SQL jobs (`ConfigMap/streaming/flink-sql-files`: `cdc_orders`, `cdc_customers`, `events_sessionization`) | `properties.bootstrap.servers` in each job | Next: the connector options need `properties.security.protocol`, `properties.sasl.*` and a truststore readable by the TaskManagers; jobs are resubmitted and resume from committed group offsets |
| 4 | Remove `plain` (9092) | — | When the gate's client set is empty; delete the baseline entry |
| — | External NodePort listener (9094) | opt-in only | Stays off by default; needs TLS and authentication before it may be enabled outside a lab |

Not Kafka clients: Trino has no Kafka connector here, and the Manager reads Flink and
Kubernetes, not Kafka. `tests/02-ingest-cdc.sh` lists topics from inside a broker on
`localhost:9092`; move it with step 4.

## What happens on sync

Adding or changing a listener changes the broker configuration, so the Strimzi operator restarts
the three broker pods (`beluga-kafka-mixed-0..2`) one at a time. Every topic here has
replication factor 1. Each partition therefore lives on one broker and is unavailable while that
broker restarts. Producers (Debezium, the generator) retry, and the Flink jobs may restart their
tasks from the last checkpoint. The KRaft controller quorum (three combined nodes) keeps a
majority throughout. The restart length per broker was not measured here; expect tens of
seconds to a few minutes each.

Whether the Strimzi rolling restart waits on availability for replication-factor-1 topics was
not verified. The expectation, from the upstream code, is that it does not wait when the
replication factor is at or below `min.insync.replicas`.

## Observed on 2026-12-01 (#521 rollout)

- **Broker roll:** Strimzi restarted `beluga-kafka-mixed-0..2` one at a time between 05:41:44Z and
  05:43:17Z. Each broker was not ready for about 20–40 s. The KafkaUser became Ready, the generator
  produced over 9095, and anonymous, plaintext, TLS-without-SASL and wrong-password connections to
  9095 were all refused while correct SCRAM credentials worked. The Flink jobs stayed RUNNING and
  `tests/03` passed.
- **CDC stalled silently.** After the roll the `shop-cdc` connector was UNASSIGNED while its task
  reported RUNNING but was stuck (`Offset reader closed while attempting to read offsets` at
  05:42:32Z). `beluga_shop_slot` went inactive and `cdc.shop.public.orders` stopped at offset 38857.
  `POST /connectors/shop-cdc/restart?includeTasks=true` did not help; deleting the Debezium pod
  (about 06:00Z) recovered it, and `tests/29` passed again.
- **The old `tests/02` passed during the stall** because it checked the task state only. It now
  also requires the connector state RUNNING, a resolvable worker id, the replication slot active and
  the CDC end offsets advancing while the shop generator writes.
- **The worker id read `null:-1`.** The Debezium image takes its REST host from the second line after
  the BROADCAST line in `ip addr`, and under Cilium that line is `altname cilium_cni:eth0`, so the worker advertised an invalid URL. REST
  calls that the herder forwards to the group leader use that URL. Whether it caused the stall is
  not established: with one worker the assignment itself does not depend on it. It is fixed anyway
  (D-CDC-ADV-1: the pod IP is advertised).
- **Self-healing (D-CDC-LIVE-1):** a liveness probe restarts Connect when `shop-cdc` stays
  UNASSIGNED or FAILED, or the REST API stays unreachable, for about 10 minutes (3 minutes start-up
  grace, then 10 checks 60 s apart). A connector that is not registered yet, or is PAUSED or
  STOPPED, counts as healthy. A task stuck while the connector reports RUNNING is not detected by
  the probe; `tests/02` (offsets advancing) and `tests/29` catch it.
- **The manual recovery itself caused a System OOM.** The replacement Connect pod (about 05:50Z)
  was scheduled on `master-1`, the control-plane node (5.25Gi, about 75% used at rest). The
  default scheduler favours it because its memory *requests* ratio is the lowest (42%) although
  its actual use is the highest. 49 SystemOOM events followed (05:50:26Z–05:51:33Z); MetalLB
  (speaker, frr-k8s), Alertmanager, the clickstream generator and Connect itself (5 times) were
  OOMKilled. The cluster recovered by itself. The deletion skipped the node-memory pre-check that
  the #516 runbook requires. Fixes: D-CDC-NODE-1 keeps Connect off the control-plane node
  (required node affinity, `debezium.avoidControlPlane: true`), and D-CDC-RECREATE-1 replaces the
  single Connect worker without overlap (`maxSurge: 0`, `maxUnavailable: 1`), so two workers never run
  side by side.
- **Escape hatch from a probe restart cycle:** if a task keeps failing for a reason a restart
  cannot fix (for example a broken source), pause or stop the connector:
  `curl -X PUT localhost:8083/connectors/shop-cdc/pause` (or `/stop`) inside the Connect pod.
  A PAUSED or STOPPED connector counts as healthy, so the probe stops restarting Connect.
  `/resume` undoes it once the cause is fixed.

**For the next steps:** every broker roll can stall Connect this way, and moving Debezium to the
TLS listener (step 2) also restarts Connect itself. After each step, run `tests/02` and `tests/29`
rather than trusting the task state. If CDC is stalled and the probe has not acted yet, first check
where a new Connect pod can land and that node's memory: confirm the Deployment carries the
control-plane anti-affinity (`kubectl -n streaming get deploy debezium-connect -o
jsonpath='{.spec.template.spec.affinity}'`) and run `kubectl top nodes`; a worker needs room
for the 2Gi limit. Only then delete the Debezium pod:
`kubectl -n streaming delete pod -l app=debezium-connect`. The connector resumes from its
committed offsets, and the PostgreSQL slot keeps the WAL in between (bounded by
`max_slot_wal_keep_size`).

Still on the control-plane node `master-1` (listed, not changed here): the Kafka broker
`beluga-kafka-mixed-1`, pinned there by its local-path PersistentVolume, and the Strimzi cluster
operator. Moving the broker means moving its data and is a separate decision.

Single-node clusters: with `debezium.avoidControlPlane: true` (the default) Connect stays Pending
when the only node is the control plane, as on the Colima lab, and CDC stops. Such a cluster
must set `debezium.avoidControlPlane: false`.

## Verifying after sync

1. `kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.listeners}'` lists `tls` with port 9095.
2. `kubectl -n streaming get kafkauser clickstream-gen debezium-connect` are Ready, and the Secrets of the same names exist (do not print them).
3. The generator log shows produced events and no plaintext connection; `events.clickstream`
   keeps growing (`tests/03-stream-iceberg.sh` and the Flink `events_sessionization` job).
4. A client without credentials on 9095 is refused (anonymous access fails closed).
5. Debezium Connect (D-KTLS-4): the start-up log shows `BOOTSTRAP_SERVERS=...:9095` and
   `sasl.jaas.config=[hidden]` for each JAAS line, `shop-cdc` is RUNNING, and `tests/02` (CDC offsets
   advancing), `tests/29` and `tests/42` (Connect reaches 9095, 9092 dropped) pass.

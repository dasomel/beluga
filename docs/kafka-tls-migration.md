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

## Clients and order

| Order | Client | Where it connects | Status |
|---|---|---|---|
| 1 | Clickstream generator (`Deployment/streaming/clickstream-gen`) | `KAFKA_BOOTSTRAP` env | Moved (D-KTLS-2) |
| 2 | Debezium Connect (`Deployment/streaming/debezium-connect`, CDC from PostgreSQL) | `BOOTSTRAP_SERVERS` env; producer and admin client settings | Next: needs `CONNECT_SECURITY_PROTOCOL`, `CONNECT_SASL_*` and the matching `CONNECT_PRODUCER_*`/`CONNECT_CONSUMER_*` settings plus a truststore; CDC pauses while the worker restarts |
| 3 | Flink SQL jobs (`ConfigMap/streaming/flink-sql-files`: `cdc_orders`, `cdc_customers`, `events_sessionization`) | `properties.bootstrap.servers` in each job | After Debezium: the connector options need `properties.security.protocol`, `properties.sasl.*` and a truststore readable by the TaskManagers; jobs are resubmitted and resume from committed group offsets |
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

## Verifying after sync

1. `kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.listeners}'` lists `tls` with port 9095.
2. `kubectl -n streaming get kafkauser clickstream-gen` is Ready, and Secret `clickstream-gen` exists (do not print it).
3. The generator log shows produced events and no plaintext connection; `events.clickstream`
   keeps growing (`tests/03-stream-iceberg.sh` and the Flink `events_sessionization` job).
4. A client without credentials on 9095 is refused (anonymous access fails closed).

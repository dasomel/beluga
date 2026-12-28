# Streaming namespace network policy

English | [한국어](streaming-network-policy-ko.md)

Decision: D-NP-STR-1 (namespace-wide default-deny for `streaming` with explicit allows for Kafka, both operators,
Debezium Connect, the clickstream generator and Flink), #125 T-011/T-015. Source:
[`03b-streaming-network-policy.yaml`](../../gitops/charts/beluga-data/templates/03b-streaming-network-policy.yaml)
(plus the existing `flink-cluster-ingress` in `05-flink-operator.yaml`).

Status: static and render-verified (`tests/test_streaming_netpol.py`, `make validate`). The allow-list was checked
against live Hubble flows before the change (below). **Not yet applied or verified on a live cluster under the
deny**: restart the long-lived pods after the sync and run `tests/42-streaming-netpol.sh`.

## What runs here

| Pod (label) | Owner | Role |
|---|---|---|
| `beluga-kafka-mixed-0..2` (`strimzi.io/name=beluga-kafka-kafka`) | Strimzi (`KafkaNodePool mixed`) | KRaft controller + broker |
| `beluga-kafka-entity-operator` (`strimzi.io/name=beluga-kafka-entity-operator`) | Strimzi | topic and user operator |
| `strimzi-cluster-operator` (`strimzi.io/kind=cluster-operator`) | `scripts/gitops/01-argocd-bootstrap.sh` | Strimzi operator |
| `flink-kubernetes-operator` (`app.kubernetes.io/name=flink-kubernetes-operator`) | bootstrap (Helm, `webhook.create=false`) | Flink operator, no webhook |
| `debezium-connect` (`app=debezium-connect`) | this chart | Kafka Connect worker, CDC source `shop-cdc` |
| `debezium-register-shop` (`app=debezium-register-shop`) | this chart, Sync hook wave 1 | registers the connector |
| `clickstream-gen` (`app=clickstream-gen`) | this chart | demo producer (SCRAM over TLS, D-KTLS-2) |
| `flink-cluster` JobManager and TaskManagers (`app=flink-cluster`) | Flink operator (`FlinkDeployment`) | session cluster, three SQL jobs |
| `flink-sql-submit` (`app=flink-sql-submit`) | this chart, Sync hook wave 1 | submits the SQL jobs |

The two operators are not ArgoCD-managed, but they run in this namespace and fall under its deny. Their allows are
in place one sync wave before the deny.

## Live flow inventory (Hubble, 2026-12-03, before the change)

`hubble observe --namespace streaming` on all four Cilium agents (local Hubble in the agent): the agents' ring
buffers 21:10-21:14 UTC and a follow capture 21:14-21:29 UTC. No drops. New connections seen (pod names
collapsed to their workload):

| Source | Destination | Port | Covered by |
|---|---|---|---|
| `streaming/debezium-connect` | Kafka brokers (all three) | 9092 | `debezium-connect-egress`, `kafka-ingress` |
| `streaming/debezium-connect` | `database/postgres-main-1` | 5432 | `debezium-connect-egress` (+ `postgres-main-ingress`, D-NP-DB-1) |
| `streaming/clickstream-gen` | Kafka broker | 9095 | `clickstream-gen-egress`, `kafka-ingress` |
| `streaming/flink-cluster` (JM and TMs) | Kafka brokers | 9095 (9092 when the TLS listener is off) | `flink-cluster-egress`, `kafka-ingress` |
| `streaming/flink-cluster` | `storage/seaweedfs-0` | 8333 | `flink-cluster-egress` (+ `seaweedfs-data-plane-restrict`) |
| `streaming/flink-cluster` (TMs) | `lakehouse/lakekeeper` | 8181 | `flink-cluster-egress` (+ `lakekeeper-ingress`) |
| `streaming/flink-cluster` (TMs) | `iam/keycloak` | 8080 | `flink-cluster-egress` (with `lakekeeper.openfga.enabled`) |
| `streaming/flink-cluster` (TMs) | `streaming/flink-cluster` (JM) | 6123 | `flink-cluster-egress`, `flink-cluster-ingress` |
| `streaming/flink-cluster` (JM and TMs) | `kube-apiserver` 192.168.77.10 | 6443 | `flink-cluster-kube-apiserver-egress` |
| `streaming/flink-kubernetes-operator` | `streaming/flink-cluster` (JM) | 8081 | `flink-operator-egress`, `flink-cluster-ingress` |
| `streaming/flink-kubernetes-operator` | `kube-apiserver` | 6443 | `flink-operator-kube-apiserver-egress` |
| `streaming/strimzi-cluster-operator` | Kafka brokers | 9090, 9091 | `strimzi-operator-egress`, `kafka-ingress` |
| `streaming/strimzi-cluster-operator` | `kube-apiserver` | 6443 | `strimzi-operator-kube-apiserver-egress` |
| `streaming/beluga-kafka-entity-operator` | Kafka brokers | 9091 | `kafka-entity-operator-egress`, `kafka-ingress` |
| `streaming/beluga-kafka-entity-operator` | `kube-apiserver` | 6443 | `kafka-entity-operator-kube-apiserver-egress` |
| Kafka broker | Kafka broker (controller) | 9090 | `kafka-egress`, `kafka-ingress` |
| `platform-system/victoria-metrics` | `streaming/flink-cluster` (JM) | 9249 | `flink-cluster-ingress` (+ `victoria-metrics-egress`) |
| every pod above | `kube-system/coredns` | 53 | `allow-cluster-dns` |
| node (`host`, kubelet probes) | entity operator 8080/8081, Connect 8083, Flink operator 8085, Strimzi operator 8080 | | not subject to policy |

No running Kafka broker opened a connection to the API server in the window (the broker pods have no init container),
but every broker start does (D-NP-STREAM-API-1): Strimzi's `KubernetesSecretConfigProvider` reads the
`beluga-kafka-trustbundle` Secret and the per-broker Secret several times, first in the KRaft storage-format step and
then while the server starts. Without `kafka-broker-kube-apiserver-egress` a restarted broker crash-loops; seen on the
first broker roll after #574.
Not seen in the window but configured: the cluster operator to the Kafka agent 8443 (broker rolls only), broker to
broker 9091 (replication; every topic is RF=1 today) and 9092 (only in the insecure dev profile with the TLS listener
off; D-KTLS-5c removed the plain listener and its rules from every shipped profile), JM <-> TM 6121/6122/6124/6125, the two Sync hook
Jobs (`debezium-register-shop` -> Connect 8083, `flink-sql-submit` -> Lakekeeper, Keycloak, the JobManager 8081 and
S3; they ran at the last sync, before the window), the gateway and `manager-domain-api` to the JobManager 8081 (no
UI or Manager pipeline view was open), and clickstream-gen to `pypi.org`/`files.pythonhosted.org` 443 (only at pod
start).

## What is allowed

| Pod | Flow | Rule | Why |
|---|---|---|---|
| any | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | name resolution |
| Kafka nodes | <- other nodes and the cluster operator 9090; <- those and the entity operator 9091; <- the cluster operator 8443 | `kafka-ingress` | KRaft quorum, replication/internal clients, Kafka agent (same peers as Strimzi's generated policy) |
| Kafka nodes | <- the brokers 9092 (dev profile only); <- `clickstream-gen` (D-KTLS-2), `debezium-connect` (D-KTLS-4) and `flink-cluster` (D-KTLS-5a) on the SCRAM TLS port (9095), the first two on 9092 instead when `strimzi.scramTlsListener.enabled=false`; `flink-cluster` too since the cutover (D-KTLS-5b: its 9092 rule exists only with that flag off) | `kafka-ingress` | the plain and TLS client listeners (9092 rule absent with `strimzi.oauthListener`) |
| Kafka nodes | -> Kubernetes API (start-up only: the trustbundle and per-broker Secrets, in the KRaft storage-format step and during server start, D-NP-STREAM-API-1) | `kafka-broker-kube-apiserver-egress` | without it a restarted broker crash-loops with `Failed to retrieve Secret beluga-kafka-trustbundle` |
| Kafka nodes | -> other nodes 9090/9091/9092 | `kafka-egress` | quorum, replication, 9092 only in the dev profile without the TLS listener (D-KTLS-5c); with `strimzi.oauthListener` also `platform-system` `app=apisix` 443 (JWKS through the gateway) |
| Strimzi cluster operator | -> Kafka nodes 9090/9091/8443; Kubernetes API | `strimzi-operator-egress`, `strimzi-operator-kube-apiserver-egress` | reconcile, admin client, broker state |
| entity operator | -> Kafka nodes 9091; Kubernetes API | `kafka-entity-operator-egress`, `kafka-entity-operator-kube-apiserver-egress` | KafkaTopic/KafkaUser reconcile |
| `debezium-connect` | <- `debezium-register-shop`, itself 8083 | `debezium-connect-ingress` | connector registration, REST forwarding to the leader |
| `debezium-connect` | -> Kafka SCRAM TLS port (9092 when the listener is off), `database` `postgres-main` 5432, itself 8083 | `debezium-connect-egress` | Connect topics and CDC records, WAL stream |
| `debezium-register-shop` | -> `debezium-connect` 8083 | `debezium-register-shop-egress` | `curl PUT` of the connector config |
| `clickstream-gen` | -> Kafka SCRAM TLS port; `pypi.org`/`files.pythonhosted.org` 443 | `clickstream-gen-egress`, `clickstream-gen-package-index-egress` | producer; start-up `pip install --require-hashes` |
| `flink-cluster` | <- VictoriaMetrics 9249; <- gateway, `manager-domain-api`, `flink-sql-submit`, the Flink operator, itself 8081; <- itself 6121-6125 | `flink-cluster-ingress` (unchanged, now sync-wave -3) | metrics, REST/UI, RPC/blob/data |
| `flink-cluster` | -> itself 8081/6121-6125, the SCRAM TLS port (the SQL as rendered, D-KTLS-5a/5b; 9092 only with `strimzi.scramTlsListener.enabled=false`), `lakehouse` `app=lakekeeper` 8181, `storage` `app=seaweedfs` S3 port, `iam` `app=keycloak` 8080; Kubernetes API | `flink-cluster-egress`, `flink-cluster-kube-apiserver-egress` | JM/TM RPC, Kafka sources, Iceberg catalog and data, HA storage and checkpoints, catalog token, native resource manager and Kubernetes HA |
| `flink-sql-submit` | -> JobManager 8081, Lakekeeper 8181, S3, Keycloak 8080 | `flink-sql-submit-egress` | jobs/overview and submission, warehouse check, catalog planning |
| Flink operator | -> JobManager 8081; Kubernetes API | `flink-operator-egress`, `flink-operator-kube-apiserver-egress` | session cluster observation, FlinkDeployment reconcile |
| Strimzi cluster operator | <- `platform-system` VictoriaMetrics 8080 | `strimzi-operator-metrics-ingress` | CA expiry gauge scrape (D-ALERT-39, Service `strimzi-operator-metrics`) |

The Keycloak rules exist only with `lakekeeper.openfga.enabled` (on in every shipped profile).

Switches (each default `true`, all supported environments run Cilium): `strimzi.ciliumEntityEgress` (the three Strimzi
API rules: cluster operator, entity operator, brokers), `flink.ciliumEntityEgress` (the two Flink API rules), `clickstreamGen.ciliumFqdnEgress` (the package
index). Setting one to `false` only makes sense without Cilium; the matching workload then has no path under the
deny, so the streaming default-deny is effectively unsupported there (revert the template instead).
`tests/42-streaming-netpol.sh` requires all six CiliumNetworkPolicies.

Not allowed on purpose: any other pod to Kafka 9090/9091/8443, Connect 8083 or the JobManager; the brokers to
S3, PostgreSQL or the internet (the API server only through `kafka-broker-kube-apiserver-egress`); Connect to S3, Lakekeeper or the API server; clickstream-gen and Connect to 9092 when
the TLS listener is on; the hook Jobs beyond their targets; any `streaming` pod to the internet except
clickstream-gen's two index hosts. `flink-sql-submit` gets no Kafka egress: the planner builds the Kafka sources but
the JobManager/TaskManagers open them. Tests and ops scripts enter the pods with `kubectl exec`; the bootstrap
script's Connect call runs on the host. Kubelet probes come from the node and are not affected.

A new Kafka client (a pod or SQL file naming `beluga-kafka-kafka-bootstrap`) needs a peer and an egress rule here;
the render test fails until both exist (it scans every rendered pod in both charts and the Flink SQL files).

Order: the allows are ArgoCD sync-wave -3, `default-deny-all` -2, Kafka/FlinkDeployment/Deployments 0, the hook
Jobs 1.

## Residual risk

- **Strimzi's generated policies.** The Strimzi operator writes `beluga-kafka-network-policy-kafka` and
  `beluga-kafka-entity-operator` itself (not in git, not pruned by ArgoCD). NetworkPolicies are additive. Closed:
  the client listeners of `Kafka beluga-kafka` (`tls`, and `plain` in the dev profile) now carry `networkPolicyPeers`
  (clickstream-gen, debezium-connect, flink-cluster; same namespace), so Strimzi's rule on 9095 (9092) is no longer
  any-source and matches `kafka-ingress`; `tests/42` asserts that a pod in `default` is dropped there. Still wider than
  git: the entity operator's health ports 8080/8081 admit any source; 9090/9091/8443 stay restricted by Strimzi's own
  peers.
- Opt-in modes: `strimzi.opaAuthorizer` has no OPA URL in this repo and gets no egress here.
- Pods that started before the deny keep their established connections (Cilium conntrack); the deny is only proven
  once every long-lived pod restarts under it (`tests/42` refuses older pods).

## Diagnosing a dropped flow

Symptoms: a timeout (not a refused connection). Kafka clients: Connect logs `Error connecting to node` or the
connector turns `FAILED`/`UNASSIGNED`; Flink jobs restart or stop checkpointing (`FlinkCheckpointStalled`);
clickstream-gen stops producing. Operators: KafkaTopic/KafkaUser or the Kafka CR stop becoming `Ready`, the
FlinkDeployment stays `DEPLOYING`. Hooks: `debezium-register-shop` or `flink-sql-submit` retry until backoffLimit.

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n streaming get networkpolicy,ciliumnetworkpolicy`.
2. Watch drops on the node that runs the pod:

   ```bash
   NODE="$(kubectl -n streaming get pod <pod> -o jsonpath='{.spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace streaming --verdict DROPPED -f
   ```

   A dropped line names the source identity, the destination and the port. For a destination in another
   namespace, check that namespace's ingress policy too (database, lakehouse, storage are default-deny).
3. Fix forward by adding the missing allow to `03b-streaming-network-policy.yaml` (with its evidence) and the
   render test, commit, push and let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Rollback

Preferred: add the missing allow (above). Otherwise:

1. Revert the commit that added this policy, push, and let ArgoCD sync `beluga-data` (`prune: true` removes the
   policies). Re-add `streaming` to `scripts/ci/networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES` in
   the same revert (the revert does this when it is the whole commit).
2. Break-glass if the sync itself is blocked: disable auto-sync on the parent `beluga-root` first, then on
   `beluga-data` (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`;
   with only `beluga-data` disabled, `beluga-root` selfHeal restores its auto-sync from git). Then
   `kubectl -n streaming delete networkpolicy,ciliumnetworkpolicy --all` (every policy, not only the deny: a pod selected by any remaining allow stays isolated in that direction, so deleting `default-deny-all` alone does not restore a missed flow; ArgoCD recreates the chart's policies on re-enable; Strimzi recreates its own two on its next reconcile, during the break-glass, which re-isolates broker ingress to the ports Strimzi lists: 9092/9095 stay open to any source, but a missed flow to another broker port stays blocked until the fix) and fix forward. Once the fix is in git, re-enable
   both (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, then the same for
   `beluga-root`) and check `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`. (The `kubectl patch` equivalent, verified live, and the field-manager cleanup afterwards are in the [GitOps break-glass runbook](gitops-break-glass.md).) A plain delete without
   disabling auto-sync is re-applied by selfHeal.

Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is always recoverable with
`kubectl`. Removing the deny needs no restart.

## Verification

- Static: `python3 tests/test_streaming_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py` (alerting
  network contract, `flink-cluster-ingress`).
- Live, after the sync (the hook Jobs run in the same sync, after the deny):
  1. Restart every long-lived pod so it starts under the deny: the operators
     (`kubectl -n streaming rollout restart deployment/strimzi-cluster-operator deployment/flink-kubernetes-operator`;
     `KUBECONFIG=<isolated kubeconfig> bash scripts/gitops/restart-predating-deny.sh streaming` does this only for
     pods older than the deny, and the bootstrap runs it),
     the brokers (`kubectl -n streaming annotate strimzipodset beluga-kafka-mixed strimzi.io/manual-rolling-update=true`;
     Strimzi rolls one broker at a time and RF=1 partitions pause while their broker restarts), the entity
     operator, `debezium-connect` and `clickstream-gen` (`rollout restart`), and Flink
     (`kubectl -n streaming delete pod -l app=flink-cluster`; Kubernetes HA restores the jobs from their last
     checkpoint).
  2. `bash tests/42-streaming-netpol.sh`: pods newer than the deny, Kafka/topics/FlinkDeployment Ready, connector and
     the three jobs RUNNING, both hook Jobs succeeded after the deny, the clickstream and Debezium heartbeat topics
     grow, every job completes a new checkpoint, required egress connects and the rest is dropped (JobManager,
     Connect, a broker, clickstream-gen), the VictoriaMetrics flink scrape is up, and ingress from `default` and
     unlabeled pods is dropped (9092/9095 from `default` is reported as the residual risk above).
  3. End to end: `tests/02-ingest-cdc.sh`, `tests/03-stream-iceberg.sh`, `tests/29-cdc-slot-wal-retention.sh`,
     `tests/31-alerting-pipeline.sh` (flink series), `tests/41-database-netpol.sh` (Debezium connected),
     `scripts/ops/pipeline_e2e.py`.

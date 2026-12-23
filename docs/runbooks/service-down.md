# Core service or Kafka broker gone

English | [한국어](service-down-ko.md)

For [issue #14](https://github.com/dasomel/beluga/issues/14). Alerts: `ServiceDown` (label `service`),
`KafkaBrokerMissing`, `KafkaQuorumLost`, `KafkaAllBrokersDown` (`rules/services.yml`, D-ALERT-38).
**Status: written from the repository. Firing and this procedure have not been exercised on a live cluster.**

## What the alert means

For 10 minutes no running container was reported by the kubelet for the named service (or for the number of
brokers stated). The pod is gone, scaled to 0, cannot pull its image, cannot be scheduled, or its node stopped
answering scrapes. It does **not** mean the reverse: a hung, not-Ready or erroring container that is still running
raises nothing here.

## Check

Use an isolated kubeconfig ([AGENTS.md](../../AGENTS.md)). Set `NS` to the alert's `namespace` label, and `POD` to a pod
name from the first command.

```bash
NS=
POD=
kubectl -n "${NS:?}" get pods -o wide
kubectl -n "${NS:?}" get deployments,statefulsets
kubectl -n "${NS:?}" describe pod "${POD:?}"
kubectl -n "${NS:?}" get events --sort-by=.lastTimestamp
kubectl get nodes
```

| Finding | Likely cause and next step |
|---|---|
| `ImagePullBackOff` | Registry or digest problem; compare with [VERSIONS.md](../../VERSIONS.md) |
| `Pending` | No node fits (memory, affinity, PVC node binding); read the scheduler event |
| `Init:` not finished | Read the init container log (for example Superset's package install) |
| `CrashLoopBackOff` | `kubectl logs --previous`; also see `ContainerRestartingFrequently` |
| No pod, replicas 0 | Someone scaled it; Git declares the count, check the ArgoCD Application |
| Node `NotReady` or `ScrapeTargetDown` | Node or kubelet problem; if the node is healthy and only its scrape fails, this alert is false for that node |

## Kafka

- `KafkaBrokerMissing` alone (2 of 3): quorum holds. The more severe broker alerts mute its notification. Do not delete PVCs. See [Kafka broker loss](kafka-broker-loss.md).
- `KafkaQuorumLost` (fewer than 2) and `KafkaAllBrokersDown`: stream, CDC and sinks stop. Same runbook; also check the
  Strimzi cluster operator in `streaming`. A stopped CDC consumer makes the PostgreSQL slot retain WAL
  ([CDC slot WAL retention](cdc-slot-wal-retention.md)).

## Planned stop

Silence the alert in Alertmanager for the maintenance window.

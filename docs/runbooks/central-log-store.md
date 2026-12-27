# Central audit log store

English | [한국어](central-log-store-ko.md)

VictoriaLogs (`platform-system/victoria-logs`) with a Fluent Bit collector on every node
(`log-collection/log-collector`). Design: [ADR-0016](../adr/0016-central-audit-log-store.md). Retention 90 days.
**Not tamper-resistant**: no separate failure domain, no Object Lock.

## What is stored

| `audit_source` | Content |
|---|---|
| `opa` | decision logs: user, groups, operation, resource, result, query id |
| `apisix` | access log (stdout): address, host, path without query string, status, request id |
| `lakekeeper` | audit events: principal or user, action, resource, decision |
| `keycloak` | server log, including login and admin events: user, client, address |

Each record also has `node`, `stream` and `source_file` (names the pod). The log line is stored unchanged as `_msg`.

## Who can read it

The records hold user names and IP addresses. There is no gateway route and no login on the query API. Readers:

- anyone who can port-forward or exec in `platform-system` (in this lab: the k3s admin kubeconfig);
- root on a node (the volume, and the original log files);
- through the NetworkPolicy only the collector and VictoriaMetrics pods reach port 9428.

Keycloak `admins` map to ArgoCD `role:admin`, which can change the platform through GitOps-owned resources; treat
them as able to reach the store. Do not copy records that name a person into issues or pull requests.

## Query

```bash
kubectl -n platform-system port-forward svc/victoria-logs 9428:9428
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:1h {audit_source="opa"}' -d limit=20
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:24h {audit_source="keycloak"} "org.keycloak.events" | stats count()'
```

A web view is at `http://127.0.0.1:9428/select/vmui/`. Grafana has no data source: it needs a plugin download.

## Check

`bash tests/55-central-log-store.sh` (live, read-only).

## Alerts

| Alert | First check |
|---|---|
| `LogStoreDown` | `kubectl -n platform-system get pod -l app=victoria-logs`; PVC bound; Secret `victoria-metrics-admin-credential` |
| `LogCollectorDown` | `kubectl -n log-collection get pod -o wide` |
| `LogIngestionStopped`, `LogDeliveryFailing` | `kubectl -n log-collection logs ds/log-collector`; NetworkPolicies in both namespaces |
| `LogStoreNearDiskCap` | data size; records older than 90 days are removed anyway, above 4GiB earlier |

A collector buffers up to 256M per node while the store is down. A replaced collector reads the current log files again,
so duplicates are expected; count by the ids inside the line, not by rows.

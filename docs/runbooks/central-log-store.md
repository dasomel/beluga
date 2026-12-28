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

A record whose JSON line is over 256KB (VictoriaLogs `-insert.maxLineSizeBytes` default) is skipped, and the store
still answers 200, so the collector does not retry it: it exists only in the node log. Count:
`vl_too_long_lines_skipped_total` on `http://127.0.0.1:9428/metrics`. The collector itself skips lines over 2M.

A web view is at `http://127.0.0.1:9428/select/vmui/`. Grafana has no data source: it needs a plugin download.

## Check

`bash tests/55-central-log-store.sh` (live; on Vagrant set `BELUGA_GATEWAY_IP=192.168.77.200`). It logs in once as
`beluga-analyst`, runs one read-only query and requires a newer record of every source. It changes nothing.

Retention below 90 days: when the data is near the cap, the oldest days are removed first. Check the oldest record:

```bash
curl -s http://127.0.0.1:9428/metrics | grep -E 'vl_storage_log_min_timestamp_seconds|vl_data_size_bytes'
date +%s
```

If the data is near 16GiB and the oldest record is younger than 90 days, raise only `maxDiskUsage`,
after checking the free disk of its node. Leave `storage` alone: the `local-path` class does not support expansion, so a
larger request on the existing claim fails the `beluga-platform` sync, and `local-path` does not enforce the size anyway.

## Alerts

| Alert | First check |
|---|---|
| `LogStoreDown` | `kubectl -n platform-system get pod -l app=victoria-logs`; PVC bound; Secret `victoria-metrics-admin-credential` |
| `LogCollectorDown` | `kubectl -n log-collection get pod -o wide` |
| `LogIngestionStopped`, `LogDeliveryFailing` | `kubectl -n log-collection logs ds/log-collector`; NetworkPolicies in both namespaces |
| `LogSourceStopped` (label `name`) | the source pod and its log; collector log; the filter in `files/logging/fluent-bit.yaml`; for `opa` and `lakekeeper` also that Flink runs and DAG `iceberg_table_maintenance` is not paused |
| `KeycloakLoginFailures` | [below](#keycloakloginfailures) |
| `LogStoreNearDiskCap` | data size; data size and the oldest record (above); above 16GiB records go before 90 days |

A collector buffers up to 256M per node while the store is down. A replaced collector reads the current log files again,
so duplicates are expected; count by the ids inside the line, not by rows.

## KeycloakLoginFailures

Collectors counted 10 or more failed logins in 10 minutes (#49): `type="LOGIN_ERROR"` with error
`invalid_user_credentials` (wrong password or one-time code), `user_not_found` or `user_temporarily_disabled`
(an attempt on a locked account). Other login errors, client-credential failures and disabled accounts
(`user_disabled`) are not counted. The alert is per cluster and names no user or address.

Limits: a collector up for less than 15 minutes is left out. Failures it counts in its first 5 minutes never reach the
alert, and those in minutes 5 to 15 reach it late. A configuration change restarts every collector at about the same
time. Anyone who can reach the login page can raise the alert with made-up user names. In an extreme flood (over 1 MB of
failure lines per second) Keycloak log collection slows down and not every failure is counted.

Verified live on 2026-12-28: 11 failed logins with an unknown user were counted as 11; the alert was held back while the
collectors were younger than 15 minutes, then fired within a minute and reached Alertmanager's Manager portal receiver.

Look up the events (the output names users and addresses: keep it out of issues and pull requests):

```bash
kubectl -n platform-system port-forward svc/victoria-logs 9428:9428
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:30m {audit_source="keycloak"} "org.keycloak.events" "LOGIN_ERROR"' -d limit=100
```

Then:

1. Group by `username`, `clientId` and `ipAddress`. Many users from one address suggests password spraying; one user
   from many addresses suggests a targeted attempt. A script or client with an outdated password looks like one user,
   one address, at a steady rate.
2. Check the source. `ipAddress` is what Keycloak saw and can come from forwarded headers; compare with the APISIX
   access log at the same time.
3. Check brute-force protection (realm `beluga`: temporary lock after 10 failures of one user, up to 15 minutes). A
   locked user is unlocked in the Keycloak admin console (Users); find the cause first. The lock is per user and does
   not stop spraying across many users or unknown user names.
4. If a login by an affected user succeeded after the failures, treat it as a possible compromise and follow
   [security incident response](../security-incident-response.md) (at least S3).

# Alertmanager portal receiver: Beluga Manager

English | [한국어](alertmanager-portal-receiver-ko.md)

Decisions: [ADR-0011 D-ALERT-34](../adr/0011-alerting-vmalert-alertmanager.md) (chart) and D-MALERT-1..4 in the
[Manager API reference](../../manager/docs/api-reference.md#alerts). Coverage:
[monitoring and alerting](../monitoring-alerting-coverage.md#internal-portal-receiver-beluga-manager-2026-12-03).

Alertmanager posts every alert to the Manager intake `POST /api/v1/alerts/alertmanager`; the console **Alerts**
view shows them, and `Watchdog` is shown as a heartbeat. Alertmanager stays the authority: silence and inspect
alerts in the Alertmanager UI.

Both portal reads (`GET /api/v1/alerts` and `/api/v1/alerts/heartbeat`) use the normal signed-in console
authentication, like events. Every signed-in user may read them; no role was added or widened.

| Piece | Where |
|---|---|
| Toggle | `observability.alertmanager.portal.enabled` in `gitops/charts/beluga-platform/values.yaml` |
| Secret | `platform-system/alertmanager-portal-receiver`, keys `url` and `token`, created by the bootstrap; the token is also kept as `alertmanager-portal-token` in `beluga-credentials` |
| Alertmanager | mounts both keys at `/etc/alertmanager-portal/` (`url_file`, `credentials_file`), optional |
| Manager | mounts only `token` at `/var/run/secrets/alert-intake/token` (`ALERT_INTAKE_TOKEN_FILE`), optional |
| Network | `alertmanager-egress` (TCP 8787 to `app=manager-domain-api`), `manager-alert-intake-ingress` (TCP 8787 from `app=alertmanager` only) |
| Storage | manager-db tables `alert_occurrence`, `alert_heartbeat` (migration `0002_alerts.sql`), 30-day retention (`ALERT_RETENTION_DAYS`) |

## Enable (once per cluster)

The chart ships `portal.enabled: true` since the Manager images were pinned to the main `2f3ed0d` build, which
contains the intake. On a cluster that predates that pin, before it is synced:

1. Create the Secret (idempotent, prints no secret; needs `beluga-credentials`, so run after a full bootstrap):

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only
   ```

   A full bootstrap creates it as well.
2. Merge and sync the pin PR. Alertmanager (`Recreate`, via `checksum/config`) and `manager-domain-api` roll once.
3. Verify:

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml tests/31-alerting-pipeline.sh
   ```

   Expect `PASS portal receiver: ...`. With no earlier delivery in its notification log (first enable),
   Alertmanager sends the first `Watchdog` after about 10 s. After a restart it can take up to about 15 minutes: the
   log is kept on its PVC, so a `Watchdog` sent less than `repeat_interval` (10m) earlier is not repeated, and flushes
   come every `group_interval` (5m).
   Then open `https://manager.<baseDomain>` -> **Alerts**: the heartbeat shows `ok` and the time of the last delivery.

If the Secret is missing when the toggle syncs, both pods still start (the mounts are optional) but every delivery
fails: create the Secret with step 1; no restart is needed, the kubelet refreshes the mounted files within about a
minute and Alertmanager retries.

## Rotate the token

Both sides read the token file on every request, so rotation needs no restart:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml kubectl -n platform-system patch secret beluga-credentials --type json \
  -p '[{"op":"remove","path":"/data/alertmanager-portal-token"}]'
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only
```

The two pods pick up the new file at slightly different moments; deliveries in that window fail with 401 and are
retried by Alertmanager. This is a credential change: get approval on shared clusters.

## Disable

Set `portal.enabled: false` and sync. The render is byte-identical to the pre-D-ALERT-34 one; Alertmanager and the
Manager roll once. Stored rows stay in manager-db until pruned; the Secret may stay.

## Troubleshooting

| Symptom | Check |
|---|---|
| Heartbeat `never` or `stale` | `tests/31` output; Alertmanager logs `kubectl -n platform-system logs deploy/alertmanager \| grep manager-portal` |
| Alertmanager logs `401` | Token mismatch or the Manager file not refreshed yet; compare lengths only, never print values: `kubectl -n platform-system get secret alertmanager-portal-receiver -o jsonpath='{.data.token}' \| base64 -d \| wc -c` (at least 32) |
| Alertmanager logs `503` | Manager health: `components.alertIntake` must be `configured` and `auditStore` reachable (`ALERT_INTAKE_UNCONFIGURED` = token file missing or short; `ALERT_STORE_UNAVAILABLE` = manager-db down) |
| Alertmanager logs `404` | Manager image without the intake (pin), or the URL points through the gateway (proxy headers are refused) |
| Connection timeout | NetworkPolicies `alertmanager-egress` and `manager-alert-intake-ingress`; both are rendered only while the toggle is on |
| Alert still listed as firing | Alertmanager is authoritative; a firing row not re-delivered for 12 h is marked unconfirmed, and missed resolutions are closed by the next delivery of the same fingerprint |

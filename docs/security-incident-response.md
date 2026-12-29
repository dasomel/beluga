# Security incident response

English | [한국어](security-incident-response-ko.md)

Issue [#49](https://github.com/dasomel/beluga/issues/49). **Status: a process proposal with a measured gap analysis, written on
2026-12-19 from the repository and read-only reads of the live cluster.** Severity levels, response targets, contacts and
notification duties are **Proposed** and need the owner (section 9). Nothing here was exercised against a real incident, and
the one exercise (section 8) is a desk walkthrough by the author, not a team tabletop. Evidence grades: *repo* = read in the
repository, *live* = read from the running cluster (`get` only, no Secret values), *inferred* = reasoned, not observed.

This document does not replace the recovery runbooks. It starts when a *security* event is suspected; availability failures
stay with [dr-exercise-log](dr-exercise-log.md) and `docs/runbooks/`.

## 1. Severity (Proposed)

| Level | Meaning | Examples in Beluga |
|---|---|---|
| S1 | confirmed compromise or exposure of credentials, data or the control plane | `beluga-credentials` read by an unauthorized party; a malicious image running; the k3s admin kubeconfig leaked |
| S2 | probable compromise, or a security control found broken | a client secret in a log; a NetworkPolicy found missing; a CVE with a known exploit in an internet-facing component |
| S3 | suspicious event, no evidence of impact | repeated login failures, an unexpected Application diff |

Response targets (time to acknowledge, to contain) and the person who declares a level are **not defined**; see section 9.

## 2. Workflow

1. **Detect and record.** Open a private record (section 7) with the time, the reporter and what was seen.
2. **Triage.** Decide the level, the affected layer (identity, gateway, Kubernetes, data, storage, supply chain) and whether the
   event is still ongoing.
3. **Preserve evidence first** (section 4), before any step that deletes or restarts something.
4. **Contain** (section 5), choosing the least destructive lever that stops the spread.
5. **Eradicate and rotate** (section 6) what the attacker may have read.
6. **Recover** with the matching runbook: [identity](runbooks/identity-recovery.md), [GitOps state](runbooks/gitops-state-recovery.md),
   [control plane](runbooks/control-plane-loss.md), [SeaweedFS](runbooks/seaweedfs-recovery.md), [Kafka](runbooks/kafka-broker-loss.md).
7. **Review.** Within a fixed time after closure, record the causes and the corrective actions as issues (section 7).

Because the platform applications use `selfHeal: true` (repo: `gitops/apps/beluga-platform.yaml`, `beluga-data.yaml`), a
manual `scale 0` or `apply` is reverted. Durable containment goes through a Git commit, or through pausing ArgoCD
auto-sync as the [database network-policy runbook](runbooks/database-network-policy.md) describes: pause `beluga-root` first, because its
`selfHeal` restores the auto-sync of the others. Pausing auto-sync is itself a change to record: the
[GitOps break-glass runbook](runbooks/gitops-break-glass.md) holds the record template, the live-verified `kubectl` commands and the restore steps.

## 3. Detection: what exists and what does not

| Source | State | Grade |
|---|---|---|
| Alerts (vmalert `certificates`, `pipeline`, `storage`, `cdc-wal`, `logs`) | certificate expiry and infrastructure; one security alert, `KeycloakLoginFailures` (repeated failed Keycloak logins, verified live 2026-12-28); **no alert for privilege use, RBAC change, image or supply-chain events, or NetworkPolicy drops** | live, repo |
| Alert delivery | default route is a `null` receiver; a route with `continue: true` posts alerts to the Manager portal (the Watchdog heartbeat has its own first route); a Slack or webhook receiver is possible but off by default and needs an owner-approved values change | repo |
| Metrics and logs | VictoriaMetrics keeps metrics for 7 days; the central audit log store ([ADR-0016](adr/0016-central-audit-log-store.md), checked live with `tests/55` on 2026-12-28; the 90-day expiry itself has not been observed) keeps only OPA, APISIX, Lakekeeper and Keycloak logs for 90 days; `kubectl logs` is the log source for everything else except Airflow task logs, which are uploaded to the `airflow-logs` bucket in SeaweedFS (`remoteLogging`, not pruned; that bucket has no off-node copy) | live, repo |
| Kubernetes API audit | not enabled (the k3s flags have no audit option) | repo |
| Keycloak events and brute-force protection | user and admin events and a temporary brute-force lock are turned on for realm `beluga` by the keycloak-clients Sync hook (#49 C2) | repo |
| PostgreSQL | no `pgaudit`, no `log_connections` | repo |
| Gateway and OPA | access log and decision log go to container stdout | repo |
| Durable audit record | only `sso_change_event` in `manager-db` (Manager SSO change requests; append-only by grants only, which does not stop a database administrator) | repo |
| CI supply-chain gates | static, at build time; no runtime admission or detection | repo |

So today most security events are **not detected at all**; apart from repeated login failures, they are found by a person reading logs. The detection design is
[#35](https://github.com/dasomel/beluga/issues/35), [#44](https://github.com/dasomel/beluga/issues/44) and
[audit-retention](audit-retention.md); the older parts of those documents predate the metrics stack.

## 4. Evidence to preserve before remediation

Capture read-only, in this order, and store the output outside the cluster in the private incident record:

```bash
kubectl -n <ns> logs <pod> --all-containers --timestamps > <file>          # and --previous for restarted containers
kubectl -n <ns> get events --sort-by=.lastTimestamp > <file>               # events are short-lived
kubectl -n <ns> get <kind> <name> -o yaml > <file>                         # object state; never commit Secrets
kubectl -n argocd get applications.argoproj.io -o yaml > <file>            # sync history and revisions
git log --since=<time> --format=fuller                                     # what Git said at the time
```

Limits: container logs live on the node and are lost with the pod, node or VM, and are bounded by the container runtime's log rotation (the
Kafka Connect log file appender was removed in 2026-11 after it filled node storage, so Connect logs exist only on stdout; Airflow's local
task logs are cleaned after 3 days, but the copy in the `airflow-logs` bucket stays); events expire quickly; metrics keep 7 days; the PostgreSQL backups
keep 30 days. There is **no immutable store** and no documented forensic snapshot of volumes or node memory. Capture early.

## 5. Containment levers

| Goal | Lever | State |
|---|---|---|
| Stop a human identity | disable the user and end its sessions in Keycloak; remove it from the LDAP group | **no documented procedure**; the effect on Keycloak sessions and on the LDAP-authenticated PostgreSQL roles is untested (inferred) |
| Stop a service client | rotate its secret (section 6) | not repeatable for every client |
| Cut a route at the gateway | remove it from `apisix-routes.yaml` through a Git commit | repo; no kill-switch procedure |
| Isolate a workload | default-deny NetworkPolicy exists per namespace; a quarantine policy or label does not | repo |
| Remove a workload | a Git commit that sets replicas to 0, or pausing auto-sync first | repo |
| Revoke grants | edit `policies/` and recompile (a pull request) | slow, not an emergency path |

Do not exec Kafka JVM command-line tools inside a broker while investigating: that has already OOM-killed a broker.

## 6. Credential rotation: where it stands

The platform credentials are generated once by `scripts/gitops/01-argocd-bootstrap.sh`; `ensure_cred` **never overwrites an existing
key**, so re-running the bootstrap does not rotate anything. Per class, on 2026-12-19:

| Class | Repeatable today? | Why |
|---|---|---|
| SeaweedFS access and secret keys | **yes** | documented in the [access guide](access-guide-en.md): delete the key, re-run the bootstrap, restart SeaweedFS and its consumers |
| `alertmanager-portal-token` | **yes** | [runbook](runbooks/alertmanager-portal-receiver.md): patch the key out and run `--alert-receiver-secrets-only` |
| `pg-password` (`beluga_admin`) | **no** | the role password is set only at `initdb`; changing the Secret locks workloads out unless `ALTER ROLE` is also run (see [gitops-state-recovery](runbooks/gitops-state-recovery.md)) |
| CNPG `postgres-main-*` Secrets | **no** | "rotation is not established" ([privileged-access-inventory](privileged-access-inventory.md)) |
| Keycloak admin password | **no** (inferred) | the bootstrap admin applies at first start; no procedure |
| LDAP admin, reader and human user passwords | **no** (inferred) | set when `openldap-init` runs; no procedure |
| Keycloak client secrets | **unverified** | one line in the inventory ("authorized bootstrap, Keycloak sync, Manager restart"); the ADRs call revocation unverified live |
| OpenFGA key, Trino shared secret and keystore, Superset key, APISIX keys | **unverified** | consumers and restart order are not written down |
| Kafka SCRAM users and the Strimzi CA | **unverified** | Strimzi manages them; no procedure |
| cert-manager leaf certificates | yes (automatic renewal) | [certificate-lifecycle](certificate-lifecycle.md) |
| Internal CA | **no** | the trust distribution Job overwrites with a single CA, so there is no overlap window |
| k3s secrets encryption, admin kubeconfig certificate | **no** | proposed only ([encryption-at-rest](encryption-at-rest.md)) |

**The acceptance criterion "emergency credential rotation is repeatable" is not met.** Do not improvise a rotation of the
database or identity credentials during an incident: write the per-class runbook first (section 8, corrective action C1).

## 7. Records and closure

Keep each incident as a private record (outside the public repository) with: time line (UTC and KST), level, affected layer,
evidence captured and where, actions taken with who and when, rotated credentials, communications, and the closure decision.
An incident is closed only when every credential the attacker could have read is rotated or shown unreachable, the corrective
actions exist as issues, and the review is recorded. Public issues must not carry secrets, hostnames of the lab's internals or
evidence; link to the private record by identifier only. The retention period of these records is an owner decision.

## 8. Exercise 1: desk walkthrough (2026-12-19, by the author only)

Scenario: a Keycloak client secret (`client-secret-manager-query-history`) appears in a pasted log. Walking the sections above:

| Step | Result |
|---|---|
| Detect | **missed by design**: no log store, no secret scanning of logs at runtime (the repo gates scan the repository, not the cluster) |
| Preserve | possible by hand with section 4; no checklist existed before this document |
| Contain | the client can be stopped only by rotating its secret; no procedure; no way to list recent tokens issued to it |
| Rotate | unverified: whether the `keycloak-clients` Job rewrites the secret after the Secret key is replaced, and which consumers must restart |
| Recover | n/a |
| Record | no template existed |

Corrective actions (to become issues, owner to prioritize):

- C1 per-class rotation runbooks, starting with the classes marked no or unverified in section 6, each with a throwaway-cluster test.
- C2 enable Keycloak events and admin events, and a brute-force setting, with an alert on login failures. Declared: events and brute-force setting by the keycloak-clients Sync hook, alert `KeycloakLoginFailures` 2026-12-28 ([runbook](runbooks/central-log-store.md#keycloakloginfailures)), verified live the same day.
- C3 a log store with retention for the security-relevant sources, or a documented decision not to have one ([#35](https://github.com/dasomel/beluga/issues/35)). Partly addressed 2026-12-27 by ADR-0016 (four sources; not tamper-resistant).
- C4 a documented user and session kill procedure for Keycloak and LDAP, and its test.
- C5 a quarantine NetworkPolicy label for the workloads.
- C6 a security alert route (a receiver the owner chooses) and a security contact.

This is **not** a team tabletop: it has no second participant, no timing and no decision-making under pressure. The acceptance
criterion "an exercise is completed" stays open until the owner runs one.

## 9. Owner decisions (not made here)

- Severity names, response targets, and who may declare and close an incident.
- Contacts, escalation order and the channel for alerts and for incident coordination.
- Notification duties to users, partners or authorities after a data exposure, and their deadlines.
- Retention and storage of incident records.
- Whether live containment or rotation drills may run on the shared lab (they change credentials; they need approval each time).

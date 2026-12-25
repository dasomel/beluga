# Identity recovery (Keycloak and OpenLDAP)

English | [한국어](identity-recovery-ko.md)

Part of the recovery scenarios of [issue #32](https://github.com/dasomel/beluga/issues/32); results go to
[dr-exercise-log](../dr-exercise-log.md). **Status: written from the chart and live reads on 2026-12-19. No identity
loss has been exercised.** The one recovery path with evidence is the whole-platform rebuild of 2026-12-18/19, which ran the
identity chain below on new volumes and a new database (the VM was destroyed, so the volumes are new; the directory was not
checked for emptiness). Every step says whether it was observed or is only a procedure.

## Where identity state lives

| State | Where | Backed up? | Rebuilt from |
|---|---|---|---|
| Keycloak realm `beluga`, clients, users' Keycloak side, sessions | database `keycloak` in `postgres-main` (`KC_DB_URL` in `keycloak.yaml`) | yes, with the whole cluster (Barman Cloud to SeaweedFS, off-node copy; restore drill [dr-exercise-log](../dr-exercise-log.md)) | restore, or the realm ConfigMap (first start only) |
| Directory entries (`ou=users`, `ou=groups`, `ou=services`) | OpenLDAP PVCs `openldap-data` (2Gi) and `openldap-config` (1Gi), `local-path`, on the node they were created on (worker-1 on 2026-12-19) | **no** (the PostgreSQL backup does not cover them) | the `openldap-init` Job and the `keycloak-*` Jobs |
| Credentials: admin passwords, client secrets, user passwords | Kubernetes Secrets only (`beluga-credentials` in `platform-system`, per-component Secrets in `iam`) | **no** | nothing in Git; generated at bootstrap |

Directory content comes from two places. `openldap-init` (Sync hook, wave 2) adds the structure, the groups and the service
accounts with an idempotent add-if-missing. Human users are created in Keycloak by `keycloak-users` (wave 5) after
`keycloak-ldap-federation` (wave 3) attached the directory in `WRITABLE` mode, so Keycloak writes them into LDAP; the order
matters, and users created before the federation exist only in Keycloak.

## Scenarios

| # | Failure | Data | Status |
|---|---|---|---|
| A | Keycloak pod restarts | nothing lost (state is in PostgreSQL) | `keycloak` has a restart count of 4, the last 20 h before 2026-12-19, probably during start-up after the rebuild (no log was read), and has been stable since; not a dedicated drill |
| B | OpenLDAP volume or node lost | the whole directory | rebuild path ran once, on the 2026-12-18/19 rebuild (new volumes); a loss with a live Keycloak database is **not exercised** |
| C | Keycloak database lost, PostgreSQL otherwise healthy | realm state, sessions, Keycloak-side users | **not exercised** |
| D | Credentials lost (Secrets gone) | every password and client secret | **not exercised**; separate scenario, not covered here |

## Check that identity works (read-only)

```bash
kubectl -n iam get pods                       # keycloak and openldap Running, the Jobs Completed
tests/22-sso-login-e2e.sh                     # needs BELUGA_GATEWAY_IP; login, token claims, groups from LDAP
tests/20-gateway-sso.sh                       # gateway redirects to SSO
```

Baseline, measured 2026-12-19 on the running cluster and recorded in the [dr-exercise-log](../dr-exercise-log.md): `tests/22` passed, including the Manager login with `groups`
containing `/admins` and a tampered token answered 401.

## A. Keycloak pod restart

Wait for `Ready`. Nothing to restore. If it does not come back, read `kubectl -n iam logs deploy/keycloak` and the
database connection first: `postgres-main-rw.database.svc.cluster.local` must answer, and `keycloak-db-credential` (the `beluga_admin` user, owner of the `keycloak` database) must be valid.

## B. OpenLDAP volume or node lost

**Procedure only for the case with a live Keycloak database; the new-volume path ran on the 2026-12-18/19 rebuild.**

1. Let the volume come back empty (new PV on a healthy node). Do not delete the Keycloak database.
2. Run `openldap-init` again by syncing `beluga-platform` in ArgoCD (it is a Sync hook with `BeforeHookCreation`). It adds
   the structure, groups and service accounts (`svc-dbt`, `svc-maintenance`, `svc-manager-quality-reader`, `trino-svc`, `trino-reader`) only where
   missing.
   The same sync reruns the other identity hooks in wave order: federation (3), group mapper and role migration (4),
   clients and users (5). The group mapper is what puts `/admins` into the token `groups`, and the users Job needs the
   role migration, so do not run the users Job alone. Keycloak then rewrites the human users into LDAP.
3. Run `tests/22` and `tests/07-trino-authz-live.sh`.

Unverified: how Keycloak behaves when its database still holds users linked to directory entries that no longer exist
(federation links pointing at missing entries, user IDs, sessions), and whether the Jobs recreate them cleanly or fail
on conflict. Anything created in the directory by hand after bootstrap is lost; it is in no repository.

## C. Keycloak database lost

**Not exercised.** Two paths, to choose after reading the database state:

- PostgreSQL itself lost: restore `postgres-main` from the object store (`tests/34`, measured 82 s on 2026-12-19); the
  `keycloak` database comes back with it.
- Only the `keycloak` database lost: the realm import runs on first start only, so an empty database gets the realm from
  `keycloak-realm` (the ConfigMap), but client secrets and users are not in that JSON by design (`keycloak-clients` and
  `keycloak-users` set them). Whether the Jobs rebuild a usable realm from there is **unverified**.

## Open questions

- Neither the directory nor the credential Secrets are backed up. Whether they should be (or whether the directory
  stays reproducible from Git plus Keycloak) is an owner decision; [ha-dr-objectives](../ha-dr-objectives.md) lists
  OpenLDAP and Keycloak as T5 with per-component support not verified.
- A drill of B or C deletes identity data of the shared lab and needs owner approval.

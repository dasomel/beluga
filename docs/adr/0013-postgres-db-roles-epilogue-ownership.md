# ADR-0013: Ownership of the hand-maintained db-roles.sql epilogue

English | [한국어](0013-postgres-db-roles-epilogue-ownership-ko.md)

- Status: Accepted
- Date: 2026-12-04
- Owner: dasomel (standing direction for issue #107: take the recommended option at each
  decision and carry the work through)

## Context

`gitops/charts/beluga-data/files/db-roles.sql` is run by the `db-roles-setup` Sync hook as
`beluga_admin` on every `beluga-data` sync. Only the `BEGIN/END GENERATED BODY` section is
policy compiler output (`cd manager && npm run policyctl`, see AGENTS.md "manager Seam").
Before this ADR the body held the policy roles, their inheritance and the schema/table/sequence
grants. A hand-maintained prelude and epilogue held everything else.

Issue #107 (cut PostgreSQL privileges over to the compiler) was blocked on one human decision:
what to do with the epilogue. The compiler pieces already existed. Since beluga-manager #66/#78
(now in `manager/`), `policyctl` reads an optional `policies/logins.yaml` and emits D20 LOGIN
accounts, their policy-role memberships and `CONNECT`. `policies/` had no `logins.yaml`, so
that code path was unused. The CI fail-closed gate (#145) and the live cutover runbook (#143,
`docs/postgres-grants-cutover-runbook.md`) are done.

### Statement inventory (hand-maintained parts, before this ADR)

The compiler column is checked against `manager/packages/policy-compiler/src/compiler/pgddl.ts`.
Rows are labelled I1–I7 (inventory). The labels E1 and E2 used later name the two sections of
the new epilogue: E1 = I3 + I4, E2 = I7.

| # | Statement | Class | Compiler today | Live semantics |
|---|---|---|---|---|
| I1 | `\set ON_ERROR_STOP on` | Bootstrap-only (psql client directive) | No. It is not SQL and belongs to the Job wrapper. | The Job stops at the first SQL error. No privilege effect. |
| I2 | `GRANT CONNECT ON DATABASE shop TO analysts, engineers, admins;` | Grant that `policies/` can express | Yes, with `logins.yaml`: §6 emits `CONNECT` for `analysts` and `engineers` (roles with Postgres table grants that a login reaches). Not for `admins`, which has no direct table grant. | These roles and their logins may connect to `shop`. `PUBLIC` keeps PostgreSQL's default `CONNECT`/`TEMPORARY` on the database (nothing revokes it), and pg_hba limits who can authenticate. So this is defense in depth, not the only gate. |
| I3 | `GRANT admins TO beluga_admin;` | Bootstrap wiring of an externally owned identity (spec §10.2 D-I) | No. `beluga_admin` is created by CNPG with a password and owns the databases. `logins.yaml` models LDAP login accounts, and putting `beluga_admin` there would make the compiler issue `CREATE ROLE` and `CONNECT` logic for a CNPG-owned role. A separate "service binding" schema would be needed. Not proposed. | The DB owner and service login used by the hook Job and by Airflow/Superset/OpenMetadata/Lakekeeper inherits `admins`. |
| I4 | `GRANT ALL PRIVILEGES ON DATABASE shop TO admins;` | Database-level grant that `policies/` could express with a small schema extension | No. It would need a new `databaseGrants` field and emitter. | `admins` (so `beluga-admin` and `beluga_admin`) has `CONNECT`, `CREATE` (create schemas in `shop`) and `TEMPORARY` on `shop`. |
| I5 | `DO $$ … CREATE ROLE "beluga-analyst"/"beluga-engineer"/"beluga-admin" WITH LOGIN INHERIT … $$` | Login creation | Yes, with `logins.yaml` (§4). The name keeps the LDAP uid's hyphen (`toPgLoginIdentifier`). | Three LDAP-authenticated login accounts with no stored password (pg_hba `ldap`). |
| I6 | `GRANT analysts TO "beluga-analyst";` `GRANT engineers TO "beluga-engineer";` `GRANT admins TO "beluga-admin";` | Role membership | Yes, with `logins.yaml` (§5). | Each login inherits its policy role, and through D19 inheritance the roles below it. |
| I7 | `DO $$` Task 18 legacy cleanup (`ALTER DEFAULT PRIVILEGES … REVOKE`, `REVOKE …`, `DROP ROLE beluga_engineer/beluga_analyst`) `$$` | One-time migration (idempotent) | No, by design. The compiler never emits `REVOKE` or `ALTER DEFAULT PRIVILEGES`, and test 14 rejects both in the body. | Removes the pre-Task-18 privilege roles if they exist. On a clean cluster it does nothing. |

There is no ownership statement (`ALTER … OWNER`) in the file. Ownership comes from CNPG
bootstrap: `beluga_admin` owns `shop`, its `public` schema and, through `shop-seed`, the tables.
No default privileges are granted. The earlier cutover removed `ALTER DEFAULT PRIVILEGES … GRANT`
(the runbook §3-1 revokes leftovers on live clusters), and I7 only revokes.

## Options

- **(A) Absorb everything expressible.** Declare logins (I2, I5, I6), add a `databaseGrants`
  schema and emitter for I4, and keep only I1, I3 and I7 by hand. One source for every grant.
  The cost is a new compiler contract for one statement whose least-privilege status is still
  open (does `admins` need `CREATE` on `shop`?). If the answer is "narrow it", absorbing it first
  is wasted work. I3 and I7 stay by hand in any case.
- **(B) Keep the epilogue by hand and pin it with a drift checker.** No policy change. The cost
  is two sources for login accounts: the compiler supports `logins.yaml` but it is not used, so
  the D20 accounts, their memberships and `CONNECT` stay outside `policies/` and outside the
  Manager policy projection.
- **(C) Hybrid (chosen).** Absorb what the compiler already expresses (I2, I5, I6) by adding
  `policies/logins.yaml`, with no compiler change. Keep I3, I4 and I7 by hand (as the new
  epilogue sections E1 = I3 + I4 and E2 = I7), and pin the
  remaining prelude and epilogue as exact normalized text in test 14.

Criteria: least privilege, no privilege change without an explicit statement, reversibility,
and a single source of truth. C moves every statement the compiler can already express to
`policies/`. It changes no privilege (see Equivalence). It is reverted by one `git revert`
because the Job is additive and the ACLs are equal either way. The pin keeps a hand-written
grant from coming back unnoticed. A leaves an open least-privilege question inside a new
compiler contract. B keeps a second source for login accounts.

## Decisions

### D-PGEPI-1: D20 login accounts are policy declarations

`policies/logins.yaml` declares `beluga-analyst` (memberOf `analysts`), `beluga-engineer`
(`engineers`) and `beluga-admin` (`admins`), all on database `shop`. The Generated Body now also
holds §4 LOGIN accounts, §5 memberships and §6 `CONNECT`. Login names stay the LDAP uid. They
are login accounts, not the legacy role aliases that AGENTS.md forbids, and the compiler's
`LOGIN_NAME_COLLISION` check rejects a login that collides with a policy role.
Cost: the `CONNECT` set is derived, not listed (see Equivalence for `admins`).
Escape hatch: delete `logins.yaml` and restore the hand-written lines.

### D-PGEPI-2: Bootstrap wiring stays hand-written, verbatim

The `CREATE` question below was settled by D-PGEPI-5 on 2026-12-27; E1 is still hand-written.

Epilogue E1 keeps `GRANT admins TO beluga_admin;` and `GRANT ALL PRIVILEGES ON DATABASE shop TO
admins;` unchanged. Whether `admins` needs database `CREATE` on `shop` is a separate
least-privilege decision. Narrowing it is a privilege change and needs its own explicit
statement. If the grant is kept, a `databaseGrants` schema can absorb it later (option A for
this one statement).
Cost: one grant outside `policies/`. Escape hatch: that follow-up.

### D-PGEPI-3: The hand-maintained parts are pinned

The E2 parts of this decision ended with D-PGEPI-4 on 2026-12-27, and D-PGEPI-5 made E1 three statements.

`tests/14-policy-compiler-seam.sh` (`verify_postgres_epilogue_pin`) requires that the prelude
is exactly `\set ON_ERROR_STOP on`; that the epilogue, outside its DO block, is exactly the
two E1 statements in order; and that there is exactly one epilogue DO block (E2) whose
normalized text (comment lines dropped, each line trimmed) equals the pinned cleanup text
exactly, line for line and in order. Like E1, this is an exact match, not a keyword check:
any added, removed or changed statement in E2 fails, including `ALTER ROLE`, `EXECUTE`
(dynamic SQL), `DROP OWNED` and an extra `REVOKE`. Negative self-tests cover an added
`GRANT CONNECT` outside the block, a widened E1 grant, and these statements injected into E2:
`GRANT`, `ALTER ROLE … CREATEROLE`, `ALTER ROLE … LOGIN`, `EXECUTE 'GR' || 'ANT …'`,
`DROP OWNED BY` and `REVOKE CONNECT`. The legacy
alias guard now looks for the cleanup section by its own marker (`-- E2. Task 18`) after
`END GENERATED BODY`. The old `^-- 6\.` marker would first match the new generated
"`-- 6. CONNECT`" section and skip checking everything after it.
Cost: changing E1 or E2 means editing this test with an ADR update. Escape hatch: that update.

### D-PGEPI-4: The legacy cleanup stays until live clusters are verified clean (done, 2026-12-27)

Epilogue E2 (formerly section 6) is kept as is. Remove it in a separate change once every live
cluster shows no `beluga_analyst`/`beluga_engineer` role (runbook §7-1). The removal also
updates the D-PGEPI-3 pin.

Done on 2026-12-27 (#558): the only live cluster (Vagrant) has neither role in `pg_roles`, and the Kakao cluster no
longer exists. E2 is removed. Test 14 now pins the epilogue as the E1 statements only, so any DO block fails, and
rejects the legacy role names anywhere in the SQL code. No privilege changes: the block did nothing on a clean cluster.
Cost: a cluster restored from a backup taken before Task 18 would keep the old roles. Escape hatch: take the
`DO` block of section E2 from `git show e0efb272:gitops/charts/beluga-data/files/db-roles.sql` and run it once on `shop`
as `beluga_admin`, as the Job did. As another role, its `ALTER DEFAULT PRIVILEGES` would not touch the entries that
`beluga_admin` granted, and `DROP ROLE` would fail. A backup from 2026-08-12 or earlier can also hold a default `SELECT`
granted to `beluga_analyst`, which the block never revoked; if `pg_default_acl` shows it, first run
`ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM beluga_analyst;` as `beluga_admin`.

### D-PGEPI-5: `admins` has no database `CREATE` on `shop` (2026-12-27)

Owner decision (#558). E1 now grants `admins` only `CONNECT` and `TEMPORARY` and revokes `CREATE`; the `REVOKE` is needed
because clusters that ran the earlier `GRANT ALL` keep it otherwise. `CREATE` on a database allows new schemas,
publications and trusted extensions. Nothing in this repository creates those as a human admin. The one login that loses it is
`beluga-admin`. The service login `beluga_admin` keeps it: it owns `shop` and has its own grant.
Test 14 pins the three E1 statements in order.
Cost: a human admin who needs a new schema in `shop` declares it in the repository or uses the owner login.
Escape hatch: revert this change; the next sync grants `ALL` again.

## Equivalence (no privilege change)

This section describes the 2026-12-04 change. D-PGEPI-5 later removed one privilege on purpose.

Evidence grade: static only. A normalized statement model of the old and new `db-roles.sql`
was compared: role attributes, memberships, direct privileges with database `ALL` expanded to
`CONNECT, CREATE, TEMPORARY`, the cleanup block, and the inherited (effective) privileges of
every principal.

- Role attributes 8 = 8, memberships 6 = 6, direct privileges 18 = 18, cleanup block 1 = 1,
  effective privileges 72 = 72. No tuple was added or removed.
- Textual differences and why they change nothing:
  1. `GRANT CONNECT ON DATABASE shop TO admins` is no longer written out. E1 grants `ALL`, which
     includes `CONNECT`, with the same grantor (`beluga_admin`). PostgreSQL keeps one aclitem per
     grantee and grantor, so `shop.datacl` still holds the same `admins=CTc/beluga_admin` entry.
     `admins` also inherits `CONNECT` through `engineers` → `analysts`.
  2. `CONNECT` is now granted after the logins are created and bound. The logins are created in
     alphabetical order. No statement depends on that order.
  3. Comments only: the section header moves to E1/E2, and the login-name rationale moves to
     `policies/logins.yaml`.
- Also unchanged: the trino.rego and Keycloak outputs (test 14: 0 diff); `overviewPolicy.generated.ts`
  changes only its `version` hash (a new input file) and the `postgres-grant` artefact hash and
  line count.

Live proof is still outstanding: runbook §7 snapshots before and after the sync must be equal.

## Cutover plan

This plan is for the 2026-12-04 change. For D-PGEPI-5, runbook §7 lists the two values that must change.

1. **Offline (this change).** Add `policies/logins.yaml` and regenerate the Generated Body
   (`cd manager && npm run policyctl -- compile <repo>/policies --out <dir>`, copied between the
   markers). Reduce the epilogue to E1/E2. Run `npm run generate:overview-policy`. Pin the
   epilogue in test 14. No compiler or schema code changes.
2. **Static gates.** `bash tests/14-policy-compiler-seam.sh`, `cd manager && make verify && npm test`.
3. **Live prerequisite, independent of this ADR.** If a cluster ever ran the pre-`36a9614` Job,
   run runbook §2–5 (blanket-grant and default-privilege REVOKE) first or separately.
4. **Live cutover (Vagrant lab).** Runbook §7: take a read-only snapshot (7-1 to 7-7), merge,
   run a full `beluga-data` sync (no `--resource` filter, so the Sync hook runs), check the
   `db-roles-setup` log, take the snapshot again and require zero difference. Then check an
   LDAP login as `beluga-analyst` and run `tests/06-authz-defaults.sh`.
5. **Rollback.** `git revert` and sync. No REVOKE is needed because the ACLs and memberships are
   equal on both sides. If the Job fails, `ON_ERROR_STOP` stops it before later statements, and
   the earlier statements are idempotent re-grants of existing privileges.

## Consequences

- Every login, membership and `CONNECT` for human PostgreSQL access is now in `policies/` and in
  the Manager policy projection. The hand-maintained remainder is E1, three pinned statements
  (plus one cleanup block until 2026-12-27, D-PGEPI-4).
- Adding a new D20 login is a `logins.yaml` change, and the matching pg_hba line in
  `02-cnpg.yaml` must still be added by hand. It is not generated.
- The least-privilege review of `admins`' database `CREATE` (D-PGEPI-2) ended with D-PGEPI-5. No follow-up is open.

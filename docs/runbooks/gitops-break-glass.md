# GitOps break-glass (pausing ArgoCD auto-sync for a deliberate live change)

English | [한국어](gitops-break-glass-ko.md)

Refs [issue #39](https://github.com/dasomel/beluga/issues/39), task T6 of
[GitOps drift control](../gitops-drift-control.md) (sections 4.3 and 7). **Status: procedure dry-run on the Vagrant lab on
2026-12-20 (main `765442d9`): pause, out-of-band change, restore, field-manager cleanup and `make drift-live` were observed
(see [Dry-run evidence](#dry-run-evidence-2026-12-20)). Committing the change to Git, `beluga-data` and the `argocd` CLI form
were not exercised.** Who may approve a break-glass and for how long is owner decision D2 of that document; the values
below are labelled **Proposed**.

## When to use it

Only for a **deliberate emergency live change** that cannot wait for the normal path (commit, review, merge, ArgoCD sync),
for example when the sync itself is blocked or a live fix must hold while its commit is reviewed.

It is **not** the response to unauthorized drift. There the default stays: `selfHeal` (on in every Application in
`gitops/apps/`) reverts the change, and the operator confirms with `make drift-live` and records the finding
([drift control](../gitops-drift-control.md) 4.3). A rollback is a `git revert`, not a pause: ArgoCD does not allow its
`rollback` command on an Application with automated sync.

## Preconditions

- An isolated kubeconfig, as `AGENTS.md` requires. Never use the shared `~/.kube/config`, whose current-context changes
  under other sessions:

  ```bash
  kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
  export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
  ```

  (On Colima the repository-local file does not point at the cluster: see [colima-single-node](../colima-single-node.md).)
- RBAC to `patch` `applications.argoproj.io` in `argocd`.
- A break-glass record opened **before** the pause (next section).
- `make drift-live` passes before you start, so the findings afterwards are yours.

## Break-glass record

Open it before the pause and close it after the restore. Keep it in the follow-up PR body, or in an issue until the PR
exists (**Proposed**). How long records are retained is not assigned to any owner decision yet: D4 covers only the
drift-evidence period, and [drift control](../gitops-drift-control.md) 4.4 proposes keeping the records with that evidence
(**Proposed**).

| Field | Content |
|---|---|
| Who | operator, and the approver |
| What | the exact live change (resource, namespace, field, command) |
| Why | the incident or blocker that rules out the normal path |
| Start | UTC time of the pause |
| Expiry | UTC time by which sync must be restored, whatever the state of the fix |
| Affected Application | `beluga-platform` or `beluga-data` (and `beluga-root`, which is always paused too) |
| Git follow-up PR | link to the PR that commits the same change |
| Restore time | UTC time automated sync was back on both Applications, and the `make drift-live` result |

**Proposed** default for D2 (owner decision, not decided): approval by the single owner, a short expiry stated as a
concrete time in the record, and a mandatory Git commit of the same change afterwards.

## Procedure

Run in the 2026-12-20 dry-run, with `<app>` = `beluga-platform`: step 1 (the `kubectl` form, `beluga-root` then
`beluga-platform`), step 2, step 3 (a comment line added to ConfigMap `iam/opa-config`, no restart), step 5, step 6,
step 7 (one cleanup per Application) and the `make drift-live` of step 8. Not run: the `argocd app set` form and the
`/operation` clear of step 1, the re-check after one reconcile interval of step 2 as a separate command, step 4, a
`rollout restart` in step 3, the `git fetch origin` and `make release-preflight` of step 8. `beluga-data` works the same
way by the same Application schema, but was not exercised.

### 1. Pause, parent first

`beluga-root` re-applies the committed child Applications; with only the child paused, its `selfHeal` restores the
child's auto-sync from Git. Pause the parent first:

```bash
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application <app>       --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
```

The `argocd` CLI form used in the network-policy runbooks, `argocd app set <app> --sync-policy none` (parent first as
well), is an alternative; it was **not** exercised because the CLI is not installed on the operator host. The `kubectl`
form above is the verified one.

Removing `automated` does not cancel a sync already in flight. If one is running, clear it as the
[argocd network-policy runbook](argocd-network-policy.md) does (`kubectl -n argocd patch application <name> --type json
-p '[{"op":"remove","path":"/operation"}]' || true`); not needed and not exercised in the drill.

### 2. Verify the pause

```bash
kubectl -n argocd get application beluga-root <app> \
  -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

Each name must be followed by nothing. Note the start time in the record.

Run the same command again after one reconcile interval (120 s plus up to 60 s jitter, so about 3 minutes): a sync that
was already in flight when you paused can re-apply the committed `automated` block. If it is back, clear the pending
operation (step 1) and pause again. (In the drill this was not re-checked as a separate command; the out-of-band change
was still present 240 s later.)

### 3. Make the change

Apply the live change. A ConfigMap-only change does not restart anything: run `kubectl rollout restart` on the
Deployments that read it (`AGENTS.md`).

### 4. Commit the same change to Git (not exercised)

Commit the same change on a branch and open a PR; link it in the record. The Applications track `targetRevision: HEAD`
of `https://github.com/dasomel/beluga.git`, so restoring sync reverts the live change unless the fix is **merged and
pushed** by then. Before step 5 check that the commit named by `git ls-remote origin main` contains the commit that holds the fix, and that
ArgoCD sees it (`kubectl -n argocd get application <app> -o jsonpath='{.status.sync.revision}'` after a refresh). The
merge gates of `AGENTS.md` still apply (independent review; an admin merge needs its reason in the PR body).

### 5. Restore, child first, then the parent

```bash
kubectl -n argocd patch application <app>       --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
```

These are the committed values (`prune: true`, `selfHeal: true` in every file of `gitops/apps/`).

### 6. Wait for Synced/Healthy

```bash
kubectl -n argocd get applications.argoproj.io \
  -o custom-columns=N:.metadata.name,S:.status.sync.status,H:.status.health.status,A:.spec.syncPolicy.automated
```

All three Applications must be `Synced`, `Healthy`, `map[prune:true selfHeal:true]`. In the drill this took about 20 s.

### 7. Remove the `kubectl-patch` field manager

The patches leave a `kubectl-patch/Update` entry in `metadata.managedFields` of each Application, owning
`spec.syncPolicy.automated`. ArgoCD does not remove it. List the managers with their index:

```bash
for a in beluga-root <app>; do
  echo "== $a generation=$(kubectl -n argocd get application "$a" -o jsonpath='{.metadata.generation}')"
  kubectl -n argocd get application "$a" \
    -o jsonpath='{range .metadata.managedFields[*]}{.manager}/{.operation}{"\n"}{end}' | nl -v0
done
```

Remove exactly that entry, once per Application, each with **its own** index from the listing (in the drill: 3 on
`beluga-root`, 1 on `beluga-platform`). The `test` op makes the patch fail if the index no longer points at
`kubectl-patch` (for example because the list changed in between); re-list and retry then:

```bash
IDX_ROOT=<index printed for kubectl-patch on beluga-root>
kubectl -n argocd patch application beluga-root --type json -p "[
  {\"op\":\"test\",\"path\":\"/metadata/managedFields/${IDX_ROOT}/manager\",\"value\":\"kubectl-patch\"},
  {\"op\":\"remove\",\"path\":\"/metadata/managedFields/${IDX_ROOT}\"}]"

IDX_APP=<index printed for kubectl-patch on <app>>
kubectl -n argocd patch application <app> --type json -p "[
  {\"op\":\"test\",\"path\":\"/metadata/managedFields/${IDX_APP}/manager\",\"value\":\"kubectl-patch\"},
  {\"op\":\"remove\",\"path\":\"/metadata/managedFields/${IDX_APP}\"}]"
```

Re-run the listing: `kubectl-patch` must be gone and `metadata.generation` unchanged (managedFields are metadata, not
spec). Leave other managers alone; on `beluga-root`, `kubectl-client-side-apply/Update` comes from the bootstrap
`kubectl apply` and was there before. Also list the managers of the resource you changed in step 3: in the drill the
ConfigMap had only `argocd-controller/Apply` afterwards, but a `kubectl-*` manager on a field that Argo does not own
survives `selfHeal` and has to be released the same way.

### 8. Verify and close the record

```bash
git fetch origin                      # drift-live's default revision is origin/main, which must equal git ls-remote
make drift-live                       # must print RESULT: PASS, unauthorized 0
```

If the break-glass falls around a release, run `make release-preflight RELEASE_REV=<40-hex sha>` too. It needs a clean
checkout whose `HEAD` is exactly `RELEASE_REV`, and the SHA follows [drift control](../gitops-drift-control.md) 4.5:
before promotion the currently deployed/synced SHA, after promotion and ArgoCD sync the release SHA.
Write the restore time and the result into the record.

## Signals while paused

A pause is visible to `make drift-live`, which can catch a forgotten one, but only when someone runs the check: nothing
schedules it (task T2 of [drift control](../gitops-drift-control.md) section 7 is open). While paused, `make drift-live` reported (drill, 04:16:33Z):

```text
UNAUTHORIZED resource: Application/argocd/beluga-platform (app beluga-root) - OutOfSync ...
UNAUTHORIZED resource: Application/argocd/beluga-root (app beluga-root) - OutOfSync ...
UNAUTHORIZED sync: Application/beluga-root - sync status is 'OutOfSync', expected 'Synced'
UNAUTHORIZED syncpolicy: Application/beluga-platform - live syncPolicy.automated is absent, Git declares prune/selfHeal true ...
UNAUTHORIZED syncpolicy: Application/beluga-root - live syncPolicy.automated is absent, Git declares prune/selfHeal true ...
RESULT: FAIL (unauthorized drift)
```

The `syncpolicy` findings come from the rule described in [drift control](../gitops-drift-control.md) 2.2. Because the
release preflight fails on any unauthorized finding, it cannot pass while a pause is in place (by its rule; the preflight
was not run in the drill). After the out-of-band change the child itself reported `OutOfSync` (read with
`kubectl -n argocd get application beluga-platform -o jsonpath='sync={.status.sync.status}'`; Team Lead command record, not
in the tee'd log).

## Abort

To abandon a break-glass, restore sync at once (steps 5 to 8). `selfHeal` then reverts uncommitted live changes to the
**manifest-declared fields of Argo-tracked resources** within a reconciliation: an emergency fix of that kind that is
not merged and pushed is lost. If the fix must survive, merge it first or accept that the incident returns.

`selfHeal` does **not** undo everything. These survive the restore and must be undone by hand:

- objects created by hand that no Application tracks (for example an extra Service, RoleBinding or ConfigMap);
- changes to operator-managed or bootstrap-installed workloads and objects (outside GitOps, see
  [drift control](../gitops-drift-control.md) G8);
- fields of tracked resources that Argo does not own or compare (fields owned by another field manager, fields under
  `ignoreDifferences`).

Then confirm with `make drift-live` (after `git fetch origin`). It reports untracked objects only for Service,
NetworkPolicy, Role and RoleBinding in namespaces that hold Argo-tracked resources; any other leftover (ConfigMap or
Secret content, other kinds, cluster-scoped objects, other namespaces) has to be checked by hand against the record's
"What".

## Pitfalls

- **Only the child paused:** `beluga-root` re-applies the committed child Application and turns its auto-sync back on.
  Always pause the parent first and restore it last. The same root `selfHeal` reverted child drift in the
  2026-11-04 profile migration ([mistakes-log](../mistakes-log.md#L42)).
- **Committed but not pushed (or not merged):** ArgoCD follows the remote, so a local commit is reverted like any live
  edit, with no error ([mistakes-log](../mistakes-log.md#L85)). Check `git ls-remote origin main` before restoring.
- **ConfigMap-only changes** do not restart pods; run `kubectl rollout restart` on the readers (`AGENTS.md`).
- **Field managers survive:** `kubectl-patch` and other `kubectl-*` managers stay in `managedFields` after `selfHeal`
  on fields Argo does not own; release them (step 7).
- **Wrong cluster:** a patch through the shared `~/.kube/config` can pause another cluster's ArgoCD. Use the isolated
  `KUBECONFIG` for every command.

## Dry-run evidence (2026-12-20)

**Grade: live cluster** (Vagrant lab, main `765442d9`, run by the Team Lead; the transcript is kept outside the
repository and summarised here). It is not a gateway/authentication check and it is not a real emergency change.
Two sources: the tee'd log (timestamps, the `drift-live` output, the counters and manager lists) and the Team Lead's
record of the commands executed, some of which were not tee'd into the log; rows say which applies. The revision
`765442d9` is from the command record too.

| Time (UTC) | Step | Observed |
|---|---|---|
| 04:16:33 | baseline | ConfigMap `iam/opa-config` sha `54b51047a8df` |
| 04:16:33 | pause `beluga-root`, then `beluga-platform` (step 1) | both `patched`; `spec.syncPolicy.automated` empty on both |
| 04:16:33 | `drift-live` while paused | `RESULT: FAIL`: two `syncpolicy`, one `sync` (beluga-root OutOfSync), two `resource` (the Application objects OutOfSync in beluga-root) |
| 04:16:34 | out-of-band change | log: `changed`. Team Lead command record, not in the tee'd log: `kubectl -n iam patch cm opa-config --type merge` adding the comment line `# break-glass drill #39` to `config.yaml`, output `configmap/opa-config patched`. Reasoned, not measured: semantically identical and no restart needed, because OPA reads its config only at start |
| 04:16:34 to 04:20:44 | wait 240 s (more than the 120 s reconcile plus 60 s jitter) | log: `still-changed-count=1`, `sync=OutOfSync`; that the status line was read from `beluga-platform` is from the Team Lead command record (`kubectl -n argocd get application beluga-platform -o jsonpath='sync={.status.sync.status}'`), not in the tee'd log. The pause held |
| 04:20:44 / 04:20:45 | restore `beluga-platform`, then `beluga-root` (step 5) | both `patched` |
| 04:21:05 | revert check (step 6) | log: `drill-marker-count=0`, sha `54b51047a8df` again; `beluga-root`, `beluga-platform`, `beluga-data` `Synced`/`Healthy`, `map[prune:true selfHeal:true]` |
| 04:21:24 | field-manager cleanup (step 7) | `kubectl-patch/Update` removed at index 3 of `beluga-root` (generation 721 to 721) and index 1 of `beluga-platform` (828 to 828); `opa-config` had only `argocd-controller/Apply` |
| 04:22:00 | `drift-live` after restore (step 8); default revision `origin/main`, no `--expect-revision` (Team Lead command record, not in the tee'd log) | `RESULT: PASS`; untracked check 213 objects in 11 namespaces, expected 24, tolerated 38, unauthorized 0 |

**Not exercised:** step 4 (committing and merging the same change; no real change was made), a pause of `beluga-data`,
the `argocd app set` form, clearing an in-flight `/operation`, `make release-preflight` while paused or afterwards, and a
change that needed a `rollout restart`.

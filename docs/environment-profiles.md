# Environment Profiles (development / test / production-style)

English | [한국어](environment-profiles-ko.md)

Design baseline for [Issue #24](https://github.com/dasomel/beluga/issues/24).
Environment-specific security and promotion policies remain proposals. RAM profile GitOps
selection (32/48/64 GB) is implemented by Issue #333. Historical line references below
refer to the document's original baseline.

Owner decision already taken (issue #24): the **production-style profile uses the current
TLS/authentication-enabled configuration as its baseline** (everything that is already gated behind a
TLS/auth switch is ON; nothing is relaxed to make it fit smaller hosts).

---

## 1. What exists today

Only one profile axis exists: **host RAM** (32/48/64 GB). It is not an environment profile.

| Fact | Evidence |
|---|---|
| RAM profiles 32/48/64 GB; 48GB+ turns on OpenMetadata and the Trino worker | [`README.md:65`](../README.md#L65), [`README.md:76-80`](../README.md#L76-L80) |
| `BELUGA_PROFILE` selects VM sizing; an explicit non-empty value that reaches `apply_ram_profile` must be 32/48/64, otherwise it errors and fails (empty = unset = host auto-detect) (fixed in this PR). `configs/cluster.env` is sourced first (`env.sh:15`) and sets `BELUGA_PROFILE=32` (`cluster.env:52`), so an exported `BELUGA_PROFILE` is overridden by it (observed, unchanged); the check therefore guards the `cluster.env` value (and any edit of it) | [`scripts/common/env.sh:32-59`](../scripts/common/env.sh#L32-L59) (check `:36-39`, `32)` case `:53`) |
| Without `BELUGA_PROFILE`, host RAM is detected and a profile chosen | [`scripts/common/env.sh:60-83`](../scripts/common/env.sh#L60-L83) |
| `ENABLE_OPENMETADATA` / `TRINO_WORKER_ENABLED` are derived from `BELUGA_PROFILE >= 48` unless already set | [`scripts/common/env.sh:85-95`](../scripts/common/env.sh#L85-L95) |
| The checked-in default is `BELUGA_PROFILE=32`, provider `vmware_desktop`, subnet `192.168.77.x` | [`configs/cluster.env:7`](../configs/cluster.env#L7), [`:10-15`](../configs/cluster.env#L10-L15), [`:52`](../configs/cluster.env#L52) |
| Bootstrap and the full Application share the same values file | [`profile-full.yaml`](../gitops/values/profile-full.yaml), [`bootstrap`](../scripts/gitops/01-argocd-bootstrap.sh) |
| 32 GB uses the default root; 48/64 GB uses the full overlay | [`base`](../gitops/apps/Kustomization), [`full`](../gitops/profiles/full/Kustomization) |
| Both combinations are rendered in CI | [`.github/workflows/sast.yml:80-92`](../.github/workflows/sast.yml#L80-L92), [`scripts/ci/check-networkpolicy-coverage.py:530-533`](../scripts/ci/check-networkpolicy-coverage.py#L530-L533), [`docs/development.md:124-131`](development.md#L124-L131) |
| Authoritative configuration sources and the two-tier drift model | [`docs/configuration-sources.md:13-20`](configuration-sources.md#L13-L20), [`:63-97`](configuration-sources.md#L63-L97) |

Issue #333 resolves the RAM flag bootstrap/GitOps divergence; see migration below.

---

### RAM profile GitOps management and existing-cluster migration (#333)

32 GB (both flags false) keeps the default `gitops/apps` root and chart defaults.
48/64 GB (both flags true) selects `gitops/profiles/full`. The overlay preserves its own
root source.path and appends `profile-full.yaml` after `sso.yaml` for beluga-data.
OpenMetadata and the Trino worker are now managed for updates and pruning by ArgoCD.
Bootstrap reads the same values file; mixed flags fail before cluster access.
An explicit `BELUGA_APP_OF_APPS` wins. Kakao runs profile 64 and its own `beluga-data`
Application includes `profile-full.yaml`; the full Kustomize overlay serves the Vagrant/default root.

For an existing 48/64 GB cluster, after this change reaches the tracked branch, use the
correct isolated kubeconfig to point the self-managed root at the full overlay:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"source":{"path":"gitops/profiles/full"}}}'
```

Do not use `kubectl apply -k gitops/profiles/full` on a live cluster: it submits the
children before the self-managed root, so root `selfHeal` can revert child changes and
the root path before the full profile takes effect. To revert, patch the same field back
to `gitops/apps`.

Then confirm root `spec.source.path=gitops/profiles/full`, beluga-data's two values files,
the ArgoCD synced revision/status, and actual ownership of OpenMetadata/Trino worker resources.
This is an operator migration procedure; no live migration was performed in static validation.

### Control-plane node headroom (D-NODE-RES-1, D-FLINK-NODE-1, 2026-12-01)

The reference topology runs workloads on the k3s control-plane node (`master-1`, 5.26 GiB). Two
System OOMs there (2026-11-30, 2026-12-01; see [mistakes-log](mistakes-log.md)) killed MetalLB's
speaker/frr, Alertmanager and JVMs. Measured read-only on 2026-12-01:

| Item | Value |
|---|---|
| `k3s-server` process (API server, controllers, datastore, kubelet) | 1.6 GiB RSS, not counted by the scheduler |
| Kubelet `kubeReserved` / `systemReserved` | none, so allocatable = capacity (5383 MiB) |
| Kubelet `evictionHard` | `imagefs.available<5%,nodefs.available<5%` only (k3s default), so no memory eviction: the kernel OOM killer acts instead |
| Pods on master-1 (requests / real use) | 1546 MiB / about 1.4 GiB; node real use 3.3–4.0 GiB (61–75%) |
| Workers (allocatable 11407 MiB each) | requests 58–63%, real use 50–71% |

The scheduler therefore saw master-1 as the emptiest node (28% requested) while it was the
fullest, and placed new pods there.

**D-NODE-RES-1 — kubelet reservation and memory eviction.** `scripts/cluster/k3s-kubelet-reserve.sh`
writes `/etc/rancher/k3s/config.yaml.d/50-beluga-kubelet-reserve.yaml` (`kubelet-arg+`, so it
appends), sized by the node's own memory so every RAM profile gets a value that fits:

| Node | kube-reserved | system-reserved | Allocatable left (example) |
|---|---|---|---|
| master ≥ 5 GiB MemTotal (profile 32 6 GiB VM, profile 64, Kakao 8 GiB) | 1536Mi | 512Mi | 3035 MiB of 5383 (master-1) |
| master < 5 GiB in-guest MemTotal (profile 48; a 5 GiB VM has MemTotal 4377 MiB) | 768Mi | 256Mi | about 2576 MiB of 3900 (4 GiB VM); 3053 MiB of 4377 (5 GiB VM, measured 2026-12-15) |
| worker ≥ 10 GiB | 512Mi | 512Mi | 10083 MiB of 11407 |
| worker < 10 GiB (profile 32/48) | 512Mi | 256Mi | about 6832 MiB of 7900 |

Every node also gets `eviction-hard=memory.available<300Mi,nodefs.available<5%,imagefs.available<5%`.
The helper refuses a reservation that would leave less than half the node for pods.
`configs/cluster.env` may override the values (commented there). `scripts/cluster/02-k8s-init.sh`
writes the drop-in before installing k3s, so new clusters get it. On master-1 the current requests
(1546 MiB) fit the new allocatable on every profile, and a Flink TaskManager (2 GiB request) no
longer fits there by accounting.

**D-FLINK-NODE-1 — Flink off the control-plane node.** The FlinkDeployment's shared pod template
(JobManager 1 GiB, TaskManagers 2 GiB each) carries the same required control-plane
anti-affinity as D-GOV-NODE-1 and D-CDC-NODE-1, switched by `flink.avoidControlPlane` (default
`true`; single-node clusters must set `false`).

**What may run on master-1:** the k3s server itself, the Cilium and MetalLB DaemonSets (needed on
every node), the Kafka broker `beluga-kafka-mixed-1` (pinned by its local-path PV), the Strimzi
cluster operator (Burstable; 384 MiB memory request = limit, installed by bootstrap from the upstream manifest), and small
pods such as Alertmanager and the clickstream generator. Kept off: OpenMetadata/OpenSearch and the
migration hook (D-GOV-NODE-1), Debezium Connect (D-CDC-NODE-1), Flink (D-FLINK-NODE-1).

**Not done, by decision:** moving the Kafka broker off master-1. Its topics have replication
factor 1 and its data sits on a local-path PV on master-1, so moving it means copying the PV or
recreating the broker with data loss, plus downtime for its partitions. With the reservation the
broker's 1 GiB request (678 MiB used) is accounted for; revisit with Kafka RF > 1 (#5).
A NoSchedule taint on the control-plane node was rejected: the pinned broker would not reschedule
on its next restart without a toleration, and the DaemonSets would all need tolerations.

**Live procedure for an existing cluster (lead, after merge; restarts k3s, not pods).**
`scripts/cluster/apply-kubelet-reserve.sh` does it node by node, workers first:

```bash
cd <repository root>   # Vagrant: the directory with the Vagrantfile
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-kubelet-reserve.sh          # plan only
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-kubelet-reserve.sh --apply  # change nodes
```

- It refuses without an explicit `KUBECONFIG` and prints the context first.
- **Fit check:** for each node it computes the allocatable memory the reservation leaves (with the
  same helper and the same `configs/cluster.env` overrides the bootstrap uses) and the memory
  requests of the node's running pods. If any node does not fit, it stops before changing anything.
- On `--apply` it writes the drop-in on the node (`NODE_EXEC`, default `vagrant ssh`; `REMOTE_ROOT`,
  default `/vagrant`, `/opt/beluga` on Kakao) and restarts `k3s-agent` or `k3s`. It then polls until
  the node's allocatable equals the expected value and the kubelet's `configz` shows the memory
  eviction threshold. A plain Ready wait is not enough: the node stays Ready through a k3s restart.
- k3s units use `KillMode=process`, so the restart leaves containers running; while master-1
  restarts, the API is unavailable for about 30–60 s.

Check afterwards: no pod restarts caused by the change (compare restart counts) and no `SystemOOM`
events. Rollback per node: `sudo rm /etc/rancher/k3s/config.yaml.d/50-beluga-kubelet-reserve.yaml`,
then restart `k3s-agent` (workers) or `k3s` (master).

## 2. Profile matrix

Columns: **Development** = today's local defaults (verified). **Test** and **Production-style** =
**Proposed**; the "today" text in those columns states what the repository currently does for that
dimension so the gap is explicit. No cell below invents a number.

| Dimension | Development (today, verified) | Test (Proposed) | Production-style (Proposed; baseline = current TLS/auth-enabled config) |
|---|---|---|---|
| **TLS: edge** | APISIX HTTPS on 443 with a cert-manager `Certificate` (`duration: 2160h`, `renewBefore: 720h`) from a self-signed internal CA ([`apisix-gateway.yaml:29`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L29), [`:247-260`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L260), [`cert-manager-issuer.yaml:12-18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L12-L18), `isCA` at [`:28`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L28)) | Same as development | Same, but the issuer must not be the self-signed internal CA. **Owner decision**: external/enterprise CA. Not defined today |
| **TLS: in-cluster** | Mixed. Trino coordinator HTTPS enabled ([`06-trino.yaml:53-56`](../gitops/charts/beluga-data/templates/06-trino.yaml#L53-L56)) but the HTTP listener is kept ([`06-trino.yaml:41`](../gitops/charts/beluga-data/templates/06-trino.yaml#L41), comment `:51-52`); Keycloak `--http-enabled=true` behind the proxy ([`keycloak.yaml:332`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L332)); Lakekeeper base URI is `http://` ([`04-lakekeeper.yaml:109-110`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L109-L110)); Postgres LDAP auth is plaintext, documented as accepted ([`02-cnpg.yaml:43`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L43), `:46-47`); OpenLDAP serves 389 and 636 together, plaintext cannot be disabled ([`openldap.yaml:22-23`](../gitops/charts/beluga-platform/templates/openldap.yaml#L22-L23)) | Not defined today | Not defined today as a requirement. The default render has no plaintext Kafka listener: internal clients use the SCRAM-SHA-512 TLS listener 9095 (`strimzi.scramTlsListener.enabled`, default on); plain 9092 renders only in the explicit insecure dev profile (`scramTlsListener.enabled=false`), and the CI gate ([`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py)) fails if the default render has it or a rendered client still targets it. The opt-in external NodePort 9094 (`strimzi.externalListenerEnabled`) is still `tls: false` and anonymous, a baselined debt. By definition prod-style allows no plaintext or unauthenticated Kafka path; declaring it stays blocked until the Issue #6 follow-ups for 9094 and OAuth land (the default render itself no longer has a plaintext path) |
| **Authentication** | Trino: OAuth2 (Keycloak) + PASSWORD ([`06-trino.yaml:81`](../gitops/charts/beluga-data/templates/06-trino.yaml#L81)); Lakekeeper: OIDC + OpenFGA, default `lakekeeper.openfga.enabled: true` ([`values.yaml:53-55`](../gitops/charts/beluga-data/values.yaml#L53-L55), gate at [`04-lakekeeper.yaml:49`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L49), [`:111`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L111)); Kafka: SCRAM-SHA-512 over TLS on the internal listener by default (`scramTlsListener.enabled: true`); the OAuth listener is opt-in (`oauthListener: false`) and not verified end to end; Airflow runs `airflow standalone` with a local admin ([`07-airflow.yaml:161`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L161), [`docs/privileged-access-inventory.md:26`](privileged-access-inventory.md#L26)) | Not defined today | **Requires** every TLS/auth switch ON: `lakekeeper.openfga.enabled=true`, Keycloak-backed auth, and Kafka `oauthListener=true` (with `aclAuthorizer`, no external listener). The default render does **not** meet the OAuth part (`oauthListener` defaults to `false`) - that is a gap against the profile definition, not part of it. In-cluster clients already use the SCRAM TLS listener 9095, so enabling OAuth no longer breaks them (see `strimzi` in [`values.yaml`](../gitops/charts/beluga-data/values.yaml)). **Owner decision**: whether prod-style requires OAuth on top of SCRAM |
| **HA / replicas** | Singletons: Postgres `instances: 1` ([`02-cnpg.yaml:7`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L7)), Keycloak `replicas: 1` ([`keycloak.yaml:285`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L285)), Lakekeeper ([`04-lakekeeper.yaml:69`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L69)), Trino coordinator ([`06-trino.yaml:235`](../gitops/charts/beluga-data/templates/06-trino.yaml#L235)), Trino worker 1 ([`06-trino.yaml:436`](../gitops/charts/beluga-data/templates/06-trino.yaml#L436)), SeaweedFS ([`01-seaweedfs.yaml:49`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L49)), APISIX ([`apisix-gateway.yaml:109`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L109)), OpenLDAP ([`openldap.yaml:112`](../gitops/charts/beluga-platform/templates/openldap.yaml#L112)), OpenFGA ([`openfga.yaml:9`](../gitops/charts/beluga-platform/templates/openfga.yaml#L9)). Kafka `replicas: 3` ([`values.yaml:25`](../gitops/charts/beluga-data/values.yaml#L25)) but replication factor / min.isr = 1 ([`03-strimzi-kafka.yaml:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104)) | Not defined today | Not defined today. **Owner decision**: HA targets per component (no number can be derived from the repository) |
| **Resource limits** | Declared per workload (17 template files contain `limits:`; 65 `limits:`/`memory:` lines across templates), per-profile VM capacity checked by `make validate` ([`docs/development.md:124-147`](development.md#L124-L147)); Kafka CR pods declare none (same section) | Same declared-state check | Same check; the report explicitly offers no production sizing ([`docs/development.md:147`](development.md#L147)). **Owner decision**: production sizing targets |
| **External exposure** | APISIX `LoadBalancer` on a MetalLB IP ([`apisix-gateway.yaml:230-232`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L230-L232), [`values.yaml:11-12`](../gitops/charts/beluga-platform/values.yaml#L11-L12)); Kafka external NodePort listener **off** by default but, if enabled, `tls: false` and anonymous ([`values.yaml:27-31`](../gitops/charts/beluga-data/values.yaml#L27-L31), [`03-strimzi-kafka.yaml:73-79`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L73-L79)); Vagrant forwards guest 30094 to the host unconditionally ([`Vagrantfile:80`](../Vagrantfile#L80)); Grafana `NodePort 30000` when `prometheusGrafana.enabled` (default true) ([`platform-services.yaml:8-19`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L19), [`values.yaml:18-19`](../gitops/charts/beluga-platform/values.yaml#L18-L19)). Six namespaces (iam, database, orchestration, streaming, analytics, platform-system) are baselined without default-deny ([`networkpolicy-baseline.yaml:22-48`](../scripts/ci/networkpolicy-baseline.yaml#L22-L48)) | Not defined today | Not defined today. Requirement (Proposed): no NodePort, no Kafka external listener, no unauthenticated listener |
| **Observability** | Prometheus/Grafana via a values flag ([`platform-services.yaml:8`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8), version `67.4.0` at [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22)); APISIX access log to stdout ([`docs/privileged-access-inventory.md:45`](privileged-access-inventory.md#L45)); no k8s/PostgreSQL/LDAP audit logging ([`docs/privileged-access-inventory.md:39-46`](privileged-access-inventory.md#L39-L46)) | Not defined today | Not defined today. Audit logging is Issue #44 scope (criteria 2-5 pending, [`docs/privileged-access-inventory.md:55-58`](privileged-access-inventory.md#L55-L58)) |
| **Data handling** | Synthetic data: shop seed ([`02b-shop-seed.yaml:1-2`](../gitops/charts/beluga-data/templates/02b-shop-seed.yaml#L1-L2)) and clickstream generator ([`13-clickstream-gen.yaml:1`](../gitops/charts/beluga-data/templates/13-clickstream-gen.yaml#L1)); Postgres backup with `retentionPolicy: 30d`, schedule `0 0 2 * * *` ([`02-cnpg.yaml:71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L71), [`:81`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L81)); object-lock/WORM unverified ([`docs/configuration-sources.md:47`](configuration-sources.md#L47)); credentials generated by bootstrap with `openssl rand`, rotation not established ([`docs/privileged-access-inventory.md:37`](privileged-access-inventory.md#L37)) | Not defined today (Proposed: synthetic data only) | Not defined today. Requirement (Proposed): no seed/generator workloads; backup restore tested. **Owner decision**: retention and data classification |

---

## 3. Development-only settings (derived from the repository)

A setting is listed when the repository itself marks it as local/lightweight or as accepted debt, or
when it is structurally tied to the local Vagrant/MetalLB lab. These must not be selectable in the
production-style profile.

| # | Setting | Why development-only | Evidence |
|---|---|---|---|
| 1 | `VAGRANT_PROVIDER`, `SUBNET_PREFIX`, node IPs, `METALLB_IP_RANGE`, `APISIX_LB_IP` | Local VM lab network | [`configs/cluster.env:7-18`](../configs/cluster.env#L7-L18) |
| 2 | `BASE_DOMAIN=local.beluga.internal` + self-signed internal CA | Non-routable domain, internal CA | [`configs/cluster.env:37`](../configs/cluster.env#L37), [`cert-manager-issuer.yaml:1-4`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L1-L4) |
| 3 | `BELUGA_PROFILE` (RAM sizing) and the implicit OpenMetadata/Trino-worker toggles | RAM fit, not an environment | [`scripts/common/env.sh:32-95`](../scripts/common/env.sh#L32-L95) |
| 4 | `strimzi.scramTlsListener.enabled: false` (plain 9092, explicit insecure dev profile) | Not a default: plain 9092 renders only here; every shipped profile uses the TLS listener 9095 (clients are migrated) | `strimzi.scramTlsListener` in [`values.yaml`](../gitops/charts/beluga-data/values.yaml) |
| 5 | `strimzi.externalListenerEnabled: true` (NodePort, no TLS, anonymous) | Host access from the lab; security debt | [`values.yaml:27-31`](../gitops/charts/beluga-data/values.yaml#L27-L31), [`Vagrantfile:80`](../Vagrantfile#L80) |
| 6 | Kafka replication factor / min.isr = 1 | Single-copy topics | [`03-strimzi-kafka.yaml:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104) |
| 7 | (not a profile choice) `strimzi.opaAuthorizer: true` | Invalid in every profile, including development: needs a custom image with the plugin JAR that does not exist, the broker fails to start (see P4). Listed only because the chart exposes the switch | [`03-strimzi-kafka.yaml:44-46`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L44-L46), [`values.yaml:36-37`](../gitops/charts/beluga-data/values.yaml#L36-L37) |
| 8 | `lakekeeper.openfga.enabled: false` | Disables the authorization backend (a weakening, not a default) | [`04-lakekeeper.yaml:49`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L49), exercised on/off by [`tests/15-lakekeeper-authz-render.sh:7-8`](../tests/15-lakekeeper-authz-render.sh#L7-L8) |
| 9 | Trino plain HTTP listener kept alongside HTTPS | Kept "until authentication switch" | [`06-trino.yaml:41`](../gitops/charts/beluga-data/templates/06-trino.yaml#L41), `:51-52` |
| 10 | Postgres LDAP simple-bind over plaintext, `0.0.0.0/0` | Documented as accepted in-cluster plaintext | [`02-cnpg.yaml:38`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L38), [`:46-47`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46-L47) |
| 11 | Airflow `standalone` local admin | Single-process local mode | [`07-airflow.yaml:161`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L161) |
| 12 | ~~`prometheusGrafana` NodePort 30000~~ (removed by issue #366; Grafana is ClusterIP behind APISIX) | Direct node access | [`platform-services.yaml:12-19`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L12-L19) |
| 13 | Shop seed and clickstream generator workloads; `flink.sqlJobsEnabled` pipelines on synthetic topics | Synthetic data sources | [`02b-shop-seed.yaml:1-2`](../gitops/charts/beluga-data/templates/02b-shop-seed.yaml#L1-L2), [`13-clickstream-gen.yaml:1`](../gitops/charts/beluga-data/templates/13-clickstream-gen.yaml#L1), [`14-flink-jobs.yaml:2`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L2) |
| 14 | `instances: 1` / `replicas: 1` singletons | No HA | see matrix, HA row |

Not development-only but relevant: `oauthListener: true` is REQUIRED by production-style (section 2, authentication row) and is a security feature. The in-cluster clients already use the SCRAM TLS listener 9095, so it no longer conflicts with
them; it is not a dev setting, and OAuth end to end is still unverified (Issue #6).

---

## 4. Invalid combinations that must fail preflight (requirements, design only)

No script is added here. **Proposed home:** one checker `scripts/ci/check-environment-profile.py`
(same shape as the existing ratchets, e.g. [`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py)),
run from `make validate` ([`Makefile:50`](../Makefile#L50), next to the existing render-based gates) and
registered in the CI stage-parity check ([`scripts/ci/check-ci-stage-parity.py`](../scripts/ci/check-ci-stage-parity.py)).
A second entry point runs the same function at the top of `scripts/up.sh` before VMs are created
(today `up.sh` has no validation step; env derivation is `scripts/common/env.sh`). The checker takes
the profile name and the effective values (helm `--set` + env), renders both charts like
[`scripts/generate_sizing_report.py`](../scripts/generate_sizing_report.py) does, and fails closed.

| ID | Invalid combination | Applies to | Where the check reads it |
|---|---|---|---|
| P1 | production-style with any rendered Kafka listener that has `tls: false` or no authentication (today: `external` when enabled, and `plain` in the dev profile) | prod-style | rendered `Kafka` CR; the same data the existing baseline freezes ([`check-kafka-listener-security.py:15-25`](../scripts/ci/check-kafka-listener-security.py#L15-L25)). P1 is part of the prod-style definition: a render that fails P1 is not a valid prod-style render, and declaring prod-style stays blocked until Issue #6 closes. Today's default render satisfies it; the opt-in `external` listener does not. Only the sequencing is open (**Owner decision**: when the checker starts failing the build, and the order in which Kafka consumers migrate) |
| P2 | `strimzi.externalListenerEnabled=true` | test, prod-style | values; rendered listener `type: nodeport` |
| P3 | `lakekeeper.openfga.enabled=false` | test, prod-style | values; absence of `LAKEKEEPER__AUTHZ_BACKEND=openfga` in rendered Lakekeeper env ([`04-lakekeeper.yaml:111-113`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L111-L113)) |
| P4 | `strimzi.opaAuthorizer=true` without a custom image | all | values; rendered Kafka image |
| P5 | `strimzi.oauthListener=true` while any consumer still targets `beluga-kafka-kafka-bootstrap:9092` | all | rendered Deployments/Jobs env scan (Debezium, clickstream-gen) vs rendered listeners (`strimzi.oauthListener` in [`values.yaml`](../gitops/charts/beluga-data/values.yaml)) |
| P6 | `certManager.enabled=false` while the gateway `Certificate` is still rendered | all | the issuer file is gated ([`cert-manager-issuer.yaml:5`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L5)) but `apisix-gateway.yaml` has no gate around its `Certificate` ([`:247-260`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L260)); rendered `Certificate` -> `ClusterIssuer` reference check |
| P7 | `BELUGA_PROFILE` not in {32,48,64} | all | env; **fixed**: `apply_ram_profile` now rejects the value that reaches it (exit 1, allowed values named; an exported value is first overridden by `cluster.env`, see section 1), guarded by `tests/18-profile-validation.sh`. Previously 128 took the 32GB sizing branch yet satisfied `-ge 48` (OpenMetadata on) |
| P8 | prod-style with `BASE_DOMAIN=local.beluga.internal`, the self-signed internal CA, or MetalLB/Vagrant provider vars | prod-style | env + rendered `ClusterIssuer` `selfSigned` ([`cert-manager-issuer.yaml:18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L18)) |
| P9 | prod-style with `prometheusGrafana` NodePort Service, or any `type: NodePort` | prod-style | rendered Services |
| P10 | Bootstrap vs ArgoCD values divergence | test, prod-style | RAM flags fixed by Issue #333: `tests/26-profile-gitops-static.sh` checks base/full equivalence and mixed flag rejection. Environment policy remains proposed |
| P11 | a profile name that is not one of `development`, `test`, `production-style` | all | the checker's own argument |

Rendered-manifest policy checks required by the issue (profile-specific): P1, P2, P3, P6, P8, P9 are
render-time assertions on `helm template` output, evaluated per profile; P7 and P10 are input checks.

---

## 5. Effective-configuration provenance

Existing mechanism to reuse: the release evidence bundle. Today it contains `manifest.json`
(`schema`, `version`, `commit`, SBOM and inventory file names), the CycloneDX SBOM, the license and
declared-state platform asset inventories, NOTICE and LICENSE, plus `SHA256SUMS`, and verification is
offline and fail-closed ([`scripts/release/evidence_bundle.py:1-15`](../scripts/release/evidence_bundle.py#L1-L15),
[`:35`](../scripts/release/evidence_bundle.py#L35), [`:87-89`](../scripts/release/evidence_bundle.py#L87-L89)).
The release gate runs it ([`.github/workflows/release.yml:1-8`](../.github/workflows/release.yml#L1-L8), `make release-evidence` at [`Makefile:133-141`](../Makefile#L133-L141)).

**Not recorded today:** the profile, `BELUGA_PROFILE`, the two feature flags, helm `--set` values,
`configs/cluster.env`, or a hash of the rendered manifests. The asset inventory is "declared state"
rendered by helm for a fixed set of combinations (`default`, `48GB+`, `oauth`, `acl`, `external`, `all-enabled`,
[`generate_platform_asset_inventory.py:30-40`](../scripts/generate_platform_asset_inventory.py#L30-L40)) with each asset tagged by profile
membership. It therefore covers the 48GB+ bootstrap combination, but it does not record **which** combination a
release or cluster actually used, nor combinations outside that list (e.g. `lakekeeper.openfga.enabled=false`,
`strimzi.listenerTls=true`, `strimzi.opaAuthorizer`, `flink.sqlJobsEnabled=false`), nor env-derived inputs.

**Proposed** (a release must record, as additional bundle files covered by `SHA256SUMS`):

1. profile name and the full effective values file (a version-controlled file, see section 6), plus
   the list of any `--set` overrides (should be empty);
2. `configs/cluster.env` content hash and `scripts/common/env.sh` hash (they determine sizing and flags);
3. SHA-256 of each rendered chart (`helm template`) and the helm version (the bundle already pins helm at CI version `v3.16.4`, [`evidence_bundle.py:75`](../scripts/release/evidence_bundle.py#L75));
4. chart `version`/`appVersion` and image digests (the rendered image set is already inventoried);
5. the result of the profile preflight (section 4) as pass/fail with the checker version.

Reproducibility test (**Proposed**): today `evidence_bundle.py verify` does not re-render. It checks checksums, manifest/SBOM identity and
that shipped files match the checkout, and explicitly does not regenerate the asset inventory
([`evidence_bundle.py:5-12`](../scripts/release/evidence_bundle.py#L5-L12)). The proposed check is therefore new work: a separate step
that re-renders both charts from the release commit with the recorded profile values file (needs helm at the pinned version) and compares
the result to the recorded rendered-manifest hashes.

---

## 6. Promotion development -> test -> production-style

**Proposed extension** (design only): extend the existing RAM profile mechanism with one
version-controlled values file per environment, e.g. `gitops/profiles/{development,test,production-style}.yaml`,
referenced by both ArgoCD (`helm.valueFiles`) and bootstrap (`helm template -f`).
The RAM flag divergence is already resolved by #333; environment-specific policy remains proposed.

| Step | What changes | How each step is testable (existing + proposed) |
|---|---|---|
| dev -> test | Switch values file; security features that are ON in development must stay ON; HA/sizing may stay small | Existing: `make validate` ([`Makefile:50-124`](../Makefile#L50-L124)) incl. NetworkPolicy ratchet, K8s security baseline, TLS certificate inventory, image immutability; CI renders both RAM combos ([`sast.yml:80-92`](../.github/workflows/sast.yml#L80-L92)). Proposed: preflight P2-P4, P7, P10 for `test` |
| test -> prod-style | Replace internal CA, remove dev-only items (section 3), enable HA per owner targets, close listeners per P1/P5 | Proposed: preflight P1-P11 all pass; `make drift-live` against the cluster ([`Makefile:152`](../Makefile#L152), [`docs/configuration-sources.md:106`](configuration-sources.md#L106)) reports no unauthorized drift; evidence bundle with the new provenance files verifies offline |
| Any step | Record the promotion | Release evidence bundle (section 5); the independent-review status rule in `AGENTS.md` still applies |

---

## 7. Gaps and owner decisions

Gaps vs the Issue #24 acceptance criteria:

| Criterion | Status after this document |
|---|---|
| Supported profiles are documented | Documented (design); no mechanism enforces them |
| Production-style profile has explicit secure defaults | Not met: values/profile file does not exist; the default Kafka render no longer has a plaintext listener, but the opt-in external 9094 listener and Postgres LDAP plaintext remain |
| Invalid profile combinations fail preflight | Not met: requirements listed (section 4), no script |
| Effective configuration reproducible from version-controlled inputs | RAM feature flags fixed (#333); complete environment profiles and provenance remain proposed |
| Promotion documented and testable | Documented (section 6); the proposed tests do not exist yet |

Owner decisions needed: (1) sequencing and timing only: when P1 is enforced and the consumer migration order for Issue #6 (the definition is fixed: prod-style cannot be declared while Kafka `plain`/`external` exist); (2) production CA and domain
(P8); (3) HA, resource and retention targets (no repository value exists); (4) environment-specific
profile file layout extending the RAM GitOps model (section 6); (5) whether `test` must mirror
prod-style security fully (recommended: yes, differing only in size/HA).

The synthetic sources also include [shop-gen](shop-traffic-generator.md): the chart default `shopGenerator.enabled` is false, and the Vagrant/Colima lab Application opts in (D-SHOP-15; full bootstrap provisions its Secret, see the linked runbook for older lab clusters). Kakao remains disabled.

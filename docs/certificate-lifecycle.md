# Certificate Lifecycle, Renewal and Expiry Controls (Proposal)

English | [한국어](certificate-lifecycle-ko.md)

Refs issue [#47](https://github.com/dasomel/beluga/issues/47) ("Establish certificate lifecycle, renewal, and expiry controls").

> **Status: PROPOSAL. Documentation only.** No manifest, script, `VERSIONS.md` entry or policy is changed by this
> document. Every statement about the repository carries a `file:line` read at commit `9f74c2b`. Every statement about
> the live cluster comes from a read-only `kubectl` command run on 2026-10-07 (commands in [section 2.3](#23-live-state-measured-2026-10-07)), or is marked
> **not verified live**. External facts cite [Sources](#sources) (accessed 2026-10-07); where no official recommendation
> was found it says so. Numbers marked **Proposed** have no repository or upstream basis and need an owner decision.

Related: [`docs/development.md`](development.md) (certificate inventory gate), [`docs/privileged-access-inventory.md`](privileged-access-inventory.md),
[`docs/security-control-evidence-map.md`](security-control-evidence-map.md) (row C03),
[`docs/environment-profiles.md`](environment-profiles.md) (secure-profile preflight design).

## 1. Purpose and issue mapping

Issue #47 asks for a certificate lifecycle covering issuance, renewal, trust distribution, expiry monitoring and
controlled replacement. Its Background states that `VERSIONS.md` lists cert-manager as not installed. **That is stale**:
`VERSIONS.md:18` lists cert-manager 1.21.3 (1.21.1 before #757), `scripts/gitops/01-argocd-bootstrap.sh:295-300` installs it, and three cert-manager pods
were running on the live cluster (2.3). The remaining gaps are therefore operational (live evidence, alerting, CA rotation, non-cert-manager
certificates), not "cert-manager is absent".

## 2. Current state (verified)

### 2.1 What the repository defines

| Area | Fact | Source |
|---|---|---|
| Installer | cert-manager v1.21.3 applied from a SHA-256-verified release manifest | [`01-argocd-bootstrap.sh:295-300`](../scripts/gitops/01-argocd-bootstrap.sh#L295-L300), [`VERSIONS.md:18`](../VERSIONS.md#L18) |
| Issuer model | Self-signed bootstrap `ClusterIssuer` -> CA `Certificate` `beluga-internal-ca` (isCA, RSA 2048, duration 8760h, renewBefore 2920h, `rotationPolicy: Never`, see 3.2) -> CA `ClusterIssuer` `beluga-internal-ca-issuer`. The file states that no external ACME issuer is needed | [`cert-manager-issuer.yaml:1-4`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L1-L4), [`:11-18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L11-L18), [`:21-38`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L21-L38), [`:44-51`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L44-L51) |
| Leaf certificates | Gateway wildcard, Trino coordinator (with PKCS12 keystore), OpenLDAP, and the Kafka OAuth trust certificate: all `duration: 2160h`, `renewBefore: 720h`, issuer `beluga-internal-ca-issuer` | [`apisix-gateway.yaml:247-265`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L265), [`06-trino.yaml:124-150`](../gitops/charts/beluga-data/templates/06-trino.yaml#L124-L150), [`openldap.yaml:34-52`](../gitops/charts/beluga-platform/templates/openldap.yaml#L34-L52), [`03-strimzi-kafka.yaml:380-394`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L380-L394) |
| Kafka OAuth trust certificate | Rendered only when `strimzi.oauthListener` is true | [`03-strimzi-kafka.yaml:373`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L373) (closing `end` at `:395`) |
| Kafka listener TLS | Internal `plain` listener has `tls: false` unless `strimzi.listenerTls` is set | [`03-strimzi-kafka.yaml:64-67`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L64-L67) |
| CA trust distribution | A Sync-hook Job copies `ca.crt` into a ConfigMap `beluga-internal-ca` in `iam`, `analytics`, `orchestration`, `lakehouse`; it overwrites `ca.crt` with the current CA only | [`internal-ca-distribution.yaml:25`](../gitops/charts/beluga-platform/templates/internal-ca-distribution.yaml#L25), [`:91-100`](../gitops/charts/beluga-platform/templates/internal-ca-distribution.yaml#L91-L100) |
| Static inventory gate | `check-certificate-inventory.py` runs in `make validate` ([`Makefile:84`](../Makefile#L84)): every TLS reference needs a cert-manager Certificate with explicit `duration`/`renewBefore`, `renewBefore < duration`, no inline TLS Secret data. Every certificate also needs an owner and a purpose, and the ones outside the charts (C4-C7) are declared by hand in [`certificate-inventory.yaml`](../policies/certificate-inventory.yaml). Completeness is enforced only for rendered Certificates, rendered CNPG `Cluster` and `Kafka` resources and a fixed list of ids ([`certificate_declarations.py`](../scripts/ci/certificate_declarations.py)); other operator certificates are not detected. It states it does **not** verify live expiry, renewal/reload, CA redistribution, alerting or invalid-certificate behavior | [`development.md:149-206`](development.md#L149-L206) |
| Fail-closed trust test | A live test rejects HTTPS without the internal CA (no `-k`) and verifies the chain with `--cacert` | [`tests/10-tls-identity-boundary.sh:1-12`](../tests/10-tls-identity-boundary.sh#L1-L12) |
| Expiry checks | Searched `scripts/`, `tests/`, `Makefile`, `.github/` for `notAfter`, `checkend`, `enddate`, `renewalTime`: no match. **No expiry preflight or release check exists in those paths** | search on this commit |
| Alerting | `prometheusGrafana.enabled: true` only renders a NodePort Service `grafana-external`; searched `gitops/` and `scripts/` for `prometheusGrafana`, `kube-prometheus`, `prometheus-community`: no manifest deploys a Prometheus/Grafana workload | [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22), [`platform-services.yaml:8-23`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L23) |

### 2.2 Certificates the repository does not issue through cert-manager

| Certificate | Issuer / controller | Repository basis |
|---|---|---|
| PostgreSQL server/replication certs | CloudNativePG operator CA (no `spec.certificates` in the manifest) | [`02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml): searched case-sensitive for `tls`, `ssl`, `cert`: no match; operator defaults apply |
| Kafka cluster/clients CA and broker certs | Strimzi-generated (no `clusterCa`/`clientsCa` in the Kafka spec; live spec empty) | [`03-strimzi-kafka.yaml`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml): searched `clusterCa`, `clientsCa`, `generateCertificateAuthority`, `validityDays`, `renewalDays`: none |
| Kubernetes API serving/client certs | k3s | installed by [`02-k8s-init.sh:32`](../scripts/cluster/02-k8s-init.sh#L32) with no certificate flags |
| Hubble, CNPG webhook | Cilium CA / CNPG webhook CA | observed live only |

### 2.3 Live state (measured 2026-10-07)

Commands: `kubectl get certificate -A -o custom-columns=...`, `kubectl get clusterissuer,issuer -A`, `kubectl get pods -n cert-manager`,
`kubectl get secret -A --field-selector type=kubernetes.io/tls`, and `openssl x509 -noout -subject -issuer -dates` on the **public** `tls.crt`/`ca.crt`
of selected Secrets (private keys not read). Server clock `date -u`: 2026-10-07T14:06Z; cluster age 3d6h.

| Certificate (live) | Issuer | duration / renewBefore | notAfter | renewalTime |
|---|---|---|---|---|
| `cert-manager/beluga-internal-ca` (CA) | `selfsigned-bootstrap` | 8760h / 2920h | 2027-10-04 | 2027-06-04 |
| `analytics/trino-coordinator-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |
| `iam/openldap-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |
| `platform-system/apisix-gateway-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |

| Non-cert-manager (observed) | notAfter | Validity observed |
|---|---|---|
| `database/postgres-main-server`, `-replication`, CNPG CA (Cluster `status.certificates.expirations`) | 2027-01-02 | 90 days |
| `cnpg-system/cnpg-webhook-cert` | 2027-01-02 | 90 days |
| Strimzi cluster CA and clients CA (`CN=cluster-ca v0`, `clients-ca v0`) | 2027-10-04 | 365 days |
| `kube-system/k3s-serving` | 2027-10-04 | 365 days |
| `kube-system/hubble-server-certs` (Cilium CA) | 2027-10-04 | 365 days |

Other live facts: ClusterIssuers `selfsigned-bootstrap` and `beluga-internal-ca-issuer` Ready ("Signing CA verified"); ConfigMap `beluga-internal-ca`
present in the four namespaces above; `cert-manager` pods Running but with restarts (controller 35, cainjector 242, webhook 2; cause **not investigated**);
`monitoring.coreos.com` CRDs: 0; no Prometheus/Grafana pods, while Service `grafana-external` exists; `beluga-kafka-oauth-ca` Secret absent (consistent with `oauthListener` off).
**No renewal has ever happened on this cluster** (certificates are 3 days old), so renewal, reload and CA re-trust are **not verified live**.

### 2.4 Upstream facts used

Every external fact below carries its source ID; URLs and access date (2026-10-07) are in Sources. Facts not read from an official page are marked not verified.

- cert-manager: default `spec.duration` 90 days; renewal by default 2/3 through the duration (i.e. a third remaining); minimum duration 1h, minimum effective
  `renewBefore` 5 min; from v1.18.0 the default `privateKey.rotationPolicy` is `Always`; manual renewal via `cmctl renew` [S1].
- k3s: client/server certificates valid 365 days, renewed at k3s start if expired or within 120 days of expiry (90 days before May 2025 releases); CA valid 10 years and
  not auto-renewed; `k3s certificate rotate`, `rotate-ca`, `check` exist [S2].
- CloudNativePG: operator-generated certificates valid 90 days, renewed 7 days before expiry without downtime; user-supplied server/client certificates must be re-issued by the user [S3].
- cert-manager metric names for certificate expiry: the metrics page read lists only Venafi metrics and points to a third-party mixin; **no official certificate-expiry alert recommendation was found** [S4].
- Strimzi CA `validityDays`/`renewalDays` defaults: **not verified** (the sections read did not contain the schema); live CA validity is 365 days (2.3).

## 3. Gaps against the acceptance criteria

| Acceptance criterion | Status | Why |
|---|---|---|
| Inventory for all production TLS endpoints | **Partial (2026-12-28)** | Owner and purpose are required, C4-C7 are declared by hand, and the inventory ships in the release evidence bundle from the next release on (D6). Owners are proposed roles. Completeness is not provable: it is enforced only for rendered Certificates, rendered CNPG `Cluster` and `Kafka` resources and a fixed list (Cilium CA and Hubble, k3s, CNPG operator CA and webhook, cert-manager and MetalLB webhooks, Barman Cloud plugin); other operator certificates are not detected, and the Kakao overlay is not among the rendered profiles. The hand-declared values are not compared with a cluster, and "production profile" is not defined yet (see environment profiles) |
| Renewal automated or repeatable, tested before expiry | **Partial** | cert-manager renews automatically by design [S1]; the CA renewal and its distribution were exercised live on 2026-12-27 (3.2) and the three leaf renewals on 2026-12-28 (3.4). OpenLDAP needs a manual restart after every renewal |
| Expiry alerts actionable | **Partial** | vmalert rules cover cert-manager certificates (3.1, D-ALERT-35) and, since 2026-12-28, the CNPG and Strimzi ones (3.5, D-ALERT-39). The release preflight checks the same certificates (3.3). k3s, Cilium and the CNPG webhook certificate (C6, C7) are not watched |
| Rotation without manual manifest editing | **Partial (CA)** | Leaf rotation needs no manifest edit. CA trust distribution is a one-shot Sync-hook Job that overwrites with a single CA, so a CA key rotation has no overlap window (analysis, not tested) |
| Invalid/expired certificates fail closed | **Partial** | Untrusted-CA rejection is tested live (`tests/10`); expired, wrong-hostname and untrusted-CA rejection is tested offline for the repository's own clients (3.3), not for third-party components |
| Secure-profile validation verifies trust-chain distribution | **Not met** | Inventory gate compares issuers/hosts statically only; no live check of ConfigMap contents or chain |

### 3.1 Certificate alerts (D-ALERT-35, 2026-12-08)

The vmalert stack of [ADR-0011](adr/0011-alerting-vmalert-alertmanager.md) already scraped the cert-manager controller
(job `cert-manager`, port 9402), but no rule used its metrics. `gitops/charts/beluga-platform/files/observability/rules/certificates.yml`
adds the three signals of 4.2 for every Certificate cert-manager manages (including the barman-cloud plugin's two, which this
repository does not define):

| Alert | Expression | `for` | Severity |
|---|---|---|---|
| `CertificateNotReady` | `certmanager_certificate_ready_status{job="cert-manager",condition="True"} != 1` | 15m | warning |
| `CertificateRenewalOverdue` | `time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 3600` | 5m | warning |
| `CertificateExpiringSoon` | `(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 604800` | 5m | critical |

- **Metric names are measured, not assumed.** Read-only queries against VictoriaMetrics on the Vagrant cluster
  (cert-manager v1.21.1, 2026-12-08): `ready_status` has one series per Certificate and `condition` (True/False/Unknown),
  labels `name`, `namespace`, `issuer_name`, `issuer_kind`; `renewal_timestamp_seconds` and `not_after_timestamp_seconds`
  have one series per Certificate (6 of 6). For a Certificate without that status (never issued) cert-manager exports the
  series with value 0 (upstream `pkg/metrics/certificates_test.go` at v1.21.1), so both timestamp rules keep only samples
  `> 0`; a never-issued Certificate is left to `CertificateNotReady`. `not_after` equals the older `expiration_timestamp_seconds` on every
  series; the rules use `not_after`. Only the controller target exports them (cainjector and webhook do not).
- **Grace 1h (implementation choice for D4).** The in-cluster CA and self-signed issuers sign at once; cert-manager retries
  a failed issuance with a delay growing exponentially from 1h to 32h by default, and ephemeral failures within 5 minutes [S5], so 1h + 5m past `renewalTime` means the first attempt
  and its first retry both failed. Alternative: a longer grace (for example 24h) for issuers that need external validation; none is used here.
- **Floor 7d (implementation choice for D4).** It sits below every `renewBefore` in use (repository leaves 720h, CA 2920h,
  barman plugin 360h), so on a working renewal path it never fires; it fires only after renewal has failed for 8 or more days,
  or for a certificate whose `renewBefore` or `duration` is under 7 days (none today; such a certificate would always fire).
  Alternative: a floor relative to each certificate's own renewal window; not needed while the overdue alert covers that window.
- **Live read-only check of the expressions (2026-12-08):** all three return no series, and with the timestamps replaced by 0 (`* 0`, the never-issued case) the two guarded expressions still return none; the nearest renewal is 49 days
  away and the nearest `notAfter` 79 days away. The live vmalert still evaluates 23 rules in 3 groups; the 26 rules in 4 groups
  appear only after merge and the ArgoCD sync of `beluga-platform`, confirmed by `tests/31` (which now also requires the three
  input series and one `ready_status` series per live Certificate).
- **Static gates:** `check-alerting-pipeline.py` (exact expression, window and severity per alert, runbook link, six negative
  fixtures) and `tests/test_alerting_pipeline_contract.py`; `vmalert -dryRun` with the pinned v1.155.0 image parses all four files.
- **Duplicate notification:** a certificate under the floor is also overdue; Alertmanager inhibits
  `CertificateRenewalOverdue` while `CertificateExpiringSoon` fires for the same `namespace` and `name`
  (`observability.alertmanager.config.inhibit_rules`, next to the D-ALERT-27 memory inhibition).
- **Not covered:** a stopped controller removes the series (`ScrapeTargetDown` on `up{job="cert-manager"}` and test 31 cover it);
  certificates outside cert-manager (C4 and C5: see 3.5; C6 and C7: not watched); Secret reload by consumers.

Response: `kubectl describe certificate <name> -n <namespace>` and its latest CertificateRequest show the failing
condition; check the issuer (`kubectl get clusterissuer beluga-internal-ca-issuer`); after the cause is fixed,
`cmctl renew <name> -n <namespace>` forces a new issuance, then confirm the consumer serves the new certificate (4.3).

### 3.2 CA certificate renewal keeps the key (#47, 2026-12-23)

`beluga-internal-ca` sets `privateKey.rotationPolicy: Never`, and `check-certificate-inventory.py` rejects any rendered
`isCA` Certificate without it.

- **Why.** Since cert-manager 1.18 the default is `Always` [S1], so a renewal would create a new CA key. Distribution copies one CA
  and runs only on an ArgoCD sync, so clients holding the old CA would reject leaves signed by the new key, and the reverse.
- **What `Never` does** (read in the v1.21.3 source): renewal reuses the key in `beluga-internal-ca-secret`; a key is generated only
  if the Secret or its key is missing or cannot be decoded. Adding the field does not by itself reissue (no trigger policy reads it).
- **Compatibility** (checked locally with OpenSSL 3.5 and LibreSSL 3.3, not on a cluster): with the same subject and key, leaves from
  the old or the renewed CA verify against either CA certificate; with a new key both directions fail. Go derives the subject key
  identifier from the public key, so it stays the same as long as the Go derivation does (it changed in Go 1.25; cert-manager
  1.21.1 and 1.21.3 both build with Go 1.26).
- **Cost.** The key is reused, so renewal is not a key rotation. Deliberate rotation, including an algorithm or size change (which
  cert-manager will not apply by itself under `Never`), is a separate planned procedure with a trust bundle (4.3).
- **Leaf certificates are unchanged** (default `Always`): consumers trust the CA, not a leaf key.

**Still required before the old CA certificate expires.** Renewal does not extend the copies clients already hold. cert-manager
renews 2920h (about 122 days) before the old `notAfter`. Inside that window, **in this order**:

1. **ConfigMaps.** Sync `beluga-platform` in ArgoCD, so the Sync hook rewrites ConfigMap `beluga-internal-ca` (in `iam`,
   `analytics`, `orchestration`, `lakehouse`, `platform-system`, `governance`). The renewal itself triggers no sync.
2. **ArgoCD.** `argocd-cm` `oidc.config` carries its own copy (`rootCA`), written only by
   [`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh). Run
   `scripts/gitops/01-argocd-bootstrap.sh --argocd-oidc-only` with the same profile and `BASE_DOMAIN` settings as the
   install; it reads `ca.crt` from `beluga-internal-ca-secret` and restarts `argocd-server`.
3. **Consumers.** Restart every Deployment that reads the CA at start: `iam/keycloak`, `platform-system/apisix`,
   `platform-system/grafana`, `platform-system/manager-domain-api`, `lakehouse/lakekeeper`,
   `orchestration/airflow-webserver`, `analytics/superset`, `analytics/trino-coordinator`, and `governance/openmetadata`
   where enabled. Restarting before step 1 loads the old CA again. Job and DAG pods read the ConfigMap on each run.
   Restart them one at a time. Grafana and OpenMetadata (`Recreate`) stop the old pod first, so they are briefly down. The
   other rollouts start the new pod before they stop the old one, so they need that much free memory. In the drill on the
   32 profile the second Trino coordinator (2Gi request) did not fit on any node and stayed `Pending` while the old one
   kept serving. In that case run `kubectl -n analytics scale deployment/trino-coordinator --replicas=0`,
   wait for the old pod to go, and scale back to 1 (ArgoCD selfHeal may do that first). Trino is down until the new
   coordinator logs `SERVER STARTED` or answers a query, and running queries fail. The coordinator has no readiness probe,
   so `kubectl rollout status` succeeds before Trino can answer.
4. **Check.** Run `tests/52-ca-trust-freshness.sh` (read-only). It compares the Secret's CA with every ConfigMap copy and
   with `argocd-cm`, and requires the container that reads the CA in each consumer pod (the init container that builds
   the truststore, otherwise the main container) to have started after the CA's `notBefore` (the same second counts as
   stale). Pod age is not used: on a clean install a pod can exist before the CA and wait for the ConfigMap. It cannot
   tell that a container started after the renewal but before step 1 loaded the old CA.

Consumers that take `ca.crt` from a leaf Secret (OpenLDAP, Kafka OAuth trust) get the new CA certificate when that leaf
is next issued, and may also need a restart. tests/52 does not check them.

After the old certificate expires, any trust store still holding only it rejects the chain, even though the key is the same.

**Alerts (2026-12-24, #47).** `CertificateExpiringSoon` and `CertificateRenewalOverdue` (3.1) fire for the CA only if its
renewal fails. Two more rules in `rules/certificates.yml` (severity warning, `for` 6h) watch what happens after a success:

| Alert | Fires when a running container started before |
|---|---|
| `CAConsumerStartedBeforeCA` | the `notBefore` of `beluga-internal-ca` (the consumers of step 3) |
| `LeafConsumerStartedBeforeCertificate` | the `notBefore` of its own leaf (`iam/openldap`; fires after **every** leaf renewal, 2160h/720h, until it is restarted) |

The list and how each consumer reads the CA are in [`ca_consumers.py`](../scripts/common/ca_consumers.py).
`check-alerting-pipeline.py` fails when a chart workload references the ConfigMap without a selector, and `tests/31`
requires samples for the selectors of default-rendered consumers and both `not_before` series (not for `openmetadata`,
which is only checked statically). Not listed: the APISIX gateway leaf (pushed at run time by `ApisixTls`), Keycloak (no
server TLS), the Trino coordinator keystore (start-up-only reading is not provable from this repository), ArgoCD (tests/52
checks its copy), CNPG and Strimzi certificates, and Kafka OAuth trust.
**Blind spots of the alerts:** an in-place container restart moves the start time but does not rebuild a truststore made
by an init container (Trino, Superset, Airflow, OpenMetadata); a pod restarted before step 1 looks fresh; they do not
read ConfigMap content; and a metric gap or vmalert restart resets the 6h timer. tests/52 covers the reading
container's start time and the content. Neither detects a sidecar that uses the CA only through an init-built
emptyDir (none today). Alerts load only after merge and ArgoCD sync.

**Live drill (2026-12-27, Vagrant, cert-manager v1.21.3, owner approved).** The CA certificate was renewed about eight
months early and steps 1-4 were followed, except that the Trino rollout needed the scale-down now described in step 3.

- **Trigger.** `cmctl` was not installed, so the `Issuing=True` condition that `cmctl renew` sets was added with
  `kubectl patch certificate beluga-internal-ca -n cert-manager --subresource=status --type=json`. Before that, the Secret
  was copied to a temporary Secret in the same namespace as the way back; it was deleted after the checks.
- **Result.** Revision 2 was issued within seconds. `notAfter` moved from 2027-12-22 to 2027-12-27 and `renewalTime` to
  2027-08-27. The public key is unchanged. The gateway, OpenLDAP and Trino leaves, not reissued, verify against both the
  old and the new CA certificate.
- **Detection.** Before step 1, `tests/52` failed with exactly the expected 15 findings: 7 stale copies (6 ConfigMaps and
  `argocd-cm`) and 8 consumers that had started earlier.
- **Duration.** About 8.5 minutes from the sync to the last consumer, 3 of them on the Trino rollout that did not fit (step 3).
- **Availability.** 536 requests to Keycloak through the gateway, alternating between the old and the new CA as the only
  trust anchor, all returned 200. Nothing else was probed continuously.
- **After.** `tests/52`, `10`, `22`, `07`, `31`, `54` and `certificate_check.py` pass.
- **Not shown.** The functional tests cannot tell which CA certificate a consumer trusts, because both verify the same
  leaves; `tests/52` covers that by content and start time. No leaf was renewed, the CA key was not rotated, no old
  certificate actually expired, and the 6h alerts did not have time to fire.

### 3.3 Release preflight check and invalid-certificate tests (#47, 2026-12-27)

`make release-preflight` ends with [`certificate_check.py`](../scripts/release/certificate_check.py) (`kubectl get` only).
It fails when any cert-manager Certificate on the cluster is not Ready, has no readable `status.notAfter`, is expired or is
within the `CertificateExpiringSoon` window (7d, read from `rules/certificates.yml`); when one of the four certificates that
every profile renders is missing; or when the CA trust check of `tests/52` fails (CA Secret, ConfigMap copies, `argocd-cm`,
consumer start times). Since 2026-12-28 it also applies the floors of 3.5 to the CNPG and Strimzi certificates (C4, C5). Unreadable
data fails. Not checked: k3s, Cilium and CNPG webhook certificates (C6, C7), the certificate an endpoint actually serves, and opt-in certificates that are missing (Kafka OAuth trust).

[`tests/test_tls_rejection.py`](../tests/test_tls_rejection.py) (in `make validate`, offline) serves expired,
wrong-hostname and untrusted-CA certificates on 127.0.0.1 and requires each of these to refuse them for that reason, with a
valid certificate as the positive control: curl `--cacert`, the Python client of the live checks (`live_checks`),
`api_extract`'s TLS context, and Node `fetch` with `NODE_EXTRA_CA_CERTS` (the mechanism of the Manager's OIDC/JWKS calls).
It proves the verification behaviour of those clients with the libraries of the machine that runs it. It does **not** prove
anything about third-party components (APISIX, Keycloak, Trino, Kafka, OpenLDAP, PostgreSQL), the Manager's PostgreSQL
connection, the deployed images or their configuration. No live expired or wrong-hostname case exists: the gateway itself
aborts the handshake for a server name it has no certificate for, so that would not test client verification.

### 3.4 Leaf renewal drill (#47, 2026-12-28)

Each leaf that the default profile renders was renewed on the Vagrant cluster the way 3.2 describes (`Issuing=True` on the
Certificate status, as `cmctl renew` does). After each one, the certificate the endpoint serves was compared with the Secret.

| Leaf | New certificate in the Secret | Served by the endpoint | Action needed |
|---|---|---|---|
| `platform-system/apisix-gateway-tls` | about 1 s | about 1 s | none |
| `analytics/trino-coordinator-tls` | 2 s | within 50 s, without a restart | none |
| `iam/openldap-tls` | 2 s | still the old one after 50 s; the new one after a restart | `kubectl -n iam rollout restart deployment/openldap` (`Recreate`, 33 s) |

- **Availability.** 565 requests through the gateway during its renewal, none failed. Trino and OpenLDAP were not probed continuously.
- **OpenLDAP** is the consumer `LeafConsumerStartedBeforeCertificate` watches. It fires 6 hours after a renewal that nobody followed
  with a restart, and that leaves 30 days before the old certificate expires.
- **After.** `tests/52`, `10`, `07` and `22` pass.
- **Not shown.** No old certificate expired, the 6h alert did not have time to fire, and the opt-in Kafka OAuth trust certificate was
  not part of the drill.

### 3.5 CNPG and Strimzi certificates (D-ALERT-39, #47, 2026-12-28)

These certificates are issued and renewed by their operators, so cert-manager metrics do not show them.

- **CNPG.** The expiry is only in `Cluster.status.certificates.expirations`. CronJob `platform-system/cnpg-cert-expiry` reads
  `database/postgres-main` and `platform-system/manager-db` every hour (`get` on those two objects, nothing else) and pushes
  `beluga_cnpg_certificate_not_after_timestamp_seconds` to VictoriaMetrics. If one cluster cannot be read, it pushes nothing.
- **Strimzi.** VictoriaMetrics scrapes the operator's gauge `strimzi_certificate_expiration_timestamp_ms` through Service
  `streaming/strimzi-operator-metrics`; every other operator metric is dropped.

| Alert (all `warning`) | Fires when | `for` |
|---|---|---|
| `CNPGCertificateExpiringSoon` | under 5 days left; the operator renews with 7 days left | 30m |
| `CNPGCertificateExpiryStale` | no reading for a cluster for 3h | 90m |
| `StrimziCACertificateExpiringSoon` | a Kafka CA has under 14 days left; Strimzi renews from 30 days before | 30m |
| `StrimziCACertificateMetricsMissing` | the gauge of either Kafka CA is absent | 30m |

The floors are below the operators' own renewal points, so they fire only when a renewal has failed. That leaves 5 days to react for
CNPG and 14 for Kafka.

A failed run also turns the ArgoCD Application `beluga-platform` Degraded until the next successful run, so `ArgoCDAppUnhealthy`
(15m) usually fires before the stale alert. A successful manual Job (below) clears it too.

**Response.** CNPG: check the operator log in `cnpg-system` and the Cluster status. Stale reading: check the Jobs of the CronJob;
`kubectl -n platform-system create job --from=cronjob/cnpg-cert-expiry cnpg-cert-expiry-manual` takes a reading now. Kafka: check the
`strimzi-cluster-operator` log and the `Kafka` status in `streaming`.

## 4. Proposal (all items Proposed)

### 4.1 Certificate classes, issuer and trust boundary

| Class | Examples | Issuer (Proposed) | Trust distribution | Expiry source |
|---|---|---|---|---|
| C1 external gateway leaf | `apisix-gateway-tls` | Dev: internal CA (today). Production: owner picks an enterprise or public CA (**Owner decision D1**) | Clients outside the cluster need the CA chain; today only an out-of-band copy of `ca.crt` | `Certificate.status.notAfter` |
| C2 internal service leaf | Trino, OpenLDAP, Kafka OAuth trust | internal CA | ConfigMap `beluga-internal-ca` per consuming namespace | same |
| C3 internal CA | `beluga-internal-ca` | cert-manager self-signed bootstrap (today); production root custody is **D2** | same ConfigMap, must carry old+new during rotation (4.3) | same |
| C4 Kafka CAs | Strimzi cluster/clients CA | Strimzi | Strimzi Secrets | `openssl` on Secret `ca.crt` (live) |
| C5 PostgreSQL | CNPG server/replication | CNPG (or cert-manager per [S3]; **D3**) | CNPG Secrets | Cluster `status.certificates.expirations` |
| C6 Kubernetes API | k3s | k3s | kubeconfig | `k3s certificate check` [S2]; not for the supervisor/API serving certificate, read `tls.crt` of Secret `kube-system/k3s-serving` |
| C7 mesh/operator | Hubble, CNPG webhook | their controllers | internal | observed |

Inventory fields to record per row: owner, purpose, issuer, SAN list, notAfter, renewal mechanism, consumers. The repository gate already emits issuer, SANs, lifetimes and consumers;
**Done (2026-12-28)**: `owner` and `purpose` are required, and C4-C7 are hand-maintained entries in `policies/certificate-inventory.yaml`. The owners are proposed roles from `policies/asset-lifecycle.yaml`.

### 4.2 Expiry signals and thresholds

Three signals, evaluated for every certificate in the inventory: (a) `Ready != True`; (b) renewal overdue: now > `status.renewalTime` plus a grace period; (c) days to `notAfter` below a floor.
The grace and the floor are **no official recommendation** [S4]; **Owner decision D4**: option space is a fixed floor in days per validity class and a grace period; no number is proposed here. Reference points in this repository: leaves are issued for 2160h with renewBefore 720h and the CA for 8760h with renewBefore 2920h (2.3); a floor below the renewBefore means the alert fires only after automatic renewal was already due and has failed.
Delivery depends on **D5** (monitoring stack): with a Prometheus stack, alert rules on cert-manager metrics (names to be confirmed from the running controller's `/metrics`, port 9402 per [S4]);
without one, a read-only `kubectl` report script is the only mechanism.

### 4.3 Rotation and CA trust

- Leaf renewal: rely on cert-manager automatic renewal [S1]; the proposed test is a **forced** renewal on a disposable cluster (`cmctl renew`) followed by the live TLS checks.
- Consumer reload: record, per consumer (APISIX, Trino, OpenLDAP, CNPG), whether renewed Secret content is picked up without restart; **not verified live** for any of them.
- CA rotation: replace the overwrite behavior with a trust **bundle** (old + new `ca.crt`) distributed before the issuer switches, and remove the old CA only after all leaves chain to the new one. Redistribution must also run on CA renewal, not only on ArgoCD Sync (hook at `internal-ca-distribution.yaml:25`). Design only.
- Fail closed: add negative tests (expired leaf, wrong hostname, wrong CA) to the live TLS test set.

## 5. Verification and test ideas

1. Static: gate rejects a Certificate lacking owner/purpose annotation (after the proposed schema change); fixture-based, runs in `make validate`.
2. Live read-only: `kubectl get certificate -A` plus Secret `tls.crt` date parse; fails if any certificate has less than the floor (D4) remaining or `Ready != True`.
3. Live forced renewal on a disposable cluster: renew the gateway certificate, assert HTTPS still verifies with `--cacert` and notAfter advanced.
4. CA rotation drill on a disposable cluster: rotate `beluga-internal-ca`, assert ConfigMaps carry both CAs, then all leaves reissue, then drop the old CA; no handshake failure in `tests/10`.
5. Negative: serve an expired certificate (cert-manager `duration` minimum is 1h [S1], so a short-lived test certificate can be created) and assert clients fail.

## 6. Owner decisions

The owner accepted the recommendations below on 2026-12-27. No production environment exists yet, so D1 and D2 change
nothing on the current cluster; the CA provider and the offline or HSM product are chosen when one is planned.

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Production issuer for external gateway certificates (enterprise CA, public CA, or internal CA only) | Enterprise/public CA for C1 with the internal CA kept for C2. **Accepted** |
| D2 | Custody of the internal root (cluster Secret today) | Keep for non-production; production uses an offline or HSM-backed root. **Accepted** |
| D3 | Whether CNPG certificates move under cert-manager [S3] | Keep CNPG defaults (90d, auto renewal) and monitor them. **Accepted**; monitored since 2026-12-28 (3.5) |
| D4 | Alert floor and grace values | No recommended number (no official source). Interim since D-ALERT-35 (3.1): grace 1h, floor 7d, both below the shortest renewBefore in use (360h); the owner may tune them to their response time. **Interim values kept** |
| D5 | Monitoring stack (Prometheus/Alertmanager) vs script-only reporting | A stack. **Accepted**: vmalert on VictoriaMetrics (ADR-0011) |
| D6 | Whether the inventory is persisted as release evidence | Yes, into the release evidence bundle. **Accepted**, implemented 2026-12-28 (`certificate-inventory.{json,md}`) |

## 7. Follow-up implementation tasks (ordered)

1. Add a read-only live expiry report script (kubectl only) with exit code; acceptance: exit 1 on a certificate under the floor, tested with a fixture JSON.
2. Add `owner`/`purpose` fields to the inventory and extend it to C4-C7; acceptance: gate fails on a missing field (negative fixture). **Done** (2026-12-28).
3. Add expired-certificate and hostname-mismatch cases to the live TLS test; acceptance: both fail closed.
4. Forced-renewal and consumer-reload test per consumer; acceptance: recorded result per consumer. **Done**: the CA renewal (3.2, 2026-12-27) and the leaf renewals (3.4, 2026-12-28).
5. Trust-bundle distribution design + drill (4.3); acceptance: CA rotation without a failed handshake.
6. Alert rules: **done in the chart** (3.1, D-ALERT-35, on the vmalert stack of ADR-0011). Remaining acceptance: after the sync, `tests/31` passes with 26 rules, and a test certificate under the floor raises the alert (not exercised).
7. Fix stale Background statement in the issue (cert-manager is installed) when updating the issue.

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | cert-manager, Certificate resource: https://cert-manager.io/docs/usage/certificate/ |
| S2 | K3s, Certificate management: https://docs.k3s.io/cli/certificate |
| S3 | CloudNativePG v1.30.0, Certificates: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.0/docs/src/certificates.md |
| S4 | cert-manager, Prometheus metrics: https://cert-manager.io/docs/devops-tips/prometheus-metrics/ |
| S5 | cert-manager, FAQ (failed issuance retries; accessed 2026-12-08): https://cert-manager.io/docs/faq/ |

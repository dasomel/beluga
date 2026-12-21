# Time Synchronization and Trusted Event Timestamps

English | [한국어](time-synchronization-ko.md)

Refs issue [#45](https://github.com/dasomel/beluga/issues/45) ("Establish platform time synchronization and trusted event timestamps").

> **Status: policy, partly implemented (2026-12-08).** Sections 3 to 5 are normative. The approved sources and
> thresholds live in one file, [`configs/time-sync/policy.yaml`](../configs/time-sync/policy.yaml). The static gate
> [`scripts/ci/check-time-sync.py`](../scripts/ci/check-time-sync.py) (part of `make validate`) keeps provisioning
> aligned with that file. **Evidence grade: static only.** The chrony configuration that provisioning writes is
> **not verified live**: it applies from the next `scripts/up.sh` or `kakao-up.sh` run and the next bastion
> creation, and no VM or cluster was touched to write this page. Trusted event timestamps (section 7) are still
> open decisions. File references are to the commit that last changed this page. The live measurement in section 2.3
> dates from 2026-10-07 (an earlier revision of this page).

Related: [`docs/audit-retention.md`](audit-retention.md) (issue #35), [`docs/privileged-access-logging.md`](privileged-access-logging.md) (issue #44),
[`docs/certificate-lifecycle.md`](certificate-lifecycle.md) (issue #47; validity windows depend on clocks),
[`docs/monitoring-alerting-coverage.md`](monitoring-alerting-coverage.md#node-memory-restarts-and-clock-checks-2026-11-16-45--408) (test 32),
[ADR-0011](adr/0011-alerting-vmalert-alertmanager.md#node-safeguards-follow-up-45--408), and the
[2026-11-16 VM clock-jump incident](../research/incidents/2026-11-16-vm-clock-jump/README.md).

## 1. Purpose and issue mapping

Issue #45 asks for six things: approved time sources, node synchronization, an acceptable skew, drift detection and
alerting, a timestamp and time-zone convention, and preflight or release clock checks. This page defines the policy.
Section 8 maps each acceptance criterion to its status.

## 2. How time is synchronized today (findings)

### 2.1 Per environment, before this change

| Environment | Daemon and sources | Evidence |
|---|---|---|
| Vagrant (VMware Fusion/Desktop, VirtualBox) | The repository configured nothing. The pinned box `dasomel/ubuntu-26.04-xfs` 0.3.7 (#757: a binutils-only security rebuild of 0.3.6, same `packer/scripts` as tag `v0.3.6`; [`configs/cluster.env:46-48`](../configs/cluster.env#L46-L48)) installs `chrony` and `open-vm-tools`. It writes `/etc/chrony/sources.d/kr-ntp.sources` with `time.bora.net`, `time.kriss.re.kr`, `ntp.kornet.net` and `ntp.ubuntu.com` (all `iburst`), disables `systemd-timesyncd` and enables chrony | kube-ready-box tag `v0.3.6`, `packer/scripts/01-base.sh:96-111` (read with `gh api`, not on a node). Ubuntu 26.04's chrony also ships `/etc/chrony/sources.d/ubuntu-ntp-pools.sources` with `pool {1..4}.ntp.ubuntu.com iburst maxsources 1 nts prefer` (independent review of this change; not measured on a Beluga node) |
| Vagrant hypervisor time | `open-vm-tools` is installed. The Vagrantfile sets no `tools.syncTime` or `time.synchronize.*` vmx key ([`Vagrantfile:98-107`](../Vagrantfile#L98-L107)), so VMware's defaults apply: no periodic tools sync, but one-shot corrections on events such as resume. VirtualBox Guest Additions sync was not checked | upstream defaults; **not verified live** |
| Kakao Cloud nodes | The repository configured nothing: the node cloud-init ([`cloud-init-node.yaml.tftpl`](../csp/kakao-cloud/terraform/modules/compute/templates/cloud-init-node.yaml.tftpl)) and `01-node-prep.sh` had no time setting. The nodes are private with **no NAT** ([`network/main.tf:6`](../csp/kakao-cloud/terraform/modules/network/main.tf#L6)). Their only egress is the bastion's squid, which allows `CONNECT` to 443 only ([`cloud-init-bastion.yaml.tftpl:28-29`](../csp/kakao-cloud/terraform/templates/cloud-init-bastion.yaml.tftpl#L28-L29)). So any image-default public NTP source is unreachable from the nodes | repository; image defaults **not verified** |
| Kakao Cloud bastion | No time setting; the bastion has a public IP, so image defaults may work | repository |
| Colima lab (single node) | `systemd-timesyncd` plus `lima-guestagent` `SyncTime` from the macOS host. Outside repository provisioning. A VM-local guard ([`beluga-clock-guard.sh:12`](../scripts/colima/beluga-clock-guard.sh#L12)) resets the clock from the RTC above 120 s and reboots if that fails | incident [raw/03](../research/incidents/2026-11-16-vm-clock-jump/raw/03-timesyncd-journal.txt), [raw/13](../research/incidents/2026-11-16-vm-clock-jump/raw/13-lima-guestagent.txt); vCPU-stall incident [raw/11](../research/incidents/2026-11-16-vm-vcpu-stall/raw/11-time-events.txt) (host drift ~0.12-0.15 s corrected by SyncTime) |

Kakao Cloud documents a VPC NTP endpoint at `169.254.169.123`. The documented chrony line is
`server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4`. VPCs created before 2024-02-21 do not provide the
endpoint [S5]. Beluga's terraform creates its own VPC, so the endpoint should exist; this is **not verified live**.

### 2.2 Other repository facts

| Area | Fact | Source |
|---|---|---|
| Existing clock check | `tests/32-node-clock-sanity.sh` compares the API server's HTTP `Date` with the operator host and rejects Ready heartbeats in the future. The default bound is 120 s | [`32-node-clock-sanity.sh:27`](../tests/32-node-clock-sanity.sh#L27) |
| In-cluster alert | No vmalert rule can detect a node clock jump, because node, exporter and evaluator share that clock (D-ALERT-24/25) | [ADR-0011](adr/0011-alerting-vmalert-alertmanager.md#node-safeguards-follow-up-45--408) |
| Timestamp convention in code | Two tools emit UTC with `Z`: the operations agent and the research evidence recorder | [`operations_agent.py:96`](../scripts/agent/operations_agent.py#L96), [`record-evidence.py:117`](../scripts/research/record-evidence.py#L117) |
| Schedules | The PostgreSQL backup cron is documented as UTC | [`02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml) |
| Kafka event time | No topic or broker sets `message.timestamp.type`, so Kafka keeps its default `CreateTime`: the producer's clock (search of `gitops/`) | search |
| Workload time zone | No pod set `TZ` (live, 2026-10-07) | section 2.3 |

### 2.3 Live state measured 2026-10-07 (historical)

Four nodes ran Ubuntu 26.04, kernel 7.0.0-22. The API server `Date` header agreed with the operator workstation to
1 s. Node Lease `renewTime` values were 5 to 8 s old. None of 76 pods set `TZ`. The per-node daemon and offset were not
measurable with `kubectl` and remain **not verified live**. Test 32 (#428) has since made the API and heartbeat checks
repeatable. It still detects only gross skew.

## 3. Approved time sources (policy)

Source of truth: [`configs/time-sync/policy.yaml`](../configs/time-sync/policy.yaml). Daemon: **chrony**, the daemon
the box already uses. Provisioning installs the environment's file as `/etc/chrony/sources.d/beluga.sources`.

| Environment | Approved sources | Installed by | Decision |
|---|---|---|---|
| Vagrant | `pool ntp.ubuntu.com iburst maxsources 4`, `pool pool.ntp.org iburst maxsources 4` ([`vagrant.sources`](../configs/time-sync/vagrant.sources)) | [`01-node-prep.sh:61-106`](../scripts/cluster/01-node-prep.sh#L61-L106), called with `BELUGA_TIME_ENV=vagrant` from [`up.sh:62-64`](../scripts/up.sh#L62-L64) | D-TIME-1 |
| Kakao Cloud nodes | `server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4` ([`kakao.sources`](../configs/time-sync/kakao.sources)) | same script, called with `BELUGA_TIME_ENV=kakao` from [`kakao-up.sh:82,90`](../csp/kakao-cloud/scripts/kakao-up.sh#L82) | D-TIME-2 |
| Kakao Cloud bastion | same directive | [`cloud-init-bastion.yaml.tftpl`](../csp/kakao-cloud/terraform/templates/cloud-init-bastion.yaml.tftpl) (`packages: chrony`, `write_files`, `runcmd`) | D-TIME-2 |
| Colima lab | not managed by the repository (timesyncd plus host SyncTime); guard at 120 s | VM-local, [`scripts/colima/README.md`](../scripts/colima/README.md) | recorded as `managed: false` |

- **D-TIME-1 (Vagrant: public pools).** The VMs reach the internet through the hypervisor NAT. Public pools need no
  owner-run infrastructure. *Alternatives:* adopt the box's Korean list (KRISS, the national time standard), or an
  internal NTP server (open decision D-TIME-4). *Cost:* unauthenticated NTP from the public internet. *Escape hatch:*
  edit `policy.yaml` and `vagrant.sources` together; the gate fails if they differ.
- **D-TIME-2 (Kakao: the provider endpoint).** It is the only source the private nodes can reach without new egress,
  and Kakao documents it [S5]. *Alternatives:* route UDP 123 through a NAT gateway or the bastion (new egress, a
  design change), or an internal server. *Cost:* one provider-operated source with no peer for cross-checking; VPCs
  older than 2024-02-21 lack it. *Escape hatch:* same as D-TIME-1.
- Provisioning **fails closed** when `BELUGA_TIME_ENV` is missing or unknown, when the sources file is missing, when
  `chrony.conf` does not read `/etc/chrony/sources.d`, or when chrony is inactive afterwards. It only *reports* whether
  the first sync completed within 30 s (`chronyc waitsync`). A slow first sync must not abort a cluster bootstrap;
  test 32 is the live gate.
- **The approved sources are added, not exclusive.** Our file sits next to the box's `kr-ntp.sources` and Ubuntu's
  `ubuntu-ntp-pools.sources` (`pool {1..4}.ntp.ubuntu.com iburst maxsources 1 nts prefer`). chrony polls every configured
  source, so the approved pools are queried either way, but because of `prefer` chrony is expected to select those
  NTS pools while they are reachable, so **on Vagrant the approved pools are expected to be only a fallback** for
  selection today (not measured on a node).
  On Kakao the public pools are unreachable (no NAT), and our `prefer` endpoint is selected. Making the approved list
  exclusive is open decision D-TIME-5; this change does not alter the image's sources.
- **Applies on the next provision only.** Existing VMs keep their current configuration until `01-node-prep.sh` runs
  again. Terraform does not replace an existing bastion for a `user_data` change; use `-replace`.

## 4. Skew thresholds

Values are in `policy.yaml` (`thresholds_seconds`). "Skew" means the difference between two platform clocks. Each
node's offset to its source must stay within half the inter-node bound.

| Purpose | Bound (inter-node) | Why | Measured today? |
|---|---|---|---|
| Steady state per node (offset to source) | 0.1 s | chrony on a LAN or a provider endpoint normally holds milliseconds; 0.1 s leaves margin for public pools over NAT | no |
| Tracing (span order across nodes) | 0.2 s | 2 x steady state. Within one trace, parent-child links order spans; clocks matter only between services | no |
| Audit correlation | 1 s | Many component logs record whole seconds; 1 s keeps cross-node ordering correct at that granularity | no |
| Security-event correlation (incl. token `iat`/`exp`) | 1 s | Far below the "few minutes" JWT leeway [S1]; the applications' actual leeway is still unverified (section 9) | no |
| SLA measurement | 1 s | Below 0.4% of a 5-minute SLA window | no |
| **Gross failure (preflight, release, guard)** | **120 s** | Matches test 32's default and the Colima guard (the gate enforces both). The HTTP `Date` check has 1 s resolution plus request latency, so it cannot resolve the finer bounds. 120 s still catches failures such as the 2026-11-16 jump (95 years) with margin | **yes**: test 32 (live, point in time) |

The sub-second and 1 s bounds are declared, not enforced. Enforcing them needs a per-node offset source (section 6).

## 5. Timestamp conventions

1. **Machine-written evidence, audit records and logs that Beluga code writes:** UTC, RFC 3339 / ISO 8601 with a `Z`
   suffix and at least millisecond precision, for example `2026-12-08T03:04:05.123Z`. The two existing tools in 2.2
   already comply.
2. **Metrics:** Unix epoch (Prometheus/VictoriaMetrics sample time in milliseconds; seconds in `*_seconds` gauges such
   as `*_timestamp_seconds`). Never a local-zone string.
3. **Schedules (cron, Airflow, CNPG backups):** written and documented in UTC.
4. **Human displays (Grafana, Superset, consoles):** may use a local zone (KST, UTC+09:00) but must show the zone.
   Incident timelines give KST with the UTC equivalent, as the 2026-11-16 incident does.
5. **Containers** keep the image default (UTC). Do not set `TZ` to a local zone on workloads.
6. **Event-time fields** (Kafka record timestamp, Debezium `source.ts_ms`, Flink watermarks) are epoch milliseconds,
   and their source clock must be named when they are used as evidence (section 7).

## 6. Drift detection and known limits

| Mechanism | What it detects | Limit |
|---|---|---|
| `make validate`: `check-time-sync.py` | Provisioning omits time sync, disables chrony or turns NTP off, sources differ from `policy.yaml`, a caller does not pass the environment, thresholds drift from test 32 or the guard | Static only. It cannot see image-provided sources, reachability or the actual offset. Its shell checks are regex-based (D-TIME-3). |
| Provisioning (`01-node-prep.sh`) | chrony missing, inactive or not reading `sources.d` | Reports the first sync but does not wait for it |
| `tests/32-node-clock-sanity.sh` (`make test`, live) | API server clock vs the trusted operator host above 120 s; future Ready heartbeats | Point in time; 1 s resolution; only the API host's clock is compared directly; it trusts the operator host's own sync |
| Colima guard (VM-local) | Guest system time vs RTC above 120 s | Lab only; assumes a correct RTC; reboot path for a real counter jump unproven (incident) |
| In-cluster alert | **None.** A shared clock cannot detect its own jump (ADR-0011) | Per-node offset alerts need node_exporter `timex` metrics or chrony scraping (open decision D-TIME-6) |

Not covered: continuous per-node offset, sub-second skew, a source going unreachable while the clock coasts, and
clock state before the first test 32 run after an incident.

## 7. Trusted event timestamps (open decisions)

No implementation in this slice: each item needs an owner decision.

- **D-TIME-7 Authoritative event time.** Kafka's default `CreateTime` stores the producer's clock (2.2). Options: keep
  it and also record ingest time; switch audit-relevant topics to `LogAppendTime` (the broker clock, which this
  policy governs); or treat Debezium `source.ts_ms` (the source database commit clock) as event time. This affects
  Flink watermarks and late-data handling.
- **D-TIME-8 RFC 3161 time-stamp tokens** over the release evidence manifest hash [S2] (was D5). Which TSA, and
  whether audit retention (#35) requires it.
- **D-TIME-9 Authenticated time (NTS).** The approved sources are plain NTP. Ubuntu operates NTS servers; whether the
  Kakao endpoint supports NTS is unknown.
- **D-TIME-10 Records written during a clock fault.** How to mark or quarantine records with future timestamps
  written during an incident like 2026-11-16 (Kafka, PostgreSQL, logs).

## 8. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Approved time sources and synchronization policy documented | **Met (static)** | Sections 3-5, `policy.yaml`, `check-time-sync.py`; live chrony state not verified |
| Node clock skew measurable and within the defined threshold | **Partial** | 120 s bound measured by test 32; per-node sub-second offset not measured |
| Excessive drift generates an operational alert | **Not met** | No in-cluster alert can detect a jump (ADR-0011); per-node offset alert pending D-TIME-6 |
| Security/audit evidence uses a documented timestamp convention | **Met (documented)** | Section 5; not every component is verified to follow it |
| Preflight can detect unacceptable time skew | **Partial** | Test 32 (live, gross); `make validate` checks only configuration |

## 9. Open decisions and follow-ups

| ID | Decision | Recommendation |
|---|---|---|
| D-TIME-4 | Internal or air-gapped NTP source (replaces public pools / provider endpoint) | Only if a restricted profile requires it; add it to `policy.yaml` |
| D-TIME-5 | Make the approved list exclusive (remove or override the box's `kr-ntp.sources` and Ubuntu's `ubuntu-ntp-pools.sources`, whose `nts prefer` pools chrony is expected to select on Vagrant; not measured) | Decide whether NTS-authenticated Ubuntu pools (D-TIME-9) should become the approved Vagrant source instead; for Kakao, confirm the image's `sources.d` live first |
| D-TIME-6 | Per-node offset metrics and alert (node_exporter `timex`, or chrony scraping) | Add with the 1 s bound as warning, once the collector decision is made |
| D-TIME-7 to 10 | Trusted event timestamps | Section 7 |

Follow-ups that need no decision: (1) on the next provision, record `chronyc tracking` and `chronyc sources` per node
in both environments as live evidence; (2) verify each application's JWT leeway (Keycloak, Lakekeeper, Trino,
Superset, Airflow). Follow-up (3), NTP (UDP 123) in the external-endpoint inventory (#36), is done (static): the
inventory gate `scripts/ci/check-external-endpoints.py` now derives udp/123 for every approved source in `policy.yaml`
and requires a matching `network_endpoints` entry and an exactly matching row in the doc table
([external-dependencies.md](external-dependencies.md#node-run-time-non-url-node-runtime)). The image's own sources,
including the Ubuntu NTS pools (NTS-KE tcp/4460, then udp/123), are documented there but cannot be derived from the
repository; whether they stay is D-TIME-5.

## Sources

| ID | Source (accessed) |
|---|---|
| S1 | RFC 7519, JSON Web Token, sections 4.1.4-4.1.5: https://www.rfc-editor.org/rfc/rfc7519.html (2026-10-07) |
| S2 | RFC 3161, Time-Stamp Protocol: https://www.rfc-editor.org/rfc/rfc3161.html (2026-10-07) |
| S3 | Prometheus node_exporter collectors (`timex`, `time`): https://github.com/prometheus/node_exporter (2026-10-07) |
| S4 | kube-ready-box `packer/scripts/01-base.sh` at tag `v0.3.6` (chrony and Korean NTP sources): https://github.com/dasomel/kube-ready-box (2026-12-08) |
| S5 | KakaoCloud Virtual Machine, "Manage instance", time reference (`169.254.169.123`, VPC date limit, chrony line): https://docs.kakaocloud.com/en/service/bcs/vm/how-to-guides/vm-manage-instance (2026-12-08) |

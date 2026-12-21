# 시간 동기화 및 신뢰 가능한 이벤트 타임스탬프

[English](time-synchronization.md) | 한국어

이슈 [#45](https://github.com/dasomel/beluga/issues/45) ("Establish platform time synchronization and trusted event timestamps") 관련.

> **상태: 정책, 일부 구현 (2026-12-08).** 3~5절이 규범입니다. 승인 소스와 임계값은 한 파일
> [`configs/time-sync/policy.yaml`](../configs/time-sync/policy.yaml)에 있습니다. 정적 게이트
> [`scripts/ci/check-time-sync.py`](../scripts/ci/check-time-sync.py)(`make validate`에 포함)가 프로비저닝을 그
> 파일과 일치시킵니다. **증거 등급: 정적만.** 프로비저닝이 쓰는 chrony 설정은 **라이브 미검증**입니다. 다음
> `scripts/up.sh` 또는 `kakao-up.sh` 실행과 다음 bastion 생성부터 적용되며, 이 문서를 쓰는 동안 VM이나 클러스터는
> 건드리지 않았습니다. 신뢰 가능한 이벤트 타임스탬프(7절)는 아직 미결 결정입니다. 파일 참조는 이 문서를 마지막으로
> 바꾼 커밋 기준입니다. 2.3절의 라이브 측정은 2026-10-07(이 문서의 이전 판)의 것입니다.

관련 문서: [`docs/audit-retention.md`](audit-retention.md) (이슈 #35), [`docs/privileged-access-logging.md`](privileged-access-logging.md) (이슈 #44),
[`docs/certificate-lifecycle.md`](certificate-lifecycle.md) (이슈 #47, 유효기간은 시계에 의존),
[`docs/monitoring-alerting-coverage.md`](monitoring-alerting-coverage.md#node-memory-restarts-and-clock-checks-2026-11-16-45--408) (테스트 32),
[ADR-0011](adr/0011-alerting-vmalert-alertmanager.md#node-safeguards-follow-up-45--408),
[2026-11-16 VM 시계 점프 장애](../research/incidents/2026-11-16-vm-clock-jump/README.md).

## 1. 목적과 이슈 매핑

이슈 #45는 여섯 가지를 요구합니다: 승인 시간 소스, 노드 동기화, 허용 편차, 드리프트 탐지와 알림, 타임스탬프 및
시간대 규약, preflight 또는 릴리스 시계 점검. 이 문서는 정책을 정의하며, 8절이 각 수용 기준의 상태를 대응시킵니다.

## 2. 현재 시간 동기화 방식 (조사 결과)

### 2.1 환경별 상태 (이 변경 이전)

| 환경 | 데몬과 소스 | 근거 |
|---|---|---|
| Vagrant (VMware Fusion/Desktop, VirtualBox) | 저장소는 아무것도 설정하지 않았습니다. 고정된 박스 `dasomel/ubuntu-26.04-xfs` 0.3.7(#757: 0.3.6을 binutils 보안 패치만으로 다시 빌드, `packer/scripts`는 태그 `v0.3.6`과 같음; [`configs/cluster.env:46-48`](../configs/cluster.env#L46-L48))이 `chrony`와 `open-vm-tools`를 설치합니다. 박스는 `/etc/chrony/sources.d/kr-ntp.sources`에 `time.bora.net`, `time.kriss.re.kr`, `ntp.kornet.net`, `ntp.ubuntu.com`(모두 `iburst`)을 쓰고, `systemd-timesyncd`를 끄고 chrony를 켭니다 | kube-ready-box 태그 `v0.3.6`, `packer/scripts/01-base.sh:96-111`(`gh api`로 읽음, 노드에서 확인하지 않음). Ubuntu 26.04의 chrony는 `/etc/chrony/sources.d/ubuntu-ntp-pools.sources`(`pool {1..4}.ntp.ubuntu.com iburst maxsources 1 nts prefer`)도 함께 배포함(이 변경의 독립 리뷰; Beluga 노드에서 측정하지 않음) |
| Vagrant 하이퍼바이저 시간 | `open-vm-tools`가 설치됩니다. Vagrantfile은 `tools.syncTime`이나 `time.synchronize.*` vmx 키를 설정하지 않으므로([`Vagrantfile:98-107`](../Vagrantfile#L98-L107)) VMware 기본값이 적용됩니다: 주기 동기화는 없고, resume 같은 이벤트 때 1회 보정이 있습니다. VirtualBox Guest Additions 동기화는 확인하지 않았습니다 | 업스트림 기본값, **라이브 미검증** |
| Kakao Cloud 노드 | 저장소는 아무것도 설정하지 않았습니다: 노드 cloud-init([`cloud-init-node.yaml.tftpl`](../csp/kakao-cloud/terraform/modules/compute/templates/cloud-init-node.yaml.tftpl))과 `01-node-prep.sh`에 시간 설정이 없었습니다. 노드는 사설이며 **NAT가 없습니다**([`network/main.tf:6`](../csp/kakao-cloud/terraform/modules/network/main.tf#L6)). 유일한 egress는 bastion의 squid이고, squid는 443으로의 `CONNECT`만 허용합니다([`cloud-init-bastion.yaml.tftpl:28-29`](../csp/kakao-cloud/terraform/templates/cloud-init-bastion.yaml.tftpl#L28-L29)). 따라서 이미지 기본 공용 NTP 소스는 노드에서 도달할 수 없습니다 | 저장소, 이미지 기본값 **미검증** |
| Kakao Cloud bastion | 시간 설정 없음. bastion은 공인 IP가 있어 이미지 기본값이 동작할 수 있음 | 저장소 |
| Colima 랩 (단일 노드) | `systemd-timesyncd`와 macOS 호스트의 `lima-guestagent` `SyncTime`. 저장소 프로비저닝 밖. VM 로컬 가드([`beluga-clock-guard.sh:12`](../scripts/colima/beluga-clock-guard.sh#L12))가 120 s를 넘으면 RTC에서 시계를 재설정하고, 실패하면 재부팅 | 장애 [raw/03](../research/incidents/2026-11-16-vm-clock-jump/raw/03-timesyncd-journal.txt), [raw/13](../research/incidents/2026-11-16-vm-clock-jump/raw/13-lima-guestagent.txt); vCPU 정지 장애 [raw/11](../research/incidents/2026-11-16-vm-vcpu-stall/raw/11-time-events.txt)(호스트 드리프트 약 0.12~0.15 s를 SyncTime이 보정) |

Kakao Cloud는 VPC NTP 엔드포인트 `169.254.169.123`을 문서화합니다. 문서의 chrony 설정 줄은
`server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4`입니다. 2024-02-21 이전에 만든 VPC는 이 엔드포인트를
제공하지 않습니다 [S5]. Beluga terraform은 자체 VPC를 만들므로 엔드포인트가 있어야 하지만 **라이브 미검증**입니다.

### 2.2 기타 저장소 사실

| 영역 | 사실 | 출처 |
|---|---|---|
| 기존 시계 점검 | `tests/32-node-clock-sanity.sh`가 API 서버 HTTP `Date`를 운영자 호스트와 비교하고, 미래의 Ready 하트비트를 거부합니다. 기본 한계는 120 s | [`32-node-clock-sanity.sh:27`](../tests/32-node-clock-sanity.sh#L27) |
| 클러스터 내부 알림 | 노드, exporter, 평가기가 같은 시계를 공유하므로 어떤 vmalert 규칙도 노드 시계 점프를 탐지할 수 없음(D-ALERT-24/25) | [ADR-0011](adr/0011-alerting-vmalert-alertmanager.md#node-safeguards-follow-up-45--408) |
| 코드의 타임스탬프 규약 | 두 도구가 UTC `Z`를 출력: operations agent, research evidence recorder | [`operations_agent.py:96`](../scripts/agent/operations_agent.py#L96), [`record-evidence.py:117`](../scripts/research/record-evidence.py#L117) |
| 스케줄 | PostgreSQL 백업 cron은 UTC로 문서화됨 | [`02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml) |
| Kafka 이벤트 시간 | 어떤 토픽이나 브로커도 `message.timestamp.type`을 설정하지 않으므로 Kafka 기본값 `CreateTime`(프로듀서 시계)을 유지함(`gitops/` 검색) | 검색 |
| 워크로드 시간대 | `TZ`를 설정한 파드 없음(라이브, 2026-10-07) | 2.3절 |

### 2.3 2026-10-07 라이브 측정 (이력)

노드 4개가 Ubuntu 26.04, 커널 7.0.0-22였습니다. API 서버 `Date` 헤더는 운영자 워크스테이션과 1 s 이내로
일치했습니다. 노드 Lease `renewTime`은 5~8 s 전이었고, 76개 파드 중 `TZ`를 설정한 것은 없었습니다. 노드별 데몬과
오프셋은 `kubectl`로 측정할 수 없었으며 여전히 **라이브 미검증**입니다. 이후 테스트 32(#428)가 API와 하트비트 점검을
반복 가능하게 만들었지만, 여전히 큰 편차만 탐지합니다.

## 3. 승인 시간 소스 (정책)

원천: [`configs/time-sync/policy.yaml`](../configs/time-sync/policy.yaml). 데몬: 박스가 이미 쓰는 **chrony**.
프로비저닝은 환경별 파일을 `/etc/chrony/sources.d/beluga.sources`로 설치합니다.

| 환경 | 승인 소스 | 설치 주체 | 결정 |
|---|---|---|---|
| Vagrant | `pool ntp.ubuntu.com iburst maxsources 4`, `pool pool.ntp.org iburst maxsources 4` ([`vagrant.sources`](../configs/time-sync/vagrant.sources)) | [`01-node-prep.sh:61-106`](../scripts/cluster/01-node-prep.sh#L61-L106), [`up.sh:62-64`](../scripts/up.sh#L62-L64)가 `BELUGA_TIME_ENV=vagrant`로 호출 | D-TIME-1 |
| Kakao Cloud 노드 | `server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4` ([`kakao.sources`](../configs/time-sync/kakao.sources)) | 같은 스크립트, [`kakao-up.sh:82,90`](../csp/kakao-cloud/scripts/kakao-up.sh#L82)가 `BELUGA_TIME_ENV=kakao`로 호출 | D-TIME-2 |
| Kakao Cloud bastion | 같은 설정 줄 | [`cloud-init-bastion.yaml.tftpl`](../csp/kakao-cloud/terraform/templates/cloud-init-bastion.yaml.tftpl) (`packages: chrony`, `write_files`, `runcmd`) | D-TIME-2 |
| Colima 랩 | 저장소가 관리하지 않음(timesyncd와 호스트 SyncTime); 가드 120 s | VM 로컬, [`scripts/colima/README.md`](../scripts/colima/README.md) | `managed: false`로 기록 |

- **D-TIME-1 (Vagrant: 공용 풀).** VM은 하이퍼바이저 NAT로 인터넷에 나갑니다. 공용 풀은 소유자가 운영할 인프라가
  필요 없습니다. *대안:* 박스의 한국 목록(국가 표준시인 KRISS 포함)을 채택하거나 내부 NTP 서버를 씁니다(미결 결정
  D-TIME-4). *비용:* 공용 인터넷의 인증 없는 NTP. *탈출구:* `policy.yaml`과 `vagrant.sources`를 함께 고칩니다.
  둘이 다르면 게이트가 실패합니다.
- **D-TIME-2 (Kakao: 제공자 엔드포인트).** 새 egress 없이 사설 노드가 도달할 수 있는 유일한 소스이고, Kakao가
  문서화했습니다 [S5]. *대안:* NAT 게이트웨이나 bastion을 거쳐 UDP 123을 라우팅(새 egress, 설계 변경)하거나 내부
  서버를 씁니다. *비용:* 교차 확인할 짝이 없는 제공자 운영 단일 소스이며, 2024-02-21 이전 VPC에는 없습니다.
  *탈출구:* D-TIME-1과 같습니다.
- 프로비저닝은 다음 경우 **실패로 닫힙니다(fail closed)**: `BELUGA_TIME_ENV`가 없거나 알 수 없음, 소스 파일 없음,
  `chrony.conf`가 `/etc/chrony/sources.d`를 읽지 않음, 설정 후 chrony 비활성. 첫 동기화가 30 s 안에
  끝났는지(`chronyc waitsync`)는 *보고만* 합니다. 느린 첫 동기화가 클러스터 부트스트랩을 중단시키면 안 되며,
  라이브 게이트는 테스트 32입니다.
- **승인 소스는 추가될 뿐 배타적이지 않습니다.** 우리 파일은 박스의 `kr-ntp.sources`와 Ubuntu의
  `ubuntu-ntp-pools.sources`(`pool {1..4}.ntp.ubuntu.com iburst maxsources 1 nts prefer`) 옆에 놓입니다. chrony는 설정된
  모든 소스를 폴링하므로 승인 풀도 어느 쪽이든 질의되지만, `prefer` 때문에 도달 가능한 동안 chrony가 그 NTS 풀을
  선택할 것으로 예상되므로, 현재 **Vagrant에서 승인 풀은 선택상 대체(fallback) 소스일 것으로 예상**됩니다(노드에서 측정하지 않음).
  Kakao에서는 공용 풀에 도달할 수 없어(NAT 없음) 우리 `prefer` 엔드포인트가 선택됩니다. 승인 목록을 배타적으로
  만들지는 미결 결정 D-TIME-5이며, 이 변경은 이미지의 소스를 바꾸지 않습니다.
- **다음 프로비저닝부터만 적용됩니다.** 기존 VM은 `01-node-prep.sh`가 다시 돌 때까지 현재 설정을 유지합니다.
  Terraform은 `user_data` 변경만으로 기존 bastion을 교체하지 않으므로 `-replace`를 씁니다.

## 4. 편차 임계값

값은 `policy.yaml`(`thresholds_seconds`)에 있습니다. "편차(skew)"는 두 플랫폼 시계의 차이입니다. 각 노드의 소스
대비 오프셋은 노드 간 한계의 절반 안에 있어야 합니다.

| 용도 | 한계(노드 간) | 근거 | 현재 측정? |
|---|---|---|---|
| 노드별 정상 상태(소스 대비 오프셋) | 0.1 s | LAN이나 제공자 엔드포인트의 chrony는 보통 밀리초를 유지; 0.1 s는 NAT 뒤 공용 풀에도 여유 | 아니오 |
| 트레이싱(노드 간 스팬 순서) | 0.2 s | 정상 상태의 2배. 한 트레이스 안에서는 부모-자식 링크가 스팬 순서를 정하고, 시계는 서비스 간에만 영향 | 아니오 |
| 감사 상관 | 1 s | 많은 컴포넌트 로그가 초 단위로 기록하므로, 1 s면 그 해상도에서 노드 간 순서가 맞음 | 아니오 |
| 보안 이벤트 상관(토큰 `iat`/`exp` 포함) | 1 s | JWT 허용 오차 "수 분" [S1]보다 훨씬 작음. 애플리케이션의 실제 허용 오차는 미검증(9절) | 아니오 |
| SLA 측정 | 1 s | 5분 SLA 창의 0.4% 미만 | 아니오 |
| **큰 장애(preflight, 릴리스, 가드)** | **120 s** | 테스트 32 기본값 및 Colima 가드와 일치(게이트가 둘 다 강제). HTTP `Date` 점검은 1 s 해상도에 요청 지연이 더해져 더 작은 한계를 판별할 수 없음. 120 s도 2026-11-16 점프(95년) 같은 장애는 넉넉히 잡음 | **예**: 테스트 32(라이브, 시점 점검) |

초 미만 및 1 s 한계는 선언만 되었고 강제되지 않습니다. 강제하려면 노드별 오프셋 소스가 필요합니다(6절).

## 5. 타임스탬프 규약

1. **Beluga 코드가 쓰는 기계 기록 증거, 감사 레코드, 로그:** UTC, RFC 3339 / ISO 8601, `Z` 접미사, 최소 밀리초
   정밀도. 예: `2026-12-08T03:04:05.123Z`. 2.2절의 두 도구는 이미 따릅니다.
2. **메트릭:** Unix epoch(Prometheus/VictoriaMetrics 샘플 시각은 밀리초, `*_timestamp_seconds` 같은 게이지는 초).
   로컬 시간대 문자열은 쓰지 않습니다.
3. **스케줄(cron, Airflow, CNPG 백업):** UTC로 작성하고 문서화합니다.
4. **사람용 화면(Grafana, Superset, 콘솔):** 로컬 시간대(KST, UTC+09:00)를 써도 되지만 시간대를 표시해야 합니다.
   장애 타임라인은 2026-11-16 장애처럼 KST와 UTC 환산값을 함께 적습니다.
5. **컨테이너**는 이미지 기본값(UTC)을 유지합니다. 워크로드에 로컬 시간대 `TZ`를 설정하지 않습니다.
6. **이벤트 시간 필드**(Kafka 레코드 타임스탬프, Debezium `source.ts_ms`, Flink 워터마크)는 epoch 밀리초이며,
   증거로 쓸 때 출처 시계를 명시해야 합니다(7절).

## 6. 드리프트 탐지와 알려진 한계

| 장치 | 탐지 대상 | 한계 |
|---|---|---|
| `make validate`: `check-time-sync.py` | 프로비저닝의 시간 동기화 누락, chrony 비활성화 또는 NTP 끄기, `policy.yaml`과 다른 소스, 환경을 넘기지 않는 호출자, 테스트 32나 가드와 어긋난 임계값 | 정적일 뿐. 이미지 제공 소스, 도달성, 실제 오프셋은 보지 못함. 셸 점검은 정규식 기반(D-TIME-3) |
| 프로비저닝(`01-node-prep.sh`) | chrony 없음, 비활성, `sources.d` 미참조 | 첫 동기화는 보고만 하고 기다리지 않음 |
| `tests/32-node-clock-sanity.sh` (`make test`, 라이브) | 신뢰 운영자 호스트 대비 API 서버 시계 120 s 초과, 미래 Ready 하트비트 | 시점 점검, 1 s 해상도, 직접 비교는 API 호스트 시계뿐, 운영자 호스트 자체 동기화를 신뢰 |
| Colima 가드(VM 로컬) | 게스트 시스템 시간 대 RTC 120 s 초과 | 랩 전용, RTC가 정확하다고 가정, 실제 카운터 점프 시 재부팅 경로 미입증(장애 기록) |
| 클러스터 내부 알림 | **없음.** 공유 시계는 자신의 점프를 탐지할 수 없음(ADR-0011) | 노드별 오프셋 알림에는 node_exporter `timex` 메트릭이나 chrony 스크레이프가 필요(미결 결정 D-TIME-6) |

다루지 못하는 것: 노드별 연속 오프셋, 초 미만 편차, 소스가 끊긴 채 시계가 자체 진행하는 상태, 장애 뒤 첫 테스트 32
실행 이전의 시계 상태.

## 7. 신뢰 가능한 이벤트 타임스탬프 (미결 결정)

이번 슬라이스에서는 구현하지 않습니다. 각 항목에 소유자 결정이 필요합니다.

- **D-TIME-7 권위 있는 이벤트 시간.** Kafka 기본 `CreateTime`은 프로듀서 시계를 저장합니다(2.2). 선택지: 유지하고
  수집 시간도 기록; 감사 관련 토픽을 `LogAppendTime`(이 정책이 관리하는 브로커 시계)으로 전환; Debezium
  `source.ts_ms`(원천 DB 커밋 시계)를 이벤트 시간으로 사용. Flink 워터마크와 지연 데이터 처리에 영향이 있습니다.
- **D-TIME-8 RFC 3161 타임스탬프 토큰**을 릴리스 증거 매니페스트 해시에 부여 [S2] (이전 D5). 어떤 TSA를 쓸지,
  감사 보존(#35)이 요구하는지.
- **D-TIME-9 인증된 시간(NTS).** 승인 소스는 일반 NTP입니다. Ubuntu는 NTS 서버를 운영하고, Kakao 엔드포인트의 NTS
  지원 여부는 알 수 없습니다.
- **D-TIME-10 시계 장애 중 기록된 레코드.** 2026-11-16 같은 장애 동안 미래 타임스탬프로 기록된 레코드(Kafka,
  PostgreSQL, 로그)를 어떻게 표시하거나 격리할지.

## 8. 수용 기준 상태

| 기준 | 상태 | 근거 |
|---|---|---|
| 승인 시간 소스와 동기화 정책 문서화 | **충족(정적)** | 3~5절, `policy.yaml`, `check-time-sync.py`; 라이브 chrony 상태 미검증 |
| 노드 시계 편차 측정 가능, 정의된 임계값 이내 | **부분** | 120 s 한계는 테스트 32로 측정; 노드별 초 미만 오프셋 미측정 |
| 과도한 드리프트 시 운영 알림 | **미충족** | 클러스터 내부 알림은 점프를 탐지할 수 없음(ADR-0011); 노드별 오프셋 알림은 D-TIME-6 대기 |
| 보안/감사 증거가 문서화된 타임스탬프 규약 사용 | **충족(문서)** | 5절; 모든 컴포넌트의 준수는 미검증 |
| preflight가 허용 불가 편차 탐지 | **부분** | 테스트 32(라이브, 큰 편차); `make validate`는 설정만 점검 |

## 9. 미결 결정과 후속 작업

| ID | 결정 | 권고 |
|---|---|---|
| D-TIME-4 | 내부 또는 에어갭 NTP 소스(공용 풀/제공자 엔드포인트 대체) | 제한 프로파일이 요구할 때만; `policy.yaml`에 추가 |
| D-TIME-5 | 승인 목록을 배타적으로(박스의 `kr-ntp.sources`와, Vagrant에서 `nts prefer`로 우선 선택될 것으로 예상되는(측정하지 않음) Ubuntu `ubuntu-ntp-pools.sources`를 제거하거나 덮어씀) | NTS 인증 Ubuntu 풀(D-TIME-9)을 Vagrant 승인 소스로 바꿀지 결정; Kakao는 먼저 이미지 `sources.d`를 라이브 확인 |
| D-TIME-6 | 노드별 오프셋 메트릭과 알림(node_exporter `timex` 또는 chrony 스크레이프) | 수집기 결정 후 1 s 한계를 warning으로 추가 |
| D-TIME-7~10 | 신뢰 가능한 이벤트 타임스탬프 | 7절 |

결정이 필요 없는 후속 작업: (1) 다음 프로비저닝 때 두 환경의 노드별 `chronyc tracking`과 `chronyc sources`를 라이브
증거로 기록, (2) 애플리케이션별 JWT 허용 오차 확인(Keycloak, Lakekeeper, Trino, Superset, Airflow). 후속 작업 (3), 외부
엔드포인트 인벤토리(#36)의 NTP(UDP 123)는 완료되었습니다(정적). 인벤토리 게이트 `scripts/ci/check-external-endpoints.py`가
`policy.yaml`의 승인 소스마다 udp/123을 도출하고 일치하는 `network_endpoints` 항목과 문서 표의 셀 단위로 정확히 일치하는 행을 요구합니다
([external-dependencies-ko.md](external-dependencies-ko.md#노드-런타임-url-없음-node-runtime)). Ubuntu NTS 풀(NTS-KE tcp/4460 후
udp/123)을 포함한 이미지 자체 소스는 그곳에 문서화되지만 저장소에서 도출할 수 없으며, 유지 여부는 D-TIME-5입니다.

## 출처

| ID | 출처 (접근일) |
|---|---|
| S1 | RFC 7519, JSON Web Token, 4.1.4~4.1.5절: https://www.rfc-editor.org/rfc/rfc7519.html (2026-10-07) |
| S2 | RFC 3161, Time-Stamp Protocol: https://www.rfc-editor.org/rfc/rfc3161.html (2026-10-07) |
| S3 | Prometheus node_exporter 수집기(`timex`, `time`): https://github.com/prometheus/node_exporter (2026-10-07) |
| S4 | kube-ready-box 태그 `v0.3.6`의 `packer/scripts/01-base.sh`(chrony와 한국 NTP 소스): https://github.com/dasomel/kube-ready-box (2026-12-08) |
| S5 | KakaoCloud Virtual Machine "Manage instance", 시간 기준(`169.254.169.123`, VPC 날짜 제한, chrony 설정 줄): https://docs.kakaocloud.com/en/service/bcs/vm/how-to-guides/vm-manage-instance (2026-12-08) |

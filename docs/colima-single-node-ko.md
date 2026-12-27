# Colima 단일 노드 실습 환경

노드 메모리 여유·재시작 경보와 호스트 기준 시계 검사(`tests/32-node-clock-sanity.sh`)는 [모니터링 커버리지](monitoring-alerting-coverage-ko.md)를 참고한다.

[English](colima-single-node.md) | 한국어

## 범위와 증거

Beluga 0.2.0 릴리스 후보는 Colima 단일 노드 k3s 실습 환경에서 테스트했다.
정확한 후보 SHA와 테스트 결과는 릴리스 QA 보고서에 기록한다. 이 안내 자체가
릴리스 준비 완료를 입증하지는 않는다.
기준 토폴로지는 Vagrant 4노드이며 0.3.0의 증거는 거기서 나왔다. 이 문서는 기존 실습 환경의
실행·테스트 안내다. Colima 자동 설치 절차나 다중 노드 장애 내성의 증거는 아니다.
`make up`, `make down`, `scripts/kubeconfig.sh`는 Vagrant를 사용한다.

2026-10-31 운영 메모의 `beluga` 프로파일은 vz, CPU 10개, RAM 24 GiB,
디스크 50 GiB, containerd 구성이다. Colima 내장 Kubernetes는 끄고 Beluga k3s를
별도로 설치했다. 스크립트는 git archive를 푼 `/opt/beluga`에서 실행했다.
이는 운영자 관측값이며 VM 내부 설정으로, 이 저장소가 관리하지 않는다.
최소 자원 요구사항을 뜻하지 않는다.

**실측 / VM 로컬 (2026-11-16):** 시계 점프 완화책으로 HWE `linux-virtual-hwe-24.04`의 `7.0.0-43-generic`을 실행한다. 6.8.0-117은 fallback으로 남겼다. VM 이미지·커널은 이 저장소가 관리하지 않는 VM 로컬 상태이며 `VERSIONS.md`의 플랫폼 버전 핀이 아니다. v7.0 소스의 negative-motion guard는 업스트림 검증(raw/18, raw/18a), 실행 버전은 실측(raw/25·27)이다. 바이너리 내부와 재발 방지 효과는 검증하지 않았다. [사고 기록](../research/incidents/2026-11-16-vm-clock-jump/README-ko.md)을 참고한다.

## macOS에서 API 접근

[scripts/kubeconfig.sh](../scripts/kubeconfig.sh)가 생성하는 저장소 로컬 `.kube/config`는
`vagrant ssh master-1`과 Vagrant API 주소를 사용하므로 Colima를 가리키지 않는다.
Colima VM의 `/etc/rancher/k3s/k3s.yaml`에서 관리자 kubeconfig를 가져와 비공개로
보관하고, server 엔드포인트만 아래 호스트 터널 주소로 바꾼다. CA와 클라이언트
인증 정보는 유지한다. 공유 `~/.kube/config`에 병합하거나 해당 파일을 바꾸지 않는다.

2026-11-06 운영 메모에는 다른 Lima 인스턴스와 호스트 6443 포트가 충돌한 기록이
있다. 당시 사용한 터널은 다음과 같다.

```bash
ssh -F ~/.colima/_lima/colima-beluga/ssh.config -f -N -L 16443:127.0.0.1:6443 lima-colima-beluga
```

가져온 kubeconfig의 server를 `https://127.0.0.1:16443`으로 설정한다.
SSH 프로파일·포트 충돌·터널은 운영자 관측이며 VM 내부 설정으로, 이 저장소가
관리하지 않는다. 실제 프로파일과 일치하는지 확인한다.
준비한 파일을 `/tmp/beluga-colima-kubeconfig.yaml`에 두었다면
[AGENTS.md](../AGENTS.md)의 규칙대로 작업용 격리 복사본을 만들고 모든
kubectl/Helm 명령에서 사용한다.

```bash
umask 077
kubectl --kubeconfig /tmp/beluga-colima-kubeconfig.yaml config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
kubectl get nodes -o wide
```

## macOS에서 게이트웨이 접근

2026-11-05 운영자 관측: macOS에서 vz를 통해 MetalLB VIP `192.168.77.200`으로
가는 경로가 없었다. Lima가 호스트 443/80 포트를 VM으로 전달하고, VM 내부의 root
`socat` 릴레이가 이를 VIP로 전달했다. 호스트 도메인 레코드를 `127.0.0.1`로 바꾼 뒤
테스트한 10개 호스트 모두 TLS 검증 결과 0(성공), HTTP 응답 301을 확인했다.
VM을 재시작하면 릴레이를 다시 띄워야 한다. 릴레이와 호스트 DNS 변경은 운영자
관측이며 VM 내부 설정으로, 이 저장소가 관리하지 않는다.

이 경로에서는 [도메인 레지스트리](../AGENTS.md)의
서비스 이름이 루프백으로 해석되어야 하며, 테스트 전에 VM 릴레이를 준비해야 한다.
메모에서는 ClusterDeck의 `~/.clusterdeck/dns/zones.json`(DNS `127.0.0.1:15353`)을
사용했다. ClusterDeck이 이 파일을 재생성할 수 있으며 저장소의 구성 원천은 아니다.
HTTPS 443을 사용하고 클러스터의 `beluga-internal-ca`를 신뢰하도록 설정한다.
HTTP 80은 HTTPS로 리다이렉트한다. 서비스 이름과 인증은
[접근 가이드](access-guide.md)를 참고하되, Vagrant용 호스트 라우팅 설명을
Colima에 그대로 적용하지 않는다.

## 라이브 테스트 실행

격리 kubeconfig와 게이트웨이·DNS·TLS를 준비한 뒤 저장소 루트에서 실행한다.
0.2.0의 [PR #413](https://github.com/dasomel/beluga/pull/413) 테스트 변경이 필요하다.
`tests/01`은 `EXPECTED_NODES`를 받으며 기본값은 4다. Colima에서는 다음과 같이 실행한다.

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml EXPECTED_NODES=1 make test
```

[tests/run-all.sh](../tests/run-all.sh)를 실행하는 라이브 테스트다. 임시 워크로드를
생성하거나 애플리케이션 쓰기 동작을 확인하는 검사도 포함한다. 커밋·환경·종료 코드와
개별 건너뜀 결과를 릴리스 증거로 보관한다.

- `tests/28`은 `MAINT_RUN_ID`가 없으면 건너뛴다. 성공한 `iceberg_table_maintenance`
  실행(수동 또는 예약 실행, D-MAINT-7)의 ID를 지정한다. 테스트는 실행을 조회하며 유지보수를 시작하지 않는다.
- `tests/30`은 reader 배포 후 `MANAGER_LAKEKEEPER_LIVE=1`을 지정해야 한다.
- 중앙 로그 저장소는 최대 16GiB(`observability.logStore.maxDiskUsage`)를 쓰며, 50 GiB VM 디스크의 3분의 1이다. 여기서는 더
  작은 값을 쓴다. 그만큼 오래된 기록이 일찍 지워진다.
- `tests/56`은 여기에도 Vagrant 랩에서 측정한 지연 시간 한계
  ([쿼리 지연 시간 한계](release-verification-matrix-ko.md#쿼리-지연-시간-한계))를 적용한다. 이 값은
  Colima에 대한 증거가 아니므로 통과나 초과를 기록할 때 이 점을 함께 적는다.
- `tests/34`(PostgreSQL 복원 훈련)는 `RESTORE_DRILL=1` 없이는 건너뛰며, 단일 노드 클러스터에서는
  실행할 수 없다. 복원 대상이 컨트롤 플레인 노드를 피해야 하기 때문이다. 여기서는 지정하지 않는다.
- **이 실습 환경에서는 `beluga-data` Application 값에 `debezium.avoidControlPlane: false`와 `flink.avoidControlPlane: false`(D-FLINK-NODE-1)를
  지정한다(OpenMetadata를 켰다면 `openmetadata.avoidControlPlane: false`도).** 모두 기본값이
  `true`(D-CDC-NODE-1, D-FLINK-NODE-1, D-GOV-NODE-1)라 다중 노드 클러스터에서는 이 JVM들이 컨트롤 플레인 노드를
  피한다. 여기서는 유일한 노드가 컨트롤 플레인이라 기본값 그대로면 Debezium Connect가 Pending에
  머물러 CDC가 멈춘다. 오래 멈추면 `beluga_shop_slot`이 `max_slot_wal_keep_size`(1GB)에서
  무효화된다. 슬롯을 잃고(`wal_status=lost`) 그사이 변경 이벤트도 잃으며, 복구에는
  [cdc-slot-wal-retention](runbooks/cdc-slot-wal-retention-ko.md)의 검토된 재스냅샷 절차가 필요하다
  (`snapshot.mode=when_needed`가 안전한 자동 복구를 보장하지 않는다). 놓치면 `tests/02`가 실패하고
  비활성 슬롯 경보가 울린다. 이 값이 Application에 들어가는 방법은 이 실습 환경의 구성 방식에
  따른다(저장소에는 단일 노드용 values 파일이 없다).
- **같은 곳에 `seaweedfs.backupCopy.enabled: false`도 지정한다.** PostgreSQL 백업의 노드 밖 사본
  (D-DR-2)은 컨트롤 플레인도, SeaweedFS·`postgres-main`이 있는 노드도 아닌 노드가 필요하다. 노드가
  하나면 Pending에 머문다(다른 것은 깨지지 않지만 사본이 없다). 그러면 `tests/35`는 건너뛴다. `beluga-platform` 값에도
  `observability.seaweedfsBackupSync.enabled: false`를 지정한다(D-ALERT-33). 아니면 VictoriaMetrics가 없는 타깃을 계속
  수집해 `ScrapeTargetDown`이 울린다.
- `tests/25`는 `manager-github-app`이 없으면 GitHub PR 생성·재생·취소를 건너뛴다.
  전체 스위트 종료 코드가 0이어도 이 검증 공백을 기록한다.
- `tests/27`은 `DBT_RUN_ID`가 없으면 건너뛴다. [dbt/README.md](../dbt/README.md)에
  따라 `dbt_shop_medallion`을 수동 실행하거나 예약 실행을 쓴다(D-DBT-18 이전에 등록된 곳만 먼저 일시
  중지를 해제한다).
  그 실행 ID를 테스트 환경에 넘긴다. 테스트는 지정한 실행을 조회하며 직접 시작하지 않는다.
- 2026-11-14 소유자 실측: 모니터링 파드가 시작된 뒤 약 1분 이내에는 스크레이프와
  Watchdog가 준비되지 않아 `tests/31`이 실패한다. 준비를 확인한 뒤 실행한다.
  스크립트는 Watchdog 발화와 Alertmanager 수신을 명시적으로 검사한다.
- 2026-11-14 소유자 실측: macOS 시스템 curl은 신뢰 루트를 격리하려 해도 로그인
  키체인의 `beluga-internal-ca`를 계속 신뢰한다. PR #413은 `tests/10` 3단계의
  부정 TLS 검사를 공개 루트 번들을 사용하는 OpenSSL로 바꾼다.
- PR #413은 Flink가 선언되어 있으나 내려가 있을 때 `tests/03`이 건너뛰지 않고
  실패하도록 바꾼다. 이 변경들은 0.2.0에 포함되며 #413 이전 체크아웃에는 없다.
- Cilium 기본 operator 복제본 2개는 단일 노드에서 같은 hostPort를 요구한다.
  2026-11-14 소유자 승인으로 이 Colima 실습 환경만 복제본 1개로 조정했다.
  Helm revision 2는 차트 1.20.0과 기존 값을 유지하고 `operator.replicas=1`만 바꿨다.
  이후 `tests/01`은 모든 파드가 Running 또는 Completed인 상태로 통과했다.
  Vagrant 기본값이나 GitOps 차트 변경이 아닌 실습 환경 전용 Helm 재정의다.
  변경 전 `helm get values cilium -n kube-system`을 백업한다. 격리 kubeconfig로
  실행한 명령은 다음과 같다.

  ```bash
  helm upgrade cilium cilium/cilium --namespace kube-system --version 1.20.0 --reuse-values --set operator.replicas=1 --wait --timeout 180s
  ```

  버전은 VERSIONS.md와 일치시킨다. Pending 파드는 여전히 `tests/01` 실패이며,
  `EXPECTED_NODES=1`은 파드 상태 검사를 면제하지 않는다.

## 알려진 주의사항과 Vagrant와의 차이

다음은 과거 운영자 관측과 VM 내부 우회 설정이며, 이 저장소가 관리하지 않는다.
반복 적용하기 전에 현재 VM 상태를 확인한다.

| 관측 | 저장소 대조 / 운영상 의미 |
|------|--------------------------|
| 2026-10-31: 노드 IP `192.168.5.3`, `/etc/beluga/node.env`의 `ROLE=master`; 재정의 값 `MASTER_IP=192.168.5.3`, `BELUGA_PROFILE=32`, `METALLB_INTERFACE=eth0`, `UPSTREAM_DNS=192.168.5.2` | `scripts/common/env.sh`는 `/etc/beluga/cluster.override.env`를 읽는다. `03-cni-metallb.sh`는 인터페이스, `10-dnsmasq.sh`는 상위 DNS를 받는다. 실제 값과 노드 파일은 운영자 관측이다. |
| 2026-10-31: `/opt/cni/bin` 소유자가 uid 1001이라 Cilium mount-cgroup에서 EPERM 발생 | 운영자가 소유자를 root로 변경했다. 이 문서는 Colima 소유권 복구 도구를 제공하지 않는다. |
| 2026-10-31: 기존 dnsmasq 재시작 필요, dig/nslookup 부재 | 현재 `10-dnsmasq.sh`는 dnsmasq를 정지한 뒤 시작한다. 메모의 시작만 한다는 설명은 현재 코드와 다르다. 당시 운영자는 재시작하고 dnsutils를 설치했다. |
| 2026-11-06: `/var/lib/rancher` 데이터 디스크 마운트 전에 k3s가 시작되어 루트 디스크의 오래된 상태가 노출됨 | 운영자는 `/etc/systemd/system/k3s.service.d/10-wait-data-disk.conf`에 mountpoint를 기다리는 ExecStartPre를 추가하고 k3s를 재시작했다. 데이터 유실은 아니었다. |
| 2026-11-06: DHCP가 `.3`을 `.1`로 바꿔 Cilium의 API 경로 단절 | 운영자는 `/etc/netplan/60-beluga-node-ip.yaml`에 `192.168.5.3/24` 보조 주소를 추가한 뒤 k3s와 Cilium 파드를 재시작했다. |
| 2026-11-06: cilium-operator 롤링 재시작 후 교체 파드들이 Pending | 운영자는 `rollout undo`를 사용했다. 단일 노드에서 무작정 재시작하지 않는다. |
| 2026-11-01: 정지 후 에이전트 인증서와 k3s CA가 불일치 | 운영자가 k3s를 재구축했다. 과거 장애 기록이며 권장 재구축 절차가 아니다. |
| 2026-11-16 호스트 메모리 — **실측:** 게스트 RCU stall·cpuidle trace, SSH 포트 연결 후 로그인 불가, 호스트 62G 사용·compressor 17G·VZ CPU 722.5% | **추론 — 예방 조건:** VM 할당은 호스트 여유 메모리에 들어가고 다른 호스트 작업의 여유도 남아야 한다. 압박 가설과 부합하나 인과는 미입증이다. 2122년 부팅 때문에 `-b -1`이 틀릴 수 있으므로 `journalctl --list-boots` 후 `journalctl -b <BOOT_ID>`로 고른다. [사고와 한계](../research/incidents/2026-11-16-vm-vcpu-stall/README-ko.md). |
| 2026-11-16 실측: VM은 2122년, RTC/호스트는 2026년, uptime 약 24,855일; 브로커 쓰기 ~3.4 MB/s 중 stdout은 ~0.15 MB/s(오케스트레이터 실측); 나머지 대상 미측정 | [사고와 raw 증거](../research/incidents/2026-11-16-vm-clock-jump/README-ko.md), raw/18·18a에서 검증한 [Lima #5665](https://github.com/lima-vm/lima/issues/5665) 참고. 카운터 wrap 귀속은 추론, 촉발 조건은 미상이다. stop/start로 시각을 복구했다. [VM 로컬 가드](../scripts/colima/README-ko.md)는 무인 재부팅하며 실제 카운터 점프 후 재부팅 복구는 미검증이다. |
| 2026-11-16 복구: 오케스트레이터 실측으로 주소 2개인 VM의 `/etc/dnsmasq.d/01-colima.conf`에 Colima가 단독 두 번째 IP 줄을 기록 | dnsmasq 기동 실패를 VM 로컬 [ExecStartPre strip과 원래 checkconfig](../scripts/colima/README-ko.md)로 복구했다. Raw/11에는 실패/active 상태만 있고 잘못된 파일 내용은 없다. GitOps는 이 우회책을 적용하지 않는다. |
| 2026-11-15 오케스트레이터 실측: 비정상 정지 후 `CreateContainerError` / `failed to reserve container name`, k3s 재시작도 효과 없음 | 영향을 받은 컨트롤러 관리 파드를 삭제해 재생성한다. 후속 복구에서 11개 삭제([raw/16](../research/incidents/2026-11-16-vm-clock-jump/raw/16-stuck-pods-deleted.txt)). Raw/16은 삭제 목록이며 앞선 k3s 재시작 실패는 담지 않는다. 격리 kubeconfig를 사용하고 삭제 전 대상 파드를 확인한다. |

Vagrant는 기준 주소와 수명주기 스크립트를 갖춘 마스터 1대·워커 3대를 제공한다.
Colima는 모든 워크로드가 한 노드에 있고, 호스트 API에는 터널, 게이트웨이에는
VM 릴레이를 쓰며 위 VM별 설정이 필요하다. 단일 노드 테스트 성공으로 노드 장애
내성이 입증되지는 않는다.

## 비정상 종료 후

소유자 실측 장애: 2026-11-13 호스트 전원 강제 종료 후 Flink JobManager가 읽을 수 없는
HA 체크포인트 핸들 때문에 반복 종료됐다. SeaweedFS `fs.verify /buckets`에서
24,577개 중 4개 파일이 영향을 받았으며 모두 Flink 체크포인트 파일이었다.
이는 해당 검사 범위의 결과이며 다른 데이터의 무결성까지 입증하지는 않는다.
복구와 남은 과제는 [이슈 #412](https://github.com/dasomel/beluga/issues/412)에
기록되어 있다(소유자 제공 장애 사실이며 여기서 독립적으로 재실행하지 않았다).

해당 장애에서 운영자가 수행한 복구는 다음과 같다.

1. `streaming`의 `flink-cluster-<jobid>-config-map` ConfigMap 3개를 백업한다.
2. 영향을 받은 ConfigMap에서 읽을 수 없는 객체를 가리키는 `checkpointID-…` 키를
   제거한다. 다른 항목은 보존한다.
3. JobManager 파드를 삭제해 다시 생성되게 한다.

이 복구는 상태를 버린다. 잡은 체크포인트 상태 없이 Kafka 그룹 오프셋으로 다시 시작한다.
투명한 HA 복구가 아니다. 클러스터 변경 승인을 받고 백업을 보관하며 임의의 체크포인트
키를 제거하지 않는다. Flink HA는 이 핸들 손상에서 자동 복구하지 못한다. 전체 진단(`weed shell` `fs.verify`),
복구·검증 절차와 선언된 `FlinkNoRunningJobs` / `FlinkJobManagerRestarting` vmalert 규칙([ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md) `D-ALERT-21`, #412)은
[Flink HA 손상 체크포인트 핸들 복구 런북](runbooks/flink-ha-broken-checkpoint-ko.md)을 따른다.

## 기동 시간 초과: 루트 fsck / emergency shell

**실측:** 약 00:42·00:52 KST에 시작한 `colima start`는 각각 약 10분(599초) 대기 후 약 00:52·01:02에 exit 1로 종료됐다(정확한 종료 시각 미보존). 00:42 부팅의 루트 fsck 실패와 systemd emergency shell 시작은 [raw/20](../research/incidents/2026-11-16-vm-clock-jump/raw/20-failed-boot-journal.txt)에 있고 sshd 행은 없다. SSH 포트 22는 대기 내내 거부됐다([raw/24](../research/incidents/2026-11-16-vm-clock-jump/raw/24-hung-boot-network-probe.txt), 01:03 프로브). **추론:** emergency shell이 SSH 불가 원인이며, journal이 없는 00:52 부팅과 11월 13일 05:06·05:22의 같은 증상도 같은 원인이다. Raw/02에는 11월 13일 두 부팅 약 5.5분 뒤 EXT4 오류 리마인더가 있으나 fsck/emergency shell journal은 없다. SSH 거부만으로 확정하지 말고 반복 시작·대기 전에 디스크에서 실패 부팅 journal을 읽는다.

다음은 운영자 복구 요약과 raw/21–23에서 재구성한 **오프라인 절차 개요**다. 이 문서 작업자는 실행하지 않았다.

1. 대상 Colima VM을 완전히 멈추고 루트 `disk`와 데이터 `datadisk`를 모두 APFS clone한다. 데이터 디스크에는 k3s·containerd·local-path PV가 있다. 원본에 직접 복구하지 않는다.
2. `limactl disk import`로 각 clone을 가져오고 작은 임시 Lima rescue VM의 `additionalDisks`에 연결한다. 예: `additionalDisks: [{name: beluga-root-rescue, format: false}, {name: beluga-data-rescue, format: false}]`. **경고: `format: false`가 없으면 Lima가 빈 디스크라고 판단한 디스크를 포맷할 수 있다.**
3. rescue VM에서 `lsblk -f`로 실제 장치·파티션을 식별한다. journal을 읽기 전용으로 확인하고, 검사 대상 파일시스템을 모두 unmount한다. 장치 이름을 기존 캡처에서 그대로 복사하지 않는다.
4. 마운트되지 않은 각 ext4 파티션에 `e2fsck -fy <확인한 파티션>`을 실행하고 재검사한다. `-y`는 복구 질문에 모두 동의한다. 본문 오류와 종료 코드를 함께 보고 재검사 정상 여부를 확인한다.
5. rescue VM도 멈추고 clone을 분리한 뒤 복구된 clone을 Colima 디스크로 교체한다. 원본은 유지하고 정상 기동·EXT4 로그·워크로드를 확인한다. 이번 원본은 호스트 인스턴스 디렉터리의 `disk.bak-pre-fsck-20261116`, `datadisk.bak-pre-fsck-20261116`이며 `disk.bak-pre-hwe-kernel-20261116`도 있다(운영자 제공). 안정 운영 후 삭제할 후속 과제다.

# HA 및 재해 복구 목표 (제안)

[English](ha-dr-objectives.md) | 한국어

[Issue #5](https://github.com/dasomel/beluga/issues/5) ("Establish HA and disaster-recovery objectives for the data platform") 관련 문서.

> **2026-12-01 갱신(D-DR-1):** 2.4절에 현재 백업 상태와 라이브 복원 훈련(`tests/34-postgres-restore-verify.sh`)을,
> 4.2a절에 측정한 학습 프로필 PostgreSQL 기준선을 기록했다. 나머지는 2026-10-07의 제안이며 바꾸지 않았다. 이 갱신은
> 테스트, 차트 NetworkPolicy, 차트 값(`cnpg.restoreDrill`)을 추가한다. 백업 스케줄은 바꾸지 않았다.
>
> **2026-12-01 갱신(D-DR-2):** 2.5절에 소유자 결정 D4와 그에 따른 PostgreSQL 백업의 노드 밖 사본
> (`seaweedfs.backupCopy`, `tests/35-postgres-backup-copy-verify.sh`)을 기록했다.
>
> **상태(2026-10-07 본문): 제안(PROPOSAL). 문서 전용.** 매니페스트, values 파일, 스크립트, 백업 스케줄을 변경하지 않는다. 저장소
> 관련 서술에는 이 문서를 작성한 커밋에서 읽은 `file:line`을 붙였다. 라이브 관련 서술은 2026-10-07(약 14:07 UTC)에 실행한 읽기 전용
> `kubectl` 명령에서 나왔으며 **L#** 로 표시한다. 측정하지 않은 항목은 **not verified live** 이다. 외부
> 서술은 공식 페이지 `[S#]`(접근일 2026-10-07)를 인용하거나 **no official recommendation** 이라고 밝힌다. **RPO, RTO,
> 가용성 목표는 Owner decisions** 이다. 이 문서는 선택지와 각 선택지의 근거를 제시할 뿐, 목표를 사실로 제시하지 않는다.
> (영문 라벨은 그대로 유지한다: **Proposed** = 제안, **Owner decision** = 소유자 결정, **not verified live** = 라이브 미검증,
> **no official recommendation** = 공식 권고 없음.)

관련 문서: [환경 프로필](environment-profiles-ko.md) (HA 설정을 담게 될 프로덕션 스타일 프로필),
[데이터 라이프사이클 정책](data-lifecycle-policy-ko.md) (보호 대상 데이터의 보존).

---

## 1. 목적 및 이슈 매핑

| Issue #5 인수 기준 | 다루는 위치 |
|---|---|
| RPO/RTO 목표가 문서화되어 있다 | 4.2절(계층별 선택지, **Owner decision**) |
| 프로덕션 프로필에 의도하지 않은 단일 인스턴스 핵심 데이터스토어가 없다 | 2절, 4.3절 |
| PostgreSQL 페일오버를 시연했다 | 5절(여기서는 실행하지 않음) |
| 대상이 될 수 있는 브로커를 잃어도 Kafka가 계속 동작한다 | 4.3절, 5절(여기서는 실행하지 않음) |
| 클린 클러스터에서 백업과 복원을 시연했다 | 4.4절, 5절(여기서는 실행하지 않음) |
| 복구 검증이 `tests/`에서 반복 가능하거나 문서화되어 있다 | 5절, 작업 T4 |

README는 이 프로젝트가 개인/학습 규모이며 프로덕션 준비를 주장하지 않는다고 밝힌다([`README.md:7`](../README.md#L7), [`:16`](../README.md#L16)). 따라서 현재 구성은 이슈가 유지하라고 요구하는 **비프로덕션 프로필**이다.

---

## 2. 현재 상태 (확인됨)

### 2.1 저장소와 라이브 비교

| 컴포넌트 | 저장소 | 라이브 (L1, 읽기 전용) | 관찰된 장애 도메인 |
|---|---|---|---|
| PostgreSQL (CNPG 1.30.2, PG 18.7) | `instances: 1`, 5Gi ([`02-cnpg.yaml:7`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L7), [`:17`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L17)) | `worker-2`에 파드 1개. PVC `local-path`는 `worker-2`. PDB min 1 / allowed disruptions 0 | 노드 하나 |
| SeaweedFS (S3) | `replicas: 1`, 5Gi ([`01-seaweedfs.yaml:61`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L61), [`:239-246`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L239-L246)) | 파드 1개. PV는 `master-1`(컨트롤 플레인 노드). 볼륨 한도(Proposed, 이슈 #5): `-volume.max=48` x `-master.volumeSizeLimitMB=1024` = 명목 48GiB(PVC 요청은 강제되지 않음; 2.1a 참고), [`01-seaweedfs.yaml:175-205`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L175-L205) 참고 | 노드 하나 |
| Kafka (Strimzi, Kafka 4.3.2, KRaft) | `KafkaNodePool` 레플리카는 values에서 가져옴(`strimzi.replicas: 3`), 역할 controller+broker, 5Gi JBOD, `deleteClaim: false`. offsets/transaction/기본 복제 계수 1, transaction min ISR 1, `min.insync.replicas` 없음 ([`values.yaml:25`](../gitops/charts/beluga-data/values.yaml#L25), [`03-strimzi-kafka.yaml:25-31`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L25-L31), [`:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104)) | 노드 3개. PV: 브로커 0과 2는 `worker-3`, 브로커 1은 `master-1`. PDB min 2 / allowed 1. CDC heartbeat 토픽 2개(D-WAL-4)와 Flink 원천 토픽 3개(D-KT-1, RF 1, 7일 보존, 2026-11-28 라이브 토픽과 일치 확인)에 대한 `KafkaTopic` 객체. Strimzi `Warning KafkaMinInsyncReplicas` | 브로커 0과 2가 노드 하나를 공유 |
| Flink (오퍼레이터 1.15.0 라이브 관측, 1.16.1과 Flink 2.3.1은 핀만 했고 라이브 미관측; 아래 관측은 Flink 1.20.0 기준) | 세션 클러스터, JobManager 1개, HA 또는 체크포인트 디렉터리 키 없음 ([`05-flink-operator.yaml:10-20`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L10-L20)) | 라이브 설정에는 `execution.checkpointing.mode/interval`만 있음. 잡 3개 실행 중, 오늘 10:19 UTC에 시작됨 | JobManager 파드 |
| Trino | 코디네이터 `replicas: 1`. 워커 `replicas: 1`은 `trino.workerEnabled`일 때만(기본값 `false`) ([`06-trino.yaml:235`](../gitops/charts/beluga-data/templates/06-trino.yaml#L235), [`:413`](../gitops/charts/beluga-data/templates/06-trino.yaml#L413), [`:436`](../gitops/charts/beluga-data/templates/06-trino.yaml#L436), [`values.yaml:74`](../gitops/charts/beluga-data/values.yaml#L74)) | 코디네이터 1/1과 워커 1/1이 모두 존재(차트 기본값과 다름. 이유는 조사하지 않음) | 단일 코디네이터 |
| 기타 | Lakekeeper, Keycloak, OpenFGA, OPA, OpenLDAP, APISIX, ArgoCD, Superset, Airflow, OpenMetadata | 모두 레플리카 1개(L1). OpenLDAP PV는 `master-1`. APISIX는 #757부터 etcd 없음(standalone, 재기동 후 Ingress Controller가 설정을 다시 푸시) | 컴포넌트별 |
| 컨트롤 플레인 | 서버 노드 `master-1` 하나 | 컨트롤 플레인 노드 1개(L2). k3s 데이터스토어는 멤버 하나인 내장 etcd이며 2026-12-28에 라이브로 확인함([ADR-0017](adr/0017-k3s-embedded-etcd-ko.md)), [control-plane-loss-ko](runbooks/control-plane-loss-ko.md) 참조 | 단일 컨트롤 플레인 |
| 스토리지 클래스 | `local-path`뿐, reclaim `Delete` | PV node affinity가 모든 볼륨을 한 노드에 고정(L3) | 노드 손실 = 볼륨 손실 |

### 2.1a SeaweedFS 볼륨 슬롯 (런북, 수치는 **Proposed**, 이슈 #5)

볼륨 슬롯은 모든 버킷이 공유하는 하나의 풀이다. `weed server -volume.max`가 소진되면 **모든** collection의 새 볼륨 할당이 실패하므로 CNPG 백업과 `beluga-lake`(Iceberg/Flink) 쓰기가 함께 실패한다(`PutObject InternalError`, 마스터 로그 `created 0: Not enough data nodes found!`).

- 제안 한도: `-volume.max=48`, `-master.volumeSizeLimitMB=1024`(명목 48GiB), `WEED_MASTER_VOLUME_GROWTH_COPY_1=1`. 모델·산술은 [`01-seaweedfs.yaml`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml) 주석과 `scripts/ci/check-seaweedfs-volume-limits.py` 참고(30d 보존 x ~97MB/일 + 적체 WAL 445개 ~ 3.1GB ~ 볼륨 4개; 기존 볼륨 8개 중 7개는 기본 collection이 고정; growth env 적용 시 수요 17, 무시되면 43: 8 + 7 + 7 + 3 x 7).
- 읽는 법: `weed shell` -> `volume.list`; DataNode 줄의 `hdd(volume:N/M ...)`에서 N = 사용 중 볼륨 수, M = `-volume.max`.
- growth env 적용 확인(성공 기준): 첫 백업 쓰기 후 `volume:9/48`이고 백업 collection의 볼륨이 정확히 1개여야 한다. 7개가 더 늘어 있으면 env가 무시된 것이다.
- 제안 알림 임계: N >= 36/48(75%) — N이 M에 닿기 전에 점검하고 `-volume.max`를 올린다.
- 5Gi PVC 요청은 강제되지 않으므로(`local-path`, `volumeClaimTemplates` 불변) 명목 용량이 5Gi를 넘는 것은 수용된 결정이다. 호스트 디스크 모니터링 또는 실제 쿼터 설정은 소유자 결정 대기.
- 롤백: 인자를 되돌리면 파드가 재시작된다. 낮춘 `-volume.max`를 초과하는 기존 볼륨도 계속 서비스될 것으로 예상하나 **미검증**.

### 2.2 백업 상태

| 사실 | 근거 |
|---|---|
| CNPG는 in-tree `barmanObjectStore`로 **같은 클러스터의 SeaweedFS**(자체가 `master-1`의 단일 레플리카)에 있는 `s3://beluga-postgres-backups/`로 백업한다. WAL은 gzip, `retentionPolicy: 30d`, 매일 02:00 UTC | [`02-cnpg.yaml:57-71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L71), [`:81`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L81) |
| **라이브: 예약 백업 둘 다 완료되지 못했다.** `postgres-main-backup-20261005020000`은 2026-10-05T02:00:00Z에 시작해 2026-10-07T02:08:09Z에 `failed`로 표시됐고, 두 번째 `Backup` 객체는 2026-10-07T02:09:09Z에 생성됐으며(이름은 여전히 20261006) 09:58:43Z에 `failed`로 표시됐다. 둘 다 "instance manager was restarted during backup" 오류를 갖고, `startedAt`/`stoppedAt`이 없으며, 각각 약 2일, 약 7시간 50분 동안 끝나지 않은 채 남아 있었다. 즉 백업이 **멈춰 있었고**(hung), 재시작은 그것을 끝냈을 뿐이다(재시작, 아마 VM 재시작은 조사하지 않았다). `lastSuccessfulBackup`과 `firstRecoverabilityPoint`는 비어 있다(L4). **복구 체인이 깨진 원인(검증됨):** 클러스터 조건 `ContinuousArchiving`이 2026-10-04T07:19:43Z부터 `False`이고("unexpected failure invoking barman-cloud-wal-archive: exit status 4"), 인스턴스 로그에 `barman-cloud-check-wal-archive ... ERROR ... An error occurred (AccessDenied) when calling the CreateBucket operation: Access Denied`가 반복된다(최근 로그 5000줄 중 766줄 일치). 따라서 WAL 아카이빙은 부트스트랩 이후 계속 실패했다. CNPG는 오브젝트 스토어 백업에 항상 WAL 아카이빙이 필요하다고 명시한다 [S1]. 멈춤의 원인이 아카이브 실패라는 것은 **가설**이다(읽기 전용으로 확인하지 못함) | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; `kubectl -n database get cluster postgres-main -o json` (status.conditions); `kubectl -n database logs postgres-main-1 --tail=5000 \| grep -c AccessDenied` |
| 저장소는 버킷 `beluga-postgres-backups`를 생성하지 않는다(참조는 목적지 경로와 S3 식별자 `postgres-backup-service`뿐이며, 이 식별자의 권한은 해당 버킷에 대한 `Read/Write/List/Tagging`이고 버킷 생성 권한은 없다). 이 권한만으로 barman-cloud가 충분하다는 주석은 라이브의 `CreateBucket` AccessDenied와 모순된다. 버킷이 존재하는지는 **검증하지 못했다**(오류는 버킷이 없다는 것과 일치하며, 이는 barman-cloud 동작에 대한 추론이다) | [`01-seaweedfs.yaml:5-7`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L5-L7), [`:35-37`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L35-L37), [`02-cnpg.yaml:57-59`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L59) |
| CNPG는 복구에 물리 베이스 백업이 필요하며 WAL 아카이브만으로는 복구할 수 없다 [S1]. 따라서 현재는 복구 지점이 없다 | [S1] |
| **[S1]에서 검증됨:** in-tree `barmanObjectStore` 백업은 "deprecated from 1.26 in favor of the Barman Cloud Plugin, but still the default for backward compatibility"이며, 네이티브 백업/복구는 코어 오퍼레이터에서 CNPG-I 플러그인으로 점진적으로 이관(phase out)되고 있다. `spec.backup.retentionPolicy`도 deprecated이다. 저장소는 둘 다 사용한다(CNPG 1.30.0) | [`02-cnpg.yaml:57`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57), [`:71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L71) |
| Kubernetes 리소스 백업 도구는 없다("no Velero in Beluga"). 선언적 상태는 Git에 있으나, 부트스트랩이 생성한 자격 증명은 Git에 없다(부트스트랩마다 무작위) | [`portfolio-integration-matrix-ko.md:76`](portfolio-integration-matrix-ko.md#L76), [`01-argocd-bootstrap.sh:52`](../scripts/gitops/01-argocd-bootstrap.sh#L52) |
| Kafka, SeaweedFS(Iceberg 데이터), OpenLDAP, Keycloak realm(DB 경유)은 저장소에 선언된 백업이 없다 | `gitops/` 검색: CNPG 백업 리소스뿐 |

### 2.3 라이브 측정 (읽기 전용, 2026-10-07)

| # | 명령 | 결과 |
|---|---|---|
| L1 | `kubectl get deploy,sts -A`; `kubectl get pdb -A` | 모든 Beluga 워크로드가 레플리카 1개. PDB: `postgres-main-primary`(min 1, allowed 0), `beluga-kafka-kafka`(min 2, allowed 1), entity operator(allowed 1) |
| L2 | `kubectl get nodes` | 노드 4개, 컨트롤 플레인 1개 |
| L3 | `kubectl get pv -o json`, `kubectl get sc` | PV별 node affinity: Postgres `worker-2`. SeaweedFS, Kafka-1, OpenLDAP data/config `master-1`. Kafka-0과 Kafka-2 `worker-3`. APISIX etcd `worker-2`(갱신 전 관측, #757부터 etcd 없음). reclaim `Delete` |
| L4 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; `get scheduledbackups`; 클러스터 `status.conditions`; `logs postgres-main-1` | `Backup` 객체 2개, 둘 다 멈춘 뒤 `failed`(2.2 참고). `ContinuousArchiving=False`가 2026-10-04T07:19:43Z부터 계속되며 `AccessDenied ... CreateBucket`. `ScheduledBackup` `0 0 2 * * *`, 마지막 예약 2026-10-06T02:00Z |
| L5 | `kubectl -n streaming get kafka`, `kafkanodepool` | 노드 3개 `[controller, broker]`. Warning `KafkaMinInsyncReplicas`. 설정 RF 1 |
| L6 | API 서버 프록시를 통한 Flink REST (GET) | HA/체크포인트 디렉터리 키 없음 |

### 2.4 2026-12-01 갱신: 백업 동작, 복원 시연 (D-DR-1)

2.2절과 2.3절은 2026-10-07의 클러스터를 기록한다. 클러스터는 2026-11-27에 다시 만들어졌고 PostgreSQL 백업 경로는
이제 동작한다. 별도 표시가 없으면 라이브 읽기 전용 확인이다.

| # | 사실 | 근거 |
|---|---|---|
| U1 | `postgres-main`: 매일 02:00 UTC 베이스 백업 4건 완료(2026-11-28~2026-12-01, 각 15–38초), `ContinuousArchiving=True`(2026-11-27T12:20Z부터), `LastBackupSucceeded=True`, `firstRecoverabilityPoint` 2026-11-28T02:00:15Z, `archive_timeout` 5분, 마지막 아카이브 WAL 2026-12-01T05:10:30Z | `kubectl -n database get cluster postgres-main -o json`, `get backup.postgresql.cnpg.io`, `pg_stat_archiver` |
| U2 | 데이터 크기: 애플리케이션 DB 7개, 각 8–30 MB(shop 8 MB) | `pg_database_size` |
| U3 | **복원 훈련 4회 중 4회 통과**(`tests/34-postgres-restore-verify.sh`, 2026-12-01 05:16–05:34 UTC): 네임스페이스 `beluga-restore-drill`의 일회용 Cluster를 `worker-3`에서 오브젝트 스토어(베이스 백업 + 아카이브 WAL)로부터 복구했고, DB 7개의 모든 테이블이 있었다(beluga_meta 71, keycloak 100, lakekeeper 47, openfga 6, openmetadata 176, shop 3, superset 53). 이후 볼륨과 함께 삭제했다. 복원 시간 51 / 51 / 41 / 51초 | `scratchpad/restore-drill/run-1.log`~`run-4.log`(세션 스크래치패드, 저장소 밖) |
| U3a | 비교하는 것: DB별 테이블 존재(행 수는 라이브 원본에서 계속 바뀌므로 비교하지 않음), `shop.orders`가 비어 있지 않고 원본에서 이미 아카이브된 최신 쓰기까지 도달함(`updated_at`은 트랜잭션 시작 시각이라 60초 허용), 복구 지점 이전에 만들어진 `shop.customers`의 정확한 행 수(삽입 전용 테이블, 4번째 실행에서 양쪽 100). 1–3번째 실행은 첫 버전 테스트(존재, shop 비어 있지 않음, 최신 행 기준 지연)를 썼다 | `run-4.log` |
| U4 | 복구 지점 근거(4번째 실행): 시작 시 마지막 아카이브 WAL이 144초 전, 현재 세그먼트보다 1개 뒤, 복원된 최신 쓰기는 시작 147초 전. 1–3번째 실행은 최신 행 기준 55 / 126 / 190초를 보고했다. 1분 간격 실행에서 늘어나는 것은 WAL이 최대 `archive_timeout`(5분)마다 아카이브되는 것과 맞다 | `run-1.log`~`run-4.log` |
| U5 | **다루지 않은 것:** 백업과 원본이 여전히 한 노드의 SeaweedFS 인스턴스 하나를 공유한다(`worker-2`에 PostgreSQL PV와 SeaweedFS가 함께 있다). 노드나 디스크를 잃으면 둘 다 잃는다(**노드/디스크 부분은 D-DR-2, 2.5에서 다룸**). 복원은 같은 클러스터에서 했고 클린 클러스터가 아니다. 특정 시점 복구 목표는 시험하지 않았다 | `kubectl get pv`, 파드 배치 |
| U6 | `platform-system/manager-db`(CNPG, Manager DB)에는 **backup 섹션도 ScheduledBackup도 없어** 복구 지점이 없다 | `kubectl -n platform-system get cluster manager-db -o json`, `get scheduledbackup -A` |
| U7 | CNPG 1.30은 적용 시 경고한다: "Native support for Barman Cloud backups and recovery is deprecated and will be completely removed in CloudNativePG 1.31.0. Found usage in: spec.externalClusters.0.barmanObjectStore". 훈련과 `postgres-main` 둘 다 이를 쓴다(T3가 다음 CNPG 업그레이드의 선행 조건이 된다) | admission 경고, `run-1.log`와 `run-4.log`에 저장 |
| U8 | 훈련은 읽기·쓰기 백업 자격 증명(`postgres-backup-service`)을 복사한다. 저장소에 `beluga-postgres-backups`용 읽기 전용 S3 식별자가 없기 때문이다. 복원 대상에는 `backup` 섹션이 없어 쓰지 않는다. 읽기 전용 식별자는 후속 작업 T9 | `01-seaweedfs.yaml` 식별자 |

복구 파드가 백업 버킷을 읽어야 하므로, 차트는 훈련 네임스페이스와 클러스터 라벨에만 SeaweedFS ingress를 하나
허용한다(`seaweedfs-restore-drill-ingress`, S3 포트, 토글 `cnpg.restoreDrill.enabled`).

### 2.5 2026-12-01 갱신: 백업의 노드 밖 사본 (D-DR-2, D4 결정)

**결정 D4(소유자, 2026-12-01, 권장안):** PostgreSQL 백업 버킷을 클러스터 안의 다른 노드에 계속 따라가는 사본으로
둔다. U5의 노드/디스크 부분을 닫는다. 클러스터 밖 백업은 아니다.

비교한 선택지:

| 선택지 | 내용 | 비용 | 위험과 한계 |
|---|---|---|---|
| (a) 복사 작업 | 버킷을 다른 노드의 저장소로 미러링하는 CronJob(두 S3 엔드포인트 사이 `rclone`/`mc mirror`) | 새 이미지(새 컴포넌트: digest, VERSIONS, 라이선스, NOTICE) **와** 어차피 두 번째 S3 엔드포인트가 필요하다. 매 실행마다 전체 목록 조회 | RPO가 스케줄 간격(분~시간)이다. 주 S3 읽기 권한이 필요한데 지금은 읽기/쓰기 백업 식별자뿐이다(읽기 전용 없음, T9). 대상 쓰기 권한도 필요하다 |
| **(b) SeaweedFS 팔로워(선택)** | 다른 노드에 작은 두 번째 SeaweedFS(master + volume + filer, S3 게이트웨이 없음)와 백업 버킷 경로만 따르는 `weed filer.sync -isActivePassive` 팔로워 하나 | 새 컴포넌트 없음(이미 고정된 SeaweedFS 이미지). 메모리 요청 256Mi + 32Mi. 디스크는 버킷 크기 정도(2026-12-01 약 0.7 GB) | 연속(수 초 지연). filer끼리 통신하므로 **S3 자격증명이 전혀 없다**. 삭제가 전파된다(보존 정책뿐 아니라 실수도). 여전히 클러스터 안이다. 사본에는 S3 엔드포인트가 없어 복원에 되돌려 복사하는 단계가 필요하다 |
| (c) 외부 저장소 또는 호스트 경로 | 클러스터 밖 S3 버킷, 또는 다른 노드의 `hostPath` | 소유자가 제공할 엔드포인트, 자격증명, egress 규칙이 필요하다(외부 변경). `hostPath`는 특권 마운트가 필요하고 여전히 한 노드에 묶인다 | 분리가 가장 강하다(클러스터 손실에도 남는다). 다만 외부/자격증명 변경이라 별도 승인 없이 하지 않는다 |

(b)를 고른 이유: 템플릿 파일 하나와 values 블록 하나다. 롤백은 `seaweedfs.backupCopy.enabled: false`다. 새로
라이선스를 검토하거나 고정할 것이 없다. 팔로워가 S3 식별자를 쓰지 않으므로 최소 권한이 지켜진다.

실행되는 것(`templates/01b-seaweedfs-backup-copy.yaml`, 값 `seaweedfs.backupCopy`):

- StatefulSet `storage/seaweedfs-backup-copy`: `weed server -filer`, 5Gi `local-path` 볼륨, 주 SeaweedFS와 같은
  D-FSYNC-4 init 컨테이너(공유 템플릿 `_seaweedfs-sync.tpl`). 주 SeaweedFS 파드와 모든 `postgres-main` 파드에 대한
  **required** anti-affinity, 그리고 컨트롤 플레인 노드 회피(D-GOV-NODE-1 패턴). `local-path`는 첫 스케줄링 때 볼륨을
  묶으므로 그 뒤 사본은 그 노드에 머문다.
- Deployment `storage/seaweedfs-backup-sync`: 팔로워 하나(동시에 둘은 없다: `maxSurge: 0`)가 두 filer를 거쳐
  `weed filer.sync -isActivePassive -a.path=/buckets/beluga-postgres-backups -b.path=<같음>`을 실행한다. 체크포인트를
  사본 filer에 두므로 재시작하면 이어서 한다. 새 팔로워는 주 filer의 메타데이터 로그를 재생하며, 이 로그는 버킷 생성일
  (2026-11-27)까지 거슬러 올라가므로 기존 백업도 복사된다.
- NetworkPolicy: 팔로워는 두 filer의 HTTP와 gRPC 포트(8888/18888)에만 나갈 수 있다. 사본은 팔로워만 받는다. 주
  SeaweedFS는 기존 규칙에 더해 그 두 포트로 팔로워를 받는다.
- 모니터링: 두 파드 모두 `ContainerRestartingFrequently` 허용 목록에 있다(팔로워가 반복 재시작하면 사본이 뒤처진다).
  재시작 없이 멈춘 팔로워(영원히 재시도한다)는 `BackupCopySyncStalled`(D-ALERT-33, 2026-12-02)가 따라가는 경로별로
  잡는다(라벨 `backup_path`. filer.sync 컨테이너마다 `metricsPort` + i에서 자기 `SeaweedFS_filerSync_sync_offset`를 낸다):
  지연 15분 초과가 10분 지속되거나 오프셋이 아예 없을 때. `tests/35`는 필요할 때 돌리는 신선도·내용 확인이다.
- `BackupCopySyncStalled`가 울리면: `kubectl -n storage logs deploy/seaweedfs-backup-sync -c <컨테이너> --tail=100`
  (`/buckets/beluga-postgres-backups`는 `filer-sync`, 추가 경로는 `filer-sync-<버킷>`. 반복 오류에 filer나
  청크가 나온다), `seaweedfs-0`과 `seaweedfs-backup-copy-0`이 Ready인지 확인한다. 재시작
  (`kubectl -n storage rollout restart deploy/seaweedfs-backup-sync`)하면 체크포인트에서 이어간다. 그다음 `tests/35`를 돌린다.
- **이 경보가 보지 못하는 것: 버려진 이벤트.** 경보는 팔로워가 수신을 멈춘 경우(예: 사본 filer 다운)만 본다.
  SeaweedFS 4.41은 쓰기에 실패한 이벤트 하나를 6초 동안 재시도하고 로그를 남긴 뒤
  (`process ...: holding sync offset at ... so this event is replayed on restart`) 건너뛴다. 저장된 오프셋은 가장 오래된
  실패에 머물러 다음 재시작 때 재생된다. 팔로워가 따라잡은 동안에는 filer의 5초 heartbeat가
  `SeaweedFS_filerSync_sync_offset`을 현재 시각으로 유지하므로 경보는 조용하다. 따라서 사본 쪽 볼륨 슬롯 고갈
  (`volumeMax: 16`, "no free volumes")이나 청크 읽기 실패는 WAL·백업 파일을 소리 없이 건너뛴다. 사본 디스크가 차는 것은
  `DataFilesystemLow`(PVC 통계)가 잡지만 슬롯 고갈은 어떤 경보도 잡지 않는다. 이런 누락은 `tests/35`(없거나 다른 객체)와
  팔로워 로그의 `ERROR`/`holding sync offset` 줄로만 찾는다. 원인을 고친 뒤 팔로워를 재시작해 재생한다.

메커니즘 증명(스크래치, 2026-12-01, 일회용 SeaweedFS 4.41 서버 둘): 팔로워 시작 전에 쓴 오브젝트가 재생되었고, 이후
쓰기를 따라갔고, 다른 버킷은 복사되지 않았고, 삭제가 전파되었고, 재시작한 팔로워가 체크포인트에서 이어서 MD5가 같았다.

사본이 있을 때의 복구 목표(학습 프로필, 4.2a에 추가):

| 손실 | RPO | RTO |
|---|---|---|
| `postgres-main`만(백업 온전) | 변화 없음: <= 15분, 약 5분(4.2a) | 변화 없음: <= 20분, 실측 1분 미만 |
| `postgres-main`**과** 주 SeaweedFS를 함께 가진 노드(현재 `worker-2`) | WAL 아카이브 지연(<= `archive_timeout` 5분) + 팔로워 지연(수 초, `tests/35`는 300초 허용): 기준선 **<= 15분** 유지 | 주 SeaweedFS 재구축, 버킷 되돌려 복사, 그다음 4.2a 복원. **측정하지 않았다.** 현재 크기(약 0.7 GB)로는 수 분으로 예상하며 20분 기준선 안이지만 증명되지 않았다 |
| 사본을 가진 노드 | 손실 없음(주는 온전). 사본은 새 노드에서 메타데이터 로그로 다시 만들어진다 | — |
| 클러스터 전체, 또는 백업의 의도적 삭제 | **다루지 않는다**(삭제가 전파된다. 선택지 (c)나 오브젝트 버전 관리가 필요하다) | — |

검증:

- `tests/test_seaweedfs_backup_copy.py`(`make validate` 포함, 렌더 전용): 배치 조건, 팔로워 명령 전체, 공유 init
  컨테이너, NetworkPolicy 포트, 하드닝, `enabled: false`이면 아무것도 렌더하지 않음, 잘못된 경로는 렌더 실패.
- `tests/35-postgres-backup-copy-verify.sh`(라이브, 읽기 전용, `tests/run-all.sh` 포함, 비활성화 시 건너뜀): 두
  워크로드 준비 완료. 사본이 주 SeaweedFS·`postgres-main`과 다른 노드이고 컨트롤 플레인이 아님. 주에서
  `COPY_LAG_MAX_SECONDS`(300)보다 오래된 모든 오브젝트가 사본에 같은 크기·MD5로 있음(신선도). 가장 오래된 베이스
  백업의 가장 큰 파일을 양쪽에서 스트리밍한 MD5가 같음(바이트 복원 가능성). 목록 순회와 MD5 단계는 2026-12-01 라이브
  주 SeaweedFS에 읽기 전용으로 예행했다. 사본 자체는 이 변경이 동기화되기 전까지 라이브에 없다.

사본에서 복원(절차, **실행하지 않음**, 후속 T10):

1. `seaweedfs.backupCopy.enabled: true`를 유지한다(끄면 사본이 받는 유일한 파드인 팔로워가 사라진다).
   **주 SeaweedFS가 일부만 살아 있으면**(filer가 아직 응답하면) 팔로워부터 멈춘다
   (`kubectl -n storage scale deploy/seaweedfs-backup-sync --replicas=0`, 그리고 다시 늘어나지 않게 `beluga-root`, 이어서
   `beluga-data`의 ArgoCD 자동 동기화를 잠시 멈춘다. `beluga-data`만 멈추면 `beluga-root`의 selfHeal이 자동 동기화를
   되살린다. 명령은 [네트워크 정책 런북](runbooks/database-network-policy-ko.md) 참고). 삭제가 전파되므로 옛 주에서 버킷을 지웠다 다시 만들거나 정리하면 사본이 지워진다.
2. 옛 주의 노드가 죽었으면 그 `local-path` PVC를 먼저 지운다(`kubectl -n storage delete pvc
   seaweedfs-data-seaweedfs-0 --wait=false`. 그렇지 않으면 pvc-protection finalizer에 막혀 기다린다. 이어서 Terminating,
   Running, Unknown 중 어느 상태든 `seaweedfs-0` 파드도 지운다. 노드가 정말 죽었는지 먼저 확인한다(아니면 `seaweedfs-0` 파드가 둘 뜰 수 있다). 죽은 노드에서는 kubelet이 삭제를 확인하지 않으므로
   `kubectl -n storage delete pod seaweedfs-0 --force --grace-period=0`을 쓰고, 그 파드가 없어질 때까지 PVC는 Terminating에
   머문다). PV가 죽은 노드에 묶여 있어 클레임이 없어지기 전에는 StatefulSet이 다른 노드에서 뜰 수 없다. 그다음 StatefulSet 컨트롤러가 살아 있는 노드에 주 SeaweedFS를
   다시 만든다(자동 동기화 여부와 무관). `postgres-backup-bucket` Sync 훅(02a)은 ArgoCD가 sync를 실행할 때만 빈 버킷을
   다시 만들므로 `argocd app sync beluga-data`를 실행한다. 1단계에서 자동 동기화를 멈췄다면 이 sync가 팔로워도 레플리카
   1로 되살린다. 3단계에 어차피 그 파드가 필요하므로 되돌려 복사하는 동안 정방향 팔로워가 돈다. 새 주에는 재생할 삭제
   이벤트가 없지만 실행해 보지 않았다(T10).
3. 팔로워 파드에서 역할을 뒤집어 되돌려 복사하고, `tests/35` 비교가 통과하면 멈춘다:
   `kubectl -n storage exec deploy/seaweedfs-backup-sync -c filer-sync -- weed filer.sync -isActivePassive
   -a=seaweedfs-backup-copy:8888 -b=seaweedfs-admin:8888 -a.path=/buckets/beluga-postgres-backups
   -b.path=/buckets/beluga-postgres-backups -a.filerProxy -b.filerProxy`. 실행 중인 정방향 팔로워가 이 오브젝트를
   사본에 다시 보내는지(같은 내용이라 무해)는 확인하지 않았다.
4. `tests/34`처럼 주 오브젝트 스토어에서 `postgres-main`을 복구한다(`bootstrap.recovery`).
5. 1단계에서 자동 동기화를 멈췄다면 `beluga-data`, 이어서 `beluga-root`의 자동 동기화를 다시 켠다(명령은 1단계에 연결한
   런북).

여기서 다루지 않는 것: 클러스터 밖 사본과 삭제 보호(위). 읽기 전용 S3 식별자(T9, 그대로: 팔로워는 필요 없다).
`manager-db` 백업(T8): 생기거나 Barman Cloud Plugin 전환(T3)이 버킷이나 경로를 바꾸면 `seaweedfs.backupCopy.path`도
따라가야 한다(manager-db: D-BCP-4로 완료, 2.6 참고). 단일 노드 클러스터(Colima)는 사본을 배치할 수 없으므로 `seaweedfs.backupCopy.enabled: false`로 둔다.

### 2.6 2026-12-01/03 갱신: Barman Cloud Plugin, manager-db·postgres-main 백업 (D-BCP-1..6)

오너가 2026-12-01에 권장안을 승인했다. 이제 저장소는 부트스트랩으로 CloudNativePG Barman Cloud Plugin v0.16.0을
설치하고(D-BCP-1), 그것으로 `manager-db`를 전용 버킷 `beluga-manager-db-backups`에 버킷 한정 전용 identity로
백업한다. 매일 02:30, 보존 30일, WAL 아카이빙(D-BCP-2, 동기화되면 U6을 해소). `postgres-main`은 당분간 in-tree
Barman Cloud를 유지하고, 이전은 [runbooks/cnpg-barman-cloud-plugin-ko.md](runbooks/cnpg-barman-cloud-plugin-ko.md)의
절차로 별도 변경에서 한다(D-BCP-3). 현재 증거는 정적·렌더 테스트와 라이브 API 대상 server-side dry run뿐이다.
동기화한 것이 없으므로 런북의 머지 후 확인이 통과할 때까지 라이브 클러스터에서 U6은 여전히 참이다.

D-BCP-4: 노드 밖 사본(2.5)이 `/buckets/beluga-manager-db-backups`도 따라간다. 4.41의 `weed filer.sync`는 프로세스당
`-a.path`/`-b.path` 하나만 받고 체크포인트를 경로별로 저장하므로, follower 파드에 같은 플래그·정책·단일 writer 보장을 갖는
두 번째 컨테이너(`filer-sync-beluga-manager-db-backups`, 값 `seaweedfs.backupCopy.extraPaths`)를 둔다. `tests/35`는 따라가는
모든 버킷을 비교하며, 아직 백업이 없는 추가 버킷은 보고하고 건너뛴다. D-BCP-3 이전은 postgres-main 버킷을 유지하므로
`seaweedfs.backupCopy.path`는 바뀌지 않는다.

2026-12-02부터 라이브(2026-12-03 확인): manager-db는 `ContinuousArchiving=True`, `LastBackupSucceeded=True`이고 첫 플러그인
Backup이 14:05:08Z에 완료되어(ObjectStore 복구 창이 그 시점부터) U6이 해소됐다. follower는 컨테이너 둘을 실행한다.

D-BCP-3(2026-12-03, 오너 승인. **저장소 한정, 라이브 미반영**): 이제 `postgres-main`도 플러그인으로 백업한다. 차트는
ObjectStore `database/postgres-main-backups`를 기존 in-tree 설정과 필드 단위로 같게(같은 버킷, 엔드포인트, 자격 증명
Secret, gzip, 보존 30일) 선언하고, Cluster는 플러그인을 WAL 아카이버로 두며 in-tree가 암묵적으로 쓰던 이름
`serverName: postgres-main`을 명시한다. 그래서 기존 베이스 백업과 WAL 아카이브가 한 카탈로그로 남는다. `spec.backup`은
없어졌고 ScheduledBackup은 `method: plugin`이다. 동기화는 postgres-main을 한 번 재시작한다(사이드카 주입, 연결 거부 추정
30초~4분, 미측정). 그동안 쓰인 WAL은 `pg_wal`에서 기다렸다가 같은 곳으로 아카이브되므로 구멍이 없다. 경보는 그대로
작동한다(`cnpg_collector_pg_wal*`은 인스턴스 매니저가 낸다. manager-db에서 라이브 확인). D-BCP-6: `tests/34`가 플러그인
ObjectStore에서 복원하고(롤백 대비 in-tree도 유지) `RESTORE_SOURCE=platform-system/manager-db`를 받으므로, 실행하면 T8의
훈련 부분이 닫힌다. 증거: 렌더·단위 테스트, `check-postgres-backup-config.py`, Cluster·ObjectStore·ScheduledBackup과 훈련이
만드는 객체의 라이브 API 대상 server-side dry run(`--field-manager=argocd-controller`). CNPG deprecation 경고는 옛
매니페스트에서만 나온다. 중단, 머지 후 확인, 롤백:
[runbooks/cnpg-barman-cloud-plugin-ko.md](runbooks/cnpg-barman-cloud-plugin-ko.md#d-bcp-3-postgres-main-이전-구현-라이브-미반영).

2026-12-03부터 라이브(#536, #538): 동기화는 postgres-main을 한 번 재시작했다(사이드카 이미지 pull 35초 포함 약 3분 40초).
전환 전후로 WAL 아카이브는 끊기지 않았고, 수동 플러그인 Backup이 완료됐으며, `postgres-main`의 ObjectStore 복구 창은
옛 in-tree 베이스 백업과 새 백업을 함께 포함한다(한 카탈로그). 2026-12-03 `RESTORE_DRILL=1 tests/34`가 두 플러그인
ObjectStore 모두에 대해 `worker-3`에서 통과했다: `database/postgres-main`은 61초에 복원(T0 시점 마지막 아카이브 WAL 136초 전,
데이터베이스 7개, `shop` 데이터 검사 통과), `platform-system/manager-db`는 62초에 복원(스키마·아카이브 검사. `shop` 데이터
없음). 이로써 T8의 훈련 부분이 닫힌다. manager-db의 마지막 아카이브 WAL은 T0 시점 약 10시간 전이었다. 이는 노출이 아니라 유휴
상태를 뜻한다: `archive_timeout` 5분(CNPG 기본값, 라이브 확인)이면 PostgreSQL은 쓰기가 있은 뒤 5분 안에 세그먼트를
전환해 아카이브하고 쓰기가 없을 때만 전환을 건너뛰므로, manager-db의 RPO도 postgres-main과 같은 5분 한도다.

---

## 3. 인수 기준 대비 공백

| 기준 | 상태 | 공백 |
|---|---|---|
| RPO/RTO 문서화 | **일부 완료(2026-12-01)** | 학습 프로필의 PostgreSQL 기준선을 측정해 기록했다(4.2a). 다른 계층과 프로덕션 프로필은 남아 있다 |
| 프로덕션 프로필에 의도하지 않은 단일 인스턴스 핵심 데이터스토어 없음 | **Open** | 프로덕션 스타일 HA values가 없다. 모든 데이터스토어가 인스턴스 하나다(2.1) |
| PostgreSQL 페일오버 시연 | **Open** | `instances: 1`이므로 페일오버가 불가능하다 |
| 대상이 될 수 있는 브로커를 잃어도 Kafka 유지 | **Open** | 브로커는 3개지만 RF가 1이다. 브로커 하나를 잃으면 그 파티션을 쓸 수 없게 되고, 브로커 0과 2가 2026-10-07에는 노드를 공유해(L3) 노드 하나를 잃으면 컨트롤러/브로커 3개 중 2개가 사라졌다. 2026-12-19에는 브로커가 노드당 하나였지만 이를 강제하는 것은 없다([kafka-broker-loss-ko](runbooks/kafka-broker-loss-ko.md)) |
| 클린 클러스터에서 백업/복원 | **일부 완료(2026-12-01)** | 같은 클러스터에서 오브젝트 스토어로부터 PostgreSQL 복원을 시연했다(U3). 백업의 노드 밖 사본이 있다(D-DR-2, 2.5, 사본에서의 복원은 실행하지 않음). 클린 클러스터 재구축과 클러스터 밖 대상은 남아 있다(`manager-db` 백업 U6은 2026-12-02부터 라이브) |
| 반복 가능한 복구 검증 | **PostgreSQL 완료(2026-12-01)** | `tests/34-postgres-restore-verify.sh`(U3). 다른 데이터 저장소는 남아 있다 |

---

## 4. 제안 (모두 **Proposed**)

### 4.1 두 가지 프로필

현재 구성은 **학습 프로필**로 유지한다(HA 없음, 문서화된 RPO는 "best effort"). **프로덕션 스타일 HA 프로필**을 Helm values 레이어로 추가한다(메커니즘과 파일 이름은 환경 프로필 제안을 따른다). 노트북에서 필수여서는 안 된다.

### 4.2 RPO/RTO 및 가용성 선택지 (**Owner decision**)

수치 목표에 대한 **No official recommendation** 이 있으며, 목표는 업무상 필요에 따른다. 계층별 선택지:

| 계층 | 저장소 | 선택지 A (학습) | 선택지 B (HA 프로필) | 근거 |
|---|---|---|---|---|
| T1 관계형 | PostgreSQL (shop, `beluga_meta`, Keycloak/Lakekeeper/Airflow/OpenFGA/Superset 메타데이터) | RPO = 마지막 성공 백업(매일), RTO = 수동 복원 | RPO는 WAL 아카이브 간격 수준, RTO = 자동 페일오버 | CNPG는 WAL 아카이빙으로 리전 간에도 기본 제공 RPO <= 5분을 명시한다 [S1]. 페일오버는 기본적으로 즉시(`failoverDelay` 0)이며 RTO/RPO에 영향을 줄 수 있다 [S2]. 둘 다 베이스 백업이 존재한 뒤에만 성립한다(L4) |
| T2 이벤트 로그 | Kafka | RPO = 복제되지 않은 데이터는 손실될 수 있음 | 확인응답된 쓰기에 대해 RPO 0(`acks=all`, RF 3, `min.insync.replicas` 2) | Kafka 문서의 내구성 패턴: RF 3, min ISR 2, `acks=all` [S3]; 단 [S3]는 Kafka **4.1** 페이지이고 배포 버전은 4.3.2이다([`VERSIONS.md:28`](../VERSIONS.md#L28)). 채택 전에 4.3 페이지의 문구를 확인한다 |
| T3 레이크 데이터 | SeaweedFS (Iceberg 파일, 백업 대상) | 단일 사본 | 복제된 볼륨 또는 외부 S2 대상 | 고정된 SeaweedFS 버전의 복제 모드는 이 레인에서 **확인하지 않았다** |
| T4 처리 상태 | Flink 잡 | Kafka 오프셋에서 재구축 | Kubernetes HA + 내구성 스토리지의 체크포인트/세이브포인트 디렉터리 | Flink: HA가 없으면 JobManager 장애가 실행 중인 프로그램을 실패시킨다. HA는 JobGraph와 완료된 체크포인트를 영속화한다 [S4] |
| T5 컨트롤/ID | ArgoCD, Keycloak, OpenLDAP, APISIX, Lakekeeper | Git + DB에서 복원 | 컴포넌트가 지원하는 경우 레플리카 2개 이상 | 컴포넌트별 지원 여부는 **확인하지 않았다** |

### 4.2a 학습 프로필 PostgreSQL 기준선 (2026-12-01 실측, D-DR-1)

D1 권고(학습 프로필은 선택지 A)에 따라, 측정값을 복원 훈련이 강제하는 기준선으로 삼는다. 프로덕션 약속은 아니다.

| 항목 | 기준선 | 강제 수단 | 근거 |
|---|---|---|---|
| RPO(원본 전체 손실, 백업은 온전할 때 잃는 쓰기) | 15분 이하, 예상 약 5분 | 원본에 마지막 아카이브 WAL보다 새 쓰기가 있는데 그 WAL이 `RPO_MAX_SECONDS`(900)보다 오래됐거나, 아카이브가 세그먼트 1개보다 더 뒤처지면 `tests/34` 실패 | `archive_timeout` 5분, 측정 아카이브 경과 144초(U4) |
| RTO(오브젝트 스토어에서 복원해 새 클러스터가 정상이 될 때까지) | 20분 이하, 측정 1분 미만 | `tests/34`의 `RESTORE_TIMEOUT_SECONDS`(1200) | DB당 8–30 MB에서 4회 41–51초 측정(U3). 데이터 크기와 마지막 베이스 백업 이후 WAL에 따라 늘어난다 |
| 감지와 전환 | 포함하지 않음 | — | 훈련은 새 클러스터로 복원한다. 클라이언트를 새 클러스터로 돌리는 것은 수동이며 측정하지 않았다 |

프로덕션 프로필에는 최소한 다음이 필요하다: 페일오버를 위한 동기 복제와 `instances: 3`(RTO 수 초, T5), 원본 장애 도메인
밖의 백업 대상(D4, U5), `manager-db` 백업(U6), CNPG 1.31 전의 Barman Cloud Plugin 전환(T3, U7).

### 4.3 HA 프로필 내용 (바뀌어야 하는 것. 여기서는 아무것도 하지 않음)

| 컴포넌트 | 제안 설정 | 비고 |
|---|---|---|
| CNPG | `instances` 2 또는 3, 노드 간 anti-affinity, 장애 도메인 밖의 백업 대상 | 인스턴스 수: **no official recommendation** 을 찾지 못함. 소유자가 비용에 따라 선택 |
| Kafka | offsets/transaction/기본 토픽의 RF 3, transaction min ISR 2, `min.insync.replicas` 2. 브로커를 노드 간에 분산(현재 둘이 `worker-3`을 공유). RF를 명시한 `KafkaTopic` | 브로커 3개 이상 필요(충족). 컨트롤러 쿼럼 산술은 여기서 공식 문서로 **확인하지 않았다** |
| SeaweedFS | 복제 또는 다중 인스턴스 토폴로지 | 먼저 버전별 문서를 읽어야 함 |
| Trino | 이 프로필에서는 워커를 기본으로 활성화. 두 번째 코디네이터가 검증되기 전까지 단일 코디네이터 파드는 알려진 SPOF로 남음 | 미검증 |
| Flink | `high-availability.type` kubernetes와 `high-availability.storageDir`. 체크포인트 디렉터리는 S2에 둠 [S4] | `last-state`/`savepoint` 업그레이드를 가능하게 함 [S5] |
| 컨트롤 플레인 | 서버 노드 3개(HA k3s) 또는 SPOF 수용 | k3s HA 모드는 여기서 **확인하지 않았다** |
| 스토리지 | 노드에 고정된 `local-path`는 노드 손실을 견딜 수 없음. 복제되는 스토리지 클래스 또는 애플리케이션 수준 복제 | 소유자 결정 |

### 4.4 백업 및 복원

1. 실패하는 백업을 먼저 고치고(T1), 그다음 복구 지점을 확인한다.
2. 백업 대상을 주 장애 도메인 밖에 둔다(두 번째 S3 엔드포인트 또는 클러스터 외부). 현재는 SeaweedFS 노드를 잃으면 주 데이터와 백업이 함께 사라지기 때문이다(2.2).
3. 복원 모델: CNPG 복구는 `bootstrap.recovery`로부터 **새** 클러스터를 만들며, 선택적으로 `targetTime`까지 복구한다 [S6]. 제자리(in-place) 복구가 아니다.
4. Kubernetes 리소스: 선언된 상태의 백업은 Git이다. 생성된 자격 증명은 Git에 없으므로 DR 설계에는 시크릿 에스크로 또는 재생성 정책이 필요하다(**Owner decision**. ADR-0002가 무작위 부트스트랩 생성을 문서화한다).
5. Kafka/Iceberg 데이터: 백업 방식이 정의되지 않았다. Kafka를 재생 가능한 소스(CDC 재스냅샷)로 볼지, MirrorMaker/백업이 필요한지 결정한다.
6. DR 런북 `docs/runbooks/disaster-recovery.md`: 순서 = 컨트롤 플레인, ArgoCD + 시크릿, CNPG 복원, SeaweedFS, Kafka, Lakekeeper 카탈로그, Flink 재제출, 검증.

---

## 5. 검증 및 테스트 아이디어

| 테스트 | 인수 신호 |
|---|---|
| 백업 최신성 프로브 (읽기 전용) | 마지막 성공 백업이 없거나 선택한 RPO보다 오래되면 0이 아닌 값으로 종료: 플러그인 클러스터는 ObjectStore `status.serverRecoveryWindow.<server>.lastSuccessfulBackupTime`(D-BCP-3, Cluster 필드는 비어 있음), in-tree는 Cluster `status.lastSuccessfulBackup` |
| 복원 훈련 `tests/34-postgres-restore-verify.sh` (랩, **2026-12-01 구현**) | 명시 활성화 `RESTORE_DRILL=1`. 오브젝트 스토어에서 스크래치 네임스페이스로 복구. U3a의 확인 항목, 복구 지점과 복원 시간이 4.2a 기준선 안. 워커 노드가 필요하다(단일 노드 Colima 불가) |
| PostgreSQL 페일오버 (HA 프로필) | 프라이머리 파드를 삭제. 레플리카가 승격됨. 측정된 중단 시간을 RTO 증적으로 기록 |
| Kafka 브로커 손실 (HA 프로필) | 브로커 하나를 중지. `acks=all`로 생산과 소비가 여전히 성공 |
| Flink JobManager 손실 (HA 프로필) | 재제출 없이 마지막 체크포인트에서 잡이 재개됨 |
| 클린 클러스터 DR | Git과 복원된 자격 증명, CNPG 백업으로 재구축한 뒤 `tests/run-all.sh` |

훈련은 리허설 클러스터에서만 실행하며, 여기서는 어느 것도 실행하지 않았다.

---

## 6. 남은 소유자 결정

| # | 결정 | 권고 (근거) |
|---|---|---|
| D1 | 계층별 RPO/RTO | 학습 프로필은 선택지 A로 시작하고, D2가 정해지면 선택지 B를 프로덕션 목표로 작성 |
| D2 | 요구 가용성(계획 시간, 단일 사이트 vs 다중 사이트) | 단일 사이트 먼저. 공식 수치 권고 없음 |
| D3 | PostgreSQL 인스턴스 수(2 vs 3) | 3이면 하나를 재구축하는 동안에도 레플리카가 있음. 용량과 대조해 확인 |
| D4 | 백업 대상 위치 | **2026-12-01 결정(D-DR-2, 2.5):** 클러스터 안 다른 노드에 계속 따라가는 사본. 클러스터 밖 대상은 열려 있다 |
| D5 | 자격 증명 에스크로 vs 재생성 | 루트 자격 증명 시크릿을 에스크로. 재생성하면 복원된 DB 롤이 깨짐(추론, 훈련에서 테스트) |
| D6 | Kafka를 재생 가능한 소스로 볼지 백업되는 저장소로 볼지 | CDC는 재생 가능으로, 재생 불가능한 토픽만 백업 |
| D7 | HA 컨트롤 플레인 | 보류. 수용된 위험으로 문서화 |

---

## 7. 후속 구현 작업 (순서대로, 작게)

| # | 작업 | 인수 테스트 아이디어 |
|---|---|---|
| T1 | 멈추는 CNPG 백업과 실패하는 WAL 아카이빙을 진단하고 고친다. 진단 순서(읽기 전용 우선): (1) 버킷 `beluga-postgres-backups`가 존재하는가, 어떤 S3 식별자가 생성할 수 있는가; (2) `postgres-backup-s3-credential` Secret이 존재하고 키 쌍이 `postgres-backup-service` 식별자와 일치하는가(존재와 키 이름만 확인하고 값은 절대 읽지 않는다); (3) 네트워크 경로: `AccessDenied` 응답은 엔드포인트가 도달 가능하고 응답한다는 뜻이므로 원인일 가능성이 낮다(`database` 네임스페이스에는 NetworkPolicy가 없고, `storage`에는 `default-deny-all`, `allow-cluster-dns`, `seaweedfs-data-plane-restrict`가 있으며 그 영향은 검증하지 않았다); (4) SeaweedFS S3 엔드포인트 상태와 식별자 설정; (5) 베이스 백업이 실패하지 않고 멈추는 이유 | `completed` Backup, `ContinuousArchiving=True`, 설정된 `firstRecoverabilityPoint` — **2026-12-01 기준 충족(U1)**. 10월의 원인은 다시 조사하지 않았다 |
| T2 | `scripts/ops/`에 읽기 전용 백업 최신성 검사를 추가한다 | 현재 상태에서 실패(L4) |
| T3 | 1.26부터 deprecated인 in-tree `barmanObjectStore`/`retentionPolicy` [S1]에서 Barman Cloud Plugin으로 이전한다(또는 유지하기로 한 Owner decision을 기록한다). `check-postgres-backup-config.py`도 갱신한다 — **1단계는 저장소에서 완료**(부트스트랩이 플러그인 설치, D-BCP-1). 2단계 `postgres-main`은 **2026-12-03부터 라이브**(D-BCP-3, #536, 검사기 갱신) | 새 메커니즘에서 정적 검사와 복구 드릴이 통과(**2026-12-03 충족**: 두 플러그인 ObjectStore에서 `RESTORE_DRILL=1 tests/34`, 2.6) |
| T4 | 복원 훈련 스크립트(스크래치 네임스페이스) — **2026-12-01 완료**(`tests/34`, D-DR-1) | 라이브 4회 중 4회 통과(U3) |
| T8 | `platform-system/manager-db` 백업(U6) — **2026-12-02부터 라이브**(D-BCP-2, 플러그인 ObjectStore + ScheduledBackup) | 완료된 Backup(**2026-12-02 라이브 충족**)과 그것을 대상으로 한 훈련: `tests/34`가 플러그인 ObjectStore에서 복원한다(`RESTORE_SOURCE=platform-system/manager-db`, D-BCP-6), **2026-12-03 라이브 통과**(62초, 2.6) |
| T9 | 복원 훈련용 읽기 전용 S3 식별자(U8) | 그것으로 복원하고 쓰기 시도는 거부됨 |
| T10 | 노드 밖 사본에서 복원 훈련(2.5): 재구축한 주 SeaweedFS로 되돌려 복사한 뒤 복구 | `tests/35`가 역방향으로 통과하고 `tests/34`가 복원함. 시간을 노드 손실 RTO로 기록 |
| T5 | CNPG와 Kafka용 HA values 레이어(RF 3, min ISR 2, anti-affinity) | `helm template`이 렌더링됨. 페일오버/브로커 손실 훈련 통과 |
| T6 | Flink HA와 체크포인트 디렉터리 | JobManager를 삭제해도 잡이 유지됨 |
| T7 | DR 런북과 시크릿 결정(D5) | 클린 클러스터 재구축 증적 |

---

## 출처

모두 2026-10-07에 접근했다.

| ID | 출처 |
|---|---|
| S1 | CloudNativePG 1.30 backup: https://cloudnative-pg.io/docs/1.30/backup |
| S2 | CloudNativePG 1.30 failover: https://cloudnative-pg.io/docs/1.30/failover |
| S3 | Apache Kafka 4.1 topic configs (`min.insync.replicas`): https://kafka.apache.org/41/configuration/topic-configs/ |
| S4 | Flink 1.20 HA overview: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/ha/overview/ |
| S5 | Flink Kubernetes Operator 1.15 job management: https://nightlies.apache.org/flink/flink-kubernetes-operator-docs-release-1.15/docs/custom-resource/job-management/ |
| S6 | CloudNativePG 1.30 recovery: https://cloudnative-pg.io/docs/1.30/recovery |

# SeaweedFS 복구 (객체 스토리지)

[English](seaweedfs-recovery.md) | 한국어

[이슈 #32](https://github.com/dasomel/beluga/issues/32) 복구 시나리오의 일부이며, 결과는
[dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록한다. **상태: 차트와 2026-12-19 읽기 전용 라이브 조회를 근거로 작성했다.
SeaweedFS 손실은 실행한 적이 없다.** 노드 밖 사본에서 PostgreSQL 백업을 되돌리는 것은 문서화된 절차이며 실행한 적이 없다
([ha-dr-objectives-ko](../ha-dr-objectives-ko.md)의 후속 T10). 각 단계는 관찰한 것인지 절차일 뿐인지 밝힌다.

## 무엇이 저장되고 무엇이 복사되는가

2026-12-19 라이브 조회(`weed shell`, `s3.bucket.list`, 읽기 전용):

| 버킷 | 크기 | 내용 | 다른 노드에 사본? |
|---|---|---|---|
| `beluga-lake` | 약 200 MB | Iceberg 테이블 데이터와 메타데이터, Flink 체크포인트와 HA 상태(`flink-system/`) | **없음** |
| `beluga-postgres-backups` | 약 89 MB | `postgres-main` 베이스 백업과 WAL | 있음, `seaweedfs-backup-sync`의 filer-sync 컨테이너 |
| `beluga-manager-db-backups` | 약 14 MB | `manager-db` 베이스 백업과 WAL | 있음, 두 번째 filer-sync 컨테이너 |
| `airflow-logs` | 약 46 KB | Airflow 태스크 로그 | **없음** |

| 구성 요소 | 위치(2026-12-19) |
|---|---|
| 주 `storage/seaweedfs-0`, 5Gi `local-path` PVC | worker-3 |
| 사본 `storage/seaweedfs-backup-copy-0`, 5Gi `local-path` PVC | worker-1 |
| follower `storage/seaweedfs-backup-sync` | worker-2 |

anti-affinity가 사본을 주 노드와 `postgres-main` 노드에서 떼어 놓는다. 주 SeaweedFS와 `postgres-main`은 같은 노드에 있을 수
있다: 2026-12-19의 노드 밖 확인(`tests/35`)에서는 둘이 worker-3에 있었다.

## 시나리오

| # | 장애 | 손실 | 상태 |
|---|---|---|---|
| A | 주 파드 재시작, 볼륨 유지 | 없음 | 재구축 이후 재시작 없음(파드 나이 21시간, 재시작 0); 훈련 아님 |
| B | 주 볼륨 또는 노드 손실 | `beluga-lake`(사본 없음)와 두 백업 버킷의 주 사본 | **실행하지 않음** |
| C | 사본 볼륨 또는 노드 손실 | 두 번째 사본만; 주는 영향 없음 | **실행하지 않음**; 알림 `BackupCopySyncStalled` |

## 상태 확인 (읽기 전용)

```bash
kubectl -n storage get pods -o wide                      # seaweedfs-0, seaweedfs-backup-copy-0 Ready, 서로 다른 노드
tests/35-postgres-backup-copy-verify.sh                  # 사본이 주와 일치(크기와 베이스 백업 MD5)
```

`tests/35`는 2026-12-19에 통과했다. [dr-exercise-log-ko](../dr-exercise-log-ko.md)의 행을 본다.

## B. 주 볼륨 또는 노드 손실

### 두 백업 버킷

사본에서의 복구는 [ha-dr-objectives-ko](../ha-dr-objectives-ko.md) 2.5절("사본에서 복구", **실행하지 않음**, T10)의 절차다:
주의 filer가 아직 응답하면 follower를 먼저 멈추고, 죽은 `local-path` 클레임을 지워 StatefulSet이 다른 곳에서 뜨게 하고,
`postgres-backup-bucket` 훅이 동기화 때 빈 버킷을 다시 만들게 한 다음, `weed filer.sync`의 역할을 뒤집어 `tests/35`가 일치할
때까지 되돌려 복사하고, `tests/34`로 PostgreSQL을 복구한다(2026-12-19 정상 주 기준 82초 측정). follower가 도는 동안 살아 있는
주에서 버킷을 지우거나 다시 만들면 사본에서도 지워진다. `manager-db-backups` 버킷은 자체 컨테이너가 복사하며, 문서의 되돌려 복사
명령이 이를 포함하는지는 확인하지 않았다.

### `beluga-lake` (Iceberg 데이터와 Flink 상태)

사본이 없으므로 버킷의 데이터는 볼륨과 함께 사라진다. 저장소와 이력 기준으로 다시 만들어지는 것:

| 데이터 | 재구성 원천 | 근거 |
|---|---|---|
| `orders`, `customers` 테이블 | CDC를 통한 PostgreSQL `shop` | 2026-08-25에 볼륨 없는 재시작 뒤 Iceberg 데이터를 잃었고 CDC 파이프라인 재가동으로 복구했다(`01-seaweedfs.yaml`의 차트 주석, [mistakes-log](../mistakes-log.md)); 원천 데이터베이스는 영향이 없었다 |
| `events_enriched` 등 클릭스트림 파생 테이블 | Kafka, 보존 기간 안에서만 | `events.clickstream`은 7일 보존; 생성기는 합성이라 그 이후는 재생할 수 없다 |
| Flink 체크포인트와 HA 핸들(`flink-system/`) | 복구 불가 | JobManager가 기동 때 읽는다; 핸들이 없으면 [flink-ha-broken-checkpoint-ko](flink-ha-broken-checkpoint-ko.md)처럼 crash-loop할 수 있다(그 런북에서의 추정이며 버킷 전체 손실에서 관찰하지 않음) |

미검증: Lakekeeper(메타데이터는 `lakekeeper` PostgreSQL 데이터베이스에 있고 없어진 파일을 가리킨다)와 Trino가 버킷 손실 뒤 어떻게
동작하는지, 테이블을 먼저 지우고 다시 만들어야 하는지, CDC가 중복 없이 새 테이블로 재스냅샷하는지. 재구축 뒤에는 `tests/02`,
`tests/03`, `tests/07`을 실행한다.

## C. 사본 볼륨 또는 노드 손실

주는 계속 서비스하고 백업도 유효하지만 두 번째 사본이 없어져 다음 주 손실은 보호받지 못한다. StatefulSet이 다른 적격 노드에
`seaweedfs-backup-copy-0`을 다시 만들게 하고(주의 노드도, `postgres-main` 노드도, 컨트롤 플레인도 아닌 노드가 필요) follower가
주에서 다시 복사하게 한 뒤 `tests/35`로 확인한다. 실행하지 않았으므로 따라잡는 시간은 모른다.

## 열린 질문

- `beluga-lake`는 사본도 백업도 없다. 복사할지(같은 `extraPaths` 메커니즘으로 가능하나 사본의 follower 컨테이너와 볼륨 슬롯이
  늘어난다) 원천에서 재현 가능하게 둘지는 소유자 결정이다.
- 훈련은 공유 실습 환경의 주 데이터를 지우므로 소유자 승인이 필요하다.

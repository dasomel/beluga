# CNPG Barman Cloud Plugin: 설치, manager-db 백업, postgres-main 이전

[English](cnpg-barman-cloud-plugin.md) | 한국어

CNPG 1.30.2, CloudNativePG Barman Cloud Plugin v0.16.0, SeaweedFS 4.57 기준이다(고정 버전은
[VERSIONS.md](../../VERSIONS.md)). 이슈 #5. 오너가 2026-12-01에 권장안을, 2026-12-03에 postgres-main 이전(D-BCP-3)을 승인했다.

CNPG 1.30은 in-tree Barman Cloud 지원(`spec.backup.barmanObjectStore`, `externalClusters[].barmanObjectStore`)을
deprecated로 둔다. 1.30.0 admission 경고는 1.31.0 제거라고 했지만 v1.30.2 릴리스 노트(#11725)는 제거를 1.32로 옮겼다. 대체재는 Barman Cloud Plugin(CNPG-I)이다. `cnpg-system`의
오퍼레이터와, 플러그인을 쓰는 Cluster의 모든 인스턴스 파드에 CNPG가 주입하는 사이드카로 이루어진다.

| ID | 결정 | 상태 |
|---|---|---|
| D-BCP-1 | CNPG 오퍼레이터처럼 부트스트랩이 플러그인을 설치한다: SHA-256으로 고정한 업스트림 매니페스트, 플러그인·사이드카 이미지를 digest로 고정하고 플러그인 파드 자원을 제한하며 컨트롤 플레인이 아닌 노드를 선호하는 kustomize 오버레이 | 구현 |
| D-BCP-2 | `platform-system/manager-db`를 플러그인으로 백업한다. 전용 버킷 `beluga-manager-db-backups`, 전용 SeaweedFS identity `manager-db-backup-service`(그 버킷에만 Read/Write/List/Tagging). 매일 02:30 베이스 백업(postgres-main은 02:00), 보존 30일, WAL 아카이빙 | 라이브(첫 플러그인 Backup 2026-12-02T14:05Z 완료, `ContinuousArchiving=True`) |
| D-BCP-3 | `postgres-main`을 별도 변경에서 플러그인으로 이전한다: 같은 대상·자격 증명·보존·서버 이름, Cluster는 한 번의 원자적 변경, ObjectStore를 먼저 만든다 | 구현, 라이브 미반영 |
| D-BCP-4 | 노드 밖 사본(D-DR-2)을 `beluga-manager-db-backups`로 넓힌다: `seaweedfs-backup-sync` 파드에 두 번째 `weed filer.sync` 컨테이너(`seaweedfs.backupCopy.extraPaths`). 4.41은 프로세스당 `-a.path`/`-b.path` 하나만 받는다. 체크포인트가 경로별이라 두 follower는 독립이다 | 라이브(follower 컨테이너 둘 실행 중, 2026-12-03) |
| D-BCP-5 | 모든 `spec.plugins` 항목에 `enabled: true`를 명시한다: CNPG가 기본값을 채우고 리스트가 atomic이라 생략하면 ArgoCD가 OutOfSync로 남는다 | 구현(manager-db 라이브, postgres-main은 D-BCP-3과 함께) |
| D-BCP-6 | `tests/34`가 원본의 선언대로 복원한다: 플러그인 원본은 훈련 네임스페이스 ObjectStore 사본과 `externalClusters[].plugin`으로, 복구 지점은 `ObjectStore.status.serverRecoveryWindow`에서 읽는다. 롤백 대비 in-tree도 지원. `RESTORE_SOURCE=platform-system/manager-db`로 manager-db를 훈련한다(T8) | 구현, 라이브 미실행 |
| D-BCP-7 | 부트스트랩의 자체 `kubectl apply`는 두 ScheduledBackup을 빼고(`cnpg.scheduledBackup=false`, `managerDb.backup.scheduled=false`) `storage/job/postgres-backup-bucket`을 기다린다. 그 뒤 ArgoCD가 만들므로 `immediate` 첫 백업이 버킷을 찾는다(#5) | 구현, 새 설치에서는 미실행 |

버킷 하나에 클러스터별 접두사를 두지 않고 버킷을 나눈 이유: SeaweedFS 4.41은 동작을 객체 키 접두사로 좁힐 수
있지만, 버킷 레벨 요청(빈 키, 예: `ListObjects`, `HeadBucket`)은 접두사 규칙과 일치하지 않는데 barman은 이 요청이
필요하다. 버킷을 나누면 각 백업 자격 증명은 다른 클러스터의 백업을 읽거나 지울 수 없다.

postgres-main을 나중의 별도 변경(D-BCP-3)에서 이전한 이유: Cluster에 플러그인을 추가하면 사이드카가 주입되어 인스턴스 파드가
재시작한다. postgres-main은 모든 플랫폼 DB와 CDC 슬롯을 맡고, 복원 훈련(`tests/34`)과
`scripts/ci/check-postgres-backup-config.py`는 in-tree를 전제로 하며, WAL 아카이버 교체는 공백을 남기면 안 된다.
manager-db를 먼저 하면 1 Gi 감사 DB로 플러그인, 네트워크 경로, 사이드카 크기를 검증할 수 있다.

## 기존 클러스터: 반영 순서

차트 변경에는 ArgoCD가 만들지 않는 두 가지가 필요하다. 머지가 ArgoCD에 닿기 **전에** 둘 다 실행한다(둘 다 멱등이고
머지 전에 실행해도 안전하다):

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
# 1. cnpg-system에 플러그인 + ObjectStore CRD (CNPG >= 1.30과 cert-manager를 먼저 확인한다)
bash scripts/gitops/install-barman-cloud-plugin.sh
# 2. 자격 증명: platform-system/manager-db-backup-s3-credential, storage/seaweedfs-s3-credentials의 새 키 두 개.
#    01-argocd-bootstrap.sh를 평소 실행하는 곳에서 실행한다(platform-system/beluga-credentials 필요).
#    Vagrant: vagrant ssh master-1 후 sudo bash /vagrant/...
bash scripts/gitops/01-argocd-bootstrap.sh --manager-db-secrets-only
```

머지가 먼저 동기화되면: SeaweedFS init 컨테이너가 시작하지 못하고(새 키에 대한 필수 `secretKeyRef`),
`ObjectStore`가 알 수 없는 kind로 거부되어 beluga-platform 동기화가 실패한다. 이후 두 단계를 실행하면 둘 다 복구된다.
postgres-main에는 손실이 없다(아카이빙이 둘 중 어느 것에도 의존하지 않는다).

## 동기화가 바꾸는 것

| 객체 | 영향 |
|---|---|
| `storage/seaweedfs` (StatefulSet, **primary**) | identities ConfigMap과 `render-s3-identities` init 컨테이너 env(새 `secretKeyRef` 2개)가 바뀌어 단일 primary SeaweedFS 파드가 재시작한다(레플리카 1). 재시작 동안(약 1분, 이 저장소에 측정 기록 없음) postgres-main WAL 아카이빙을 포함한 모든 S3 클라이언트가 오류를 받고 재시도한다. CNPG는 아카이브되지 않은 WAL을 `pg_wal`에 두었다가 S3가 응답하면 보내므로 WAL 손실은 없다 |
| `storage/postgres-backup-bucket` (훅 Job) | `beluga-manager-db-backups`도 만든다 |
| `storage/seaweedfs-backup-sync` (Deployment, follower) | 컨테이너가 하나 추가되어 follower 파드가 교체된다(`maxSurge: 0`: 옛 파드가 먼저 멈춤). postgres-main follower는 사본 filer의 체크포인트에서 이어 가고, 새 manager-db follower는 체크포인트가 없어 primary filer 메타데이터 로그를(자기 경로만) 처음부터 재생한다. 사본 StatefulSet `seaweedfs-backup-copy`는 바뀌지 않고 재시작하지 않는다 |
| `storage/seaweedfs-data-plane-restrict` | 인그레스 규칙 하나 추가: `platform-system`의 `cnpg.io/cluster: manager-db` 파드, S3 포트 8333만 |
| `platform-system/manager-db` (Cluster) | `spec.plugins` 추가: CNPG가 사이드카 주입을 위해 단일 인스턴스 파드를 재시작한다. 그동안 감사 DB를 쓸 수 없고 domain-api 쓰기 경로는 503을 돌려준다(D-MSSO-11e) |
| `platform-system/manager-db-backups` (ObjectStore), `manager-db-backup` (ScheduledBackup) | 신규. `immediate: true`로 첫 베이스 백업을 바로 뜬다 |
| `cnpg-system/barman-cloud` | 사전 단계에서 이미 실행 중 |

메모리: 사이드카는 manager-db 파드의 노드에 128 Mi를 요청한다(limit 512 Mi). 플러그인 파드는 64 Mi를 요청하고
(limit 512 Mi) 워커 노드를 선호한다. 이 변경은 어느 것도 컨트롤 플레인 노드에 두지 않는다(manager-db는 워커에 있고,
플러그인의 선호 규칙은 다른 곳에 자리가 없을 때만 `master-1`을 허용한다). 모든 크기는 미측정이다.

## 머지 후 라이브 검증

격리 kubeconfig로, 읽기 전용:

```bash
kubectl -n cnpg-system get deploy barman-cloud -o wide
kubectl -n cnpg-system get pod -l app=barman-cloud -o wide          # 노드가 master-1이 아님
kubectl -n platform-system get pod manager-db-1 -o jsonpath='{.spec.initContainers[*].name} {.spec.containers[*].name}{"\n"}'
#   postgres 옆에 plugin-barman-cloud 사이드카
kubectl -n platform-system get cluster manager-db -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   ContinuousArchiving=True
kubectl -n platform-system get backup -l cnpg.io/cluster=manager-db
#   immediate 백업이 completed
kubectl -n platform-system get objectstore manager-db-backups -o jsonpath='{.status.serverRecoveryWindow}{"\n"}'
#   서버 manager-db의 firstRecoverabilityPoint
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   SeaweedFS 재시작 뒤에도 postgres-main ContinuousArchiving=True
kubectl -n storage get pod -l app=seaweedfs-backup-sync -o jsonpath='{.items[0].spec.containers[*].name}{"\n"}'
#   filer-sync filer-sync-beluga-manager-db-backups
bash tests/35-postgres-backup-copy-verify.sh
#   두 버킷 비교. 첫 manager-db 백업이 300초보다 오래되면 그것도 검사한다
kubectl top nodes
```

이 변경은 게이트웨이와 인증을 건드리지 않는다. manager-db 대상 복원 훈련은
`RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh`다(D-BCP-6).

## D-BCP-3: postgres-main 이전 (구현, 라이브 미반영)

오너가 2026-12-03에 승인했다. 플러그인 v0.16.0의 이전 가이드(태그 v0.16.0의 `web/docs/migration.md`)를 따른다:
`spec.backup.barmanObjectStore`를 ObjectStore로 옮기고, Cluster를 한 번의 원자적 변경으로 바꾸고, ScheduledBackup을
바꾸고, 메트릭을 갱신한다.

### 차트가 선언하는 것

| 객체 | 이전 | 이후 |
|---|---|---|
| `database/postgres-main-backups` (ObjectStore, wave -1) | — | `configuration` = 기존 `barmanObjectStore`와 필드 단위로 동일(`s3://beluga-postgres-backups/`, 같은 엔드포인트, `postgres-backup-s3-credential`, `wal`/`data` gzip). `retentionPolicy: "30d"`를 이리로 옮김. `serverName` 없음(플러그인이 거기서는 거부). 사이드카 request CPU 50m, 메모리 128 Mi, ephemeral 64 Mi, limit 메모리 512 Mi, ephemeral 1 Gi |
| `database/postgres-main` (Cluster, wave 0) | `spec.backup.barmanObjectStore` + `spec.backup.retentionPolicy` | `spec.backup` 없음. `spec.plugins: [{name: barman-cloud.cloudnative-pg.io, enabled: true, isWALArchiver: true, parameters: {barmanObjectName: postgres-main-backups, serverName: postgres-main}}]` |
| `database/postgres-main-backup` (ScheduledBackup) | `method: barmanObjectStore` | `method: plugin`, `pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}`, `immediate: true`(새 ScheduledBackup에만 작동) |

연속성이 유지되는 이유: barman은 카탈로그를 버킷과 서버 이름으로 구분한다. in-tree는
`s3://beluga-postgres-backups/postgres-main/`에 썼고(서버 이름 기본값은 Cluster 이름), 플러그인 파라미터
`serverName: postgres-main`도 같은 곳에 쓴다. 그래서 기존 베이스 백업과 WAL이 한 카탈로그로 남고, 타임라인이 이어지며,
플러그인의 30일 보존이 in-tree 백업에도 적용된다. 플러그인의 "WAL 아카이브가 비어 있어야 한다" 검사는 PGDATA에
`.check-empty-wal-archive`가 있을 때만 돈다(initdb나 복원 때 생기고 첫 WAL 아카이브 뒤 지워짐). 라이브 `postgres-main-1`에는
없으므로(2026-12-03 확인) 전환이 이 검사에 걸리지 않는다. CNPG admission 경고("Native support for Barman Cloud backups
and recovery is deprecated ... Found usage in: spec.backup.barmanObjectStore")는 옛 매니페스트의 server dry run에는
나오고 새 매니페스트에는 나오지 않는다.

바뀌지 않는 것: 버킷, SeaweedFS identity `postgres-backup-service`와 그 Secret, 노드 밖 사본 경로
(`seaweedfs.backupCopy.path`, `tests/35`), 02:00 일정, 경보 규칙. NetworkPolicy 변경은 필요 없다: `database`에는
NetworkPolicy가 없어 S3와 API 서버로의 egress가 열려 있고, 사이드카는 인스턴스 파드 안에서 돌므로
`seaweedfs-data-plane-restrict`의 `cnpg.io/cluster: postgres-main` 규칙이 이미 허용한다. `cnpg-system`의 플러그인 파드는
CNPG 오퍼레이터가 부르며 인스턴스 파드가 부르지 않는다(사이드카는 파드 안 소켓으로 인스턴스 매니저와 통신).

경보와 메트릭: `WalArchiveBacklog`와 `PgWalDirectoryLarge`는 인스턴스 매니저가 `pg_wal`에서 계산하는
`cnpg_collector_pg_wal_archive_status`, `cnpg_collector_pg_wal`을 읽으며 아카이버와 무관하다. 라이브 증거: 이미 플러그인을
쓰는 `manager-db`가 둘 다 보고한다(2026-12-03, `ready=0`, `done=34`). 플러그인은 백업 메트릭만 이름을 바꾼다
(`cnpg_collector_last_available_backup_timestamp`, `..._last_failed_backup_timestamp`,
`..._first_recoverability_point` → `barman_cloud_cloudnative_pg_io_*`). 이 저장소의 규칙과 스크레이프 필터는 이를 쓰지
않는다. Cluster 조건 `ContinuousArchiving`과 `LastBackupSucceeded`는 유지되지만(manager-db 둘 다 `True`), 플러그인은
Cluster의 `status.firstRecoverabilityPoint`와 `status.lastSuccessfulBackup`을 비워 둔다.
`ObjectStore.status.serverRecoveryWindow.<server>`를 읽는다. `tests/34`가 그렇게 한다(D-BCP-6).

### 머지가 ArgoCD에 닿기 전

읽기 전용, 격리 kubeconfig로:

```bash
kubectl -n cnpg-system get deploy barman-cloud                                   # 1/1
kubectl -n platform-system get cluster manager-db -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
kubectl -n database get backup -l cnpg.io/cluster=postgres-main                   # 최근 completed 하나
kubectl -n database exec postgres-main-1 -c postgres -- ls -a /var/lib/postgresql/data/pgdata | grep -c check-empty-wal-archive   # 0
kubectl -n database exec postgres-main-1 -c postgres -- psql -AtXc "select archived_count, last_archived_wal, failed_count from pg_stat_archiver"
kubectl top nodes                                                                 # postgres-main 노드에 +128 Mi 여유
```

작업 창을 고른다: 02:00 UTC(베이스 백업)와 Iceberg 유지보수 시간을 피한다. 플러그인(과 CRD)이 없으면 Cluster가
바뀌기 전에 알 수 없는 kind `ObjectStore`로 동기화가 실패하므로 postgres-main은 in-tree 아카이빙을 계속한다. 플러그인을
설치하고(`scripts/gitops/install-barman-cloud-plugin.sh`) 다시 동기화한다.

### 예상 중단

- **postgres-main이 한 번 재시작한다.** 플러그인을 추가하면 파드가 바뀌고(사이드카 주입), 인스턴스가 하나라 CNPG가
  파드를 지우고 다시 만든다. 모든 플랫폼 DB(shop, Airflow, Keycloak, Lakekeeper, OpenFGA, Superset, OpenMetadata)와
  Debezium 슬롯이 PostgreSQL 재시작을 한 번 겪는다. 연결 거부 추정 **약 30초~4분**: 2026-12-02에는 새 파드가 생성 11초
  뒤 Ready였고, 앞선 재시작 주변 스크레이프 공백은 최대 60초였다. `worker-2`는 사이드카 이미지(약 98 MiB, `worker-3`에만
  캐시)를 아직 받지 않아 pull 시간이 더해진다. 상한은 `smartShutdownTimeout`(기본 180초)이다: smart 단계에서는 새 연결을
  거부하고 풀 클라이언트는 연결을 유지하며, 이후 CNPG가 fast shutdown을 한다. 이 변경에서 측정하지 않았다.
- **아카이빙 공백 = 재시작 시간.** 파드가 내려가 있는 동안에는 쓰기가 없어 WAL도 생기지 않는다. 종료 전에 쓰였고 아직
  아카이브되지 않은 WAL은 PVC의 `pg_wal`에 `.ready`로 남고, 새 사이드카가 같은 곳으로 먼저 보낸다. WAL 유실과 아카이브
  구멍은 없다. 클라이언트는 스스로 재연결하고 Debezium은 슬롯에서 이어 간다.
- **첫 플러그인 베이스 백업**: 다음 02:00 UTC 실행(ScheduledBackup이 이미 돈 적이 있어 이 클러스터에서는 `immediate`가
  작동하지 않음), 또는 전환 직후 온디맨드 백업(오너 작업):

  ```bash
  kubectl apply -f - <<'EOF'
  apiVersion: postgresql.cnpg.io/v1
  kind: Backup
  metadata:
    name: postgres-main-plugin-first
    namespace: database
  spec:
    cluster:
      name: postgres-main
    method: plugin
    pluginConfiguration:
      name: barman-cloud.cloudnative-pg.io
  EOF
  ```

  그때까지 가장 최근 베이스 백업은 마지막 in-tree 백업이며, 그 뒤 WAL이 같은 카탈로그에 이어지므로 유효하다.

### 머지 후 라이브 검증

```bash
kubectl -n argocd get application beluga-data -o jsonpath='{.status.sync.status} {.status.health.status}{"\n"}'
#   Synced Healthy이고 Synced로 유지(D-BCP-5 루프 없음)
kubectl -n database get pod postgres-main-1 -o jsonpath='{.spec.initContainers[*].name} {.spec.containers[*].name}{"\n"}'
#   postgres 옆에 plugin-barman-cloud
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   ContinuousArchiving=True
kubectl -n database exec postgres-main-1 -c postgres -- psql -AtXc "select archived_count, last_archived_wal, last_archived_time, failed_count from pg_stat_archiver"
#   failed_count가 늘지 않고(PostgreSQL 17은 정상 종료를 거쳐도 이 카운터를 유지), last_archived_wal이
#   5분(archive_timeout) 안에 머지 전 값을 넘어 진행
kubectl -n database get backup -l cnpg.io/cluster=postgres-main
#   02:00 이후(또는 온디맨드 Backup): method=plugin Backup이 completed
kubectl -n database get objectstore postgres-main-backups -o jsonpath='{.status.serverRecoveryWindow.postgres-main}{"\n"}'
#   firstRecoverabilityPoint가 30일 안에 남은 가장 오래된 in-tree 베이스 백업 시점 이하(계보 유지)
kubectl -n database get scheduledbackup postgres-main-backup -o jsonpath='{.spec.method}{"\n"}'   # plugin
RESTORE_DRILL=1 bash tests/34-postgres-restore-verify.sh                      # 플러그인 경로, postgres-main
RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh   # T8
bash tests/35-postgres-backup-copy-verify.sh
kubectl -n database top pod postgres-main-1 --containers                     # 사이드카 사용량. 02:00에 다시
```

### 롤백

커밋을 되돌린다. Cluster가 `spec.backup.barmanObjectStore`(같은 대상과 서버 이름)를 되찾고, CNPG가 사이드카를 빼느라
파드가 한 번 더 재시작하며, in-tree 아카이버가 `pg_wal`에서 이어 간다. ArgoCD가 ObjectStore를 prune한다(버킷과 객체는
남는다). 그 사이 플러그인이 만든 백업은 같은 서버 이름 아래 같은 barman 구조라 in-tree 복구로도 읽을 수 있고, `tests/34`는
다시 in-tree 원본을 따른다. 롤백 때도 빈 아카이브 검사는 돌지 않는다(표시 파일 없음). 어느 쪽에서도 다른 `serverName`을
넣지 않는다: 두 번째 카탈로그가 시작된다.

이 변경이 라이브로 반영·검증되면 1.30 이후의 CNPG 업그레이드는 더 이상 Barman Cloud에 막히지 않는다(CNPG 1.30 admission
경고는 1.31.0 제거라고 했고, 플러그인 v0.16.0 문서와 CNPG v1.30.2 릴리스 노트는 1.32라고 적는다).

## 탈출구

- manager-db 백업: `managerDb.backup.enabled: false`면 플러그인 항목, ObjectStore, ScheduledBackup이 빠진다(사이드카를
  빼느라 manager-db가 한 번 더 재시작). 버킷과 객체는 남는다.
  **다시 켜려면** 새 대상(ObjectStore의 다른 `destinationPath`나 Cluster 플러그인 파라미터의 다른 `serverName`)이거나
  비운 접두사가 필요하다. barman은 비어 있지 않은 WAL 아카이브에 아카이빙하지 않으므로 옛
  `s3://beluga-manager-db-backups/manager-db/`가 남아 있으면 아카이빙이 실패 상태로 남는다(`ContinuousArchiving=False`).
  접두사를 비우면 그 복구 지점이 지워지고, 그 삭제는 노드 밖 사본에도 전파된다(D-DR-2는 삭제를 따른다).
- 플러그인: `kubectl -n cnpg-system delete deploy barman-cloud`로 멈춘다. 이를 쓰는 Cluster는 복구될 때까지 아카이빙을
  멈춘다(WAL은 `pg_wal`에 쌓인다). 부트스트랩 소유라 ArgoCD가 되살리지 않는다.
  `scripts/gitops/install-barman-cloud-plugin.sh`를 다시 실행한다.
- 버전 올림: `BARMAN_CLOUD_PLUGIN_VERSION`, 락 항목, 오버레이의 두 digest, `sidecar-image.yaml`의 생성된 사이드카
  Secret 이름(릴리스마다 생성됨), VERSIONS.md 행을 함께 바꾼다. 맞을 때까지 `tests/test_cnpg_barman_plugin.py`와
  `check-version-consistency.py`가 실패한다.

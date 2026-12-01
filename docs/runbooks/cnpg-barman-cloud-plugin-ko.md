# CNPG Barman Cloud Plugin: 설치, manager-db 백업, postgres-main 이전

[English](cnpg-barman-cloud-plugin.md) | 한국어

CNPG 1.30.0, CloudNativePG Barman Cloud Plugin v0.16.0, SeaweedFS 4.41 기준이다(고정 버전은
[VERSIONS.md](../../VERSIONS.md)). 이슈 #5. 오너가 2026-12-01에 권장안을 승인했다.

CNPG 1.30은 in-tree Barman Cloud 지원(`spec.backup.barmanObjectStore`, `externalClusters[].barmanObjectStore`)을
deprecated로 두고 1.31.0에서 제거한다고 경고한다. 대체재는 Barman Cloud Plugin(CNPG-I)이다. `cnpg-system`의
오퍼레이터와, 플러그인을 쓰는 Cluster의 모든 인스턴스 파드에 CNPG가 주입하는 사이드카로 이루어진다.

| ID | 결정 | 상태 |
|---|---|---|
| D-BCP-1 | CNPG 오퍼레이터처럼 부트스트랩이 플러그인을 설치한다: SHA-256으로 고정한 업스트림 매니페스트, 플러그인·사이드카 이미지를 digest로 고정하고 플러그인 파드 자원을 제한하며 컨트롤 플레인이 아닌 노드를 선호하는 kustomize 오버레이 | 구현 |
| D-BCP-2 | `platform-system/manager-db`를 플러그인으로 백업한다. 전용 버킷 `beluga-manager-db-backups`, 전용 SeaweedFS identity `manager-db-backup-service`(그 버킷에만 Read/Write/List/Tagging). 매일 02:30 베이스 백업(postgres-main은 02:00), 보존 30일, WAL 아카이빙 | 구현, 라이브 미반영 |
| D-BCP-3 | `postgres-main`은 아래 절차로 별도 변경에서 이전한다. 그때까지 in-tree Barman Cloud를 유지한다 | 절차만 |
| D-BCP-4 | 노드 밖 사본(D-DR-2)을 `beluga-manager-db-backups`로 넓힌다: `seaweedfs-backup-sync` 파드에 두 번째 `weed filer.sync` 컨테이너(`seaweedfs.backupCopy.extraPaths`). 4.41은 프로세스당 `-a.path`/`-b.path` 하나만 받는다. 체크포인트가 경로별이라 두 follower는 독립이다 | 구현, 라이브 미반영 |

버킷 하나에 클러스터별 접두사를 두지 않고 버킷을 나눈 이유: SeaweedFS 4.41은 동작을 객체 키 접두사로 좁힐 수
있지만, 버킷 레벨 요청(빈 키, 예: `ListObjects`, `HeadBucket`)은 접두사 규칙과 일치하지 않는데 barman은 이 요청이
필요하다. 버킷을 나누면 각 백업 자격 증명은 다른 클러스터의 백업을 읽거나 지울 수 없다.

postgres-main을 같은 변경에서 이전하지 않는 이유: Cluster에 플러그인을 추가하면 사이드카가 주입되어 인스턴스 파드가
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

이 변경은 게이트웨이와 인증을 건드리지 않는다. manager-db 대상 복원 훈련은 아직 자동화되지 않았다: `tests/34`는
in-tree `barmanObjectStore`만 읽는다(D-BCP-3 4단계).

## D-BCP-3: postgres-main 이전 절차 (미실행)

목표: 같은 오브젝트 스토어, 같은 계보, WAL 공백 없음, 복원 훈련 계속 통과.

1. **전제.** 플러그인이 설치되어 정상; manager-db 백업 검증 완료(위 절); postgres-main `ContinuousArchiving=True`와
   최근 completed Backup; 같은 변경에 CNPG 업그레이드 없음; `kubectl top nodes`로 postgres-main 노드에 128 Mi
   사이드카 여유 확인.
2. **같은 대상의 ObjectStore.** `database/postgres-main-backups`(`barmancloud.cnpg.io/v1`)를 만든다. `configuration`은
   현재 `spec.backup.barmanObjectStore`와 필드 단위로 같다: `destinationPath: s3://beluga-postgres-backups/`, 같은
   `endpointURL`, `postgres-backup-s3-credential`의 `s3Credentials`, `wal`/`data` gzip. `retentionPolicy: "30d"`는
   `spec.retentionPolicy`로 옮긴다. ObjectStore에는 `serverName`을 두지 않는다. 버킷과 서버 이름이 같으면 barman이 같은
   카탈로그를 본다: 이전 베이스 백업과 WAL을 계속 쓸 수 있고 타임라인이 이어진다.
3. **원자적 Cluster 변경 한 번**(커밋 하나, 동기화 하나): `spec.backup.barmanObjectStore`를 지우고
   `spec.plugins: [{name: barman-cloud.cloudnative-pg.io, isWALArchiver: true, parameters:
   {barmanObjectName: postgres-main-backups, serverName: postgres-main}}]`를 추가한다. `spec.backup`은 빈 값이 아니라
   없앤다. ScheduledBackup `postgres-main-backup`을 `method: plugin`, `pluginConfiguration:
   {name: barman-cloud.cloudnative-pg.io}`로 바꾼다. CNPG가 사이드카 주입을 위해 인스턴스 파드를 재시작한다. 재시작 동안
   PostgreSQL은 WAL을 `pg_wal`에 두고, 새 아카이버가 이전 아카이버가 멈춘 지점부터 보낸다 — 대상과 서버 이름이 같아
   아카이브가 이어진다. 짧은 작업 창을 잡는다: 모든 플랫폼 DB와 Debezium 슬롯이 PostgreSQL 재시작을 한 번 겪는다.
4. **복원 훈련.** `tests/34`가 `spec.backup.barmanObjectStore` 대신 원본의 플러그인 파라미터를 읽고,
   `externalClusters: [{name: origin, plugin: {name: barman-cloud.cloudnative-pg.io, parameters:
   {barmanObjectName: <훈련용 ObjectStore 사본>, serverName: postgres-main}}}]`와 `bootstrap.recovery.source: origin`으로
   복원하게 한다. 훈련 네임스페이스에는 지금처럼 ObjectStore 사본과 자격 증명 사본이 필요하다. 원본 클러스터를 인자로
   받게 확장해 manager-db도 대상으로 삼는다(T8 인수 조건).
5. **검사.** `scripts/ci/check-postgres-backup-config.py`(`barmanObjectStore` 대신 ObjectStore + plugin),
   `check-seaweedfs-volume-limits.py`(보존 기간을 ObjectStore에서 읽음), `tests/test_cnpg_barman_plugin.py`
   (`PostgresMainUnchangedTest` 반전)를 갱신한다.
6. **검증.** 재시작을 거치며 `ContinuousArchiving=True`, `pg_stat_archiver.failed_count` 불변, `last_archived_wal` 진행;
   새 플러그인 Backup 완료; ObjectStore 복구 창이 마지막 in-tree 베이스 백업 이전에서 시작(계보 유지);
   `RESTORE_DRILL=1 tests/34-postgres-restore-verify.sh` 통과; native Barman Cloud에 대한 CNPG admission 경고가 사라짐.
7. **롤백.** 커밋을 되돌린다: Cluster가 `barmanObjectStore`(같은 대상)를 되찾고, 파드가 다시 재시작하며 in-tree
   아카이버가 `pg_wal`에서 이어 간다. 그 사이 플러그인이 만든 백업은 버킷에 남고 두 방식 모두 읽을 수 있다(같은 barman
   구조).

6단계가 끝나면 CNPG 1.31 업그레이드는 더 이상 Barman Cloud에 막히지 않는다.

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

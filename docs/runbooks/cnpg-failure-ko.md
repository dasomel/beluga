# CNPG(PostgreSQL) 장애: `postgres-main`과 `manager-db`

[English](cnpg-failure.md) | 한국어

[이슈 #14](https://github.com/dasomel/beluga/issues/14) 대응. CNPG 1.30.2, PostgreSQL 18.7, Barman Cloud Plugin v0.16.0
기준이다(핀은 [VERSIONS.md](../../VERSIONS.md)).
**상태: 저장소를 근거로 작성했다. 이 절차 전체는 라이브 클러스터에서 실행한 적이 없다.** 각 절의 "증거" 줄은 과거에
어떤 라이브 증거가 있는지 적는다. 대응 목표, 인시던트 담당자, 온콜은 정해지지 않았다(소유자 결정 D2-D5,
[모니터링 커버리지](../monitoring-alerting-coverage-ko.md)).

## 구성

| | `postgres-main` | `manager-db` |
|---|---|---|
| 네임스페이스 / 첫 파드 | `database` / `postgres-main-1` | `platform-system` / `manager-db-1` |
| 인스턴스 | 1, 페일오버 없음 | 1, 페일오버 없음 |
| 메모리 limit / 볼륨 | 2Gi / 5Gi `local-path` | 512Mi / 1Gi `local-path` |
| 서비스 | `postgres-main-rw.database.svc.cluster.local:5432` | `manager-db-rw.platform-system.svc.cluster.local:5432` |
| 데이터베이스 | `shop`, `beluga_meta`, `lakekeeper`, `openfga`, `keycloak`, `openmetadata`, `superset` | `manager` |
| base backup(UTC) / 보존 | 매일 02:00 / 30d | 매일 02:30 / 30d |
| ScheduledBackup | `postgres-main-backup` | `manager-db-backup` |
| ObjectStore / 버킷 | `postgres-main-backups` / `beluga-postgres-backups` | `manager-db-backups` / `beluga-manager-db-backups` |
| 백업 Secret | `postgres-backup-s3-credential` | `manager-db-backup-s3-credential` |
| 선언 위치 | `beluga-data` 차트, `02-cnpg.yaml` | `beluga-platform` 차트, `manager-db.yaml`, `manager-db-backup.yaml` |

CNPG 오퍼레이터는 `cnpg-system/cnpg-controller-manager`, 백업 플러그인은 `cnpg-system/barman-cloud`와 각 인스턴스
파드의 `plugin-barman-cloud` 사이드카다. 두 버킷은 클러스터 안의 SeaweedFS(`storage`)에 있고, 다른 노드의 사본이 이를
따라간다([HA/DR 목표](../ha-dr-objectives-ko.md) 2.5). 사본은 삭제도 따라간다. 다시 만들어진 인스턴스는 번호가 `-1`이
아닐 수 있으므로 파드는 `-l cnpg.io/cluster=<이름>`으로 고른다.

## 의존 컴포넌트

- `postgres-main` 중단: Keycloak(따라서 Trino를 포함한 새 SSO 로그인), Lakekeeper(Trino와 Flink가 쓰는 Iceberg 카탈로그)와
  그 OpenFGA 저장소, Airflow 메타데이터, Superset, OpenMetadata, shop 원천과 Debezium 슬롯. 어떤 증상이 먼저
  나타나는지는 측정하지 않았다.
- `manager-db` 중단: Manager(domain-api) 쓰기 경로가 503을 돌려주고, Manager 알림 수신이 알림을 저장하지 못한다
  ([포털 수신자](alertmanager-portal-receiver-ko.md)). 이 DB에 대한 알림을 포털에서 보게 될 것으로 기대하지 않는다.

## 있는 알림과 없는 알림

규칙은 `gitops/charts/beluga-platform/files/observability/rules/`에 있다.

| 알림 | 여기서의 의미 |
|---|---|
| `WalArchiveBacklog` | 아카이빙 대기 WAL이 20개를 넘는 상태가 15분: 플러그인, 오브젝트 스토어, 자격 증명 |
| `PgWalDirectoryLarge` | `pg_wal`이 2 GiB 초과 |
| `ReplicationSlotRetainedWALHigh`, `ReplicationSlotInactive` | 지연되거나 비활성인 슬롯이 WAL을 붙잡음; [CDC 슬롯 WAL](cdc-slot-wal-retention-ko.md) 참고 |
| `DataFilesystemLow`, `NodeRootFilesystemLow`, `KubeletPodEvictions`, `NodeMemoryLow` | 인스턴스 주변의 노드/볼륨 압박 |
| `CNPGDatabaseDown` | critical: PostgreSQL이 down으로 보고되거나 클러스터 시리즈가 없는(파드 삭제) 상태 10분 |
| `CNPGBackupFailed` | warning: 마지막 실패 base backup이 마지막 완료 백업보다 최신 |
| `CNPGBackupStale` | critical: 26시간 동안 완료 백업 없음, 1시간 유지(VM을 꺼 두었다면 놓친 백업이 먼저 해소해야 함) |
| `CNPGBackupNeverSucceeded` | critical: 완료된 base backup이 전혀 없음, 1시간 유지 |
| `CNPGBackupMetricsMissing` | warning: DB는 떠 있는데 플러그인 백업 시리즈가 15분간 없어 백업 경보를 평가할 수 없음 |
| `BackupCopySyncStalled` | 노드 밖 사본이 뒤처짐; 백업이 만들어지는지는 알려주지 않음 |
| `ScrapeTargetDown` | 발견된 `Running` CNPG 파드의 스크레이프 실패 |
| `ArgoCDAppUnhealthy`, `ArgoCDAppOutOfSync` | ArgoCD가 Application을 그렇게 표시할 때만; CNPG Cluster 장애에서는 확인하지 않음 |

다음에 대한 알림은 **없다**.

- `ContinuousArchiving=False` 자체(백로그 임계값만 있음);
- CNPG 컨테이너 재시작(`ContainerRestartingFrequently`에는 CNPG 파드가 포함되지 않음);
- 로그인 실패나 연결 고갈.

## 먼저 진단 (읽기 전용)

이 런북의 모든 명령은 격리 kubeconfig가 설정된 셸에서 실행한다([AGENTS.md](../../AGENTS.md)). 공유 current-context는
쓰지 않는다.

먼저 격리 kubeconfig를 설정한다.

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
```

그다음 두 클러스터 중 **하나**를 고른다. `postgres-main`:

```bash
NS=database
C=postgres-main
```

`manager-db`:

```bash
NS=platform-system
C=manager-db
```

선택을 확인하고 Cluster, 파드, 볼륨, 이벤트를 본다.

```bash
echo "$NS/$C"
kubectl -n $NS get cluster.postgresql.cnpg.io $C -o jsonpath='{.status.phase}{"\n"}{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
kubectl -n $NS get pod -l cnpg.io/cluster=$C -o wide
kubectl -n $NS get pvc -l cnpg.io/cluster=$C
kubectl -n $NS describe pod -l cnpg.io/cluster=$C
kubectl -n $NS get events --sort-by=.lastTimestamp | tail -30
kubectl top nodes
kubectl -n $NS top pod -l cnpg.io/cluster=$C --containers
```

로그:

```bash
kubectl -n $NS logs -l cnpg.io/cluster=$C -c postgres --tail=200
kubectl -n $NS logs -l cnpg.io/cluster=$C -c plugin-barman-cloud --tail=200
kubectl -n cnpg-system get deploy cnpg-controller-manager barman-cloud
kubectl -n cnpg-system logs deploy/cnpg-controller-manager --tail=100
```

백업(수동 백업도 보이도록 label selector 없이 조회한다):

```bash
kubectl -n $NS get scheduledbackup.postgresql.cnpg.io
kubectl -n $NS get backup.postgresql.cnpg.io
kubectl -n $NS get objectstore.barmancloud.cnpg.io $C-backups -o jsonpath='{.status.serverRecoveryWindow}{"\n"}'
```

복구 구간은 ObjectStore에서 읽는다. 플러그인을 쓰면 Cluster의 `firstRecoverabilityPoint`는 비어 있다.
백업 경보는 플러그인의 마지막 완료·실패 시각을 읽는다
([D-ALERT-37](../monitoring-alerting-coverage-ko.md#cnpg-백업db-경보-2026-12-23-5); 라이브 미검증). Backup 객체에서
`completed`가 아닌 phase를 확인한다. 멈춘 백업과 instance manager 재시작 뒤 `failed`로
표시된 백업은 실패 시각을 갱신하지 않으므로 `CNPGBackupStale`로만 드러난다.

인스턴스가 응답하면 짧은 쿼리만 실행한다(파드 안에서 무거운 도구를 띄우지 않는다. `manager-db`의 limit은 512Mi이고,
`postgres-main`은 부하에서 OOM 종료된 적이 있다).

```bash
P=$(kubectl -n $NS get pod -l cnpg.io/cluster=$C,cnpg.io/instanceRole=primary -o jsonpath='{.items[0].metadata.name}')
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select archived_count, last_archived_wal, last_archived_time, failed_count, last_failed_time from pg_stat_archiver"
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select slot_name, active, wal_status, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) from pg_replication_slots"
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select pg_size_pretty(sum(size)) from pg_ls_waldir()"
```

증거: 백업 상태, `ContinuousArchiving`, 이 아카이버 필드는 2026-12-01/03에 라이브로 읽었다
([HA/DR 목표](../ha-dr-objectives-ko.md) 2.4, 2.6). 여기 적은 명령 묶음 그대로는 실행하지 않았다.

## 원인별 복구

`beluga-data`와 `beluga-platform`은 `selfHeal: true`다. Git에 선언된 객체를 손으로 바꾸면 되돌려진다. 지속할 변경
(리소스, 저장소, 백업 설정)은 커밋과 ArgoCD 동기화로 반영한다. 인시던트 중 수동 변경을 유지해야 하면 먼저
[GitOps break-glass](gitops-break-glass-ko.md)를 따른다.

### A. 파드 충돌, OOM, 정지 (볼륨 유지)

1. CNPG가 스스로 파드를 재시작하거나 다시 만든다. `describe pod`에서 `OOMKilled`, 축출, `Pending`을 확인한다.
2. `Pending`은 보통 `local-path` 볼륨이 있는 노드가 내려갔거나 가득 찬 것이다. 노드를 고치고 PVC는 지우지 않는다.
3. 오퍼레이터가 정상인데 계속 멈춰 있으면 인스턴스 재시작은 **중단을 일으키며**(모든 클라이언트 연결 끊김) 소유자
   승인이 필요하다: `kubectl -n $NS delete pod $P`. PVC는 남는다. PDB 때문에 eviction 방식의 노드 drain은 막힌다.
4. OOM이 반복되면 limit은 Git에서 바꾼다. `02-cnpg.yaml`의 `postgres-main` 메모리 설명을 참고한다.

증거: `postgres-main` OOM 종료(2026-12-01, D-PGMEM-1)와 계획된 재시작(2026-12-03, 약 3분 40초)은 관찰했다. 충돌 복구
훈련은 하지 않았다.

### B. 볼륨 또는 노드 파일시스템 가득 참, WAL 적체

`local-path`는 선언한 크기를 강제하지 않는다. 공간은 노드 파일시스템이며 다른 볼륨과 공유한다.

1. **`pg_wal`의 파일을 손으로 지우거나 옮기지 않는다.** `pg_resetwal`도 실행하지 않는다. 복구 가능성이 사라진다.
2. WAL이 남는 이유를 찾는다: 아카이빙 실패(C로), 지연 슬롯([CDC 슬롯 WAL](cdc-slot-wal-retention-ko.md); 검토된 복구
   계획 없이 슬롯을 삭제하지 않는다.
   슬롯을 잃으면 CDC를 다시 스냅숏해야 한다), 실제 데이터 증가.
3. 노드의 무관한 공간을 비우거나 노드 디스크를 늘린다(운영자 작업). `storage.size`를 키운다고 디스크가 늘어나리라
   기대하지 않는다. 이 변경은 시험하지 않았다.

증거: 2026-11-12 CDC WAL 인시던트가 CDC 런북에 기록돼 있다. PostgreSQL 볼륨이 가득 차는 상황은 실행하지 않았다.

### C. 플러그인, 오퍼레이터, 오브젝트 스토어 중단

아카이빙이 실패해도 DB는 계속 서비스하고 WAL은 `pg_wal`에 쌓이므로 방치하면 B가 된다. 복구 시점도 더 나아가지 않는다.

1. 오브젝트 스토어: `kubectl -n storage get pod`를 확인하고 [SeaweedFS 복구](seaweedfs-recovery-ko.md)를 따른다. 원본
   SeaweedFS가 손상됐으면 멈춘다. 사본은 삭제를 따라가므로 버킷을 정리하지 않는다.
2. 플러그인: `kubectl -n cnpg-system get pod -l app=barman-cloud`. ArgoCD가 아니라 부트스트랩이 설치한다. 재설치
   (클러스터 변경, 멱등): `bash scripts/gitops/install-barman-cloud-plugin.sh`
   ([플러그인 런북](cnpg-barman-cloud-plugin-ko.md)).
3. 자격 증명: Secret 존재만 확인한다(`kubectl -n $NS get secret`). 값은 출력하지 않는다.
4. 네트워크: [database](database-network-policy-ko.md), [platform-system](platform-system-network-policy-ko.md) 정책.
5. 확인: `ContinuousArchiving=True`가 되고 백로그가 줄면, 마지막 백업이 오래된 경우 백업을 만든다(클러스터와 버킷에
   쓰기):

   ```bash
   kubectl -n $NS create -f - <<EOF
   apiVersion: postgresql.cnpg.io/v1
   kind: Backup
   metadata:
     generateName: $C-manual-
     labels:
       cnpg.io/cluster: $C
   spec:
     cluster: {name: $C}
     method: plugin
     pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}
   EOF
   ```

증거: 아카이빙 실패(버킷 없음)는 2026년 10월에 라이브로 진단했다(HA/DR 목표 2.2). 플러그인이나 오브젝트 스토어 중단
복구는 실행하지 않았다.

### D. 데이터 손상, 볼륨 또는 클러스터 손실: 복원

**여기의 모든 단계는 소유자 승인이 필요하다.** **운영 중인 클러스터 위로 복원하는 절차는 작성되거나 실행된 적이
없다.** 실행한 것은 훈련이다. [`tests/34`](../../tests/34-postgres-restore-verify.sh)는 임시 네임스페이스에 복원한 뒤
삭제한다. 증거: 2026-12-01, 2026-12-03, 2026-12-19에 라이브 통과([훈련 기록](../dr-exercise-log-ko.md)). 같은 클러스터
안에서만, 시점 지정 없이 했고, 노드 밖 사본에서는 한 적이 없다.

1. **파괴적인 작업 전에 안전한 사본을 만든다.**
   - Cluster, PVC, PV, 백업 버킷의 어떤 것도 삭제하지 않는다. PV 회수 정책은 `Delete`라 PVC를 지우면 데이터가 사라진다.
   - 인스턴스가 응답하면 메모리 여유를 확인한 뒤 필요한 DB를 하나씩 운영자 호스트로 덤프한다(`pg_dump`는 DB 파드에서
     실행된다. 여기서는 실행해 보지 않았다). 파일에는 민감 데이터가 있으므로 안전하게 보관한다.

     DB 이름을 정해(`manager-db`는 `manager`) 덤프하고, 운영자 호스트의 PostgreSQL 18 `pg_restore`로 파일 전체를 다시 읽는다. 모든 명령이 `0`을 출력해야 한다. `pg_restore --list`만으로는 데이터 부분이 잘린 것을 잡지 못한다.

     ```bash
     DB=shop
     ```

     ```bash
     kubectl -n ${NS:?} exec ${P:?} -c postgres -- pg_dump -U postgres -Fc ${DB:?} > ${DB:?}.dump
     echo $?
     pg_restore --list ${DB:?}.dump > /dev/null
     echo $?
     pg_restore -f /dev/null ${DB:?}.dump
     echo $?
     ```

     롤과 암호는 데이터베이스 덤프에 **포함되지 않는다**. 따로 저장한다(파일에 암호 해시가 있다).

     ```bash
     kubectl -n ${NS:?} exec ${P:?} -c postgres -- pg_dumpall -U postgres --globals-only > globals.sql
     echo $?
     ```

   - 응답하지 않으면 노드에서 볼륨 디렉터리를 복사한다. 노드와 경로는 `kubectl get pv <이름> -o yaml`로 찾는다.
     실행하지 않았다.
   - 조사하는 동안에도 보존(30d)은 계속 돌아 오래된 백업이 만료된다.
2. **백업이 복원되는지 증명한다**(임시 클러스터를 만들고 지운다. 메모리 여유가 있는 워커 노드가 필요하다).

   `postgres-main` 훈련:

   ```bash
   RESTORE_DRILL=1 bash tests/34-postgres-restore-verify.sh
   ```

   `manager-db` 훈련:

   ```bash
   RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh
   ```

   이 스크립트는 운영 중인 원본 primary를 읽는다. 원본이 내려가 있거나, `ContinuousArchiving`이 `True`가 아니거나, 워커
   노드 중 하나라도 메모리가 80%(`MAX_NODE_MEM_PERCENT`)를 넘으면 시작을 거부한다.
3. 원본 오브젝트 스토어까지 잃었으면 버킷부터 복원한다: [HA/DR 목표](../ha-dr-objectives-ko.md) 2.5의 사본 복원
   절차(실행하지 않음; `postgres-main` 버킷만 다룬다).
4. **실제 복원(작성된 절차 없음. 소유자와 함께 계획한다).** CNPG 복구는 `bootstrap.recovery`로 새 클러스터를 만든다.
   동작하는 예는 `tests/34`가 생성하는 객체뿐이다. 먼저 다음을 정한다.
   - 자동 동기화를 멈춘다([GitOps break-glass](gitops-break-glass-ko.md)). 동기화가 켜진 채 Cluster를 삭제하면 ArgoCD가
     Git에서 `initdb`로 다시 만든다. 즉 **빈** DB가 된다.
   - 복구 선언은 결국 Git에 있어야 한다. 그렇지 않으면 selfHeal과 충돌한다.
   - 새 이름을 쓰면 `*-rw`의 모든 클라이언트를 다시 연결해야 하고, 같은 이름을 쓰면 먼저 기존 Cluster를 삭제해야 하며
     그 볼륨이 사라진다.
   - Barman은 비어 있지 않은 아카이브에 아카이빙하지 않는다. 복구한 클러스터가 다시 아카이빙하려면 새 서버 이름이나
     대상 경로를 정해야 한다.
   - 복원된 롤은 백업 당시의 암호를 가진다. 현재 자격 증명 Secret과 일치해야 한다.
5. **복원 후**(실행하지 않음): Debezium 슬롯과 publication을 확인하고([CDC 슬롯 WAL](cdc-slot-wal-retention-ko.md);
   물리 복원은 복제 슬롯을 가져오지 않을 것으로 예상한다), `tests/02`를 실행하고, Keycloak 로그인과 Lakekeeper/Trino
   읽기를 확인한다. 과거 시점으로 복원한 카탈로그는 오브젝트 스토리지의 더 새로운 Iceberg 파일과 맞지 않을 수 있다.

## 에스컬레이션과 기록

D의 모든 작업, 데이터 손실, 디스크 가득 참은 저장소 소유자에게 에스컬레이션한다. 인시던트는
[mistakes-log](../mistakes-log.md)에, 복원이나 훈련은 [dr-exercise-log](../dr-exercise-log-ko.md)에 기록한다.

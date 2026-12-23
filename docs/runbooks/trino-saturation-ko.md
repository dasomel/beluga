# Trino 포화

[English](trino-saturation.md) | 한국어

[이슈 #14](https://github.com/dasomel/beluga/issues/14) 대응. Trino 484 기준이다(핀은 [VERSIONS.md](../../VERSIONS.md)).
**상태: 저장소를 근거로 작성했다. 이 절차는 라이브 클러스터에서 실행한 적이 없고 포화 시험도 하지 않았다.** 대응
목표, 인시던트 담당자, 온콜은 정해지지 않았다(소유자 결정 D2-D5,
[모니터링 커버리지](../monitoring-alerting-coverage-ko.md)).

## 구성

| 사실 | 값 (`beluga-data` 차트, `06-trino.yaml`) |
|---|---|
| 네임스페이스 / 서비스 | `analytics` / `trino`(8080, HTTPS 8443); 게이트웨이 `https://trino.local.beluga.internal`(환경의 `baseDomain`) |
| 코디네이터 | Deployment `trino-coordinator`, 1 replica, 쿼리 작업도 실행(`node-scheduler.include-coordinator=true`) |
| 워커 | Deployment `trino-worker`, 1 replica, `trino.workerEnabled`일 때만(기본 꺼짐, full 프로필에서 켜짐) |
| 파드별 | request 500m / 2Gi, limit 2 CPU / 3584Mi; `/data/trino` emptyDir 2Gi, `/tmp` 256Mi, ephemeral limit 2560Mi |
| JVM | heap은 메모리 limit의 80%; Java `OutOfMemoryError`면 종료 |
| 제한과 대기열 | **설정 없음**: resource group도 `query.max-*`도 없어 Trino 기본값 적용 |
| Probe, PriorityClass | 선언 없음 |

클라이언트: 대화형 사용자, Superset, Manager, Airflow DAG `dbt_shop_medallion`(매일)과
`iceberg_table_maintenance`(매시 30분; `optimize`, `expire_snapshots`). Trino는 OPA(`iam`), Keycloak, OpenLDAP,
Lakekeeper, SeaweedFS가 필요하다. OPA에 접근할 수 없으면 쿼리가 거부되며, 이는 포화가 아니다.

## 증상

쿼리가 느리거나 대기함, 클라이언트 타임아웃, 메모리 한도 초과 오류, 코디네이터나 워커 재시작(`OOMKilled`, 또는 Java
heap OOM 뒤의 일반 오류 종료), 파드 `Evicted`나 `Pending`.

## 알림

**Trino 알림, exporter, 스크레이프 job은 없다.** 일반 알림만 이쪽을 가리킬 수 있다.

- `ContainerRestartingFrequently`: 30분에 재시작이 3번 이상 필요하다. OOM 종료 한 번은 아무것도 울리지 않는다.
- `NodeMemoryLow`, `KubeletPodEvictions`, `NodeRootFilesystemLow`: 노드 압박.
- `ArgoCDAppUnhealthy`: Deployment가 비정상이 될 때만. probe가 없어 응답 없이 실행 중인 Trino는 정상으로 남는다.

## 진단 (읽기 전용)

이 런북의 모든 명령은 격리 kubeconfig로 실행한다([AGENTS.md](../../AGENTS.md)).

격리 kubeconfig를 설정하고 파드, 노드, 이벤트를 본다. `describe`는 마지막 상태, 사유, 종료 코드, limit을 보여준다.

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
kubectl -n analytics get pod -l app=trino -o wide
kubectl -n analytics top pod -l app=trino --containers
kubectl top nodes
kubectl -n analytics describe pod -l app=trino
kubectl -n analytics get events --sort-by=.lastTimestamp | tail -30
```

코디네이터 로그:

```bash
kubectl -n analytics logs deploy/trino-coordinator --tail=300
```

이전 컨테이너의 코디네이터 로그(재시작 뒤에만):

```bash
kubectl -n analytics logs deploy/trino-coordinator --previous --tail=300
```

워커 로그(워커가 있을 때만):

```bash
kubectl -n analytics logs deploy/trino-worker --tail=300
```

Trino 파드 안에서 Trino CLI, `jcmd`, `jmap`, `jstack`을 띄우지 않는다. JVM이 하나 더 같은 메모리 limit에 잡힌다(여기서
JVM CLI가 Kafka 브로커를 OOM 종료시킨 적이 있다). 쿼리는 파드 밖에서 보낸다.

예약 DAG가 지금 실행 중인지도 확인한다(Airflow UI). 특히 매시 유지보수.

### 실행 중인 쿼리 보기

생성된 정책 `files/opa/trino.rego`는 `default allow := false`이며 다음과 같다.

- 어떤 그룹도 `system.runtime`에 접근할 수 없다(`system` 규칙은 `jdbc`, `metadata` 스키마만 다룬다). 따라서
  `system.runtime.queries`, `system.runtime.nodes`는 **`admins`를 포함해** 거부될 것으로 예상한다;
- 다른 사용자의 쿼리에 대한 오퍼레이션 세 가지를 다루는 규칙 하나(`ViewQueryOwnedBy`, `FilterViewQueryOwnedBy`, `KillQueryOwnedBy`)는
  `admins` 그룹에만 있고([`policies/catalog.yaml`](../../policies/catalog.yaml), 2026-12-23 소유자 결정), 이를 위한
  `ExecuteProcedure` 규칙은 없다.

따라서 `admins` 구성원은 Web UI와 `/v1/query`에서 모든 사용자의 쿼리를 보고 종료할 수 있다. 보이는 내용은 민감 정보로
다룬다. 리터럴을 포함한 SQL 본문, 그리고 `/v1/query/<queryId>`로 보이는 소유자 세션(그룹, 클라이언트 주소, user agent,
세션 속성), 스테이지, 입력, 참조 테이블이 해당한다. 다른 사용자는 **자신의** 쿼리만 본다. Trino 484는 호출자가 쿼리 소유자이면 접근 통제를
건너뛴다(`AccessControlUtil`). Superset과 DAG 쿼리는 각자의 계정으로 실행된다. 로컬 Trino 484와 OPA로 확인했고
(REST API, 그리고 고정 인증을 쓴 Web UI 엔드포인트), 라이브 클러스터나 OAuth2/LDAP 구성에서는 확인하지 않았다.
인시던트 중에 `trino.rego`(생성물)를 고치거나 권한을 넓히지 않는다. 쿼리를 운영할 수 있는 주체는 `policies/`에서 정하는
소유자 결정이다.

접근 결정 기록은 OPA 로그를 읽는다(OPA는 `decision_logs.console: true`로 실행된다). Trino의 `opa.log-requests=true`는
DEBUG 레벨로만 쓰며, 여기서는 그 레벨을 켜는 설정이 없다.

```bash
kubectl -n iam logs deploy/opa --since=15m --tail=200
```

이 로그에는 사용자 이름과 쿼리 맥락이 들어 있을 수 있다. 가리지 않은 채 티켓에 붙이지 않는다.

## 즉시 완화

순서대로 하고 압박이 풀리면 멈춘다. 어느 것도 실행해 보지 않았다.

1. **쿼리 소유자가 취소한다.** 쿼리를 보낸 클라이언트(CLI `Ctrl-C`, 클라이언트의 중지 버튼, Airflow 태스크 중지)나 그
   사용자로 로그인한 Web UI에서 한다.
2. **`admins` 구성원이 종료한다**(다른 사용자의 쿼리). 본인으로 로그인한 Web UI에서 쿼리를 열어 *Kill*을 쓰거나, 본인
   자격증명으로 `PUT /v1/query/<queryId>/killed`(요청 본문이 소유자에게 보이는 사유) 또는
   `DELETE /v1/query/<queryId>`를 호출한다. 라이브 클러스터에서는 실행해 보지 않았다.

   `svc-dbt`, `svc-maintenance`를 포함한 서비스 계정의 쿼리도 종료할 수 있고, 해당 DAG는 재시도한다.
   - `iceberg_table_maintenance`(`retries: 1`, 5분 뒤): `optimize`나 `expire_snapshots`가 종료되면 그 테이블의 남은
     작업을 건너뛰고 다른 테이블을 계속한 뒤 실패한다. 재시도는 모든 테이블을 다시 실행한다. 종료된 `optimize`는 압축을
     커밋하지 않으며, 이미 쓴 파일은 참조되지 않은 채 남을 수 있다.
   - `dbt_shop_medallion`(`retries: 2`, 10분 간격): 종료된 모델은 실패하고 그에 의존하는 모델과 테스트는 건너뛰며, 재시도
     마다 전체 `dbt build`를 다시 한다. dbt-trino 기본값 `on_table_exists=rename`에서는 새 테이블을 만드는 중에 종료되면
     기존 테이블이 그대로다. rename이나 drop 단계에서 종료되면 테이블이 없어지거나 `__dbt_tmp`/`__dbt_backup` relation이
     남을 수 있다.

   따라서 한 번 종료해도 작업은 멈추지 않는다. 재시도를 막으려면 Airflow 태스크를 failed로 표시한다. 이 결과는 DAG와
   도구 기본값에서 읽은 것이며 실행해 보지 않았다.
3. 사용자와 대시보드 담당자에게 새로고침을 멈춰 달라고 하고, Airflow에서 다음 DAG 실행을 보류한다(DAG 일시정지는 실행
   중인 태스크를 멈추지 않는다). `CALL system.runtime.kill_query`는 계획에 넣지 않는다. `ExecuteProcedure`도 필요한데
   이를 허용하는 규칙이 없어 `admins`를 포함해 OPA가 거부한다.
4. **Trino 재시작(소유자 승인 필요): 실행 중인 모든 쿼리가 실패한다**(유지보수나 dbt 실행 포함).

   ```bash
   kubectl -n analytics delete pod -l app=trino,role=coordinator
   ```

   워커는 selector에 `role=worker`를 쓴다. 기존 파드가 종료되는 중에 대체 파드가 만들어질 수 있으므로 메모리가 먼저
   반환된다고 보장할 수 없다. `rollout restart`는 새 코디네이터를 기존 것 옆에 띄우므로 메모리가 부족한 노드에서는
   `Pending`에 머물 수 있다. 재시작은 증상만 완화하며 같은 쿼리가 다시 포화시킬 수 있다.

## 지속 변경 (Git으로만)

`beluga-data`는 `selfHeal: true`라 이 객체에 대한 `kubectl scale`, `edit`, `patch`는 되돌려진다. 차트를 바꾸고 머지한 뒤
ArgoCD가 동기화하게 한다. 수동 변경을 유지해야 하면 [GitOps break-glass](gitops-break-glass-ko.md)를 본다. 후보는
각각 용량을 먼저 확인하고 검토하는 설계 변경이다.

- 워커가 꺼져 있으면 켠다(`trino.workerEnabled`). replica를 더 늘리려면 템플릿 변경이 필요하다(`replicas: 1` 고정);
- 노드 용량 안에서 메모리와 CPU limit;
- 쿼리 메모리 제한이나 resource group(현재 없음);
- 대화형 부하와 겹치는 DAG 일정;
- Trino exporter와 알림, probe(현재 없음).

변경 뒤에는 Service와 게이트웨이 양쪽에서 데이터를 읽는 실제 쿼리로 확인한다. 메타데이터 전용 `SHOW TABLES`는 저장소
경로를 증명하지 않는다.

## 에스컬레이션과 기록

재시작이 반복되거나, 노드 메모리가 부족하거나, 권한 변경이 필요하면 저장소 소유자에게 에스컬레이션한다. 인시던트는
[mistakes-log](../mistakes-log.md)에 기록한다.

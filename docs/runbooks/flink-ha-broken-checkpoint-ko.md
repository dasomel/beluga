# Flink HA 손상 체크포인트 핸들 복구 런북

[English](flink-ha-broken-checkpoint.md) | 한국어

## 범위와 장애 배경

이 런북은 [이슈 #412](https://github.com/dasomel/beluga/issues/412)(2026-11-13 ~01:43 KST 호스트 전원 차단 뒤 2026-11-14 KST Colima 단일 노드에서 실측)에서 기록된 장애 모드와 [ADR-0011](../adr/0011-alerting-vmalert-alertmanager-ko.md)(`D-ALERT-21`)에 선언된 Flink 경보를 다룬다.

쓰기 도중 호스트나 스토리지 전원이 끊기면 SeaweedFS filer 메타데이터에는 Flink HA 체크포인트 상태 핸들이 남지만 실제 볼륨 청크(needle)가 디스크에 기록되지 않을 수 있다(**inferred(추론)**: 전원 차단 시점에 볼륨 플러시 전 승인된 쓰기와 부합). 재기동 시 Flink JobManager는 `s3a://beluga-lake/flink-system/ha/flink-cluster/`의 손상된 `completedCheckpoint*` 핸들을 읽다 `IOException` / `ConnectionClosedException`으로 실패하며, 실행 중인 잡이 0개인 채로 무한 `CrashLoopBackOff`에 빠진다.

2026-12-27 랩 전원 차단에서는 다른 경로도 나타났다. 저장소는 데이터를 유지했지만 ConfigMap의 핸들이 Flink가 이미 지운 이전 체크포인트를 가리켰다(**inferred(추론)**: k3s 데이터스토어가 마지막 커밋을 잃음, [#872](https://github.com/dasomel/beluga/issues/872)). 증상은 같다. 이때는 더 새로운 `completedCheckpoint*` 객체와 `chk-<n>` 디렉터리가 남아 있을 수 있으며, `repair`는 이를 사용하지 않는다.

## 증상과 경보

### 경보 규칙 (`gitops/charts/beluga-platform/files/observability/rules/pipeline.yml`)

| 경보 이름 | 식 (PromQL) | 지속 시간 / 심각도 | 의미 |
|---|---|---|---|
| `FlinkNoRunningJobs` | `up{job="flink"} == 0 or absent(flink_jobmanager_numRunningJobs{job="flink"}) or flink_jobmanager_numRunningJobs{job="flink"} < 1` | `5m` / `critical` | JobManager Prometheus 엔드포인트(`Service/flink-cluster-metrics` 경유 `:9249`)가 다운/비응답이거나 `RUNNING` 잡 수가 0개임 |
| `FlinkJobManagerRestarting` | `changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2 or resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2` | `5m` / `warning` | 15분 동안 Flink 컨테이너 시작 시각이 2회 이상 바뀌었거나 JobManager JVM 가동 시간이 2회 이상 리셋됨 |
| `FlinkCheckpointsStalled` | `changes(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink"}[10m]) == 0` | `5m` / `critical` | 보고되는 잡이 10분 동안 체크포인트를 하나도 완료하지 못함. Iceberg 싱크는 체크포인트에서만 커밋하므로 잡이 `RUNNING`으로 보여도 테이블에 새 데이터가 들어오지 않는다 (D-ALERT-29) |
| `FlinkCheckpointsFailing` | `changes(flink_jobmanager_job_numberOfFailedCheckpoints{job="flink"}[15m]) >= 3` | `5m` / `warning` | 15분 동안 실패한 체크포인트 수가 3회 이상 바뀜. 커밋이 지연되고 곧 정지로 이어질 수 있다. VictoriaMetrics는 새 시리즈의 첫 샘플도 변화로 세므로, 잡 재제출이나 JobManager 재시작 후 15분 안에는 실제 실패 2회로도 경보가 난다 |
| `FlinkJobMissing` | 기대 SQL 잡마다 `absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="<name>"})` (`up{job="flink"} == 1`일 때만) | `10m` / `critical` | JobManager는 수집되는데 기대하는 SQL 잡의 잡별 시리즈가 없음(FAILED, CANCELED 또는 재제출 안 됨) (D-ALERT-30) |

### 로그 징후 (#412 실측)

`kubectl -n streaming logs -l app=flink-cluster,component=jobmanager` 출력:

```text
org.apache.flink.util.FlinkException: Could not retrieve checkpoint 11593 from state handle under checkpointID-0000000000000011593. This indicates that the retrieved state handle is broken. Try cleaning the state handle store.
...
Caused by: org.apache.http.ConnectionClosedException: Premature end of Content-Length delimited message body (expected: 6,640; received: 0)
```

대상 경로는 `s3a://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint7747805683f9`였다. 2026-11-13 장애에서는 JobManager가 약 18시간 동안 43회 재시작하며 스트리밍 잡이 하나도 돌지 않았다.

## 진단 절차 (읽기 전용 우선)

모든 `kubectl` 실행 전 격리된 kubeconfig를 만든다(공유 `~/.kube/config` 수정 금지; Colima는 [colima-single-node-ko.md](../colima-single-node-ko.md)의 격리 터널 kubeconfig 사용):

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
```

### 1. Flink 파드 상태와 JobManager 로그 확인

```bash
kubectl -n streaming get flinkdeployment,pods -o wide
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager --tail=200
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager --previous --tail=200 || true
```

깨진 것으로 보고된 `checkpointID-<19자리-순번>` 키와 `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*` 경로를 확인한다.

### 2. `streaming` 네임스페이스의 Kubernetes HA ConfigMap 확인

`high-availability.type: kubernetes`(`gitops/charts/beluga-data/templates/05-flink-operator.yaml:28-30`)에서 Flink는 `streaming` 네임스페이스의 ConfigMap에 HA 핸들을 저장한다:

- `flink-cluster-cluster-config-map`: 클러스터 리더 선출 항목과 `s3://beluga-lake/flink-system/ha/flink-cluster/submittedExecutionPlan*`를 가리키는 `executionPlan-<jobid>` 참조를 보관한다(Flink 1.x는 `jobGraph-<jobid>`와 `submittedJobGraph*`).
- `flink-cluster-<jobid>-config-map` (제출된 잡당 1개 — Beluga 세션 클러스터의 세 잡 `beluga-events_sessionization`, `beluga-cdc_orders`, `beluga-cdc_customers`에 대응하는 3개): `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*`를 가리키는 `checkpointID-<19자리-순번>` 키, `counter`, 잡 리더 키를 보관한다.

HA ConfigMap과 키 목록 조회(읽기 전용):

```bash
for cm in $(kubectl -n streaming get configmap -o name | grep -E '^configmap/flink-cluster-'); do
  echo "=== ${cm} ==="
  kubectl -n streaming get "${cm}" -o jsonpath='{.data}' | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(sorted(d.keys())))'
done
```

### 3. SeaweedFS 청크 무결성 검사 (`weed shell` `fs.verify`)

`/buckets`(`beluga-lake/flink-system/ha/flink-cluster/` 및 `beluga-lake/flink-system/checkpoints/`) 아래 SeaweedFS 볼륨 청크가 읽히는지 확인한다:

```bash
kubectl -n storage exec seaweedfs-0 -- sh -c 'printf "fs.verify /buckets\n" | weed shell'
```

2026-11-14 #412 실측에서는 `fs.verify /buckets`가 24,577개 파일을 검사해 전원 차단 시점에 기록된 Flink 파일 4개(`flink-system/ha/flink-cluster/completedCheckpoint*` 핸들 3개와 `flink-system/checkpoints/fa8ed8f8…/chk-11593/_metadata` 1개)에서 청크 누락(`not found, at volume server`)을 보고했으며, Iceberg 데이터·메타데이터 파일은 실패가 없었다.

### 4. 체크포인트 정지 또는 반복 실패 (`FlinkCheckpointsStalled` / `FlinkCheckpointsFailing`, D-ALERT-29)

잡은 여전히 `RUNNING`일 수 있고, 해당 Iceberg 테이블에만 커밋이 들어오지 않는다. 읽기 전용 점검:
잡 목록을 확인하고, 체크포인트 수와 완료되지 않은 시도의 실패 메시지를 읽고(REST 이력은 최근 10회,
30초 간격으로 약 5분만 보관한다), 각 vertex의
backpressure를 확인한 뒤, TaskManager 로그에서 체크포인트·S3·Iceberg 커밋 경고와 오류를 찾는다(일상적인 INFO 커밋 줄은 걸러낸다):

```bash
B=/api/v1/namespaces/streaming/services/flink-cluster-rest:8081/proxy
kubectl get --raw "$B/jobs/overview" | python3 -c 'import json,sys; [print(j["jid"], j["name"], j["state"]) for j in json.load(sys.stdin)["jobs"]]'
J=<경보 job_name에 해당하는 jid>
kubectl get --raw "$B/jobs/$J/checkpoints" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["counts"]); f = (d.get("latest") or {}).get("failed"); print("latest failed:", f and (f["id"], (f.get("failure_message") or "")[:200])); [print(h["id"], h["status"], h.get("failure_message", "")[:200]) for h in d["history"] if h["status"] != "COMPLETED"]'
for V in $(kubectl get --raw "$B/jobs/$J" | python3 -c 'import json,sys; print(" ".join(v["id"] for v in json.load(sys.stdin)["vertices"]))'); do
  kubectl get --raw "$B/jobs/$J/vertices/$V/backpressure" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("status"), d.get("backpressureLevel"))'
done
kubectl -n streaming logs -l component=taskmanager --prefix --tail=5000 | grep -E " (WARN|ERROR) " \
  | grep -iE "checkpoint|S3|Commit|Iceberg|timeout|refresh|ExpiredSignature" | grep -v "Not authorized: invalid_client" | tail -40
# 토큰 갱신 잡음(아래 설명)은 따로 센다:
kubectl -n streaming logs -l component=taskmanager --prefix --since=15m --tail=-1 | grep -c " WARN .*Not authorized: invalid_client"
# JobManager는 체크포인트 트리거·만료·거절 메시지를 남긴다:
kubectl -n streaming logs deploy/flink-cluster --tail=5000 | grep -iE "(fail|expired|declin)[a-z]* .*checkpoint|checkpoint.*(fail|expired|declin)" | tail -20
```

규칙적으로 반복되는 동안은 알려진 잡음이다: 스택에 `OAuth2Util.refreshToken`이 있는
`WARN org.apache.iceberg.util.Tasks - Retrying task after failure: Not authorized: invalid_client`.
Iceberg 1.7.1 클라이언트는 Lakekeeper/서명 토큰(client credentials, `expires_in=300`)을 만료 직전에
RFC 8693 토큰 교환으로 갱신한다. 첫 시도는 현재 bearer 토큰만 실어 Keycloak이 `invalid_client`로
답하고, Iceberg가 이를 다섯 번 재시도한다(WARN 다섯 줄). 그다음 클라이언트 Basic 자격증명으로 토큰 교환을
다시 하며, 이는 Keycloak 클라이언트 `flink`에 `standard.token.exchange.enabled=true`가 있을 때만
성공한다. 2026-11-28 실측: 인증 세션마다 4~5분에 다섯 줄 한 묶음(두 TaskManager 합쳐 주기당 약 25줄,
위 카운트 명령은 15분에 75~100, 즉 3~4주기. 인증 세션 수, 곧 TaskManager와 잡 수에 비례한다), `Failed to clean up on failure` ERROR 없음, 모든 체크포인트 완료.

체크포인트 실패·정지와 함께 다음 중 하나라도 보이면 원인으로 본다:
`ERROR org.apache.iceberg.util.Tasks - Failed to clean up on failure`가 나타남(Basic 자격증명 토큰 교환도
거부됨, 예: `Standard token exchange is not enabled`, 이후 Iceberg는 갱신을 더 예약하지 않음), 규칙적인 묶음이 멈춤, Lakekeeper나 S3 서명기가 401/`ExpiredSignature`를 반환, 클라이언트
`flink`에 `standard.token.exchange.enabled`가 없음. 이것이 [`keycloak-clients.yaml` 5b 단계](../../gitops/charts/beluga-platform/templates/keycloak-clients.yaml)에
기록된 실제 장애이며, 그때도 client-credentials 토큰 요청은 성공했으므로 그 요청이 된다고 이 원인을
배제할 수 없다.

대표 원인과 다음 단계: 실패 메시지가 S3/SeaweedFS 관련이면 `storage` 파드와 진단 3번(`fs.verify`)을
확인한다. Lakekeeper/Iceberg 커밋 충돌이면 `lakehouse` 로그를 본다(`iceberg_table_maintenance` 실행과
잠시 충돌할 수 있다). REST API가 보고하는 backpressure 수준(`ok`/`low`/`high`)이 `high`인 체크포인트
타임아웃이면 싱크 지연이나 Kafka 따라잡기가 원인이다. 잡이 재시작을 반복하면 위 HA 절차를 본다.
Kafka가 커밋되지 않은 오프셋을 보존하는 동안 데이터는 유실되지 않는다. 소스는 커밋된 그룹 오프셋에서
재개하고, 소스가 읽는 토픽(`cdc.shop.public.orders`, `cdc.shop.public.customers`,
`events.clickstream`)은 7일을 보존한다(`retention.ms` 604800000으로 선언한 KafkaTopic, D-KT-1).
그 이후에는 `earliest` 재설정 때문에 조용한 공백이 생기므로 7일 안에 충분히 여유를 두고, 또는 원인이
불명확하면 에스컬레이션한다. 상태를 폐기하는 복구는 아래처럼 승인이 필요하다.

## 자동 점검: `ha-handle-guard` init 컨테이너 (D-FHA-1, #412)

JobManager 파드는 Flink를 시작하기 전에 init 컨테이너(`ha-handle-guard`, 스크립트
`gitops/charts/beluga-data/files/flink-ha-handle-guard.py`)를 실행합니다. 이 컨테이너는
`flink-cluster-<jobid>-config-map` ConfigMap의 모든 `checkpointID-*` 핸들을 읽고, 각 핸들이
가리키는 `completedCheckpoint*` 객체를 끝까지 읽어 봅니다.

다음이 모두 성립할 때만 핸들을 **깨진 것으로 확정**합니다.

- 핸들이 `s3://<bucket>/<systemPrefix>/ha/flink-cluster/` 바로 아래의 객체로 해석된다.
- 유예 시간(`flink.haHandleGuard.graceSeconds`, 기본 300초, 최소 60초, 15초마다 확인, 최소 두 번)
  내내 그 객체 읽기가 같은 방식으로 실패한다(HTTP 404, 빈 본문, 또는 `Content-Length`보다 짧은
  본문: #412에서 측정한 두 형태).
- 매 확인마다 같은 HA 디렉터리의 잡 참조 객체(`executionPlan-*`, Flink 1.x는 `jobGraph-*`)를 읽는 대조 읽기가 성공한다. 즉 저장소가
  데이터를 제공하고 있고, 저장소 기동 경합이 아니다.

인증 오류(403), 5xx, 네트워크 오류, 해석할 수 없는 핸들, 대조 객체 없음은 로그만 남기고 그대로
둡니다. 가드는 잡 참조, `counter`, 리더 키를 건드리지 않고, 전체 기한(`startupWaitSeconds` +
`graceSeconds` + 300초)이 있으며, 항상 0으로 종료합니다.

그다음 동작은 `flink.haHandleGuard.mode`에 따릅니다.

| 모드 | 동작 |
|---|---|
| `report` | 확정된 깨진 핸들과 정확한 `kubectl patch`·파드 삭제 명령을 로그에 남깁니다. 아무것도 바꾸지 않으므로, 운영자가 아래 복구를 실행할 때까지 JobManager는 계속 재시작하고 세션 클러스터의 모든 잡이 내려가 있습니다. |
| `repair`(기본, D-FHA-2) | 원래 값을 ConfigMap `flink-cluster-ha-guard-backup`에 저장한 뒤(키 `<UTC 시각>.<jobid>.<checkpointID 키>`, 최근 30개 유지), 확인했던 값을 먼저 test하는 JSON patch로 키를 제거합니다. 백업이 실패하거나 API가 패치를 거부하면(핸들이 바뀜, 409/422/403) 핸들은 그대로 두고 다음 핸들로 넘어갑니다. |
| `off` | init 컨테이너와 스크립트 ConfigMap을 렌더링하지 않습니다. |

`repair`는 아래의 상태 폐기 복구를 사람 없이 수행하는 것입니다. 해당 잡은 그 체크포인트의 상태 없이
재시작하며, 데이터 보장 범위는 다음 절들에 적힌 대로입니다. 아래 라이브 시험 뒤 2026-11-30에
소유자가 기본값으로 승인했습니다(D-FHA-2). 사람이 판단하게 하려면
`flink.haHandleGuard.mode: report`로 둡니다.

### 콜드 부트

호스트나 VM이 재부팅된 뒤에는 SeaweedFS, 클러스터 DNS, API 서버가 응답하기 전에 JobManager 파드가
시작될 수 있습니다. init 컨테이너는 메인 컨테이너가 재시작할 때 다시 실행되지 않으므로, 가드가 곧바로
포기하면 핸들을 영영 확인하지 못합니다. 그래서 가드는 먼저 HA ConfigMap 목록 조회와 대조 읽기가 성공할
때까지 최대 `flink.haHandleGuard.startupWaitSeconds`(기본 600, 0-3600)초를 기다린 뒤 판정합니다.
기다림이 끝나도 안 되면 `gave up after waiting ...`을 로그에 남기고, 아무것도 바꾸지 않고 Flink를
시작시킵니다. 이 경우 저장소가 올라온 뒤 JobManager 파드를 삭제해 가드를 다시 실행하거나, 수동 절차를
따르십시오.

### 한계

- `no checkpoint handles to check (N ConfigMaps listed, M job references)`는 첫 체크포인트
  전에만 정상입니다. 체크포인트를 완료한 잡이 있다면 숫자와 관계없이 Flink가 이름을 바꿨을 가능성이 큽니다.
- init 컨테이너는 파드가 생성될 때 실행되고, 메인 컨테이너가 재시작할 때는 실행되지 않습니다.
  실행 중인 파드에서 깨진 핸들(파드 재생성 없이 저장소가 데이터를 잃은 경우)은 파드를 삭제해야
  확인됩니다: `kubectl -n streaming delete pod -l app=flink-cluster,component=jobmanager`.
- 대조 읽기는 저장소가 HA 객체 *일부*를 제공함을 보여 줄 뿐입니다. 볼륨 서버가 여러 대인 구성에서는
  유예 시간보다 오래 내려가 있는 서버의 객체가 소실된 것처럼 보입니다. 그런 구성은 `report`를
  유지하거나, `graceSeconds`를 예상되는 가장 긴 볼륨 서버 중단보다 충분히 크게 잡으십시오. 랩은 볼륨
  서버가 하나입니다.
- 깨진 `executionPlan-*` 핸들은 다루지 않습니다(대조 객체로 씁니다).
- 가드 파드는 NetworkPolicy를 통과해 저장소에 닿으려면 `app=flink-cluster` 라벨이 필요합니다. 라벨
  없이 실행한 복제본은 모든 객체를 `unknown`으로 보고 아무것도 바꾸지 않습니다.

### 확인할 것

```bash
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager -c ha-handle-guard
kubectl -n streaming get configmap flink-cluster-ha-guard-backup -o yaml   # repair 모드 제거가 있었을 때만 존재
```

제거된 핸들을 되돌리려면(객체가 다시 읽힐 때만 의미가 있음) JobManager를 멈추고, 저장된 값을 해당 잡
ConfigMap의 원래 `checkpointID-*` 키에 넣은 뒤 다시 시작합니다.

**증거 등급:** 단위 테스트(`tests/test_flink_ha_handle_guard.py`: 판정, 콜드 부트 대기, 404와 잘린
본문 형태의 실제 HTTP 읽기, 가짜 API 서버를 상대로 한 Kubernetes 쓰기 경로, 실제 핸들 값 파싱 픽스처,
렌더 계약)가 `make validate`에서 실행됩니다. 2026-11-30 라이브 측정(report 모드, `flink`
ServiceAccount와 `app=flink-cluster` 라벨을 단 일회성 파드): SeaweedFS에 대한 S3 요청 서명과 핸들
파싱이 동작해 현재 핸들 3개가 모두 `readable (N bytes)`였고, 라벨이 없을 때는 저장소 NetworkPolicy가
읽기를 막아 모든 핸들이 `unknown (URLError)`였으며 아무것도 제거되지 않았습니다. 오퍼레이터의
`jobManager.podTemplate` 병합은 같은 날 확인했습니다(init 컨테이너가 들어가고 메인 컨테이너는 그대로).
파손과 복구의 종단 시험은 아래에 기록합니다.

### 라이브 복구 시험 (2026-11-30, Vagrant 랩; D-FHA-2)

핸들 하나를 일부러 깨뜨리고 두 모드를 모두 실행했습니다. 시각은 UTC입니다.

| 시각 | 단계 | 관찰 |
|---|---|---|
| 13:00:06 | 기준선 | 잡 3개 RUNNING; `lake.orders` 1001행, `order_id` 고유 1001, 중복 id 0; Postgres `shop.orders` 1001 |
| 13:00:38 | 파손 | `beluga-cdc_orders`(`8f4cf3a7…`)가 `checkpointID-…8685`로 바뀐 직후, 그 객체 `completedCheckpointfe64e87f2447`을 서명된 S3 DELETE로 삭제(204, 이후 probe는 404) |
| 13:00:39 | JobManager 파드 삭제 | 이전 컨테이너는 13:00:45에 종료; 키는 여전히 `…8685` |
| 13:00:43 | init 컨테이너, `report`(당시 차트 기본값) | 핸들 2개 `readable`, 깨진 핸들 `broken (HTTP 404)` |
| 13:05:44 | 유예 종료(300초) | `confirmed broken (HTTP 404); report mode, left alone … Command: kubectl -n streaming patch configmap …`. 키는 그대로, 백업 ConfigMap 없음 |
| 13:05:58 | 메인 컨테이너 Running | 13:06:18까지 한 번 재시작. 13:06:04~13:06:27에 돈 컨테이너가 13:06:22에 `Could not retrieve checkpoint 8685 from state handle under checkpointID-0000000000000008685` / `FileNotFoundException`, `Fatal error occurred in the cluster entrypoint`를 남기고 종료 코드 239로 끝남. **JobManager 전체**가 재시작을 반복해(총 6회) 해당 잡뿐 아니라 세션 클러스터의 잡 3개가 모두 내려감 |
| 13:07:02 | 같은 스크립트를 `GUARD_MODE=repair`, 유예 300초로 일회성 파드에서 실행(`flink` ServiceAccount, `app=flink-cluster` 라벨, init 컨테이너와 같은 securityContext·env) | 판정 3개 동일 |
| 13:12:03 | 복구 | `confirmed broken (HTTP 404); removed. Original value saved in ConfigMap flink-cluster-ha-guard-backup`. 백업 키 `20261130T131203Z.8f4cf3a7….checkpointID-0000000000000008685`(952바이트); 잡 ConfigMap에는 `counter`만 남음 |
| 13:12:56 | 같은 파드의 다음 CrashLoopBackOff 재시작(컨테이너 시작 시각; 파드 삭제 없음) | 13:13:06에 `Successfully recovered 3 persisted job graphs`; 13:13:07에 `cdc_orders`는 `Found 0 checkpoints`, 나머지 둘은 각 1개 |
| 13:13:10 | 복구 완료 | 잡 3개가 원래 잡 ID와 HA ConfigMap 그대로 RUNNING. `cdc_customers`는 체크포인트 8681, `events_sessionization`은 8683에서 복원; `cdc_orders`는 `restored: 0`으로 시작 |

- **중단 시간:** 잡 3개 모두 12분 31초(13:00:39~13:13:10). 유예 시간이 두 번(report, 이어서 repair)
  돌았기 때문입니다. init 컨테이너가 `repair`로 돌면 유예 한 번과 기동 시간입니다.
- **데이터 영향:** 네 가지 수치를 전후로 비교했고 모두 그대로였습니다. `lake.orders` 행 수 1001,
  `order_id` 고유 수 1001, 두 번 이상 나오는 id 0, Postgres `shop.orders` 행 수 1001입니다. id
  집합과 행 내용은 비교하지 않았으므로, 빠지거나 오래된 주문이 없다는 것까지 보인 것은 아닙니다.
  위에서 추론한 대로 upsert 싱크가 커밋된 Kafka 그룹 오프셋부터 다시 읽은 것과 맞는 결과입니다.
  `lake.customers`와 `lake.events_enriched`는 깨뜨리지 않았고 측정하지 않았습니다. append 전용인
  `events_enriched`의 중복 위험은 여전히 추론입니다.
- **이후 체크포인트:** 약 4시간 뒤 잡 3개는 완료 474~475개, 실패 1~2개였습니다(언제 실패했는지는
  보지 않았습니다).
- **GitOps 부수 효과:** 재시작 반복 중에 시작된 ArgoCD 동기화는 JobManager가 돌아올 때까지
  `flink-sql-submit` 훅("Flink REST API not ready yet")에서 기다렸고, 이후 잡 3개를 모두 이미
  RUNNING으로 건너뛰어 동기화가 성공했습니다. 다시 제출된 잡은 없습니다.
- 이후 `tests/03-stream-iceberg.sh`와 `tests/29-cdc-slot-wal-retention.sh`가 통과했습니다(17:15Z경
  다시 실행해 출력을 다른 시험 증거와 함께 보관).
- **증거에 대한 주:** 백업 후 제거라는 *순서*는 라이브로 관찰하지 않았습니다. 두 최종 상태(백업 항목
  존재, 키 없음)는 관찰했고, 순서는 코드와 가짜 API 서버 테스트에 근거합니다. 13:06:22의 Flink 로그
  줄은 시험 중 이전 컨테이너 로그에서 읽은 것이며 그 로그는 저장하지 않았습니다. 나머지 시각은 저장한
  출력, 파드 상태, 현재 컨테이너 로그에서 가져왔습니다.
- **측정하지 않은 것:**
  - *init 컨테이너 안에서* 도는 복구(기본값이 아직 `report`였으므로 같은 스크립트와 신원의 일회성
    파드로 실행)
  - 콜드 부트 대기(`startupWaitSeconds`): 시험 내내 저장소와 API 서버가 떠 있었습니다
  - 첫 장애의 형태, 즉 본문이 잘리거나 needle이 없는 객체. 깨끗한 404만 주입했습니다. SeaweedFS가
    그런 객체에 5xx나 연결 리셋으로 답하면 가드는 `unknown`으로 분류해 복구하지 않으므로, 이 기본값은
    도움이 되지 않습니다
  - 핸들 두 개 동시 파손, 실제 저장소 손실

report 모드는 사람이 조치할 때까지 모든 잡을 내려 두고, 복구는 설계대로 동작했으므로 D-FHA-2부터
차트 기본값은 `repair`입니다. `report`는 볼륨 서버가 여러 대인 저장소용으로 남깁니다(한계 참고).

## 복구 절차 (상태 폐기 복구 — 소유자/운영자 승인 필요)

> [!WARNING]
> `flink-cluster-<jobid>-config-map`에서 `checkpointID-*` 키를 제거하는 것은ConfigMap에 읽을 수 있는 이전 체크포인트 핸들이 없을 때 **체크포인트 상태를 버리는 복구(state-discarding recovery)** 다. 클러스터 ConfigMap을 변경하기 전 명시적 승인을 받고 백업 본을 보존하며, `executionPlan-*`(Flink 1.x는 `jobGraph-*`)·`counter`나 임의의 키는 절대 삭제하지 않는다.

[이슈 #412](https://github.com/dasomel/beluga/issues/412)에서 수행한 절차 그대로 실행한다:

### 1단계: 세 `flink-cluster-<jobid>-config-map` ConfigMap 백업

```bash
BACKUP_DIR="/tmp/flink-ha-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "${BACKUP_DIR}"
for cm in $(kubectl -n streaming get configmap -o name | grep -E '^configmap/flink-cluster-[0-9a-f]{32}-config-map$'); do
  name="${cm#configmap/}"
  kubectl -n streaming get configmap "${name}" -o yaml > "${BACKUP_DIR}/${name}.yaml"
  echo "Backed up ${BACKUP_DIR}/${name}.yaml"
done
```

### 2단계: 영향받은 각 ConfigMap에서 깨진 `checkpointID-…` 키 제거

JobManager 예외 로그와 `fs.verify /buckets`로 확인한 읽기 불가 `completedCheckpoint*` 객체를 가리키는 `checkpointID-<seq>` 키만 제거하고, 나머지 키(`counter`, 리더 키 등)는 그대로 보존한다:

```bash
# <jobid>와 checkpointID-0000000000000011593을 진단에서 확인한 실제 값으로 바꾼다:
kubectl -n streaming patch configmap "flink-cluster-<jobid>-config-map" \
  --type=json -p='[{"op":"remove","path":"/data/checkpointID-0000000000000011593"}]'
```

### 3단계: JobManager 파드를 삭제해 재생성

```bash
kubectl -n streaming delete pod -l app=flink-cluster,component=jobmanager
kubectl -n streaming rollout status deployment/flink-cluster --timeout=180s
```

## 상태 없이 재시작할 때 소실되는 데이터 보장 범위

깨진 `checkpointID-…` 핸들을 제거하고 유효한 보존 체크포인트가 남지 않으면 JobManager는 `restored: 0`을 기록하며 각 잡을 저장된 `executionPlan`으로부터 상태 없이 재시작한다:

1. **Kafka 소스 오프셋 재개 (레포 선언 및 #350/#412 실측)**:
   - 세 SQL 파이프라인(`gitops/charts/beluga-data/files/flink-sql/{cdc_customers,cdc_orders,events_sessionization}.sql`)은 모두 `'scan.startup.mode' = 'group-offsets'`, `'properties.auto.offset.reset' = 'earliest'`, 잡별 고정 컨슈머 그룹(`flink-cdc-customers-group`, `flink-cdc-orders-group`, `flink-events-sessionization-group`; `tests/13-flink-sql-idempotent.sh:91-98`이 강제)을 사용한다.
   - Flink 체크포인트 상태 없이(`restored: 0`) 잡이 재시작되면 Kafka 소스는 토픽 처음(`earliest-offset`)이 아니라 이전 완료 체크포인트 시점에 Kafka 컨슈머 그룹에 마지막으로 커밋된 오프셋에서 재개한다.
2. **상태 손실 구간에 걸친 Iceberg 적재 보장 (inferred / 추론)**:
   - **Inferred(추론, 레포 내 자동 장애 주입 테스트로 직접 측정되지 않음)**: **상태 폐기 복구 구간에 걸쳐 Iceberg로의 정확히 한 번(exactly-once) 적재는 보장되지 않는다.**
   - **Inferred(추론)**: Kafka 컨슈머 그룹에 마지막으로 커밋된 오프셋 이후의 레코드(손상된 체크포인트 직전 인메모리 연산자 상태에 머물렀거나 2단계 커밋 경계에 걸친 레코드)는 Kafka 그룹 오프셋부터 다시 읽히며, 체크포인트에만 있던 인메모리 상태는 유실된다:
     - `lakekeeper.lake.customers`(`cdc_customers.sql:46-56`)와 `lakekeeper.lake.orders`(`cdc_orders.sql:47-58`)는 `PRIMARY KEY (...) NOT ENFORCED`와 `'write.upsert.enabled' = 'true'`를 선언하므로, 마지막 커밋된 Kafka 그룹 오프셋 이후 꼬리 CDC 이벤트가 재생되더라도 동일 기본 키로 멱등 덮어쓰기된다(**inferred**).
     - `lakekeeper.lake.events_enriched`(`events_sessionization.sql:52-61`)는 `PRIMARY KEY (user_id, window_start) NOT ENFORCED`만 선언하고 `'write.upsert.enabled' = 'true'`가 없는 append 전용 싱크이므로, 마지막 커밋된 Kafka 그룹 오프셋과 이미 커밋된 Iceberg 스냅샷 사이의 꼬리 구간이 재생될 때 중복 행이 생길 수 있으며 폐기된 체크포인트의 인메모리 상태는 유실된다(**inferred**).

## 복구 후 검증 방법

1. **JobManager·TaskManager 파드 및 3개 잡 `RUNNING` 확인**:
   ```bash
   kubectl -n streaming get pods -l app=flink-cluster
   JM_POD="$(kubectl -n streaming get pod -l app=flink-cluster,component=jobmanager -o jsonpath='{.items[0].metadata.name}')"
   kubectl -n streaming exec "${JM_POD}" -- curl -sf http://localhost:8081/jobs/overview
   ```
   `beluga-events_sessionization`, `beluga-cdc_orders`, `beluga-cdc_customers` 세 잡이 모두 `"state":"RUNNING"`인지 확인한다.

2. **새 체크포인트 완료(`counts.completed > 0`) 확인**:
   체크포인트 주기는 `30s`(`05-flink-operator.yaml:13`)다. 30~60초 뒤 `/jobs/<jid>/checkpoints`에서 완료 카운트가 증가하는지 확인한다:
   ```bash
   for jid in $(kubectl -n streaming exec "${JM_POD}" -- curl -sf http://localhost:8081/jobs | python3 -c 'import json,sys; print(" ".join(j["id"] for j in json.load(sys.stdin)["jobs"]))'); do
     echo "=== job ${jid} ==="
     kubectl -n streaming exec "${JM_POD}" -- curl -sf "http://localhost:8081/jobs/${jid}/checkpoints" | python3 -c 'import json,sys; c=json.load(sys.stdin)["counts"]; print(c)'
   done
   ```

3. **스트리밍-Iceberg E2E 및 경보 파이프라인 검증 스크립트 실행**:
   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/03-stream-iceberg.sh
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/31-alerting-pipeline.sh
   ```

## `state.checkpoints.num-retained`만 늘려도 해결되지 않는 이유

Apache Flink 1.20(`org.apache.flink.runtime.checkpoint.DefaultCompletedCheckpointStore.recover()`)은 HA 복구 시 `flink-cluster-<jobid>-config-map`에 남아 있는 **모든** `checkpointID-*` 상태 핸들을 순회하며 각각 `retrieveCompletedCheckpoint(checkpointStateHandle)`로 S3 메타데이터 객체를 읽어 인메모리 `completedCheckpoints` 큐를 재구성한 뒤 최신 체크포인트를 고른다.

보존된 `checkpointID-*` 핸들 중 **하나라도** `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*`의 깨진(청크 누락/절단) S3 객체를 가리키면 `retrieveCompletedCheckpoint`가 즉시 예외를 던져 복구 전체가 중단된다 — Flink는 깨진 최신 핸들을 건너뛰고 이전 체크포인트(`checkpointID-(N-1)`)로 자동 폴백하지 않는다. 따라서 `state.checkpoints.num-retained`만 늘려도 깨진 최신 핸들이 ConfigMap에 남아 있는 한 동일하게 CrashLoop가 발생한다.

## Flink 저장소의 경로별 fsync 규칙 (#412, 4.41의 S3 PUT에는 효과 없음)

**실측(저장소/렌더):** `01a-seaweedfs-flink-fsync.yaml`의 멱등 Sync hook은
wave 0 `lakekeeper-bootstrap`의 lake 버킷 생성 뒤 wave 1에서
`fs.configure -locationPrefix=... -fsync -apply`를 실행한다. 기본 위치는
`/buckets/beluga-lake/flink-system/`이며 HA·checkpoint 경로와 같은
`flink.storage.bucket`, `flink.storage.systemPrefix` 값에서 파생한다.
`fs.configure` 결과를 출력하고 정확한 위치에 `fsync: true`가 없으면 실패한다.
FlinkDeployment는 wave 0을 유지하므로 복구와 독립적이며, 최초 설치에서는 hook
성공 전 쓰기 창이 남는다. 기존 손상 핸들은 복구하지 않는다. hook 완료는 규칙이
설정됐다는 뜻일 뿐이며 Flink의 S3 쓰기를 내구적으로 만들지 않는다(아래 스크래치
크래시 테스트 참고).

**추론(내구성 효과) — SeaweedFS 4.41의 S3 PUT에 대해서는 2026-11-30에 반증됨. 아래
"규칙의 스크래치 크래시 테스트" 참고. 기록으로 남긴다:** fsync는 해당 PUT마다 디스크 동기화를 기다려, 승인됐지만
볼륨에 영속화되지 않은 쓰기 창을 줄인다. 파일시스템·장치·VM 장애 생존이나
filer 메타데이터와 볼륨 데이터의 원자성을 보장하지 않고 기존 missing needle도
고치지 않는다. Flink가 손상된 HA 핸들을 허용하게 만들지 않으므로 남은 손상은
위 복구 절차로 처리한다. `D-FSYNC-1`은 Iceberg 데이터 PUT의 디스크 동기화 비용을
피하려고 기본 적용을 Flink 제어 상태로 제한한다. 탈출구는
`seaweedfs.fsyncPrefixes`에 템플릿 형태의 절대 버킷 경로를 추가하는 것이며
Flink 위치는 필수다. 목록에서 제거해도 이미 적용된 SeaweedFS 규칙은 삭제되지
않으므로 명시적 삭제는 별도 검토한다. 이 규칙은 전체 저장소 fsync를 도입하지 않는다. 아래
D-FSYNC-4가 다른 방식으로 도입한다.

**실측(저장소 조사):** SeaweedFS는 `weed server -dir=/data`로 실행되고
`/data`에 `seaweedfs-data` PVC를 마운트한다. 차트에는 `filer.toml`이나 명시적
filer store 경로가 없다. **추론·오프라인 미검증:** `fs.configure`는 컨테이너
로컬 파일 대신 filer entry `/etc/seaweedfs/filer.conf`에 설정을 저장하며,
내장 filer store는 PVC에 영속화될 것으로 예상한다. 실제 내장 store 디렉터리와
재시작 후 보존은 배포된 4.41에서 확인해야 한다. PVC 마운트만으로 증명되지 않는다.

**To confirm live (이번 변경에서 미실행):** hook 완료와 로그의 정확한 위치·
`fsync: true`를 확인하고
`KUBECONFIG=<격리-config> bash tests/09-seaweedfs-authz-live.sh`를 실행한다.
운영자가 승인한 SeaweedFS pod 재시작 뒤 **ArgoCD sync가 규칙을 재적용하기 전**
같은 검사를 반복하고 filer store 위치를 조사한다. 새 Flink checkpoint와 복구도
별도 확인한다. 정적 검사는 전원 차단 내구성을 증명하지 않는다. hook은 저장소의
SeaweedFS 4.41 이미지 태그를 재사용한다. 검증된 digest는 로컬에 없어 추가 확보가 필요하다.

### 규칙의 스크래치 크래시 테스트 (2026-11-30 실측: 규칙은 손실을 막지 못한다)

`scripts/ops/seaweedfs-fsync-crash-test.sh`는 "SeaweedFS가 S3 PUT에 200을 답한 뒤 페이지 캐시가
사라져도 객체를 읽을 수 있는가"를 플랫폼의 SeaweedFS를 건드리지 않고 확인한다. 사이클마다 루프
파일 위 device-mapper 장치의 새 XFS 파일시스템에 일회용 SeaweedFS(같은 이미지)를 띄우고, 6,640바이트
객체 20개를 쓴 뒤 장치를 `flakey ... drop_writes`로 바꾼다. 그다음 SeaweedFS를 SIGKILL하고
언마운트한 뒤, 장치를 되돌려 다시 마운트하고 모든 객체를 다시 읽는다. 크래시 직전에 쓰는 일반
파일 두 개로 하네스 자체를 검사한다. fsync한 파일은 남아야 하고 다른 파일은 사라져야 한다.

```bash
# 랩 노드 한 곳에서 root로 (worker-3에 이미지가 있고 SeaweedFS·postgres-main이 없다)
vagrant ssh worker-3 -c 'sudo FSYNC_TEST_CYCLES="control fsync syncattr fsync-syncattr" bash -s' \
  < scripts/ops/seaweedfs-fsync-crash-test.sh
# 중단된 실행의 잔여물 정리
vagrant ssh worker-3 -c 'sudo bash -s -- --cleanup' < scripts/ops/seaweedfs-fsync-crash-test.sh
```

D-UPS-17부터 하네스 이미지 기본값은 배포된 SeaweedFS 고정을 ctr용 정식 이름으로 쓴 것이다
(`docker.io/chrislusf/seaweedfs:4.41@sha256:43b7...`, `VERSIONS.md`에 기록). ctr는 내려받을 때 쓴 이름 그대로만
이미지를 찾고, digest로 내려받은 파드 이미지는 그 이름으로 저장되지 않으므로, 사전 점검이 이미지가 없다고 하면 출력된
이름으로 내려받는다(`k3s ctr -n k8s.io images pull <그 이름>`).

사이클: `control`(규칙 없음), `fsync`(접두사에 `fs.configure -fsync`, #429의 규칙),
`syncattr`(규칙 없이 데이터 디렉터리에 `chattr +S`를 걸어 새 파일을 동기 쓰기로 만든다),
`fsync-syncattr`(둘 다). 종료 코드 0 = control이 아닌 사이클이 모두 보존했고 control은 잃었다,
1 = control이 아닌 사이클이 응답받은 객체를 잃었다, 2 = 판단 불가(control이 아무것도 잃지 않았거나
하네스 자체 검사 실패), 3 = 준비 오류. 아래 결과대로라면 기본 사이클(`control fsync`)은 설계상
종료 코드 1로 끝난다. `FSYNC_TEST_STRACE=1`을 주면 묶음 동안 SeaweedFS가 호출한
`fsync`/`fdatasync` 횟수도 센다.

**2026-11-30 실측** (worker-3, 커널 7.0.0-44-generic, XFS, `chrislusf/seaweedfs:4.41`. 일반 파일
자체 검사는 도중에 추가했고, 이를 실행한 26개 사이클에서 모두 통과했다. 스크래치 파일시스템은
XFS이며 worker-2에 있는 플랫폼 SeaweedFS PVC의 노드 파일시스템과 같다):

| 사이클 | 실행 수 | 자체 검사 포함 | 결과 |
| --- | --- | --- | --- |
| `control` | 14 | 9 | 매번 20개 모두 손실(filer 항목과 needle 둘 다 없음) |
| `fsync`(병합된 규칙) | 16 | 8 | 매번 20개 모두 손실(항목과 needle 둘 다 없음) |
| `syncattr` | 8 | 4 | 6회는 20/20 보존, 2회는 20개와 이전에 동기화한 객체까지 모두 손실 |
| `fsync-syncattr` | 9 | 5 | 8회는 20/20 보존, 1회는 20개와 이전에 동기화한 객체까지 모두 손실 |

묶음 전에 쓰고 `sync`한 객체(`earlier_synced_ok`)는 `control` 14회 중 11회, `fsync` 16회 중
11회에서 계속 읽혔다. 나머지에서는 일반 파일 자체 검사가 통과했는데도 재시작 뒤 읽을 수 없었다.

이 결과가 보여 주는 것:

- 경로별 fsync 규칙은 응답받은 S3 PUT을 페이지 캐시 손실에서 지키지 못한다. 크래시 뒤 볼륨
  `.dat` 파일은 쓰기 전 크기로 돌아갔고, `.idx` 파일은 기록되지 않았으며, filer의 leveldb2
  저장소에 항목이 없었다. 규칙 유무에 따른 PUT 지연 차이도 없었다(객체당 2–14ms).
  `FSYNC_TEST_STRACE=1`로 3회 실행했을 때 스크래치 SeaweedFS는 두 사이클 모두 묶음 동안
  `fsync`/`fdatasync`를 0회 호출했고, 추적기는 `pwrite64` 호출은 관찰했다.
- 이유(4.41 태그의 소스를 읽은 것이며 런타임 추적이 아니다): S3 게이트웨이의
  `putToFiler`(`weed/s3api/s3api_object_handlers_put.go`)는 `AssignVolume`과
  `operation.UploadReaderInChunks`로 볼륨 서버에 직접 올린다. `weed/operation/upload_chunked.go`에는
  fsync 참조가 없고 `AssignVolumeResponse`에도 fsync 필드가 없다. 경로 규칙이 `?fsync=true`가 되는
  곳은 filer의 HTTP 쓰기 경로(`weed/server/filer_server_handlers_write.go`)뿐이다. 따라서 S3 PUT은
  `fs.configure` 설정과 무관하게 볼륨 서버에 fsync를 요청하지 않는다. 규칙 전파 지연 때문이 아니며,
  같은 내장 `-s3` 게이트웨이를 `weed server`로 돌리는 플랫폼에도 그대로 해당한다. `volume_write.go`도
  데이터 백엔드(`.dat`)만 동기화하고 `.idx`는 하지 않는다.
- filer 업로드에 `?fsync=true`를 직접 붙인 진단 실행 1회(스크립트 사본을 고쳐서 돌렸고, 커밋된
  스크립트로는 재현할 수 없다)에서는 `.dat` 데이터가 디스크에 남았지만
  `.idx` 파일과 filer 항목은 남지 않아 객체를 여전히 읽을 수 없었다. `weed scaffold -config=filer`
  기준으로 leveldb2 저장소에는 sync 옵션이 없고, 이 이미지에는 sqlite 저장소가 없다.
- 데이터 디렉터리의 `chattr +S`는 처음 실행에서 불안정해 보였다(17개 사이클 중 3개에서 전부 손실).
  그 실행들은 S3 포트가 응답하자마자 객체를 읽었는데, 볼륨 서버가 볼륨을 다시 등록하기 전이라
  데이터가 디스크에 있어도 읽기가 실패하는 구간이었다. 지금 스크립트는 판정 전에 앞서 동기화한
  객체를 최대 60초 기다린다(RESULT 줄의 `settle_s`). 그렇게 하자 속성이 응답한 객체를 모두
  지켰다(아래).

### 해결: 파일시스템 sync 속성으로 SeaweedFS 쓰기를 동기화 (D-FSYNC-4)

**실측 2026-12-01 (스크래치, worker-3, XFS, dm-flakey).** `latesyncattr` 사이클은 플랫폼과 같은
상황을 재현한다. SeaweedFS가 root 소유 데이터 디렉터리에서 uid 1000으로 객체를 쓰고 멈춘 뒤,
차트의 두 init 컨테이너와 같은 명령·신원으로 속성을 걸고(아래), SeaweedFS를 다시 띄워 배치를
쓰고 장애를 낸다.

| 실행 묶음 | 횟수 | `latesyncattr` 결과 | 같은 실행의 대조군 | 객체당 쓰기 시간 |
|---|---|---|---|---|
| A: root 한 단계(FOWNER + DAC_OVERRIDE), `chattr -R +S /data` | 10 | 200/200 보존 | 200/200 손실 | 4–9 ms 대 2–6 ms |
| A, 속성 이후 만든 버킷에 배치(새 볼륨 파일) | 3 | 60/60 보존 | 60/60 손실 | 13–15 ms 대 14 ms |
| A, 8 MiB 객체 | 1 | 8/8 보존 | 8/8 손실 | 83 ms 대 79 ms |
| B: 두 단계(root + FOWNER, 이어서 uid 1000), 결과 확인 없음 | 10 | 200/200 보존 | 200/200 손실 | 4–7 ms 대 2–7 ms |
| **배포: 두 단계(root, capability 없음; 이어서 uid 1000), 결과 확인 포함** | 5 | 100/100 보존(매 실행 77/77 항목 플래그) | 100/100 손실 | 4–6 ms 대 2–6 ms |

모든 변형은 같은 항목에 같은 속성을 건다. A와 B는 배포하는 것과 신원, 그리고 배포 명령이 더한 결과
확인만 다르다. 모든 실행에서 하네스 자체 점검이 통과했고, 모든 `latesyncattr` 장애 뒤 앞서
동기화한 객체를 읽을 수 있었다. 대조군 사이클 하나(변형 A의 7번째 실행)에서는 60초를 기다려도 앞서
동기화한 객체를 읽지 못했다. 읽기 시점으로는 설명되지 않으며 조사하지 않았다(속성이 없는 사이클이다).
원래의 `syncattr` 사이클(데이터 전에 속성 설정)은 60초 대기로 다시 돌리지 않았으므로, 위 3번의
실패에 대한 설명은 새 실행의 짧은 대기 시간(1–4초)이 뒷받침할 뿐 직접 확인한 것은 아니다.

**배포 내용.** `seaweedfs.syncWrites: true`(기본값)는 SeaweedFS StatefulSet에 init 컨테이너
두 개를 더해 기동할 때마다 SeaweedFS보다 먼저 실행한다.

- `sync-data-dir`: root, capability 없음(전부 제거, 읽기 전용 루트 파일시스템, RuntimeDefault
  seccomp). `chattr +S /data`. local-path가 `/data`를 root 소유(0777)로 만들고, 소유자는
  `CAP_FOWNER` 없이 속성을 걸 수 있다(이미지에서 실측). root 실행이 런타임 보안의 유일한 예외이며
  `scripts/ci/check-k8s-security-baseline.py`에 고정했다.
- `sync-data-files`: uid 1000, capability 없음. 안쪽의 모든 파일과 디렉터리에 속성을 건다
  (모두 SeaweedFS 사용자 소유). 새 파일은 디렉터리에서 속성을 상속한다.
- BusyBox `chattr`와 `lsattr`는 실패해도 0으로 끝나므로 각 단계가 결과를 확인하고, 아니면 파드
  기동을 실패시킨다. `/data`에 속성이 보여야 하고(속성 미지원 파일시스템처럼 `lsattr` 출력이 비어도
  실패), 안쪽 항목은 모두 uid 1000 소유여야 하며, 모든 항목에 속성이 보여야 한다. 볼륨 루트의
  ext4 root 소유 `lost+found`는 건너뛴다. 이 실패 경로는 4.41 이미지에서 확인했다: tmpfs, `/proc`,
  안쪽의 root 소유 파일, `lost+found` 디렉터리.

**비용.** SeaweedFS의 모든 쓰기가 동기가 된다. Flink HA·체크포인트 객체, Iceberg 데이터와
메타데이터 파일, PostgreSQL 백업, 그리고 볼륨 vacuum/압축과 마스터 상태 파일까지 해당한다.
스크래치 실측으로 8 MiB 객체는 약 5% 느리고 6.6 KB 객체는 약 두 배 느리다(PUT당 중앙값 약 5.5 ms
대 3 ms). 측정하지 않은 것: 플랫폼의 실제 쓰기 부하, 작은 needle이 많은 볼륨의 vacuum이나 압축(훨씬
오래 걸릴 수 있다). 어느 단계든 확인이 실패하면 SeaweedFS 기동을 막는다(fail closed).

**롤백.** `seaweedfs.syncWrites: false`는 같은 두 단계를 `chattr -S`로 렌더링해 다음 기동에서
속성을 지운다.

**다루지 않은 것.** 실제 전원 차단(flush를 무시하는 하이퍼바이저나 호스트에서는 어떤 sync도
소용없다), #412 장애의 정확한 형태(한계 참고), 플랫폼의 쓰기 처리량.

한계. 스크래치 결과는 "항목과 needle 둘 다 없음"인데, #412 장애는 "filer 항목은 있고 needle이
없거나 잘림"(그리고 객체 404)이었다. 이 테스트는 응답받은 PUT이 내구적이지 않다는 것을 보여 줄
뿐, 장애의 정확한 형태를 재현하지는 않는다. 그 밖에 다루지 않은 것: VM이나 호스트의 실제 전원 차단(flush를 무시하는 하이퍼바이저에서는
fsync가 소용없다), Flink 자체의 쓰기 시점, 6,640바이트와 8 MiB가 아닌 객체 크기. SeaweedFS 노드 전체의
전원을 끊으면 전체 경로를 확인할 수 있지만, 그 노드에는 단일 인스턴스 `postgres-main`, 그
백업(같은 SeaweedFS), 복제 계수 1 토픽의 Kafka 브로커가 함께 있다. 소유자의 명시적 승인이
필요하며 이 절차에 포함하지 않는다.

# Beluga 릴리스 검증 매트릭스

[English](release-verification-matrix.md) | 한국어

이 문서는 릴리스 요구사항 범주별로 그것을 검증하는 점검을 연결한다. 점검마다 범위, 필요한
환경, 통과 기준, 보관할 증거를 적는다. 이슈 #23의 첫 단계 작업이다. 검증 방법을 담으며
릴리스 승인이 아니다. 이 문서의 어떤 내용도 릴리스가 통과했다는 뜻이 아니다. 담고 있는
라이브 결과는 지연 시간 한계의 근거인 [쿼리 지연 시간 기준선](#쿼리-지연-시간-한계)과, 아래 수용 기준
표에 요약한 2026-12-27 클린 설치 리허설뿐이다. 전체 결과는 이슈 #23에 있다.

## 원천과 유지 관리

단일 기계 판독 원천은
[`tests/release-verification-matrix.yaml`](../tests/release-verification-matrix.yaml)이다. 문서 끝의
표는 이 파일에서 생성한다. `make validate`가 실행하는
[`scripts/ci/check-release-verification-matrix.py`](../scripts/ci/check-release-verification-matrix.py)는
다음 경우에 실패한다(fail-closed).

- 번호가 붙은 `tests/NN-*.sh`가 빠졌거나 두 번 나온다. 또는 항목이 없는 경로나 `Makefile`에
  없는 `make:<target>`을 가리킨다.
- 필드가 빠졌거나, 알 수 없거나, 열거값을 벗어난다. 또는 `live-opt-in` 항목에 `opt_in` 플래그가
  없다.
- `invoked_by`가 실제 실행과 다르다. `run-all.sh`와 `make test`는 `tests/run-all.sh`가 그
  스크립트를 호출할 때만 적는다. `make validate`는 validate 레시피(또는 그 레시피가 실행하는
  타깃)의 명령 줄이 실행할 때만 적는다. `CI`는 `.github/workflows` 단계의 `run:` 스크립트가
  직접 또는 `make <target>`으로 실행할 때만 적는다. 실제로 실행하는 줄만 센다. `echo`/`printf`
  줄, 앞에 `-`가 붙은 Make 줄, `|| true`로 끝나는 줄, 주석, `paths:` 필터, 단계 이름은 세지
  않는다. 경로가 명령 자체이거나, `bash`/`sh`/`python3`에 넘긴 스크립트이거나,
  `python3 -m unittest`의 인자일 때 실행으로 본다.
- `release_critical`이 아래 정의와 다르다. 특히 `live-opt-in` 항목은 릴리스 필수가 될 수 없다.
- 범주가 알 수 없는 값이거나, 항목과 `gaps` 기록이 모두 없거나 둘 다 있다. 또는
  `scripts/generate_release_qa_report.py`의 QA 보고서 범주가 빠졌다.
- 이 문서나 영어판의 생성 표가 `--render` 출력과 다르다.

번호 테스트를 추가할 때는 YAML 파일에 항목을 추가하고 두 표를 다시 생성한다.

```bash
python3 scripts/ci/check-release-verification-matrix.py --render            # 영어 표
python3 scripts/ci/check-release-verification-matrix.py --render --lang ko  # 한국어 표
```

## 범주

범주는 QA 보고서의 다섯 범주(`functional`, `security`, `data-quality`, `performance`,
`operations`)에 `recovery`와 `upgrade`를 더한 것이다. 이슈 #23은 복구와 업그레이드를 별도
테스트 범위로 요구한다. 둘을 따로 두면 복구 드릴이 opt-in이라는 점과 업그레이드 테스트가
없다는 점이 드러난다. QA 보고서에서는 둘 다 `operations`(해당 `qa_category`)로 센다.

## 범위와 환경

| 필드 | 값 | 의미 |
|------|----|------|
| `scope` | `static`, `render`, `unit`, `integration`, `e2e`, `security`, `resilience`, `recovery` | 검증 종류. `render`는 `helm template` 출력을 단언한다. `security`, `resilience`, `recovery`는 라이브 음성 점검, 장애 도메인 점검, 복구 점검이다 |
| `environment` | `static` | 클러스터 불필요, CI에서 실행 |
| | `live` | 배포된 클러스터 필요(저장소 로컬 kubeconfig, 게이트웨이 테스트는 `BELUGA_GATEWAY_IP`) |
| | `live-opt-in` | 클러스터와 `opt_in`에 적힌 플래그 필요. 플래그가 없으면 SKIP을 출력하고 exit 0 |
| `release_critical` | `true` / `false` | 실패하면 기본 릴리스 경로가 멈출 때만 `true`(아래 참고) |

기본 릴리스 경로는 `release.yml`(태그 워크플로)의 `run:` 스크립트가 실행하는 모든 것과, 문서화된
수동 라이브 단계 두 개다. release.yml은 `make lint`, `make validate`, `make release-evidence`,
`make release-evidence-verify`를 실행한다. 수동 단계는 `make release-preflight`와
`make test`(`bash tests/run-all.sh`)다. `make acceptance-report`는 같은 run-all 스크립트를 하나씩
실행하므로 어떤 항목이 릴리스 필수인지는 바뀌지 않는다. 게이트가 이 경로를 계산해 모든 항목을 대조한다.
`live-opt-in` 항목은 이 경로에서 SKIP하므로 릴리스 필수가 될 수 없다. `make dbt-check`와
`make airflow-lock-offline`은 PR 머지를 막는 상시 ci.yml 잡이지만 release.yml이 다시 실행하지
않으므로 릴리스 필수가 아니다.

## 통과/실패 규칙

- 릴리스 필수 항목은 통과해야 한다. 후보 커밋에서 exit 0이어야 하고, 라이브 항목은 그 커밋에
  동기화된 클러스터에서도 exit 0이어야 한다.
- SKIP(SKIP 줄과 함께 exit 0)은 다음 경우에만 허용한다.
  - `live-opt-in` 항목의 `opt_in` 플래그가 설정되지 않았다.
  - 그 항목의 통과 기준에 적힌 프로파일·상태 조건이다. 예: 백업 사본 비활성, dev 프로파일에서
    TLS 리스너 꺼짐, OpenMetadata 미배포, 원격 로깅 꺼짐.

  그 밖의 SKIP은 조사해야 할 실패로 본다.
- opt-in 항목은 릴리스 필수가 될 수 없다. 릴리스에 그 증거가 필요하면(예: 복구 드릴의
  RTO/RPO) 플래그를 켜고 실행해 결과를 기록한다.
- 정적 증거는 라이브 동작을 증명하지 않는다. 라이브 테스트도 수동 게이트웨이/인증 확인을
  대신하지 않는다([AGENTS.md](../AGENTS.md) 증거 등급).

## 현재 릴리스 준비 판단 방법

1. **후보 커밋의 CI**: `make lint`와 `make validate`(ci.yml). release.yml `gate` 잡이 SAST
   결과와 함께 다시 실행한다. 하나라도 실패하면 태그 릴리스가 막힌다.
2. **`make release-preflight RELEASE_REV=<sha>`**: 프로모션 전에는 배포된 SHA에서, ArgoCD
   동기화 후에는 릴리스 SHA에서 실행한다. 그 SHA의 깨끗한 트리에서 `make validate`를 돌리고,
   건너뛰기 없이 라이브 드리프트를 점검한 뒤 인증서와 CA 신뢰를 점검한다(#47). `dist/preflight/*.json`과 `.meta.json`을 보관한다.
3. **동기화된 클러스터에서 `make acceptance-report RELEASE_REV=<sha> [PREFLIGHT_META=<preflight .meta.json>]`**
   ([`scripts/release/acceptance_run.py`](../scripts/release/acceptance_run.py)). 사전 조건은
   preflight와 같다(40자리 SHA, `KUBECONFIG` 설정, `HEAD == RELEASE_REV`인 깨끗한 트리). 하나라도
   어기면 exit 2로 끝난다. 그다음 `tests/run-all.sh`가 호출하는 매트릭스 항목을 run-all 순서대로
   하나씩, 테스트별 타임아웃을 두고 실행한다. 첫 실패에서 멈추지 않는다. exit 0이 통과이고, 0이
   아닌 종료 코드나 타임아웃은 실패다. opt-in 항목은 매트릭스에 적힌 `opt_in` 플래그가 그대로
   설정됐을 때만 실행한다. 아니면 `not-run`으로 기록하며 QA 점검에 넣지 않는다(opt-in 항목은
   릴리스 필수가 아니다). `PREFLIGHT_META`를 주면 2단계의 meta 파일이 `make:release-preflight`
   점검이 된다. 이 SHA에서 같은 context와 server로 `PASS`했을 때만 통과이며, 그 `finished_utc`와
   드리프트 보고서 경로를 증거에 기록한다. `PREFLIGHT_META`가 없어도 이 릴리스 필수 항목은 보고서에서
   빠지지 않고, 실행하지 않았다는 증거와 함께 `fail` 점검으로 들어간다. 그래서 `PREFLIGHT_META` 없이 실행하면 항상 exit 1이다. 테스트별 로그(sha256 포함),
   `results.json`, `qa-input.json`, `qa-report.md`를 `dist/acceptance/<sha12>-<UTC>/`에 쓴다. 로그에
   SKIP 줄이 있으면 증거에 그 사실을 적으며, 그 SKIP이 항목의 통과 기준에서 허용되는지 확인해야
   한다. 스크립트 종료 코드는 실행 결과다. 릴리스 필수 항목이 모두 실행되고 통과하면 0, 하나라도
   실패하거나 실행되지 않으면 1, 실행을 검증할 수 없으면 2다. `make`를 거치면 실패는 모두 make의
   exit 2가 되고, 스크립트 자신의 코드는 `ACCEPTANCE ... (exit N)` 줄과 make의 `Error N`에
   출력된다. 준비 여부는 보고서 자체의 판정이다. `bash tests/run-all.sh`도 임시 실행에는 쓸 수 있지만 첫
   실패에서 멈추고 증거를 남기지 않는다.
4. **QA 보고서**: `qa-report.md`는 3단계에서 나온다. 실행기가
   [`scripts/generate_release_qa_report.py`](../scripts/generate_release_qa_report.py)의 JSON
   입력을 채우고 그 생성기를 호출한다. 범주는 매트릭스의 `qa_category`를 쓰므로 recovery와
   upgrade는 `operations`로 들어간다. 생성기는 실패한 점검이나 빠진 범주가 있으면 `NOT READY`로
   표시한다. 실행기는 면제나 승인을 쓰지 않는다. `performance` 범주는
   `tests/56-query-latency.sh`의 쿼리 지연 시간 한계만으로 채운다. 릴리스 책임자는 승인된 `waived`
   점검을 `qa-input.json`에 추가해 생성기로 다시 렌더링할 수 있다. `scripts/release/acceptance_run.py --from-results
   <results.json>`은 기록된 실행에서 클러스터 없이 `qa-input.json`과 `qa-report.md`를 다시 만든다.
   `results.json` 스키마 v2와 이전 v1을 읽고, 그 밖의 스키마는 거부한다. 기록이 잘못됐거나, 로그
   해시가 다르거나, 저장된 preflight meta 값으로 기록된 판정이 다시 나오지 않거나, 기록된 preflight
   meta 파일이 남아 있는데 sha256·필드·다시 도출한 판정이 다르거나(기록된 드리프트 보고서 해시가
   다른 경우 포함), 항목이 `make:release-preflight`와 현재 매트릭스의 run-all 항목(매트릭스의
   `release_critical` 포함)과 정확히 같지 않으면 exit 2다. meta 파일이 없으면 저장된 필드만 확인하고
   preflight 증거에 `preflight verified from stored fields only (meta file not available)`라고 표시한다.
   기록된 드리프트 보고서가 없으면 `[drift report not available, not re-checked]`라고 표시하고, 기록된
   경로가 있지만 일반 파일이 아니면 exit 2다.

2~4단계는 수동이다. 태그 워크플로(release.yml)는 2~4단계를 실행하지 않고, 수행 여부도
확인하지 않는다.

## 쿼리 지연 시간 한계

`tests/56-query-latency.sh`는 `beluga-analyst`로 로그인해 `https://trino.<baseDomain>`에 읽기 전용
쿼리 네 개를 하나씩 보낸다. `SELECT 1`, `iceberg.lake.orders`의 조건 조회와 집계,
`iceberg.gold_shop.daily_revenue`의 최근 30일이다. 워밍업 2회 뒤에 번갈아 가며 표본을 모으고,
60초 예산 안에서 쿼리당 최대 20개다. 표본 수, 중앙값, p95(nearest rank, 표본이 20개 미만이면
최댓값과 같다), 최댓값을 보고한다. 시간은 클라이언트에서 재며 게이트웨이, 프로토콜 페이지마다
새로 맺는 TLS 연결, Trino의 결과 페이징을 포함한다.

`min_samples`는 5다. 어떤 쿼리의 표본이 이보다 적으면 중앙값만 판정하며, 그 실행은 통과할 수 없다.
중앙값 한계에서는 한 바퀴가 8.5초라 60초 예산으로는 워밍업 뒤에 약 5바퀴만 돌 수 있어 10에서
낮췄다. 표본이 20개 미만이면 보고하는 p95는 최댓값이다.

한계는 [`configs/query-latency-thresholds.json`](../configs/query-latency-thresholds.json)에 있다.
이 값은 **이 Vagrant 랩 프로필의 회귀 한계이며 SLO가 아니고, 다른 하드웨어·데이터 크기·동시성에
대한 증거가 아니다**.

기준선은 2026-12-27에 Vagrant 클러스터에서 측정했다(1회차 배포 리비전 `758b354f`, 모든 Application
Synced. 이후 회차 중 동기화된 배포 변경은 PostgreSQL 권한 하나를 회수한 #858뿐이다). 시간 예산은 1회차 50초, 나머지 60초다.
행 수는 `lake.orders` 1002, `gold_shop.daily_revenue` 2다. 값은 `중앙값 / p95 / 최댓값`(ms)이다.

| 회차 | 시작(UTC) | `trivial` | `orders_point` | `orders_aggregate` | `gold_daily_revenue` |
|------|-----------|-----------|----------------|--------------------|----------------------|
| 1 | 05:13:59 | 48.6 / 72.5 / 72.5 | 1111.0 / 1838.9 / 1838.9 | 1170.6 / 2044.8 / 2044.8 | 110.5 / 610.8 / 610.8 |
| 2 | 05:15:02 | 42.2 / 73.9 / 82.1 | 1019.2 / 1525.7 / 1540.3 | 1105.2 / 1544.7 / 2437.0 | 97.0 / 145.4 / 452.3 |
| 3 | 05:16:43 | 34.2 / 45.7 / 50.7 | 1020.1 / 1205.4 / 1279.6 | 1052.6 / 1258.6 / 1390.3 | 77.3 / 103.9 / 111.4 |
| 4 | 05:18:19 | 38.3 / 81.6 / 105.0 | 1195.8 / 1734.7 / 1788.7 | 1299.9 / 2568.2 / 2568.2 | 100.1 / 414.5 / 414.5 |
| 5 | 05:20:07 | 36.3 / 41.0 / 105.0 | 781.9 / 1150.9 / 1583.4 | 787.4 / 1271.3 / 1392.0 | 74.4 / 148.4 / 192.5 |
| 6 | 05:21:34 | 26.2 / 34.5 / 40.4 | 569.5 / 693.6 / 982.2 | 607.6 / 1055.2 / 1237.6 | 56.9 / 101.1 / 144.2 |
| 7 | 05:29:40 | 39.8 / 64.1 / 150.3 | 1018.8 / 2246.8 / 3208.1 | 1204.4 / 1676.5 / 1892.6 | 101.4 / 1158.5 / 1158.5 |
| 8 | 05:31:05 | 36.2 / 58.3 / 69.2 | 803.6 / 1490.9 / 1986.8 | 764.0 / 1657.8 / 1710.3 | 69.0 / 195.5 / 328.4 |
| 9 | 05:32:10 | 26.8 / 34.0 / 34.3 | 564.5 / 693.4 / 821.8 | 574.5 / 798.7 / 897.4 | 47.5 / 127.6 / 201.6 |

1회차는 쿼리당 표본이 15~16개(예산 50초), 2~9회차는 19~20개다. 표본이 15개 미만인 기준선 회차는 없다. 코디네이터 파드는 1회차 몇 분 전에
시작됐으므로 콜드 스타트는 측정하지 않았다.

| 쿼리 | 회차 중앙값 / p95의 최고치 | 한계 중앙값 / p95 |
|------|---------------------------|------------------|
| `trivial` | 49 / 82 | 500 / 2000 |
| `orders_point` | 1196 / 2247 | 3600 / 6800 |
| `orders_aggregate` | 1300 / 2568 | 3900 / 7800 |
| `gold_daily_revenue` | 111 / 1159 | 500 / 3500 |

각 한계는 회차별 최고치의 3배를 100 ms 단위로 올림한 값이며, 중앙값은 500 ms, p95는 2000 ms를
하한으로 둔다. 공유 단일 호스트에서는 몇 분 간격의 회차 사이에도 `orders` 쿼리의 중앙값이 약 2배
차이 나므로 배수를 넓게 잡았다. 하한은 평소 수십 ms인 쿼리가 짧은 멈춤 때문에 실패하지 않게 한다.
따라서 이 한계는 작은 회귀가 아니라 큰 회귀만 잡는다(`orders` 쿼리는 평소 중앙값의 약 3~6배, 빠른
두 쿼리는 약 5~20배). 데이터 크기, Trino 버전, 랩 크기가 바뀌면 다시 측정해 파일을 검토한다.

## 생성된 매트릭스

아래 표는 `--render --lang ko`로 생성한다. 머리글만 한국어이고, 셀 내용은 YAML 원천의 영어
문장을 그대로 쓴다. 그래서 영어판과 같은 원천에서 결정적으로 생성된다.

<!-- BEGIN GENERATED MATRIX -->
### 범주: `functional`

Platform components run and the ingest -> stream -> lake -> query/orchestration paths work. (QA 보고서 범주: `functional`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `make:test` | e2e | live | 예 | manual | Every numbered live/static shell test runs in order through tests/run-all.sh. 참고: Per-script requirements are the tests/NN entries below. | exit 0; set -e stops at the first failing script; opt-in scripts SKIP with exit 0 when their flag is unset. | Full stdout transcript with cluster context, BELUGA_GATEWAY_IP and commit SHA. |
| `tests/01-cluster-health.sh` | integration | live | 예 | run-all.sh, make test | EXPECTED_NODES nodes are Ready, every pod is Running/Completed, and Cilium alone owns the Service datapath (no kube-proxy). | exit 0; EXPECTED_NODES defaults to 4 (Vagrant reference), set 1 for single-node. | stdout transcript. |
| `tests/02-ingest-cdc.sh` | e2e | live | 예 | run-all.sh, make test | Kafka and Debezium Connect run, shop-cdc connector/task RUNNING with only a password reference, CDC topics exist, the replication slot is active and CDC offsets advance. | exit 0; status wait CDC_STATUS_WAIT_SECONDS (default 90), progress window CDC_PROGRESS_WINDOW_SECONDS (default 45). | stdout transcript. |
| `tests/03-stream-iceberg.sh` | integration | live | 예 | run-all.sh, make test | Lakekeeper and SeaweedFS pods run and the Flink session cluster has no duplicate active streaming jobs. | exit 0; the duplicate-job check is skipped when no FlinkDeployment is declared. | stdout transcript. |
| `tests/04-trino-query.sh` | integration | live | 예 | run-all.sh, make test | Trino coordinator pod is Running. 참고: Despite the file name it checks pod state only, not a query. A default-run Trino query is tests/07 case 2 (SELECT from iceberg.lake.orders); tests/27 and 33 query data only when opted in. | exit 0. | stdout transcript. |
| `tests/05-airflow-dag.sh` | integration | live | 예 | run-all.sh, make test | Airflow webserver and Superset pods are Running. 참고: Pod state only. tests/38 triggers a probe DAG run; the opt-in tests/27/28 only observe a run that was triggered separately and supplied by ID. | exit 0. | stdout transcript. |
| `tests/13-flink-sql-idempotent.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | The Flink SQL submit hook skips already-running pipelines and every SQL file has exactly one INSERT INTO with a unique pipeline.name. | exit 0. | CI run URL of the validate job. |
| `tests/17-flink-signer-token-exchange-render.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | Flink Keycloak token-exchange properties render on both the new-realm and bootstrapped-realm paths. | exit 0. | CI run URL of the validate job. |
| `tests/30-manager-lakekeeper-assets.sh` | integration | live-opt-in (`MANAGER_LAKEKEEPER_LIVE=1`) | 아니오 | run-all.sh, make test | Manager reads Lakekeeper assets through its reader identity, grants and network policy (ADR-0010). | exit 0; SKIP (exit 0) only when MANAGER_LAKEKEEPER_LIVE is not 1. | stdout transcript. |
| `tests/33-pipeline-e2e.sh` | e2e | live-opt-in (`PIPELINE_E2E=1`) | 아니오 | run-all.sh, make test | One demo shop order INSERT/UPDATE/DELETE is seen on the CDC topic and its state is read back from iceberg.lake.orders through Trino. 참고: Mutating (writes one demo order); the only numbered test that follows a source write through CDC into the lake. | exit 0; SKIP (exit 0) only when PIPELINE_E2E is not 1. | stdout transcript. |

### 범주: `security`

Authentication, authorization, TLS, network isolation and policy-compiler integrity. (QA 보고서 범주: `security`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `make:test-agent` | unit | static | 아니오 | CI, manual | Operations Agent policy and security contract (tests/13-operations-agent-security.py). 참고: Path-filtered workflow; not a release.yml gate, so not on the default release path. | exit 0. | CI run URL of operations-agent-security.yml, when its path filter triggered. |
| `tests/13-operations-agent-security.py` | unit | static | 아니오 | CI, manual | Operations Agent runs only allowlisted read-only tools; mutation, egress, privileged and unknown tools fail closed and the shared default kubeconfig is refused. 참고: Run through make test-agent; numbered but not a shell test, so not in run-all.sh. | exit 0. | CI run URL of operations-agent-security.yml. |
| `tests/15-k8s-security-baseline-inventory.py` | render | static | 예 | make validate, CI | Rendered Kubernetes security baseline inventory matches the reviewed ratchet. | exit 0. | CI run URL of the validate job. |
| `tests/06-authz-defaults.sh` | security | live | 예 | run-all.sh, make test | Default deny holds in PostgreSQL - a new table created by the owner role grants no automatic SELECT to analyst. | exit 0. | stdout transcript. |
| `tests/07-trino-authz-live.sh` | security | live | 예 | run-all.sh, make test | Trino OPA default-deny and token audience, six live cases: the analyst lists iceberg.lake and reads iceberg.lake.orders, is denied iceberg.lake.customers, a token-less self-asserted user gets 401, and tokens without the trino audience (a service token, a Superset user token) get 401. | exit 0. | stdout transcript. |
| `tests/08-apisix-admin-restrict.sh` | security | live | 예 | run-all.sh, make test | APISIX Admin API is reachable only from allowed sources while the ingress controller keeps syncing routes. | exit 0. | stdout transcript. |
| `tests/09-seaweedfs-authz-live.sh` | security | live | 예 | run-all.sh, make test | SeaweedFS S3 rejects anonymous/forged requests, unrelated namespaces cannot reach S3/filer, bucket grants are scoped and Flink HA/checkpoint prefixes use fsync. | exit 0. | stdout transcript. |
| `tests/10-tls-identity-boundary.sh` | security | live | 예 | run-all.sh, make test | Gateway HTTP only redirects to HTTPS, the Keycloak issuer verifies against the internal CA (and fails without it), and app SSO starts reach the Keycloak login form with port-free redirect URIs. | exit 0. | stdout transcript. |
| `tests/11-identity-plaintext-preflight.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | Rendered manifests expose no plaintext identity endpoint or TLS-verification bypass outside the documented allowlist. | exit 0. | CI run URL of the validate job. |
| `tests/14-policy-compiler-seam.sh` | static | static | 예 | run-all.sh, make test, make validate, CI | Recompiling policies/ with the in-repo policy compiler yields zero diff against trino.rego, keycloak groups/roles and the db-roles.sql generated body. | exit 0; outside CI a missing manager/ or npm downgrades the recompile to a warning unless REQUIRE_POLICY_SEAM_LIVE=1 (CI=true forces fail-closed). | CI run URL of the validate job. |
| `tests/15-lakekeeper-authz-render.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | Lakekeeper authorization renders correctly with OpenFGA on and off. 참고: The script has no header comment; classification taken from its render-only body. | exit 0. | CI run URL of the validate job. |
| `tests/16-lakehouse-netpol.sh` | security | live | 예 | run-all.sh, make test | lakehouse default-deny NetworkPolicy is enforced while gateway -> Lakekeeper and the bootstrap/migrate Job egress keep working. | exit 0. | stdout transcript. |
| `tests/20-gateway-sso.sh` | security | live | 예 | run-all.sh, make test | Gateway OIDC protects Flink, filer and catalog UI (login completes, cookie-less requests redirect), health bypass works, allowedGroups returns 403 to analysts and ArgoCD OIDC login completes; the gateway access log records a request path but not its query string. 참고: BELUGA_GATEWAY_IP (default 127.0.0.1) must reach the gateway. | exit 0. | stdout transcript. |
| `tests/21-openmetadata-auth-render.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | OpenMetadata renders as a confidential OIDC client with the internal-CA truststore (optional governance profile). | exit 0. | CI run URL of the validate job. |
| `tests/22-sso-login-e2e.sh` | e2e | live | 예 | run-all.sh, make test | Full authorization-code logins succeed for Superset, Airflow, Trino, OpenMetadata, ArgoCD, Lakekeeper UI and Manager (PKCE), with 401 without a token. 참고: BELUGA_GATEWAY_IP (default 127.0.0.1) must reach the gateway. | exit 0; the Grafana and OpenMetadata parts are skipped when those components are not deployed. | stdout transcript. |
| `tests/23-manager-audit-db.sh` | security | live | 예 | run-all.sh, make test | manager-db is healthy, manager_writer can only INSERT audit events, and the API reports the audit store ready. | exit 0. | stdout transcript. |
| `tests/24-manager-sso-change.sh` | security | live | 예 | run-all.sh, make test | Manager SSO change preview/submit enforces 401/403/422 rules and records the preview audit row without writing to GitHub. 참고: The audit-DB outage branch runs only with the --with-db-outage argument, which run-all.sh does not pass. | exit 0. | stdout transcript. |
| `tests/25-manager-sso-github.sh` | security | live | 예 | run-all.sh, make test | manager-domain-api ServiceAccount can only get the two Applications and the writer-configured flag matches the Secret. 참고: run-all.sh never passes --create-pr, so the PR path is not on the default release path. | exit 0; the PR create/replay/cancel part SKIPs unless Secret manager-github-app exists and --create-pr is passed. | stdout transcript. |
| `tests/39-orchestration-netpol.sh` | security | live | 예 | run-all.sh, make test | orchestration default-deny is enforced and Airflow still reaches every required dependency. | exit 0; the Airflow -> SeaweedFS S3 probe is skipped when airflow remote logging is off. | stdout transcript. |
| `tests/40-analytics-netpol.sh` | security | live | 예 | run-all.sh, make test | analytics default-deny is enforced and Trino, Superset and DAG task pods still reach what they need. | exit 0. | stdout transcript. |
| `tests/41-database-netpol.sh` | security | live | 예 | run-all.sh, make test | database default-deny is enforced and postgres-main and its clients still work. | exit 0. | stdout transcript. |
| `tests/42-streaming-netpol.sh` | security | live | 예 | run-all.sh, make test | streaming default-deny is enforced and Kafka, Debezium, the generator and Flink still move data. | exit 0. | stdout transcript. |
| `tests/43-cert-manager-netpol.sh` | security | live | 예 | run-all.sh, make test | cert-manager default-deny is enforced and admission and issuance still work. | exit 0. | stdout transcript. |
| `tests/44-argocd-netpol.sh` | security | live | 예 | run-all.sh, make test | argocd default-deny is enforced and GitOps sync, gateway access and SSO still work. | exit 0; SKIP_ARGOCD_SSO_LOGIN=1 skips only the login step. | stdout transcript. |
| `tests/45-iam-netpol.sh` | security | live | 예 | run-all.sh, make test | iam default-deny is enforced and every SSO, LDAP, authorization and database path still works. | exit 0. | stdout transcript. |
| `tests/46-platform-system-netpol.sh` | security | live | 예 | run-all.sh, make test | platform-system default-deny is enforced and every gateway entry point, the SSO hairpin, the manager and its DB still work. | exit 0. | stdout transcript. |
| `tests/47-storage-netpol.sh` | security | live | 예 | run-all.sh, make test | storage default-deny is enforced with one probe per allow rule. | exit 0; individual probes are skipped (and listed) when their policy is not rendered or a restore drill namespace exists. | stdout transcript including the SKIPS list. |
| `tests/48-kafka-tls-negative.sh` | security | live | 예 | run-all.sh, make test | Kafka rejects plaintext, anonymous, wrong-password, unknown-user and untrusted-CA clients and the retired plaintext port. | exit 0; SKIP (exit 0) when the TLS listener is off (insecure dev profile). | stdout transcript. |
| `tests/49-new-table-default-deny.sh` | security | live-opt-in (`NEW_TABLE_DENY=1`) | 아니오 | run-all.sh, make test | Issue #8 fail-closed new table: svc-dbt creates a uniquely named scratch table in iceberg.silver_shop and reads its row back (positive control); beluga-analyst, beluga-engineer and beluga-admin each read the declared iceberg.silver_shop.orders but get PERMISSION_DENIED naming the scratch table for SELECT and count(*), because policies/catalog.yaml does not declare it; the EXIT trap drops it as svc-dbt and checks information_schema no longer lists it. 참고: Opt-in like the other lake-writing tests (33, 34): it writes to the dbt-owned silver_shop schema and needs that schema from a dbt_shop_medallion run. A failed drop prints MANUAL CLEANUP REQUIRED with the table name. Analyst listing of the table name is printed, not asserted: trino.rego grants FilterTables catalog-wide (D5). | exit 0; SKIP (exit 0) only when NEW_TABLE_DENY is not 1; table-not-found, HTTP 401/403, a denial not naming the table, or a failed drop all fail. | stdout transcript naming the scratch table and the drop confirmation. |
| `tests/51-audit-logging-live.sh` | security | live | 예 | run-all.sh, make test | Issue #44 read-only: the two active privileged-activity logging controls hold live. Keycloak realm beluga stores user and admin events (psql on the CNPG primary named by the live Keycloak KC_DB_URL, inside BEGIN READ ONLY: events_enabled t, admin_events_enabled t, admin_events_details_enabled f, events_expiration 2592000) and OPA decision logging works: one synthetic read-only evaluation of /v1/data/trino/allow (user beluga-audit-probe, ExecuteQuery) through kubectl port-forward to service iam/opa must appear as a decision log line with the decision_id of its response within AUDIT_OPA_PROBE_WAIT (default 30s). 참고: Static counterpart scripts/ci/check-audit-logging-controls.py runs in make validate. Not covered (documented gaps, docs/privileged-access-logging.md): master realm events (D5/D6), k3s API audit (D2), PostgreSQL connection/statement logging and pgaudit (D3), Trino event listener and any log store (D4). The probe adds one decision log line for the synthetic user to OPA stdout and writes nothing else; the organic count is not asserted because an OPA restart resets it. | exit 0; exit 1 when the realm row differs, the probe response has no decision_id, its decision line does not appear in time, or KC_DB_URL/currentPrimary/port-forward/logs cannot be read. The Keycloak part SKIPs (WARN, no failure) only when the realm table lacks the event columns. | stdout transcript with the realm row, the master realm row (info only), the probe decision_id and (info only) the organic OPA decision-line count over AUDIT_OPA_LOG_SINCE (default 6h) with its newest timestamp; decision inputs are never printed. |
| `tests/52-ca-trust-freshness.sh` | security | live | 예 | run-all.sh, make test | Issue #47 read-only: every ConfigMap beluga-internal-ca and argocd-cm oidc.config rootCA hold the CA that is in Secret cert-manager/beluga-internal-ca-secret (tls.crt and ca.crt only, never tls.key), and in every long-running CA consumer pod the container that reads the CA (init truststore builder or main container) started after that CA's notBefore. 참고: Static counterpart: tests/test_ca_trust_freshness.py (stub kubectl) in make validate. It does not see a pod restarted after the renewal but before the ConfigMap refresh once the ConfigMap is current again, and no CA renewal has been exercised. | exit 0; exit 1 on a stale, missing or unreadable Secret, ConfigMap or consumer pod, naming the object and the expected and actual fingerprint. openmetadata SKIPs only when its Deployment does not exist. | stdout transcript with one PASS, SKIP or FAIL line per object. |
| `tests/53-manager-quality-reader.sh` | security | live | 예 | run-all.sh, make test | ADR-0015 D-DQC-2 read-only: from the Manager pod, svc-manager-quality-reader selects iceberg.gold_shop.dbt_run_audit through Trino and gets PERMISSION_DENIED for every other declared Iceberg table, information_schema, SHOW TABLES and a DELETE on the audit table. 참고: Static counterparts: tests/test_manager_quality_reader_render.py and tests/opa/trino_deployed_test.rego (OPA) in make validate. The gateway view of the results is checked by tests/30 (opt-in). | exit 0; exit 1 when the audit table is unreadable or empty, or any other statement is not PERMISSION_DENIED. SKIP (exit 0) only when managerQualityReader.enabled is false. | stdout transcript with one PASS or FAIL line per statement. |
| `tests/54-access-trace-live.sh` | e2e | live | 예 | run-all.sh, make test | Issue #9 read-only: one allowed (iceberg.lake.orders) and one denied (iceberg.lake.customers) SELECT as beluga-analyst are each traced by Trino query id across OPA decision logs and the APISIX access log, joined to the one Keycloak LOGIN event whose session_id equals the token sid; Lakekeeper audit events are time-window context only, not linked to the user. 참고: Parsing and judging are covered offline by tests/test_access_trace.py in make validate. BELUGA_GATEWAY_IP pins *.BASE_DOMAIN to the gateway. Log retention on the nodes is rotation only, so a trace must be taken while the logs still exist. | exit 0; exit 1 for any missing or unreadable link, a deny in the allowed query, no deny in the denied query, another identity on a query id, evidence outside the window, or a restarted pod or rotated log of opa, apisix or lakekeeper inside the window. | stdout report with ids, user, group, action, resource, result and time; no log lines, tokens, addresses or rows. |
| `tests/55-central-log-store.sh` | integration | live | 예 | run-all.sh, make test | Issues #9/#35/#44 (ADR-0016): after one login and one read-only query through the gateway, the central log store holds a newer record of each audit source (OPA decision logs, APISIX access log, Lakekeeper audit events, a successful Keycloak LOGIN), no APISIX error-log record, the collector is Ready on every node and retention is 90d in the Deployment args and in the running process. 참고: Judging and render are covered offline by tests/test_central_log_store.py in make validate. It does not prove that records cannot be altered: the store has no separate failure domain and no Object Lock. | exit 0; exit 1 for a source with no record newer than the trigger, a failed login or query, a stored APISIX stderr record, a collector or store not Ready, or another retention value. | stdout counts and newest timestamps per source; no log lines. |

### 범주: `data-quality`

Transformations and data contracts produce correct data and block bad data. (QA 보고서 범주: `data-quality`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `make:dbt-check` | integration | static | 아니오 | CI, manual | Synthetic dbt medallion builds on DuckDB fixtures, Gold models are blocked by failing tests, and the Trino project parses offline. 참고: Always-on ci.yml job that blocks PR merge; release.yml (the tag gate) does not re-run it. | exit 0. | CI run URL of the ci.yml dbt job for the exact commit. |
| `tests/27-dbt-medallion.sh` | integration | live-opt-in (`DBT_RUN_ID`) | 아니오 | run-all.sh, make test | A supplied dbt_shop_medallion run succeeded, medallion tables have rows, audit rows match the pinned image SHA, and svc-dbt cannot read PII. 참고: Needs a manually triggered run; the script observes it and writes nothing. | exit 0; SKIP (exit 0) only when DBT_RUN_ID is unset. | stdout transcript naming the run ID. |
| `tests/50-intake-reconcile-live.sh` | integration | live | 예 | run-all.sh, make test | Issue #82 live reconciliation, read-only: the order_id keys of iceberg.lake.orders (Trino as beluga-analyst through the gateway) equal the keys of shop-cdc public.orders (psql on the CNPG primary inside BEGIN READ ONLY) as of at most two Flink checkpoint intervals (60s) earlier; one cdc run record with counts and SHA-256 key checksums is judged by scripts/intake_reconcile.py. 참고: Snapshot total-records is a diagnostic only, read from Lakekeeper with the manager-catalog-reader client (beluga-analyst is denied orders$snapshots); on this v2 upsert table it counts rows before equality and position deletes, so it is never compared with the key count. | exit 0 (matched); exit 1 for any other verdict, including pending when the source never settles within 300s; exit 2 when a side is empty, exceeds 100000 keys, no read succeeds or the record fails the run-record contract. | stdout JSON with the verdict, run record, lag and snapshot diagnostic (total-records, delete counters). |

### 범주: `performance`

Throughput, latency and load behaviour against stated thresholds. (QA 보고서 범주: `performance`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `tests/56-query-latency.sh` | integration | live | 예 | run-all.sh, make test | Issue #23 read-only: the latency of four Trino SELECTs as beluga-analyst through the gateway (trivial, point filter and aggregate on iceberg.lake.orders, gold_shop.daily_revenue) stays within the per-query median and p95 limits of configs/query-latency-thresholds.json, a regression bound for the Vagrant lab profile. 참고: Sequential queries, about one minute; not a load or throughput test, not an SLO, and no evidence for other hardware or data sizes. Judging is covered offline by tests/test_query_latency.py in make validate. | exit 0; exit 1 when a query fails or a median or p95 exceeds its limit; exit 2 when it cannot measure (no login, unusable thresholds file, empty table, or fewer than min_samples samples within the time budget and no limit exceeded). Warm-up runs are excluded; there is no skip. | stdout JSON with row counts and, per query, sample count, median, p95, max, limits and status. |

### 범주: `operations`

Deployability, configuration/profile contracts, GitOps drift, observability and runtime headroom. (QA 보고서 범주: `operations`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `make:validate` | static | static | 예 | CI, manual | All static, render and offline-unit gates of the repository pass (render, version/license, supply-chain pins, contracts, policy seam, NetworkPolicy and security baselines). 참고: Proves "renders and passes static checks" only, not runtime behaviour (AGENTS.md evidence grades). | exit 0; any failing step fails the target. | CI run URL of the ci.yml validate job (or release.yml gate job) for the exact commit. |
| `make:lint` | static | static | 예 | CI, manual | shellcheck over scripts/tests/demo/csp shell files and helm lint of both charts pass. | exit 0. | CI run URL of the ci.yml lint job (or release.yml gate job) for the exact commit. |
| `make:airflow-lock-offline` | static | static | 아니오 | CI, manual | The Airflow Python lock installs with no network in the pinned Airflow image (start-up under the orchestration default-deny). 참고: Always-on ci.yml step that blocks PR merge; release.yml (the tag gate) does not re-run it. Needs docker and one image pull; not part of make validate. | exit 0. | CI run URL of the ci.yml step for the exact commit. |
| `make:release-preflight` | integration | live | 예 | manual | On a clean tree at RELEASE_REV, make validate passes, the live cluster has no unauthorized GitOps drift against RELEASE_REV, every cert-manager Certificate is Ready and at least the CertificateExpiringSoon window (7d) from notAfter, the always-rendered certificates exist and the tests/52 CA trust check passes. 참고: Run on the deployed SHA before promotion and on the release SHA after ArgoCD has synced. Needs KUBECONFIG. | exit 0 (PREFLIGHT PASS); script exit 1 = static gates failed, unauthorized drift or a certificate/CA trust finding, exit 2 = unverifiable; no skip. | dist/preflight/drift-<sha12>-<UTC>.json and its .meta.json sidecar, plus the stdout transcript. |
| `make:drift-live` | integration | live | 아니오 | manual | Read-only live GitOps drift check (sync, resource, image, untracked objects) against Git. 참고: The release path runs it through make release-preflight, which never allows --skip-if-unreachable. | exit 0 clean; exit 1 unauthorized drift; exit 2 unreachable or unverifiable. | stdout report (or the --out JSON when DRIFT_ARGS passes one). |
| `make:release-evidence` | static | static | 예 | CI | Release SBOM, license inventory, asset inventory, sizing report, Trivy results of the verified sast.yml run and checksummed evidence bundle build from the release commit with GitHub Actions build identity. | exit 0; fails outside GitHub Actions, on any missing input, or on a Trivy report with a finding that blocks in sast.yml or an identity naming another commit. | dist/evidence bundle (manifest.json, SHA256SUMS and listed files) published with the GitHub release. |
| `make:release-evidence-verify` | static | static | 예 | CI, manual | The evidence bundle verifies offline against a checkout of the release commit (checksums, manifest, SBOM, inventories, Trivy results and their sast.yml run identity). | exit 0; a missing, extra, altered or unparsable file fails. | release.yml job log for the tag; the bundle itself. |
| `tests/12-gateway-route-consistency.sh` | integration | live | 예 | run-all.sh, make test | APISIX Admin API route count matches the declared ApisixRoute CRs (no silent desync between the controller and APISIX). | exit 0. | stdout transcript. |
| `tests/18-profile-validation.sh` | unit | static | 예 | run-all.sh, make test, make validate, CI | BELUGA_PROFILE values resolve to the documented memory/feature settings and invalid profiles are rejected. | exit 0. | CI run URL of the validate job. |
| `tests/19-kakao-overlay-static.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | Kakao Cloud overlay files and renders are consistent (domain, values, terraform base_domain). 참고: Proves render/file consistency only, not a real apply, NLB or NodePort reachability. | exit 0. | CI run URL of the validate job. |
| `tests/26-profile-gitops-static.sh` | render | static | 예 | run-all.sh, make test, make validate, CI | The full profile overlay changes only the root path and beluga-data valueFiles, and renders equal the previous --set form. | exit 0. | CI run URL of the validate job. |
| `tests/28-iceberg-maintenance.sh` | integration | live-opt-in (`MAINT_RUN_ID`) | 아니오 | run-all.sh, make test | A supplied iceberg_table_maintenance run succeeded and svc-maintenance cannot SELECT lake data. | exit 0; SKIP (exit 0) only when MAINT_RUN_ID is unset. | stdout transcript naming the run ID. |
| `tests/29-cdc-slot-wal-retention.sh` | resilience | live | 예 | run-all.sh, make test | CDC slot retained WAL, Connect log size and node filesystem free space stay within bounds. | exit 0; CDC_WAL_MAX_BYTES default 1073741824, CONNECT_LOG_MAX_BYTES default 209715200, NODE_FS_MIN_FREE_PERCENT default 20. | stdout transcript. |
| `tests/31-alerting-pipeline.sh` | integration | live | 예 | run-all.sh, make test | Alerting components are Ready and queryable; where the portal receiver is enabled, routing, webhook delivery and Manager intake work. | exit 0; the backup-sync and portal-receiver parts are skipped when those features are disabled. | stdout transcript. |
| `tests/32-node-clock-sanity.sh` | integration | live | 예 | run-all.sh, make test | Node clocks are within the allowed skew of a trusted operator host. 참고: Run on a trusted operator host, not inside a node VM. | exit 0; NODE_CLOCK_MAX_SKEW_SECONDS default 120. | stdout transcript. |
| `tests/36-cluster-dns-upstream.sh` | resilience | live | 예 | run-all.sh, make test | Go-resolver lookups through CoreDNS succeed for the probe hosts, and the pod resolv.conf drop-in is in place where expected. | exit 0. | stdout transcript. |
| `tests/37-cluster-dns-ha.sh` | resilience | live | 예 | run-all.sh, make test | CoreDNS has ready replicas on distinct schedulable nodes and control-plane nodes carry the soft scheduling preference. | exit 0; skipped (exit 0) on a non-Vagrant provider unless COREDNS_HA_ENABLE=1. | stdout transcript. |
| `tests/38-airflow-remote-logging.sh` | integration | live | 예 | run-all.sh, make test | An Airflow probe DAG run writes its task log to SeaweedFS S3 and the logging credential is denied on beluga-lake. 참고: Writes one DAG run and its log object. | exit 0; SKIP (exit 0) when airflow remote logging is off. | stdout transcript. |

### 범주: `recovery`

Backups exist off-node and restore within the stated recovery-point bound. (QA 보고서 범주: `operations`)

| ID | 범위 | 환경 | 릴리스 필수 | 실행 주체 | 요구사항 | 통과 기준 | 증거 |
|---|---|---|---|---|---|---|---|
| `tests/34-postgres-restore-verify.sh` | recovery | live-opt-in (`RESTORE_DRILL=1`) | 아니오 | run-all.sh, make test | A scratch CNPG cluster restores from object-store backups, schemas (and shop data) match the primary, and restore time (RTO) and recovery-point lag (RPO) are recorded. 참고: Mutating (creates and deletes a throwaway restore target); needs a worker node, so it cannot run on single-node Colima. | exit 0; SKIP (exit 0) only when RESTORE_DRILL is not 1; RPO_MAX_SECONDS default 900, RESTORE_TIMEOUT_SECONDS default 1200, MAX_NODE_MEM_PERCENT default 80. | stdout transcript with the recorded restore time and recovery-point lag. |
| `tests/35-postgres-backup-copy-verify.sh` | recovery | live | 예 | run-all.sh, make test | The off-node backup copy is ready on a separate failure domain and holds byte-identical copies of settled backup objects. 참고: A restore straight from the copy is not exercised. | exit 0; COPY_LAG_MAX_SECONDS default 300; SKIP (exit 0) when seaweedfs.backupCopy is disabled; an extra backup path (manager-db before its first backup) with no settled object or base backup yet is skipped, while the main path must hold backups. | stdout transcript. |

### 범주: `upgrade`

A release can be upgraded onto, and rolled back from, a running installation. (QA 보고서 범주: `operations`)

공백 (검증 없음): No automated upgrade or rollback test exists. make release-preflight proves the cluster has no unauthorized drift before promotion (deployed SHA) and after sync (release SHA), but it does not exercise an upgrade path or a rollback.

### 공백 (검증 없음)

| 범주 | 사유 |
|---|---|
| `upgrade` | No automated upgrade or rollback test exists. make release-preflight proves the cluster has no unauthorized drift before promotion (deployed SHA) and after sync (release SHA), but it does not exercise an upgrade path or a rollback. |
<!-- END GENERATED MATRIX -->

## 이슈 #23 수용 기준 현황

| 기준 | 상태 | 근거 |
|------|------|------|
| 모든 릴리스 필수 요구사항에 검증 방법이 있다 | 부분 충족 | 모든 번호 테스트와 릴리스 게이트를 범주에 연결했고, 게이트가 완전성을 강제한다. 범주 단위라 요구사항별 목록은 아니다. `upgrade`는 검증 방법이 없다(공백으로 기록). `performance`는 단일 클라이언트의 쿼리 지연 시간 한계만 있다. |
| 테스트 범위와 통과/실패 임계값을 문서화했다 | 부분 충족 | 모든 항목에 범위, 환경, 통과 기준이 있다. 임계값은 스크립트가 정의한 경우에만 적었다(예: RPO, 시계 오차, WAL 바이트). 성능은 Vagrant 랩 프로필의 쿼리 지연 시간 한계만 있고, 부하나 처리량 임계값은 없다. |
| 치명적 실패가 릴리스 준비를 막는다 | 부분 충족 | release.yml에서 `make lint`/`make validate`/SAST가 태그 릴리스를 막는다. `make release-preflight`와 `run-all.sh`는 fail-closed다. 실패가 있으면 QA 보고서는 `NOT READY`다. 라이브 단계는 수동이고, 태그 릴리스가 그 증거를 기다리게 하는 장치는 없다. |
| 테스트 결과와 증거를 깨끗한 환경에서 재현할 수 있다 | 부분 충족 | 2026-12-27에 클린 설치 리허설을 한 번 했다(Vagrant 랩, 32GB 프로필). 첫 실행에서 클린 설치에서만 드러나는 결함 두 개를 찾았고, 수정(#873) 뒤 같은 클러스터에서 57개 항목이 모두 통과했다. 테스트 네 개는 일부를 건너뛰었다([기록](https://github.com/dasomel/beluga/issues/23#issuecomment-8123915569)). 첫 실행에서 바로 통과한 클린 설치는 아직 없고, 다른 프로필은 다루지 않았다. |
| 릴리스 수용 보고서를 자동 생성할 수 있다 | 부분 충족 | `make acceptance-report`가 run-all 항목을 실행하고, 테스트별 로그를 sha256과 함께 기록하고, QA 생성기 입력을 쓰고, 기존 생성기로 보고서를 렌더링한다(오프라인 단위 테스트). 라이브 실행은 이슈 #23에 기록하며, 최근 실행은 2026-12-27이다([기록](https://github.com/dasomel/beluga/issues/23#issuecomment-8123915569)). 보고서는 랩 호스트에만 보관하며, 릴리스 증거로 게시하지 않는다. |

이번 단계에서 하지 않은 일: 부하·처리량 테스트, 업그레이드/롤백 테스트, 테스트 보고서를 릴리스
산출물로 보관하는 일, 릴리스 결과 기록.
인수 실행기(`make acceptance-report`)는 첫 단계 이후에 추가됐다. 전체 라이브 결과는
이슈 #23에 기록한다.

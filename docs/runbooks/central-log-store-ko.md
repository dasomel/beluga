# 감사 로그 중앙 저장소

[English](central-log-store.md) | 한국어

VictoriaLogs(`platform-system/victoria-logs`)와 모든 노드의 Fluent Bit 수집기(`log-collection/log-collector`).
설계: [ADR-0016](../adr/0016-central-audit-log-store-ko.md). 보존 90일. **변조에 견디지 않는다**: 분리된 장애 도메인도
Object Lock도 없다.

## 저장 내용

| `audit_source` | 내용 |
|---|---|
| `opa` | decision log: 사용자, 그룹, 작업, 리소스, 결과, 쿼리 id |
| `apisix` | 액세스 로그(stdout): 주소, 호스트, 쿼리 문자열 없는 경로, 상태, 요청 id |
| `lakekeeper` | 감사 이벤트: principal 또는 사용자, 동작, 리소스, 판정 |
| `keycloak` | 서버 로그(로그인·관리 이벤트 포함): 사용자, 클라이언트, 주소 |

각 기록에는 `node`, `stream`, `source_file`(파드를 식별)이 붙는다. 로그 줄은 `_msg`에 그대로 저장한다.

## 읽을 수 있는 주체

기록에는 사용자 이름과 IP 주소가 있다. 게이트웨이 라우트가 없고 조회 API에는 로그인이 없다.

- `platform-system`에서 port-forward나 exec를 할 수 있는 주체(이 랩에서는 k3s admin kubeconfig)
- 노드의 root(볼륨과 원본 로그 파일)
- NetworkPolicy상 9428에 닿는 파드는 수집기와 VictoriaMetrics뿐

Keycloak `admins`는 ArgoCD `role:admin`에 매핑되어 GitOps 리소스를 통해 플랫폼을 바꿀 수 있으므로 저장소에 닿을 수
있다고 본다. 사람을 식별하는 기록을 이슈나 PR에 붙이지 않는다.

## 조회

```bash
kubectl -n platform-system port-forward svc/victoria-logs 9428:9428
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:1h {audit_source="opa"}' -d limit=20
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:24h {audit_source="keycloak"} "org.keycloak.events" | stats count()'
```

JSON 한 줄이 256KB(VictoriaLogs `-insert.maxLineSizeBytes` 기본값)를 넘는 기록은 건너뛰면서 200으로 답하므로
수집기가 재시도하지 않는다. 노드 로그에만 남는다. 개수는 `http://127.0.0.1:9428/metrics`의
`vl_too_long_lines_skipped_total`. 수집기는 2M를 넘는 줄을 건너뛴다.

웹 화면은 `http://127.0.0.1:9428/select/vmui/`. Grafana 데이터소스는 플러그인 다운로드가 필요해 넣지 않았다.

## 확인

`bash tests/55-central-log-store.sh`(라이브, Vagrant는 `BELUGA_GATEWAY_IP=192.168.77.200`). `beluga-analyst`로 한 번
로그인하고 읽기 전용 쿼리를 하나 실행한 뒤 모든 소스에서 그보다 새 기록을 요구한다. 아무것도 바꾸지 않는다.

90일 미만 보존: 데이터가 상한에 가까우면 오래된 날부터 지운다. 가장 오래된 기록을 확인한다.

```bash
curl -s http://127.0.0.1:9428/metrics | grep -E 'vl_storage_log_min_timestamp_seconds|vl_data_size_bytes'
date +%s
```

데이터가 16GiB에 가깝고 가장 오래된 기록이 90일보다 새것이면 노드의 남은 디스크를 확인하고
`maxDiskUsage`만 올린다. `storage`는 바꾸지 않는다. `local-path` 클래스는 확장을 지원하지 않아 기존 claim의 요청을 키우면
`beluga-platform` 동기화가 실패하며, `local-path`는 크기를 강제하지도 않는다.

## 알림

| 알림 | 먼저 확인할 것 |
|---|---|
| `LogStoreDown` | `kubectl -n platform-system get pod -l app=victoria-logs`; PVC Bound; Secret `victoria-metrics-admin-credential` |
| `LogCollectorDown` | `kubectl -n log-collection get pod -o wide` |
| `LogIngestionStopped`, `LogDeliveryFailing` | `kubectl -n log-collection logs ds/log-collector`; 두 네임스페이스의 NetworkPolicy |
| `LogSourceStopped`(라벨 `name`) | 소스 파드와 그 로그; 수집기 로그; `files/logging/fluent-bit.yaml`의 필터; `opa`, `lakekeeper`는 Flink 실행과 DAG `iceberg_table_maintenance`가 pause가 아닌지도 |
| `KeycloakLoginFailures` | [아래](#keycloakloginfailures) |
| `LogStoreNearDiskCap` | 데이터 크기; 데이터 크기와 가장 오래된 기록(위); 16GiB를 넘으면 90일 전에 지워진다 |

저장소가 내려가 있으면 수집기가 노드마다 최대 256M을 버퍼링한다. 교체된 수집기는 현재 로그 파일을 다시 읽으므로 중복이
생긴다. 행 수가 아니라 줄 안의 id로 센다.

## KeycloakLoginFailures

수집기가 10분 안에 로그인 실패를 10건 이상 셌다(#49): `type="LOGIN_ERROR"`이고 error가 `invalid_user_credentials`(틀린
비밀번호나 일회용 코드), `user_not_found`, `user_temporarily_disabled`(잠긴 계정에 대한 시도)인 이벤트다. 그 밖의 로그인
오류, 클라이언트 자격증명 실패, 비활성 계정(`user_disabled`)은 세지 않는다. 알림은 클러스터 단위이며 사용자나 주소를
담지 않는다.

한계: 가동한 지 15분이 안 된 수집기는 제외한다. 처음 5분 동안 그 수집기가 센 실패는 알림에 반영되지 않고, 5~15분의
실패는 늦게 반영된다. 설정을 바꾸면 모든 수집기가 거의 동시에 재시작한다. 로그인 화면에 닿을 수
있으면 누구나 지어낸 사용자 이름으로 이 알림을 울릴 수 있다. 극단적으로 몰리면(실패 줄이 초당 1MB 초과) Keycloak 로그 수집이
느려지고 일부 실패는 세지 못한다.

2026-12-28 라이브로 확인했다. 없는 사용자로 로그인에 11번 실패하자 11건으로 셌다. 수집기 가동이 15분 미만인 동안에는 알림이
보류됐고, 그 뒤 1분 안에 울려 Alertmanager의 Manager 포털 receiver에 도달했다.

이벤트 조회(출력에 사용자 이름과 주소가 있으므로 이슈나 PR에 옮기지 않는다):

```bash
kubectl -n platform-system port-forward svc/victoria-logs 9428:9428
curl -s http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query=_time:30m {audit_source="keycloak"} "org.keycloak.events" "LOGIN_ERROR"' -d limit=100
```

이어서:

1. `username`, `clientId`, `ipAddress`로 묶어 본다. 한 주소에서 여러 사용자면 password spraying, 여러 주소에서 한
   사용자면 표적 시도를 의심한다. 비밀번호가 낡은 스크립트나 클라이언트는 사용자 하나, 주소 하나, 일정한 간격으로 보인다.
2. 출처를 확인한다. `ipAddress`는 Keycloak이 본 값이며 전달 헤더에서 올 수 있다. 같은 시각의 APISIX 액세스 로그와
   대조한다.
3. brute-force 방어를 확인한다(realm `beluga`: 한 사용자가 10회 실패하면 임시 잠금, 최대 15분). 잠긴 사용자는 원인을
   먼저 확인한 뒤 Keycloak 관리 콘솔(Users)에서 해제한다. 잠금은 사용자 단위라 여러 사용자나 없는 사용자 이름에 걸친
   spraying은 막지 못한다.
4. 실패 뒤에 해당 사용자의 로그인이 성공했다면 침해 가능성으로 보고
   [보안 사고 대응](../security-incident-response-ko.md)을 따른다(최소 S3).

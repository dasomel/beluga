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

웹 화면은 `http://127.0.0.1:9428/select/vmui/`. Grafana 데이터소스는 플러그인 다운로드가 필요해 넣지 않았다.

## 확인

`bash tests/55-central-log-store.sh`(라이브, 읽기 전용).

## 알림

| 알림 | 먼저 확인할 것 |
|---|---|
| `LogStoreDown` | `kubectl -n platform-system get pod -l app=victoria-logs`; PVC Bound; Secret `victoria-metrics-admin-credential` |
| `LogCollectorDown` | `kubectl -n log-collection get pod -o wide` |
| `LogIngestionStopped`, `LogDeliveryFailing` | `kubectl -n log-collection logs ds/log-collector`; 두 네임스페이스의 NetworkPolicy |
| `LogStoreNearDiskCap` | 데이터 크기; 90일이 지난 기록은 원래 지워지고 4GiB를 넘으면 더 일찍 지워진다 |

저장소가 내려가 있으면 수집기가 노드마다 최대 256M을 버퍼링한다. 교체된 수집기는 현재 로그 파일을 다시 읽으므로 중복이
생긴다. 행 수가 아니라 줄 안의 id로 센다.

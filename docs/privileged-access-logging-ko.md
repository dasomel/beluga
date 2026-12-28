# 권한 접근 및 데이터베이스 활동 로깅 (제안)

[English](privileged-access-logging.md) | 한국어

이슈 [#44](https://github.com/dasomel/beluga/issues/44) ("Define privileged access and database activity logging controls") 관련.

> **상태: 제안. 문서만 변경.** 이 문서는 매니페스트, 스크립트, `VERSIONS.md` 항목, 정책을 변경하지 않습니다. 저장소에 대한 모든 서술은
> 커밋 `9f74c2b`에서 읽은 `file:line`을 가집니다. 라이브 클러스터에 대한 서술은 2026-10-07에 실행한 읽기 전용 `kubectl` 명령
> ([2.2절](#22-라이브-상태-2026-10-07-실측))에서 나왔거나 **라이브 미검증**으로 표시했습니다. 외부 사실은 [출처](#출처)(접근일 2026-10-07)를 인용하며, 공식 권고를 찾지 못한 경우 그렇게 적었습니다.
> **제안** 또는 **소유자 결정**으로 표시한 수치는 저장소/업스트림 근거가 없습니다.
>
> **2026-12-21 갱신(#44 일부):** 2절과 3절을 바로잡았습니다. realm `beluga`의 Keycloak 사용자 이벤트와 관리자 이벤트는
> 활성 상태입니다(#49 C2 reconcile이 설정). 활성 통제 두 가지(이것과 OPA 결정 로그)는 이제 정적 게이트
> `scripts/ci/check-audit-logging-controls.py`(`make validate`, 보안 게이트 G28)와 읽기 전용 라이브 테스트
> `tests/51-audit-logging-live.sh`(`make test`)로 고정되며, 실측은 [2.4절](#24-라이브-상태-갱신-2026-12-21-실측)에 있습니다. 로깅 설정은
> 바꾸지 않았고, 제안 절(4-7)은 계속 제안이며 모든 소유자 결정(6절)은 열려 있습니다.

이 문서는 [`docs/privileged-access-inventory.md`](privileged-access-inventory.md)를 이어받습니다. 해당 문서는 수락 기준 1(인벤토리)을 이미 충족하며 시스템별 로그 위치를 나열합니다.
이 문서는 기준 2-5를 설계로 다룹니다. 관련 문서: [`docs/audit-retention.md`](audit-retention.md) (저장, 불변성, 이슈 #35),
[`docs/time-synchronization.md`](time-synchronization.md) (타임스탬프, 이슈 #45), [`docs/security-control-evidence-map.md`](security-control-evidence-map.md) (C10 "Logging and audit trail" 행은 2026-12-21부터 `partial`; 이 제안 작성 시에는 `gap`).

## 1. 목적과 이슈 매핑

| 이슈 #44 기준 | 다루는 위치 |
|---|---|
| 권한 접근 경로 인벤토리 | 기존 인벤토리; 반복하지 않음 |
| 보안 관련 권한 작업이 구조화된 레코드를 생성 | 3절, 4.1, 4.2 |
| DB 접근 로깅 정책 문서화 및 적용 | 4.3 |
| 보존/검토 규칙 정의 | 4.5(값은 소유자 결정; 저장은 감사 보존 문서) |
| 주기적 권한 접근 증거 보고서 생성 가능 | 4.6 |

## 2. 현재 상태 (검증됨)

### 2.1 저장소가 정의하는 것

| 시스템 | 사실 | 출처 |
|---|---|---|
| Kubernetes API (k3s) | 감사 옵션이 없는 플래그로 서버 시작 | [`02-k8s-init.sh:27`](../scripts/cluster/02-k8s-init.sh#L27) |
| PostgreSQL | `postgresql.parameters`는 `wal_level`, `max_wal_senders`, `max_replication_slots`만 설정; `pgaudit.*`, `log_connections`, `log_disconnections`, `log_statement` 없음 | [`02-cnpg.yaml:48-51`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L48-L51) |
| PostgreSQL 인증 | `pg_hba` 항목은 세 애플리케이션 로그인 롤에 대한 `host ... ldap`; 클러스터 슈퍼유저 경로는 여기에 선언되지 않음 | [`02-cnpg.yaml:46-47`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46-L47) |
| APISIX 게이트웨이 | 액세스 로그는 `/dev/stdout`, 형식 `$remote_addr - $remote_user [$time_local] $http_host "$request_method $beluga_log_path $server_protocol" $status $body_bytes_sent $request_time $request_id`(#9부터. `$beluga_log_path`는 쿼리 문자열을 뺀 클라이언트 경로, 2.1.1 참고): 요청 ID는 게이트웨이 로그에만 있고 `$remote_user` 이상의 인증 신원 없음. 관리 변경 감사는 확립되지 않음 | [`apisix-gateway.yaml:70-81`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L70-L81) |
| OPA (Trino 인가) | 결정 로그가 콘솔로 활성화됨 | [`opa.yaml:10-11`](../gitops/charts/beluga-platform/templates/opa.yaml#L10-L11) |
| Keycloak (realm `beluga`) | **2026-12-21 정정.** keycloak-clients Sync 훅(#49 C2)이 사용자 이벤트(`eventsEnabled`, `eventsExpiration` 2592000초 = 30일)와 관리자 이벤트(`adminEventsEnabled`)가 꺼져 있으면 켬; 관리자 이벤트 details(`adminEventsDetailsEnabled`, 자격증명이 섞일 수 있는 representation)는 설정하지 않아 Keycloak 기본값 꺼짐 유지. 이벤트는 Keycloak DB에 저장되며 다른 곳으로 보내는 이벤트 리스너는 없음. 30일 만료는 사용자 이벤트에만 적용된다. 관리자 이벤트는 realm 속성 `adminEventsExpiration`이 설정된 경우에만 삭제되며 이 저장소는 설정하지 않는다(Keycloak 26.8.2 소스 [S8], **라이브 미검증**). `master` realm은 reconcile하지 않음(이벤트 꺼짐; 범위 밖, D5/D6) | [`keycloak-clients.yaml:1154-1200`](../gitops/charts/beluga-platform/templates/keycloak-clients.yaml#L1154-L1200) |
| Lakekeeper (#9) | v0.15.1([`VERSIONS.md`](../VERSIONS.md)에 고정)은 감사 이벤트를 기본으로 남긴다(`LAKEKEEPER__AUDIT__TRACING__ENABLED` 기본값 `true` [S7]). 차트는 이 변수도 `RUST_LOG`도 설정하지 않는다. 레코드는 `"event_source": "audit"`인 JSON 줄로 컨테이너 stdout에 남고 사용자 식별자를 담는다. Trino는 Lakekeeper를 자기 서비스 신원으로 호출하므로 쿼리를 실행한 사람은 이 레코드에 나오지 않는다. #9 준비 중 Vagrant 클러스터에서 라이브로 확인 | [`04-lakekeeper.yaml`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml) |
| Trino | 렌더된 차트에 이벤트 리스너(`event-listener.properties`, `event-listener.config-files`) 없음 | 렌더된 `beluga-data` 차트(게이트 INFO 줄) |
| Kafka | values에 따라 인가자는 OPA(`OpaAuthorizer`) 또는 Strimzi `simple` ACL | [`03-strimzi-kafka.yaml:49`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L49), [`:51-55`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L51-L55) |
| 기타 시스템 | `gitops/`와 `scripts/`(CI/릴리스/에이전트/리서치 도구 제외)에서 `audit`(대소문자 무시) 검색: 일치 없음. `gitops/`에서 `accesslog`, `slapo`, `loglevel`, `eventsEnabled`, `adminEventsEnabled`, `jboss-logging` 검색: `9f74c2b`에서 일치 없음. #49 C2 이후 `eventsEnabled`, `adminEventsEnabled`는 위 Keycloak 행에 일치; 나머지 용어는 여전히 일치 없음 | `9f74c2b` 기준 검색, 2026-12-21 재확인 |
| 다른 곳의 기존 레코드 | 운영 에이전트는 UTC 타임스탬프의 구조화된 레코드를 쓰고 상관 ID를 요구(에이전트 도구이며 플랫폼 감사가 아님) | [`operations_agent.py:96`](../scripts/agent/operations_agent.py#L96), [`:123`](../scripts/agent/operations_agent.py#L123) |
| 검증기 | 증거 맵 C10 "Logging and audit trail" 행은 `partial`(2026-12-21): `scripts/ci/check-audit-logging-controls.py`는 OPA 결정 로그나 Keycloak 이벤트 reconcile이 후퇴하면 `make validate`를 실패시키고, k3s 감사(D2), PostgreSQL/pgaudit 로깅(D3), Trino 이벤트 리스너(D4)는 INFO 공백으로 출력; 라이브 대응 `tests/51-audit-logging-live.sh` | [`security-control-evidence-map-ko.md`](security-control-evidence-map-ko.md) |
| 로그 목적지 | 2026-12-27부터 OPA, APISIX(stdout), Lakekeeper 감사, Keycloak 로그의 VictoriaLogs 90일 저장([ADR-0016](adr/0016-central-audit-log-store-ko.md); 2026-12-28 `tests/55`로 라이브 확인, 변조에 견디지 않음). 2.2의 라이브 점검은 그 이전 | [`log-store.yaml`](../gitops/charts/beluga-platform/templates/log-store.yaml) |

#### 2.1.1 게이트웨이 액세스 로그 내용 (#9)

- 기록 경로: 클라이언트가 보낸 `$request_uri`(퍼센트 인코딩 유지, 리라이트 전)를 첫 `?` 또는 `#`에서 자른 값. 인코딩된 `%3F`는 경로의 일부라 남는다. 쿼리 문자열은 기록하지 않으므로 운영자는 요청 파라미터(S3 목록 prefix, OAuth `error=`, 페이지 번호)와 잘못된 요청의 원본 요청 줄을 더는 볼 수 없다.
- 이스케이프는 nginx `default`: `"`, `\`, 비출력 바이트는 `\xXX`로 기록된다.
- `$request_id`는 nginx가 생성한다. 업스트림에 전달하지 않고 `request-id` 플러그인을 켠 라우트가 없어 업스트림 로그와는 연결되지 않는다.
- **다루지 않는 것:** nginx 오류 로그(stderr, 레벨 `warn`)는 요청 처리 중 발생한 경고·오류(예: OIDC 콜백 실패)에 쿼리를 포함한 전체 `request:` 줄과 `upstream:`, `referrer:`를 덧붙인다. Manager web 액세스 로그는 쿼리 문자열과 Referer를 기록하지 않는다(#817부터, #820이 고정한 web 이미지). 그 nginx 오류 로그에는 요청 라인이 남을 수 있다. 업스트림 애플리케이션은 각자의 로그를 남긴다. 2.1.2 참고.
- 롤아웃: `apisix` Deployment에는 설정 checksum 애너테이션이 없어 재시작 전까지 이전 형식이 유지된다.
  1. 동기화된 ConfigMap에 새 형식이 있는지 확인한다: `kubectl -n platform-system get cm apisix-config -o yaml | grep beluga_log_path`.
  2. `kubectl -n platform-system rollout restart deploy/apisix`
  3. `kubectl -n platform-system rollout status deploy/apisix`
  4. `tests/12-gateway-route-consistency.sh`와 `tests/20-gateway-sso.sh`를 실행한다.

  새 파드는 컨트롤러가 설정을 다시 밀어 넣기 전까지 라우트 없이 뜨므로 짧은 404 구간이 생길 수 있다. 그 길이는 측정하지 않았다.
- 검사: `scripts/ci/check-apisix-access-log.py`(`make validate`), 라이브 전용 `tests/20-gateway-sso.sh`.

#### 2.1.2 게이트웨이 오류 로그: 남아 있는 쿼리 문자열 누출 (#9)

`apisix` 컨테이너의 stderr(`error_log /dev/stderr warn`)에는 OIDC 콜백 파라미터가 여전히 남을 수 있다. 아래 메시지 문구는 lua-resty-openidc 1.9.3과 APISIX 3.21.0 소스에서 읽은 것이며, 라이브 오류 로그 줄은 수집하지 않았다(**라이브 미검증**).

경고·오류가 발생한 요청에서 남을 수 있는 것:

- **nginx 접미부:** `request: "GET /...?<query>"`와 `upstream:`, `referrer:`. 게이트웨이 뒤의 모든 호스트에 해당한다. 자체 OIDC 로그인을 하는 애플리케이션의 콜백과, `id_token_hint`(code가 아니라 토큰)가 붙은 로그아웃 같은 Keycloak URL도 포함된다.
- **openidc가 직접 쓰는 메시지:** `code`나 `state`가 없으면 `unhandled request to the redirect_uri: <경로와 쿼리>`(APISIX가 `OIDC authentication failed: ...`로 한 번 더 기록), state 불일치 시 전달된 `state`와 저장된 `state` 둘 다, `iss`·`client_id` 불일치 시 전달된 값. 토큰 엔드포인트·ID 토큰 실패에는 공급자의 오류 응답과 클레임 값이 들어갈 수 있다.

읽을 수 있는 주체: 노드의 root(컨테이너 로그 파일), k3s admin kubeconfig 또는 `platform-system`의 `pods/log` 권한을 가진 신원, ArgoCD `role:admin`에 매핑된 Keycloak `admins`([`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh); 이 내장 정책에는 파드 로그가 포함된다, 라이브 미검증). 이 저장소의 `pods/log` Role(Airflow)은 `orchestration`과 `analytics`에만 해당한다.

마스킹하지 않는 이유: 접미부는 nginx가 직접 붙이고, `error_log`는 목적지와 레벨만 받으며(형식 지정 없음), APISIX `data-mask` 플러그인은 log 단계에서 실행되어 오류 로그 줄에는 영향이 없다. 레벨을 올리면 진단 정보를 잃고 error 줄은 그대로 남는다.

**규칙: 쿼리 문자열과 위 메시지 값을 먼저 마스킹하지 않는다면, 이 스트림을 읽는 로그 수집기·전달기·저장소를 추가하지 않는다.** APISIX `error-log-logger`도 같은 줄을 내보내므로 이 규칙의 대상이다.

중앙 로그 저장소(ADR-0016)는 저장 전에 `apisix` 컨테이너의 stderr 스트림 전체를 버려 이 규칙을 따른다. `tests/55-central-log-store.sh`가 저장된 것이 없는지 확인한다.

완화책이 하는 일과 하지 않는 일:

- 게이트웨이 로그인 라우트 세 개(Flink, SeaweedFS filer, Lakekeeper UI)는 PKCE(`use_pkce: true`, S256)를 보낸다. 이런 로그인에 발급된 code는 code와 client secret만으로는 교환할 수 없다. Keycloak이 verifier도 요구하며, verifier는 암호화된 세션 쿠키에 있다.
- realm 인가 코드 수명(`accessCodeLifespan`)은 60초이며 realm import에 설정하고, 기존 realm에는 `keycloak-clients` Sync 훅이 다시 적용한다. realm `beluga`의 모든 클라이언트에 적용된다. code는 일회용이기도 하다.
- 로그에 남는 것 자체는 **줄이지 않는다.** `state`, `id_token_hint`, 그 밖의 쿼리 파라미터와 메시지 값은 계속 기록되며 PKCE는 이들을 보호하지 않는다.
- 자체 로그인을 하는 애플리케이션 중 Manager 콘솔과 Grafana([`grafana.ini`](../gitops/charts/beluga-platform/files/observability/grafana.ini)의 `use_pkce = true`)는 이미 PKCE를 쓴다. 여기의 PKCE 변경은 ArgoCD, Trino, Superset, Airflow, OpenMetadata(`full` 프로파일)의 code를 다루지 않으며 이들에는 수명만 적용된다.
- Keycloak은 기밀 클라이언트 `apisix-gateway`에 PKCE S256을 요구한다(`pkce.code.challenge.method`. realm import에 선언하고 기존 realm에는 `keycloak-clients` Sync 훅이 다시 적용한다). 따라서 challenge 없는 인가 요청은 `invalid_request`로 거부된다. 검사: `scripts/ci/check-gateway-sso.py`, 라이브 전용 `tests/20-gateway-sso.sh`.

아래 두 절차는 라이브 클러스터를 바꾼다. 모든 셸에서 [break-glass 사전 조건](runbooks/gitops-break-glass-ko.md#사전-조건)의 격리된 `KUBECONFIG`를 쓴다. 그 사전 조건은 Vagrant 파일 `.kube/config`로 만든다. 현재 Kakao 클러스터는 없으며(2026-10-21 삭제), 재배포했다면 SSH 터널을 연 상태에서 새로 받은 `.kube/kakao-config`로 만든다([Kakao README](../csp/kakao-cloud/README.md)). 어느 클러스터인지는 `kubectl get nodes -o wide`의 `INTERNAL-IP`로 확인한다. `192.168.77.x`면 Vagrant이고, Kakao는 자체 서브넷(기본 `172.16.0.x`)을 쓴다. 노드 이름은 양쪽이 같아 구분 근거가 되지 않는다. Vagrant와 Kakao는 리소스 이름이 같아, 잘못된 클러스터도 이 명령을 오류 없이 받아들인다.

**업그레이드 순서**(#819가 아직 없는 클러스터, 예: 한동안 동기화를 멈춘 클러스터). `beluga-data`가 `beluga-platform`보다 **먼저** 동기화되어야 한다. 앞의 것은 게이트웨이 로그인 라우트 세 개(`use_pkce`)를, 뒤의 것은 realm import와 PKCE를 요구하는 `keycloak-clients` 훅을 소유한다. 둘 다 sync wave나 의존 관계 없이 `HEAD`에서 자동 동기화하므로 저장소에는 이 순서를 강제하는 장치가 없다. `beluga-platform`이 먼저 적용되면 `beluga-data`가 동기화될 때까지 세 라우트의 로그인이 실패한다. 순서를 지키려면 다음과 같이 한다.

1. 클러스터가 새 리비전을 가져가기 전에 `beluga-root`, 그다음 `beluga-platform`을 중지하고 확인한다. [break-glass](runbooks/gitops-break-glass-ko.md#절차) 1·2단계를 `<app>` = `beluga-platform`으로 따르며, 진행 중인 sync 재확인까지 한다. `beluga-data`는 자동 동기화 상태로 둔다.
2. `beluga-data`가 동기화되기를 기다린 뒤 다음을 실행한다. 로그인이 아니라 라우트 리소스를 확인한다.

   ```bash
   n=$(kubectl get apisixroute -A -o yaml | grep -c 'use_pkce: true')
   if [ "$n" = 3 ]; then echo "OK: 3 routes, restore"; else echo "STOP: $n of 3, do not restore"; fi
   ```

3. **`OK`가 나온 뒤에만** break-glass 5~7단계(복구, Synced/Healthy 확인, 남은 `kubectl-patch` field manager 제거)로 복구한다.

`beluga-root`를 중지한 동안 `beluga-data`는 기존 Application spec을 유지하고 차트만 `HEAD`에서 가져온다. #819부터 #824까지의 커밋은 이 spec을 바꾸지 않았다. 그보다 앞선 spec 변경(예: values 파일 추가)이 없는 오래된 클러스터는 평가하지 않았다.

**롤백.** 라우트에서 `use_pkce`를 빼기 전에 Keycloak의 요구를 먼저 해제한다. 그렇지 않으면 모든 게이트웨이 로그인이 실패한다. 두 revert를 하나의 변경에 담으면 두 Application의 동기화 순서가 정해지지 않으므로 `main`에 따로 머지한다.

1. #822를 되돌려(`git revert d7b74352`) 머지한다. CHANGELOG 두 개와 이 문서의 두 언어판에서 충돌하므로, 이 안내가 남도록 현재 본문을 유지한다. `beluga-platform`이 그 리비전에 대해 `Succeeded`가 될 때까지 기다린다(`kubectl -n argocd get application beluga-platform -o jsonpath='{.status.operationState.phase} {.status.operationState.syncResult.revision}'`). 선언이 남아 있으면 훅이 다음 실행에서 속성을 다시 설정한다.
2. 훅은 선언한 속성만 쓰므로 기존 클라이언트에는 속성이 남는다. 관리 콘솔에서 `apisix-gateway` 클라이언트의 PKCE method를 비우거나, 훅이 쓰는 관리자 자격증명으로 관리 API에서 비운다. 다음 명령은 다른 셸에서 계속 실행해 둔다.

   ```bash
   kubectl -n iam port-forward svc/keycloak 18080:8080
   ```

   그다음 블록 전체를 실행한다. 첫 실패에서 멈추며, `cleared: None`으로 끝나야 성공이다. 클라이언트 응답에는 client secret도 들어 있으므로 필드 하나씩만 출력한다.

   ```bash
   (
     set -eu -o pipefail
     KC=http://127.0.0.1:18080
     TOKEN=$(kubectl -n iam get secret keycloak-admin-credential -o jsonpath='{.data.password}' | base64 -d |
       curl -sSf "$KC/realms/master/protocol/openid-connect/token" -d client_id=admin-cli -d grant_type=password \
         -d username=admin --data-urlencode password@- |
       python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
     [ -n "$TOKEN" ] || { echo "STOP: empty token"; exit 1; }
     kc() { printf 'Authorization: Bearer %s' "$TOKEN" | curl -sSf -H @- "$@"; }
     ID=$(kc "$KC/admin/realms/beluga/clients?clientId=apisix-gateway" |
       python3 -c 'import json,sys; c=json.load(sys.stdin); print(c[0]["id"] if c else "")')
     [ -n "$ID" ] || { echo "STOP: client apisix-gateway not found"; exit 1; }
     kc -X PUT -H 'Content-Type: application/json' -d '{"attributes":{"pkce.code.challenge.method":""}}' \
       "$KC/admin/realms/beluga/clients/$ID"
     LEFT=$(kc "$KC/admin/realms/beluga/clients/$ID" |
       python3 -c 'import json,sys; print(json.load(sys.stdin)["attributes"].get("pkce.code.challenge.method"))')
     [ "$LEFT" = None ] || { echo "STOP: attribute is still $LEFT"; exit 1; }
     echo "cleared: $LEFT"
   )
   ```

3. 라우트도 PKCE를 보내지 않아야 할 때만 #819 **전체**를 되돌려(`git revert 5051a282`, 충돌 처리는 같음) 머지한다. `use_pkce: true`만 지우면 `make validate`가 실패한다(`scripts/ci/check-gateway-sso.py` 규칙 12). 전체 revert는 선언된 60초 `accessCodeLifespan`과 그 검사도 제거한다. 훅 코드상 기존 realm은 다시 쓰는 곳이 없으므로 60초를 유지한다.

Keycloak 26.8.2 소스에서 PKCE는 값이 null이 아니고 비어 있지 않을 때만 강제되며([`AuthorizationEndpointChecker.java:343-350`](https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/endpoints/AuthorizationEndpointChecker.java#L343-L350)), 빈 값을 설정하면 저장된 속성이 삭제된다([JPA `ClientAdapter.java:306-318`](https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/models/jpa/ClientAdapter.java#L306-L318)).

**라이브 증거:** `beluga-root`와 `beluga-platform`의 중지·복구는 2026-12-20에 실행했다([break-glass dry run](runbooks/gitops-break-glass-ko.md#모의-실행-증거-2026-12-20)). 이 업그레이드 순서, 라우트 개수 확인, 관리 API 롤백은 **라이브 클러스터에서 실행하지 않았다.**

### 2.2 라이브 상태 (2026-10-07 실측)

| 측정 | 명령 | 결과 |
|---|---|---|
| k3s 서버 인자 | `kubectl get node master-1 -o jsonpath='{.metadata.annotations.k3s\.io/node-args}'` | `audit-log-path`, `audit-policy-file`, `kube-apiserver-arg` 없음. 따라서 이 어노테이션에 나타나지 않는 `config.yaml`로 설정하지 않았다면 API 감사는 꺼져 있음(**미검증**) |
| PostgreSQL 파라미터 (Cluster spec) | `kubectl get cluster.postgresql.cnpg.io -n database postgres-main -o jsonpath='{.spec.postgresql.parameters}'` | `log_destination: csvlog`, `logging_collector: on`, `log_rotation_age: 0`, `log_rotation_size: 0`, `shared_preload_libraries: ""`, `pgaudit.*` 없음, `log_connections` 없음: **pgaudit이 로드되지 않음**. SQL로 유효 값은 조회하지 않음 |
| 로그 파이프라인 | `kubectl get pods -A \| grep -E "prom\|graf\|loki\|alert\|fluent\|vector\|otel\|falco"` | 일치 없음: 실행 중인 수집기나 저장소 없음; 컨테이너 로그는 노드에만 존재 |
| Keycloak, ArgoCD, LDAP, SeaweedFS, Lakekeeper의 관리/감사 이벤트 | 애플리케이션 자격증명/API 필요 | 2026-10-07 **라이브 미검증**; Keycloak은 2026-12-21 실측, 2.4 참조 |

클러스터 생성 후 3일이므로 검토할 보존 이력이 없습니다.

### 2.3 사용한 업스트림 사실

- Kubernetes: 감사는 기본 활성화되지 않음; 정책 파일(`--audit-policy-file`) 필요; 수준 `None`, `Metadata`, `Request`, `RequestResponse`; 로그 및 웹훅 백엔드; 플래그 `--audit-log-path`, `--audit-log-maxage`, `--audit-log-maxbackup`, `--audit-log-maxsize`; Secret과 ConfigMap은 `Metadata`만 기록하는 것이 모범 사례 [S1].
- k3s: 감사를 기본 활성화하지 않으며 로그 디렉터리나 정책을 만들지 않음; 감사 플래그의 `kube-apiserver-arg` 항목과 최소 `Metadata` 정책 예시를 제시. 해당 페이지의 샘플 수치(30일, 백업 10개, 100 MB)는 예시이며 권고가 아님 [S2].
- pgAudit: `shared_preload_libraries`로 로드; 클래스 READ, WRITE, FUNCTION, ROLE, DDL, MISC, MISC_SET, ALL; 파라미터 로깅은 **기본 꺼짐**이며 켜면 민감한 값이 노출될 수 있음; `pgaudit.log_catalog`가 카탈로그 잡음을 줄임; `pgaudit.role`을 통한 객체 수준 감사; 항목은 표준 PostgreSQL 로그로 출력; pgAudit v17.X는 PostgreSQL 17 대상 [S3].
- CloudNativePG v1.30.0: `pgaudit.*` 파라미터가 있으면 오퍼레이터가 `shared_preload_libraries`와 확장 생성을 자동 관리; pgaudit 레코드는 JSON 로그에 `logger: pgaudit`와 `audit` 객체로 나타남 [S4]. 읽은 페이지에는 `log_connections`에 대한 언급이 없음.
- PostgreSQL 17: `log_connections` 기본 `off`, `log_disconnections` 기본 `off`, `log_statement` 기본 `none`, `log_line_prefix` 기본 `'%m [%p] '`, `log_timezone` 내장 기본 `GMT` [S5].
- Keycloak: 서버 관리 가이드에 사용자 이벤트 감사와 관리 이벤트 감사, 이벤트 리스너(`jboss-logging` 언급), 이벤트 만료, 데이터베이스 이벤트 저장이 있음; 세부 설정은 읽지 않음 [S6].
- 권한 접근 레코드의 최소 보존 기간과 검토 주기: 읽은 출처에 **공식 권고 없음**; 소유자 결정.

### 2.4 라이브 상태 갱신 (2026-12-21 실측)

Vagrant 클러스터에서 `tests/51-audit-logging-live.sh`(읽기 전용)를 실행한 결과:

| 측정 | 방법 | 결과 |
|---|---|---|
| Keycloak realm `beluga` 이벤트 | 라이브 `KC_DB_URL`이 가리키는 CNPG 프라이머리(`database/postgres-main`, 데이터베이스 `keycloak`)에서 `BEGIN READ ONLY` 안의 `psql`: `realm.events_enabled`, `admin_events_enabled`, `admin_events_details_enabled`, `events_expiration` | `t`, `t`, `f`, `2592000` |
| Keycloak realm `master` 이벤트 | 같은 쿼리 | `events_enabled` `f`, `admin_events_enabled` `f`(범위 밖, D5/D6) |
| OPA 결정 로깅 | `kubectl port-forward service/opa`(kubelet 경로라 NetworkPolicy 대상 아님; OPA는 API 인증/인가 없이 실행)로 Trino의 `opa.policy.uri`인 `/v1/data/trino/allow`에 합성 입력(사용자 `beluga-audit-probe`, 그룹 없음, `ExecuteQuery`)을 한 번 POST; 응답의 `decision_id`가 `"msg":"Decision Log"` 줄에 나타나야 함 | 프로브 결정이 기록됨(결과 `false`), 몇 초 안에 발견; 연속 실행과 `AUDIT_OPA_LOG_SINCE=1s` 실행 모두 통과 |
| OPA 일반 결정(정보용) | `kubectl logs -l app=opa --since=6h`에서 프로브 사용자를 뺀 결정 줄 수(입력은 출력하지 않음) | 432줄, 최신 `2026-12-21T11:30:06Z`; OPA 파드 재시작 시 초기화되므로 단언하지 않음 |

테스트는 `kubectl exec psql`로 CNPG `postgres` 슈퍼유저로 읽습니다(tests/33, tests/50 경로). 이 접근 자체도 D3/D5가 결정되기 전까지는 감사되지 않습니다. OPA 프로브는 아무것도 쓰지 않고, 합성 사용자의 결정 로그 한 줄을 OPA stdout에 더할 뿐입니다.
k3s API 감사, PostgreSQL 연결/문장 로깅과 pgaudit, Trino 이벤트 리스너는 라이브로 다시 측정하지 않았고, 게이트가 저장소에 없음을 보고합니다.

### 2.5 쿼리 하나를 통제 지점 전체에서 추적하기 (#9)

**테스트로**(라이브, 읽기 전용, 1분 이내):

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml BELUGA_GATEWAY_IP=<게이트웨이 IP> bash tests/54-access-trace-live.sh
```

`beluga-analyst`로 로그인해 허용 쿼리(`iceberg.lake.orders`)와 거부 쿼리(`iceberg.lake.customers`)를 하나씩 `SELECT`하고, 각각의 Trino query id, 그 id를 가진 모든 OPA 결정, 게이트웨이 요청 id를 Keycloak `LOGIN` 이벤트 하나에 묶어 출력한다. 연결이 하나라도 빠지거나 파드가 재시작했거나 로그가 로테이션되면 실패한다. `BELUGA_GATEWAY_IP`는 `*.local.beluga.internal`이 게이트웨이로 풀리지 않을 때만 필요하다.

**수동으로.** 시작 시각을 UTC(`T`)로 적고 클라이언트 응답에서 쿼리 `id`를 얻는다. 아래 원본 줄에는 식별자, 컬럼 이름, 요청 경로가 있으므로 티켓에 붙여 넣지 않는다.

| 단계 | 위치 | 방법 | 연결 키 |
|---|---|---|---|
| 1 | 클라이언트 | `POST /v1/statement` 응답의 `id` | query id |
| 2 | OPA | `kubectl -n iam logs deploy/opa --since-time=$T \| grep <query id>` 후 `decision_id`, `input.action`, `result`, `input.context.identity` 확인. `queryId`가 없는 결정은 쿼리에 귀속할 수 없다 | `input.context.queryId` |
| 3 | APISIX | `kubectl -n platform-system logs deploy/apisix -c apisix --since-time=$T \| grep <query id>`. 마지막 필드가 게이트웨이 요청 id, 그 앞쪽에 상태 코드가 있다. 최초 `POST /v1/statement`는 경로에 query id가 없어 이렇게는 찾지 못한다 | 경로의 query id |
| 4 | Keycloak | `postgres-main` primary의 `keycloak` 데이터베이스에서 `BEGIN READ ONLY` 안에서: `SELECT event_time, type, client_id, session_id, error FROM event_entity WHERE session_id = '<sid>';` | access token의 `sid` 클레임 |
| 5 | Lakekeeper | `kubectl -n lakehouse logs deploy/lakekeeper --since-time=$T \| grep '"event_source":"audit"'` | 시간뿐. 사용자에게 귀속할 수 **없다** |

이 로그인에서 `sid`는 이벤트의 `session_id`와 같다. Keycloak 26.8.2 소스에서 password grant는 사용자 세션을 이벤트에 붙이고([S9]) access token은 같은 세션 id를 쓴다([S10]). 테스트도 이를 검사한다. 토큰이 없으면 `LOGIN` 이벤트의 사용자 이름과 시각이 가장 가까운 단서이지만, 그 이벤트가 해당 쿼리의 것이라는 증명은 아니다.

테스트는 두 쿼리의 첫 OPA/게이트웨이 증거부터 마지막 증거까지(±2초)의 Lakekeeper 이벤트만 나열한다. 두 쿼리 모두에서 Trino 서비스 신원은 `view:<테이블 이름>`에 대한 `get_metadata`가 `decision: denied`, `failure_reason: resource_not_found`로 나오고, 이어서 테이블 검사가 `allowed`로 나온다. **라이브에서 확인**(Vagrant 클러스터, 2026-12-24, 커밋 `46613a27`): Trino는 이름을 먼저 뷰로 찾고 그런 뷰는 없다. 권한 문제가 아니므로 이 쌍을 사용자 쿼리가 거부된 것으로 읽으면 안 된다.

한계: Trino에 이벤트 리스너가 없어 쿼리 문장과 query id를 묶는 서버 측 기록이 없다. 게이트웨이 요청 id는 Trino로 전달되지 않는다. 노드의 로그는 로테이션이나 파드 교체로 사라진다. 중앙 저장소가 사본을 90일 보관하지만([audit-retention](audit-retention-ko.md) 2.4) `tests/54`는 아직 그것을 읽지 않는다.

## 3. 수락 기준 대비 간극

| 수락 기준 | 상태 | 이유 |
|---|---|---|
| 권한 접근 경로 인벤토리 | **완료** | [`privileged-access-inventory.md`](privileged-access-inventory.md) |
| 보안 관련 권한 작업이 구조화된 레코드를 생성 | **미충족**(OPA 결정, Keycloak realm `beluga` 이벤트, APISIX 액세스 로그는 부분) | API 감사 꺼짐, pgaudit 미로드, Trino 이벤트 리스너 없음, LDAP/ArgoCD/APISIX 관리 감사 미확립, `master` realm 이벤트 꺼짐; realm `beluga`의 Keycloak 사용자/관리자 이벤트는 켜져 있음(2026-12-21 정정; Keycloak DB에 저장, 사용자 이벤트는 30일, 관리자 이벤트는 만료 미설정); Lakekeeper 감사 이벤트, OPA 결정 로그, 게이트웨이 액세스 로그는 컨테이너 stdout으로 감. OPA 결정 로그와 Keycloak 이벤트는 조용한 후퇴에 대해 고정됨(게이트 G28, 라이브 테스트 51) |
| 보호 대상 데이터 경로에 DB 접근 로깅 정책이 문서화되고 적용됨 | **미충족** | 이 제안 이전에는 문서화되지 않음; 적용된 것 없음; "보호 대상 데이터 경로"가 아직 정의되지 않음(4.3 참조) |
| 보존/검토 규칙 정의 | **부분** | 중앙 저장소의 네 로그 소스는 90일(ADR-0016), 검토 규칙 없음 |
| 주기적 증거 보고서 생성 가능 | **미충족** | 보고할 레코드 소스가 없음; 인벤토리 자체는 정적 |

## 4. 제안 (모든 항목은 제안)

### 4.1 공통 레코드 내용

각 권한 작업 레코드는 행위자(신원과 인증 방식), 타임스탬프(`Z` 접미사의 UTC RFC 3339, 시간 문서 참조), 출처(주소/호스트), 대상(시스템과 객체), 작업, 결과(성공/거부/오류),
그리고 시스템이 허용하는 범위에서 게이트웨이, 애플리케이션, 데이터베이스에 걸쳐 전파되는 상관 ID를 가집니다. 요청 또는 행 페이로드는 기본적으로 기록하지 않으며(이슈 요구), Secret과 ConfigMap은 메타데이터 수준만 기록합니다 [S1].

다음 두 필드는 처리자, 처리일시, 접속지, 정보주체, 수행업무를 기록하도록 하는 개인정보 보호법과 그 시행령의 접속기록 항목에서 가져왔습니다:
`subject_id`는 정보주체 또는 데이터셋 수준의 주체(선택; Trino는 사람이 아니라 쿼리를 보므로 테이블이나 데이터셋 수준으로만 거칠게 채울 수 있음), `task`는 수행업무(작업 목적)입니다.
주체 식별자는 식별자일 뿐이며 [`policies/data-standards.yaml`](../policies/data-standards.yaml)에서 `pii`로 분류된 데이터의 사본이 아닙니다.
이 필드들이 특정 법적 의무를 충족하는지는 여기서 판단하지 않습니다.

**참조 구현(2026-12-22 추가, #44):** [`tools/access-log-chain`](../tools/access-log-chain/README.md)은 이 레코드 형식을 엄격한 JSONL로 고정하는 Rust 라이브러리와 CLI입니다
(`actor_id`, `auth_method`, `accessed_at`, `client_addr`, `target_system`, `target_object`, `subject_id`, `task`, `action`, `outcome`, `correlation_id`; 알 수 없는 필드 거부; UTC `Z` 타임스탬프만 허용).
그 위에 SHA-256 해시 체인(`prev_hash`, `record_hash`), 세그먼트 검증, [`audit-retention-ko.md`](audit-retention-ko.md) 4.3에 부분적으로 맞춘 세그먼트별 매니페스트(순번, 매니페스트 체인, 서명 없음)를 두며, 골든 벡터를 커밋했습니다.
Apache-2.0 [egovframe-boot-starter-access-log](https://github.com/dasomel/egovframe-boot-starter-access-log)를 이식하되 `|` 결합 대신 모호하지 않은 길이 접두 인코딩을 씁니다.
**어떤 수집 경로에도 연결되어 있지 않습니다**: Trino 이벤트 리스너, pgaudit, Kubernetes 감사, Keycloak 리스너 중 어느 것도 이 레코드를 쓰지 않으며, 중앙 로그 저장소(ADR-0016)는 이 형식이 아니라 원본 로그 줄을 보관합니다. 분리된 감사 저장소(감사 보존 D3)와 매니페스트 서명 키 보관(감사 보존 D4)은 소유자 결정으로 남아 있습니다.
작성자와 분리해 저장하거나 서명한 매니페스트가 없으면 세그먼트 전체 재작성은 탐지할 수 없고, 체인은 직렬화된 단일 작성자를 전제합니다.

### 4.2 시스템별 수집 메커니즘

| 시스템 | 권한 작업(인벤토리 기준) | 후보 메커니즘 | 비고 |
|---|---|---|---|
| Kubernetes | cluster-admin kubeconfig 사용, RBAC 변경, Secret 읽기 | k3s 감사 정책과 로그/웹훅 백엔드 [S1, S2] | 시작 정책 `Metadata`; Secret/ConfigMap은 `Metadata`; 보안 프로파일은 로테이션 설정 필요(**D2**) |
| PostgreSQL | 슈퍼유저/소유자 연결, 롤/DDL 변경, 보호 테이블 접근 | `ROLE`, `DDL` 클래스와 보호 테이블에 대한 객체 감사(`pgaudit.role`)를 쓰는 pgaudit; `log_connections`/`log_disconnections` 켬 [S3, S4, S5] | 파라미터 로깅은 끔 유지 [S3]; `log_timezone`을 명시 설정 [S5] |
| Keycloak | 관리 콘솔/REST 작업, 로그인 이벤트 | 로깅 리스너를 쓰는 관리 이벤트와 로그인 이벤트 [S6] | realm `beluga`에서 활성(2.1), Keycloak DB에 저장; 성공 이벤트도 이제 stdout과 중앙 로그 저장소로 감(ADR-0016); 남은 것: `master` realm(D5/D6) |
| APISIX | 관리 API 키 사용, 라우트 변경 | 요청 ID 필드와 신원이 있는 액세스 로그; 관리 API 액세스 로그 | `apisix-gateway.yaml:81`의 형식 변경 |
| ArgoCD | sync/삭제, 관리자 로그인 | 이번 조사에서 조사하지 않음 | 소유자 후속 |
| Kafka | ACL/인가 결정 | 인가자 로깅 | 이번 조사에서 조사하지 않음 |
| OPA / Trino 인가 | 허용/거부 결정 | 기존 결정 로그(콘솔) [`opa.yaml:10-11`] | 수집하고 내용을 확인 |
| Lakekeeper | 카탈로그 인가 결정 | stdout 감사 이벤트, 기본 켜짐(2.1) | 수집함(ADR-0016). 호출한 서비스를 기록하며 Trino 사용자는 아님 |
| SeaweedFS, OpenFGA, OpenLDAP, Superset, Airflow | 인벤토리의 관리 신원 | 이번 조사에서 조사하지 않음 | 소유자 후속 |

### 4.3 데이터베이스 활동 정책 (보호 대상 데이터 경로)

**제안 정의**: 보호 대상 데이터 경로는 레지스트리 분류가 `pii`인 모든 테이블([`policies/data-standards.yaml:28`](../policies/data-standards.yaml#L28), [`:39`](../policies/data-standards.yaml#L39))과 모든 데이터베이스의 롤 관리 및 DDL 작업입니다.
정책: 관리 및 롤/DDL 활동은 항상 기록; 보호 테이블에 대한 읽기/쓰기 접근은 객체 감사로 기록; 문장 텍스트는 기록하고 바인드 파라미터는 기록하지 않음 [S3]; 슈퍼유저와 `beluga_admin` 세션은 항상 기록.
비보호 테이블에 대한 READ/WRITE 감사 범위는 볼륨 때문에 소유자 결정(**D3**)입니다.

### 4.4 일상 로그와 감사 증거의 분리

감사 레코드는 소스에서 태그(pgaudit `logger`, Kubernetes 감사 파일/웹훅, Keycloak 이벤트 유형)를 붙이고 일반 운영자가 수정할 수 없는 목적지로 보냅니다. 저장 및 불변성 설계는 [`audit-retention.md`](audit-retention.md)에 있습니다. 일상 애플리케이션 로그는 컨테이너 stdout에 남깁니다.

### 4.5 보존과 검토

최소 보존과 검토 주기는 소유자 값(**D1**; 공식 수치 없음)입니다. 검토란 지정된 검토자가 주기적 보고서(4.6)에 서명하는 것이며, 서명 자체도 증거로 보존합니다.

### 4.6 주기적 권한 접근 증거 보고서

읽기 전용 생성기 입력: 인벤토리(시스템, 주체, 출처), 시스템별 감사 상태(2.2와 같은 라이브 읽기로 얻은 활성/비활성), 감사 저장소의 기간별 행위자/시스템별 권한 이벤트 수.
출력: 기간, UTC 타임스탬프, 시스템별 상태, 이벤트 수, 감사 소스가 없는 인벤토리 행 목록("감사되지 않는 경로")을 담은 결정적 보고서. 이 목록은 5.2의 부정 테스트이기도 합니다.

## 5. 검증 및 테스트 아이디어

1. 정적: 인벤토리 표와 새 기계 판독 가능한 감사 소스 맵을 파싱해 인벤토리 행에 감사 소스 항목이 없거나 항목이 렌더에 없는 설정을 가리키면 실패하는 게이트.
2. 부정(보안 프로파일): 렌더에서 pgaudit 파라미터나 k3s 감사 플래그를 제거하고 게이트가 실패함을 단언.
3. 라이브(폐기 가능 클러스터): 각 시스템에서 권한 작업을 수행하고 4.1의 모든 필드를 가진 구조화된 레코드가 감사 저장소에 나타남을 단언.
4. 라이브: pgaudit이 로드되었는지(`SHOW shared_preload_libraries`)와 보호 테이블에 대한 `SELECT`가 바인드 값 없는 `READ` 레코드를 생성하는지 단언.
5. 보고서: 픽스처 이벤트 집합에 대한 보고서 생성기의 골든 파일 테스트.

## 6. 남은 소유자 결정

| ID | 결정 | 권고 |
|---|---|---|
| D1 | 최소 보존 및 검토 주기 | 감사 보존 D1과 함께 결정; 공식 수치 없음 |
| D2 | Kubernetes 감사 정책 수준과 로테이션 파라미터 | `Metadata`로 시작, Secret/ConfigMap은 `Metadata` [S1]; 로테이션 값은 소유자 선택 |
| D3 | `pii` 테이블 외 READ/WRITE 감사 범위 | `pii` 테이블과 모든 DDL/ROLE; 볼륨 측정 후 확대 |
| D4 | 로그 파이프라인/저장소(인증서, 시간, 감사 보존 이슈와 공유) | **2026-12-27 결정:** stdout에 기록하는 소스는 VictoriaLogs와 Fluent Bit(ADR-0016). 다른 소스는 여전히 기록을 만들지 않음 |
| D5 | 슈퍼유저 접근을 비상용(break-glass)으로만 할지 | 프로덕션은 예; 각 사용을 기록 |
| D6 | 여기서 조사하지 않은 시스템(ArgoCD, Kafka, SeaweedFS, OpenFGA, LDAP, Superset, Airflow) | 각 공식 페이지를 읽은 후 시스템별 행 추가 |

## 7. 후속 구현 작업 (순서대로)

1. 폐기 가능 클러스터에서 `log_connections`/`log_disconnections`와 pgaudit `ROLE`,`DDL` 활성화; 수락: CNPG JSON `pgaudit` 로거로 레코드가 보이고 바인드 값이 없음.
2. 폐기 가능 클러스터에 k3s 감사 정책과 로그 파일 추가; 수락: `kubectl get secret`이 페이로드 없는 `Metadata` 이벤트를 생성.
3. 기계 판독 가능한 감사 소스 맵과 정적 게이트(5.1) 및 부정 픽스처(5.2) 작성.
4. Keycloak 관리/로그인 이벤트 설정; 수락: 관리 작업이 레코드를 생성. realm `beluga` 설정은 #49 C2로 완료되고 #44(G28, 테스트 51)로 고정됨; 작업별 레코드 생성 수락은 아직 테스트하지 않음.
5. 요청 ID와 관리 API 로깅이 있는 APISIX 로그 형식; 수락: 요청 ID가 끝에서 끝까지 나타남.
6. 골든 파일 테스트를 포함한 보고서 생성기(4.6).
7. 조사하지 않은 시스템을 조사하고 추가(D6).

## 출처

모두 2026-10-07 접근. S7-S10은 2026-12-24 접근.

| ID | 출처 |
|---|---|
| S1 | Kubernetes, Auditing: https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/ |
| S2 | K3s, Hardening guide (audit logging): https://docs.k3s.io/security/hardening-guide |
| S3 | pgAudit README: https://github.com/pgaudit/pgaudit |
| S4 | CloudNativePG v1.30.0, Logging: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.0/docs/src/logging.md |
| S5 | PostgreSQL 17, Error Reporting and Logging: https://www.postgresql.org/docs/17/runtime-config-logging.html |
| S6 | Keycloak, Server Administration Guide (auditing and events): https://www.keycloak.org/docs/latest/server_admin/#auditing-and-events |
| S7 | Lakekeeper v0.15.1, configuration and logging: https://github.com/lakekeeper/lakekeeper/blob/v0.15.1/docs/docs/logging.md |
| S8 | Keycloak 26.8.2, `JpaEventStoreProvider` (event expiry): https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/events/jpa/JpaEventStoreProvider.java |
| S9 | Keycloak 26.8.2, `AuthenticationProcessor.attachSession`: https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/authentication/AuthenticationProcessor.java |
| S10 | Keycloak 26.8.2, `TokenManager` (`setSessionId`): https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/TokenManager.java |

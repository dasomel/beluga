# iam 네임스페이스 네트워크 정책

[English](iam-network-policy.md) | 한국어

결정: D-NP-IAM-1 (`iam` 네임스페이스 전체 default-deny에 SSO, LDAP 디렉터리, OPA, OpenFGA, 그 데이터베이스와
메트릭 수집만 명시 허용), #125 T-011/T-015. 원천:
[`iam-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/iam-network-policy.yaml).

상태: 정적·렌더 검증 완료(`tests/test_iam_netpol.py`, `make validate`). 허용 목록은 변경 전에 라이브 Hubble 흐름,
OpenLDAP 연결 로그, Keycloak 로그와 대조했다(아래). **deny 상태의 라이브 클러스터에는 아직 적용·검증되지 않았다**:
동기화 뒤 아래 순서로 재시작하고 `tests/45-iam-netpol.sh`를 실행한다.

이 네임스페이스가 중요한 이유: 플랫폼의 모든 SSO 로그인이 이 Keycloak(게이트웨이 라우트 `sso.<baseDomain>`과
클러스터 내부 토큰 엔드포인트)을 거치고, Trino 인가는 OPA, Lakekeeper 인가는 OpenFGA를 거친다. 허용이 빠지면
타임아웃과 플랫폼 전체 로그인 실패로 나타난다. 복구에는 SSO가 필요 없다: 아래 break-glass는 `kubectl`만 쓴다.

## 소유권

`beluga-platform`이 `iam`의 모든 워크로드(`keycloak.yaml`, `openldap.yaml`, `opa.yaml`, `openfga.yaml`과
`keycloak-*`/`openldap-init` Sync 훅)를 렌더하므로 네임스페이스 정책도 같은 차트에 둔다. 변경 전 네임스페이스의
유일한 정책은 `openfga.yaml`의 `openfga-ingress`였고, break-glass 라벨과 sync-wave -3 외에는 그대로
`iam-network-policy.yaml`로 옮겼다. 변경 전 라이브 확인: `iam`에 다른 NetworkPolicy나 CiliumNetworkPolicy가 없다
(추적되지 않는 것도, 업스트림 것도 없음). 모든 정책은 `beluga.internal/policy-set=iam-default-deny` 라벨을 단다.
`iam`은 커버리지 상한(`scripts/ci/networkpolicy-baseline.yaml`, `ACCEPTED_BASELINE_NAMESPACES`)에서 빠졌고 다시
들어갈 수 없다.

## 워크로드와 기동 경로

`hostNetwork` 없음, Kubernetes API를 쓰는 파드 없음(모든 파드와 훅이 `default` ServiceAccount로 돌고 `kubectl`이나
클라이언트 라이브러리를 쓰지 않음). 따라서 API 허용도 CiliumNetworkPolicy도 없다.

| 파드 (라벨 `app=`) | 기동 | 정상 상태 |
|---|---|---|
| `keycloak` (Deployment, 1 replica, RollingUpdate) | `postgres-main-rw` 5432 (init `wait-for-database`, 스키마 확인, realm import, JDBC_PING 탐색 테이블); 롤링 업데이트 중 새 파드가 JGroups 7800(TCP, mTLS)과 57800(FD_SOCK2)으로 기존 파드에 JOIN | 8080 서비스; 페더레이션 로그인·동기화마다 `openldap` 636 LDAPS; 데이터베이스 5432; 관리 포트 9000(헬스만, kubelet 프로브) |
| `openldap` (Deployment, Recreate) | 없음 (localhost exec 프로브) | 389, 636 서비스 |
| `opa` | 없음 (번들·결정 로그·상태 업로드 없음) | 8181 서비스 (Trino 인가 API와 `/metrics`) |
| `openfga` | init `wait-for-database`(`pg_isready`)와 `migrate`가 `postgres-main-rw` 5432로 | 8081(gRPC, Lakekeeper)과 8080(HTTP, kubelet 프로브 전용) 서비스; 데이터베이스 5432 |
| Sync 훅 `keycloak-ldap-federation`(wave 3), `keycloak-group-mapper`, `keycloak-role-migration`(4), `keycloak-clients`, `keycloak-users`(5) | `keycloak` 8080 (관리 REST); `keycloak-ldap-federation`은 `openldap` 389도 확인 | - |
| Sync 훅 `openldap-init`(wave 2) | `openldap` 389로 디렉터리 시드 | - |

정책이 훅 파드를 선택할 수 있도록 훅 파드에 `app: <잡 이름>`을 붙였다(`keycloak-group-mapper`는 이미 있었음).

## 라이브 인벤토리 (2026-12-04, 변경 전)

객체: Deployment `keycloak`, `openldap`, `opa`, `openfga`(각 1 replica), 위 훅 Job 6개(Complete), NetworkPolicy 1개
(`openfga-ingress`), CiliumNetworkPolicy 없음.

출처: Cilium 에이전트 4개 모두의 `hubble observe --namespace iam`(약 01:40 UTC부터의 링 버퍼와 01:43-02:13 UTC
follow 캡처), OpenLDAP 연결 로그(23:38-01:45 UTC, `ACCEPT from IP=`), Keycloak 로그(2026-12-03 06:19 롤링 업데이트).
아래 한 건 외에는 iam 파드가 관련된 드롭이 없다.

| 출발지 | 목적지 | 포트 | 근거 | 허용 정책 |
|---|---|---|---|---|
| `analytics/trino` | keycloak | 8080 | Hubble | `keycloak-ingress` |
| `streaming/flink-cluster` | keycloak | 8080 | Hubble | `keycloak-ingress` |
| `platform-system/apisix` (라우트 `sso.<baseDomain>`) | keycloak | 8080 | Hubble | `keycloak-ingress` |
| keycloak | `database/postgres-main` | 5432 | Hubble | `keycloak-egress` |
| keycloak | openldap | 636 | Hubble, OpenLDAP 로그 | `keycloak-egress`, `openldap-ingress` |
| keycloak | `kube-system/kube-dns` | 53 | Hubble | `allow-cluster-dns` |
| keycloak (새 파드) | keycloak (기존 파드) | 7800, 57800 | Keycloak 로그 (롤링 업데이트) | `keycloak-ingress`, `keycloak-egress` |
| openfga | `database/postgres-main` | 5432 | Hubble | `openfga-egress` |
| `lakehouse/lakekeeper` | openfga | 8081 | Hubble | `openfga-ingress` |
| `platform-system/victoria-metrics` | opa | 8181 | Hubble | `opa-ingress` |
| `analytics/trino` (coordinator) | openldap | 389 | OpenLDAP 로그 | `openldap-ingress` |
| `openldap-init`, `keycloak-ldap-federation` | openldap | 389 | OpenLDAP 로그 | `openldap-hooks-egress`, `openldap-ingress` |
| 노드 (kubelet 프로브) | keycloak 9000, opa 8181, openfga 8080 | | Hubble (`reserved:host`) | 정책 대상 아님 |
| `argocd/argocd-server` | keycloak | 8080 | Hubble DROPPED (`argocd` egress deny) | 실제 흐름 아님: 다른 세션의 `tests/44` 차단 경로 프로브 |

설정에서만 확인(캡처 창에 없음): `platform-system/manager-domain-api` -> keycloak 8080(토큰 엔드포인트),
`analytics/airflow-trino-task`(DAG 태스크 파드), `lakehouse/lakekeeper-bootstrap`, `streaming/flink-sql-submit` ->
keycloak 8080, `lakehouse/lakekeeper-migrate`, `lakekeeper-bootstrap` -> openfga 8081, `analytics/trino` -> opa
8181(쿼리 중에만)과 openldap 636(비밀번호 인증기), `database/postgres-main` -> openldap 389(`beluga-*` 롤의
`pg_hba` ldap), Keycloak 훅 -> keycloak 8080. 보이지 않았고 허용하지 않음: iam 파드에서 API 서버나 인터넷으로.

공개 issuer를 쓰는 모든 클라이언트(ArgoCD, Airflow, Superset, Grafana, OpenMetadata, manager SPA, 게이트웨이
`openid-connect` 플러그인, Kafka JWKS)는 APISIX를 거쳐 Keycloak에 닿으므로 APISIX 규칙 하나로 덮인다. 다른
네임스페이스의 iam행 egress 허용(`trino-egress`, `airflow-trino-task-egress`, `postgres-main-egress`,
`lakekeeper-egress`, `lakekeeper-bootstrap-egress`, `lakekeeper-migrate-egress`, `victoria-metrics-egress`,
`flink-cluster-egress`, `flink-sql-submit-egress`)마다 같은 포트의 ingress 규칙이 여기 있다. 렌더 테스트가 이를
강제한다.

## 허용 내용

| 정책 | 선택 대상 | 허용 |
|---|---|---|
| `allow-cluster-dns` | 모든 파드 | `kube-system` `k8s-app=kube-dns` UDP/TCP 53 egress |
| `keycloak-ingress` | `app=keycloak` | 8080: `platform-system` `app in (apisix, manager-domain-api)`, `analytics` `app in (trino, airflow-trino-task)`, `lakehouse` `app in (lakekeeper, lakekeeper-bootstrap)`, `streaming` `app in (flink-cluster, flink-sql-submit)`, Keycloak 훅 5개; 7800, 57800: `app=keycloak` |
| `keycloak-egress` | `app=keycloak` | `database` `cnpg.io/cluster=postgres-main` 5432; `app=openldap` 636; `app=keycloak` 7800, 57800 |
| `openldap-ingress` | `app=openldap` | 636: `app=keycloak`; 389: `openldap-init`, `keycloak-ldap-federation`; 389, 636: `analytics` `app=trino`; 389: `database` `cnpg.io/cluster=postgres-main` |
| `opa-ingress` | `app=opa` | 8181: `analytics` `app=trino`, `platform-system` `app=victoria-metrics` |
| `openfga-ingress` | `app=openfga` | 8081: `lakehouse` `app in (lakekeeper, lakekeeper-migrate, lakekeeper-bootstrap)` (변경 없음) |
| `openfga-egress` | `app=openfga` | `database` `cnpg.io/cluster=postgres-main` 5432 |
| `keycloak-hooks-egress` | Keycloak 훅 5개 | `app=keycloak` 8080 |
| `openldap-hooks-egress` | `openldap-init`, `keycloak-ldap-federation` | `app=openldap` 389 |
| `default-deny-all` | 모든 파드 | 없음 (Ingress + Egress) |

의도적으로 허용하지 않음: 어떤 파드에서든 Keycloak 9000(관리)이나 목록에 없는 iam 포트로; Keycloak에서 OpenLDAP
389로(페더레이션은 LDAPS만); iam에서 API 서버나 인터넷으로의 egress. OPA의 익명 기동 시 버전 확인은 인터넷으로
나가지 못한다: OPA가 `--skip-version-check` 없이 돌아 이 확인이 타임아웃된다(치명적이지 않음; OPA 기동이 없던
캡처 창에서는 이 호출이 보이지 않았다). kubelet 프로브는 노드에서 오므로 영향이 없다.

지금 쓰는 클라이언트가 없어 허용하지 않음: streaming Kafka 브로커 -> OPA. `strimzi.opaAuthorizer`(beluga-data,
기본 `false`)를 켜면 브로커가 모든 인가 결정마다 OPA를 호출한다. 켤 때는 같은 변경에서 브로커
(`strimzi.io/name=beluga-kafka-kafka`) -> iam `app=opa` 8181을 streaming `kafka-egress`와 이 차트의 `opa-ingress`
양쪽에 넣어야 한다. 둘 중 하나라도 없으면 Kafka 인가가 모두 타임아웃된다.

순서: 허용은 sync-wave -3, `default-deny-all`은 -2. Deployment는 기본 wave, 훅은 wave 2-5라 모든 것이 전체 정책
집합 아래에서 기동한다.

잔여 위험: deny 이전에 기동한 파드는 이미 맺은 연결을 유지하므로(Cilium conntrack) 각 Deployment가 deny 아래에서
재시작해야 deny가 증명된다. JGroups 규칙은 Keycloak 롤링 업데이트 중에만 쓰인다(아래 4단계가 증명). 설정에서만
확인한 흐름(위)은 다음 동기화가 훅을, 다음 Lakekeeper/Flink 롤아웃이 그 Job을 다시 돌리기 전까지 실제 Job 실행이
아니라 `tests/45` 대역 파드로만 증명된다.

## 롤아웃과 재시작 순서

`beluga-platform`이 정책을 동기화한 뒤, 하나씩 롤아웃을 기다리며 재시작한다:

1. `kubectl -n iam rollout restart deployment/openldap` (Recreate: 디렉터리가 잠깐 중단된다. 그 몇 초간 Keycloak의
   LDAP 로그인과 Trino의 LDAP 조회가 실패한다).
2. `kubectl -n iam rollout restart deployment/opa` (새 파드에서 Trino 인가).
3. `kubectl -n iam rollout restart deployment/openfga` (init 컨테이너가 deny 아래에서 데이터베이스에 닿는다).
4. `kubectl -n iam rollout restart deployment/keycloak` 마지막 (롤링: 새 파드가 deny 아래에서 데이터베이스에 닿고
   JGroups 7800/57800으로 기존 파드에 JOIN한다. Ready가 되지 않으면 아래 진단을 본다).

각 단계 뒤 `kubectl -n iam rollout status deployment/<이름> --timeout=300s`로 기다린다. 훅은 `beluga-platform`의
다음 동기화에서 다시 돈다(Sync 훅). `tests/45`는 deny 이후 생성된 실행을 요구한다.

## 드롭된 흐름 진단

증상은 거부가 아니라 타임아웃이다:

- SSO: `https://sso.<baseDomain>` 로그인 페이지가 멈추거나 게이트웨이가 504를 반환; OIDC 클라이언트(ArgoCD, Airflow,
  Superset, Grafana)의 콜백 실패; Trino의 OAuth2/Iceberg REST 토큰 획득 타임아웃.
- LDAP: admin 로그인은 되는데 페더레이션 사용자 로그인이 실패; Trino 그룹 조회나 비밀번호 인증 타임아웃;
  PostgreSQL `beluga-*` 로그인(pg_hba ldap)이 멈춤.
- Keycloak 기동: 새 파드가 `Init`(`wait-for-database`)에 머묾, Ready가 되지 않음 또는 JGroups `JOIN` 재시도 로그(7800/57800).
- OpenFGA: 파드가 `Init`(`wait-for-database`)에 머묾; Lakekeeper 인가 호출 실패.
- 메트릭: VictoriaMetrics `opa` 타깃이 down.

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n iam get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. 파드가 도는 노드에서 드롭을 관찰한다:

   ```bash
   NODE="$(kubectl -n iam get pod -l app=keycloak -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace iam --verdict DROPPED -f
   ```

3. 빠진 허용을 (근거와 함께) 템플릿과 렌더 테스트에 추가해 커밋·푸시하고 ArgoCD 동기화로 반영한다(fix forward).
   정책의 `kubectl apply`/`delete`는 selfHeal이 되돌린다.

## SSO 없이 복구 (break-glass)

로그인이 깨졌고 fix forward를 기다릴 수 없을 때 쓴다. `kubectl`과 격리된 kubeconfig만 필요하다. ArgoCD UI와 CLI는
SSO나 ArgoCD admin 비밀번호가 필요하므로 쓰지 않는다.

```bash
# 1. Application CR의 자동 동기화를 부모부터 멈춘다(그렇지 않으면 beluga-root의 selfHeal이 자식의 syncPolicy를
#    되살린다). 실행 중인 컨트롤러는 즉시 따른다.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 2. iam 정책 집합을 라벨로 삭제한다.
kubectl -n iam delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=iam-default-deny
# 3. iam에 아무것도 남지 않았는지 확인한다.
kubectl -n iam get networkpolicy,ciliumnetworkpolicy
```

`iam`의 모든 정책이 라벨을 달고 있으므로(변경 전 라이브 확인: 추적되지 않는 정책이나 업스트림 정책 없음) 라벨
삭제로 전부 지워진다. 지금은 `--all`도 결과가 같지만 나중에 라벨 없이 추가된 것까지 지우므로 라벨을 쓴다.
`default-deny-all`만 지우면 충분하지 않다: 남은 정책이 파드를 선택하는 한 그 방향으로 격리가 유지되므로
(`allow-cluster-dns`는 모든 파드의 egress를 선택) 집합 전체가 사라져야 네임스페이스가 다시 열린다. 이 삭제는 기존
`openfga-ingress` 제한도 다음 동기화 전까지 없앤다는 점에 유의한다. 재시작은 필요 없다. 1단계를 실행할 수 없으면
`kubectl -n argocd scale statefulset argocd-application-controller --replicas=0`으로 모든 조정(selfHeal 포함)을
멈추고, 수정 뒤 1로 되돌린다.

그다음 fix forward하거나(또는 커밋을 revert하고 같은 revert에서 `iam`을 `networkpolicy-baseline.yaml`과
`ACCEPTED_BASELINE_NAMESPACES`에 되돌린다) 푸시한 뒤, 자식부터 자동 동기화를 다시 켠다:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root`가 커밋된 `beluga-platform` Application을 어차피 다시 적용하므로 루트가 동기화되면 syncPolicy는 git
상태로 돌아간다.) 정책은 파드만 선택한다: k3s, sshd, API 서버는 계속 닿으므로 클러스터는 언제나 `kubectl`로 복구할
수 있다.

## 검증

순서: 정적 먼저, 그다음 동기화와 재시작 뒤 라이브, 마지막으로 종단 간.

- 정적: `python3 tests/test_iam_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py`(OPA 8181은 Trino와 VictoriaMetrics에서만),
  `python3 scripts/ci/check-k8s-security-baseline.py`, `make validate`.
- 라이브, `beluga-platform` 동기화 뒤:
  1. 위 순서로 재시작하고, 훅 Job이 deny보다 오래되었으면 `beluga-platform`을 한 번 더 동기화한다.
  2. `bash tests/45-iam-netpol.sh`(Vagrant에서는 `BELUGA_GATEWAY_IP` 설정): 라벨 단 정책 10개와 그 외 없음, 모든
     파드와 훅이 deny 이후 기동, Keycloak의 데이터베이스와 `/health/ready`, OpenFGA init 컨테이너,
     `https://sso.<baseDomain>` 경유 discovery/JWKS와 LDAP 페더레이션 비밀번호 그랜트(틀린 비밀번호는 거부), 모든
     정당한 클라이언트(직접 또는 라벨 단 대역 파드), 목록 외 호출자와 egress 드롭, VictoriaMetrics `opa` 수집 up.
     deny 이후 기동 로그 검사는 `tests/46`과 같이 `scripts/common/log-scan.sh`를 쓴다(#125): 네트워크 실패는 Ready
     전후와 무관하게 모두 실패하고, 예외는 헬퍼의 검토된 콜드 스타트 허용 목록(VictoriaMetrics 수집 타임아웃뿐이라
     iam에서는 낮춰지는 것이 없음)이며, `kubectl logs` 실패도 이제 실행을 실패시킨다.
  3. 종단 간: `tests/20`, `tests/22`(게이트웨이 SSO와 페더레이션 로그인), `tests/07`(Trino OAuth2와 OPA),
     `tests/30`(manager와 Lakekeeper, OpenFGA 인가), `tests/31-alerting-pipeline.sh`. 그다음 게이트웨이를 통한
     ArgoCD, Airflow, Superset, Grafana 브라우저 로그인.

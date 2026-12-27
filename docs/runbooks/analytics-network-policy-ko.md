# Analytics 네임스페이스 네트워크 정책

[English](analytics-network-policy.md) | 한국어

결정: D-NP-ANA-1(`analytics` 네임스페이스 전체 default-deny와 명시 허용), D-NP-ANA-2(Superset 기동 시 패키지
설치는 Cilium `toFQDNs` 허용으로 패키지 인덱스에 계속 닿는다), #125 T-011/T-015. 원천:
[`08b-analytics-network-policy.yaml`](../../gitops/charts/beluga-data/templates/08b-analytics-network-policy.yaml).

상태: 정적·렌더 검증(`tests/test_analytics_netpol.py`, `make validate`). **라이브 클러스터에는 아직 적용·검증되지
않았다**: 동기화 후 `tests/40-analytics-netpol.sh`를 실행한다.

## 왜 다음이 analytics인가

`orchestration` 이후 베이스라인에 남은 다섯 네임스페이스 중 `analytics`에만 오퍼레이터가 관리하는 파드가 없다. 모든
파드가 차트의 Deployment/Job이거나 이 레포에 스펙이 있는 Airflow DAG 태스크 파드라 모든 흐름을 소스에서 나열할 수 있다.
`database`(CloudNativePG 인스턴스 매니저·오퍼레이터·Barman 플러그인 트래픽, 많은 교차 네임스페이스 클라이언트)와
`streaming`(Strimzi, Flink 오퍼레이터)은 오퍼레이터가 움직이고, `iam`과 `platform-system`은 인증과 게이트웨이라 흐름 하나만
빠져도 모든 사용자가 끊긴다. `analytics`에서 흐름이 빠지면 쿼리와 대시보드가 깨지지만 인증·수집·저장은 계속 돈다.

## 허용 목록

| 파드(라벨) | 흐름 | 규칙 | 이유 |
|---|---|---|---|
| 모두 | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | 이름 해석 |
| Trino(`app=trino`) | `platform-system` `app=apisix` -> 8443 | `trino-ingress` | `trino.<baseDomain>` 라우트, 업스트림 https 8443 |
| Trino | `platform-system` `app=manager-domain-api` -> 8443 | `trino-ingress` | Manager 쿼리 이력(`BELUGA_TRINO_BASE_URL`, D-MQH-2)과 dbt 검사 결과(`BELUGA_DBT_QUALITY_BASE_URL`, D-DQC-2) |
| Trino | `app=superset`, `app=airflow-trino-task` -> 8443 | `trino-ingress` | "Beluga Trino" DB 연결; dbt·maintenance DAG 태스크 파드 |
| Trino | `app=trino` <-> `trino.port`(8080) | `trino-ingress`, `trino-egress` | discovery와 코디네이터/워커 통신(워커는 `trino.workerEnabled`일 때만) |
| Trino | -> `lakehouse` `app=lakekeeper` 8181 | `trino-egress` | Iceberg REST 카탈로그 |
| Trino | -> `storage` `app=seaweedfs` S3 포트 | `trino-egress` | 테이블 데이터 |
| Trino | -> `iam` `app=opa` 8181 | `trino-egress` | 접근 제어, 행 필터, 컬럼 마스킹 |
| Trino | -> `iam` `app=openldap` 389, 636 | `trino-egress` | 그룹 프로바이더(389), 서비스 계정 PASSWORD 인증(636) |
| Trino | -> `iam` `app=keycloak` 8080 | `trino-egress`(`lakekeeper.openfga.enabled`일 때만) | Lakekeeper용 client-credentials 토큰 |
| Trino | -> `platform-system` `app=apisix` 443 | `trino-egress` | OIDC issuer `https://sso.<baseDomain>`: discovery, JWKS(로컬 JWT 검증, D-TAUD-1), 브라우저 로그인 토큰 교환 |
| Superset(`app=superset`) | `platform-system` `app=apisix`, `app=superset-dashboard-import` -> 8088 | `superset-ingress` | `superset.<baseDomain>` 라우트; 대시보드 import Job |
| Superset | -> `database` `postgres-main` 5432 | `superset-egress` | 메타데이터 DB `superset` |
| Superset | -> `app=trino` 8443 | `superset-egress` | SQL Lab, 차트, 데이터셋 리플렉션 |
| Superset | -> `platform-system` `app=apisix` 443 | `superset-egress` | `sso.<baseDomain>` 경유 Keycloak OAuth |
| Superset | -> `pypi.org`, `files.pythonhosted.org` 443 | `CiliumNetworkPolicy` `superset-package-index-egress`(`toFQDNs` + DNS 규칙) | `install-authlib` init 컨테이너가 기동마다 해시 고정 잠금 파일을 설치 |
| import Job(`app=superset-dashboard-import`) | -> `app=superset` 8088 | `superset-dashboard-import-egress` | REST 프로비저닝 |
| DAG 태스크 파드(`app=airflow-trino-task`) | -> `iam` `app=keycloak` 8080, `app=trino` 8443 | `airflow-trino-task-egress` | client-credentials 토큰, 이후 dbt 또는 maintenance 프로시저 |

CiliumNetworkPolicy는 `superset.ciliumFqdnEgress`(기본 `true`, `airflow.ciliumEntityEgress`와 같은 종류의 스위치)로
켜고 끈다. Cilium이 없는 클러스터에서만 `false`로 둔다: 그러면 차트가 여기서 Cilium CRD를 렌더하지 않지만, Superset의
`install-authlib` init 컨테이너가 deny 아래에서 패키지 인덱스에 닿을 경로가 없어 파드가 `Init`에 머문다. 따라서 그런
클러스터에서 analytics default-deny는 사실상 지원되지 않는다(먼저 잠금 파일을 이미지에 넣고 `--no-index`로 설치해야
한다). `tests/40-analytics-netpol.sh`는 CiliumNetworkPolicy를 요구하므로 스위치가 `false`인 동안 실패한다.

의도적으로 막는 것: Superset DB 외의 PostgreSQL, Kubernetes API, OpenFGA, 인터넷(Superset의 인덱스 호스트 2개 제외),
Trino 외부에서 Trino 평문 HTTP 포트로의 호출. Airflow 파드 자체는 게이트웨이(`trino.<baseDomain>`, `tests/33`
하네스, D-PIPE-9)로만 Trino에 닿고, 직접 경로는 orchestration 자체 default-deny가 막는다(D-NP-ORCH-1). DAG 파일은
subPath로 스케줄러에 들어가므로 파드 템플릿이 그 해시를 단다(`checksum/dags`, D-NP-ANA-3); 이 변경은 Airflow를 한 번 재시작한다. `analytics`를 수집하는 VictoriaMetrics 잡은 없고, Manager는 Deployment를
Kubernetes API로 읽는다. kubelet 프로브는 노드에서 오므로 영향이 없다.

DAG 태스크 파드의 라벨은 `files/dags/dbt_shop_medallion.py`와 `files/dags/iceberg_maintenance.py`의
`labels={"app": "airflow-trino-task"}`에서 온다. `analytics`를 대상으로 하는 새 KubernetesPodOperator DAG는 같은 라벨
(또는 자체 허용)을 달아야 한다. 아니면 그 파드는 네트워크가 전혀 없다.

순서: 허용은 ArgoCD sync-wave -3, `default-deny-all`은 -2, Trino·Superset은 0, import 훅은 1.

잔여 위험: 게이트웨이 허용(`app=apisix` 443)은 호스트명으로 좁힐 수 없어 Trino와 Superset이 게이트웨이의 모든 라우트에
닿는다(각 라우트는 자체 인증 뒤, Lakekeeper·Airflow와 같다). FQDN 허용은 Superset 파드 전체를 고르므로 메인 컨테이너도
인덱스 호스트 2개에 닿을 수 있다.

## 끊긴 흐름 진단

증상: 거부가 아니라 타임아웃. Trino: 쿼리가 카탈로그/S3/OPA 접근에서 멈추거나 실패, 서비스 계정 LDAP 인증 실패, 재시작
뒤 bearer 토큰 거부(JWKS). Superset: 파드가 `Init`에 머묾(패키지 설치), SSO 로그인이 토큰 교환에서 실패, 차트 타임아웃.
DAG 태스크: 토큰 요청이나 dbt 연결 타임아웃.

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n analytics get networkpolicy,ciliumnetworkpolicy`.
2. 해당 파드가 도는 노드의 Cilium 에이전트에서 드롭을 본다(Hubble 미설치, T-018):

   ```bash
   NODE="$(kubectl -n analytics get pod -l app=trino,role=coordinator -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint list | grep analytics
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg monitor --type drop --related-to <endpoint-id>
   ```

   `Policy denied` 줄이 목적지 identity와 포트를 알려 준다.
3. Superset이 `Init`에 머물면: `kubectl -n analytics logs deploy/superset -c install-authlib`. 인덱스로의 타임아웃은
   FQDN 허용이 적용되지 않았다는 뜻이다. 에이전트에서 `cilium-dbg fqdn cache list | grep -E 'pypi|pythonhosted'`로
   DNS 프록시가 조회를 보는지 확인한다. 캐시가 비어 있고 `world`로 `Policy denied`가 나오면 DNS 규칙이 빠졌거나
   에이전트의 L7 프록시가 꺼진 것이다.
4. 빠진 허용을 근거와 함께 `08b-analytics-network-policy.yaml`과 렌더 테스트에 추가하고 커밋·푸시해 ArgoCD로
   동기화한다. 정책의 `kubectl apply`/`delete`는 selfHeal이 되돌린다.

## 롤백

우선: 빠진 허용을 추가한다(위). 그 외:

1. 이 정책을 추가한 커밋을 revert하고 푸시해 ArgoCD가 `beluga-data`를 동기화하게 한다(`prune: true`가 정책 9개를
   지운다). 같은 revert에서 `analytics`를 `scripts/ci/networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES`에
   되돌린다(커밋 전체를 revert하면 함께 된다). DAG 라벨은 정책이 없으면 무해하다.
2. 동기화 자체가 막혔을 때의 비상 절차: 상위 `beluga-root`의 자동 동기화를 먼저 끄고 `beluga-data`도 끈다
   (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`; `beluga-data`만
   끄면 `beluga-root`의 selfHeal이 git 선언대로 자동 동기화를 되살린다). 그다음
   `kubectl -n analytics delete networkpolicy,ciliumnetworkpolicy --all`(deny만이 아니라 모든 정책: 남은 허용 규칙이 고르는 파드는 그 방향으로 계속 격리되므로 `default-deny-all`만 지우면 빠진 흐름이 돌아오지 않는다. 다시 켜면 ArgoCD가 차트 정책을 다시 만든다) 후 수정을 반영한다. 수정이 git에 들어간 뒤 둘 다 다시 켜고
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, 이어서 `beluga-root`도 같게)
   `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`로 확인한다. (라이브로 검증한 `kubectl patch` 방식과 이후의 필드 매니저 정리는 [GitOps break-glass 런북](gitops-break-glass-ko.md)에 있다.) 자동 동기화를 끄지 않고 지우기만 하면
   selfHeal이 다시 적용한다.

정책은 파드만 고르므로 k3s, sshd, API 서버는 계속 닿고 클러스터는 언제나 `kubectl`로 복구할 수 있다.

## 검증

- 정적: `python3 tests/test_analytics_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py`(알림 네트워크 계약).
- 라이브, 동기화 후: `kubectl -n analytics rollout restart deployment/trino-coordinator deployment/superset`
  (활성화돼 있으면 `trino-worker`도)로 두 워크로드를 deny 아래에서 기동한 뒤 `bash tests/40-analytics-netpol.sh`
  (Trino 코디네이터, `trino-worker` Deployment가 있으면 Trino 워커, Superset, 태스크 파드 대역에서 필수 흐름, 차단 흐름,
  게이트웨이 경로; 실행 중 DAG 파일의 태스크 파드 라벨을 보기 전에 `airflow-webserver` 롤아웃을 기다린다). 데이터 경로와 신원 종단 간:
  `tests/04-trino-query.sh`, `tests/07-trino-authz-live.sh`(게이트웨이 경유 Trino 인가), `tests/22-sso-login-e2e.sh`
  (Superset SSO 로그인), 수동 트리거한 `dbt_shop_medallion`·`iceberg_table_maintenance` 실행을
  `tests/27-dbt-medallion.sh`·`tests/28-iceberg-maintenance.sh`로 확인. `SHOW TABLES` 성공은 S3 경로를 증명하지 않으며,
  27/28이 테이블 데이터를 읽는다.

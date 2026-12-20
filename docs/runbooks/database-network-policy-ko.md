# Database 네임스페이스 네트워크 정책

[English](database-network-policy.md) | 한국어

결정: D-NP-DB-1(`database` 네임스페이스 전체 default-deny와 `postgres-main`·오퍼레이터·백업·모든 PostgreSQL
클라이언트에 대한 명시 허용), #125 T-011/T-015. 원천:
[`02d-database-network-policy.yaml`](../../gitops/charts/beluga-data/templates/02d-database-network-policy.yaml).

상태: 정적·렌더 검증(`tests/test_database_netpol.py`, `make validate`). 허용 목록은 변경 전 라이브 Hubble 흐름과
대조했다(아래). **deny 하의 라이브 클러스터에는 아직 적용·검증되지 않았다**: 동기화 후 `postgres-main`을 재시작하고
`tests/41-database-netpol.sh`를 실행한다.

## 왜 다음이 database인가

`analytics` 이후 베이스라인에 남은 네 네임스페이스 중 `database`는 플랫폼 데이터(모든 메타데이터 저장소와 CDC 소스)를
갖고 있으면서도 흐름 집합이 가장 작고 잘 알려져 있다: CNPG Cluster 하나, egress가 이미 고정된 선택적 생성기
(`shop-gen-egress`) 하나, 훅 Job 두 개. 클라이언트는 이 레포의 DB URL로 이름이 드러나고, 그중 넷은 이미 자기 네임스페이스의
default-deny 아래에서 `postgres-main` 5432 egress 규칙을 갖고 있다. 오퍼레이터 트래픽은 문서화된 CNPG 집합(인스턴스
매니저 8000, 복제 5432, Kubernetes API)이며 `manager-db-ingress`라는 리뷰된 선례가 있다. `streaming`(Strimzi, Flink
오퍼레이터, 브로커 간 통신. Flink 오퍼레이터는 웹훅 없이 돈다, `webhook.create=false`)은 오퍼레이터 흐름이 훨씬 많고, `iam`과 `platform-system`은 인증과 게이트웨이라 흐름 하나만
빠져도 모든 사용자가 끊긴다.

커버리지 게이트(`check-networkpolicy-coverage.py`)는 Ingress+Egress 전체 default-deny가 있어야만 베이스라인에서 빼 주므로
ingress만 먼저 막는 단계로는 래칫이 조여지지 않는다. 여기의 egress는 작고(S3, LDAP, API 서버, DNS) 라이브 테스트가 항목마다
확인한다.

## 라이브 흐름 인벤토리(Hubble, 2026-12-03, 변경 전)

Cilium 에이전트 네 개 모두에서 `hubble observe --namespace database`(에이전트 내장 Hubble), 19:40-19:51 UTC와 19:37부터의
링 버퍼. 드롭 없음. 관측된 새 연결과 유지 중인 흐름:

| 출발 | 목적지 | 포트 | 담당 규칙 |
|---|---|---|---|
| `iam/openfga` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `governance/openmetadata` | `postgres-main-1` | 5432 | `postgres-main-ingress`(`openmetadata.enabled`일 때) |
| `orchestration/airflow-webserver` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `streaming/debezium-connect` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `lakehouse/lakekeeper` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `iam/keycloak` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `database/shop-gen` | `postgres-main-1` | 5432 | `shop-gen-db-ingress` / `shop-gen-egress`(변경 없음) |
| `platform-system/victoria-metrics-0` | `postgres-main-1` | 9187 | `postgres-main-ingress` |
| 노드(`host`, kubelet 프로브) | `postgres-main-1` | 8000 | 정책 대상 아님 |
| `postgres-main-1` | `kube-apiserver` 192.168.77.10 | 6443 | `postgres-main-kube-apiserver-egress` |
| `postgres-main-1` | `kube-system/coredns` | 53 | `allow-cluster-dns` |
| `postgres-main-1` | `storage/seaweedfs-0` | 8333 | `postgres-main-egress` |

같은 시점 `pg_stat_activity`에는 `analytics/superset`의 풀 연결도 있었다(창 안에 패킷 없음). 창에서는 안 보였지만 구성된
흐름: CNPG 오퍼레이터 -> 8000(상태 조회는 reconcile 때 발생; CNPG 네트워킹 문서와 `manager-db-ingress`를 따라 유지),
`postgres-main` -> OpenLDAP 389(`beluga-*` LDAP 로그인 때만; 수동 프로브로 도달 확인), 네 Sync 훅 Job(마지막 동기화 때 실행).

## 허용 목록

| 파드(라벨) | 흐름 | 규칙 | 이유 |
|---|---|---|---|
| 모두 | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | 이름 해석 |
| `postgres-main`(`cnpg.io/cluster=postgres-main`) | `orchestration` `app=airflow`, `analytics` `app=superset`, `lakehouse` `app=lakekeeper`/`app=lakekeeper-migrate`, `iam` `app=keycloak`/`app=openfga`, `streaming` `app=debezium-connect`, `app=shop-seed`, `app=db-roles-setup` -> 5432 | `postgres-main-ingress` | 각자의 DB URL이 `postgres-main-rw.database.svc.cluster.local`을 가리킴 |
| `postgres-main` | `governance` `app=openmetadata`/`app=openmetadata-migration` -> 5432 | `postgres-main-ingress`(`openmetadata.enabled`일 때만) | OpenMetadata 서버와 마이그레이션 훅 |
| `postgres-main` | `cnpg-system`(모든 파드) -> 5432, 8000 | `postgres-main-ingress` | CNPG 오퍼레이터: 인스턴스 매니저 상태/제어, `manager-db-ingress`와 동일 |
| `postgres-main` | `postgres-main` <-> 5432, 8000 | `postgres-main-ingress`, `postgres-main-egress` | `instances` > 1일 때 복제와 인스턴스 간 상태 |
| `postgres-main` | `platform-system` `app=victoria-metrics` -> 9187 | `postgres-main-ingress` | cnpg 스크레이프 잡(알림 네트워크 계약이 고정) |
| `postgres-main` | -> `storage` `app=seaweedfs` S3 포트 | `postgres-main-egress` | `plugin-barman-cloud` 사이드카: WAL 아카이브와 베이스 백업(ObjectStore `postgres-main-backups`) |
| `postgres-main` | -> `iam` `app=openldap` 389 | `postgres-main-egress` | `beluga-admin`/`beluga-engineer`/`beluga-analyst`의 `pg_hba` `ldap` 인증 |
| `postgres-main` | -> Kubernetes API(6443/443) | `CiliumNetworkPolicy` `postgres-main-kube-apiserver-egress`(`toEntities: kube-apiserver`) | 인스턴스 매니저와 사이드카가 Cluster·Secret·ObjectStore·프라이머리 리스를 조회 |
| 훅 Job(`app=shop-seed`, `app=db-roles-setup`) | -> `postgres-main` 5432 | `database-hooks-egress` | `psql -h postgres-main-rw` |
| `shop-gen`(`app=shop-gen`) | -> `postgres-main` 5432, DNS, `pypi.org`/`files.pythonhosted.org` 443 | 기존 `shop-gen-egress` / `shop-gen-db-ingress` | 변경 없음(D-SHOP-6) |

CNPG initdb/join/recovery Job 파드도 `cnpg.io/cluster=postgres-main` 라벨을 달아 새 Cluster 부트스트랩이나 제자리 복구도
같은 규칙을 받는다.

CiliumNetworkPolicy는 `cnpg.ciliumEntityEgress`(기본 `true`, `airflow.ciliumEntityEgress`와 같은 종류의 스위치)로 켜고 끈다.
Cilium이 없는 클러스터에서만 `false`로 둔다: 그러면 deny 아래에서 인스턴스 매니저의 API 경로가 없어 database default-deny는
사실상 지원되지 않는다(대신 템플릿을 되돌린다). `tests/41-database-netpol.sh`는 CiliumNetworkPolicy를 요구한다.

의도적으로 막는 것: 그 밖의 파드 -> 5432/8000/9187; `postgres-main` -> LDAPS 636, Keycloak, Lakekeeper, 게이트웨이, 인터넷;
훅 Job -> 5432 외 전부. 테스트와 운영 스크립트는 `kubectl exec`로 로컬 소켓이나 127.0.0.1에서 `psql`을 실행하므로
(`tests/02`, `06`, `29`, `34`, `scripts/ops/pipeline_e2e.py`) 네트워크 흐름이 아니고, `kubectl port-forward`는 파드 자신의
네트워크 네임스페이스로 들어간다. Manager는 `database`에 닿지 않는다. kubelet 프로브는 노드에서 오므로 영향이 없다. 복구
훈련(`tests/34`)은 자기 네임스페이스에서 SeaweedFS의 백업만 읽는다.

새 PostgreSQL 클라이언트(`postgres-main-rw`를 DB URL로 쓰는 새 앱)는 여기에 피어가 필요하다. 렌더 테스트가 두 차트의
모든 렌더된 파드에서 Service 이름을 찾으므로 추가 전까지 실패한다.

순서: 허용은 ArgoCD sync-wave -3, `default-deny-all` -2, ObjectStore -1, Cluster와 훅 Job 0, `shop-gen` 3.

잔여 위험: `cnpg-system`은 `manager-db`와 같이 네임스페이스 전체(오퍼레이터와 Barman Cloud 플러그인 파드)로 허용한다.
deny 이전에 시작한 파드는 기존 연결을 유지하므로(Cilium conntrack) `postgres-main`이 deny 아래에서 재시작해야 증명된다.

## 드롭된 흐름 진단

증상: 거부가 아니라 타임아웃. 클라이언트: 풀이 연결을 못 연다(Keycloak 로그인 오류, Airflow 스케줄러 오류, Lakekeeper 5xx,
Debezium 태스크 실패). `postgres-main`: `ContinuousArchiving`이 `False`(S3), `beluga-*` 로그인이 LDAP 오류로 실패,
Cluster 상태 갱신 멈춤(API), VictoriaMetrics `cnpg` 타깃 down(9187).

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n database get networkpolicy,ciliumnetworkpolicy`.
2. 파드가 도는 노드에서 드롭을 본다:

   ```bash
   NODE="$(kubectl -n database get pod postgres-main-1 -o jsonpath='{.spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace database --verdict DROPPED -f
   ```

   드롭 줄에 출발 identity, 목적지, 포트가 나온다. 다른 네임스페이스의 클라이언트라면 그 네임스페이스의 egress 정책도
   확인한다(orchestration, analytics, lakehouse, governance는 default-deny).
3. 아카이브: `kubectl -n database exec postgres-main-1 -c postgres -- psql -U postgres -Atc
   "SELECT last_archived_time, failed_count, last_failed_time FROM pg_stat_archiver"`와 사이드카 로그
   `kubectl -n database logs postgres-main-1 -c plugin-barman-cloud`.
4. 빠진 허용을 근거와 함께 `02d-database-network-policy.yaml`과 렌더 테스트에 더하고 커밋·푸시 후 ArgoCD 동기화로 고친다.
   정책을 `kubectl apply`/`delete`하면 selfHeal이 되돌린다.

## 롤백

우선: 빠진 허용을 더한다(위). 아니면:

1. 이 정책을 추가한 커밋을 되돌려 푸시하고 ArgoCD가 `beluga-data`를 동기화하게 한다(`prune: true`가 정책 여섯 개를 지운다).
   같은 revert에서 `database`를 `scripts/ci/networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES`에 되돌린다
   (커밋 전체를 되돌리면 함께 된다).
2. 동기화 자체가 막혔을 때의 비상 조치: 상위 `beluga-root`의 자동 동기화를 먼저 끄고 `beluga-data`도 끈다
   (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`; `beluga-data`만
   끄면 `beluga-root`의 selfHeal이 git 선언대로 자동 동기화를 되살린다). 그다음
   `kubectl -n database delete networkpolicy,ciliumnetworkpolicy --all`(deny만이 아니라 모든 정책: 남은 허용 규칙이 고르는 파드는 그 방향으로 계속 격리되므로 `default-deny-all`만 지우면 빠진 흐름이 돌아오지 않는다. 다시 켜면 ArgoCD가 차트 정책을 다시 만든다) 후 수정을 반영한다. 수정이 git에 들어간 뒤 둘 다 다시 켜고
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, 이어서 `beluga-root`도 같게)
   `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`로 확인한다. (라이브로 검증한 `kubectl patch` 방식과 이후의 필드 매니저 정리는 [GitOps break-glass 런북](gitops-break-glass-ko.md)에 있다.) 자동 동기화를 끄지 않고 지우기만 하면
   selfHeal이 다시 적용한다.

정책은 파드만 선택한다: k3s, sshd, API 서버는 계속 닿으므로 `kubectl`로 언제든 복구할 수 있다. deny를 지우는 데
PostgreSQL 재시작은 필요 없다.

## 검증

- 정적: `python3 tests/test_database_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py`(알림 네트워크 계약).
- 라이브, 동기화 후(훅 Job은 같은 동기화에서 deny 뒤에 돈다):
  1. 인스턴스를 deny 아래에서 시작하도록 재시작한다(단일 인스턴스라 짧은 PostgreSQL 중단; CNPG가 같은 PVC로 파드를 다시
     만든다): `kubectl -n database delete pod postgres-main-1` 후
     `kubectl -n database wait --for=condition=Ready cluster/postgres-main --timeout=600s`.
  2. `kubectl -n database rollout restart deployment/shop-gen`(배포된 경우).
  3. `bash tests/41-database-netpol.sh`: 인스턴스와 shop-gen이 deny보다 새로움, Cluster Ready와 `ContinuousArchiving`,
     재시작 후 WAL 아카이브(최대 `ARCHIVE_WAIT_SECONDS`, 기본 420초 대기), postgres egress 허용/차단, 모든 클라이언트
     Deployment 재연결, Superset 연결, 네 훅 Job이 deny 뒤에 성공, VictoriaMetrics 스크레이프 up, 목록 밖 파드의 ingress 차단.
  4. 종단 간: `tests/02-ingest-cdc.sh`(CDC 슬롯 활성, Debezium), `tests/29-cdc-slot-wal-retention.sh`,
     `tests/22-sso-login-e2e.sh`(Keycloak DB), `tests/16-lakehouse-netpol.sh`, `tests/39-orchestration-netpol.sh`,
     `tests/40-analytics-netpol.sh`, `tests/31-alerting-pipeline.sh`(cnpg 시계열). 수동 베이스 백업은 선택
     (`RESTORE_DRILL=1`인 `tests/34`가 백업을 읽는다).

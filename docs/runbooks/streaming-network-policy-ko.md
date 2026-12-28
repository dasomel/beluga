# streaming 네임스페이스 네트워크 정책

[English](streaming-network-policy.md) | 한국어

결정: D-NP-STR-1(`streaming` 네임스페이스 전체 default-deny와 Kafka, 두 오퍼레이터, Debezium Connect, clickstream
생성기, Flink에 대한 명시적 허용), #125 T-011/T-015. 원천:
[`03b-streaming-network-policy.yaml`](../../gitops/charts/beluga-data/templates/03b-streaming-network-policy.yaml)
(`05-flink-operator.yaml`의 기존 `flink-cluster-ingress` 포함).

상태: 정적·렌더 검증만(`tests/test_streaming_netpol.py`, `make validate`). 허용 목록은 변경 전에 라이브 Hubble
흐름과 대조했다(아래). **deny 아래의 라이브 클러스터 적용·검증은 아직 없다**: 동기화 뒤 장기 실행 파드를 재시작하고
`tests/42-streaming-netpol.sh`를 실행한다.

## 여기서 도는 것

| 파드(레이블) | 소유 | 역할 |
|---|---|---|
| `beluga-kafka-mixed-0..2` (`strimzi.io/name=beluga-kafka-kafka`) | Strimzi(`KafkaNodePool mixed`) | KRaft 컨트롤러 + 브로커 |
| `beluga-kafka-entity-operator` (`strimzi.io/name=beluga-kafka-entity-operator`) | Strimzi | 토픽·유저 오퍼레이터 |
| `strimzi-cluster-operator` (`strimzi.io/kind=cluster-operator`) | `scripts/gitops/01-argocd-bootstrap.sh` | Strimzi 오퍼레이터 |
| `flink-kubernetes-operator` (`app.kubernetes.io/name=flink-kubernetes-operator`) | 부트스트랩(Helm, `webhook.create=false`) | Flink 오퍼레이터, 웹훅 없음 |
| `debezium-connect` (`app=debezium-connect`) | 이 차트 | Kafka Connect 워커, CDC 소스 `shop-cdc` |
| `debezium-register-shop` (`app=debezium-register-shop`) | 이 차트, Sync 훅 wave 1 | 커넥터 등록 |
| `clickstream-gen` (`app=clickstream-gen`) | 이 차트 | 데모 프로듀서(SCRAM over TLS, D-KTLS-2) |
| `flink-cluster` JobManager·TaskManager (`app=flink-cluster`) | Flink 오퍼레이터(`FlinkDeployment`) | 세션 클러스터, SQL 잡 3개 |
| `flink-sql-submit` (`app=flink-sql-submit`) | 이 차트, Sync 훅 wave 1 | SQL 잡 제출 |

두 오퍼레이터는 ArgoCD가 관리하지 않지만 이 네임스페이스에서 돌기 때문에 deny 대상이다. 그 허용 규칙은 deny보다
한 sync wave 먼저 적용된다.

## 라이브 흐름 인벤토리(Hubble, 2026-12-03, 변경 전)

Cilium 에이전트 4대 모두에서 `hubble observe --namespace streaming`(에이전트 내장 Hubble): 링 버퍼 21:10-21:14 UTC와
21:14-21:29 UTC follow 캡처. 드롭 없음. 관측된 신규 연결(파드 이름은 워크로드로 묶음):

| 출발지 | 목적지 | 포트 | 허용 규칙 |
|---|---|---|---|
| `streaming/debezium-connect` | Kafka 브로커 3대 | 9092 | `debezium-connect-egress`, `kafka-ingress` |
| `streaming/debezium-connect` | `database/postgres-main-1` | 5432 | `debezium-connect-egress`(+ `postgres-main-ingress`, D-NP-DB-1) |
| `streaming/clickstream-gen` | Kafka 브로커 | 9095 | `clickstream-gen-egress`, `kafka-ingress` |
| `streaming/flink-cluster`(JM·TM) | Kafka 브로커 | 9095(TLS 리스너가 꺼지면 9092) | `flink-cluster-egress`, `kafka-ingress` |
| `streaming/flink-cluster` | `storage/seaweedfs-0` | 8333 | `flink-cluster-egress`(+ `seaweedfs-data-plane-restrict`) |
| `streaming/flink-cluster`(TM) | `lakehouse/lakekeeper` | 8181 | `flink-cluster-egress`(+ `lakekeeper-ingress`) |
| `streaming/flink-cluster`(TM) | `iam/keycloak` | 8080 | `flink-cluster-egress`(`lakekeeper.openfga.enabled`일 때) |
| `streaming/flink-cluster`(TM) | `streaming/flink-cluster`(JM) | 6123 | `flink-cluster-egress`, `flink-cluster-ingress` |
| `streaming/flink-cluster`(JM·TM) | `kube-apiserver` 192.168.77.10 | 6443 | `flink-cluster-kube-apiserver-egress` |
| `streaming/flink-kubernetes-operator` | `streaming/flink-cluster`(JM) | 8081 | `flink-operator-egress`, `flink-cluster-ingress` |
| `streaming/flink-kubernetes-operator` | `kube-apiserver` | 6443 | `flink-operator-kube-apiserver-egress` |
| `streaming/strimzi-cluster-operator` | Kafka 브로커 | 9090, 9091 | `strimzi-operator-egress`, `kafka-ingress` |
| `streaming/strimzi-cluster-operator` | `kube-apiserver` | 6443 | `strimzi-operator-kube-apiserver-egress` |
| `streaming/beluga-kafka-entity-operator` | Kafka 브로커 | 9091 | `kafka-entity-operator-egress`, `kafka-ingress` |
| `streaming/beluga-kafka-entity-operator` | `kube-apiserver` | 6443 | `kafka-entity-operator-kube-apiserver-egress` |
| Kafka 브로커 | Kafka 브로커(컨트롤러) | 9090 | `kafka-egress`, `kafka-ingress` |
| `platform-system/victoria-metrics` | `streaming/flink-cluster`(JM) | 9249 | `flink-cluster-ingress`(+ `victoria-metrics-egress`) |
| 위 모든 파드 | `kube-system/coredns` | 53 | `allow-cluster-dns` |
| 노드(`host`, kubelet 프로브) | 엔티티 오퍼레이터 8080/8081, Connect 8083, Flink 오퍼레이터 8085, Strimzi 오퍼레이터 8080 | | 정책 대상 아님 |

창 안에서 실행 중인 Kafka 브로커가 API 서버로 연결을 연 적은 없다(브로커 파드에 init 컨테이너 없음). 그러나 브로커는
기동할 때마다 연다(D-NP-STREAM-API-1): Strimzi `KubernetesSecretConfigProvider`가 KRaft 스토리지 포맷 단계에서 먼저, 이어서
서버 기동 중에 `beluga-kafka-trustbundle` Secret과 브로커별 Secret을 여러 번 읽는다. `kafka-broker-kube-apiserver-egress`가
없으면 재시작한 브로커가 크래시 루프한다(#574 뒤 첫 브로커 롤에서 확인). 창 안에서 보이지 않았지만
설정에서 나온 흐름: 클러스터 오퍼레이터→Kafka 에이전트 8443(브로커 롤 때만), 브로커↔브로커 9091(복제, 현재 모든
토픽 RF=1)과 9092(TLS 리스너를 끈 개발 프로파일에만 있다. D-KTLS-5c가 모든 배포 프로파일에서 plain 리스너와 그 규칙을 제거했다),
JM↔TM 6121/6122/6124/6125, Sync 훅 Job 2개(`debezium-register-shop`→Connect 8083, `flink-sql-submit`→Lakekeeper,
Keycloak, JobManager 8081, S3: 마지막 동기화 때 실행), 게이트웨이와 `manager-domain-api`→JobManager 8081(UI·Manager
파이프라인 화면이 열려 있지 않았음), clickstream-gen→`pypi.org`/`files.pythonhosted.org` 443(파드 시작 때만).

## 허용 목록

| 파드 | 흐름 | 규칙 | 이유 |
|---|---|---|---|
| 전체 | → `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | 이름 해석 |
| Kafka 노드 | ← 다른 노드·클러스터 오퍼레이터 9090; ← 그들과 엔티티 오퍼레이터 9091; ← 클러스터 오퍼레이터 8443 | `kafka-ingress` | KRaft 쿼럼, 복제·내부 클라이언트, Kafka 에이전트(Strimzi 생성 정책과 같은 피어) |
| Kafka 노드 | ← 브로커 자신 9092(개발 프로파일만); ← `clickstream-gen`(D-KTLS-2), `debezium-connect`(D-KTLS-4), `flink-cluster`(D-KTLS-5a) SCRAM TLS 포트(9095), 앞의 둘은 `strimzi.scramTlsListener.enabled=false`이면 대신 9092; `flink-cluster`도 전환(D-KTLS-5b) 이후 9095만(9092 규칙은 그 플래그를 끌 때만 있다) | `kafka-ingress` | 평문·TLS 클라이언트 리스너(`strimzi.oauthListener`면 9092 규칙 없음) |
| Kafka 노드 | → Kubernetes API(기동 시에만: KRaft 스토리지 포맷 단계와 서버 기동 중 trustbundle·브로커별 Secret 조회, D-NP-STREAM-API-1) | `kafka-broker-kube-apiserver-egress` | 없으면 재시작한 브로커가 `Failed to retrieve Secret beluga-kafka-trustbundle`로 크래시 루프 |
| Kafka 노드 | → 다른 노드 9090/9091/9092 | `kafka-egress` | 쿼럼, 복제, 9092는 TLS 리스너가 없는 개발 프로파일에만(D-KTLS-5c); `strimzi.oauthListener`면 `platform-system` `app=apisix` 443(게이트웨이 경유 JWKS)도 |
| Strimzi 클러스터 오퍼레이터 | → Kafka 노드 9090/9091/8443; Kubernetes API | `strimzi-operator-egress`, `strimzi-operator-kube-apiserver-egress` | 리컨실, admin 클라이언트, 브로커 상태 |
| 엔티티 오퍼레이터 | → Kafka 노드 9091; Kubernetes API | `kafka-entity-operator-egress`, `kafka-entity-operator-kube-apiserver-egress` | KafkaTopic/KafkaUser 리컨실 |
| `debezium-connect` | ← `debezium-register-shop`, 자기 자신 8083 | `debezium-connect-ingress` | 커넥터 등록, 리더로의 REST 전달 |
| `debezium-connect` | → Kafka SCRAM TLS 포트(리스너가 꺼지면 9092), `database` `postgres-main` 5432, 자기 자신 8083 | `debezium-connect-egress` | Connect 토픽과 CDC 레코드, WAL 스트림 |
| `debezium-register-shop` | → `debezium-connect` 8083 | `debezium-register-shop-egress` | 커넥터 설정 `curl PUT` |
| `clickstream-gen` | → Kafka SCRAM TLS 포트; `pypi.org`/`files.pythonhosted.org` 443 | `clickstream-gen-egress`, `clickstream-gen-package-index-egress` | 프로듀서; 시작 시 `pip install --require-hashes` |
| `flink-cluster` | ← VictoriaMetrics 9249; ← 게이트웨이, `manager-domain-api`, `flink-sql-submit`, Flink 오퍼레이터, 자기 자신 8081; ← 자기 자신 6121-6125 | `flink-cluster-ingress`(변경 없음, 이제 sync-wave -3) | 메트릭, REST/UI, RPC/blob/data |
| `flink-cluster` | → 자기 자신 8081/6121-6125, SCRAM TLS 포트(렌더된 SQL, D-KTLS-5a/5b; 9092는 `strimzi.scramTlsListener.enabled=false`일 때만), `lakehouse` `app=lakekeeper` 8181, `storage` `app=seaweedfs` S3 포트, `iam` `app=keycloak` 8080; Kubernetes API | `flink-cluster-egress`, `flink-cluster-kube-apiserver-egress` | JM/TM RPC, Kafka 소스, Iceberg 카탈로그·데이터, HA 저장소·체크포인트, 카탈로그 토큰, 네이티브 리소스 매니저·Kubernetes HA |
| `flink-sql-submit` | → JobManager 8081, Lakekeeper 8181, S3, Keycloak 8080 | `flink-sql-submit-egress` | jobs/overview·제출, 웨어하우스 확인, 카탈로그 플래닝 |
| Flink 오퍼레이터 | → JobManager 8081; Kubernetes API | `flink-operator-egress`, `flink-operator-kube-apiserver-egress` | 세션 클러스터 관측, FlinkDeployment 리컨실 |
| Strimzi 클러스터 오퍼레이터 | ← `platform-system` VictoriaMetrics 8080 | `strimzi-operator-metrics-ingress` | CA 만료 게이지 수집(D-ALERT-39, Service `strimzi-operator-metrics`) |

Keycloak 규칙은 `lakekeeper.openfga.enabled`일 때만 있다(배포 프로파일 전부 켜짐).

스위치(모두 기본 `true`, 지원 환경은 모두 Cilium): `strimzi.ciliumEntityEgress`(Strimzi API 규칙 3개: 클러스터 오퍼레이터, 엔티티 오퍼레이터, 브로커),
`flink.ciliumEntityEgress`(Flink API 규칙 2개), `clickstreamGen.ciliumFqdnEgress`(패키지 인덱스). `false`는 Cilium이
없을 때만 의미가 있고, 그때 해당 워크로드는 deny 아래에서 경로가 없으므로 streaming default-deny는 사실상
지원되지 않는다(대신 템플릿을 되돌린다). `tests/42-streaming-netpol.sh`는 CiliumNetworkPolicy 6개를 모두 요구한다.

의도적으로 막는 것: 다른 파드→Kafka 9090/9091/8443, Connect 8083, JobManager; 브로커→S3, PostgreSQL,
인터넷(API 서버는 `kafka-broker-kube-apiserver-egress`로만); Connect→S3, Lakekeeper, API 서버; TLS 리스너가 켜진 동안 clickstream-gen·Connect→9092; 훅 Job의 대상 외 목적지;
clickstream-gen의 인덱스 호스트 2개를 제외한 `streaming` 파드의 인터넷. `flink-sql-submit`에는 Kafka egress가 없다:
플래너는 Kafka 소스를 만들기만 하고 여는 것은 JobManager/TaskManager다. 테스트와 운영 스크립트는 `kubectl exec`로
파드에 들어가며, 부트스트랩 스크립트의 Connect 호출은 호스트에서 돈다. kubelet 프로브는 노드에서 오므로 영향이 없다.

새 Kafka 클라이언트(`beluga-kafka-kafka-bootstrap`을 가리키는 파드나 SQL 파일)는 여기에 피어와 egress 규칙이
필요하다. 둘 다 생길 때까지 렌더 테스트가 실패한다(두 차트의 모든 렌더 파드와 Flink SQL 파일을 스캔).

순서: 허용은 ArgoCD sync-wave -3, `default-deny-all` -2, Kafka/FlinkDeployment/Deployment 0, 훅 Job 1.

## 잔여 위험

- **Strimzi가 생성하는 정책.** Strimzi 오퍼레이터는 `beluga-kafka-network-policy-kafka`와
  `beluga-kafka-entity-operator`를 직접 만든다(git에 없고 ArgoCD가 prune하지 않음). NetworkPolicy는 합산된다. 해소:
  `Kafka beluga-kafka`의 클라이언트 리스너(`tls`, 개발 프로파일에서는 `plain`)에 이제 `networkPolicyPeers`
  (clickstream-gen, debezium-connect, flink-cluster, 같은 네임스페이스)가 있어 Strimzi의 9095(9092) 규칙은 더 이상
  모든 출발지를 허용하지 않고 `kafka-ingress`와 같다. `tests/42`가 `default` 파드가 그곳에서 드롭되는지 검증한다.
  git보다 넓게 남은 것: 엔티티 오퍼레이터 헬스 포트 8080/8081은 모든 출발지를 허용한다. 9090/9091/8443은
  Strimzi 자체 피어로 제한된다.
- 옵트인 모드: `strimzi.opaAuthorizer`는 이 저장소에 OPA URL이 없어 여기서 egress를 받지 않는다.
- deny 전에 시작한 파드는 기존 연결을 유지한다(Cilium conntrack). 모든 장기 실행 파드가 deny 아래에서 재시작해야
  deny가 증명된다(`tests/42`는 오래된 파드를 거부한다).

## 드롭된 흐름 진단

증상: 연결 거부가 아니라 타임아웃. Kafka 클라이언트: Connect 로그의 `Error connecting to node`, 커넥터
`FAILED`/`UNASSIGNED`; Flink 잡 재시작이나 체크포인트 정지(`FlinkCheckpointStalled`); clickstream-gen 생산 중단.
오퍼레이터: KafkaTopic/KafkaUser나 Kafka CR이 `Ready`가 되지 않음, FlinkDeployment가 `DEPLOYING`에 머묾. 훅:
`debezium-register-shop`이나 `flink-sql-submit`이 backoffLimit까지 재시도.

1. 먼저 kubeconfig를 격리한다(`AGENTS.md`). 그다음 배포 상태를 확인한다:
   `kubectl -n streaming get networkpolicy,ciliumnetworkpolicy`.
2. 해당 파드가 도는 노드에서 드롭을 본다:

   ```bash
   NODE="$(kubectl -n streaming get pod <pod> -o jsonpath='{.spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace streaming --verdict DROPPED -f
   ```

   드롭 줄에 출발지 ID, 목적지, 포트가 나온다. 다른 네임스페이스의 목적지라면 그 네임스페이스의 ingress 정책도
   확인한다(database, lakehouse, storage는 default-deny).
3. 누락된 허용을 근거와 함께 `03b-streaming-network-policy.yaml`과 렌더 테스트에 추가하고 커밋·푸시한 뒤 ArgoCD
   동기화로 반영한다. 정책의 `kubectl apply`/`delete`는 selfHeal이 되돌린다.

## 롤백

우선: 누락된 허용을 추가한다(위). 그 밖에는:

1. 이 정책을 추가한 커밋을 되돌리고 푸시해 ArgoCD가 `beluga-data`를 동기화하게 한다(`prune: true`가 정책을
   제거). 같은 revert에서 `scripts/ci/networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES`에 `streaming`을
   되돌린다(커밋 전체를 되돌리면 함께 된다).
2. 동기화 자체가 막힌 경우의 break-glass: 부모 `beluga-root`의 auto-sync를 먼저 끄고 `beluga-data`도 끈다
   (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`; `beluga-data`만
   끄면 `beluga-root` selfHeal이 git에서 auto-sync를 되살린다). 그다음
   `kubectl -n streaming delete networkpolicy,ciliumnetworkpolicy --all`(deny만이 아니라 모든 정책: 남은 허용 규칙이 고르는 파드는 그 방향으로 계속 격리되므로 `default-deny-all`만 지우면 빠진 흐름이 돌아오지 않는다. 다시 켜면 ArgoCD가 차트 정책을 다시 만든다. Strimzi는 자기 정책 2개를 break-glass 도중 다음 리컨실에서 다시 만들어 브로커 ingress를 Strimzi가 나열한 포트로 다시 격리한다: 9092/9095는 어떤 출발지에도 열려 있지만, 다른 브로커 포트로 빠진 흐름은 수정 전까지 막힌 채로 남는다) 후 수정을 진행한다. 수정이 git에 들어가면 둘 다 다시
   켜고(`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, 이어서 `beluga-root`도 같게)
   `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`로 확인한다. (라이브로 검증한 `kubectl patch` 방식과 이후의 필드 매니저 정리는 [GitOps break-glass 런북](gitops-break-glass-ko.md)에 있다.) auto-sync를 끄지 않은 단순 삭제는
   selfHeal이 다시 적용한다.

정책은 파드만 고른다. k3s, sshd, API 서버는 계속 닿으므로 `kubectl`로 항상 복구할 수 있다. deny 제거에는 재시작이
필요 없다.

## 검증

- 정적: `python3 tests/test_streaming_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py`(알림 네트워크
  계약, `flink-cluster-ingress`).
- 라이브, 동기화 뒤(훅 Job은 같은 동기화에서 deny 뒤에 실행):
  1. 모든 장기 실행 파드를 deny 아래에서 재시작한다: 오퍼레이터
     (`kubectl -n streaming rollout restart deployment/strimzi-cluster-operator deployment/flink-kubernetes-operator`;
     `KUBECONFIG=<격리 kubeconfig> bash scripts/gitops/restart-predating-deny.sh streaming`은 deny보다 오래된 파드만
     재시작하며, 부트스트랩이 이를 실행한다),
     브로커(`kubectl -n streaming annotate strimzipodset beluga-kafka-mixed strimzi.io/manual-rolling-update=true`;
     Strimzi가 한 대씩 롤하며 RF=1 파티션은 그 브로커가 재시작하는 동안 멈춘다), 엔티티 오퍼레이터,
     `debezium-connect`, `clickstream-gen`(`rollout restart`), Flink(`kubectl -n streaming delete pod -l app=flink-cluster`;
     Kubernetes HA가 마지막 체크포인트에서 잡을 복구).
  2. `bash tests/42-streaming-netpol.sh`: deny보다 새 파드, Kafka/토픽/FlinkDeployment Ready, 커넥터와 잡 3개 RUNNING,
     훅 Job 2개가 deny 뒤 성공, clickstream·Debezium 하트비트 토픽 증가, 모든 잡의 새 체크포인트 완료, 필수 egress
     연결과 나머지 드롭(JobManager, Connect, 브로커, clickstream-gen), VictoriaMetrics flink 스크레이프 up,
     `default`와 레이블 없는 파드의 ingress 드롭(`default`→9092/9095는 위 잔여 위험으로 보고만).
  3. 종단 간: `tests/02-ingest-cdc.sh`, `tests/03-stream-iceberg.sh`, `tests/29-cdc-slot-wal-retention.sh`,
     `tests/31-alerting-pipeline.sh`(flink 시리즈), `tests/41-database-netpol.sh`(Debezium 연결),
     `scripts/ops/pipeline_e2e.py`.

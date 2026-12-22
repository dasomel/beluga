# 환경 프로파일 (development / test / production-style)

[English](environment-profiles.md) | 한국어

[Issue #24](https://github.com/dasomel/beluga/issues/24)의 환경 프로파일 설계 문서입니다.
환경별 보안·승격 정책은 제안 단계이며, RAM 32/48/64 프로파일의 GitOps 선택은
Issue #333에서 구현했습니다. 아래 기존 근거의 줄 번호는 작성 당시 기준입니다.

이미 내려진 오너 결정(issue #24): **production-style 프로파일은 현재의 TLS/인증 활성 구성을 기준선으로 사용**합니다
(TLS/인증 스위치 뒤에 있는 기능은 모두 ON, 작은 호스트에 맞추려고 완화하지 않음).

---

## 1. 현재 존재하는 것

현재 존재하는 프로파일 축은 **호스트 RAM**(32/48/64 GB) 하나뿐이며, 환경 프로파일이 아닙니다.

| 사실 | 근거 |
|---|---|
| RAM 프로파일 32/48/64GB; 48GB+에서 OpenMetadata와 Trino worker 활성 | [`README.md:65`](../README.md#L65), [`README.md:76-80`](../README.md#L76-L80) |
| `BELUGA_PROFILE`이 VM 사이징 결정; `apply_ram_profile`에 도달한 명시적 비어 있지 않은 값은 32/48/64여야 하며 아니면 오류로 실패(빈 값 = 미설정 = 호스트 자동 감지)(이 PR에서 수정). `configs/cluster.env`가 먼저 source되어(`env.sh:15`) `BELUGA_PROFILE=32`를 설정하므로(`cluster.env:52`) export한 `BELUGA_PROFILE`은 이 값으로 덮어써짐(관찰된 동작, 변경 없음); 따라서 검사는 `cluster.env`의 값(및 그 수정)을 보호함 | [`scripts/common/env.sh:32-59`](../scripts/common/env.sh#L32-L59) (검사 `:36-39`, `32)` 케이스 `:53`) |
| `BELUGA_PROFILE`이 없으면 호스트 RAM을 감지해 프로파일 선택 | [`scripts/common/env.sh:60-83`](../scripts/common/env.sh#L60-L83) |
| `ENABLE_OPENMETADATA` / `TRINO_WORKER_ENABLED`는 미설정 시 `BELUGA_PROFILE >= 48`에서 파생 | [`scripts/common/env.sh:85-95`](../scripts/common/env.sh#L85-L95) |
| 체크인된 기본값은 `BELUGA_PROFILE=32`, 프로바이더 `vmware_desktop`, 서브넷 `192.168.77.x` | [`configs/cluster.env:7`](../configs/cluster.env#L7), [`:10-15`](../configs/cluster.env#L10-L15), [`:52`](../configs/cluster.env#L52) |
| 부트스트랩과 full Application은 같은 values 파일을 참조 | [`profile-full.yaml`](../gitops/values/profile-full.yaml), [`bootstrap`](../scripts/gitops/01-argocd-bootstrap.sh) |
| 32GB는 기본 root, 48/64GB는 full overlay 사용 | [`base`](../gitops/apps/Kustomization), [`full`](../gitops/profiles/full/Kustomization) |
| 두 조합 모두 CI에서 렌더됨 | [`.github/workflows/sast.yml:80-92`](../.github/workflows/sast.yml#L80-L92), [`scripts/ci/check-networkpolicy-coverage.py:530-533`](../scripts/ci/check-networkpolicy-coverage.py#L530-L533), [`docs/development.md:124-131`](development.md#L124-L131) |
| 권위 있는 설정 원천과 2단계 드리프트 모델 | [`docs/configuration-sources.md:13-20`](configuration-sources.md#L13-L20), [`:63-97`](configuration-sources.md#L63-L97) |

RAM 기능 플래그의 bootstrap/GitOps 불일치는 Issue #333에서 해결했습니다(아래 마이그레이션 참조).

---

### RAM 프로파일 GitOps 관리와 기존 클러스터 마이그레이션 (#333)

32GB(두 플래그 false)는 기존 `gitops/apps` root와 차트 기본값을 사용합니다.
48/64GB(두 플래그 true)는 `gitops/profiles/full` overlay를 선택합니다. 이 overlay는
root 자신의 source.path도 full로 유지하며, beluga-data가 `sso.yaml` 뒤에
`profile-full.yaml`을 읽도록 합니다. OpenMetadata와 Trino worker는 이제 ArgoCD의 갱신·prune 대상입니다.
부트스트랩도 동일한 values 파일을 읽고, 혼합 플래그는 클러스터 접근 전에 거부합니다.
`BELUGA_APP_OF_APPS` 명시값이 우선합니다. Kakao는 profile 64를 사용하며 자체 `beluga-data` Application이 `profile-full.yaml`을 포함합니다.

기존 48/64GB 클러스터는 이 변경이 추적 브랜치에 반영된 뒤, 올바른 격리 kubeconfig로
self-managed root가 full overlay를 가리키도록 변경합니다:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"source":{"path":"gitops/profiles/full"}}}'
```

라이브 클러스터에서 `kubectl apply -k gitops/profiles/full`을 사용하지 않습니다. 루트보다
자식이 먼저 제출되므로 self-managed root의 `selfHeal`이 자식 변경과 root 경로를 되돌려
full profile이 적용되지 않을 수 있습니다. 되돌릴 때는 같은 필드를 `gitops/apps`로 patch합니다.

이후 root의 `spec.source.path=gitops/profiles/full`, beluga-data의 두 values 파일,
ArgoCD 동기화 리비전·상태와 OpenMetadata/Trino worker 리소스의 실제 관리를 확인합니다.
이는 운영자 마이그레이션 절차이며, 이번 정적 검증에서는 라이브 적용하지 않았습니다.

### 컨트롤 플레인 노드 여유 메모리 (D-NODE-RES-1, D-FLINK-NODE-1, 2026-12-01)

기준 토폴로지는 k3s 컨트롤 플레인 노드(`master-1`, 5.26 GiB)에서도 워크로드를 실행한다. 이 노드에서
시스템 OOM이 두 번(2026-11-30, 2026-12-01, [실수 기록](mistakes-log.md) 참고) 나서 MetalLB
speaker/frr, Alertmanager, JVM이 종료됐다. 2026-12-01 읽기 전용 실측:

| 항목 | 값 |
|---|---|
| `k3s-server` 프로세스(API 서버, 컨트롤러, 데이터스토어, kubelet) | RSS 1.6 GiB, 스케줄러가 계산하지 않음 |
| kubelet `kubeReserved` / `systemReserved` | 없음, 그래서 allocatable = capacity(5383 MiB) |
| kubelet `evictionHard` | `imagefs.available<5%,nodefs.available<5%`만(k3s 기본값). 메모리 퇴거가 없어 커널 OOM killer가 대신 동작 |
| master-1의 파드(요청 / 실사용) | 1546 MiB / 약 1.4 GiB. 노드 실사용 3.3–4.0 GiB(61–75%) |
| 워커(각 allocatable 11407 MiB) | 요청 58–63%, 실사용 50–71% |

그래서 스케줄러는 가장 꽉 찬 master-1을 가장 비어 있는 노드(요청 28%)로 보고 새 파드를 배치했다.

**D-NODE-RES-1 — kubelet 예약과 메모리 퇴거.** `scripts/cluster/k3s-kubelet-reserve.sh`가
`/etc/rancher/k3s/config.yaml.d/50-beluga-kubelet-reserve.yaml`을 쓴다(`kubelet-arg+`라 덧붙인다).
노드 자신의 메모리로 크기를 정하므로 모든 RAM 프로파일에 맞는 값이 들어간다.

| 노드 | kube-reserved | system-reserved | 남는 allocatable(예) |
|---|---|---|---|
| master MemTotal 5 GiB 이상(프로파일 32의 6 GiB VM, 프로파일 64, Kakao 8 GiB) | 1536Mi | 512Mi | 5383 중 3035 MiB(master-1) |
| master 게스트 MemTotal 5 GiB 미만(프로파일 48; 5 GiB VM은 MemTotal 4377 MiB) | 768Mi | 256Mi | 4 GiB VM은 3900 중 약 2576 MiB, 5 GiB VM은 4377 중 3053 MiB(2026-12-15 실측) |
| 워커 10 GiB 이상 | 512Mi | 512Mi | 11407 중 10083 MiB |
| 워커 10 GiB 미만(프로파일 32/48) | 512Mi | 256Mi | 7900 중 약 6832 MiB |

모든 노드에 `eviction-hard=memory.available<300Mi,nodefs.available<5%,imagefs.available<5%`도 건다.
파드용으로 노드의 절반 미만만 남기는 예약은 거부한다. `configs/cluster.env`에서 값을 바꿀 수 있다(주석 참고).
`scripts/cluster/02-k8s-init.sh`가 k3s 설치 전에 쓰므로 새 클러스터에는 자동 적용된다. master-1의 현재
요청(1546 MiB)은 모든 프로파일에서 새 allocatable 안에 들어가고, Flink TaskManager(요청 2 GiB)는 계산상
더 이상 master-1에 들어가지 않는다.

**D-FLINK-NODE-1 — Flink를 컨트롤 플레인 노드에서 뗀다.** FlinkDeployment의 공통 파드 템플릿
(JobManager 1 GiB, TaskManager 각 2 GiB)에 D-GOV-NODE-1, D-CDC-NODE-1과 같은 필수 컨트롤 플레인
회피 규칙을 둔다. `flink.avoidControlPlane`(기본값 `true`, 단일 노드 클러스터는 `false`)로 켜고 끈다.

**master-1에서 실행해도 되는 것:** k3s 서버 자신, Cilium·MetalLB DaemonSet(모든 노드에 필요),
Kafka 브로커 `beluga-kafka-mixed-1`(local-path PV에 묶임), Strimzi 클러스터 오퍼레이터(QoS Burstable, 메모리 요청=제한 384 MiB,
부트스트랩이 업스트림 매니페스트로 설치), Alertmanager·클릭스트림 생성기 같은 작은 파드. 떼어 놓은
것: OpenMetadata/OpenSearch와 마이그레이션 훅(D-GOV-NODE-1), Debezium Connect(D-CDC-NODE-1),
Flink(D-FLINK-NODE-1).

**결정에 따라 하지 않은 것:** Kafka 브로커를 master-1에서 옮기는 일. 토픽의 복제 계수가 1이고 데이터가
master-1의 local-path PV에 있어서, 옮기려면 PV를 복사하거나 데이터를 잃고 브로커를 다시 만들어야 하고
그 파티션은 중단된다. 예약을 적용하면 브로커의 요청 1 GiB(실사용 678 MiB)가 계산에 들어간다. Kafka 복제
계수를 늘릴 때(#5) 다시 검토한다. 컨트롤 플레인 노드의 NoSchedule taint는 채택하지 않았다. 묶인 브로커가
다음 재시작 때 toleration 없이는 다시 배치되지 못하고, DaemonSet마다 toleration이 필요하다.

**기존 클러스터 적용 절차 (병합 뒤 리드가 실행, k3s만 재시작하고 파드는 재시작하지 않음).**
`scripts/cluster/apply-kubelet-reserve.sh`가 워커부터 한 노드씩 처리한다.

```bash
cd <저장소 루트>   # Vagrant: Vagrantfile이 있는 디렉터리
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-kubelet-reserve.sh          # 계획만 출력
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-kubelet-reserve.sh --apply  # 노드 변경
```

- 명시적인 `KUBECONFIG`가 없으면 거부하고, 먼저 컨텍스트를 출력한다.
- **수용 검사:** 노드마다 예약 뒤 남는 allocatable(부트스트랩과 같은 헬퍼, 같은 `configs/cluster.env`
  설정으로 계산)과 그 노드에서 실행 중인 파드의 메모리 요청을 비교한다. 한 노드라도 들어가지 않으면 아무것도
  바꾸지 않고 멈춘다.
- `--apply`이면 노드에 drop-in을 쓰고(`NODE_EXEC`, 기본 `vagrant ssh`; `REMOTE_ROOT`, 기본 `/vagrant`,
  Kakao는 `/opt/beluga`) `k3s-agent` 또는 `k3s`를 재시작한다. 그다음 노드의 allocatable이 예상값과 같아지고
  kubelet `configz`에 메모리 퇴거 기준이 보일 때까지 기다린다. Ready 대기만으로는 부족하다. k3s를 재시작해도
  노드는 Ready로 남기 때문이다.
- k3s 유닛은 `KillMode=process`라 재시작해도 컨테이너는 계속 돈다. master-1 재시작 중에는 API가 약
  30–60초 응답하지 않는다.

적용 뒤 확인: 이 변경으로 재시작된 파드가 없는지(재시작 횟수 비교), `SystemOOM` 이벤트가 없는지. 노드별
롤백: `sudo rm /etc/rancher/k3s/config.yaml.d/50-beluga-kubelet-reserve.yaml` 뒤 `k3s-agent`(워커) 또는
`k3s`(master)를 재시작한다.

## 2. 프로파일 매트릭스

열: **Development** = 현재 로컬 기본값(검증됨). **Test**, **Production-style** = **Proposed**이며, 해당 열의
"today" 문구는 그 항목에서 저장소가 현재 하는 일을 적어 공백이 드러나도록 한 것입니다. 숫자를 임의로 만든 셀은 없습니다.

| 항목 | Development (현재, 검증됨) | Test (Proposed) | Production-style (Proposed; 기준선 = 현재 TLS/인증 활성 구성) |
|---|---|---|---|
| **TLS: 엣지** | APISIX 443 HTTPS, 자체서명 내부 CA가 발급하는 cert-manager `Certificate`(`duration: 2160h`, `renewBefore: 720h`) ([`apisix-gateway.yaml:29`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L29), [`:247-260`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L260), [`cert-manager-issuer.yaml:12-18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L12-L18), `isCA` [`:28`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L28)) | Development와 동일 | 동일하되 발급자는 자체서명 내부 CA이면 안 됨. **Owner decision**: 외부/사내 CA. 현재 미정의 |
| **TLS: 클러스터 내부** | 혼재. Trino 코디네이터 HTTPS 활성([`06-trino.yaml:53-56`](../gitops/charts/beluga-data/templates/06-trino.yaml#L53-L56))이나 HTTP 리스너 유지([`06-trino.yaml:41`](../gitops/charts/beluga-data/templates/06-trino.yaml#L41), 주석 `:51-52`); Keycloak은 프록시 뒤 `--http-enabled=true`([`keycloak.yaml:332`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L332)); Lakekeeper base URI는 `http://`([`04-lakekeeper.yaml:109-110`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L109-L110)); Postgres LDAP 인증은 평문이며 수용으로 문서화([`02-cnpg.yaml:38`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L38), `:46-47`); OpenLDAP은 389와 636을 함께 열며 평문 비활성 불가([`openldap.yaml:22-23`](../gitops/charts/beluga-platform/templates/openldap.yaml#L22-L23)) | 현재 미정의 | 요구사항으로는 현재 미정의. 기본 렌더에는 평문 Kafka 리스너가 없음: 내부 클라이언트는 SCRAM-SHA-512 TLS 리스너 9095를 씀(`strimzi.scramTlsListener.enabled`, 기본 켜짐). 평문 9092는 명시적 비보안 개발 프로파일(`scramTlsListener.enabled=false`)에서만 렌더되고, CI 게이트([`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py))는 기본 렌더에 이것이 있거나 렌더된 클라이언트가 여전히 이를 가리키면 실패시킴. opt-in 외부 NodePort 9094(`strimzi.externalListenerEnabled`)는 여전히 `tls: false`이고 익명이며 baseline에 동결된 부채. 정의상 prod-style은 평문/무인증 Kafka 경로를 허용하지 않으며, 9094와 OAuth에 대한 Issue #6 후속이 끝나기 전까지 prod-style 선언은 차단됨(기본 렌더 자체에는 더 이상 평문 경로가 없음) |
| **인증** | Trino: OAuth2(Keycloak)+PASSWORD([`06-trino.yaml:81`](../gitops/charts/beluga-data/templates/06-trino.yaml#L81)); Lakekeeper: OIDC+OpenFGA, 기본 `lakekeeper.openfga.enabled: true`([`values.yaml:53-55`](../gitops/charts/beluga-data/values.yaml#L53-L55), 게이트 [`04-lakekeeper.yaml:49`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L49), [`:111`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L111)); Kafka: 기본으로 내부 리스너에 TLS 위 SCRAM-SHA-512(`scramTlsListener.enabled: true`); OAuth 리스너는 opt-in(`oauthListener: false`)이며 end-to-end 검증 전; Airflow는 로컬 admin의 `airflow standalone`([`07-airflow.yaml:161`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L161), [`docs/privileged-access-inventory.md:26`](privileged-access-inventory.md#L26)) | 현재 미정의 | 모든 TLS/인증 스위치가 ON이어야 **필수**: `lakekeeper.openfga.enabled=true`, Keycloak 기반 인증, Kafka `oauthListener=true`(`aclAuthorizer` 포함, 외부 리스너 없음). 기본 렌더는 OAuth 부분을 충족하지 **못함**(`oauthListener` 기본값 `false`) - 이는 프로파일 정의가 아니라 정의 대비 공백임. 클러스터 내부 클라이언트는 이미 SCRAM TLS 리스너 9095를 쓰므로 OAuth를 켜도 더는 깨지지 않음([`values.yaml`](../gitops/charts/beluga-data/values.yaml)의 `strimzi` 참조). **Owner decision**: prod-style이 SCRAM 위에 OAuth까지 요구할지 여부 |
| **HA / 레플리카** | 단일 인스턴스: Postgres `instances: 1`([`02-cnpg.yaml:7`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L7)), Keycloak([`keycloak.yaml:285`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L285)), Lakekeeper([`04-lakekeeper.yaml:69`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L69)), Trino 코디네이터([`06-trino.yaml:235`](../gitops/charts/beluga-data/templates/06-trino.yaml#L235)), Trino worker 1([`06-trino.yaml:436`](../gitops/charts/beluga-data/templates/06-trino.yaml#L436)), SeaweedFS([`01-seaweedfs.yaml:49`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L49)), APISIX([`apisix-gateway.yaml:109`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L109)), OpenLDAP([`openldap.yaml:112`](../gitops/charts/beluga-platform/templates/openldap.yaml#L112)), OpenFGA([`openfga.yaml:9`](../gitops/charts/beluga-platform/templates/openfga.yaml#L9)). Kafka `replicas: 3`([`values.yaml:25`](../gitops/charts/beluga-data/values.yaml#L25))이나 replication factor / min.isr = 1([`03-strimzi-kafka.yaml:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104)) | 현재 미정의 | 현재 미정의. **Owner decision**: 컴포넌트별 HA 목표(저장소에서 도출 가능한 수치 없음) |
| **리소스 한도** | 워크로드별 선언(템플릿 17개 파일에 `limits:`, `limits:`/`memory:` 줄 65개), 프로파일별 VM 용량을 `make validate`가 점검([`docs/development.md:124-147`](development.md#L124-L147)); Kafka CR 파드는 미선언(같은 절) | 동일한 선언 상태 점검 | 동일 점검; 리포트는 운영 사이징을 제공하지 않음을 명시([`docs/development.md:147`](development.md#L147)). **Owner decision**: 운영 사이징 목표 |
| **외부 노출** | APISIX `LoadBalancer`(MetalLB IP) ([`apisix-gateway.yaml:230-232`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L230-L232), [`values.yaml:11-12`](../gitops/charts/beluga-platform/values.yaml#L11-L12)); Kafka 외부 NodePort 리스너는 기본 **off**이나 활성화하면 `tls: false`+익명([`values.yaml:27-31`](../gitops/charts/beluga-data/values.yaml#L27-L31), [`03-strimzi-kafka.yaml:73-79`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L73-L79)); Vagrant는 게스트 30094를 호스트로 무조건 포워딩([`Vagrantfile:80`](../Vagrantfile#L80)); `prometheusGrafana.enabled`(기본 true) 시 Grafana `NodePort 30000`([`platform-services.yaml:8-19`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L19), [`values.yaml:18-19`](../gitops/charts/beluga-platform/values.yaml#L18-L19)). 6개 네임스페이스(iam, database, orchestration, streaming, analytics, platform-system)는 default-deny 없이 baseline 처리([`networkpolicy-baseline.yaml:22-48`](../scripts/ci/networkpolicy-baseline.yaml#L22-L48)) | 현재 미정의 | 현재 미정의. 요구사항(Proposed): NodePort 없음, Kafka 외부 리스너 없음, 무인증 리스너 없음 |
| **관측성** | 값 플래그로 Prometheus/Grafana([`platform-services.yaml:8`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8), 버전 `67.4.0` [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22)); APISIX 접근 로그는 stdout([`docs/privileged-access-inventory.md:45`](privileged-access-inventory.md#L45)); k8s/PostgreSQL/LDAP 감사 로그 없음([`docs/privileged-access-inventory.md:39-46`](privileged-access-inventory.md#L39-L46)) | 현재 미정의 | 현재 미정의. 감사 로그는 Issue #44 범위(기준 2-5 보류, [`docs/privileged-access-inventory.md:55-58`](privileged-access-inventory.md#L55-L58)) |
| **데이터 취급** | 합성 데이터: shop 시드([`02b-shop-seed.yaml:1-2`](../gitops/charts/beluga-data/templates/02b-shop-seed.yaml#L1-L2))와 클릭스트림 생성기([`13-clickstream-gen.yaml:1`](../gitops/charts/beluga-data/templates/13-clickstream-gen.yaml#L1)); Postgres 백업 `retentionPolicy: 30d`, 스케줄 `0 0 2 * * *`([`02-cnpg.yaml:71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L71), [`:81`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L81)); object-lock/WORM 미검증([`docs/configuration-sources.md:47`](configuration-sources.md#L47)); 자격증명은 부트스트랩이 `openssl rand`로 생성, 로테이션 미확립([`docs/privileged-access-inventory.md:37`](privileged-access-inventory.md#L37)) | 현재 미정의 (Proposed: 합성 데이터만) | 현재 미정의. 요구사항(Proposed): 시드/생성기 워크로드 없음, 백업 복원 검증. **Owner decision**: 보존기간 및 데이터 분류 |

---

## 3. 개발 전용 설정 (저장소에서 도출)

저장소가 스스로 로컬/경량 또는 수용된 부채로 표시했거나, 로컬 Vagrant/MetalLB 랩에 구조적으로 묶인 설정을
나열했습니다. production-style 프로파일에서는 선택할 수 없어야 합니다.

| # | 설정 | 개발 전용인 이유 | 근거 |
|---|---|---|---|
| 1 | `VAGRANT_PROVIDER`, `SUBNET_PREFIX`, 노드 IP, `METALLB_IP_RANGE`, `APISIX_LB_IP` | 로컬 VM 랩 네트워크 | [`configs/cluster.env:7-18`](../configs/cluster.env#L7-L18) |
| 2 | `BASE_DOMAIN=local.beluga.internal` + 자체서명 내부 CA | 라우팅 불가 도메인, 내부 CA | [`configs/cluster.env:37`](../configs/cluster.env#L37), [`cert-manager-issuer.yaml:1-4`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L1-L4) |
| 3 | `BELUGA_PROFILE`(RAM 사이징) 및 암묵적 OpenMetadata/Trino worker 토글 | RAM 적합성이지 환경이 아님 | [`scripts/common/env.sh:32-95`](../scripts/common/env.sh#L32-L95) |
| 4 | `strimzi.scramTlsListener.enabled: false`(평문 9092, 명시적 비보안 개발 프로파일) | 기본값이 아님: 평문 9092는 여기서만 렌더되며 배포되는 모든 프로파일은 TLS 리스너 9095를 씀(클라이언트 이전 완료) | [`values.yaml`](../gitops/charts/beluga-data/values.yaml)의 `strimzi.scramTlsListener` |
| 5 | `strimzi.externalListenerEnabled: true`(NodePort, TLS 없음, 익명) | 랩 호스트 접근용; 보안 부채 | [`values.yaml:27-31`](../gitops/charts/beluga-data/values.yaml#L27-L31), [`Vagrantfile:80`](../Vagrantfile#L80) |
| 6 | Kafka replication factor / min.isr = 1 | 단일 복제본 토픽 | [`03-strimzi-kafka.yaml:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104) |
| 7 | (프로파일 선택지 아님) `strimzi.opaAuthorizer: true` | 개발을 포함한 모든 프로파일에서 무효: 플러그인 JAR가 든 커스텀 이미지가 필요하나 존재하지 않아 브로커 기동 실패(P4 참조). 차트가 스위치를 노출하므로 기재 | [`03-strimzi-kafka.yaml:44-46`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L44-L46), [`values.yaml:36-37`](../gitops/charts/beluga-data/values.yaml#L36-L37) |
| 8 | `lakekeeper.openfga.enabled: false` | 인가 백엔드 비활성(기본값이 아닌 약화) | [`04-lakekeeper.yaml:49`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L49), on/off 모두 [`tests/15-lakekeeper-authz-render.sh:7-8`](../tests/15-lakekeeper-authz-render.sh#L7-L8)에서 검증 |
| 9 | HTTPS와 함께 유지되는 Trino 평문 HTTP 리스너 | "인증 전환 전까지 유지" | [`06-trino.yaml:41`](../gitops/charts/beluga-data/templates/06-trino.yaml#L41), `:51-52` |
| 10 | 평문 LDAP simple-bind의 Postgres 인증, `0.0.0.0/0` | 클러스터 내부 평문 수용으로 문서화 | [`02-cnpg.yaml:38`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L38), [`:46-47`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46-L47) |
| 11 | Airflow `standalone` 로컬 admin | 단일 프로세스 로컬 모드 | [`07-airflow.yaml:161`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L161) |
| 12 | ~~`prometheusGrafana` NodePort 30000~~ (이슈 #366에서 삭제, Grafana는 APISIX 뒤 ClusterIP) | 노드 직접 접근 | [`platform-services.yaml:12-19`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L12-L19) |
| 13 | shop 시드·클릭스트림 생성기 워크로드; 합성 토픽 위 `flink.sqlJobsEnabled` 파이프라인 | 합성 데이터 소스 | [`02b-shop-seed.yaml:1-2`](../gitops/charts/beluga-data/templates/02b-shop-seed.yaml#L1-L2), [`13-clickstream-gen.yaml:1`](../gitops/charts/beluga-data/templates/13-clickstream-gen.yaml#L1), [`14-flink-jobs.yaml:2`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L2) |
| 14 | `instances: 1` / `replicas: 1` 단일 인스턴스 | HA 없음 | HA 행 참조 |

개발 전용은 아니지만 관련: `oauthListener: true`는 production-style에서 필수(2절 인증 행)인 보안 기능입니다. 클러스터 내부 클라이언트는 이미 SCRAM TLS 리스너 9095를 쓰므로 더는 충돌하지 않으며,
개발 설정이 아니고 OAuth end-to-end는 아직 검증 전입니다(Issue #6).

---

## 4. 사전 점검에서 실패해야 하는 잘못된 조합 (요구사항, 설계 전용)

여기서는 스크립트를 추가하지 않습니다. **Proposed 위치:** 기존 래칫(예:
[`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py))과 같은 형태의 단일 검사기
`scripts/ci/check-environment-profile.py`를 `make validate`([`Makefile:50`](../Makefile#L50), 기존 렌더 기반 게이트 옆)에서
실행하고 CI 단계 동등성 검사([`scripts/ci/check-ci-stage-parity.py`](../scripts/ci/check-ci-stage-parity.py))에 등록합니다.
두 번째 진입점은 VM 생성 전 `scripts/up.sh` 최상단에서 같은 함수를 실행합니다(현재 `up.sh`에는 검증 단계가 없고 환경 파생은
`scripts/common/env.sh`가 담당). 검사기는 프로파일 이름과 유효 값(helm `--set` + env)을 받아
[`scripts/generate_sizing_report.py`](../scripts/generate_sizing_report.py)처럼 두 차트를 렌더하고 fail-closed로 동작합니다.

| ID | 잘못된 조합 | 적용 | 검사기가 읽는 위치 |
|---|---|---|---|
| P1 | production-style에서 `tls: false` 또는 무인증인 렌더된 Kafka 리스너(현재 활성화 시 `external`, 개발 프로파일의 `plain`) | prod-style | 렌더된 `Kafka` CR; 기존 baseline이 동결한 데이터([`check-kafka-listener-security.py:15-25`](../scripts/ci/check-kafka-listener-security.py#L15-L25)). P1은 prod-style 정의의 일부: P1을 실패하는 렌더는 유효한 prod-style 렌더가 아니며 Issue #6 완료 전까지 prod-style 선언은 차단됨. 현재 기본 렌더는 이를 충족하며, opt-in `external` 리스너는 충족하지 않음. 열려 있는 것은 순서/시점뿐(**Owner decision**: 검사기가 빌드를 실패시키기 시작하는 시점, Kafka 소비자 마이그레이션 순서) |
| P2 | `strimzi.externalListenerEnabled=true` | test, prod-style | values; 렌더된 리스너 `type: nodeport` |
| P3 | `lakekeeper.openfga.enabled=false` | test, prod-style | values; 렌더된 Lakekeeper env에 `LAKEKEEPER__AUTHZ_BACKEND=openfga` 부재([`04-lakekeeper.yaml:111-113`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L111-L113)) |
| P4 | 커스텀 이미지 없이 `strimzi.opaAuthorizer=true` | 전체 | values; 렌더된 Kafka 이미지 |
| P5 | 소비자가 여전히 `beluga-kafka-kafka-bootstrap:9092`를 가리키는 상태에서 `strimzi.oauthListener=true` | 전체 | 렌더된 Deployment/Job env 스캔(Debezium, clickstream-gen)과 렌더된 리스너 대조([`values.yaml`](../gitops/charts/beluga-data/values.yaml)의 `strimzi.oauthListener`) |
| P6 | `certManager.enabled=false`인데 게이트웨이 `Certificate`가 그대로 렌더됨 | 전체 | 발급자 파일은 게이트됨([`cert-manager-issuer.yaml:5`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L5))이나 `apisix-gateway.yaml`의 `Certificate`에는 게이트 없음([`:247-260`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L260)); 렌더된 `Certificate`->`ClusterIssuer` 참조 검사 |
| P7 | `BELUGA_PROFILE`이 {32,48,64}가 아님 | 전체 | env; **수정됨**: `apply_ram_profile`이 도달한 값을 거부(exit 1, 허용값 출력; export한 값은 먼저 `cluster.env`에 덮어써짐, 1절 참조), `tests/18-profile-validation.sh`로 검증. 이전에는 128이 32GB 사이징을 타면서 `-ge 48`도 만족(OpenMetadata on) |
| P8 | prod-style에서 `BASE_DOMAIN=local.beluga.internal`, 자체서명 내부 CA, MetalLB/Vagrant 프로바이더 변수 | prod-style | env + 렌더된 `ClusterIssuer`의 `selfSigned`([`cert-manager-issuer.yaml:18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L18)) |
| P9 | prod-style에서 `prometheusGrafana` NodePort Service 또는 모든 `type: NodePort` | prod-style | 렌더된 Service |
| P10 | 부트스트랩과 ArgoCD values 불일치 | test, prod-style | RAM 플래그는 Issue #333으로 해결: `tests/26-profile-gitops-static.sh`가 base/full 동등성과 혼합 플래그 거부를 검증. 환경별 정책은 제안 단계 |
| P11 | `development`, `test`, `production-style`이 아닌 프로파일 이름 | 전체 | 검사기 인자 자체 |

이슈가 요구한 프로파일별 렌더 매니페스트 정책 검사: P1, P2, P3, P6, P8, P9는 프로파일별 `helm template` 출력에 대한
렌더 시점 단언이고, P7과 P10은 입력 검사입니다.

---

## 5. 유효 구성 출처(provenance)

재사용할 기존 메커니즘은 릴리스 증거 번들입니다. 현재 번들에는 `manifest.json`(`schema`, `version`, `commit`, SBOM/인벤토리 파일명),
CycloneDX SBOM, 라이선스 인벤토리와 선언 상태 플랫폼 자산 인벤토리, NOTICE·LICENSE, `SHA256SUMS`가 있고 검증은 오프라인 fail-closed입니다
([`scripts/release/evidence_bundle.py:1-15`](../scripts/release/evidence_bundle.py#L1-L15),
[`:35`](../scripts/release/evidence_bundle.py#L35), [`:87-89`](../scripts/release/evidence_bundle.py#L87-L89)).
릴리스 게이트가 이를 실행합니다([`.github/workflows/release.yml:1-8`](../.github/workflows/release.yml#L1-L8), `make release-evidence` [`Makefile:133-141`](../Makefile#L133-L141)).

**현재 기록되지 않는 것:** 프로파일, `BELUGA_PROFILE`, 두 기능 플래그, helm `--set` 값, `configs/cluster.env`, 렌더된 매니페스트 해시.
자산 인벤토리는 helm이 고정된 조합 집합(`default`, `48GB+`, `oauth`, `acl`, `external`, `all-enabled`,
[`generate_platform_asset_inventory.py:30-40`](../scripts/generate_platform_asset_inventory.py#L30-L40))으로 렌더한 "선언 상태"이며 각 자산에 프로파일 소속이 표시됩니다.
따라서 48GB+ 부트스트랩 조합은 포함하지만, 릴리스/클러스터가 **실제로 어느 조합을 썼는지**는 기록하지 않고, 목록 밖 조합(예: `lakekeeper.openfga.enabled=false`,
`strimzi.listenerTls=true`, `strimzi.opaAuthorizer`, `flink.sqlJobsEnabled=false`)과 env 파생 입력도 기록하지 않습니다.

**Proposed**(릴리스는 `SHA256SUMS`가 포함하는 추가 번들 파일로 다음을 기록):

1. 프로파일 이름과 전체 유효 values 파일(버전 관리 파일, 6절), 그리고 `--set` 오버라이드 목록(비어 있어야 함);
2. `configs/cluster.env` 내용 해시와 `scripts/common/env.sh` 해시(사이징과 플래그를 결정);
3. 렌더된 각 차트(`helm template`)의 SHA-256과 helm 버전(번들은 이미 CI 버전 `v4.3.3`으로 helm을 고정, [`evidence_bundle.py:75`](../scripts/release/evidence_bundle.py#L75));
4. 차트 `version`/`appVersion` 및 이미지 다이제스트(렌더된 이미지 집합은 이미 인벤토리화됨);
5. 프로파일 사전 점검(4절) 결과(통과/실패와 검사기 버전).

재현성 테스트(**Proposed**): 현재 `evidence_bundle.py verify`는 재렌더하지 않습니다. 체크섬, manifest/SBOM 식별, 동봉 파일과 체크아웃의 일치만 확인하며
자산 인벤토리를 재생성하지 않는다고 명시합니다([`evidence_bundle.py:5-12`](../scripts/release/evidence_bundle.py#L5-L12)). 따라서 제안 검사는 신규 작업입니다:
릴리스 커밋에서 기록된 프로파일 values 파일로 두 차트를 재렌더(고정 버전 helm 필요)해 기록된 렌더 해시와 비교하는 별도 단계.

---

## 6. 승격: development -> test -> production-style

**Proposed 확장**(설계 전용): 기존 RAM 프로파일 메커니즘을 확장하여 환경마다 버전 관리되는 values 파일 하나(예:
`gitops/profiles/{development,test,production-style}.yaml`)를 두고 ArgoCD Application(`helm.valueFiles`)과 부트스트랩
`helm template -f`가 함께 참조하게 합니다. RAM 플래그 불일치는 #333으로 해결됐으며, 환경별 정책은 제안 단계입니다.

| 단계 | 변경 내용 | 각 단계의 테스트 가능성 (기존 + 제안) |
|---|---|---|
| dev -> test | values 파일 전환; 개발에서 ON인 보안 기능은 ON 유지; HA/사이징은 작게 유지 가능 | 기존: `make validate`([`Makefile:50-124`](../Makefile#L50-L124)) — NetworkPolicy 래칫, K8s 보안 baseline, TLS 인증서 인벤토리, 이미지 불변성 포함; CI가 두 RAM 조합을 렌더([`sast.yml:80-92`](../.github/workflows/sast.yml#L80-L92)). 제안: `test`용 사전 점검 P2-P4, P7, P10 |
| test -> prod-style | 내부 CA 교체, 개발 전용 항목(3절) 제거, 오너 목표에 따른 HA 활성, P1/P5에 따라 리스너 폐쇄 | 제안: 사전 점검 P1-P11 전부 통과; 클러스터 대상 `make drift-live`([`Makefile:152`](../Makefile#L152), [`docs/configuration-sources.md:106`](configuration-sources.md#L106))가 비인가 드리프트 없음 보고; 새 provenance 파일을 포함한 증거 번들이 오프라인 검증 통과 |
| 모든 단계 | 승격 기록 | 릴리스 증거 번들(5절); `AGENTS.md`의 독립 리뷰 상태 규칙은 그대로 적용 |

---

## 7. 공백과 오너 결정

Issue #24 수용 기준 대비 공백:

| 기준 | 이 문서 이후 상태 |
|---|---|
| 지원 프로파일이 문서화됨 | 문서화됨(설계); 이를 강제하는 메커니즘 없음 |
| Production-style 프로파일에 명시적 보안 기본값 존재 | 미충족: values/프로파일 파일이 없고, 기본 Kafka 렌더에는 더 이상 평문 리스너가 없지만 opt-in 외부 9094 리스너와 Postgres LDAP 평문은 남아 있음 |
| 잘못된 프로파일 조합이 사전 점검에서 실패 | 미충족: 요구사항만 나열(4절), 스크립트 없음 |
| 유효 구성을 버전 관리 입력으로 재현 가능 | RAM 기능 플래그는 해결(#333); 환경별 전체 구성과 provenance는 제안 단계 |
| 승격이 문서화되고 테스트 가능 | 문서화됨(6절); 제안된 테스트는 아직 없음 |

필요한 오너 결정: (1) 순서/시점만: P1 강제 시점과 Issue #6 소비자 마이그레이션 순서(정의는 고정: Kafka `plain`/`external`이 있으면 prod-style 선언 불가); (2) 운영 CA와 도메인(P8); (3) HA, 리소스, 보존기간 목표(저장소에 값 없음); (4) RAM GitOps 모델을 확장할 환경별 프로파일 파일 구조(6절); (5) `test`가 prod-style 보안을 완전히 미러링해야 하는지(권장: 예, 크기/HA만 다르게).

합성 소스에 [shop-gen](shop-traffic-generator-ko.md)도 포함된다. 차트 기본값 `shopGenerator.enabled`는 false이고 Vagrant/Colima 실습 Application이 옵트인한다(D-SHOP-15. 전체 부트스트랩이 Secret을 준비하며, 오래된 랩 클러스터는 링크의 절차 참고). Kakao는 비활성을 유지한다.

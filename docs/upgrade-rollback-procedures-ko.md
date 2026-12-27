# 업그레이드, 롤백, 호환성 및 유지보수 절차 (제안)

[English](upgrade-rollback-procedures.md) | 한국어

[Issue #13](https://github.com/dasomel/beluga/issues/13) ("Define upgrade, rollback, compatibility, and maintenance procedures") 관련 문서.

> **상태: 제안(PROPOSAL). 문서 전용.** 매니페스트, 스크립트, `VERSIONS.md` 항목, 정책을 변경하지 않는다. 저장소
> 관련 서술에는 이 문서를 작성한 커밋에서 읽은 `file:line`을 붙였다. 라이브 클러스터 관련 서술은 2026-10-07(약 14:07 UTC)에 실행한
> 읽기 전용 `kubectl get` 명령에서 나왔으며 **L#** 로 표시한다. 측정하지 않은 항목은
> **not verified live** 로 표시한다. 외부 서술은 공식 페이지 `[S#]`(접근일 2026-10-07)를 인용하거나 **no official
> recommendation** 이라고 밝힌다. **Proposed** 또는 **Owner decision** 으로 표시한 항목은 저장소에 근거가 없다.
> (영문 라벨은 그대로 유지한다: **Proposed** = 제안, **Owner decision** = 소유자 결정, **not verified live** = 라이브 미검증,
> **no official recommendation** = 공식 권고 없음.)

---

## 1. 목적 및 이슈 매핑

| Issue #13 인수 기준 | 다루는 위치 |
|---|---|
| 지원되는 업그레이드 경로가 문서화되어 있다 | 4.1절(제안 순서), 2.1절(현재 버전 고정 방식) |
| 대표적인 업그레이드와 롤백 1건을 클린 환경에서 테스트했다 | 4.6절(리허설 설계). 여기서는 실행하지 않음 |
| 상태 저장(stateful) 업그레이드 전에 데이터 호환성을 확인한다 | 4.2절(업그레이드 전 게이트) |
| 실패한 업그레이드로부터의 복구를 시연했다 | 4.4절, 5절(여기서는 실행하지 않음) |
| 서비스 영향과 유지보수 절차가 문서화되어 있다 | 4.3절, 4.5절 |
| 호환성 매트릭스를 릴리스마다 유지한다 | 4.7절 |

---

## 2. 현재 상태 (확인됨)

### 2.1 현재 버전을 고정하고 변경하는 방식

| 사실 | 근거 |
|---|---|
| `VERSIONS.md`가 컴포넌트와 이미지 버전의 단일 원천이다 | [`VERSIONS.md:1-5`](../VERSIONS.md) (행: 플랫폼 [`:14-20`](../VERSIONS.md#L14-L20), Strimzi [`:28`](../VERSIONS.md#L28)) |
| `make validate`는 `VERSIONS.md`와 렌더링된 이미지 간 드리프트 검사를 실행한다(차트 조합 2개). 오퍼레이터 버전은 부트스트랩 스크립트의 고정값과 대조한다 | [`Makefile:64`](../Makefile#L64), [`check-version-consistency.py:18-22`](../scripts/ci/check-version-consistency.py#L18-L22), [`:150`](../scripts/ci/check-version-consistency.py#L150) |
| 오퍼레이터와 기본 add-on은 ArgoCD Application이 **아니다**. 부트스트랩 스크립트가 ArgoCD v3.6.4(`:23`), cert-manager 1.21.3(`:299`), CNPG 1.30.2(`:306`), Strimzi 1.3.1(`:313`)을 `kubectl apply`로 적용하고, Flink 오퍼레이터는 `helm upgrade --install` 1.15.0(`:320-322`)으로 적용한다. 다운로드는 SHA-256으로 잠겨 있다 | [`01-argocd-bootstrap.sh:23-24`](../scripts/gitops/01-argocd-bootstrap.sh#L23-L24), [`:299-300`](../scripts/gitops/01-argocd-bootstrap.sh#L299-L300), [`:306-307`](../scripts/gitops/01-argocd-bootstrap.sh#L306-L307), [`:313`](../scripts/gitops/01-argocd-bootstrap.sh#L313), [`:320-322`](../scripts/gitops/01-argocd-bootstrap.sh#L320-L322), [`upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256) |
| k3s는 **채널**에서 설치되었다(`INSTALL_K3S_CHANNEL=v${K8S_VERSION}`, `K8S_VERSION=1.36`). 즉 패치 레벨은 설치 시점에 채널이 제공하는 값이었다. **2026-12-01(D-UPS-7)부터 부트스트랩은 정확한 릴리스(현재 `v1.36.7+k3s1`, #757)를 잠금 파일로 검증한 바이너리로 설치한다.** `scripts/cluster/`에 업그레이드 스크립트는 없다 | [`cluster.env:21`](../configs/cluster.env#L21), [`02-k8s-init.sh:63`](../scripts/cluster/02-k8s-init.sh#L63) (`K3S_VERSION`), [`:81`](../scripts/cluster/02-k8s-init.sh#L81), [`:120`](../scripts/cluster/02-k8s-init.sh#L120) (고정 설치) |
| 워크로드 차트(`beluga-platform`, `beluga-data`)는 ArgoCD가 `targetRevision: HEAD`에서 `automated: {prune: true, selfHeal: true}`로 배포한다 | [`beluga-data.yaml:10`](../gitops/apps/beluga-data.yaml#L10), [`:20-26`](../gitops/apps/beluga-data.yaml#L20-L26) |
| 알려진 비호환성은 `VERSIONS.md` 비고에 자유 서술로만 기록된다(예: Strimzi 0.45는 "incompatible with K8s 1.36"으로 측정됨, APISIX Ingress Controller 2.x는 #757 전까지 보류). 구조화된 매트릭스는 없다 | [`VERSIONS.md:28`](../VERSIONS.md#L28), [`:48-49`](../VERSIONS.md#L48-L49) |
| 부트스트랩 재실행 업그레이드 경로는 실패를 삼킨다. `kubectl apply ... cnpg.yaml \|\| true`(그리고 Strimzi apply, Flink 오퍼레이터 `helm upgrade`, 마지막 차트 `helm template \| kubectl apply`에도 같은 `\|\| true`)이므로 실패한 오퍼레이터 업그레이드가 성공처럼 보일 수 있다. 재실행 시 각 단계의 결과를 명시적으로 확인해야 한다 | [`01-argocd-bootstrap.sh:307`](../scripts/gitops/01-argocd-bootstrap.sh#L307), [`:315`](../scripts/gitops/01-argocd-bootstrap.sh#L315), [`:325`](../scripts/gitops/01-argocd-bootstrap.sh#L325), [`:346`](../scripts/gitops/01-argocd-bootstrap.sh#L346), [`:361`](../scripts/gitops/01-argocd-bootstrap.sh#L361) |
| `tests/` 아래에 업그레이드 리허설이나 롤백 테스트가 없다(이 커밋의 `tests/` 목록: 01-18 기능/렌더 검사뿐) | [`tests/run-all.sh:12-29`](../tests/run-all.sh#L12-L29) |
| Kubernetes 리소스 백업 도구는 계획에 없다("no Velero in Beluga"). SeaweedFS로 향하는 CNPG barman이 유일한 백업이다 | [`portfolio-integration-matrix-ko.md:76`](portfolio-integration-matrix-ko.md#L76), [`02-cnpg.yaml:57-71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L71) |

### 2.2 실수 로그에 이미 기록된 라이프사이클 주의사항 (모든 업그레이드에 해당)

| # | 주의사항 | 근거 | 업그레이드에 미치는 영향 |
|---|---|---|---|
| G1 | Flink SQL 잡은 컨트롤러가 아니라 ArgoCD **Sync hook** Job(`flink-sql-submit`, `backoffLimit: 10`)이 제출한다. 재시작 후에는 sync가 훅을 실행할 때만 잡이 다시 제출된다. CI는 훅을 실행하지 않으므로 훅 실패(예: `drop ALL` + root `curl` 실패)는 머지 전에는 보이지 않는다 | [`14-flink-jobs.yaml:27-31`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L27-L31), [`mistakes-log.md:86`](mistakes-log.md#L86), [`:88`](mistakes-log.md#L88) |
| G2 | Flink 세션 클러스터에는 HA가 없고 체크포인트 디렉터리도 설정되어 있지 않다(`execution.checkpointing.interval/mode`만 있음). 라이브 설정이 이를 확인한다(L5). Flink 문서에 따르면 HA가 없으면 JobManager가 크래시할 때 실행 중인 프로그램이 실패한다 [S7] | [`05-flink-operator.yaml:10-14`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L10-L14) |
| G3 | 캐시된 의존성이 egress/ID 공백을 가린다: Lakekeeper는 인메모리 JWKS 캐시로 5시간 동안 동작하다가 파드 재시작 후에야 실패했다(default-deny egress가 게이트웨이를 허용하지 않았음) | [`mistakes-log.md:88`](mistakes-log.md#L88) |
| G4 | init 컨테이너는 재실행 가능해야 한다: 노드 재시작 후 같은 파드에서 두 번째로 실행했을 때 Trino `keytool -importcert`가 실패했다 | [`mistakes-log.md:85`](mistakes-log.md#L85) |
| G5 | `selfHeal: true`는 라이브 수정과 커밋만 하고 푸시하지 않은 수정을 조용히 되돌린다. 오래된 훅 리비전에 걸린 오퍼레이션이 Application을 붙잡을 수 있다 | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:53`](mistakes-log.md#L53), [`:63`](mistakes-log.md#L63) |

### 2.3 라이브 측정 (읽기 전용, 2026-10-07)

| # | 명령 (`KUBECONFIG`는 랩 kubeconfig로 설정) | 결과 |
|---|---|---|
| L1 | `kubectl get nodes -o wide` | 노드 4개(control-plane `master-1` 1개, 워커 3개), 모두 `Ready`, `v1.36.5+k3s1`, 생성 후 3d6h |
| L2 | `kubectl -n argocd get applications` | `beluga-root`, `beluga-platform`, `beluga-data`: 리비전 `9f74c2be...`에서 Synced/Healthy이며 이는 **측정 시점(2026-10-07 ~14:07 UTC) 기준**으로, 당시 `origin/main`과 같았다. 이후 `origin/main`은 앞으로 나아갔으므로(현재 head는 더 나중 커밋) 이 리비전을 현재 값으로 읽지 말 것. Application은 3개뿐이므로 어떤 오퍼레이터도 Argo가 관리하지 않는다 |
| L3 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`, 클러스터 `status.conditions`, `logs postgres-main-1` | `Backup` 객체 2개(첫째는 2026-10-05T02:00:00Z 시작, 둘째는 2026-10-07T02:09:09Z 생성)가 `startedAt`/`stoppedAt` 없이 각각 약 2일, 약 7시간 50분 동안 끝나지 않다가 instance manager 재시작(2026-10-07T02:08:09Z와 09:58:43Z, 아마 VM 재시작, 조사하지 않음) 때에야 `failed`로 끝났다. 즉 백업이 **멈춰 있었다**. `lastSuccessfulBackup`과 `firstRecoverabilityPoint`는 비어 있다. `ContinuousArchiving=False`가 2026-10-04T07:19:43Z부터 계속되며 로그에 `barman-cloud-check-wal-archive ... AccessDenied ... CreateBucket`이 있다(상세: [HA/DR 목표](ha-dr-objectives-ko.md) 2.2절) |
| L4 | `kubectl get pdb -A` | `postgres-main-primary` min 1 / allowed disruptions 0. `beluga-kafka-kafka` min 2 / allowed 1. `beluga-kafka-entity-operator` allowed 1. 그 외 PDB 없음 |
| L5 | `kubectl get --raw .../flink-cluster-rest:8081/proxy/jobs/overview` 및 `/jobmanager/config` (API 서버를 통한 GET) | 잡 3개 `RUNNING`(`beluga-cdc_orders`, `beluga-cdc_customers`, `beluga-events_sessionization`). 클러스터는 3일 전에 생성되었는데도 모두 2026-10-07 10:19 UTC에 시작됨. `high-availability`/`checkpoint`/`state`와 일치하는 설정 키는 `execution.checkpointing.mode/interval`뿐이다. 시작 시각은 `postgres-main-1`의 재시작("2 restarts, last 4h8m ago")과 일치하며, VM 재시작 후 잡이 다시 제출된 것과 부합한다(추론. 재시작 원인은 조사하지 않음) |
| L6 | `kubectl get sc` / `kubectl get pv` | `local-path`뿐이며 reclaim policy는 `Delete`. 모든 PV는 한 노드에 node affinity가 있다(Postgres `worker-2`, SeaweedFS와 Kafka 브로커 1 `master-1`, Kafka 브로커 0과 2는 둘 다 `worker-3`) |
| L7 | 같은 리비전에서 `make drift-live` (읽기 전용) | `PASS (no unauthorized drift)`: 예상 0, 허용 15(sync 상태가 없는 훅 생성 객체), 비인가 0. 이미지 14개 검사, 라이브 워크로드 28개 건너뜀(오퍼레이터, ArgoCD 자체, add-on) |
| L8 | `kubectl get deploy,sts -A` (spec/ready 레플리카) | 나열된 모든 Beluga 워크로드는 레플리카가 1개다(Deployment와 `seaweedfs` / ArgoCD 컨트롤러 StatefulSet). `cilium-operator`만 2개다. Kafka: `KafkaNodePool/mixed`는 controller+broker 역할의 노드 3개를 가진다 |

---

## 3. 인수 기준 대비 공백

| 기준 | 상태 | 공백 |
|---|---|---|
| 지원되는 업그레이드 경로 문서화 | **Open** | 고정값과 검사는 있으나(2.1) 순서, 컴포넌트별 절차, 지원되는 버전 점프가 없다. 오퍼레이터/ArgoCD/k3s는 GitOps 밖에 있으므로 이들의 업그레이드 경로는 "고정값 수정 + 잠금 + 부트스트랩 재실행"이며, 문서화도 테스트도 되어 있지 않다(**not verified live**) |
| 클린 환경 업그레이드 및 롤백 테스트 | **Open** | 리허설이 없다(2.1) |
| 상태 저장 업그레이드 전 데이터 호환성 확인 | **Open** | 업그레이드 전 게이트는 아직 없다. 백업 체크포인트는 이제 충족할 수 있다: 두 CNPG 클러스터 모두 Barman Cloud Plugin으로 백업하고 `tests/34`가 2026-12-03에 각각을 복원했다([HA/DR 목표](ha-dr-objectives-ko.md) 2.6). L3는 10월의 과거 증적이다. 데이터 호환성 확인 자체는 아직 정의되지 않았다 |
| 실패한 업그레이드로부터의 복구 시연 | **Open** | 이를 시연한 것이 없다. 자동 sync Application의 롤백은 Git으로 한다. ArgoCD는 자동 sync가 켜진 Application에 `rollback`을 허용하지 않기 때문이다 [S3] |
| 영향 및 유지보수 절차 문서화 | **Open** | 유지보수 윈도우나 영향 서술이 없다 |
| 릴리스마다 매트릭스 유지 | **Open** | 자유 서술 비고뿐이다(2.1) |

---

## 4. 제안 (모두 **Proposed**)

### 4.1 업그레이드 순서

근거: 인프라 먼저, 그다음 CRD를 소유한 컨트롤러, 상태 저장소, ID, 데이터 경로, 마지막으로 엣지 순이다. 벤더 문서는 제품별 순서만
제공한다(k3s는 서버를 에이전트보다 먼저, 마이너 버전을 건너뛰지 않음 [S1]; Kubernetes
컨트롤 플레인을 kubelet보다 먼저 [S2]; ArgoCD는 마이너별 업그레이드 노트를 읽을 것 [S3]; Strimzi Cluster Operator를 Kafka 클러스터보다 먼저 [S5]; CNPG는 레플리카를 프라이머리보다 먼저 [S4]). 아래의 제품 간 순서에 대한 **no official recommendation** 을 찾지 못했으며, 이는 차트에서 보이는 의존성에서 도출한 것이므로 확정은 소유자의 몫이다.

| 단계 | 컴포넌트 | 현재 수단 | 롤백 분류 |
|---|---|---|---|
| 0 | 사전 점검(4.2) | 작성 예정 스크립트 | 해당 없음 |
| 1 | k3s / Kubernetes (서버, 이후 에이전트. 한 번에 마이너 하나) | 수동(스크립트 없음) | **Snapshot restore only** [S1b] |
| 2 | Cilium, MetalLB, cert-manager | helm/부트스트랩 | CRD 변경: forward-fix 권장 |
| 3 | ArgoCD | 부트스트랩 `kubectl apply --server-side --force-conflicts` [S3] | 설정 백업 복원 [S3] |
| 4 | CNPG, Strimzi, Flink 오퍼레이터 (CRD 먼저, 이후 컨트롤러) | 부트스트랩 | CRD/스키마가 바뀌지 않은 경우에만 오퍼레이터 이미지 롤백(미검증) |
| 5 | 상태 저장: PostgreSQL 마이너(이미지 태그), SeaweedFS, Kafka (Strimzi, 이후 Kafka 버전, 이후 메타데이터 버전) | Git(차트) | Postgres 메이저와 Kafka 메타데이터 버전: **되돌릴 수 없는 것으로 취급** |
| 6 | OpenLDAP, Keycloak, OpenFGA, OPA | Git | DB 스키마에 따라 다름(미검증) |
| 7 | Lakekeeper(`lakekeeper-migrate` Job 있음), OpenMetadata, Airflow, Superset | Git | DB 체크포인트 복원 |
| 8 | Trino, Flink 런타임과 커넥터, Debezium | Git | `git revert` |
| 8a | Beluga Manager(`manager-domain-api`, `manager-web`, `manager-db` 스키마) | Git(이미지 고정, 4.8) | 이미지는 고정 커밋을 `git revert`. `manager-db` 스키마는 되돌려지지 **않는다**(4.8.4) |
| 9 | APISIX, APISIX Ingress Controller | Git | `git revert` |

### 4.2 업그레이드 전 게이트 (읽기 전용, 스크립트화 가능)

1. `KUBECONFIG`가 대상 클러스터를 가리킨 상태로, **현재 배포/동기화된 SHA**(Application의 `status.sync.revision`)의 깨끗한 체크아웃에서 `make release-preflight RELEASE_REV=<sha>`가 통과한다(`PREFLIGHT PASS <sha>`): 그 트리에서 `make validate`를 실행한 뒤 `--expect-revision <sha>`로 `drift-live`를 실행하며(비인가 드리프트 없음, 추적되지 않는 객체 검사 수행, automated prune/selfHeal 유지) 마지막으로 인증서와 CA 신뢰 검사(#47)를 실행하며, 어떤 오류에서도 fail closed이다. 프로모션 전에 업그레이드 SHA로 실행하지 **않는다**: Application은 `HEAD`를 추적하므로 클러스터는 아직 이전 커밋에 있고, 리비전 불일치가 비인가 드리프트로 보고된다. 프로모션 후 ArgoCD 동기화가 끝나면 업그레이드 SHA로 다시 실행한다. 증적 JSON과 `.meta.json` 사이드카(클러스터 context/server)를 보관한다([드리프트 제어](gitops-drift-control-ko.md) 4.5).
2. 세 Application이 모두 `Synced/Healthy`이고, `Failed` 상태의 훅 Job이 없다(G1).
3. **복구 지점이 존재한다**: Barman Cloud Plugin(D-BCP-3 이후 postgres-main, manager-db)에서는 ObjectStore의 `status.serverRecoveryWindow.<server>`에 최근 `lastSuccessfulBackupTime`과 `firstRecoverabilityPoint`가 있다(플러그인은 Cluster의 해당 필드를 비워 둔다). in-tree Barman Cloud에서는 Cluster의 `status.lastSuccessfulBackup`과 `firstRecoverabilityPoint`. CNPG 복구에는 물리 베이스 백업이 필요하며 WAL 아카이브만으로는 충분하지 않다 [S4b]. 2026-12-03 기준 이 게이트는 `postgres-main`과 `manager-db` 모두에서 통과한다: 둘 다 플러그인 복구 창이 있고 `RESTORE_DRILL=1 tests/34`를 통과했다([HA/DR 목표](ha-dr-objectives-ko.md) 2.6). 특정 시점의 상태이므로 업그레이드마다 다시 확인한다.
4. 떠나는 버전에서 k3s 데이터스토어 스냅샷을 취한다(k3s 마이너 버전 롤백에는 이전 마이너에서 취한 스냅샷이 필요 [S1b]). 2026-12-28부터 데이터스토어는 내장 etcd다([ADR-0017](adr/0017-k3s-embedded-etcd-ko.md)): `k3s etcd-snapshot save`(여기서 실행해 보지 않음).
5. 호환성 확인: 대상 버전이 라이프사이클 매트릭스(4.7)에 지원 대상으로 나와 있고, 벤더 릴리스 노트(ArgoCD, Strimzi, CNPG, Flink 오퍼레이터)를 읽었다.
6. 상태 저장 세부 사항: Kafka `min.insync.replicas`와 토픽 복제 현황을 파악하고(L4/5절), Flink 잡 목록과 마지막 체크포인트를 기록한다(G2).

### 4.3 유지보수 윈도우 및 예상 영향

현재는 정성적 서술이며 수치로 된 윈도우는 소유자 결정이다. 현재의 싱글턴 구성(L8: Postgres, SeaweedFS,
Trino 코디네이터, Keycloak, Lakekeeper, APISIX, Flink JobManager는 레플리카 1개이고, Kafka는 브로커 3개이지만 복제 계수는 1)에서는 해당 워크로드의 모든 재시작이 눈에 보이는 중단이며, `postgres-main-primary`는 0건의 중단만 허용하므로(L4) 노드 drain은 PDB에서 멈춘다. 따라서 HA 프로필이 생기기 전까지는 4.1의 모든 단계에 명시적 윈도우가 필요하다([HA/DR 목표](ha-dr-objectives-ko.md) 참고).

### 4.4 롤백 기준 및 절차

- **PostgreSQL 18은 신규 설치 전용이다(#757).** `postgres-main`, `manager-db`와 다른 모든 CNPG Cluster가 이제 PostgreSQL 18.7 `imageName`을 쓴다. PostgreSQL 17이 초기화한 PGDATA를 가진 Cluster는 이 이미지로 기동할 수 없고, 변경이 `main`에 들어가는 즉시 ArgoCD selfHeal이 기존 클러스터에도 새 `imageName`을 적용한다. 기존 클러스터는 재구축(`vagrant destroy` / `up`)하거나 `pg_upgrade` 또는 덤프/복원 절차로 올려야 하는데, 이 저장소에는 그 절차가 아직 없다. 필요한 PostgreSQL 17 데이터가 있는 클러스터에는 이 변경을 동기화하지 않는다.
- **트리거(Proposed):** 다음 중 하나: 합의된 안정화 시간 이후에도 Application이 `Healthy`가 아님. 훅 Job이 `Failed`. `tests/run-all.sh` 실패. `make drift-live` 종료 코드 1. 데이터 경로 검사 실패(행이 여전히 Kafka에서 Iceberg로 흐르는지, Trino 쿼리가 결과를 반환하는지).
- **스테이트리스/Git 관리:** 업그레이드 커밋을 `git revert`하고 푸시한 뒤 hard refresh한다. `argocd app rollback`은 쓰지 않는다 [S3]. 푸시가 실제로 되었는지 확인한다(G5).
- **스키마 마이그레이션이 있는 상태 저장(Lakekeeper, Airflow, Superset, OpenMetadata, Keycloak):** 마이그레이션이 되돌릴 수 있는지는 **확인되지 않았다**. 롤백 = 업그레이드 전 데이터베이스 체크포인트를 복원한 뒤 이미지를 되돌린다.
- **PostgreSQL:** 마이너 업그레이드는 CNPG 롤링 업데이트를 동반하는 이미지 태그 변경이다 [S4a]. 메이저 업그레이드는 논리 덤프/복원, 논리 복제, 오프라인 `pg_upgrade`이며, CNPG는 먼저 전체 백업을 하고 이후 새 베이스 백업을 취할 것을 강하게 권장한다 [S4c].
- **Kafka:** 메타데이터 버전 업그레이드는 되돌릴 수 있다고 가정할 수 없다(여기서는 **no official recommendation** 을 확인하지 못함. Strimzi는 버전 순서를 문서화한다 [S5]).
- **Flink:** 체크포인트 디렉터리가 없으면 `last-state`/`savepoint` 업그레이드 모드를 쓸 수 없다 [S6]. 런타임 업그레이드는 잡을 다시 제출하는 것을 뜻한다(Kafka 오프셋으로부터의 데이터 재생이 유일한 복구 수단).

### 4.5 업그레이드 후 점검 (런북에 추가)

1. 주의사항 프로브 세 가지를 다시 실행한다: 재시작된 모든 파드가 readiness를 통과함. 훅 Job이 `Complete`. Flink `jobs/overview`에 잡 3개가 모두 `RUNNING`으로 표시됨(G1/G2).
2. 파드 재시작 후 첫 의존성 조회를 강제로 일으킨다(로그에서 Lakekeeper JWKS 가져오기 확인)(G3).
3. `make drift-live` 후 `bash tests/run-all.sh`.
4. 새 CNPG 베이스 백업이 완료된다(게이트 3을 다시 확인).

### 4.6 클린 클러스터 리허설 (설계만)

이전 태그 릴리스로 클린 클러스터를 프로비저닝하고, 데모 데이터를 적재하고, CNPG 백업을 취한 뒤, 4.1의 업그레이드를 Git을 통해 단계별로 적용하고, 4.5를 실행한 다음, 4.4로 롤백하고 4.5를 다시 실행한다. 소요 시간을 기록한다(이 값이 4.3의 수치가 된다). 프로비저닝은 기존 Vagrant 흐름을 사용한다. **이 레인에서는 실행하지 않았다**.

### 4.7 라이프사이클 매트릭스

제안 파일 `docs/lifecycle-matrix.md`(+ `-ko`): 컴포넌트별로 현재 고정값, 마지막으로 테스트한 조합, 지원되는 업그레이드 점프, 근거가 있는 비호환 조합, 롤백 분류를 담는다. 새 `make validate` 검사가 이 매트릭스의 "current" 열을 `VERSIONS.md`와 비교하여(`check-version-consistency.py`와 같은 패턴) 오래된 값이 되지 않게 한다.

### 4.8 Beluga Manager (domain-api, web, manager-db)

범위: `manager-domain-api`와 `manager-web`(`platform-system`의 Deployment), 감사 데이터베이스 `manager-db`(CNPG Cluster와 `manager-db-migrate` 훅 Job), 읽기 전용 `manager-live-reader` Role. 모두 `beluga-platform` 차트가 렌더링한다([`manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml), [`manager-db.yaml`](../gitops/charts/beluga-platform/templates/manager-db.yaml), [`manager-db-backup.yaml`](../gitops/charts/beluga-platform/templates/manager-db-backup.yaml), [`manager-live-reader.yaml`](../gitops/charts/beluga-platform/templates/manager-live-reader.yaml)). 이 절은 저장소에서 도출한 **Proposed** 내용이며, Manager의 업그레이드나 롤백을 라이브로 실행하거나 측정하지 않았다. 열린 부분의 후속 작업: [#675](https://github.com/dasomel/beluga/issues/675).

#### 4.8.1 Manager 이미지를 고정하고 게시하는 방식

| 사실 | 근거 |
|---|---|
| 두 이미지는 차트에 `ghcr.io/dasomel/beluga-manager-{domain-api,web}:sha-<40자 커밋 SHA>@sha256:<인덱스 digest>`로 고정되어 있다. 차트는 이들에 `imagePullPolicy`를 지정하지 않으므로 Kubernetes 기본값이 적용된다 | [`manager.yaml:100`](../gitops/charts/beluga-platform/templates/manager.yaml#L100)(domain-api), [`:414`](../gitops/charts/beluga-platform/templates/manager.yaml#L414)(web) |
| 같은 두 참조가 `VERSIONS.md`의 행이기도 하다. 렌더링된 이미지가 행의 태그나 digest와 다르면 `make validate`가 실패하므로 차트 고정값과 `VERSIONS.md` 행은 같은 커밋에서 바꿔야 한다 | [`VERSIONS.md:52-53`](../VERSIONS.md#L52-L53), [`check-version-consistency.py:76-98`](../scripts/ci/check-version-consistency.py#L76-L98) |
| 이미지는 `main` 푸시(경로 `manager/**`)와 `main`에서의 수동 실행 시 `manager-images.yml`이 빌드·게시한다. 태그는 `sha-<커밋 SHA>`뿐이며(`latest` 없음), 병합 잡이 amd64·arm64 빌드를 하나의 인덱스로 합치고 요약에 `digest (pin charts by this)` 줄을 출력한다. 차트는 이 digest로 고정해야 한다. PR은 푸시 없이 빌드만 한다 | [`manager-images.yml:1-22`](../.github/workflows/manager-images.yml#L1-L22), [`manager/docs/development.md`](../manager/docs/development.md)의 "Container Images (GHCR)" 절 |
| 컴파일러와 차트가 한 저장소에서 배포되므로 Manager 변경과 차트 고정값을 한 PR에 담을 수 있다 | [ADR-0005](adr/0005-consolidate-beluga-manager-into-monorepo-ko.md) |
| `beluga-platform`은 ArgoCD가 `targetRevision: HEAD`에서 `automated: {prune: true, selfHeal: true}`로 동기화한다 | [`beluga-platform.yaml:6-26`](../gitops/apps/beluga-platform.yaml#L6-L26) |
| 일부 차트 스위치는 최소 Manager 이미지를 요구한다. `managerCatalogReader`는 `ea27200` 이후 빌드, `managerQueryHistory`는 `d4ea6bf` 이후 빌드가 필요하다(더 오래된 고정값은 "BELUGA_TRINO_TOKEN_FILE or BELUGA_TRINO_TOKEN is required"로 기동에 실패한다). `managerQualityReader`는 `ebe35f4` 이후 빌드가 필요하며, 옛 빌드는 기동은 하지만 검사 결과를 보여 주지 않는다 | [`values.yaml:140-166`](../gitops/charts/beluga-platform/values.yaml#L140-L166) |

#### 4.8.2 업그레이드 절차 (Proposed)

1. 4.2의 사전 게이트: 모든 Application `Synced/Healthy`, `Failed` 훅 Job 없음, 최근 `manager-db` 복구 지점(`manager-db-backups` ObjectStore가 복구 창을 보고함, 게이트 3).
2. 새 이미지는 `main`에서 성공한 `manager-images.yml` 실행에서 가져온다. 태그에는 커밋 SHA를, 잡 요약에서는 병합된 인덱스 digest를 쓴다. 태그만으로 고정하지 않는다.
3. 한 커밋에서 `manager.yaml`의 태그와 digest(domain-api 100행 및/또는 web 414행)와 대응하는 `VERSIONS.md` 행을 바꾼다. 새 Manager 빌드가 차트 스위치(4.8.1 마지막 행)나 새 마이그레이션 파일을 필요로 하면 같은 커밋에 포함한다.
4. 푸시 전에 `make validate`(버전 일관성 드리프트 검사)를 실행한다. 일반 독립 리뷰 게이트로 PR을 열고 머지한 뒤 ArgoCD가 동기화하게 한다. 푸시되지 않은 변경은 `selfHeal`이 되돌린다(G5).
5. 새 이미지가 실제로 실행 중인지 확인한다(4.8.3).

영향: 두 Deployment 모두 `replicas: 1`이므로([`manager.yaml:74`](../gitops/charts/beluga-platform/templates/manager.yaml#L74), [`:366`](../gitops/charts/beluga-platform/templates/manager.yaml#L366)) 고정값 변경은 Manager 콘솔/API의 짧은 중단이다(롤링 업데이트가 단일 파드를 교체하며, 추가 파드가 먼저 준비되는지는 **라이브 미검증**). `strategy`는 지정하지 않았으므로 Kubernetes 기본값이 적용된다.

#### 4.8.3 새 이미지 실행 확인 (Proposed)

1. `kubectl -n argocd get applications beluga-platform`이 고정값이 담긴 커밋에서 `Synced/Healthy`이다.
2. `kubectl -n platform-system rollout status deploy/manager-domain-api deploy/manager-web`이 완료된다(readiness 프로브는 [`manager.yaml:276`](../gitops/charts/beluga-platform/templates/manager.yaml#L276), [`:431`](../gitops/charts/beluga-platform/templates/manager.yaml#L431)에 정의됨).
3. 실제로 받은 digest를 고정값과 비교한다. 실행 중인 각 컨테이너는 `status.containerStatuses[].imageID`를 보고한다([이미지 출처 정책](image-provenance-sbom-policy-ko.md) 참고). `imageID`의 `sha256:`은 차트 고정값 및 `VERSIONS.md`의 `@sha256:`과 같아야 한다. `kubectl -n platform-system get pods -l app=manager-domain-api -o jsonpath='{.items[*].status.containerStatuses[*].imageID}'`와 `app=manager-web`으로 같은 조회를 한다(파드 라벨은 [`manager.yaml:81`](../gitops/charts/beluga-platform/templates/manager.yaml#L81)의 `app: manager-domain-api`, [`:373`](../gitops/charts/beluga-platform/templates/manager.yaml#L373)의 `app: manager-web`이며, 명령 자체는 **실행하지 않았다**).
4. 서비스뿐 아니라 실제 진입점(게이트웨이를 거친 `manager.<baseDomain>`)에도 접속한다(게이트웨이·인증 변경에 대한 저장소 규칙).
5. `manager-db-migrate` 훅 Job이 완료된 뒤(4.8.4) 4.5처럼 `make drift-live`와 `bash tests/run-all.sh`를 실행한다.

#### 4.8.4 데이터베이스와 마이그레이션

- 스키마 원천: `gitops/charts/beluga-platform/files/manager-db/migrations/NNNN_*.sql`. 현재 파일은 `0001_sso_change.sql`과 `0002_alerts.sql` 두 개다. 다운/롤백 스크립트는 없다.
- `manager-db-migrate` Job은 ArgoCD `Sync` 훅(`hook-delete-policy: BeforeHookCreation`, sync-wave `5`, `backoffLimit: 6`)이며, 이미지 변경 때만이 아니라 **매 동기화마다** 모든 파일을 사전순으로 소유자 롤로 `psql -v ON_ERROR_STOP=1`로 적용한다. 각 파일은 재실행 가능해야 하며, 기존 두 파일은 `CREATE TABLE/INDEX IF NOT EXISTS`와 보호된 구문을 쓴다([`manager-db.yaml:133-265`](../gitops/charts/beluga-platform/templates/manager-db.yaml#L133-L265), 헤더 주석 `:1-5`, 파일 자체). 적용 이력 테이블이 없는 "전부 다시 적용" 방식이므로 관례상 **전진 전용(forward-only)이며 추가형(additive)** 이다.
- 롤백 영향: 마이그레이션 파일을 추가한 고정 커밋을 되돌리면 파일은 ConfigMap에서 사라지지만 이미 적용된 내용은 **되돌려지지 않는다**. 더 오래된 Manager 이미지가 더 새로운 스키마를 견디는지는 **확인되지 않았다**. 추가형 `CREATE ... IF NOT EXISTS`는 보통 이전 코드를 깨지 않지만 이는 추론이며 테스트가 아니다.
- 순서: Deployment에는 sync-wave 주석이 없고 마이그레이션은 wave 5 훅이므로, 주석상 새 Deployment가 마이그레이션보다 먼저 적용된다. 새 마이그레이션이 필요한 새 Manager 이미지는 테이블이 생기기 전에 기동할 수 있다(주석 기반 추론, **라이브 미검증**). 훅의 재시도 루프는 `manager_writer` 롤을 기다릴 뿐 Deployment를 기다리지 않는다.
- 복구 지점: `managerDb.backup.enabled`가 true(기본값)이면 `manager-db`는 Barman Cloud Plugin으로 `beluga-manager-db-backups`에 백업된다([`manager-db-backup.yaml`](../gitops/charts/beluga-platform/templates/manager-db-backup.yaml), [`values.yaml:155-170`](../gitops/charts/beluga-platform/values.yaml#L155-L170)). 마이그레이션을 추가하거나 바꾸는 Manager 업그레이드 전에 복구 창을 확인한다(4.2 게이트 3).
- `manager-db`는 감사 DB다. `manager_writer`는 `sso_change_event`에 INSERT/SELECT만 가능하므로, 백업에서 복원하면 감사 기록도 함께 과거로 돌아간다. 데이터베이스 이미지(`ghcr.io/cloudnative-pg/postgresql:18.7-system-trixie`)는 별도 고정값이며 이 절이 아니라 4.4의 PostgreSQL 규칙을 따른다.

#### 4.8.5 롤백 절차 (Proposed)

- **트리거:** 4.4의 기준에 더해: 안정화 시간 이후에도 `manager-domain-api` 또는 `manager-web`이 준비되지 않음, 4.8.3의 `imageID` 확인 실패, `manager-db-migrate`가 `Failed`.
- **이미지:** 고정 커밋(차트 고정값과 `VERSIONS.md` 행을 함께)을 `git revert`하고 푸시한 뒤 `beluga-platform` 동기화를 기다리고 필요하면 hard refresh한다. `argocd app rollback`은 쓰지 않는다(자동 동기화에서는 불가 [S3]). 이전 digest를 기준으로 4.8.3을 다시 실행한다.
- **스위치 뒤로 이미지를 되돌리지 않는다:** 되돌릴 고정값이 `ea27200`(`managerCatalogReader`)나 `d4ea6bf`(`managerQueryHistory`)보다 오래되었다면 같은 커밋에서 해당 스위치도 되돌리거나 끈다(4.8.1 마지막 행). 그렇지 않으면 옛 이미지가 기동에 실패한다.
- **스키마:** 이미지만 바꾼 변경이면 되돌릴 것이 없다. 마이그레이션이 추가되었다면 4.8.4를 본다. 스키마는 새 버전에 머물며, 문서화된 유일한 복귀 경로는 업그레이드 전 복구 지점에서 `manager-db`를 복원하는 것이고 그 이후 기록된 감사 행도 사라진다(복원 절차: [HA/DR 목표](ha-dr-objectives-ko.md)).
- **동기화 정체:** 실패한 `manager-db-migrate` 훅이 Application을 오래된 훅 리비전에 묶을 수 있다(G5). 라이브 객체를 편집하지 말고 Git으로 전진 수정한다.

#### 4.8.6 에어갭과 이미지 미러링

- Manager 이미지는 두 Deployment 템플릿 안에 **절대** `ghcr.io/dasomel/...@sha256:...` 문자열로 참조된다. `beluga-platform` 차트는 이들에 대한 레지스트리, 리포지터리, 이미지 태그 값을 **노출하지 않는다**(`values.yaml`에 `registry`/`repository` 키가 없고, `manager.yaml`의 두 `image:` 줄에 `.Values` 참조가 없다). 존재하는 것은 `managerCatalogReader`, `managerQueryHistory`, `managerDb` 스위치뿐이다([`values.yaml:140-170`](../gitops/charts/beluga-platform/values.yaml#L140-L170)). 차트는 `imagePullSecrets`도 지정하지 않는다. `manager/docs/development.md`는 첫 게시 후 소유자가 GHCR 패키지 가시성을 public으로 설정해야 한다(수동 단계)고 기록하며, 현재 가시성은 확인되지 않았다.
- 새 차트 값 없이 오늘 가능한 방법: 각 이미지를 **digest 기준으로**(두 아키텍처와 증명이 함께 오도록 인덱스를, 예를 들어 `docker buildx imagetools create`나 `crane copy`로. 이 저장소는 이 도구들을 제공하거나 테스트하지 않는다) 사설 레지스트리로 미러링하고, 미러된 digest가 고정값과 같은지 확인한 뒤, `manager.yaml`의 `image:` 참조(100행, 414행)와 `VERSIONS.md` 행을 같은 `@sha256`을 유지한 채 미러 호스트로 바꾼다. digest는 내용 주소 방식이므로 노드는 이전과 같은 내용을 검증한다([이미지 출처 정책](image-provenance-sbom-policy-ko.md)). `VERSIONS.md` 행과 차트는 함께 바꿔야 한다(4.8.1). 외부 엔드포인트 인벤토리([external-dependencies](external-dependencies-ko.md))는 모든 기준선 호스트의 기재를 요구하므로 새 레지스트리 호스트는 인벤토리 변경도 필요할 가능성이 높다(확인되지 않음). **여기서 실행하지 않았다.** `check-version-consistency.py`와 인벤토리 게이트가 이 행들에 `ghcr.io`가 아닌 리포지터리를 허용하는지는 테스트하지 않았다.
- 미러링으로 Manager의 다른 egress가 사라지지는 않는다. `manager-domain-api`는 `api.github.com`에도 접속하므로(네트워크 정책 주석 [`values.yaml:47-48`](../gitops/charts/beluga-platform/values.yaml#L47-L48) 기준) 완전 오프라인 클러스터는 별도 문제다. 차트 수준의 레지스트리 오버라이드는 [#675](https://github.com/dasomel/beluga/issues/675)의 후속 작업이며, 이 문서는 추가하지 않는다.

---

## 5. 검증 및 테스트 아이디어

| 아이디어 | 인수 신호 |
|---|---|
| `scripts/ops/preupgrade-check.sh` (읽기 전용, JSON 리포트) | 최근 CNPG 복구 지점이 없는 동안 0이 아닌 값으로 종료(L3 재현) |
| `make validate`의 매트릭스 최신성 검사 | `VERSIONS.md`가 바뀌었는데 매트릭스 행이 바뀌지 않으면 실패 |
| 리허설 잡 (수동, 문서화) | 업그레이드와 롤백이 각각 4.5 통과로 끝남 |
| 장애 훈련: Flink JobManager 파드 삭제 | 잡 손실과 재제출 경로를 문서화(G1/G2 확인) |

---

## 6. 남은 소유자 결정

| # | 결정 | 권고 (근거) |
|---|---|---|
| D1 | 유지보수 윈도우 길이/빈도와 단계별 허용 중단 시간 | 워크로드가 싱글턴인 동안은 모든 단계에 공지된 명시적 윈도우로 시작(L4) |
| D2 | 지원하는 버전 점프 정책 | k3s와 ArgoCD는 한 번에 마이너 버전 하나 [S1][S3]. 나머지는 공식 서술 없음 |
| D3 | 호환성 매트릭스의 위치 | 새 `docs/lifecycle-matrix.md`와 validate 검사(4.7) |
| D4 | 리허설 환경 규모와 주기 | 릴리스마다 4-VM 전체 프로필. 더 저렴한 대안은 소유자 입력 필요 |
| D5 | 오퍼레이터/ArgoCD를 GitOps 아래로 옮길 것인가 | 보류. 먼저 부트스트랩 재실행 경로를 문서화 |
| D6 | 채널 대신 k3s 패치 버전을 고정할 것인가 | **2026-12-01 결정(소유자 승인 권장안): `v1.36.6+k3s1`로 고정, D-UPS-7.** 패치 업데이트는 이제 명시적인 버전 올림이 필요하다. 한 변경에서 함께 올린다: `scripts/cluster/02-k8s-init.sh`의 `K3S_VERSION`과 릴리스 URL 3개, `configs/upstream-artifacts.sha256`의 항목 3개, `csp/kakao-cloud/scripts/kakao-up.sh`의 egress 점검 URL, `VERSIONS.md`의 Kubernetes(`vX.Y.Z (k3s <태그>)`)·k3s installer script·k3s binary 행. 하나라도 잠금과 다르면 `scripts/ci/check-upstream-artifacts.py`가 실패한다 |
| D7 | 싱글턴 상태 저장 업그레이드의 다운타임 수용 | 학습 프로필에서는 예. HA 프로필과 함께 재검토 |

---

## 7. 후속 구현 작업 (순서대로, 작게)

| # | 작업 | 인수 테스트 아이디어 |
|---|---|---|
| T1 | CNPG 예약 백업과 WAL 아카이빙이 성공하도록 만든다. [HA/DR 목표](ha-dr-objectives-ko.md) T1의 진단 단계부터 시작한다(백업이 멈추고, WAL 아카이빙이 `CreateBucket` AccessDenied로 실패) | 24시간 이내에 `lastSuccessfulBackup`이 채워짐 |
| T2 | `docs/lifecycle-matrix.md`와 validate 검사를 추가한다 | 의도적 불일치에서 검사가 실패함 |
| T3 | `scripts/ops/preupgrade-check.sh`를 작성한다 | L3 상태에서 실패하고 T1 이후 통과 |
| T4 | `scripts/ops/postupgrade-check.sh`를 작성한다(4.5) | 삭제된 Flink 잡을 감지함 |
| T5 | k3s 패치를 고정한다(D6) | 노드 버전이 고정값과 같음 |
| T6 | 소요 시간을 기록하는 리허설 런북 | 업그레이드+롤백 증적 파일 1개 |

---

## 출처

모두 2026-10-07에 접근했다.

| ID | 출처 |
|---|---|
| S1 | k3s manual upgrade: https://docs.k3s.io/upgrades/manual (servers first, one at a time; do not skip minor versions) |
| S1b | k3s rollback: https://docs.k3s.io/upgrades/roll-back (needs a snapshot from the older version) |
| S2 | Kubernetes version skew policy: https://kubernetes.io/releases/version-skew-policy/ |
| S3 | ArgoCD upgrade overview https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/overview/ ; automated sync https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/ ("Rollback cannot be performed against an application with automated sync enabled") |
| S4 | CloudNativePG 1.30: (a) rolling updates https://cloudnative-pg.io/docs/1.30/rolling_update ; (b) backup https://cloudnative-pg.io/docs/1.30/backup ; (c) PostgreSQL upgrades https://cloudnative-pg.io/docs/1.30/postgres_upgrades |
| S5 | Strimzi deploying guide, upgrades: https://strimzi.io/docs/operators/latest/deploying#assembly-upgrade-str |
| S6 | Flink Kubernetes Operator 1.15 job management: https://nightlies.apache.org/flink/flink-kubernetes-operator-docs-release-1.15/docs/custom-resource/job-management/ |
| S7 | Flink 1.20 HA overview: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/ha/overview/ |

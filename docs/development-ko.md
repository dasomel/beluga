# 개발 가이드 (Development Guide)

[English](development.md) | 한국어

로컬 개발과 기여 절차를 다룬다. 기여 워크플로와 커밋 규약은
[CONTRIBUTING-ko.md](../CONTRIBUTING-ko.md)를 참고하고, 이 문서는 명령어 표면과
검증 레벨에 집중한다.

## 명령어 표면

```text
make up         # 전체 클러스터 기동 + GitOps 부트스트랩 (bash scripts/up.sh)
make status     # VM 및 K8s 파드 상태 확인
make test       # tests/run-all.sh — 실상태 E2E 검증 (라이브 클러스터 필요)
make test-agent # tests/13-operations-agent-security.py — 격리된 에이전트 정책/보안 검증
make lint       # shellcheck (scripts/, tests/, demo/) + helm lint
make validate   # 정적 매니페스트/YAML 검증 — 클러스터 불필요
make validate-parallel # 같은 검사를 VALIDATE_JOBS개씩 동시에 실행 (기본: CPU 수, 최대 4). CI가 사용
make dbt-check  # 합성 DuckDB 빌드·Gold 차단·오프라인 Trino 파싱 (DBT_BIN 선택 가능)
make down       # vagrant destroy -f
make clean      # .kube/ 캐시 삭제
```

## 검증 레벨

무언가 동작한다고 보고할 때는 세 레벨을 구분한다 —
[AGENTS.md](../AGENTS.md)의 evidence-first 원칙이 이를 뒷받침한다.

1. **정적 검증** (`make lint`, `make validate`, `make test-agent`) — shellcheck, `helm lint`,
   `helm template` 렌더, YAML 문법 및 격리된 에이전트 정책/보안 검사. 매니페스트와 정책이 문법적으로
   올바름을 증명할 뿐 런타임 동작은 증명하지 않는다. CI가 매 PR 및 푸시마다 실행하는 것이 이
   레벨이다([.github/workflows/ci.yml](../.github/workflows/ci.yml),
   [.github/workflows/operations-agent-security.yml](../.github/workflows/operations-agent-security.yml)).
2. **라이브 E2E** (`make test`) — `tests/run-all.sh`가 번호순으로 01–34 셸 테스트를
   실행한다. 라이브 검사와 오프라인 렌더 검사(11, 13–15, 17–19, 21, 26)가 섞여 있다.
   27/28은 수동 실행의 `DBT_RUN_ID` / `MAINT_RUN_ID`가 필요하며, 33은 데모 데이터
   쓰기를 명시 허용하는 `PIPELINE_E2E=1` 없이는 건너뛰고, 34는 일회용 PostgreSQL 복원 대상의
   생성·삭제를 허용하는 `RESTORE_DRILL=1` 없이는 건너뛰며, 49는 `iceberg.silver_shop`에 임시 테이블 하나의
   생성·삭제를 허용하는 `NEW_TABLE_DENY=1` 없이는 건너뛴다. 건너뛴 테스트의 경로는
   전체 성공으로 증명되지 않는다. 04/05는 Running 파드만 확인한다(Trino; Airflow/Superset).
   실제 Trino 행 조회·DAG 로드/import 오류 검사는 라이브 검증 후 후속 반영할 예정이다.
   33은 clickstream-gen 안의 `scripts/common/kafka_probe.py`로 SCRAM-over-TLS 리스너에서 Kafka를 읽으므로
   생성기의 KafkaUser가 필요하고(ACL 프로파일은 읽을 수 있는 범위를 제한한다), 시드 고객 alice@beluga.local을 요구한다.
   라이브 테스트는 fail-closed다: 레퍼런스가 아닌 클러스터는 `EXPECTED_NODES=<n>`(기본 4, 단일 노드
   colima/k3s는 `EXPECTED_NODES=1`)을 지정한다. 테스트 03은 `flink-cluster` FlinkDeployment가 있는데
   Running JobManager나 RUNNING 잡이 없으면 건너뛰지 않고 실패하며, 테스트 10의 3단계는 macOS curl이
   로그인 키체인을 참조하므로 공개 CA 번들에 대한 `openssl s_client`로 음성 신뢰 검사를 한다
   (`PUBLIC_CA_BUNDLE`로 번들 지정). 오프라인 회귀: `tests/test_live_test_portability.py`.
3. **수동 게이트웨이/인증 검증** — 인증·게이트웨이 변경은 컴포넌트 직접 접근과
   문서화된 사용자 진입점(APISIX 게이트웨이 도메인 레지스트리) 둘 다로
   검증한다. 이 구분이 왜 중요한지는
   [docs/mistakes-log.md](mistakes-log.md)의 2026-08-25 `orch` 항목을 참고.

"렌더/lint 통과"와 "실제로 동작"은 다른 주장이다. 완료를 보고할 때 둘을 섞지
않는다.

## 번호별 테스트

| 스크립트 | 목적 |
|---|---|
| `01-cluster-health.sh` | cluster health |
| `02-ingest-cdc.sh` | ingest cdc |
| `03-stream-iceberg.sh` | stream iceberg |
| `04-trino-query.sh` | Trino Running 파드 확인 |
| `05-airflow-dag.sh` | Airflow/Superset Running 파드 확인 |
| `06-authz-defaults.sh` | authz defaults |
| `07-trino-authz-live.sh` | trino authz live |
| `08-apisix-admin-restrict.sh` | apisix admin restrict |
| `09-seaweedfs-authz-live.sh` | seaweedfs authz live |
| `10-tls-identity-boundary.sh` | tls identity boundary |
| `11-identity-plaintext-preflight.sh` | identity plaintext preflight |
| `12-gateway-route-consistency.sh` | gateway route consistency |
| `13-flink-sql-idempotent.sh` | flink sql idempotent |
| `14-policy-compiler-seam.sh` | policy compiler seam |
| `15-lakekeeper-authz-render.sh` | lakekeeper authz render |
| `16-lakehouse-netpol.sh` | lakehouse netpol |
| `17-flink-signer-token-exchange-render.sh` | flink signer token exchange render |
| `18-profile-validation.sh` | profile validation |
| `19-kakao-overlay-static.sh` | kakao overlay static |
| `20-gateway-sso.sh` | gateway sso |
| `21-openmetadata-auth-render.sh` | openmetadata auth render |
| `22-sso-login-e2e.sh` | sso login e2e |
| `23-manager-audit-db.sh` | manager audit db |
| `24-manager-sso-change.sh` | manager sso change |
| `25-manager-sso-github.sh` | manager sso github |
| `26-profile-gitops-static.sh` | profile gitops static |
| `27-dbt-medallion.sh` | dbt medallion |
| `28-iceberg-maintenance.sh` | iceberg maintenance |
| `29-cdc-slot-wal-retention.sh` | cdc slot wal retention |
| `30-manager-lakekeeper-assets.sh` | manager lakekeeper assets |
| `31-alerting-pipeline.sh` | alerting pipeline |
| `32-node-clock-sanity.sh` | node clock sanity |
| `33-pipeline-e2e.sh` | 명시 활성화 CDC INSERT / UPDATE / DELETE, Kafka·Iceberg 확인 |
| `34-postgres-restore-verify.sh` | 명시 활성화(`RESTORE_DRILL=1`) 오브젝트 스토어 백업에서 일회용 네임스페이스로 PostgreSQL 복원 훈련(D-DR-1) |
| `35-postgres-backup-copy-verify.sh` | PostgreSQL 백업 오프노드 사본 읽기 전용 확인(D-DR-2) |
| `36-cluster-dns-upstream.sh` | 클러스터 DNS 업스트림 읽기 전용 확인(D-POD-DNS-3) |
| `37-cluster-dns-ha.sh` | CoreDNS 레플리카가 서로 다른 노드에 있는지 읽기 전용 확인(D-DNS-HA-1, D-CP-SOFT-1) |
| `38-airflow-remote-logging.sh` | Airflow 원격 태스크 로그를 SeaweedFS S3로(D-AIRFLOW-RLOG-1) |
| `39-orchestration-netpol.sh` | `orchestration` default-deny: 필수·차단 흐름(#125, D-NP-ORCH-1/2) |
| `40-analytics-netpol.sh` | `analytics` default-deny: 필수·차단 흐름(#125, D-NP-ANA-1/2) |
| `41-database-netpol.sh` | `database` default-deny: 필수·차단 흐름(#125, D-NP-DB-1) |
| `42-streaming-netpol.sh` | `streaming` default-deny: 필수·차단 흐름(#125, D-NP-STR-1) |
| `43-cert-manager-netpol.sh` | `cert-manager` default-deny: 어드미션, 인증서 발급, 차단 흐름(#125, D-NP-CM-1) |
| `44-argocd-netpol.sh` | `argocd` default-deny: GitOps 동기화, 게이트웨이, SSO, 차단 흐름(#125, D-NP-ARGO-1) |
| `45-iam-netpol.sh` | `iam` default-deny: SSO, LDAP, 인가, 차단 흐름(#125, D-NP-IAM-1) |
| `46-platform-system-netpol.sh` | `platform-system` default-deny: 모든 게이트웨이 호스트, SSO 헤어핀, manager, 감사 DB, 차단 흐름(#125, D-NP-PS-1) |
| `47-storage-netpol.sh` | `storage` default-deny: 허용 규칙마다 라이브 프로브(SeaweedFS 클라이언트, 훅, 백업 follower, 메트릭, 복구 드릴)와 차단 흐름(#125 T-011) |
| `48-kafka-tls-negative.sh` | Kafka TLS/인증 fail-closed: 생성기의 SCRAM 자격은 동작(대조군)하고, TLS 포트로의 평문, SASL 없는 TLS, 틀린 비밀번호, 없는 사용자, 신뢰하지 않는 CA, 제거된 9092는 모두 거부된다(#6) |
| `49-new-table-default-deny.sh` | 명시 활성화(`NEW_TABLE_DENY=1`): svc-dbt가 `iceberg.silver_shop`에 임시 테이블을 만들고 읽는다(대조군). `policies/catalog.yaml`에 선언되기 전까지 analyst, engineer, admin은 그 테이블에서 Access Denied를 받는다. EXIT 트랩이 테이블을 삭제한다(#8, D-PII-7) |

33은 클러스터 내부 경로와 격리한 kubeconfig를 사용하며 INSERT 전 Kafka 파티션 오프셋을
기록하고 종료·시그널 시 원천 표식 행 정리를 시도한다. Kafka 폴링 창은 90초,
Iceberg 각 단계는 240초(체크포인트 커밋 30초)이며 개별 exec·쿼리도 시간 제한이 있다.
정리 실패 시 수동 제거할 표식을 출력한다. 강제 종료·클러스터 단절은 정리를 막을 수 있다.
이번 변경의 라이브 경로는 모두 미실행이다. 정적 검사·픽스처는 배포 권한·연결·CDC 전파를 증명하지 않는다.

## Trivy HIGH 래칫 (#117)

SAST는 Trivy 0.70.0을 고정한다. HIGH 기준선을 로컬에서 재현하려면
`.github/workflows/sast.yml`과 동일한 Helm 렌더 명령을 실행한 뒤 렌더 디렉터리를
스캔하고 JSON 보고서를 차단 래칫에 전달한다.

```bash
set -euo pipefail
rendered="$(mktemp -d)/rendered"
mkdir -p "$rendered/beluga-platform" "$rendered/beluga-data-lite" "$rendered/beluga-data-full" "$rendered/plain"
helm template beluga-platform gitops/charts/beluga-platform --namespace platform-system --output-dir "$rendered"
helm template beluga-data gitops/charts/beluga-data --namespace storage --set openmetadata.enabled=false --set trino.workerEnabled=false --output-dir "$rendered/beluga-data-lite"
helm template beluga-data gitops/charts/beluga-data --namespace storage -f gitops/values/sso.yaml -f gitops/values/profile-full.yaml --output-dir "$rendered/beluga-data-full"
cp gitops/apps/*.yaml "$rendered/plain/"
kubectl kustomize gitops/profiles/full > "$rendered/plain/profile-full.yaml"
trivy config --severity HIGH --format json --output /tmp/trivy-high.json "$rendered"
python3 scripts/ci/check-trivy-high-ratchet.py /tmp/trivy-high.json "$rendered"
```

HIGH 스캔은 차단 단계다: 렌더 기준 HIGH가 0건이므로(#117 종결) 새 finding은 모두 실패한다.
바로 다음 래칫 단계는 기준선을 빈 상태로 유지한다. 검사기가 (빈) 기준선 키 digest를 고정해
YAML만 편집한 증액을 거부한다.

## 라이선스 변경 게이트 (#26)

`make validate`는 `scripts/ci/check-license-change.py`의 fixture 자체 검증을 실행한다. 비교할 기준을 명시하려면 `--base-ref <git-ref>`(git show로 읽음) 또는 `--base-file <path>`를 전달한다. base 없는 호출은 비교를 건너뛰고 이를 stdout에 표시한다. 예외는 `policies/license-policy.yaml`의 `license_change_reviews`에 정확한 컴포넌트·새 라이선스·검토자·근거로 기록한다. `make validate LICENSE_BASE_REF=<git-ref>`가 base를 검사기로 전달하며, CI `validate` 잡은 전체 history를 fetch하고 PR에서 `origin/<base 브랜치>`를 설정한다(push 실행은 base가 없어 비교를 건너뛴다). 릴리스 인벤토리는 `python3 scripts/generate_release_license_inventory.py --out <directory>`로 생성하며, `release-license-inventory.md`와 `.json`을 출력한다.

## 선언된 리소스 사이징 리포트 (#40, 정적 범위)

`make validate`는 `tests/test_sizing_report.py`와 `python3 scripts/generate_sizing_report.py --check`를 실행한다.
`helm template`(클러스터 없음)으로 두 차트를 두 번 렌더링한다: 기본 렌더(32GB 프로파일)와
`openmetadata.enabled=true trino.workerEnabled=true` 렌더(`scripts/common/env.sh`가 임계값 이상 프로파일 48·64GB에서 켜는 값).
프로파일별 VM 용량은 `env.sh`(master + Vagrantfile의 worker 수 x worker 크기)에서 파싱한다. 출력은
`python3 scripts/generate_sizing_report.py [--json]`, 파일 저장은 `--out <directory>`(`sizing-report.{md,json}`,
정렬·타임스탬프 없음, 인증서 인벤토리처럼 커밋하지 않음). 릴리스 증적 번들은 같은 두 파일을 `sizing-report.json`, `sizing-report.md`로 동봉한다(#40): `build`가 체크아웃에서 생성하고 `evidence_bundle.py verify`가 체크아웃에서 재생성해 둘 중 하나가 없거나, 목록에 없거나, 바이트 단위로 다르면 파일 이름을 밝히며 실패한다(빌드처럼 Helm이 필요하며, 이 파일은 선언 상태 전용이다. 아래 참고).

프로파일별로 보고하는 것: 선언된 `resources.requests/limits`(cpu, memory)의 워크로드·네임스페이스별 합계
(Deployment/StatefulSet x replicas, CNPG `Cluster`, `KafkaNodePool`, `FlinkDeployment`; Job/CronJob은 나열만 하고 합산 제외),
선언 VM 원시 용량 대비 requests/limits 비율, requests/limits가 없는 워크로드·컨테이너(오퍼레이터가 만드는 Pod의
리소스를 선언하지 않는 Kafka CR 포함). `--check`는 프로파일의 requests 합계가 용량을 넘거나 단일 Pod requests가
worker VM 하나를 넘으면 1로 종료하며, requests/limits 누락과 limits의 용량 초과는 보고만 하고 실패시키지 않는다.
합산 대상 워크로드 중 limits를 선언하지 않은 것이 있으면 limits 비율은 `n/a`(JSON `null`)로, 네임스페이스·합계 limits는 `(partial)`로
표시한다(선언된 limits만 합하면 과소 계상되기 때문). Gaps 열은 해당 워크로드를 계속 표시한다. Pod와 마찬가지로 CNPG `Cluster`,
`KafkaNodePool`, Kafka CR도 limits만 선언되면 requests를 limits로 기본 적용한다. 메모리 quantity는 plain bytes, 소수, `Ki..Ei` / `k..E` / `m`(밀리 바이트, `500m` = 0.5바이트)
접미사를 지원하며, 지수 표기(`1e3`)와 알 수 없는 접미사는 값과 워크로드 이름을 담은 오류로 실패한다.

보고하지 않는 것: 실측 CPU/메모리/스토리지/네트워크 사용량, 사용률·헤드룸 목표, 최소/권장/프로덕션 사이징, 비용.
이는 라이브 클러스터나 소유자 결정이 필요하며 목표값·가격을 지어내지 않는다. 릴리스 증적 번들의 리포트도 마찬가지로 선언 상태 전용이며 실측 사용량이나 헤드룸에 대한 진술이 아니다. 용량은 allocatable이 아닌
VM 원시 크기다(OS/k3s/ArgoCD/시스템 Pod 미차감). Flink Pod는 request == limit(오퍼레이터 기본)과 JobManager 1 + TaskManager 1을 가정한다. 실제 TaskManager 수는 차트가 선언하지 않는 잡의 parallelism/slot에 따라 달라지므로 Flink 몫은 하한으로 봐야 한다.

이슈 #403의 disk 저장소 선언과 제공된 사용량 증거는
[Ephemeral storage bounds](ephemeral-storage-bounds.md)에 별도로 기록한다. 보안 렌더 검사는
기본/full/SSO/full+SSO의 disk emptyDir sizeLimit과 컨테이너 ephemeral request/limit을 강제한다.
위 CPU/메모리 생성기는 ephemeral 용량 합산이나 nodefs 여유를 보장하지 않는다.

## Kubernetes 보안 기준선 게이트 (#125)

`make validate`는 #125 기준선의 정적 절반을 실행한다: `scripts/ci/check-networkpolicy-coverage.py`(G7, 모든 워크로드
네임스페이스에 ingress·egress default-deny 필요, 기준선 상한은 비어 있음), `scripts/ci/check-k8s-security-baseline.py`(G6,
렌더된 차트에 대한 fail-closed 래칫: default-deny 없는 네임스페이스, 런타임 `securityContext` 갭, Pod Security 라벨,
비`ClusterIP` Service)와 그 오프라인 테스트 `tests/15-k8s-security-baseline-inventory.py`,
`tests/test_bootstrap_namespace_labels.py`, 네임스페이스별 렌더 테스트 `tests/test_<namespace>_netpol.py`,
`tests/test_operator_workload_security_context.py`. 체커의 `--strict` 모드(남은 갭이 하나라도 있으면 exit 1)는
`make validate`에 없다. 이 전환은 소유자 결정이다(`docs/change/125-k8s-security-baseline/TASKS.md` `T-020`). 라이브
절반은 `make test`의 `tests/16`과 `tests/39`-`tests/46`(`lakehouse`와 #125가 default-deny로 옮긴 여덟 네임스페이스)이며, 동기화된 클러스터가
필요하고 렌더만으로는 아무것도 증명하지 않는다.

## 인증서 인벤토리 게이트 (#47)

`make validate`는 양성·음성 fixture를 내장한
`scripts/ci/check-certificate-inventory.py`를 실행한다. 인벤토리 저장 명령:

```bash
python3 scripts/ci/check-certificate-inventory.py > /tmp/certificate-inventory.json
```

두 차트를 `KUBECONFIG=/dev/null`로 RAM 프로필(32/48/64) 각각에서 렌더한다. 32GB에서는 `listenerTls`,
`aclAuthorizer`를 각각 켠 변형도 렌더한다. `openmetadata.enabled`, `trino.workerEnabled`는
`scripts/gitops/01-argocd-bootstrap.sh`가 전달하는 값과 같아서, 프로필별 엔드포인트도
검사된다.
성공 시 stdout은 Certificate의 네임스페이스, Secret, 발급자, DNS/common name,
요청 수명·갱신 시점, 소비 리소스를 담은 결정적 JSON이다. 인증서·키 바이트는
출력하지 않는다. 매번 생성하므로 별도 커밋된 스냅샷의 드리프트가 없다.

ApisixTls, Ingress TLS, Gateway의 TLS 종료 리스너, workload의 TLS Secret 참조
(일반·projected 볼륨, env/envFrom, init 컨테이너 및 내장 Pod spec)를 유일한
cert-manager Certificate에 연결한다. Issuer는 합친 렌더에 존재해야 하며,
Issuer/Secret 네임스페이스도 일치해야 한다. DNS/common name, 명시적 양수
`duration`·`renewBefore`, `renewBefore < duration` 및 명시된 호스트의 인증서
이름 일치를 검사한다. inline TLS Secret과 Opaque Secret에 숨긴 식별 가능한
인증서·키, 누락·중복·잘못된 참조는 실패한다.

JSON의 `inventory` 목록은 인증서마다 class, 소유 역할, 용도, 발급자, SAN, 수명·갱신 방식,
소비자, 만료 확인처를 한 행으로 담는다.
[`policies/certificate-inventory.yaml`](../policies/certificate-inventory.yaml)이 렌더된 모든
Certificate의 owner·purpose(사람이 아니라 `policies/asset-lifecycle.yaml`의 역할)를 선언하고,
차트 밖 인증서(Strimzi CA, CNPG, k3s, Cilium CA와 Hubble, CNPG 오퍼레이터 CA와 webhook, cert-manager·MetalLB webhook, Barman Cloud 플러그인)는 손으로
선언한다. owner/purpose 없는 렌더 Certificate, 누락·알 수 없는 필드, Certificate나
`declared_by` 리소스가 더는 렌더되지 않는 항목, CA/server 항목이 없는 렌더 CNPG `Cluster`·
`Kafka`, 고정 목록 `REQUIRED_DECLARED`의 누락 항목, 자리표시자 값은 게이트가 실패시킨다.
완전성은 렌더된 Certificate, CNPG `Cluster`, `Kafka`, 그 고정 목록에 대해서만 강제하므로
그 밖의 오퍼레이터 인증서는 감지하지 못한다. 손으로 선언한 값은 리뷰한 문구일 뿐 업스트림 기본값이나
클러스터와 대조하지 않는다.

Kafka 리스너와 cluster/client CA의 선언된 소유권을 별도 목록으로 출력한다.
`brokerCertChainAndKey`를 사용하는 TLS 리스너는 외부 제공 인증서로,
`generateCertificateAuthority: false`인 CA는 외부 제공 CA로 표시한다.
그 외 TLS 리스너 인증서는 Strimzi cluster CA 서명으로 분류한다.
OAuth issuer/JWKS/introspection/user-info URL 중 선언된 필드는 HTTPS여야 하고
URL에 자격증명을 포함하거나 호스트명 검증을 끌 수 없다.
`tlsTrustedCertificates`는 렌더된 Certificate가 관리하는 Secret의 `ca.crt`를
가리켜야 한다. 해당 Certificate와 같은 발급자가 발급한 별도 렌더된 Certificate가
URL 호스트를 덮는지도 검사하고, 두 참조를 JSON 소비 리소스에 기록한다.
이 정적 발급자·호스트 비교만으로 인증서 바이트, 실제 CA 체인, 만료 상태,
Secret 내용이나 Keycloak 연결성을 증명하지 않는다.

내용을 확인할 수 없는 외부 볼륨/envFrom Secret과 외부 env 키도 차단한다.
`scripts/ci/certificate_endpoints.py`의 `BOOTSTRAP_KEYS`는
`scripts/gitops/01-argocd-bootstrap.sh`가 생성하는 비인증서 자격증명 키만
명시적으로 분류한다. 부트스트랩 변경 시 함께 리뷰하며 TLS 단서가 있으면
Certificate 검사를 우선한다. Gateway passthrough는 백엔드 인증서 추적을
구현하기 전까지 거부한다. 다른 컨트롤러의 TLS 참조는 추출기와 음성 fixture를
추가해야 하며, 앱 코드의 동적 인증서 조회는 이 매니페스트 게이트 범위 밖이다.

서비스 인증서는 기존 기본값인 90일 수명·30일 전 갱신을, CA는 기존 1년 수명과
수명 1/3 전 갱신을 명시한다([cert-manager 문서](https://cert-manager.io/docs/usage/certificate/)).
이는 #47의 인벤토리·배포 매니페스트 수동 편집 없는 회전에 대한 정적 증거이며,
운영 수용 기준 완료를 뜻하지 않는다. 다른 운영 프로파일, 차트 밖 오퍼레이터
생성 인증서, 실만료·갱신·재로딩, CA 신뢰 재배포, 만료 알림, 잘못되거나 만료된
인증서의 거부 동작은 #47에서 라이브 증거를 확보해야 한다.

`scripts/ci/mark-review-pass.py <PR> --sha <전체-40자-hex-sha>`은 독립 PASS 리뷰 뒤 PR 현재 head에 SHA 결합 `independent-review` 커밋 상태를 게시한다(절차적 통제, `AGENTS.md` 참고). 판정 로직은 `make validate`의 `tests/test_mark_review_pass.py`가 단위 검증한다.

### CI 스테이지 및 Makefile 정합성 (CI stages and Makefile parity)

모든 CI 워크플로우 검증 스텝은 문서화된 `Makefile` 타깃에 매핑되거나, 아래 표에 설명과 함께 non-make 스테이지로 명시된다. 이 정합성은 `make validate` 시 `scripts/ci/check-ci-stage-parity.py`에 의해 정적으로 검증된다.

| Workflow | Step / Stage | Makefile target | Type / Reason |
|---|---|---|---|
| `.github/workflows/dbt-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/dbt-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/dbt-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/dbt-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/dbt-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/dbt-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/dbt-image.yml` | `Download digests` | *(none)* | Non-make: collects only dbt platform digests |
| `.github/workflows/dbt-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/flink-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/flink-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/flink-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/flink-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/flink-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/flink-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/flink-image.yml` | `Download digests` | *(none)* | Non-make: collects only Flink platform digests |
| `.github/workflows/flink-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/debezium-connect-image.yml` | `Set up Docker Buildx` | *(none)* | Non-make: configures the native image builder |
| `.github/workflows/debezium-connect-image.yml` | `Build (Dockerfile regression check)` | *(none)* | Non-make: builds both native architectures without publishing |
| `.github/workflows/debezium-connect-image.yml` | `Smoke test (uid 1000, read-only root, single-node Kafka)` | *(none)* | Non-make: runs the built image against a throwaway broker (needs Docker) |
| `.github/workflows/debezium-connect-image.yml` | `Check apk packages against the source manifest and licence texts` | *(none)* | Non-make: compares the built image's apk database and licence texts with the committed ones, on pull requests and on main publication (needs Docker) |
| `.github/workflows/debezium-connect-image.yml` | `Log in to GHCR` | *(none)* | Non-make: authenticates main-only image publication |
| `.github/workflows/debezium-connect-image.yml` | `Build and push` | *(none)* | Non-make: pushes native image indexes by digest with provenance and SBOM |
| `.github/workflows/debezium-connect-image.yml` | `Export digest` | *(none)* | Non-make: validates and exports the platform index digest |
| `.github/workflows/debezium-connect-image.yml` | `Upload digest` | *(none)* | Non-make: transfers each platform digest to the merge job |
| `.github/workflows/debezium-connect-image.yml` | `Download digests` | *(none)* | Non-make: collects only Debezium Connect platform digests |
| `.github/workflows/debezium-connect-image.yml` | `Merge and verify attestations` | *(none)* | Non-make: merges both indexes and verifies SLSA/SPDX before reporting the chart pin |
| `.github/workflows/debezium-connect-pin.yml` | `Read the pinned image from the chart` | *(none)* | Non-make: extracts the one digest-pinned reference |
| `.github/workflows/debezium-connect-pin.yml` | `Smoke test the pinned digest` | *(none)* | Non-make: runs the published image against a throwaway broker (needs Docker) |
| `.github/workflows/debezium-connect-pin.yml` | `Check the pinned digest against the source manifest and licence texts` | *(none)* | Non-make: compares the pinned image's apk database and licence texts with the committed ones (needs Docker) |
| `.github/workflows/image-source-mirror.yml` | `Check the source selection of each image` | *(none)* | Non-make: offline check of the source lists and their selection |
| `.github/workflows/image-source-mirror.yml` | `Compare the source list with the pinned image` | *(none)* | Non-make: reads the pinned image from GHCR before its sources are published (main only) |
| `.github/workflows/image-source-mirror.yml` | `Download, verify and bundle the sources` | *(none)* | Non-make: downloads the package sources from upstream and verifies checksums (main only, network) |
| `.github/workflows/image-source-mirror.yml` | `Upload the bundle` | *(none)* | Non-make: hands the bundle and its checksum to the publish job (main only) |
| `.github/workflows/image-source-mirror.yml` | `Download the bundle` | *(none)* | Non-make: fetches that artifact in the only job that can write packages |
| `.github/workflows/image-source-mirror.yml` | `Verify the bundle checksum` | *(none)* | Non-make: checks the downloaded bundle before publishing |
| `.github/workflows/image-source-mirror.yml` | `Publish the bundle` | *(none)* | Non-make: pushes the source bundle to GHCR without replacing a different one (main only) |
| `.github/workflows/ci.yml` | `Set up Python for dbt` | *(none)* | Non-make: selects Python 3.12 for the dbt adapters |
| `.github/workflows/ci.yml` | `dbt fixture build and publication gate` | `dbt-check` | Makefile target |
| `.github/workflows/ci.yml` | `Install pinned Rust toolchain` | *(none)* | Non-make: rustup installs the exact toolchain pinned in `tools/rust-toolchain.toml` |
| `.github/workflows/ci.yml` | `Rust tools format, lint, test, dependency licenses and golden vector` | `tools-check` | Makefile target |
| `.github/workflows/ci.yml` | `shellcheck + helm lint` | `lint` | Makefile target |
| `.github/workflows/ci.yml` | `Column lineage impact summary` | `column-lineage-pr-impact` | Makefile 타겟; PR에서만 실행, 참고용 job summary (issue #19) |
| `.github/workflows/ci.yml` | `helm template render + YAML syntax validation` | `validate-parallel` | Makefile target; `validate` 레시피의 검사를 여러 개씩 동시에 실행 |
| `.github/workflows/ci.yml` | `Airflow lock offline install (pinned image, no network)` | `airflow-lock-offline` | Makefile target |
| `.github/workflows/research-evidence.yml` | `Set up Python` | *(none)* | Non-make: 검증기에 사용할 Python 3.12 선택 |
| `.github/workflows/research-evidence.yml` | `Validate research evidence` | `research-check` | Makefile target |
| `.github/workflows/research-evidence.yml` | `Validate manager research evidence` | `research-check` | Makefile target, `working-directory: manager`에서 manager 자체 Makefile로 실행 (D-MONO-4) |
| `.github/workflows/research-evidence-backfill.yml` | `Set up Python` | *(none)* | Non-make: 백필과 검증기에 사용할 Python 3.12 선택 |
| `.github/workflows/research-evidence-backfill.yml` | `Backfill evidence from Actions history` | *(none)* | Non-make: GitHub Actions 실행 이력을 `research/evidence`에 추가하는 주간 백필 스크립트 실행(자기 workflow 실행은 제외) |
| `.github/workflows/research-evidence-backfill.yml` | `Validate research evidence` | *(none)* | Non-make: 커밋 전에 `python3 scripts/research/check-research-evidence.py`로 백필 결과 검증 |
| `.github/workflows/research-evidence-backfill.yml` | `Deliver changes` | *(none)* | Non-make: 변경 없으면 종료하고, 있으면 `EVIDENCE_DELIVERY=pr`에 따라 고정 봇 브랜치로 push하고 PR 생성 |
| `.github/workflows/operations-agent-security.yml` | `Validate policy and fail-closed execution boundary` | `test-agent` | Makefile target |
| `.github/workflows/docs-check.yml` | `Verify bilingual pairs for root user-facing docs` | *(none)* | Non-make: 인라인 셸 스크립트로 이중 언어 마크다운 쌍 검증 |
| `.github/workflows/docs-check.yml` | `Verify ADR pairs and index` | *(none)* | Non-make: 인라인 셸 스크립트로 ADR 인덱스 및 쌍 검증 |
| `.github/workflows/sast.yml` | `Render Helm charts (every deployed values combination)` | *(none)* | Non-make: gitops가 실제로 배포하는 차트+값 조합을 스캔 전 `helm template`으로 렌더 (D21) |
| `.github/workflows/sast.yml` | `Trivy IaC misconfiguration scan — CRITICAL (blocking, rendered manifests)` | *(none)* | Non-make: aquasecurity/trivy-action으로 Trivy IaC 설정 스캔 실행 |
| `.github/workflows/sast.yml` | `Trivy IaC misconfiguration scan — HIGH (blocking, rendered manifests)` | *(none)* | Non-make: aquasecurity/trivy-action으로 Trivy IaC 설정 스캔 실행 |
| `.github/workflows/sast.yml` | `Trivy HIGH debt ratchet (blocking)` | *(none)* | Non-make: 렌더된 HIGH 결과를 줄어드는 #117 기준선과 비교 |
| `.github/workflows/sast.yml` | `Summarize Trivy reports` | *(none)* | Non-make: CRITICAL/HIGH JSON 보고서를 읽기 쉬운 로그 줄로 출력(`scripts/ci/trivy-json-summary.py`, 정보용, #31) |
| `.github/workflows/sast.yml` | `Upload Trivy config reports` | *(none)* | Non-make: 릴리스 증적용으로 `trivy-critical.json` + `trivy-high.json`을 아티팩트 `sast-trivy-config`(90일)로 업로드(#31) |
| `.github/workflows/sast.yml` | `Trivy secret scan (full repo)` | *(none)* | Non-make: aquasecurity/trivy-action으로 Trivy 시크릿 스캔 실행 |
| `.github/workflows/sast.yml` | `Summarize Trivy report` | *(none)* | Non-make: 시크릿 JSON 보고서를 읽기 쉬운 로그 줄로 출력(정보용, #31) |
| `.github/workflows/sast.yml` | `Upload Trivy secret report` | *(none)* | Non-make: 릴리스 증적용으로 `trivy-secrets.json`을 아티팩트 `sast-trivy-secrets`(90일)로 업로드(#31) |
| `.github/workflows/supply-chain.yml` | `Dependency update automation present` | *(none)* | Non-make: .github/dependabot.yml 파일 존재 정적 단언 |
| `.github/workflows/supply-chain.yml` | `Version single source of truth present` | *(none)* | Non-make: VERSIONS.md 파일 존재 정적 단언 |
| `.github/workflows/supply-chain.yml` | `No floating/missing image tags in Helm charts` | *(none)* | Non-make: allowlist 기반 뜬/누락 이미지 태그 인라인 셸 스캔 |
| `.github/workflows/supply-chain.yml` | `GitHub Actions are pinned to a commit SHA` | *(none)* | Non-make: 40자 git commit SHA 고정 인라인 셸 검증 |
| `.github/workflows/release.yml` | `Validate release tag name` | *(none)* | Non-make: 다른 작업 전에 엄격한 vMAJOR.MINOR.PATCH 태그명 정규식 검사(주입 방어) |
| `.github/workflows/release.yml` | `Verify tagged commit is on main` | *(none)* | Non-make: 태그 커밋이 main에서 도달 가능한지 git 조상 검사 |
| `.github/workflows/release.yml` | `Verify vulnerability scan checks passed for tagged commit` | *(none)* | Non-make: 태그 커밋에서 sast.yml Trivy 체크가 성공했는지 요구(fail-closed) |
| `.github/workflows/release.yml` | `Resolve previous release tag for license gate` | *(none)* | Non-make: LICENSE_BASE_REF로 쓸 직전 태그 확인 |
| `.github/workflows/release.yml` | `Download Trivy reports of the verified SAST run` | *(none)* | Non-make: gate가 검증한 바로 그 sast.yml 실행의 `sast-trivy-*` 아티팩트를 실행 id로 내려받음(#31) |
| `.github/workflows/release.yml` | `Check Trivy reports of the verified SAST run` | *(none)* | Non-make: `evidence_bundle.py check-sast`: 정확히 보고서 세 개 + 신원, sast.yml에서 차단하는 결과 없음, 신원이 태그 커밋(#31) |
| `.github/workflows/release.yml` | `Hand Trivy reports to the release job` | *(none)* | Non-make: 이 실행의 아티팩트 `release-sast-evidence`로 다시 올려 release 잡에 추가 권한이 필요 없게 함(#31) |
| `.github/workflows/release.yml` | `Download Trivy reports from the gate job` | *(none)* | Non-make: release 잡이 번들 빌드 전에 `release-sast-evidence`를 `sast-evidence/`로 내려받음(#31) |
| `.github/workflows/release.yml` | `shellcheck + helm lint` | `lint` | Makefile target |
| `.github/workflows/release.yml` | `helm template render + YAML syntax validation` | `validate` | Makefile target |
| `.github/workflows/release.yml` | `Build release evidence bundle` | `release-evidence` | Makefile target |
| `.github/workflows/release.yml` | `Verify release evidence bundle offline` | `release-evidence-verify` | Makefile target |
| `.github/workflows/release.yml` | `Attest build provenance` | *(none)* | Non-make: actions/attest-build-provenance로 SHA256SUMS 대상을 커밋/워크플로 실행에 증명 |
| `.github/workflows/release.yml` | `Verify provenance attestation` | *(none)* | Non-make: 게시 산출물별 gh attestation verify |
| `.github/workflows/release.yml` | `Publish GitHub release` | *(none)* | Non-make: 검증된 증적 파일로 gh release create |

### 릴리스 증적 (#100)

`vX.Y.Z` 태그를 push하면 [release.yml](../.github/workflows/release.yml)이 실행된다. `gate` 잡은 태그 커밋이
`main`에 있고, 해당 커밋의 `trivy-config`/`trivy-secrets` 체크가 성공했으며, `make lint`/`make validate`(직전 태그 대비
라이선스 게이트 포함)가 통과하지 않으면 실패하고 `release` 잡은 시작되지 않는다. `release` 잡은
`make release-evidence`로 `sbom.cdx.json`(CycloneDX 1.5: `VERSIONS.md` 컴포넌트와 렌더된 차트의 이미지 — 이미지 내부는
스캔하지 않으며 전이 패키지는 라이브 클러스터 대상 `scripts/generate-sbom.sh`가 담당), `release-license-inventory.{json,md}`, `platform-asset-inventory.{json,md}`(#42 선언 상태 자산 인벤토리 — `docs/platform-asset-inventory.md`와 같은 생성기 함수를 CI 고정 Helm v4.3.3으로 렌더; 소유자, EOL/지원 종료일, 보존 기간 데이터는 결정과 외부 데이터가 필요해 포함하지 않음), `sizing-report.{json,md}`(#40 선언된 requests/limits 리포트 — `scripts/generate_sizing_report.py`가 같은 Helm 렌더로 생성; 선언 상태 전용: 실측 사용량, 헤드룸 목표, 비용 없음), `certificate-inventory.{json,md}`(#47 인증서 인벤토리, `make validate` 게이트와 같은 생성 코드; 선언 상태 전용: Secret·인증서 데이터와 라이브 만료 정보 없음), `contracts.json`(#78: `contracts/` 아래 모든 계약 파일 — 데이터 계약, 각 `contracts/apis/<dir>/`의 선언된 API 계약, intake run-record 스키마 — 의 `path`, `kind`, `id`(ODCS `id`, API `info.title`, 스키마 `$id`), `version`(스키마는 버전 선언이 없어 `null`), 체크아웃 바이트의 SHA-256(깨끗한 체크아웃에서는 커밋된 바이트와 같음); `README.md`와 `observed-*.json` fixture는 계약이 아니므로 나열하지 않음; 심볼릭 링크, 그 밖의 파일, 읽을 수 없거나 분류할 수 없는 계약, 중복 id는 빌드를 실패시킴; 릴리스된 커밋에 어떤 버전이 있는지만 보여 주며 승인·시험 여부를 주장하지 않음),
저장소 `NOTICE`/`LICENSE`의 원본 복사본, `THIRD-PARTY-LICENSES`(`scripts/release/third_party_licenses.py`가 VERSIONS.md 라이선스 열과 `manager/package-lock.json`의 Manager npm 프로덕션 의존성으로 생성; 라이선스 전문이 아니라 식별자), #31 보안 결과(`trivy-critical.json`, `trivy-high.json`, `trivy-secrets.json`: gate가 태그 커밋에 대해 검증한 sast.yml push 실행의 Trivy JSON 보고서를 바이트 그대로 복사, 그리고 그 실행의 `run_id`, `run_attempt`, `head_sha`, `workflow`를 담은 `sast-identity.json`; gate가 기존 `actions: read`로 실행 id를 지정해 내려받고 같은 실행의 아티팩트로 release 잡에 넘긴다; 네 파일이 모두 있고, 각 보고서가 자기 스캔의 `ArtifactName`/`ArtifactType`(설정 스캔은 `rendered`/`filesystem`이고 `Results` 필수, 시크릿 스캔은 `.`/`repository` 또는 `filesystem`)을 가진 Trivy JSON `SchemaVersion` 2라서 파일을 맞바꿀 수 없고, CRITICAL 설정 오류·HIGH/CRITICAL 시크릿·`scripts/ci/check-trivy-high-ratchet.py` HIGH 래칫이 거부하는 결과가 없고, `head_sha`가 번들 커밋과 같지 않으면 빌드와 `verify`가 실패한다; 드라이런은 `tests/fixtures/release/sast/`의 결과 0건 픽스처 사용), `manifest.json`(스키마 v4: 버전, 커밋, `security_results`, GitHub Actions 실행을 담은 `build` — 저장소, 워크플로 ref, ref, sha, 실행 id, 실행 시도, 러너 OS/arch, 태그·커밋과 대조), `SHA256SUMS`를 만든다. SBOM은 `metadata.tools`, 실행 시도를 뺀 같은 빌드 신원(`beluga:build-*`), 다이제스트로 고정된 모든 이미지의 `beluga:image-digest`를 담는다. D-UPS-27(#103)부터는 모든 의존성 잠금 파일을 SHA-256으로 묶고(`lock-file:<경로>`: 격리 게이트가 스캔하는 파일과 `scripts/ci/bootstrap-upstream-images.yaml`, `VERSIONS.md`) 모든 `VERSIONS.md` 이미지 고정을 digest를 SHA-256 해시로 가진 컨테이너 구성요소로 나열한다(태그만 있는 이미지는 `beluga:image-pinning: tag-only`로 표시, 해시 없음). #666부터는 잠긴 업스트림 아티팩트가 선언한 모든 이미지(`scripts/ci/bootstrap-upstream-images.yaml`에서 `overridden_by` 항목 제외)도 컨테이너 구성요소 또는 기존 구성요소의 주석으로 나열하며, 이는 배포의 증거가 아니고 `verify`가 체크아웃과 대조한다. 라이선스/SBOM/빌드 신원 실패 시 번들이 만들어지기 전에 중단된다. 그래서 `make release-evidence`는 GitHub Actions 밖에서 실패하고, `make release-evidence-dryrun`은 `builder: local`로 빌드한다. `SHA256SUMS`를 포함한 번들의 모든 파일이 GitHub
빌드 provenance(`subject-path: dist/evidence/*`; digest -> 워크플로 실행 -> 커밋)로 증명되어 릴리스에 첨부된다. `make validate`는
`tests/test_release_evidence.py`(변조/누락/추가 파일/위조 manifest/게이트 실패 음성 테스트, 동봉 NOTICE/LICENSE 변조 포함)와 placeholder 식별자 dry-run
빌드+검증을 실행한다.

내려받은 릴리스의 오프라인 검증은 네트워크는 필요 없지만 이 저장소의 `scripts/` 체크아웃은 필요하다:
`python3 scripts/release/evidence_bundle.py verify <dir>`가 체크섬, manifest/SBOM 커밋 일치, 목록 외 파일 없음, 동봉된 `NOTICE`/`LICENSE`가 체크아웃과 바이트 단위로 동일한지, 자산 인벤토리의 형태가 맞고 Markdown이 JSON을 생성기로 렌더한 결과와 정확히 같으며 그 Markdown이 체크아웃의 커밋된 `docs/platform-asset-inventory.md`와 바이트 단위로 동일한지(재생성이 아니라 커밋된 문서와 대조한다: 재생성은 CI 고정 버전 Helm이 필요하고 다른 버전은 다르게 렌더할 수 있음. 낡은 인벤토리는 실패한다), `sizing-report.json`과 `sizing-report.md`가 체크아웃에서 재생성한 결과와 바이트 단위로 같은지(`--repo-root`의 `scripts/common/env.sh`, `Vagrantfile`, `gitops/charts` 사용; `helm` 필요; 낡거나 변조된 리포트는 실패하며 오류가 파일 이름을 밝힌다), `certificate-inventory.json`과 `certificate-inventory.md`도 같은 방식으로(`policies/certificate-inventory.yaml`, `policies/asset-lifecycle.yaml`도 읽음),
SBOM의 `VERSIONS.md` 컴포넌트 이름이 체크아웃의 `VERSIONS.md` 행과 같은지, SBOM의 잠금 파일 바인딩과 이미지 고정이 체크아웃에서 다시 계산한 결과와 같은지(D-UPS-27), `contracts.json`이 `contracts/`에서 재생성한 결과와 바이트 단위로 같은지(#78; 항목이 빠지거나 더해지거나 바뀌면 실패; `--dependency-root <dir>`는 `contracts/`, 잠금 파일, `images/flink/Dockerfile`, `configs/cluster.env`를 다른 트리에서 읽음), SBOM 구성요소 목록 전체가 체크아웃에서 다시 만든 것과 같은지(#666; 차트가 어떤 이미지를 렌더하는지만 다시 계산하지 않음), 매니페스트 빌드 신원이 태그·커밋의 `release.yml` GitHub Actions 실행으로 올바른지(`builder: local` 번들은 `--allow-local-build` 필요)와 SBOM의 `beluga:build-*` 속성과 같은지, `THIRD-PARTY-LICENSES`가 체크아웃에서 재생성한 결과와 같은지를 확인한다 — 따라서 릴리스 태그 체크아웃에서
실행해야 한다(`--repo-root <dir>`로 다른 체크아웃 지정). `--repo-root`는 데이터 입력만 바꾸고 검증기는 바꾸지 않는다:
`beluga-release-evidence/v1` 매니페스트 번들(v0.1.0, v0.2.0)은 그 태그 체크아웃의 `scripts/release/evidence_bundle.py`로 검증해야 한다.
현재 스크립트는 v4만 받아들이므로 `--repo-root`가 그 태그를 가리켜도 실패한다. `v2` 번들(#31 이전 릴리스, 보안 결과 없음)과 `v3` 번들(v0.3.0, 인증서 인벤토리 없음)도 마찬가지이므로 해당 릴리스 커밋에서 검증한다.
이는 번들 내부 일관성만 증명한다: 디렉터리 전체를 바꿀 수 있는 공격자는 `SHA256SUMS`도 바꿀 수 있다(체크섬과 형식이 맞게 자기 일관적으로 위조한 인벤토리도 체크아웃의 커밋된 `docs/platform-asset-inventory.md`와 다르지 않다면 `verify`를 통과하며, 릴리스와의 결합은 provenance만 보장한다). 진위는 네트워크가 있을 때 provenance로 확인한다: `SHA256SUMS`를 포함한 모든 릴리스 자산에 대해(D-UPS-27; `make validate`가 실행하는 `tests/test_release_evidence.py`가 `evidence_bundle.check_release_workflow()`를 호출해 이 형태를 지킴: 오프라인 검증·증명·증명 검증·게시 단계가 연속하고 게시가 마지막, 그 단계들에 `if`/`continue-on-error` 없음, 증명 `with`는 정확히 `subject-path: dist/evidence/*`, 검증 루프에 오류 억제 없음, `gh release create`가 정확히 `"$RELEASE_VERSION" dist/evidence/*`만 게시, 워크플로 어디에도 다른 릴리스 자산 쓰기 없음, 릴리스 잡에 잡 수준 `container:`·`services:`·bash가 아닌 `shell:`·로컬 또는 `docker://` 액션 없음, 잡·단계 키는 소문자만, (#31) 릴리스 잡의 `actions/download-artifact` 단계는 정확히 하나이고 `with`가 정확히 `name: release-sast-evidence` / `path: sast-evidence`(`run-id`·토큰 없음)이며 오프라인 검증보다 앞선 유일한 `make release-evidence` 단계보다 먼저 실행; `evidence_bundle.py check-workflow`는 같은 검사를 수동 실행. 의도적으로 난독화한 명령(`G=gh; $G release "up"load`, `eval`, base64)은 해석하지 않고 gate 잡의 로컬 액션과 bash가 아닌 단계는 검사하지 않는다; 이 한계는 수용했으며(#666) 통제는 `main`을 거치는 변경의 리뷰다. `same-run`은 릴리스가 이미 있을 때만 자산을 비교하기 때문이다([상세](upstream-artifact-verification-ko.md)). 검사는 의도적으로 엄격하다: 릴리스 잡 `env`의 새 키, 게시 뒤의 단계, 보호되는 네 단계의 `timeout-minutes`는 실패하므로 정당한 변경은 같은 PR에서 검사기도 고친다)
`gh attestation verify <file> --repo dasomel/beluga --signer-workflow dasomel/beluga/.github/workflows/release.yml
--source-ref refs/tags/<tag>`. 게시 단계 재실행은 `evidence_bundle.py same-run`이 기존 릴리스가 같은 워크플로 실행에서 나왔다고 확인할 때만(`manifest.json`의 `build.run_attempt`와 그 파일의 `SHA256SUMS` 줄 외에는 바이트 동일) 그 릴리스를 유지한다. 미포함: 라이브 클러스터 이미지 digest 대조 attestation, 태그 서명.

## OpenForge 상태 발행

[.github/workflows/openforge-status.yml](../.github/workflows/openforge-status.yml)은
`main`에서 CI가 성공하거나 수동 `workflow_dispatch` 실행 시
`.openforge/status.json`(`openforge-project-status/v1` 페이로드)을
`dasomel/openforge` 포트폴리오에 발행한다. 리포지토리 시크릿
`OPENFORGE_STATUS_TOKEN`(`dasomel/openforge`에 PR을 열 수 있는 범위가 좁은
토큰)이 필요하며, 시크릿이 없으면 `.openforge/status.json`만 검증하고 스킵
메시지를 남긴 뒤 실패 없이 종료한다. `.openforge/status.json`의 `revision`과
`evidence.commit`은 CI가 실제로 검증한 SHA여야 하며, 이후 커밋이나 미검증
커밋을 넣지 않는다. 워크플로우가 이를 강제한다 — `revision`은 실행의 SHA에서
도달 가능한(해당 커밋의 조상이거나 동일한) 검증된 커밋이어야 하며, 그렇지
않으면 잡이 실패한다.

## 환경 변수

- `configs/cluster.env` — 커밋된, 비밀이 아닌 클러스터 토폴로지(서브넷, 노드 IP,
  도메인 레지스트리). 토폴로지 변경은 직접 수정한다.
- `.env.example` — `scripts/common/env.sh`가 존중하는 선택적 셸 환경변수
  오버라이드(RAM 프로파일 오버라이드, `KUBECONFIG` 경로)의 정제된 템플릿.
  여기든 리포 어디든 실제 시크릿을 추가하지 않는다.
- 이 머신은 다수의 동시 Kubernetes 세션이 돈다. `beluga` 컨텍스트를 건드리기
  전 항상 격리된 kubeconfig를 만든다 — [AGENTS.md](../AGENTS.md) 참고.

## 시작 전에

순서대로 읽는다: [AGENTS.md](../AGENTS.md) ->
[README-ko.md](../README-ko.md) -> [VERSIONS.md](../VERSIONS.md) ->
[docs/mistakes-log.md](mistakes-log.md) -> `docs/superpowers/` 아래 관련
아키텍처/설계 문서 -> 구현하려는 이슈/스펙.

## Beluga Flink 이미지 (#361)

`images/flink/Dockerfile`은 VERSIONS.md의 커넥터 4개를 빌드 때 받아 단일 SHA-256
검사로 검증한다. 최종 사용자는 upstream UID 9999인 `flink`다.
`flink-image.yml`은 Manager Images와 동일한 SHA 핀·네이티브 amd64/arm64 runner·잡별
제한 시간을 사용한다. PR은 게시하지 않고 main만 플랫폼별 digest를 게시한다.
merge는 두 index와 SLSA/SPDX attestation을 보존·검증한 뒤
`ghcr.io/dasomel/beluga-flink:sha-<전체 커밋 SHA>` 및 차트에 고정할 index digest를 출력한다.

이 PR은 게시 준비만 한다. main 게시 후 별도 PR에서 VERSIONS.md와 두 Flink 차트를
index digest로 고정하고 런타임 다운로드를 제거한다. 그때 배포 자산 인벤토리와 upstream
Flink digest 기준선을 필요한 만큼 갱신한다. 비루트 lib 복사·emptyDir 및 라이브 SQL 데이터
흐름 검증이 필요하다. 현재 배포 자산 인벤토리는 유지하며, 실행 이미지 자동 발견 방식인
`scripts/generate-sbom.sh`와 렌더 매니페스트 Trivy 스캔에는 미배포 이미지를 추가하지 않는다.

## dbt Core 오프라인 CI (#95)

`make dbt-check`는 `scripts/ci/check-dbt-project.py`를 실행한다. Python 3.12에서
해시 고정 `requirements-dbt-ci.txt`(dbt Core·dbt-duckdb·dbt-trino)를 설치한다. 두 dbt
잠금 파일은 Linux 대상이라 환경 마커가 없어 의존성 게이트를 바꾸지 않는다(D-DBT-8).
DuckDB 정상 fixture 빌드, status 오류에 따른 Gold 건너뛰기, 성공·실패 노드별 실행 감사,
재실행 시 이전 행 보존, 감사 INSERT 오류에도 원래 테스트 실패 보존, 실제 Trino 어댑터의
오프라인 파싱을 검사한다. 클러스터 동작 증거는 아니며 `make validate`와 별도 CI 잡이다.
로컬 `DBT_BIN`과 문서 생성 방법·Phase B 범위는 [dbt/README](../dbt/README.md)를 참고한다.

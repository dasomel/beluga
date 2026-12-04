# 변경 이력 (Changelog)

[English](CHANGELOG.md) | 한국어

이 프로젝트의 주요 변경 사항을 이 파일에 기록한다.

형식은 [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/)를 기준으로 하며,
0.1.0부터 [Semantic Versioning](https://semver.org/lang/ko/)을 따른다. pre-1.0
단계에서는 `main`만 지원 대상이다. 버전은 개별 컴포넌트가 아니라 플랫폼 정의(IaC)를
가리킨다 — [RELEASING-ko.md](RELEASING-ko.md) 참고.

## [Unreleased]

### Security

- `cert-manager` 네임스페이스 default-deny(#125 T-011/T-015, D-NP-CM-1). `beluga-platform`의 `cert-manager-network-policy.yaml`(`certManager.enabled` 아래)이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `cert-manager`의 모든 ingress·egress를 막는다(sync-wave -2). 허용: `kube-dns`로 DNS; `platform-system` `app=victoria-metrics`에서 controller·cainjector·webhook의 9402; 세 파드 모두의 Kubernetes API를 위한 `CiliumNetworkPolicy` `cert-manager-kube-apiserver-egress`(`toEntities: kube-apiserver`, 6443/443, 기동 시 API 읽기 포함: `kube-system`의 리더 선출 Lease, 웹훅 서빙 CA Secret, cainjector의 첫 `caBundle` 주입); 어드미션 호출은 파드가 아니라 API 서버에서(그 노드의 `cilium_host` 주소: 그 노드의 웹훅에는 `host`/`kube-apiserver`, 워커의 웹훅에는 `remote-node`) 오므로 웹훅 어드미션 포트 10250을 `kube-apiserver`·`host`·`remote-node` 엔티티에만 여는 `CiliumNetworkPolicy` `cert-manager-webhook-apiserver-ingress`. default-deny를 포함한 전체가 새 값 `certManager.ciliumEntityPolicies`(기본 `true`; `false`면 cert-manager 정책을 렌더하지 않음) 아래 있다. 모든 발급자가 selfSigned나 CA라 DNS와 API 외 egress는 없다. 허용 목록은 변경 전 라이브 Hubble 흐름과 Cilium 아이덴티티에 대조했다(어드미션 흐름은 독립 리뷰가 서버 측 dry-run으로 라이브 관측, Hubble 2026-12-04). `cert-manager`는 `EXTRA_DEFAULT_DENY_BASELINE`에서 빠지고, 알림 네트워크 계약이 두 CNP와 VictoriaMetrics 전용 9402 규칙을 고정한다. 새 `tests/test_cert_manager_netpol.py`(렌더, `make validate`)와 `tests/43-cert-manager-netpol.sh`(라이브, 미실행: 먼저 deny 아래에서 Deployment 세 개를 재시작; 서버 측 dry-run으로 어드미션을 확인). 런북 `docs/runbooks/cert-manager-network-policy-ko.md`.
- `streaming` 네임스페이스 default-deny(#125 T-011/T-015, D-NP-STR-1). `03b-streaming-network-policy.yaml`이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `streaming`의 모든 ingress·egress를 막는다(sync-wave -2). 허용: `kube-dns`로 DNS; Kafka 노드는 9090을 서로와 Strimzi 클러스터 오퍼레이터에서만, 9091은 엔티티 오퍼레이터에서도, 8443은 클러스터 오퍼레이터에서만, 9092는 Debezium Connect, Flink JobManager/TaskManager, 브로커 자신(테스트와 `pipeline_e2e.py`가 브로커 안에서 돌리는 Kafka CLI)에서만, SCRAM TLS 포트는 clickstream-gen에서만 받고 양쪽 egress도 같은 포트로만; Connect 8083은 등록 훅과 자기 자신에서만, Connect egress는 `postgres-main` 5432로; Flink와 `flink-sql-submit` 훅의 egress는 Lakekeeper, SeaweedFS S3, Keycloak 8080(`lakekeeper.openfga.enabled`일 때)으로, Flink 오퍼레이터는 JobManager 8081로; 기존 `flink-cluster-ingress`는 sync-wave -3으로 옮긴다. Kubernetes API는 `CiliumNetworkPolicy` `toEntities: kube-apiserver` 4개(Strimzi 클러스터·엔티티 오퍼레이터는 새 `strimzi.ciliumEntityEgress`, Flink 클러스터·오퍼레이터는 `flink.ciliumEntityEgress`), clickstream-gen의 패키지 인덱스는 `clickstream-gen-package-index-egress`(`clickstreamGen.ciliumFqdnEgress`)로 허용하며 모두 기본 `true`다. 허용 목록은 변경 전에 라이브 Hubble 흐름과 대조했다. 잔여 위험: Strimzi가 생성하는 브로커 정책은 여전히 9092/9095에 모든 출발지를 허용한다. `streaming`은 NetworkPolicy 기준선과 동결 상한에서 빠진다. 새 `tests/42-streaming-netpol.sh`(라이브; 브로커 롤을 포함해 장기 실행 파드를 deny 아래에서 재시작해야 함)와 `tests/test_streaming_netpol.py`(렌더, `make validate`에 포함, 모든 렌더 파드·Flink SQL 파일·브로커 CLI 스크립트에서 Kafka 클라이언트 집합을 도출); 런북 `docs/runbooks/streaming-network-policy-ko.md`.
- `database` 네임스페이스 default-deny(#125 T-011/T-015, D-NP-DB-1). `02d-database-network-policy.yaml`이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `database`의 모든 ingress·egress를 막는다(sync-wave -2). 허용: `kube-dns`로 DNS; `postgres-main` 5432는 Airflow, Superset, Lakekeeper와 migrate 훅, OpenMetadata와 migration 훅(`openmetadata.enabled`일 때만), Keycloak, OpenFGA, Debezium Connect, `shop-seed`/`db-roles-setup` 훅에서만(shop-gen은 기존 `shop-gen-db-ingress` 유지); 5432/8000은 CNPG 오퍼레이터 네임스페이스 `cnpg-system`과 `postgres-main` 인스턴스 사이에서만; 9187은 VictoriaMetrics에서만; `postgres-main` egress는 SeaweedFS S3(Barman Cloud 플러그인 WAL 아카이브와 백업), OpenLDAP 389(`pg_hba` LDAP 로그인), 자기 인스턴스, 그리고 `CiliumNetworkPolicy` `postgres-main-kube-apiserver-egress`(`toEntities: kube-apiserver`, 새 값 `cnpg.ciliumEntityEgress`로 켜고 끔, 기본 `true`)를 통한 Kubernetes API만; 훅 Job은 `postgres-main` 5432만. 허용 목록은 변경 전 라이브 Hubble 흐름과 대조했다. `database`는 NetworkPolicy 베이스라인과 동결 상한에서 빠지고, 알림 네트워크 계약이 새 CiliumNetworkPolicy와 VM 전용 9187 규칙을 고정한다. 새 `tests/41-database-netpol.sh`(라이브; deny 아래에서 `postgres-main` 재시작 필요, 단일 인스턴스라 짧은 중단)와 `tests/test_database_netpol.py`(렌더, `make validate`에 포함, postgres-main Service를 가리키는 모든 렌더 파드에서 호출자 집합을 도출); 런북 `docs/runbooks/database-network-policy-ko.md`. 정적·렌더 검증만 했고 라이브 검증은 대기 중
- #565(analytics default-deny, D-NP-ANA-1/2/3) 리뷰 후속. 새 값 `superset.ciliumFqdnEgress`(기본 `true`, `airflow.ciliumEntityEgress`와 같은 방식)가 비 Cilium 클러스터용으로 `superset-package-index-egress` CiliumNetworkPolicy를 켜고 끈다. 끄면 Superset의 기동 시 패키지 설치가 deny에 막혀(`Init`에서 멈춤) 그런 클러스터에서 analytics default-deny는 사실상 지원되지 않으며, `tests/40-analytics-netpol.sh`는 계속 CNP를 요구한다(런북 참고). `tests/test_analytics_netpol.py`가 기본 렌더에 CNP가 있고 `false`가 그것만 제거함을 확인한다. 알림 네트워크 계약은 이미 그 CNP가 렌더될 때만 검증한다. `tests/40-analytics-netpol.sh`는 이제 `trino-worker` Deployment가 있으면 Trino 워커에서도 확인하고(코디네이터 discovery `trino:8080`, Lakekeeper, S3 도달; PostgreSQL 차단), 실행 중 DAG 파일을 읽기 전에 `airflow-webserver` 롤아웃을 기다려 롤아웃 중 옛 파드를 보지 않는다. `beluga-data` 기본 렌더는 주석 외 동일하다. 정적·로컬 docker 증거뿐이며 클러스터 변경 없음.
- D-CI-EGRESS-1 후속(#103): 태그 전용 `release.yml` 잡 두 개도 이제 이그레스를 차단하므로 모든 CI 잡이 Harden-Runner를 `egress-policy: block`으로 실행하고 `scripts/ci/harden-runner-baseline.yaml`은 비어 있다(SE-013 종료). 허용 목록은 지금까지 있었던 릴리스 실행 두 건, v0.1.0과 v0.2.0(둘 다 `audit`)의 Harden-Runner post-step 로그에서 가져왔다: `gate`는 GitHub, `get.helm.sh`, PyPI, npm과 ci.yml `validate`의 Docker Hub 집합(`make validate`가 이제 OPA 이미지를 pull하며, 두 릴리스 실행에는 없던 동작)을, `release`는 GitHub, `get.helm.sh`, PyPI, `token.actions.githubusercontent.com`, Sigstore Fulcio/Rekor/TUF, `tuf-repo.github.com`, `tmaproduction.blob.core.windows.net`(attestation 번들), `uploads.github.com`과 재실행 경로용 `release-assets.githubusercontent.com`을 받는다. shard마다 다른 OIDC 요청 호스트는 Harden-Runner의 암묵 `*.actions.githubusercontent.com`에 맡긴다. 호스트별 증거: `docs/upstream-artifact-verification-ko.md` 3.5절. 위험: 릴리스 실행은 드물어서 빠진 호스트는 다음 릴리스를 처음 실패시킨다; `RELEASING-ko.md` "릴리스 실행의 이그레스 차단"에 대응 절차를 적었다(수정 PR, 또는 그 잡을 베이스라인 항목과 함께 `audit`로 되돌리는 한 줄 revert, 그다음 다시 태그; 태그는 자기 커밋의 워크플로를 실행하므로 재실행만으로는 수정이 반영되지 않는다). G25 게이트와 테스트 25개가 통과하며, 문서의 `release.yml` 줄 앵커를 새 배치에 맞췄다. 증거: 릴리스 실행 로그(audit 모드)와 정적 게이트; block 모드는 다음 태그 실행에서만 검증된다.
- `analytics` 네임스페이스 default-deny(#125 T-011/T-015, D-NP-ANA-1/2). `08b-analytics-network-policy.yaml`이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `analytics`의 모든 ingress·egress를 막는다(sync-wave -2). 허용: `kube-dns`로 DNS; Trino 8443은 APISIX 게이트웨이, `manager-domain-api`, Superset, Airflow DAG 태스크 파드에서만, Trino 내부 HTTP 포트는 Trino 파드끼리만; Trino egress는 Lakekeeper, SeaweedFS S3, OPA 8181, OpenLDAP 389/636, Keycloak 8080(Lakekeeper OAuth2, `lakekeeper.openfga.enabled`일 때만), 게이트웨이 443(OIDC issuer `sso.<baseDomain>`, JWKS)으로만; Superset 8088은 게이트웨이와 대시보드 import Job에서만; Superset egress는 `postgres-main` 5432, Trino 8443, 게이트웨이 443, 그리고 기동 시 `install-authlib` 잠금 설치를 위한 `CiliumNetworkPolicy` `toFQDNs`(DNS 프록시 규칙 포함, shop-gen과 같은 형태)로 `pypi.org`/`files.pythonhosted.org` 443으로만(trino·psycopg2·authlib가 이미지에 없어 Airflow처럼 오프라인 설치가 불가능); import Job은 Superset으로만; DAG 태스크 파드는 Keycloak 8080과 Trino 8443으로만. 두 KubernetesPodOperator DAG가 이제 태스크 파드에 허용 규칙이 고르는 라벨 `app=airflow-trino-task`를 붙인다. `analytics`는 `networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES` 상한에서 빠졌고, 알림 네트워크 계약이 새 `CiliumNetworkPolicy`를 고정한다(D-ALERT-19). 렌더 테스트 `tests/test_analytics_netpol.py`(`make validate`), 라이브 테스트 `tests/40-analytics-netpol.sh`, 런북 `docs/runbooks/analytics-network-policy-ko.md`. 라이브 검증은 남아 있다(정적·렌더 증거만). Airflow 파드 템플릿이 DAG 소스 해시(`checksum/dags`, D-NP-ANA-3)를 단다: DAG 파일은 갱신되지 않는 subPath로 마운트되어, 재시작이 없으면 실행 중인 스케줄러가 선택 라벨 없는 태스크 파드를 띄우고 deny가 그 파드를 막는다. 따라서 이 변경은 Airflow를 한 번 재시작하며, `tests/40`이 실행 중인 DAG에 라벨이 있는지 확인한다.
- #560/#561 리뷰 후속(D-NP-ORCH-1/2, D-CI-EGRESS-1). `check-k8s-security-baseline.py`의 D5 egress preflight가 명령을 나누기 전에 셸 줄 이음을 합치므로, `pip install --no-index \` 다음 줄에 `--find-links <url>`이 오면 이제 온라인 설치로 본다(`tests/15-k8s-security-baseline-inventory.py`에 음성 케이스). 새 `make airflow-lock-offline`(`scripts/ci/check-airflow-offline-install.sh`)이 Airflow 기동의 잠금 설치를 고정 `airflow.image`에서 `--network none`, 사용자 50000으로 실행하고, 이미지에 없는 것이 필요하면 실패한다. CI는 `ci.yml` `validate`에서 돌린다(Docker Hub 호스트는 이미 허용됨). docker와 약 1GB pull이 필요해 `make validate`에는 넣지 않았다. 이미지 안의 설치 명령은 `check-dependency-integrity.py` `INSTALL_ALLOWLIST`의 첫 정확한 명령 항목이다(컨테이너 잠금 경로, 네트워크 없음; CI 의존성 설치가 아님). 로컬 실행: 145개 already satisfied, 2개 마커로 건너뜀; 핀을 하나 더한 잠금은 "No matching distribution found"로 실패한다. `tests/39-orchestration-netpol.sh`는 이제 `BASE_DOMAIN`(기본 `local.beluga.internal`)을 따르고, 라이브 `airflow` ApisixRoute 호스트가 다르면 경고만 한다. `docs/upstream-artifact-verification-ko.md` 3.5절의 Buildx 동작은 관측 v0.39.1로 기록한다; 고정하면 검증 없는 바이너리를 허용 호스트 두 개를 더 열어 내려받게 되므로 setup-buildx는 의도적으로 버전을 고정하지 않는다. 새 값 `airflow.ciliumEntityEgress`(기본 `true`, beluga-platform `observability.ciliumEntityEgress`와 같은 방식)가 비 Cilium 클러스터용으로 `airflow-kube-apiserver-egress` CiliumNetworkPolicy를 켜고 끈다(끄면 KubernetesPodOperator의 API 경로가 없다, 런북 참고). `docs/security-gates(-ko).md`의 G7 Makefile 앵커가 커버리지 게이트 줄을 가리키도록 고쳤다. 정적·로컬 docker 증거뿐이며, CI 스텝은 다음 CI 실행으로 증명된다. 클러스터 변경 없음.
- D-CI-EGRESS-1 후속(#103): block 모드의 초록 실행도 Harden-Runner post-step에 비치명적 `domain not allowed` 차단을 남겼다. 모든 워크플로의 최신 초록 `main` 실행을 읽고 최소 권한으로 각 차단을 정리했다: `tuf-repo-cdn.sigstore.dev:443`은 Manager/dbt/Flink 이미지의 `build`, `publish`, `merge` 잡에만 허용한다(Buildx v0.39 기본 빌드 정책이 Docker 서명 `moby/buildkit`·`docker/dockerfile` 이미지를 Sigstore로 검증하며, 막히면 바이너리 내장 신뢰 루트로 대체한다); SAST의 trivy 잡은 `check.trivy.dev`를 허용하는 대신 `TRIVY_SKIP_VERSION_CHECK`, `TRIVY_DISABLE_TELEMETRY`를 설정한다; Manager CI의 CycloneDX SBOM 스텝은 `npm_config_ignore_scripts=true`로 실행되어 선택 의존성 `libxmljs2`가 더 이상 `release-assets.githubusercontent.com`, `nodejs.org`에 접근하지 않는다; `App.auth.test.tsx`는 거부하는 `fetch`를 스텁해 어떤 테스트도 `api.test`를 조회하지 않는다. 러너 플랫폼 차단(`md-hdd-*.blob.storage.azure.net`, Azure VM 에이전트)은 예상된 잡음으로 차단 상태로 둔다. 증거: CI 실행 로그와 정적 G25 게이트이며, 변경은 다음 실행으로 증명된다. `docs/upstream-artifact-verification-ko.md` 3.5절에 기록.
- `orchestration` 네임스페이스 default-deny(#125 T-011/T-015, D-NP-ORCH-1/2). `07b-orchestration-network-policy.yaml`이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `orchestration`의 모든 ingress·egress를 막는다(sync-wave -2). 허용: `kube-dns`로 DNS, APISIX 게이트웨이에서만 Airflow 8080으로 ingress, Airflow에서 `postgres-main` 5432, 게이트웨이 443(Keycloak은 `sso.<baseDomain>`, 즉 Lakekeeper와 같은 헤어핀으로 닿는다), 원격 로그가 켜졌을 때 SeaweedFS S3로만 egress, KubernetesPodOperator용 `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`. `analytics`의 DAG 태스크 파드는 지금처럼 Keycloak과 Trino를 직접 부른다. Airflow 기동은 이제 잠금 파일을 `--no-index`로 설치한다. 고정된 패키지가 모두 고정 이미지에 이미 있으므로(로컬 `--network none` 실행: 145개 already satisfied, 종료코드 0) PyPI 허용이 필요 없고, pip가 인덱스로 자기 버전 확인을 시도하지도 않는다. D5 egress preflight와 외부 엔드포인트 인벤토리는 (find-links 없는) `--no-index` 설치를 오프라인으로 본다. `orchestration`은 `networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES` 상한에서 빠졌고, `check-k8s-security-baseline.py`는 default-deny 없는 네임스페이스 7/11, `--strict` 갭 9개를 보고한다(이전 8/11, 10개). 새 오프라인 테스트 `tests/test_orchestration_netpol.py`(`make validate`), 라이브 테스트 `tests/39-orchestration-netpol.sh`(`make test`), 런북 `docs/runbooks/orchestration-network-policy-ko.md`. 정적·렌더 증거뿐이며 라이브 클러스터에는 아직 적용하지 않았다. 롤백: 커밋을 revert하고 ArgoCD가 동기화하게 한다.
- 보안 예외 등록부(#125 T-017): `docs/security-exceptions.md`(+ `-ko.md`)가 보안 기준선에서 N/A로 표시한 통제(서비스 메시 mTLS/인가, SELinux, 공개/비공개 게이트웨이 분리)와 수용되었거나 아직 `Draft`인 Change Package가 제안한 예외(호스트 OS 방화벽, `kube-system`/`metallb-system` Pod Security, `argocd`/`cnpg-system` 라벨 갭, SeaweedFS `sync-data-dir` root init, `streaming`의 `warn=baseline`, G7/G6 default-deny baseline, `release.yml` CI 이그레스 audit 잡, Kafka 평문 리스너)를 한곳에 기록한다. 항목 14개이며 각각 범위, 근거, 보완 통제, 소유자, 만료 또는 재검토 트리거, 증거, 상태를 갖는다. 다른 예외 저장소는 복사하지 않고 색인한다. 호스트 방화벽의 2027-03-31 만료와 소유자 @dasomel, 게이트웨이 분리 재검토 날짜는 여전히 소유자 확인 대기다. 작성 중 Kakao 프로파일의 공개 NLB가 게이트웨이 분리 N/A의 재검토 트리거에 이미 해당함을 확인해, 그 N/A는 Vagrant에만 성립한다고 기록했다. 문서만 바뀐다: baseline이나 예외 파일은 그대로이고, 등록부를 검사하는 것은 없다(증거 맵 C18은 `gap` 유지, 증거 칸이 등록부를 가리킴). `docs/security-gates(-ko).md`가 등록부를 링크하고 "예외 상태와 만료가 감사 가능함"을 `부분`으로 바꾸며, D-KTLS-3 이후 강제되는 `owner`/`review_by`를 가진 Kafka 리스너 행을 바로잡는다. #125 작업 목록의 `T-017`은 partial이다.
- D-CI-EGRESS-1 후속(#103): main 전용 잡의 첫 block 모드 실행(Manager Images publish, 4ee00b8)에서 Docker Hub blob이 정적 목록에 없던 CDN 호스트 `docker-images-prod.s3.dualstack.us-east-1.amazonaws.com`로 제공되어 차단됐다. Docker Hub에서 이미지를 받는 모든 잡(CI `validate`, dbt/flink/manager 이미지 build·publish·merge 잡)에 R2 호스트와 함께 추가했다. `docs/security-gates(-ko).md`의 G25 Makefile 앵커도 바로잡았다. 이 PR의 block 모드 CI와 머지 뒤 main publish 실행으로 검증한다.
- Airflow와 Superset이 Pod Security `restricted` 표준을 충족한다(#125 T-012). `airflow-webserver`(orchestration)와 `superset`(analytics)은 이제 파드 수준에서 `runAsNonRoot: true`, 이미지 자체의 사용자(`airflow` 50000:50000, `superset` 1000:1000), 같은 값의 `fsGroup`, `seccompProfile: RuntimeDefault`를 지정해 모든 컨테이너와 init 컨테이너가 이를 상속한다. 이들은 이미 모두 `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, 읽기 전용 루트를 갖고 있었다. Superset의 `install-authlib` init 컨테이너는 더 이상 UID 0으로 돌지 않고 모든 capability를 버린다. 바뀌지 않은 `uv pip install --require-hashes --no-deps --target /pylibs`는 `/pylibs`와 `/tmp` emptyDir에만 쓰므로 root는 처음부터 필요하지 않았다. Airflow의 프로세스 그룹은 이미지의 0에서 50000으로 바뀐다. Airflow가 쓰는 경로는 모두 emptyDir 안이다. Airflow KubernetesPodOperator 파드 두 개(`dbt_shop_medallion`, `iceberg_table_maintenance`, `analytics`에서 실행)는 이제 beluga-dbt 이미지의 `dbt` 사용자(10001, `RuntimeDefault`)로 파드 securityContext를, 권한 상승 없음·capability 전부 제거로 컨테이너 securityContext를 넘긴다. 명령, 포트, probe, env, ephemeral-storage 한도, checksum 어노테이션은 그대로다. `check-k8s-security-baseline.py`는 두 워크로드를 런타임 ratchet에서 뺐고(이들에 새 갭이 생기면 실패) 명시적 `runAsUser: 0`도 보고한다. 이 갭은 의도된 SeaweedFS `sync-data-dir` init만 갖는다: 갭 있는 워크로드 2/39(이전 4/39), `--strict` 갭 10개(이전 12개). 동기화 시 두 Deployment가 한 번 롤링된다. 정적·로컬 검증만 했다: 모든 프로파일 렌더, ratchet, 단위 테스트, `make validate`, 고정 이미지를 해당 UID·읽기 전용 루트·capability 없음으로 돌린 로컬 docker 실행(Superset init, 마이그레이션, `/health`; Airflow init, pylock 설치, 마이그레이션, 네 프로세스 healthy, probe DAG 실행 `success`). 라이브 롤아웃은 하지 않았다.
- Pod Security Admission 1단계(#125 T-010): 차트가 선언하는 Namespace 10개에 `pod-security.kubernetes.io/audit: restricted`와 `pod-security.kubernetes.io/warn` 수준을 붙였고 `enforce` 라벨은 없어 거부되는 파드는 없다. `warn`은 각 네임스페이스가 앞으로 enforce할 수준이다. `storage`(D-FSYNC-4 `sync-data-dir` init가 설계상 root로 실행)와 `streaming`(Strimzi Kafka와 Flink JobManager/TaskManager 파드를 오퍼레이터가 securityContext 선언 없이 렌더)은 `baseline`, `platform-system`, `iam`, `cert-manager`, `database`, `lakehouse`, `analytics`, `orchestration`, `governance`는 `restricted`다. 라벨을 붙이지 않은 것: `kube-system`, `metallb-system`(설계상 호스트 네트워크와 capability 필요), 부트스트랩 소유의 `argocd`, `cnpg-system`. `airflow-webserver`, `superset`(`runAsNonRoot` 없음, T-012)과 OpenMetadata를 켠 경우 `openmetadata`, `opensearch`, `openmetadata-migration`에는 경고가 예상된다. k3s의 API 감사 로그가 꺼져 있어 `audit`는 켜기 전까지 아무것도 기록하지 않는다. `check-k8s-security-baseline.py`(G6)는 이제 차트 Namespace의 Pod Security 라벨이 고정된 수준과 다르거나, `enforce` 라벨이 나타나거나, 렌더된 파드 템플릿(모든 프로파일, FlinkDeployment 파드 템플릿 포함)이 Pod Security `baseline` 표준(`Unconfined` seccomp·AppArmor 포함)을 어기면 실패한다. 오프라인 테스트 `tests/15-k8s-security-baseline-inventory.py`가 이제 `make validate`에서 돈다. 프로파일 렌더가 LimitRange 게이트도 실행하는 탓에 한 케이스가 `main`에서 실패하고 있었다. 예방 조치로 `01-argocd-bootstrap.sh`(두 네임스페이스 루프)와 `ensure_infra_namespace`는 이제 Namespace가 없을 때만 만들고, 차트가 라벨을 붙인 Namespace 위에 맨 Namespace를 다시 apply하지 않는다(`tests/test_bootstrap_namespace_labels.py`). 차트는 server-side로 동기화하므로 라벨 손실은 관측되지 않았고 예상되지도 않는다. 동기화는 Namespace 라벨만 바꾸며 파드 재시작은 없다. 정적 검증만 했다: 렌더, 단위 테스트, `make lint`, `make validate`. 라벨과 경고는 라이브로 확인하지 않았다. `docs/change/125-k8s-security-baseline/TASKS.md`에 모든 작업·요구 사항·수용 시나리오의 날짜별 상태를 기록했다.
- D-CI-EGRESS-1 (#103): CI 잡이 이제 잡별 허용 목록 밖의 이그레스를 차단한다. `release.yml`을 제외한 모든 `step-security/harden-runner` 스텝(워크플로 11개, 잡 24개)을 `egress-policy: audit`에서 `host:port` 형식 `allowed-endpoints` 목록을 가진 `block`으로 바꿨고, Harden-Runner가 없던 `cleanup-merged-branch.yml`과 `openforge-status.yml`도 이제 block 모드로 시작한다(차단 잡 총 26개). 목록은 각 잡의 스텝, 잡이 실행하는 Makefile 타깃·스크립트, 빌드하는 Dockerfile을 읽어 정적으로 도출했다(GitHub, PyPI, npm, get.helm.sh, Docker Hub, GHCR, Maven Central, Trivy 체크용 `mirror.gcr.io`, Trivy 설치용 GitHub 릴리스 에셋, dependency review용 OpenSSF Scorecard/deps.dev). StepSecurity 잡별 베이스라인은 쓸 수 없었다. 아티팩트·캐시 트래픽은 Harden-Runner의 암묵 GitHub 엔드포인트에 의존한다. 태그 전용 `release.yml` 잡 두 개는 `audit`를 유지하되 Harden-Runner를 첫 스텝으로 옮겼고, 새 리뷰 대상 베이스라인 `scripts/ci/harden-runner-baseline.yaml`에 올렸다. 새 게이트 `scripts/ci/check-harden-runner-policy.py`(`make validate`, G25, 통제 C22)는 모든 잡이 SHA 고정 Harden-Runner를 block 모드와 비어 있지 않고 중복 없는 `host:port` 목록으로 시작하는지 확인하고, 모든 와일드카드 엔드포인트, 조건부(`if:`/`continue-on-error:`) Harden-Runner 스텝, 잡 수준 `container:`를 거부하며, stale이거나 reason 없는 베이스라인 항목에서 실패한다. `tests/test_harden_runner_policy.py`는 25개 케이스로, 베이스라인 없는 audit, allowed-endpoints 누락, 와일드카드, 조건부 Harden-Runner, container 잡, 첫 스텝이 아닌 Harden-Runner의 음성 픽스처를 포함한다. 검증: 체커와 테스트 통과, 워크플로 14개 모두 PyYAML 파싱 통과, `node:22-bookworm` 컨테이너에서 `make validate` 통과(`tests/test_trino_opa_policy.py`는 Docker가 필요해 건너뜀). 라이브: PR의 첫 block 모드 CI 실행이 정적 도출에서 빠진 두 가지를 막았다(`validate`의 OPA 이미지용 Docker Hub, `dbt`와 dbt 이미지 빌드의 dbt-core 파서 휠용 GitHub 릴리스 에셋). 추가한 뒤 PR이 실행하는 모든 잡이 block 모드로 통과했다(dbt, lint, validate, docs-check, supply-chain, Trivy, manager-ci, dbt/flink/manager 이미지 빌드, compose smoke). PR에서 실행되지 않은 것: manager-ci dependency-review 스텝(lockfile 변경이 없어 건너뜀), publish/merge 잡(main 전용), `research-evidence*.yml`, `cleanup-merged-branch.yml`, `openforge-status.yml`. 남은 우회 경로: 허용된 호스트로 데이터가 나갈 수 있고, root 권한 스텝(`disable-sudo` 미설정)은 러너의 방화벽이나 DNS를 바꿀 수 있다.
- D-UPS-10 (#103): 이전에 태그만 있던 차트 이미지 저장소 18개 모두 `tag@sha256` OCI index digest로 고정했다. 2026-12-03 HTTPS로 18개 digest를 각각 두 번 조회했고 `linux/amd64`, `linux/arm64`를 확인했다. etcd는 registry.k8s.io 리다이렉트를 따라간 응답이 HTTP 200이며 digest는 `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39`다. 읽기 전용 라이브 비교에서 새로 고정한 다른 17개 저장소는 실행 중 파드 digest와 일치했다. 유일한 예외인 이동 태그 `python:3.12-slim`은 이전 digest `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`로 실행 중이며, 현재 핀 `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`은 롤아웃 시 더 최신 3.12 패치 이미지를 가져온다. 동기화 시 인스턴스가 하나인 `postgres-main`과 `manager-db`가 각각 잠시 재시작되어 Keycloak, OpenFGA, Lakekeeper, Airflow, Superset, OpenMetadata, Manager에 영향을 준다. FlinkDeployment 초기화 컨테이너 이미지 변경은 오퍼레이터 조정과 JobManager 재시작을 유발한다. Kafka CR에는 이미지 필드가 없어 Strimzi Kafka 브로커는 재시작하지 않는다. 변경된 Job 18개 모두 `BeforeHookCreation`을 쓰는 Sync hook이다. 롤아웃은 수행하거나 검증하지 않았다.

### Added

- Airflow 원격 태스크 로그를 SeaweedFS S3로 보낸다(D-AIRFLOW-RLOG-1, #408). 태스크 로그가 파드 emptyDir에만 있어(`/clean-logs` 3일 보존) 단일 LocalExecutor 파드가 퇴거되거나 재시작되면 사라졌다. `airflow.remoteLogging`(Vagrant, full, Kakao 모든 프로필에서 켜짐)이 `[logging] remote_logging`, `remote_base_log_folder=s3://airflow-logs/logs`, `remote_log_conn_id=beluga_s3_logs`를 설정한다. 컨테이너가 기동 시 새 부트스트랩 소유 Secret `orchestration/airflow-s3-log-credential`로 `aws` 연결(`endpoint_url` `http://seaweedfs-s3.storage.svc.cluster.local:8333`, path style)을 조립하므로 키는 렌더되거나 출력되지 않는다. 새 SeaweedFS identity `airflow-log-service`는 `airflow-logs`에만 `Read`/`Write`/`List`를 갖는다. 버킷은 기존 버킷 훅이 만들고(provisioner에 `Admin:airflow-logs` 추가, D-BCP-2와 같은 방식) `seaweedfs-data-plane-restrict`는 `orchestration/app=airflow`를 S3 포트로만 받는다. 로컬 로그와 `/clean-logs`는 실행 중 태스크용으로 그대로 두며, provider가 업로드 뒤 로컬 파일을 비운다. 원격 객체는 정리하지 않는다(버킷 lifecycle이 아직 없음, 후속으로 문서화). 기존 클러스터는 동기화 전에 `01-argocd-bootstrap.sh --airflow-log-secrets-only`(새 플래그)를 실행한다. 동기화는 SeaweedFS와 Airflow를 한 번씩 재시작한다. 키가 없어도 SeaweedFS는 시작한다(키 optional, 이 identity에만 쓸 수 없는 무작위 키). 추가: 프로브 DAG `beluga_remote_log_probe`, `tests/38-airflow-remote-logging.sh`(라이브), `tests/test_airflow_remote_logging.py`(렌더, 모든 프로필). `tests/09`는 provisioner의 `Admin:beluga-manager-db-backups`, `Admin:airflow-logs`도 허용한다. 런북: `docs/runbooks/airflow-remote-logging-ko.md`. 정적 검증만 했다: 렌더·단위 테스트와, 고정된 Airflow 3.3.0 이미지(amazon provider 9.31.0)가 렌더된 identities로 띄운 로컬 SeaweedFS 4.41에 로그를 올리고 이어 붙이고 읽는 것으로 확인했다. 라이브 적용·검증은 오케스트레이터가 한다.
- `docs/ephemeral-storage-bounds.md`에 `emptydirfs.limit` 퇴거 라이브 확인을 기록했다(#408, 2026-12-03): `worker-3`에서 emptyDir `sizeLimit` 16Mi에 48Mi를 쓴 파드가 퇴거됐고, `KubeletPodEvictions`가 `eviction_signal=emptydirfs.limit`로 발생했으며, Beluga Manager 포털이 firing으로 저장했다. 대응하던 "라이브 확인 필요" 항목은 지웠다. 라이브 증거이며 테스트 네임스페이스는 이후 삭제했다.

- D-UPS-11 (#103): 릴리스 CycloneDX SBOM에 업스트림 아티팩트 잠금, SHA-256으로 고정된 Flink jar 4개, 전체 런타임 Python 잠금 패키지와 해시된 CI requirements를 포함한다. 각 컴포넌트에 release/runtime/CI 범위와 출처를 기록하고 Python 패키지에는 결정적 PyPI purl을 넣는다. 오프라인 fixture 테스트는 잘못된 잠금, 누락된 해시와 충돌하는 jar 해시 레코드를 다룬다. 업스트림 잠금은 게이트의 `load_lock`으로 파싱한다. python:3.12 컨테이너에서 `tests/test_release_evidence.py`가 통과했고 전체 생성 결과 컴포넌트 265개(VERSIONS.md 41행, 차트 이미지 23개, 릴리스 아티팩트 24개 = 잠금 20항목 + jar 4개, 런타임 Python 패키지 176개, CI 패키지 1개)였다. 실제 릴리스는 만들지 않았다.

- Helm 차트 아카이브 잠금(D-UPS-9, #103): Cilium 1.20.0, MetalLB 0.16.1, Flink Kubernetes Operator 1.15.0을 정확한 URL과 로컬 재계산 SHA-256으로 `fetch_verified`에서 받고 로컬 `.tgz` 파일로 설치한다. 업스트림 아티팩트 게이트는 논리 줄을 셸 토큰으로 파싱해 저장소 추가, 차트 pull/fetch, `--repo`, HTTP(S)/OCI 및 `repo/chart` 참조를 거부하고 버전이 포함된 검증 아카이브와 명시적 상대 경로 또는 `${BELUGA_ROOT}` 로컬 차트 경로만 허용한다. 또한 Helm 바이너리를 언급하는 모든 비주석 셸 줄(공백·따옴표·백슬래시를 지운 뒤에도)은 리뷰된 `HELM_LINES` 항목과 정확히 일치해야 하고 쓰이지 않는 항목은 실패하므로, 새로 생기거나 바뀐 Helm 줄은 리뷰 없이 머지될 수 없다. 의도적 은닉은 독립 리뷰 게이트가 담당한다. 핀 게이트도 HTTP(S) 차트 URL을 원격 참조로 분류한다. 고정 아카이브의 `upgrade --install`은 재시도할 수 있으므로 Flink 설치의 실패 은폐 `|| true`를 제거했다. archive 해시는 차트 index digest와 일치했고 Apache는 Flink용 `.sha512`와 `.asc`도 게시한다. `bash -n`, (사용 가능하면) shellcheck, 아티팩트 게이트 및 자체 테스트, `helm template`로 정적 검증하며 클러스터 설치는 하지 않았다.

- 경보 인테이크 후속(D-MALERT-1..4): 라벨·주석 map이나 값이 너무 크면 경보마다 결정적으로 축약하고 `annotations.beluga_truncated`를 설정한다. 유효한 batch의 나머지 경보는 유지하며 fingerprint/`startsAt` 멱등 키는 바뀌지 않는다. `tests/31-alerting-pipeline.sh`는 포털이 켜진 경우 DB의 Watchdog 하트비트가 30분 이내인지도 확인한다(Manager 자체 stale 기준. Watchdog은 약 15분마다 다시 보내진다). 경보·하트비트 조회는 이벤트와 동일하게 로그인 사용자 누구나 읽으며 역할은 바뀌지 않았다. `make verify`, AlertStore Postgres 통합 테스트, `bash -n tests/31-alerting-pipeline.sh`는 통과했다. `npm test`는 1,457개 통과했고, 하나의 실패는 알려진 Node 26 로케일 기대값(`web/src/i18n/format.test.ts`)이다. 라이브: Vagrant 랩에서 새 검사를 포함한 `tests/31`이 통과한다.

- Alertmanager에 내부 포털 수신자 Beluga Manager를 추가했다(D-ALERT-34, D-MALERT-1..4. 소유자 결정 2026-12-03). Manager는 `POST /api/v1/alerts/alertmanager`에서 Alertmanager webhook v4를 자체 bearer 토큰(부트스트랩 Secret `alertmanager-portal-receiver`, 요청마다 읽음, 게이트웨이 경로 없음: 프록시를 거친 요청은 404), 1 MiB 제한, 스키마 검증으로 받고 fingerprint·시작 시각 기준으로 manager-db에 멱등 저장한다(마이그레이션 `0002_alerts.sql`, 30일 정리). `Watchdog`은 하트비트로 보관한다. 로그인한 사용자는 `GET /api/v1/alerts`, `/api/v1/alerts/heartbeat`와 새 콘솔 **플랫폼 경보** 화면(한국어·영어)으로 본다. 권한은 넓히지 않았다. 차트는 수신자 `manager-portal`(Watchdog은 10분마다 포털로만, 나머지는 `continue: true`로 포털에 보내 D-ALERT-32 수신자도 그대로 동작), `manager-domain-api:8787`만 허용하는 Alertmanager 송신, 수신 정책 `manager-alert-intake-ingress`를 추가한다. `observability.alertmanager.portal.enabled`는 `false`로 배포한다: 고정된 Manager 이미지에 인테이크가 없으므로, 후속 Manager 이미지 고정 PR이 `01-argocd-bootstrap.sh --alert-receiver-secrets-only`(새 플래그, 전체 부트스트랩도 Secret을 만든다) 실행 뒤에 켠다. 이번 동기화에서는 `manager-db-migrate` 훅 Job만 다시 돈다(새 테이블 2개). 파드 재시작은 없다. 켜면 `tests/31`이 라우팅·웹훅 전달 카운터·Manager 인테이크를 확인한다. 런북: `docs/runbooks/alertmanager-portal-receiver-ko.md`. 단위·Postgres 통합·렌더 테스트와 고정 Alertmanager로의 로컬 전달 실행으로 확인했으며 라이브 전달은 아직 없다.
- 노드 밖 백업 사본 후속(D-ALERT-33, #5). 멈춘 `filer.sync` 팔로워는 재시작 없이 영원히 재시도해서 아무도 알아채지 못했다. 이제 팔로워 컨테이너마다(따라가는 버킷마다 하나, manager-db 추가 경로 포함) 자기 포트(`-metricsPort` 9327 + i)로 `SeaweedFS_filerSync_sync_offset`을 노출하고, VictoriaMetrics가 컨테이너마다 `backup_path` 라벨이 붙은 타깃 하나씩 수집하며(job `seaweedfs-backup-sync`, `observability.seaweedfsBackupSync.paths`는 같은 경로를 나열해야 한다, 토글 `observability.seaweedfsBackupSync.enabled`는 `seaweedfs.backupCopy.enabled`와 같아야 한다), `BackupCopySyncStalled`(warning)가 경로별로 지연 15분 초과 10분 지속 또는 오프셋 미보고 시 울린다. 규칙 23개, scrape job 14개. 발화는 라이브로 확인하지 않았다. `tests/35`는 이제 빈 다운로드(pipefail, 빈 입력 MD5)와 `postgres-main` 파드가 없을 때 실패하고, 버킷·서버별로 양쪽에 모두 있는 가장 오래된 베이스 백업을 한 번 재시도와 함께 비교해 진행 중인 보존 삭제를 거짓 실패로 보지 않는다. 사본에서 복원 절차에 죽은 노드의 `local-path` PVC를 먼저 지우고, 일부만 살아 있는 주를 건드리기 전에 팔로워를 멈추라는 내용(삭제가 전파된다)을 더했다. 동기화 시 VictoriaMetrics 파드가 재시작된다(scrape 설정 체크섬). 문서: Kakao README에 `HEAD`를 자동 동기화하는 클러스터의 #530 사전 단계를, Barman 플러그인 런북에 manager-db 백업을 다시 켜려면 새 대상이나 비운 접두사가 필요하다는 내용을 더했다.
- PostgreSQL 백업의 노드 밖 사본(D-DR-2, #5 D4, 2026-12-01 소유자 결정). 백업이 `postgres-main`과 같은 노드의 SeaweedFS에 있어 노드나 디스크 하나를 잃으면 데이터베이스와 모든 복구 지점을 함께 잃었다. 이제 `beluga-data`가 작은 두 번째 SeaweedFS(`storage/seaweedfs-backup-copy`, filer만, S3 게이트웨이 없음, 5Gi)를 주 SeaweedFS와 모든 `postgres-main` 파드가 없는 노드, 컨트롤 플레인 밖에 반드시 두고, `/buckets/beluga-postgres-backups`만 따르는 `weed filer.sync -isActivePassive` 팔로워(`seaweedfs-backup-sync`) 하나를 실행한다. 이미 고정된 SeaweedFS 이미지를 쓰며 S3 자격증명은 쓰지 않는다. NetworkPolicy는 팔로워에게 두 filer의 HTTP/gRPC 포트만 연다. 삭제는 주를 따르므로 클러스터 안의 두 번째 장애 도메인이지 삭제 보호나 클러스터 밖 백업이 아니다. `tests/35-postgres-backup-copy-verify.sh`(라이브, 읽기 전용)는 배치, 자리 잡은 모든 오브젝트의 크기·MD5 일치, 베이스 백업 파일이 양쪽에서 같게 스트리밍되는지를 확인하고, `tests/test_seaweedfs_backup_copy.py`는 렌더를 확인한다. 토글 `seaweedfs.backupCopy.enabled`(단일 노드 실습은 `false`). D-FSYNC-4 init 컨테이너는 공유 템플릿으로 옮겼고 주 SeaweedFS 렌더는 바뀌지 않았다. 동기화 전에는 라이브가 아니며, 사본에서의 복원은 문서화만 하고 실행하지 않았다(T10, `docs/ha-dr-objectives-ko.md` 2.5).
- CloudNativePG Barman Cloud Plugin v0.16.0과 `manager-db` 백업(D-BCP-1, D-BCP-2, #5, 오너 승인 2026-12-01). 부트스트랩이 CNPG 롤아웃 뒤 `cnpg-system`에 플러그인을 설치한다. 업스트림 매니페스트는 SHA-256으로 고정하고 두 이미지는 digest로 고정한다(`scripts/gitops/barman-cloud-plugin/`). 기존 클러스터는 동기화 전에 `scripts/gitops/install-barman-cloud-plugin.sh`와 `01-argocd-bootstrap.sh --manager-db-secrets-only`를 실행한다. `manager-db`는 `ObjectStore`, WAL 아카이버로서의 플러그인, 매일 02:30 `ScheduledBackup`(보존 30일)을 갖고, 그 버킷에만 권한이 있는 전용 SeaweedFS identity로 새 버킷 `beluga-manager-db-backups`에 백업한다. 파드는 SeaweedFS S3 포트에만 닿을 수 있다. 노드 밖 백업 사본(D-DR-2)은 follower 파드의 두 번째 `weed filer.sync` 컨테이너로 `beluga-manager-db-backups`도 따라가고(`seaweedfs.backupCopy.extraPaths`, D-BCP-4), `tests/35`는 따라가는 모든 버킷을 비교한다. 동기화는 primary SeaweedFS 파드, follower 파드, `manager-db` 파드를 한 번씩 재시작한다. `postgres-main`은 별도 변경 전까지 deprecated in-tree Barman Cloud를 유지한다. 절차(같은 대상과 서버 이름, 원자적 변경 한 번, 훈련을 플러그인 복구로 전환)는 `docs/runbooks/cnpg-barman-cloud-plugin-ko.md`에 있다(D-BCP-3). 라이브 미반영: 렌더 테스트와 server-side dry run으로만 검증했다.
- PII 분류를 레지스트리와 집행 정책 사이에서 교차 검증한다(D-PII-1, #8). `policies/resources.yaml` 리소스의 분류나 `sensitiveColumns`가 `policies/data-standards.yaml`과 다르거나, `pii` 리소스에 레지스트리 항목이 없거나, Flink SQL 파일이 레지스트리 스키마 원천 밖에서 영속 `lakekeeper.*` 테이블을 만들면 `scripts/ci/check-data-standards.py`가 `make validate`를 실패시킨다. 기존 불일치도 고쳤다: `lake.customers`와 `public.customers`의 민감 컬럼이 `city`, `email`, `name`이 됐다(이전에는 `email`만). 생성된 `trino.rego`와 `db-roles.sql`은 바뀌지 않는다. `tests/test_trino_opa_policy.py`(D-PII-2)가 차트의 OPA 이미지로 배포된 `trino.rego`와 컴파일러의 마스킹 골든 출력을 평가한다: 분석가는 `lake.customers`에서 계속 거부되고, 선언되지 않은 테이블은 모든 그룹에 거부되며, 컴파일된 컬럼 마스크와 행 필터는 분석가에게만 적용되고 `allowUnmasked` 엔지니어에게는 적용되지 않는다. 접근은 넓히지 않았다.
- PostgreSQL 복원 훈련(D-DR-1, #5): `tests/34-postgres-restore-verify.sh`가 `postgres-main`의 오브젝트 스토어 백업에서 네임스페이스 `beluga-restore-drill`에 일회용 CNPG Cluster를 복구하고, 모든 DB의 모든 테이블이 있는지, 복원이 원본의 아카이브된 WAL까지 도달하는지, 복구 지점 기준 `shop.customers`가 일치하는지 확인하며, 복원 시간과 아카이브 경과를 기록한 뒤 만든 것을 항상 지운다. 명시 활성화(`RESTORE_DRILL=1`)이며 워커 노드가 필요하다. 차트는 이를 위해 SeaweedFS ingress 허용을 하나만 좁게 추가한다(`seaweedfs-restore-drill-ingress`, S3 포트, 토글 `cnpg.restoreDrill.enabled`). 2026-12-01 라이브: 4회 중 4회 통과, 복원 41–51초, 마지막 아카이브 WAL 경과 144초(WAL은 최소 5분마다 아카이브). `docs/ha-dr-objectives.md`에 현재 백업 상태와 측정한 학습 프로필 기준선(RPO 15분 이하, RTO 20분 이하)을 기록했고, 발견 두 가지를 적었다: `manager-db`에는 백업이 없고, 백업이 원본과 같은 SeaweedFS 인스턴스·노드를 공유한다.
- Alertmanager 통지 수신자, 기본 꺼짐(D-ALERT-32, #408). `observability.alertmanager.receiver`는 webhook 또는 Slack 호환 수신자를 더하며, URL은 운영자가 만든 Secret 파일에서만 읽는다. `critical`·`warning` 경보가 이 수신자로 가고 `Watchdog`는 null 수신자에 남는다. Secret 참조나 명시적 `extraEgress` 규칙 없이 켜면 렌더가 실패한다. 기본 렌더는 바뀌지 않으므로 소유자가 목적지를 정하기 전에는 클러스터 밖으로 통지가 나가지 않는다. 전달은 라이브로 측정하지 않았다.
- `scripts/ops/seaweedfs-fsync-crash-test.sh`: 경로별 fsync 규칙이 페이지 캐시 손실 뒤에도 응답한 PUT을 보존하는지 확인하는 스크래치 크래시 테스트(device-mapper `flakey` 장치 위 일회용 SeaweedFS, 규칙 없는 대조 사이클 포함, #412). 2026-11-30 실측(worker-3, SeaweedFS 4.41): 병합된 규칙은 16회 중 16회 모두 응답받은 객체 20개를 전부 잃어 대조군과 같았고, 병합된 형태의 규칙은 4.41에서 S3 PUT을 내구적으로 만들지 못한다(S3 게이트웨이가 볼륨 서버에 fsync를 요청하지 않으며, 추적한 fsync 호출은 0회). 데이터 디렉터리의 `chattr +S`는 17개 사이클 중 14개에서 모두 보존했으며 적용하지 않는다. 결과와 한계는 런북에 있다.
- `KubeletPodEvictions` 경보(D-ALERT-31, #408): kubelet이 파드를 퇴거하면 노드·퇴거 신호별로 warning을 낸다. ephemeral-storage나 emptyDir 경계를 넘은 파드와 노드 압박 퇴거를 모두 다룬다. 이전에는 둘 다 경보가 없었고, kubelet은 파드별 ephemeral 사용량 메트릭을 내지 않는다. kubelet 스크레이프가 카운터 하나(`kubelet_evictions`)를 더 보존하며 규칙은 총 22개다. 실제 발화는 라이브로 확인하지 않았다(퇴거를 일으키지 않음).
- Manager 파이프라인 & 토폴로지: Flink 싱크 Iceberg 테이블이 고정된 "알 수 없음" 대신 신선도를 보여 준다(D-MCAT-8, ADR-0010). domain-api는 기존 카탈로그 리더로 현재 스냅샷 시각과 연산만 읽고(`LoadTable ?snapshots=refs`) stage를 healthy, stale, unavailable(없음), unknown(컴팩션, 카탈로그 읽기 실패)으로 표시한다. 파이프라인 stage에 선택 필드 `entity`가 생겨 토폴로지 노드가 자기 stage를 찾는다. 차트의 `BELUGA_FLINK_SINK_WAREHOUSES=lakekeeper=lake`로 켜지며 다음 Manager 이미지 핀부터 적용된다.
- Manager 쿼리 워크스페이스: Trino 웹 UI는 상태만 보여주고 SQL을 실행할 수 없으므로, 기본 동작이 테이블의 읽기 전용 시작 SQL을 Superset SQL Lab에서 여는 것으로 바뀌었다(`sqlEditorUrl`, D-MSQL-1, SQL을 채워 열되 자동 실행하지 않음). Trino 링크는 보조 상태 링크로 남는다. Superset `engineers`/`analysts`는 내장 `sql_lab` 롤을 받고(D-SSQL-1), 분석가는 import Job이 "Beluga Trino"에 대한 `database_access` 하나만 유지하는 `beluga_trino_sql` 롤도 받는다(D-SSQL-2. sql_lab만으로는 데이터베이스 접근이 없다). SQL Lab은 분석가 Trino 정책인 공용 `trino-svc` 연결로 실행되므로 데이터 접근이 아니라 쿼리 UI만 추가된다. 버튼은 모든 Manager 사용자에게 보이지만 이 Superset 역할이 있는 사용자만 SQL을 실행할 수 있다.
- 경보 `FlinkJobMissing`(critical, D-ALERT-30): 다른 잡은 계속 실행되는데 기대하는 Flink SQL 잡(`beluga_cdc_orders`, `beluga_cdc_customers`, `beluga_events_sessionization`) 하나가 10분간 보고되지 않으면 울린다. 잡 개수 경보와 시리즈별 체크포인트 경보로는 볼 수 없던 경우다.
- 데이터 신선도 경보 `FlinkCheckpointsStalled`(critical: 보고되는 Flink 잡이 10분간 체크포인트를 완료하지 못해 Iceberg 커밋이 멈춤)와 `FlinkCheckpointsFailing`(warning: 15분간 체크포인트 실패 3회 이상)을 추가했다. 잡이 `RUNNING`인 채로 레이크하우스 테이블 갱신이 조용히 멈출 수 있는데, 이를 잡는 경보가 없었다.
- Manager 아키텍처 화면에 "현재 구성" 관점을 추가했다. 플랫폼을 계층별로 배치하고, 설계상 데이터·쿼리·인증·제어 흐름(점선, 애니메이션 없음)과 Manager가 실제로 관측한 상태만 표시한다. 각 컴포넌트 상태에는 출처를 붙인다: 등록 서비스, Kubernetes 워크로드, 보고 없음(완전히 읽은 네임스페이스에 없음), 관측 안 됨(#463–#465). Manager 이미지 핀 `sha-628f0e142ba254d16efbc8ba495cc7605b2e45f5`로 배포한다.
- narwhal과 같은 SSO 로그인 이름 `admin`(`beluga-admin`과 같은 비밀번호·`admins` 그룹, PostgreSQL LDAP 로그인과 DB 역할은 `beluga-admin`만 해당)을 추가했다. Superset 로컬 관리자는 `superset-admin`으로 분리해 같은 행을 공유하지 않게 했고, OpenMetadata 관리자 주체에도 `admin`을 넣었다(#455).
- 전용 Keycloak 서비스 신원(`manager-query-history`, aud `trino`, 설계상 자기 쿼리만)으로 Manager 쿼리 이력을 연결했다(ADR-0012, #453). 쿼리 워크스페이스 테이블 목록 수정도 들어 있는 Manager 이미지 핀 `sha-d4ea6bf796b01787eb7bcf01d17a02723745c875`와 함께 켰다(#460).
- 전용 CNPG 계정·Cilium 정책·오프라인 테스트를 갖춘 선택적(기본 비활성) 지속 shop CDC 트래픽 생성기 추가. [설정·라이브 확인](docs/shop-traffic-generator-ko.md). 실제 전파는 미검증.

- 명시 활성화 CDC 수명주기 테스트 33·오프라인 프로토콜 회귀 추가. 04/05는 파드 확인을 유지하며 실제 쿼리·DAG 로드 검사는 라이브 검증 후 후속 반영 예정이다. 라이브 경로는 미실행.
- [VM vCPU 정체 사고와 증거](research/incidents/2026-11-16-vm-vcpu-stall/README-ko.md): 두 차례 실습 환경 정체와 제공 복구 검사는 **실측**, 호스트 메모리 원인은 **추론**, 커널/VZ 원인은 **미상**으로 구분했다. 호스트 메모리·boot ID 주의사항 추가. 메모리 예산·커널 선택은 소유자 결정으로 남긴다.
- 노드 메모리 warning/critical·차트 Job을 제외한 제한된 컨테이너 재시작 경보·운영자 호스트 기준 API Date/heartbeat 시계 검사 32 추가(#45, #408; D-ALERT-22–25). 오프라인 계약·EN/KO 대응/커버리지 문서 갱신, 라이브 확인 대기.
- [VM 시계 점프 사고와 증거](research/incidents/2026-11-16-vm-clock-jump/README-ko.md), VM 로컬 시계 가드·dnsmasq 설치 기록, Colima 복구 주의사항 추가. 2026-11-16 소유자 승인으로 무인 재부팅을 유지하고 VM 로컬 HWE 7.0.0-43을 적용했다. 00:42 루트 fsck 실패→emergency shell 실측과 SSH·다른 부팅 원인 추론을 구분하고 두 디스크 오프라인 복구·커널 전환 후 검증을 기록했다. 브로커당 쓰기 ~3.4 MB/s 중 stdout은 ~0.15 MB/s이며 나머지 대상은 미측정이다. 시각 보정 후 ~9 KB/s로 감소했다(raw/17·28). 7.0 재발 방지·실제 점프 재부팅 경로는 미검증이다.
- Flink JobManager 경보 및 손상된 HA 체크포인트 핸들 복구 런북 추가(#412, `D-ALERT-21`):
  새 RBAC 없이 정적 `Service/flink-cluster-metrics`(`flink-cluster-metrics.streaming.svc.cluster.local:9249`)로
  Flink 내장 Prometheus 리포터(`:9249`)를 노출하고, 양방향 `NetworkPolicy`(`victoria-metrics-egress`,
  `flink-cluster-ingress`), `vmalert` 규칙 `FlinkNoRunningJobs`(`critical`, 5m)와
  `FlinkJobManagerRestarting`(`warning`, 5m), 정적/라이브 계약 검사(`scripts/ci/check-alerting-pipeline.py`,
  `tests/31-alerting-pipeline.sh`), [복구 런북](docs/runbooks/flink-ha-broken-checkpoint-ko.md)([EN](docs/runbooks/flink-ha-broken-checkpoint.md))을 추가했다.

### Changed

- PostgreSQL D20 로그인 계정을 정책 선언으로 옮겼다(#107, [ADR-0013](docs/adr/0013-postgres-db-roles-epilogue-ownership-ko.md)). 새 `policies/logins.yaml`이 `shop`에 `beluga-analyst`, `beluga-engineer`, `beluga-admin`을 선언하고, 이제 `db-roles.sql` Generated Body에 이들의 `CREATE ROLE … LOGIN`, 정책 롤 멤버십, `CONNECT`도 들어 있다(컴파일러 4-6절, 컴파일러 코드 변경 없음). 수기 Epilogue에는 E1(`GRANT admins TO beluga_admin`, `GRANT ALL PRIVILEGES ON DATABASE shop TO admins`, 원문 그대로)과 E2(Task 18 레거시 롤 정리)만 남았고, `tests/14-policy-compiler-seam.sh`가 둘 다 정규화 텍스트 정확 일치(주석 줄 무시)로 고정하므로, E2 블록 안의 `ALTER ROLE`, `EXECUTE`, `DROP OWNED`, 추가 `REVOKE`를 포함해 어떤 문장을 추가·삭제·변경해도 실패한다. 자가 검증이 이 경우들을 다룬다. 레거시 별칭 가드는 정리 구간을 고유 마커 `-- E2. Task 18`로 찾는다. 예전 `-- 6.` 마커는 새로 생성되는 `-- 6. CONNECT` 섹션에 먼저 걸리기 때문이다. 권한 변화는 없다: 이전과 이후 파일을 정적으로 비교하면 롤 속성, 멤버십, 직접 그랜트, 상속 포함 권한이 모두 같다(72 = 72). `admins`에 대한 별도 `CONNECT`는 더 이상 쓰지 않지만 같은 grantor의 `ALL PRIVILEGES`가 이미 포함하므로 `shop` ACL은 같다. `overviewPolicy.generated.ts`를 재생성했다(정책 버전 해시와 `postgres-grant` 산출물만 바뀜). 정적 증거뿐이다. 라이브 전후 확인은 `docs/postgres-grants-cutover-runbook.md`의 새 §7이며 아직 실행하지 않았다.
- Manager 이미지를 main `f9a97a5` 빌드로 고정했다(`domain-api`·`web` OCI index digest. 이전 고정은 main `2f3ed0d` 빌드). #542의 경보 인테이크 후속이 들어 있다: 라벨이나 주석이 너무 큰 경보는 Alertmanager 배치 전체를 실패시키지 않고 축약해 저장한다(`beluga_truncated`). digest 외에 차트·값 변경은 없으며, 동기화는 `manager-domain-api`와 `manager-web`을 한 번씩 롤링한다.
- `KubeletPodEvictions`(D-ALERT-31) 발화를 라이브로 확인했다(#408, 2026-12-03). ephemeral-storage 한도 20Mi를 넘긴 일회용 파드가 `worker-3`에서 02:21:12Z에 퇴거됐고, 경보(`ephemeralpodfs.limit`)는 02:21:30Z에 활성화돼 02:22:24Z에 Beluga Manager 포털에 저장됐다. 인프라 파드(cert-manager, ArgoCD, MetalLB. D-ES-LR-3)와 `streaming` 오퍼레이터(Flink 오퍼레이터, Kafka entity 오퍼레이터. D-ES-LR-2)를 하나씩 재시작해 LimitRange를 적용했으며, 이제 `kube-system` 밖의 실행 중인 모든 컨테이너에 ephemeral-storage 한도가 있다. 증거는 `docs/ephemeral-storage-bounds.md`.
- Manager 이미지를 main `2f3ed0d` 빌드로 고정하고(`domain-api`·`web` OCI index digest, 이전 `2b0170b`) Alertmanager 내부 포털 수신자를 켰다(`observability.alertmanager.portal.enabled: true`, D-ALERT-34, D-MALERT-1..4, 소유자 결정 2026-12-03). 새 이미지에 경보 인테이크와 콘솔 **플랫폼 경보** 화면이 들어 있고, 범위 안의 다른 Manager 변경은 `overviewPolicy.generated.ts`의 정책 버전 해시만 바꾼 #523뿐이다. 기존 클러스터는 동기화 전에 `01-argocd-bootstrap.sh --alert-receiver-secrets-only`를 실행한다. 동기화는 `manager-domain-api`, `manager-web`, Alertmanager를 한 번씩 롤링한다.
- `postgres-main` 백업을 deprecated된 in-tree Barman Cloud에서 CloudNativePG Barman Cloud Plugin으로 옮겼다(D-BCP-3, #5, 오너 승인 2026-12-03). 플러그인 v0.16.0 이전 가이드를 따랐다. 새 ObjectStore `database/postgres-main-backups`(sync-wave -1)가 기존 `spec.backup.barmanObjectStore`를 필드 단위로 그대로 담고 30일 보존을 가진다. Cluster는 `spec.backup`을 없애고 플러그인을 WAL 아카이버로 두며 `enabled: true`(D-BCP-5)와 in-tree가 암묵적으로 쓰던 이름 `serverName: postgres-main`을 명시하므로, 기존 베이스 백업과 WAL 아카이브가 한 카탈로그로 남는다. ScheduledBackup은 `method: plugin`이다. 버킷, Secret, SeaweedFS identity는 같고, 노드 밖 사본 경로, 경보(`cnpg_collector_pg_wal*`, manager-db에서 라이브 확인), NetworkPolicy는 바뀌지 않는다. 사이드카 request 128 Mi(limit 512 Mi)는 라이브 manager-db 사이드카(유휴 17 Mi)를 기준으로 잡았다. 동기화는 사이드카 주입을 위해 `postgres-main`을 한 번 재시작한다(모든 플랫폼 DB와 Debezium 슬롯에 연결 거부 추정 30초~4분, 미측정). 재시작 전에 쓰인 WAL은 재시작 뒤 같은 곳으로 아카이브되어 구멍이 없다. `tests/34`는 훈련 네임스페이스 사본과 `externalClusters[].plugin`으로 플러그인 ObjectStore에서 복원하고, 복구 지점을 ObjectStore에서 읽으며(플러그인은 Cluster의 해당 필드를 비워 둔다), 롤백 대비 in-tree 원본도 지원하고, `RESTORE_SOURCE=platform-system/manager-db`로 manager-db를 훈련한다(D-BCP-6, T8). `check-postgres-backup-config.py`와 `check-seaweedfs-volume-limits.py`는 플러그인 구성을 검사한다. 라이브 미반영: 단위·렌더 테스트와 라이브 API 대상 server-side dry run으로 확인했다(CNPG deprecation 경고가 사라짐). 이전, 중단, 롤백은 `docs/runbooks/cnpg-barman-cloud-plugin-ko.md`.
- Flink HA 핸들 가드가 기본으로 복구한다(`flink.haHandleGuard.mode: repair`, D-FHA-2, #412). 유예 시간 동안 깨진 것으로 확정된 체크포인트 핸들을 ConfigMap `flink-cluster-ha-guard-backup`에 백업한 뒤 제거하고, 해당 잡은 그 체크포인트의 상태 없이 재시작한다. 2026-11-30 랩 측정: `report` 모드에서는 일부러 깨뜨린 `cdc_orders` 핸들 때문에 JobManager 전체가 재시작을 반복했다(잡 3개 모두 중단). 복구가 핸들을 제거하자 잡 3개가 원래 잡 ID로 RUNNING이 됐고, `cdc_orders`는 `restored: 0`이었다. `lake.orders`의 행 수, `order_id` 고유 수, 중복 id 수(1001, 1001, 0)와 Postgres 행 수(1001)는 전후가 같았다(id 집합과 행 내용은 비교하지 않았다). 깨끗한 404만 주입했으며, 5xx나 리셋으로 응답되는 잘린 객체는 그대로 둔다. 복구는 init 컨테이너 안이 아니라 같은 스크립트와 신원의 일회성 파드로 실행했다. 사람이 판단하게 하려면, 그리고 볼륨 서버가 여러 대인 저장소에서는 `report`로 둔다.
- OpenMetadata의 OpenSearch 인덱스를 2Gi `emptyDir`에서 `governance/opensearch-data` PVC로 옮겼다(D-ES-OS-1, #408; 2Gi `local-path`, `Prune=false,Delete=false`). 이전에는 퇴거·재스케줄·노드 교체 때마다 인덱스가 비워져 재색인 전까지 검색이 비었다. Deployment는 종류를 유지하고 `maxSurge: 0`으로 롤아웃해 구 파드가 데이터 디렉터리를 먼저 놓는다. 기존 Deployment에서는 ArgoCD server-side apply가 `Recreate` 전환을 거부하므로 쓰지 않는다. 컨테이너 ephemeral-storage 한도는 4Gi에서 2Gi로 줄었다. 기존 클러스터의 첫 롤아웃은 빈 볼륨으로 시작해 재색인이 한 번 필요하다: `docs/runbooks/opensearch-index-pvc-ko.md`.
- 설치 스크립트가 자신이 소유한 인프라 네임스페이스에 각 컴포넌트를 설치하기 전에 ephemeral-storage `LimitRange`를 적용한다(D-ES-LR-3, #408). `argocd`는 32Mi/2Gi, `metallb-system`·`cert-manager`·`cnpg-system`은 32Mi/1Gi이며 2026-11-30 kubelet 실측으로 정했다. 2026-11-13에 이 네임스페이스들을 제외했던 결정을 해제한다. `kube-system`(Cilium과 k3s 애드온)은 계속 제외한다. 그 파드들은 system-critical 우선순위로 돌고 kubelet은 이런 파드를 퇴거시키지 않는다. ArgoCD는 이 오브젝트를 추적하지 않는다. 기존 클러스터는 `scripts/gitops/apply-infra-limitranges.sh`를 실행하고 `docs/ephemeral-storage-bounds.md`의 순서대로 파드를 재시작하기 전까지 그대로다.
- Manager 쿼리 워크스페이스 이력 패널: 보통 비어 있는 이유(Trino `GET /v1/query`는 호출자 자신의 쿼리만 돌려주고 패널은 Manager 자체 서비스 신원으로 조회한다, ADR-0012 D-MQH-1)를 설명하고, 각 사용자를 Superset SQL Lab의 자기 쿼리 이력(`/sqllab/history/`, D-MQH-4)으로 안내한다. 쿼리 컨텍스트에 `sqlHistoryUrl`(`BELUGA_SQL_EDITOR_URL`이 없으면 null)이 추가되고, Trino 스냅샷이 비면 그 링크를 가리킨다. 공유 자격증명 경고는 그 자격증명에 조회 권한이 있을 때만 다른 사용자의 쿼리가 보인다고 고쳤다. 다음 Manager 이미지 핀부터 적용된다.
- Manager 이미지를 `sha-2b0170b97806c4b2dadcdb490933c3376690d742`로 고정해 같은 서비스를 쓰는 파이프라인 단계의 아키텍처 그래프 노드 분리(#506)를 배포한다.
- Manager 이미지를 `sha-f6beae2ccb74bedc38dc8370b767d2bb024d239d`로 고정해 state가 없는 로그인 콜백의 복구(#504, D-MLOGIN-5)를 배포한다.
- Manager 이미지를 `sha-732bcccf312d33ca794c86f0f64d67f4165138be`로 고정해 쿼리 워크스페이스의 SQL Lab 내 쿼리 이력 안내(#502, D-MQH-4)를 배포한다.
- Manager 이미지를 `sha-5da41fe90d5b12767acfea0d8cca9c5a380316bf`로 고정해 파이프라인 싱크 테이블 신선도(#497, #499)와 Superset SQL Lab 핸드오프(#498)를 배포한다.
- `dbt_shop_medallion` DAG를 활성 상태로 생성한다(D-DBT-18, ADR-0007). 새 클러스터도 수동 해제 없이 매일 실버·골드를 빌드한다. 태스크는 10분 간격으로 두 번 재시도하므로(D-DBT-19) Flink가 `lake.orders`를 만들기 전에 시작된 첫 실행이 다음 날까지 실버·골드를 비워 두지 않는다. 이전에 등록된 클러스터는 상태를 유지한다.
- 분석가(이를 포함하는 engineers·admins 포함)가 dbt 산출물 `iceberg.silver_shop.orders`와 `iceberg.gold_shop.daily_revenue`를 조회할 수 있다(D-DBT-17). 이전에는 `transformers` 서비스 역할만 읽을 수 있어 사람이나 BI 클라이언트가 실버·골드를 쓸 수 없었다. 두 테이블에는 고객 속성이 없고 쓰기는 `transformers`에 그대로 둔다.
- Flink 잡이 읽는 Kafka 토픽(`cdc.shop.public.orders`, `cdc.shop.public.customers`, `events.clickstream`)을 브로커 자동 생성과 기본값에 맡기지 않고, 7일 보존을 명시한 Strimzi KafkaTopic으로 선언했다(D-KT-1). 형태는 라이브 토픽과 같다(파티션 1, RF 1). `Prune=false,Delete=false`로 ArgoCD prune이나 Application 삭제가 토픽과 데이터를 지우지 못하게 했다. `events_sessionization` SQL에 세션 윈도가 아니라 1분 고정(tumbling) 윈도임을 명시했다. 이름은 재제출·경보 키라서 유지한다.
- Vagrant/Colima 랩에서 상점 CDC 생성기를 켰다(D-SHOP-15). 주문이 시드 3건에 머무르지 않고 바뀌며 CDC, Iceberg, dbt 골드 모델을 거쳐 흐른다. Kakao는 꺼진 상태를 유지하고, 오래된 랩 클러스터는 sync 전에 `01-argocd-bootstrap.sh --shop-generator-secrets-only`로 Secret을 준비한다.
- `iceberg_table_maintenance` DAG를 활성 상태로 생성하고, 매시 30분(`30 * * * *`, `@daily` dbt 빌드와 겹치지 않음)에 실행하며, 한 테이블이 Trino 쿼리 오류로 실패해도 나머지 테이블을 계속 정비한 뒤 마지막에 태스크를 실패시킨다(D-MAINT-7, ADR-0008). Flink 싱크가 30초마다 커밋하는데 일시정지 기본값 때문에 새 클러스터에서 압축·스냅샷 만료가 한 번도 실행되지 않았다. 이전에 등록된 클러스터는 운영자가 해제할 때까지 일시정지 상태를 유지한다.
- Manager "현재 구성" 다이어그램 가독성 개선: 모든 화살표가 왼쪽에서 바로 다음 열로만 향하도록 컴포넌트를 격자에 직접 배치했다(PostgreSQL에서 SeaweedFS까지 데이터 경로는 한 줄). 연결선은 캔버스의 글자 라벨 대신 종류(데이터·쿼리·인증)별 색과 선 모양, 범례로 구분하고, Manager 어댑터의 설계상 읽기 대상(Trino, Lakekeeper, Flink, Argo CD, 각각 설정된 경우에만 동작)은 연결선 대신 Manager 상세 패널에 표시한다(#469). Manager 이미지 핀 `sha-fed6354a81405666fdbd7efb5b079f92d065d85d`로 배포한다.

### Fixed

- D-TRINO-TX-1 (2026-12-04, Flink `invalid_client` 잡음 점검 중 발견): Trino 483의 Iceberg REST 카탈로그(Iceberg 1.11.0)는 OAuth2 토큰을 RFC 8693 token exchange로 갱신했는데, Keycloak은 `trino` 클라이언트의 exchange를 거부한다(`Standard token exchange is not enabled`). 그러면 Iceberg가 갱신을 포기해, 코디네이터가 매 유지보수 실행 뒤 재시도와 `Failed to clean up on failure`를 몰아서 남겼고(3시간에 WARN 약 1355줄, ERROR 271줄) 모든 카탈로그 세션이 더는 갱신되지 않는 토큰을 쥐고 있었다. 실패한 쿼리는 없었지만(최장 30초, 토큰 수명 300초 미만) 토큰 수명을 넘겨 테이블을 잡는 쓰기는 401을 받았을 것이다. 이제 카탈로그는 `iceberg.rest-catalog.oauth2.token-exchange-enabled=false`로 같은 클라이언트·scope의 새 `client_credentials` 요청으로 갱신한다. `trino`는 사람 로그인 클라이언트이기도 하므로 exchange 속성을 일부러 주지 않는다. 새 `tests/test_trino_catalog_token_refresh.py`(`make validate`에 포함).
- D-NP-STREAM-API-1 (#125, #574 회귀): Kafka 브로커는 기동할 때마다(Strimzi `KubernetesSecretConfigProvider`, KRaft 스토리지 포맷 단계에서 먼저, 이어서 서버 기동 중) Kubernetes API에서 `beluga-kafka-trustbundle`과 브로커별 Secret을 읽는데, streaming default-deny가 이를 막았다. 실행 중인 브로커는 API를 부르지 않아 변경 전 Hubble 인벤토리와 리뷰가 놓쳤다. #574 뒤 첫 브로커 롤(2026-12-04)에서 `beluga-kafka-mixed-0`이 `Failed to retrieve Secret beluga-kafka-trustbundle` / `HTTP connect timed out`으로 크래시 루프했다. 새 CiliumNetworkPolicy `kafka-broker-kube-apiserver-egress`(`toEntities: [kube-apiserver]` 6443/443, `strimzi.ciliumEntityEgress` 스위치). 라이브 클러스터는 이것이 동기화될 때까지 같은 스펙의 임시(git 미추적) CNP로 완화했다.
- D-AIRFLOW-EXIT-1 (#125, #569 라이브 점검에서 발견): Airflow webserver 컨테이너는 하나의 시작 스크립트로 Airflow 프로세스 4개와 `/clean-logs` 루프 2개를 띄우고, `cleanup`에서 상한 없는 `wait`를 했다. `/clean-logs`는 TERM을 trap하지만 bash는 전경 `sleep`(최대 15분)이 끝난 뒤에야 trap을 실행하므로, 2026-12-04 postgres-main 재시작 뒤 scheduler가 종료됐을 때 컨테이너는 재시작되지 않고 0/1 Ready로 살아 있었다. 이제 `cleanup`은 TERM 뒤 자식에게 20초를 주고 남은 자식에 SIGKILL을 보내, 컨테이너가 종료되고 kubelet이 재시작한다. 비용: 20초 뒤에도 flush 중인 자식은 강제 종료된다. 새 `tests/test_airflow_bounded_shutdown.py`(`make validate`에 포함)가 렌더된 `cleanup`을 TERM을 trap하는 자식과 함께 bash로 실행한다: 새 함수는 약 21초에 반환되고, 이전 함수는 90초 타임아웃에 걸렸다.
- D-PIPE-9(#125, #560 회귀): `tests/33-pipeline-e2e.sh`가 쓰는 `scripts/common/live_checks.py` `internal_query`가 Airflow 파드에서 `keycloak.iam:8080`로 토큰을, `trino.analytics:8443`로 쿼리를 보냈는데 둘 다 orchestration default-deny가 막는다. 이제 Airflow 파드에 열린 유일한 443 이그레스인 게이트웨이(`https://sso.<baseDomain>`, `https://trino.<baseDomain>`, `BASE_DOMAIN` 기본 `local.beluga.internal`)를 거친다. 2026-12-04 라이브: `PIPELINE_E2E=1 tests/33` 모든 홉 통과(Iceberg INSERT·UPDATE·DELETE, 정리).
- D-DNS-HA-1 / D-CP-SOFT-1 (#548): `scripts/cluster/apply-coredns-ha.sh`가 컨트롤 플레인 노드에 `node-role.kubernetes.io/control-plane:PreferNoSchedule` taint(`CONTROL_PLANE_PREFER_NO_SCHEDULE`, 기본 true)를 준 뒤 k3s CoreDNS를 `COREDNS_REPLICAS`(기본 2, Ready이고 스케줄 가능한 노드 수로 상한, 단일 노드 Colima는 1)로 늘린다. 새 Vagrant 클러스터는 k3s 서버 플래그로 taint를 받고 `scripts/up.sh`가 master-1에서 절차를 실행한다. soft taint는 스케줄러 선호도만 낮추며 DaemonSet과 local-path PV 파드는 계속 master-1에서 돈다. k3s v1.36.6+k3s1의 적용 애드온 매니페스트가 `spec.replicas`를 소유하지 않아 재조정 후에도 스케일 값이 유지된다(매니페스트로 추론, k3s 재시작은 관측하지 않음). 게이팅: 절차와 `tests/37`은 kubeconfig 서버 호스트가 `MASTER_IP`(Vagrant)일 때만 자동 동작하고, 그 외에는 `COREDNS_HA_ENABLE=1`(Colima, VM IP 직접 지정 kubeconfig 포함)일 때만 동작한다. Kakao는 옵트인하지 않으며 노드 부트스트랩도 taint를 건너뛴다(`BELUGA_SRC=/opt/beluga`). 라이브 `tests/37`과 fake-kubectl 오프라인 `tests/test_cluster_dns_ha.py`를 추가했다. Vagrant 클러스터 라이브(2026-12-03, 최종 스크립트 커밋 f4ae3af에서 재실행): 절차가 master-1에 taint를 적용하고 CoreDNS를 서로 다른 노드(worker-1, master-1)의 Ready 2개로 유지했으며, 재실행은 멱등이었고 `COREDNS_REPLICAS=0`은 exit 2, `tests/36`·`tests/37`·`tests/01`은 통과했다.
- Strimzi entity operator 리소스(D-STRIMZI-EO-RES-1): topic·user operator가 각각 CPU 50m / 메모리 256Mi를 요청한다(limit 500m / 512Mi). 이전에는 BestEffort였고, 2026-12-03 롤아웃으로 메모리 145%가 된 master-1에 배치되어 두 컨테이너가 크래시 루프(topic-operator OOMKilled)에 빠졌다. requests로 꽉 찬 노드를 피하고 최우선 축출 등급에서 벗어난다. Kafka CR의 entity operator 변경은 브로커가 아니라 entity operator Pod만 재시작한다.
- 복원 훈련 메모리 가드(D-BCP-6, #538 후속)가 이제 닫힌 쪽으로 실패한다: 컨트롤 플레인이 아닌 모든 워커에 `kubectl top nodes` 행이 있어야 하며, 워커 목록이 비었거나 메트릭이 빠지거나 해석할 수 없으면(`<unknown>`) 훈련을 거부한다(단위 사례 추가, 과부하/정상 사례 유지). 문서: 2026-12-03 `RESTORE_DRILL=1 tests/34`가 두 플러그인 ObjectStore 모두에 대해 라이브로 통과해(`postgres-main` 61초, `manager-db` 62초) T8의 훈련 부분이 닫혔다. `docs/ha-dr-objectives-ko.md` 2.6에 D-BCP-3 롤아웃을 라이브로 기록했고, `docs/upgrade-rollback-procedures-ko.md`의 "복구 지점이 존재한다" 게이트는 더 이상 실패로 적지 않는다(L3는 10월 증적).
- `tests/34`(복원 훈련)가 D-NODE-RES-1 이후 매번 시작을 거부했다. 메모리 가드가 `kubectl top nodes` 비율을 읽는데, 컨트롤 플레인 노드는 줄어든 allocatable 기준이라 평상시에도 약 119%로 나온다. 이제 가드는 복원 인스턴스가 배치될 수 있는 비-컨트롤 플레인 노드만 보고, 그런 노드가 없으면 실패한다.
- `tests/31`이 팔로워를 운영 중인 클러스터에서도 백업 복사 팔로워 검사(D-ALERT-33)를 건너뛰었다. 차트가 `app` 라벨을 파드 템플릿에만 다는데 Deployment를 그 라벨로 찾았기 때문이다. 이제 이름으로 찾는다.
- 클러스터 DNS가 더는 VMware NAT DNS에 기대지 않는다(D-POD-DNS-1..3). 2026-12-01 15:14Z부터 2026-12-02 약 14:00Z까지 ArgoCD 동기화가 모두 `lookup github.com on 10.43.0.10:53: no such host`로 실패했다. Vagrant/VMware 노드에서 k3s CoreDNS가 노드 resolv.conf로 질의를 넘겼고, 그 VMware NAT DNS 프록시가 EDNS 질의에 가짜 OPT 레코드로 답해 Go 리졸버가 깨졌다(glibc 도구는 정상). 이를 피하던 부트스트랩의 Corefile 직접 수정은 k3s가 서버 시작마다 CoreDNS 매니페스트를 다시 적용하면서 되돌려졌다. 이제 Vagrant 노드는 k3s 설치 전에 `scripts/cluster/k3s-pod-dns.sh`가 쓰는 k3s `resolv-conf` 드롭인으로 kubelet이 `/etc/beluga/k3s-resolv.conf`(master-1 dnsmasq, 8.8.8.8, 1.1.1.1)를 쓰며, hostNetwork 파드(Cilium, MetalLB)도 함께 고쳐진다. Corefile은 k3s 관리 상태로 둔다. Kakao와 Colima는 `K3S_POD_UPSTREAM_DNS`를 지정하지 않으면 바뀌지 않는다. 기존 클러스터: `scripts/cluster/apply-pod-dns.sh`(기본은 계획과 EDNS 사전 점검, `--apply`는 노드별, `--verify`). 새 라이브 테스트 `tests/36-cluster-dns-upstream.sh`(argocd-repo-server에서 CoreDNS를 거치는 Go 조회)와 오프라인 `tests/test_pod_dns_upstream.py`. 런북: [docs/runbooks/cluster-dns-upstream-ko.md](docs/runbooks/cluster-dns-upstream-ko.md).
- Barman Cloud Plugin 변경 뒤 manager-db가 계속 OutOfSync였다(D-BCP-5). CNPG가 `spec.plugins[].enabled`를 `true`로 채우는데 차트는 이를 생략했고 `plugins`는 atomic 리스트라, ArgoCD가 비교할 때마다 차이를 보고 selfHeal이 Cluster를 반복 재동기화했다. 차트에 `enabled: true`를 명시한다.
- `postgres-main` OOM kill(D-PGMEM-1, D-PGMEM-2). 2026-12-01 14:30:14Z에 단일 PostgreSQL 인스턴스가 1536Mi limit에서 OOMKilled됐다. 매시 `iceberg_table_maintenance` 실행 시작 11초 뒤였고, 재시작 뒤에도 1250–1311Mi에 머물렀다. 라이브 실측(읽기 전용): 컨테이너 anon 메모리 1.07GiB 중 약 850MiB를 idle Lakekeeper 백엔드 8개가 잡고 있었다(각 60–187MB, PostgreSQL 메모리 컨텍스트에는 수 MB뿐). Lakekeeper `load_tables()`가 테이블의 모든 스냅숏을 한 행으로 모으고(orders 9,304개, 30초 커밋과 7일 보존이면 약 2만 개) 수 초마다 4–8MB 정렬을 임시 파일로 흘리며, glibc가 그 일시 메모리를 각 풀 연결 백엔드의 힙에 남겼다. 같은 이미지로 로컬 재현하니 반복 로드 뒤 백엔드당 55–58MB가 남았고, glibc mmap/trim 임계값을 고정하면 6–7MB였다. 로드 1회 정점(9,304개 136MB, 20,160개 235MB)은 같다. 이제 `postgres-main`은 `MALLOC_MMAP_THRESHOLD_`/`MALLOC_TRIM_THRESHOLD_`를 설정하고, request 1536Mi(실사용보다 낮던 512Mi에서), limit과 shm 2Gi, 10MB 넘는 임시 파일 로그를 쓴다. Lakekeeper 풀은 읽기 4 + 쓰기 2 연결로 묶고(기본 10 + 5) 30분마다 교체한다. `tests/test_postgres_memory_budget.py`는 limit이 기본량과 모든 Lakekeeper 연결의 7일 정점을 담는지 확인한다. 동기화하면 단일 `postgres-main` 인스턴스가 한 번 재시작하고(모든 DB 사용자에게 짧은 중단) Lakekeeper가 롤링된다. 동기화 전에는 라이브가 아니며 라이브 상주 메모리에 대한 효과는 아직 측정하지 않았다.
- 컨트롤 플레인 노드 여유 메모리(D-NODE-RES-1, D-FLINK-NODE-1): 노드 부트스트랩이 k3s와 OS용 메모리를 예약하고(노드 메모리에 따라 6 GiB master 1536Mi + 512Mi, 4 GiB master 768Mi + 256Mi, 워커 512Mi + 512Mi/256Mi) k3s 자체 `eviction-hard` 기본값이 빠뜨린 `memory.available<300Mi` 퇴거 기준을 되살리는 kubelet drop-in을 쓴다. master-1 실측: k3s-server가 스케줄러가 계산하지 않는 1.6 GiB를 써서 가장 꽉 찬 master-1이 가장 비어 보였고, 메모리 퇴거가 없어 커널 OOM killer가 대신 동작했다(2026-11-30, 2026-12-01). Flink JobManager와 TaskManager도 컨트롤 플레인 노드를 피한다(`flink.avoidControlPlane`, 기본 true). 기존 클러스터는 `scripts/cluster/apply-kubelet-reserve.sh`를 쓴다(기본은 계획만, 파드 요청이 들어가지 않으면 거부, kubelet이 변경을 보고할 때까지 대기).
- 테스트·문서 정리(2026-12-01): `tests/13`이 약 3% 확률로 exit 141로 실패하던 문제를 고쳤다(FlinkDeployment 추출의 awk 두 개 파이프를 출력이 바이트 단위로 같은 awk 하나로 바꿔 `pipefail`에서 SIGPIPE가 나지 않는다). `tests/34`는 세그먼트 이름일 때만 WAL 거리를 판정하고(`.history` 파일이면 캐스트 오류 대신 "알 수 없음"), 2세그먼트 뒤처짐은 한 번 다시 읽은 뒤 판정하며, 누락 테이블 목록에서 `| head`를 쓰지 않는다. Colima 가이드는 CDC 슬롯을 잃으면 변경 이벤트도 잃고 검토된 재스냅샷 절차가 필요하다고 바로잡았다. PII 결정 D3(분석가 `lake.customers` 거부 유지)과 D4(기본은 `null` 마스크, `hash`는 별도 승인된 예외에만)를 결정됨으로 기록했다(소유자, 권장안, 2026-12-01).
- 공급망(#103, D-UPS-1..6): 노드 부트스트랩이 더 이상 가변 원격 스크립트를 셸로 파이프하지 않는다. Helm v3.16.4는 아키텍처별 정확한 릴리스 tarball에서, k3s 설치 스크립트는 `v1.36.6+k3s1` 태그에서 받으며, 둘 다 `configs/upstream-artifacts.sha256`에 SHA-256으로 고정해 `fetch_verified`로 가져온다(fail-closed). k3s 바이너리는 여전히 승인된 채널(D16)로 결정되며, 이제 owner·reason·issue가 있는 문서화된 예외다. `check-upstream-artifacts.py`는 `csp/`도 검사하고, `fetch_verified` 밖에서 파일로 내려받는 `curl`/`wget`, `--require-hashes` 없는 Dockerfile `pip install`, 예외 없는 채널 기반 k3s 설치를 거부하며, 오래되었거나 필드가 빠진 예외도 실패시킨다. 데모 clickstream 이미지는 해시와 함께 설치한다. `verified-fetch.sh`는 구버전 `mawk`(Debian bookworm)가 모르는 `{64}` 정규식 반복을 더 이상 쓰지 않는다. bookworm 검증 컨테이너에서 게이트가 실패하던 원인이다. 예외는 규칙 하나에만 적용되고(`k3s-channel`만 예외를 받음) 따라서 `curl | sh`를 다시 들여보낼 수 없다. 게이트는 백슬래시 이어쓰기를 합치고 `sudo`/`env`/프로세스 치환/`sh -c "$(curl ...)"`/리다이렉트/`--remote-name`/`kubectl --filename=URL` 형태를 잡으며, Dockerfile은 `RUN` 조각마다와 `ADD` URL을 검사하고, 설치 스크립트 URL과 새 `VERSIONS.md` 행(Helm CLI v3.16.4, k3s 설치 스크립트 v1.36.6+k3s1)을 잠금 파일과 맞춘다. 줄 단위 휴리스틱이라 변수에 담긴 URL과 다른 언어 안의 다운로드는 잡지 못한다.
- Debezium Connect를 컨트롤 플레인 노드에서 떼고 worker가 겹치지 않게 교체한다(`maxSurge: 0`)(D-CDC-NODE-1, D-CDC-RECREATE-1, #525). 2026-12-01 대체 Connect 파드가 `master-1`에 잡혀 System OOM을 냈다(MetalLB, Alertmanager, Connect 자신이 OOMKilled). 유일한 노드가 컨트롤 플레인인 단일 노드 클러스터는 `debezium.avoidControlPlane: false`로 둬야 하며, 아니면 Connect가 Pending으로 남는다. `tests/02`는 리밸런스 뒤 RUNNING을 최대 90초 기다린다.
- Kafka 브로커 순차 재시작 뒤 CDC가 모르게 멈추지 않게 했다(#521 후속). 2026-12-01 브로커 재시작 뒤 `shop-cdc` 커넥터가 UNASSIGNED로 남고 태스크가 멈췄는데, `tests/02`는 태스크 상태만 봐서 통과했다. 이제 `tests/02`는 커넥터 RUNNING, 해석 가능한 worker id, 활성 복제 슬롯, shop 생성기가 쓰는 동안 CDC 끝 오프셋 증가도 요구한다. Debezium Connect는 파드 IP를 광고하고(D-CDC-ADV-1; Cilium에서 이미지가 `cilium_cni:eth0`을 광고해 worker id가 `null:-1`이었다), `shop-cdc`가 약 10분 UNASSIGNED나 FAILED면 liveness probe가 Connect를 재시작한다(D-CDC-LIVE-1). 적용하면 Connect가 한 번 재시작한다.
- SeaweedFS 쓰기를 동기화한다(D-FSYNC-4, #412). SeaweedFS 4.41은 S3 PUT 경로에서 fsync를 하지 않아, 응답한 객체(Flink HA 핸들, Iceberg 파일, PostgreSQL 백업)가 페이지 캐시와 함께 사라질 수 있었다. SeaweedFS 기동 전에 init 컨테이너 두 개가 데이터 볼륨에 파일시스템 sync 속성(`chattr +S`)을 건다: `sync-data-dir`(root, capability 없음, root 소유 `/data` 자체)와 `sync-data-files`(uid 1000, capability 없음, 안쪽 전부). BusyBox `chattr`는 실패해도 0으로 끝나므로 각 단계가 결과를 확인하고 실패하면 기동을 막는다. 같은 명령·신원으로 worker-3에서 스크래치 크래시 테스트: 대조군은 전부 잃는 동안 응답한 객체를 모두 보존, 8 MiB 객체는 약 5% 느리고 6.6 KB 객체는 약 두 배 느림. 롤백: `seaweedfs.syncWrites: false`. 다루지 않은 것: 실제 전원 차단, 플랫폼의 쓰기 처리량.
- governance JVM(OpenMetadata 서버, `openmetadata-migration` 훅, OpenSearch)이 더 이상 컨트롤 플레인 노드에 스케줄되지 않는다. `node-role.kubernetes.io/control-plane` `DoesNotExist` required 노드 어피니티를 갖고(D-GOV-NODE-1, #516), `openmetadata.avoidControlPlane`(기본값 `true`)으로 켜고 끈다. 2026-11-30에 이 JVM들이 5.25Gi `master-1`을 System OOM으로 몰았다. OpenMetadata를 켠 단일 노드 클러스터는 이 값을 `false`로 둬야 하며, 그렇지 않으면 파드가 Pending으로 남는다. 라이브 검증 전이다.
- OpenSearch 인덱스 런북(`docs/runbooks/opensearch-index-pvc-ko.md`): 2026-11-30 랩 롤아웃을 기록했다. 이 롤아웃에서 컨트롤 플레인 노드 `master-1`(5.25Gi)의 메모리가 소진됐다. 롤아웃의 마이그레이션 훅 JVM과 이어진 CLI 재색인 JVM이 그 노드에서 돌았고, 노드는 System OOM 이벤트 9건을 남기며 manager-web, alertmanager, openfga, OpenMetadata 서버, MetalLB 컨테이너를 죽였다. 런북은 이제 서버 안 재색인(UI, 실행해 보지 않음)을 권장하고, CLI 재색인 전에 노드 메모리 확인을 요구하며, 힙을 제한한 CLI 명령은 노드 OOM kill이 이어지던 중에 한 번 완료된 대안으로만 남긴다. governance JVM이 어디에 스케줄되는지는 미해결 문제로 기록했다(#408).
- Flink HA 핸들 가드(`repair` 모드): 결과를 알 수 없는 삭제(패치 전송 뒤 타임아웃·연결 끊김·5xx 응답)에서는 백업 항목을 지우지 않고 남긴다. API 서버가 실제로 삭제를 적용했더라도 저장본이 남는다. 명확한 4xx 거부일 때만 항목을 지운다.
- 깨진 Flink HA 체크포인트 핸들을 JobManager 시작 전에 찾아낸다(#412, D-FHA-1). JobManager init 컨테이너(`ha-handle-guard`)가 콜드 부트 뒤 API 서버와 저장소를 기다린 다음(최대 `startupWaitSeconds`, 기본 600초) 보존된 모든 `checkpointID-*` 핸들의 객체를 읽어 본다. 객체가 유예 시간(기본 300초) 내내 읽히지 않으면서(404, 빈 본문 또는 잘린 본문) `jobGraph-*` 대조 객체는 정상으로 읽히면 깨진 것으로 확정한다. 기본값 `report` 모드는 이를 정확한 복구 명령과 함께 로그에 남길 뿐 아무것도 바꾸지 않으므로, 운영자가 런북을 실행할 때까지 JobManager는 계속 재시작한다. 선택 사항인 `repair` 모드는 값을 ConfigMap `flink-cluster-ha-guard-backup`에 저장하고 키를 제거해 잡이 그 체크포인트의 상태 없이 재시작하게 한다. 이 모드는 라이브에서 실행해 본 적이 없다. `flink.haHandleGuard.mode=off`로 가드를 뺀다.
- 부트스트랩이 오퍼레이터를 설치하기 전에 차트 소유 ephemeral-storage LimitRange를 먼저 적용한다(D-ES-LR-2, #408). Strimzi·Flink 오퍼레이터 파드는 차트 동기화보다 먼저 떠서, 새 클러스터에서는 첫 재시작 전까지 ephemeral-storage 제한이 없었다. 기존 클러스터는 해당 파드가 교체될 때까지 그대로다.
- Manager 아키텍처 화면: 같은 서비스를 쓰는 파이프라인 단계(예: `svc-iceberg` 뒤의 Iceberg 테이블 두 개)가 각각 별도 그래프 노드를 갖는다. 이전에는 노드 ID가 같아 그래프에서 하나로 겹치고 클릭하면 항상 첫 단계가 열렸다.
- OIDC 콜백의 state가 탭에 없을 때(브라우저 뒤로 가기로 Keycloak에 돌아간 경우, 콜백 URL 새로고침·북마크, 다른 탭에서 로그인 완료, 로그인 화면을 15분 넘게 둔 경우) Manager 로그인이 "로그인에 실패했습니다: No matching state found in storage"에서 멈추지 않는다. 로그인을 한 번 자동으로 다시 시작하고(Keycloak SSO 쿠키가 있으면 입력 없음), 5분 안에 다시 나면 루프 대신 안내 문구와 로그인 버튼을 보여 준다(D-MLOGIN-5).
- Superset Deployment가 설정 Secret이 바뀌면 재배포되도록 했다(`checksum/config`). `superset_config.py`는 subPath 마운트라, 2026-11-29 D-SSQL 역할 매핑 변경은 수동 재시작 뒤에야 반영됐다.
- 상점 생성기 주문 수명주기: 주문은 `PENDING`으로 생성되고 `PENDING -> SHIPPED -> COMPLETED`(또는 `PENDING -> CANCELLED`)로만 진행하며 금액은 바뀌지 않는다. 이전에는 업데이트마다 상태와 금액을 무작위로 다시 써서(배송 시 주문 금액이 바뀌고 `COMPLETED`가 `PENDING`으로 되돌아감) 생성기를 켜면 골드 `completed_revenue`가 의미를 잃었다. dbt 문서에 골드 날짜가 최신 갱신 시각의 UTC 달력 날짜임을 명시했다.
- Lakekeeper 카탈로그에서 Manager 쿼리 워크스페이스가 테이블을 하나도 보여 주지 않던 문제를 `kind=table` 요청으로 고쳤다(#452).
- `postgres-main` 연결 예산: `max_connections` 200과 OpenMetadata·OpenFGA 풀 상한으로 OpenMetadata 마이그레이션 훅이 beluga-data 동기화를 멈추지 않게 했다(#456).
- Superset 메타데이터를 파드 교체 때마다 사라지던 파드 내부 SQLite 대신 전용 Postgres `superset` DB에 저장한다(#457). 대시보드 import는 새 파드가 Ready가 된 뒤에만 돈다(#458).
- `db-roles-setup` 훅 역할에 CREATEDB가 없어 `superset`·`openfga` DB를 CNPG `Database` 리소스로 선언했다(#457, #459).
- 선택적 shop-gen을 모든 다른 sync wave 뒤에 배치하고 UPDATE 시 시드 고객·주문을 보존한다. 집계 health와 sync 대기를 구분하고 오프라인 회귀 검사를 추가했다. 라이브 동작은 미검증이다.
- #428 경보 후속: 메모리 입력 15분 부재 warning과 동일 노드 critical 중 warning 억제를 추가한다. 의도된 컨트롤러 한정 재시작 범위를 유지하고 오프라인 회귀 검사로 계약을 강제한다. 라이브 검증 대기.
- Flink HA·checkpoint 공통 접두사에 SeaweedFS fsync를 적용·검증하는 멱등 Sync hook과 정적 경로 불일치 fixture, 실패 폐쇄 라이브 검사를 추가한다(#412). 내구성 취약 창을 줄이며 손상 핸들을 복구하지는 않는다.
- 라이브 검증 후속 수정(#412): Go 타임스탬프 소수부를 Python 3.10에 맞게 정규화하고, Flink CRD가 있으면 리소스 누락을 실패로 처리하며, TLS 3단계 배선을 오프라인으로 검증한다.

### Security
- D-UPS-8 (#103): 차트 Pod 시작 시 설치하는 네 패키지를 완전 고정한 universal SHA-256 잠금으로 교체하고 읽기 전용 ConfigMap으로 제공한다. Airflow는 공식 버전/Python constraints로 해석한다. 렌더 게이트는 명시적 컨테이너 및 canonical 명령 allowlist를 사용하고(명령은 셸 명령 경계로 정확히 한 번 나타나야 하며 어떤 정규화 형태에도 다른 설치 단어가 남으면 안 된다) 오퍼레이터 CRD Pod spec, lifecycle 훅, exec 프로브, ephemeral 컨테이너를 값 프로필별로 재귀 검사하며, 잠금 마운트와 ConfigMap의 바이트 일치, 잠금 줄의 해시 외 pip 옵션 금지를 검증한다. 우발적이거나 검토되지 않은 매니페스트 드리프트를 막지만 의도적 런타임 난독화 방어는 아니며 독립 리뷰가 담당한다. uv 0.9.11 고정과 14일 냉각 기간은 유지한다. 검증: 회귀 fixture와 차트 렌더. 정확한 이미지 네 개의 native linux/arm64 dry-run은 이전에 확인했다. 라이브 Pod 동작은 미검증.

- k3s를 정확한 릴리스 `v1.36.6+k3s1`로 고정한다(D-UPS-7, #103; 소유자 승인 권장안, D16 채널 설치 대체). 노드 부트스트랩이 `k3s`(amd64) 또는 `k3s-arm64`를 `configs/upstream-artifacts.sha256`에 기록된 SHA-256(릴리스 체크섬 파일·로컬 재계산과 일치, 실행 중인 arm64 노드의 바이너리와 동일)으로 `fetch_verified`를 거쳐 받고, 고정된 설치 스크립트를 `INSTALL_K3S_SKIP_DOWNLOAD=true`로 실행한다. 그래서 바이너리를 같은 릴리스의 체크섬 파일과만 대조하지 않는다. 업스트림 아티팩트 게이트의 마지막 예외가 사라졌다: 채널 설치나 `INSTALL_K3S_SKIP_DOWNLOAD=true` 없는 설치 스크립트 실행은 CI에서 실패하고, `K3S_VERSION`·잠금 파일·`VERSIONS.md`의 k3s 행이 같은 릴리스를 가리켜야 한다. 실행 중인 노드는 바뀌지 않는다.
- D-UPS-7 후속(#528 리뷰): `check-upstream-artifacts.py`가 같은 줄에 `INSTALL_K3S_SKIP_DOWNLOAD=true`(또는 고정한 `install.sh`가 바이너리 다운로드 생략으로 다루는 `binary`)가 없는 k3s 설치 스크립트 실행을 모두 거부한다: `K3S_URL`/`K3S_TOKEN`만 준 조인, 맨 `sh "${K3S_INSTALLER}"`, `bash`/`env`/`sudo`/절대 경로 셸, 설치 스크립트 직접 실행, `export INSTALL_K3S_*` 형태. `VERSIONS.md` Kubernetes 행이 고정한 k3s 릴리스를 가리키는지도 검사한다. 업그레이드 절차(부트스트랩 주석, `VERSIONS.md`, 업그레이드 절차 D6)에 k3s 올림이 건드리는 모든 곳(Kakao egress 점검 URL 포함)을 적었고, 설계서(D16)와 취약점 평가 트리거의 낡은 채널 표현을 고쳤다.
- Kafka에 SCRAM-SHA-512 인증을 쓰는 내부 TLS 리스너(`tls`, 포트 9095)를 평문 9092 리스너와 나란히 추가해, 클라이언트를 하나씩 옮길 수 있게 했다(D-KTLS-1, #6). 클릭스트림 생성기를 먼저 옮겼다(D-KTLS-2). 자체 KafkaUser로 TLS 연결하고, Strimzi cluster CA로 브로커를 검증하며, 평문으로 되돌아가지 않고 기동을 거부한다. 리스너 보안 게이트는 동결된 평문 리스너마다 담당자와 재검토 기한을 요구하고, 아직 9092를 쓰는 클라이언트 목록을 정확히 고정한다(D-KTLS-3). 리스너를 추가하면 브로커 세 개가 하나씩 재시작하며, 복제 계수 1인 토픽은 재시작마다 잠깐 쓸 수 없다. 전환 순서: `docs/kafka-tls-migration-ko.md`. 롤백: `strimzi.scramTlsListener.enabled: false`.
- Trino가 bearer JWT를 로컬 검증(`use-userinfo-endpoint=false`)하고 토큰을 발급하는 모든 realm 클라이언트가 audience를 싣게 해, 다른 서비스용 토큰(예: Lakekeeper, Grafana 로그인 토큰)을 Trino에 재사용할 수 없게 했다(#454).
- Manager 이미지 핀 `sha-8f39078b25fc2ca7e63214e33f751ffa149c05a0` 갱신으로 `hono` 4.13.16(#421)을 배포한다.

## [0.2.0] - 2026-11-14

### Added

- [Colima 단일 노드 실습 안내](docs/colima-single-node-ko.md): macOS API·게이트웨이 접근,
  라이브 테스트 조건, Vagrant와의 차이, 비정상 종료 후 복구.
- `csp/kakao-cloud/` 아래 Kakao Cloud 배포 경로 추가(OpenTofu VPC/VM/NLB/bastion,
  `kakao-up.sh` 부트스트랩, ArgoCD 오버레이). 사설 노드는 bastion squid 프록시로
  egress 하고, 게이트웨이는 NLB -> 워커 NodePort 31080/31443 -> APISIX 로 노출한다.
  기본 Vagrant 경로와 `beluga-platform` 기본 렌더는 바뀌지 않는다. 2026-10-16
  에 라이브 apply 1회로 검증했다(Fixed 참고).
- Kakao Cloud 공인 IP 를 VM/NLB 재생성에도 고정(D-KAKAO-12): bastion 은 독립 network interface 를
  쓰고 두 `kakaocloud_public_ip` 리소스는 `related_resource` 변경을 무시한다. 교체 후 NLB
  재연결은 콘솔 수동 단계다(`csp/kakao-cloud/README.ko.md`). 2026-10-16 라이브 검증 완료.
- Kakao Cloud 는 Vagrant 의 `local.beluga.internal` 과 분리된 자체 플랫폼 도메인
  `kakao.beluga.internal` 을 쓴다(`gitops/values/domain-kakao.yaml`, terraform `base_domain` 과의
  일치를 `tests/19` 가 검증).
- Beluga Manager 가 클러스터에서 `manager.<baseDomain>` 뒤로 동작하며 Keycloak PKCE 로그인과
  bearer JWT API 인증을 쓴다. Manager 이미지는 `main` 에서 GHCR 로 빌드·게시하고(arm64 는
  네이티브 러너, #359) 차트에 다이제스트로 고정한다. 미인증 사용자는 곧바로 SSO 로그인으로
  이동하고(#342), 사용자 메뉴는 검증된 액세스 토큰의 그룹을 `GET /api/v1/me` 로 보여 준다(#348).
- Manager 가 픽스처 대신 라이브 플랫폼 상태를 읽는다: Kubernetes API 의 서비스 상태·이벤트(#347),
  개요 화면의 워크로드·리소스·정책·감사 결정(#365, 결정은 admins 전용), Flink 파이프라인(#344),
  Grafana/VictoriaMetrics 상태(#366), describe 전용 서비스 아이덴티티를 통한 Lakekeeper
  데이터 자산 이름(#372,
  [ADR-0010](docs/adr/0010-manager-lakekeeper-read-identity-ko.md)). 로컬 개발은 가짜 upstream 으로
  동작한다(#252).
- GitHub PR 을 통한 SSO 변경 요청(ADR-0009,
  [manager/docs/adr](manager/docs/adr/0009-sso-change-requests-via-git-pr-ko.md) 참고):
  `gitops/values/sso.yaml` 기반 읽기 전용 SSO 보기(라벨 형식, `BASE_DOMAIN` 으로 해석), 감사 DB 와
  미리보기/제출(3단계), 리컨사일러·취소·UI 를 갖춘 GitHub App PR 작성기(4단계). 라이브 인수
  테스트는 `tests/23`, `tests/24`.
- 게이트웨이·애플리케이션 SSO([ADR-0006](docs/adr/0006-gateway-sso-oidc-architecture-ko.md)):
  자체 로그인이 없는 UI 에 게이트웨이 OIDC, ArgoCD SSO(D-SSO-1..4), Flink·filer 라우트별
  `allowedGroups`(D-MSSO-14), OpenMetadata·Airflow·Trino UI·Lakekeeper UI 의 앱 수준 로그인 정상화,
  Beluga 브랜드 Keycloak 로그인 테마(#343).
- dbt Core 변환 계층([ADR-0007](docs/adr/0007-dbt-core-transformation-layer-ko.md), #95):
  DuckDB CI 와 다이제스트 고정 런타임 이미지(#381), `silver_shop`/`gold_shop` 으로 권한이 제한된
  `svc-dbt` 서비스 아이덴티티로 클러스터 안에서 도는 Airflow DAG `dbt_shop_medallion`(#382,
  `tests/27`), `gold_shop.dbt_run_audit` 의 노드별 실행 감사(#395).
- Iceberg 테이블 유지보수가 프로시저 전용 아이덴티티로 동작한다
  ([ADR-0008](docs/adr/0008-iceberg-maintenance-service-identity-ko.md), #387): Keycloak 클라이언트
  `maintenance` 와 `maintainers` 그룹은 정책 컴파일러의 와일드카드 없는 `procedureGrants` 로 테이블
  5개의 `optimize`, `expire_snapshots` 만 실행할 수 있다(`tests/28`). 이 DAG 는 그전까지 한 번도
  실행되지 못했다.
- 데이터 계약 도구: `lake.events_enriched` 의 ODCS 계약과 DDL 드리프트 검증기(#91), OpenAPI
  소스 계약 드리프트 검증기(#78), 커넥터 사전 점검이 있는 shop CDC 소스 매니페스트(#71), Flink SQL 에서
  뽑는 정적 컬럼 단위 리니지(#88). dbt 리니지 가시화와 Silver 게시 게이트는 문서로 제안했다(#396).
- 관측성: `grafana.<baseDomain>` 의 VictoriaMetrics 와 Grafana(SSO 전용, 그룹별 롤 매핑, #366;
  Grafana AGPL-3.0 예외는 라이선스 리뷰로 기록), 노드 파일시스템·PVC 사용량·CDC 복제 슬롯 WAL 규칙을
  갖춘 vmalert + Alertmanager([ADR-0011](docs/adr/0011-alerting-vmalert-alertmanager-ko.md), #408,
  `tests/31`).
- 48/64GB 프로파일 컴포넌트(OpenMetadata, Trino 워커)를 `gitops/values/profile-full.yaml` 과
  `gitops/profiles/full` 오버레이로 ArgoCD 가 관리한다(#333). 프로파일을 전환할 때 부트스트랩은
  루트 Application 만 적용한다.
- Flink 가 커넥터 JAR 이 들어 있는 Beluga 이미지로 동작해, 파드 시작 시 Maven Central 에서 더 이상
  내려받지 않는다(#361, #362, #364).
- CI: 매주 GitHub Actions 연구 증거 백필(#375), manager compose 런타임 스모크 테스트, Dependabot 이
  semver-major Docker 베이스 업데이트를 무시.

### Fixed

- 라이브 테스트 수정(#413): `tests/01`은 `EXPECTED_NODES`(기본 4)를 받아 Colima에서
  1로 설정할 수 있고, `tests/03`은 Flink가 선언되어 있으나 내려가 있으면 건너뛰지 않고
  실패한다. `tests/10`의 부정 TLS 검사는 공개 루트 번들을 사용하는 OpenSSL로
  macOS 로그인 키체인 신뢰와 독립적으로 수행한다.
- Kakao Cloud 첫 라이브 apply(2026-10-16) 수정: VPC 에 인터넷 게이트웨이 연결(D-KAKAO-13, 공인 IP
  연결이 409 로 실패), 서브넷을 `0.0.0.0/0 -> igw` 라우트 테이블로 연결(D-KAKAO-14, bastion SSH
  타임아웃), squid 용 bastion 로컬 dnsmasq 에서 AAAA 필터(D-KAKAO-15, IPv6 로 `CONNECT` 503),
  `bastion_ip_offset` 기본값 11 + validation(`.5` 는 Kakao 예약). LB 모듈은 네트워크와 bastion
  NIC 뒤에 만들어진다.
- `tests/01-cluster-health.sh` 가 게이트웨이 노출 모드(`BELUGA_LB_MODE` 또는 라이브
  `apisix-gateway` Service 타입)를 따른다: NodePort 모드는 MetalLB 가 필요 없고 80:31080/443:31443 을 기대한다.
- Kakao Cloud bastion: VPC DHCP DNS(169.254.169.253)가 모든 VM 에서 타임아웃 나(두 번째 배포,
  2026-10-16) cloud-init `packages` 가 실패하고 squid 가 뜨지 않았다. 이제 `bootcmd` 가
  `bastion_upstream_dns`(기본 1.1.1.1, 8.8.8.8; `[]` 이면 비활성)를 systemd-resolved 에 추가한다(D-KAKAO-16).
  `user_data` 변경만으로는 기존 bastion 이 교체되지 않으므로 `-replace` 한다.
- CDC 복제 슬롯 WAL 증가(#399, #401): 2026-11-12 에 `shop` DB 가 한가한 사이 Debezium 슬롯이 WAL
  22.85 GB 를 붙잡았고, 디스크가 가득 차 모든 네임스페이스의 파드가 축출됐다. 이제 Debezium 이 10초
  하트비트를 쓰고, CNPG 에 `max_slot_wal_keep_size=1GB` 를 두며(뒤처진 슬롯은 무효화되어 재스냅샷이
  필요), debezium-connect 는 콘솔 로그와 ephemeral storage 상한을 가지며, `tests/29` 가 슬롯 상태와
  노드 여유 공간을 확인한다. 사고 기록은 `research/incidents/2026-11-12-cdc-slot-wal-disk-pressure`.
- Flink 가 JobManager 재시작을 견딘다: Kubernetes HA 와 SeaweedFS 의 내구 체크포인트, 커밋된
  오프셋에서 재개하는 Kafka 소스로, 재제출해도 토픽을 처음부터 다시 읽어 Iceberg 에 중복 적재하지 않는다(#350).
- ArgoCD 가 Sync 훅만 바뀐 변경도 감지한다: 각 차트가 훅별 해시를 담은 `*-hook-revision` ConfigMap 을
  렌더링해, 그런 커밋도 Application 을 OutOfSync 로 만들고 훅을 다시 실행한다(#404).
- 라이브 dbt 실행에서 나온 문제 수정: Keycloak 26 매퍼 기본값으로 인한 keycloak-clients 크래시 루프
  (D-DBT-12), Trino 시스템 메타데이터 규칙(D-DBT-13), dbt-trino TLS 검증 활성화(D-DBT-14),
  Airflow 파드 오퍼레이터의 analytics 파드 이벤트 읽기 권한(#383, #384, #385).
- Iceberg 유지보수 정책을 Trino 라이브 입력 형태에 맞춤: 대문자 프로시저 이름, `optimize` 가 계획하는
  0개 컬럼 스캔(#391, #393).
- OpenMetadata 는 마이그레이션 훅이 끝난 뒤에만 롤아웃된다(#329). 신규 설치에서 `beluga-manager` 의
  누락된 기본 scope 를 부여한다(#331). Trino 는 설정 변경 시 롤링되고 OpenMetadata 인증 설정은 다시
  시드된다. 클라이언트 origin 은 교체 방식으로 reconcile 하고 도메인별 호스트를 갖는다. Airflow 는
  LocalExecutor 를 유지한다.
- Manager compose 웹 컨테이너가 실제 nginx 설정(CSP, SPA 폴백)을 서빙하고, Vite 개발 서버는
  루프백에만 바인딩한다(#252).
- 데모 `clickstream-gen` 이미지가 차트의 producer 스크립트로 빌드된다.

### Changed

- 버전 인벤토리에서 Flink operator 1.15.0 릴리스 태그와 공식 Helm 차트 기본 이미지(repository `ghcr.io/apache/flink-kubernetes-operator`, tag `79d730b`)를 구분했다. 차트 아카이브와 실배포를 대조했다.
- `csp/kakao-cloud` 에 라이브 검증 결과(공인 IP 고정, import, NLB 소스 IP, 테스트, 부트스트랩
  시간)와 운영 주의를 문서화했고, `tests/19` 가 새 계약을 검증한다.
- `csp/kakao-cloud` 에 배포 시간 실측(apply 약 8분, `kakao-up.sh` 21분, 전체 약 38분)을
  기록하고 기존 부트스트랩 약 13분 추정치를 대체했다.
- 두 차트 전반에 ephemeral storage 상한을 적용했다(#403, #408; 산정 근거는
  [docs/ephemeral-storage-bounds.md](docs/ephemeral-storage-bounds.md)): 디스크 기반 `emptyDir` 마다
  `sizeLimit`, 모든 컨테이너에 ephemeral-storage request/limit, KubernetesPodOperator·CNPG·Flink 잡
  파드에도 상한, 차트 소유 네임스페이스에는 ephemeral-storage LimitRange 기본값. 단일 인스턴스 CNPG
  클러스터 둘 다 이 변경이 sync 될 때 재시작된다.
- Dockerfile 베이스 이미지를 다이제스트로 고정(#103)하고, Trivy HIGH 발견 사항을 차단 조건으로 바꿨다(#117).
- 일상적인 의존성 업데이트(Manager npm 패키지, GitHub Actions)는 Dependabot 으로 머지했으며 항목별로 적지 않았다.

### 보안

- VictoriaMetrics 관리 엔드포인트(`delete_series`, `snapshot`, `flags`, `pprof` 등)는 부트스트랩이 생성한
  Secret 의 랜덤 키를 요구한다(#369).
- keycloak-clients 가 클라이언트 시크릿 접두사를 더 이상 로그에 남기지 않는다(#386). 아이덴티티 부트스트랩
  검사기는 시크릿에서 파생된 출력을 거부하고 taint 를 전파한다(#394).
- Airflow, Superset, flink-sql-submit, OpenMetadata init 컨테이너의 루트 파일시스템을 읽기 전용으로
  전환(#117, KSV-0014).
- Manager 감사 결정은 `admins` 그룹으로 제한(#365). dbt, Iceberg 유지보수, Manager 카탈로그 리더의
  서비스 아이덴티티는 각자의 시크릿과 권한 범위로 한정된다.

### 알려진 제한

- 비정상 스토리지 유실 뒤 읽을 수 없는 체크포인트 핸들이 남으면 Flink HA는
  자동 복구하지 못한다. 아직 Flink 알림도 없다(#412).
- 0.1.0 이후의 변경은 단일 노드 colima k3s 클러스터에서 라이브로 검증했다. Vagrant 멀티 노드 기준
  환경에서의 재검증은 미뤄 두었다.
- Alertmanager 는 null receiver 로 배포된다: 알림은 발화되고 Grafana·Alertmanager 에서 보이지만, 알림
  채널을 설정하기 전에는 어디로도 전달되지 않는다(#408).
- 네임스페이스 LimitRange 기본값은 파드가 생성될 때 적용된다. 업그레이드 전에 이미 있던 오퍼레이터 생성
  파드는 재시작하기 전까지 상한이 없다.
- 위험을 수용한 이슈 #6(Kafka TLS 전용·인증)과 #103(빌드 의존성 fail-closed)은 계속 열려 있다.

## [0.1.0] - 2026-10-15

첫 태그 릴리스.

### 추가

- 핵심 데이터 플랫폼: Kafka(+CDC) -> Flink -> Iceberg 레이크하우스 ->
  Trino/Superset -> Airflow, Vagrant + k3s + ArgoCD GitOps로 배포. 클린 인스톨
  E2E까지 검증 완료.
- 엔드투엔드 데모 2종: 합성 클릭스트림 이벤트 파이프라인, Postgres CDC 파이프라인.
- 게이트웨이와 인증: APISIX가 HTTP UI를 `*.local.beluga.internal`로 통합, Keycloak +
  OpenLDAP이 SSO와 계정 제공, OpenFGA 기반 Lakekeeper 인가(#159).
- `manager/` 컨트롤 플레인(TypeScript npm workspaces: `domain-api`, `policy-compiler`,
  `web`) — `beluga-manager`에서 이 리포로 통합(#261,
  [ADR-0005](docs/adr/0005-consolidate-beluga-manager-into-monorepo-ko.md)).
- 정책 컴파일러: `policies/`의 선언 YAML을 OPA Rego(`trino.rego`), `db-roles.sql`의
  생성 구간, Keycloak 산출물로 컴파일. seam 테스트
  `tests/14-policy-compiler-seam.sh`가 리포 안에서 재컴파일해 생성물 diff를 검증.
- 태그 트리거 릴리스 파이프라인(#100, #181): main 포함 여부, 취약점 스캔,
  `make lint`·`make validate`(라이선스 변경 게이트 포함)를 게이트로 통과한 뒤
  CycloneDX SBOM, 라이선스 인벤토리, 플랫폼 자산 인벤토리, 체크섬 증거 번들과
  GitHub 빌드 프로비넌스를 생성. `docs/development.md`의 "Release evidence" 참고.
- 독립 리뷰 머지 게이트: SHA에 묶인 `independent-review` 커밋 상태(#201,
  `scripts/ci/mark-review-pass.py`).
- 부트스트랩 시점 랜덤 자격증명 생성 후 Kubernetes Secret 저장(리포에 자격증명
  커밋 없음 — [SECURITY-ko.md](SECURITY-ko.md) 참고).
- 라이브 클러스터 이미지 대상 SBOM 생성(`scripts/generate-sbom.sh`).
- OpenForge 컴플라이언스 베이스라인: 이중 언어 문서 세트, `docs/adr/`, GitHub
  템플릿, CI 워크플로(lint, 정적 검증, 문서/ADR 페어링 검사, 공급망 정책 검사,
  IaC 정적 분석).

### 보안

- APISIX 요청 크기 제한(#165), PostgreSQL 백업 보존 기간(#166).

### 알려진 제한

- 정책 컴파일러 산출물을 클러스터에 실제 배포·검증하는 단계(Trino LDAP 그룹
  프로바이더, 정책 컷오버, Superset 롤 매핑, 카탈로그 브라우징 갭)는 아직 남아
  있다. 이번 릴리스에서 라이브 스위트(`tests/01`-`18`)는 2026-10-15 로컬 클러스터에서
  통과했지만, 위 경로는 정적으로만(그룹명 seam, `tests/14`) 다루고 종단 간 검증은 하지
  않는다.
- Kafka 리스너의 TLS 전용·인증 적용은 아직이다(#6). 플랫폼은 단일 호스트 로컬 랩
  네트워크를 전제로 한다.
- 빌드 의존성·업스트림 아티팩트 fail-closed 검증은 미완료(#103). 라이브 클러스터
  대비 이미지 다이제스트 증명과 태그 서명은 릴리스 증거에 포함되지 않는다.

개발 중 발견·수정한 결함의 상세하고 날짜별인 기록은
[docs/mistakes-log.md](docs/mistakes-log.md)를 참고한다.

[Unreleased]: https://github.com/dasomel/beluga/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/dasomel/beluga/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/dasomel/beluga/releases/tag/v0.1.0

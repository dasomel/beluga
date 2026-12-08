# Beluga Component & Image Versions

이 문서는 Beluga 데이터 플랫폼에서 사용하는 모든 K8s 및 데이터 스택 컴포넌트, 오퍼레이터, 이미의 **단일 원천 (Single Source of Truth)**이다.
모든 Helm 차트 values 및 매니페스트는 본 문서의 버전을 참조한다. 라이선스 열도 이 원칙을 따른다 — 개별
컴포넌트의 라이선스 사실을 다른 문서에 중복 기재하지 않고, [LICENSE](LICENSE)/[NOTICE](NOTICE)가 본 표를
가리킨다. 허용 라이선스와 자체 프로젝트 표식은 [machine-readable 정책](policies/license-policy.yaml)에서 관리한다.

---

## 1. 인프라 & 플랫폼 컴포넌트

| 컴포넌트 | 버전 | Helm 차트 / 이미지 | 라이선스 | 비고 |
|----------|------|--------------------|----------|------|
| Kubernetes | v1.36.6 (k3s v1.36.6+k3s1) | - | Apache-2.0 | k3s 확정 (D16, 2026-08-10 승인). 2026-12-01부터 채널 대신 정확한 릴리스 고정(D-UPS-7) — 버전은 아래 k3s 행과 `02-k8s-init.sh`의 `K3S_VERSION`. 부트스트랩 Pod DNS 점검 파드 이미지(D-UPS-17, 태그 1.36 그대로 2026-12-08 레지스트리의 멀티아치 인덱스 digest로 고정) `scripts/cluster/10-dnsmasq.sh IMAGE busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662` — busybox는 컴포넌트 행이 없다(행 추가는 라이선스 정책·NOTICE·SBOM 결정이라 오너 결정) |
| Helm CLI (bootstrap) | v3.16.4 | - | Apache-2.0 | 노드 부트스트랩(`03-cni-metallb.sh`)이 아키텍처별 릴리스 tarball을 SHA-256 고정으로 설치(`configs/upstream-artifacts.sha256`, D-UPS-2). CI 렌더 Helm pin과 같은 버전 |
| k3s installer script | v1.36.6+k3s1 | - | Apache-2.0 | `02-k8s-init.sh`가 이 태그의 `install.sh`를 SHA-256 고정으로 실행(D-UPS-3). `INSTALL_K3S_SKIP_DOWNLOAD=true`로 아래 바이너리를 설치한다(D-UPS-7) |
| k3s binary | v1.36.6+k3s1 | - | Apache-2.0 | 같은 릴리스의 `k3s`(amd64)·`k3s-arm64`를 `fetch_verified`로 SHA-256 고정 설치(`configs/upstream-artifacts.sha256`, D-UPS-7). 업그레이드는 이 행·설치 스크립트 행·Kubernetes 행(`vX.Y.Z (k3s <태그>)`)·`K3S_VERSION`·`02-k8s-init.sh`의 URL 3개·잠금 항목 3개·`csp/kakao-cloud/scripts/kakao-up.sh`의 egress 점검 URL을 함께 올린다(게이트가 모두 잠금과의 일치를 검사) |
| Ubuntu Box | 0.3.6 | `dasomel/ubuntu-26.04-xfs` | 해당 없음 — 자체 프로젝트 | Ubuntu 26.04 LTS(XFS) 박스, narwhal 동일 계열. 2026-12-08부터 정확한 박스 버전 고정(D-UPS-13, #103): `configs/cluster.env`의 `BOX_NAME`·`BOX_VERSION`·`BOX_URL`(kube-ready-box 카탈로그 `https://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json`, HCP Vagrant는 0.3.x 미보유·종료 절차 중)이 단일 원천이고 Vagrantfile이 기본값 없이 `box_version`·`box_url`로 쓴다. provider별 `.box` SHA-256(vmware_desktop arm64, virtualbox amd64)은 `configs/upstream-artifacts.sha256`, `scripts/up.sh`가 내려받기 전에 카탈로그를 잠금과 대조한다. 라이브 Vagrant VM 4대가 0.3.6으로 생성됨(`.vagrant` box_meta). 업그레이드는 `BOX_VERSION`·잠금 항목·이 행을 함께 올린다(게이트가 일치를 검사, 버전 올림은 설계 변경). 라이선스/NOTICE는 [kube-ready-box](https://github.com/dasomel/kube-ready-box) 리포 참고 |
| Cilium | 1.20.0 | `cilium/cilium` (helm) | Apache-2.0 | CNI — D17 최신 핀, quay+chart 확인 |
| MetalLB | 0.16.1 | `metallb/metallb` (helm) | Apache-2.0 | LoadBalancer — narwhal 동일 버전 |
| cert-manager | 1.21.1 | 공식 install.yaml (`cert-manager.yaml`) | Apache-2.0 | Task 15 — 실측 확인(2026-08-21, GitHub Releases API): 최신 stable, 지원 K8s 범위 1.33–1.36으로 k3s 1.36.3 커버. Trino 코디네이터 TLS(D-E) 전제 |
| ArgoCD | 3.5.0 | 공식 install.yaml | Apache-2.0 | GitOps — D17 승급 |
| VictoriaMetrics | v1.155.0 | `victoriametrics/victoria-metrics:v1.155.0@sha256:f60dc268b54ecf87f6e09d740c2b732838aa9193090cc741417c9f6386a130df` | Apache-2.0 | 관측성 메트릭 저장소(single-node, 보존 7d, PVC 5Gi) — 오너 결정 2026-11-09(#366). `beluga-platform` 차트가 이미지 열의 digest(멀티아치 인덱스 amd64/arm64)로 고정한다. 내장 `-promscrape.config` 스크레이프(vmagent 없음) |
| vmalert | v1.155.0 | `victoriametrics/vmalert:v1.155.0@sha256:3256cba5ddaca5974eae6141105cec4ce37871f1c213f0a5c267ec0111bc68e1` | Apache-2.0 | 오너 결정 2026-11-13(#408), VM과 같은 릴리스. 차트는 이미지 열의 멀티아치 amd64/arm64 digest로 고정; 규칙 평가·상태 remote-write/read |
| Alertmanager | v0.34.2 | `quay.io/prometheus/alertmanager:v0.34.2@sha256:39d8bb3966c694a124428a3a88fbcffd40bd069129ecd47c059f8a3f17c55f3b` | Apache-2.0 | 오너 결정 2026-11-13(#408). 4일 된 v0.35.0 대신 v0.34.2 선택(D-ALERT-2). 이미지 열의 멀티아치 amd64/arm64 digest로 고정; 내부 전용·기본 null 수신자·PVC 256Mi |
| Grafana | 13.3.0 | `grafana/grafana:13.3.0@sha256:488984b716c0862639f91a698adbe2862677a5a07bad42da5f03f3030883b205` | AGPL-3.0 | 관측성 대시보드 — 오너 결정 2026-11-09(#366), **AGPL-3.0 라이선스 예외는 Grafana 한정**(`policies/license-policy.yaml` `license_change_reviews`). 차트는 이미지 열의 digest(멀티아치 인덱스)로 고정. 조건: (1) 수정 없는 업스트림 이미지만(소스 패치·커스텀 이미지 빌드 금지, 하면 AGPL §13 재검토); (2) 설정·프로비저닝·대시보드 JSON·SSO 설정은 코드 수정이 아님; (3) 재배포하지 않고 업스트림을 참조 — 오프라인/에어갭 번들 포함·제3자 미러링 시 AGPL 전문과 소스 제공 고지를 먼저 추가; (4) 서드파티 플러그인은 별도 라이선스 검토 |

---

## 2. 데이터 플랫폼 컴포넌트

| 컴포넌트 | 버전 | 오퍼레이터 / 이미지 | 라이선스 | 비고 |
|----------|------|--------------------|----------|------|
| Strimzi Kafka Operator | 1.1.0 | `quay.io/strimzi/operator:1.1.0` | Apache-2.0 | KRaft 전용 (Kafka 4.3.0) — 0.45는 K8s 1.36 비호환 실측 |
| Debezium | 3.6.1.Final | `quay.io/debezium/connect:3.6.1.Final@sha256:5a7d3ff04a3d3f2098330b3fb34a6bb6dd3d07de4e09c76b29da13bf6276332a` | Apache-2.0 | Kafka Connect CDC — D17 승급, arm64 확인 |
| CNPG PostgreSQL | 1.30.0 | `ghcr.io/cloudnative-pg/cloudnative-pg:1.30.0` | Apache-2.0 (오퍼레이터) / PostgreSQL License (엔진) | Postgres 17.6 (Shop DB & 메타 DB) — arm64 확인 |
| PostgreSQL 컨테이너 이미지 | 17.6 | `ghcr.io/cloudnative-pg/postgresql:17.6@sha256:30b304a2e300ed80b6d1b740e4369e9b0f25599fb518de78c01fd9f25531791b` | PostgreSQL License | CNPG Shop DB/메타 DB 엔진 및 초기화 Job |
| CNPG Barman Cloud Plugin | v0.16.0 | `ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0` | Apache-2.0 | D-BCP-1 (#5, 오너 승인 2026-12-01): in-tree Barman Cloud(1.31에서 제거 예정) 대체 CNPG-I 플러그인. CNPG ≥1.30·cert-manager 필요, cnpg-system에 부트스트랩이 설치(`scripts/common/barman-cloud-plugin.sh`, 매니페스트 SHA-256은 `configs/upstream-artifacts.sha256`). 오버레이(`scripts/gitops/barman-cloud-plugin/`)가 플러그인과 인스턴스 파드에 주입되는 사이드카를 amd64+arm64 멀티아치 인덱스 digest로 고정(부트스트랩 이미지 잠금 기록, D-UPS-17): `scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml IMAGE ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0@sha256:6404a416718bd7aad943c67a25a7bb20d0558b43edfeab0bf167f013ca435882`, `scripts/gitops/barman-cloud-plugin/sidecar-image.yaml IMAGE ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar:v0.16.0@sha256:c669259e20ed1e11fad821f735c396c19d929985aa05b9544b13ecc8b5a386d0`. 현재 사용처: manager-db 백업(D-BCP-2). postgres-main은 아직 in-tree(D-BCP-3) |
| SeaweedFS | 4.41 | `chrislusf/seaweedfs:4.41@sha256:43b768cd62b00d132439cda881b93fd1adebf1b315e996e794087743821d771d` | Apache-2.0 | S3 오브젝트 스토리지 — D17 승급. fsync 크래시 시험 하네스 기본 이미지(같은 digest, ctr용 정식 이름, D-UPS-17) `scripts/ops/seaweedfs-fsync-crash-test.sh IMAGE docker.io/chrislusf/seaweedfs:4.41@sha256:43b768cd62b00d132439cda881b93fd1adebf1b315e996e794087743821d771d` |
| Lakekeeper | v0.13.1 | `quay.io/lakekeeper/catalog:v0.13.1@sha256:4749ee267a4524502f9786e3f7eb8d34c8fe2a7b316d232bab80ca47563d7c68` | Apache-2.0 | Iceberg REST Catalog (D4) — 2026-08-10 manifest inspect로 amd64+arm64 확인 |
| Flink K8s Operator | 1.15.0 | `apache/flink-kubernetes-operator:1.15.0` (릴리스 태그 참조; Helm 실배포는 비고) | Apache-2.0 | Helm 설치(웹훅 off), arm64 확인. 2026-11-14 공식 1.15.0 차트(SHA-512 대조)의 기본 `image.repository`는 `ghcr.io/apache/flink-kubernetes-operator`, `image.tag`는 `79d730b`이며 Colima 실배포와 일치한다. 릴리스 태그 참조와 차트 기본 이미지를 구분한다. 1.10은 Apache 미러에서 내려감. Flink 런타임은 Beluga Flink 이미지(아래 행; 베이스는 Docker 공식 flink 1.20.0-scala_2.12-java17 — apache/ 리포는 amd64 전용) |
| Beluga Flink | sha-7b897d214759c3c0989b4338fa91b4bac05c3dab | `ghcr.io/dasomel/beluga-flink:sha-7b897d214759c3c0989b4338fa91b4bac05c3dab@sha256:d3a9b60ac8e0ae919787d67da21ab10aaeea2aa06fba3c6d2d489e088eb030c7` | Apache-2.0 | GHCR published image; multi-arch amd64/arm64 + attestations. FlinkDeployment와 SQL 제출 Job에 배포. 베이스 Docker 공식 flink 1.20.0-scala_2.12-java17 (Dockerfile 베이스 고정 `images/flink/Dockerfile FROM flink:1.20.0-scala_2.12-java17@sha256:b46dcc4c70cde81859ef0daa2210a4c2f7bb3f96eb0fee5c9a1229f95176551e`, D-UPS-16), Kafka SQL 3.4.0-1.20, Iceberg Flink runtime/AWS bundle 1.7.1, Hadoop uber 2.8.3-10.0. 라이선스 열은 상위 프로젝트 기준; 전이 의존성의 BSD/MIT/CDDL 등 원문은 JAR META-INF 보존(NOTICE 참조) 차트는 이미지 열의 digest로 고정한다. |
| Trino | 483 | `trinodb/trino:483@sha256:db58cc93e593a2706553745f276bb119c9810e69918be56ecde088ba7ccb0534` | Apache-2.0 | Distributed SQL Query Engine — D17 승급 |
| Beluga dbt | sha-2af38b5ed0f76a8f66e822ff1553b45671ad201a | `ghcr.io/dasomel/beluga-dbt:sha-2af38b5ed0f76a8f66e822ff1553b45671ad201a@sha256:09df094a8f83d3dc728607ad949c9ef6abdb1a030865eb0fcd681c3e9ec6d81a` | Apache-2.0 | GHCR published image; dbt Core 1.12.6 + dbt-trino 1.11.0. Airflow dbt_shop_medallion and iceberg_table_maintenance DAGs use the multi-arch index digest in the image column (D-DBT-10, D-MAINT-3; issues #95, #387). Dockerfile base pin `images/dbt/Dockerfile FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b` (D-UPS-16). |
| Airflow | 3.3.0 | `apache/airflow:3.3.0-python3.11@sha256:7c7eda27057370576b845ced1269ec539e50588fb43ad0d3d9d20eff5f629fb6` | Apache-2.0 | 실행 executor는 LocalExecutor(단일 파드 다중 프로세스); KubernetesExecutor 전환은 D-AIRFLOW-EXECUTOR 탈출구(orchestration ns RBAC, pod template, kubernetes_executor.namespace) 필요 — D17 승급 |
| Superset | 6.1.0 | `apache/superset:6.1.0@sha256:16b50bbef6648912a79e3293d418fefa743ce555d36c5af6b85d859119ed7f88` | Apache-2.0 | BI Dashboard — D17 승급 (OAuth/import API 변화는 E2E로 검증) |
| Keycloak | 26.7.1 | `quay.io/keycloak/keycloak:26.7.1@sha256:f1f1f01e472c8a78df40d8f2a49a925274eda4d3d80d5f6edbb5c880ee3c01c6` | Apache-2.0 | SSO — 인증·역할 단일 원천 (D13) |
| OpenLDAP | 2.6.15 (ldapium 0.2.0) | `ghcr.io/dasomel/ldapium:0.2.0@sha256:a5fd52623c5c332c5bf8940196ae9650662906e3e77fb2289a9ba9f2735d99bb` | OpenLDAP Public License 2.8 / Apache-2.0 (ldapium image project) | 계정 원천 (D20) — **GHCR published image**. vegardit의 demo seed/`LDAP_INIT_*` 계약을 제거하고 ldapium의 명시적 `LDAP_ROOT_DN`/`LDAP_ADMIN_*`/`LDAP_SEED_DIR` 계약으로 전환. OpenLDAP 2.6.15 source-built image, first launch sample data 없음 |
| ldapium UI | 0.2.0 | `ghcr.io/dasomel/ldapium-ui:0.2.0` | Apache-2.0 | LDAP DIT browser 및 user/group CRUD 관리 UI — **GHCR published image**. Beluga의 LDAP 서버와 동일 ldapium release 계열. 현재 Beluga 매니페스트에서는 별도 UI 배포를 아직 활성화하지 않음 |
| OPA | 1.19.0-static | `openpolicyagent/opa:1.19.0-static@sha256:2f42ca765bb739b40fc23ee625b3287012acdf8120ad4fcbdab68433a17be144` | Apache-2.0 | 중앙 정책 엔진 (D14) — -static만 arm64 |
| OpenFGA | v1.18.3 | `openfga/openfga:v1.18.3@sha256:01a6000aa6040a4d0bde6ea1d3359ac3b9f21dc972ac6103a87b38659a836776` | Apache-2.0 | Lakekeeper 인가 백엔드 (D14) — D17 승급 |
| Beluga Manager domain-api | sha-66ff62bef960edcca257bec7cbd6d7c8fbdf52ce | `ghcr.io/dasomel/beluga-manager-domain-api:sha-66ff62bef960edcca257bec7cbd6d7c8fbdf52ce@sha256:cc8a6bdba55f087dc475b65355718715699158aae2ff8044d75fbe5ccb2b03ad` | Apache-2.0 | 컨트롤 플레인 API (이 레포 `manager/`, ADR-0009 롤아웃 ②b) — **GHCR published image**, main 66ff62b 빌드. 차트는 이미지 열의 digest로 고정한다. Dockerfile 베이스 고정(build·runtime 두 스테이지) `manager/packages/domain-api/Dockerfile FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a` (D-UPS-16) |
| Beluga Manager web | sha-66ff62bef960edcca257bec7cbd6d7c8fbdf52ce | `ghcr.io/dasomel/beluga-manager-web:sha-66ff62bef960edcca257bec7cbd6d7c8fbdf52ce@sha256:af46be205cef35cdb2df586f967d89dc231099cafa07fd945c4f0aa66b30b08a` | Apache-2.0 | 컨트롤 플레인 SPA (nginx:alpine 정적 서빙, `manager/`) — **GHCR published image**, main 66ff62b 빌드. 차트는 이미지 열의 digest로 고정한다. Dockerfile 베이스 고정 build `manager/packages/web/Dockerfile FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a`, runtime `manager/packages/web/Dockerfile FROM nginx:1.31.9-alpine@sha256:fb4658584bd9a916ffb6f6e365f97c25cfdb2923801f551ea08356e695f14ff7` (D-UPS-16) |
| OpenMetadata | 1.13.3 | `openmetadata/server:1.13.3@sha256:997d666b01f674fc4d587f034759c826082ea7666cd7bc0e6db8fdbb707df010` | Apache-2.0 | 거버넌스 카탈로그 (D12, 48GB+ 프로파일) |
| OpenSearch | 2.18.0 | `opensearchproject/opensearch:2.18.0@sha256:7f6fa1efee8f39e94ca30a0a31f95d866c8a99f25a86e6cf6691142d1eab4f9e` | Apache-2.0 | OpenMetadata 검색엔진 (D12) |
| curl (유틸) | 8.21.0 | `curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13` | curl License (MIT류) | 부트스트랩/등록 Job 공용 — arm64 확인 |
| kubectl (유틸) | - | - | Apache-2.0 | 내부 CA 배포는 Python Kubernetes API 클라이언트를 사용하며 kubectl 컨테이너 이미지는 배포하지 않음 |
| APISIX | 3.17.0 | `apache/apisix:3.17.0-debian@sha256:0e5377839f4ff5e322a5686ab6ce6797ba768008aca1bfc9b71149c3b326c4df` | Apache-2.0 | 게이트웨이 (D11) — D17 승급, arm64 확인 |
| APISIX Ingress Controller | 1.8.0 | `apache/apisix-ingress-controller:1.8.0@sha256:57d581ba7d69c85e61af642b352b1c62cefeeef5cae7951281ccbf621fb8c943` | Apache-2.0 | **D17 보류** — 2.x는 아키텍처 개편(ADC)이라 라우팅 검증 후 별도 승급 |
| etcd (APISIX용) | 3.5.31-0 | `registry.k8s.io/etcd:3.5.31-0@sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39` | Apache-2.0 | D-UPS-10: OCI index digest 고정(amd64+arm64), 안정성 유지 위해 버전은 3.5.31-0 |

---

## 3. 데모 이미지 & 라이브러리

| 컴포넌트 | 버전 | 이미지 / 패키지 | 라이선스 | 비고 |
|----------|------|-----------------|----------|------|
| Python | 3.12-slim | `python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` | PSF License 2.0 | 데모 생성기 기본 — gitops 매니페스트(keycloak-*, internal-ca-distribution, clickstream-gen 등)와 demo/clickstream-gen/Dockerfile 전부 3.12-slim 사용 중; 이전에 이 표만 3.11-slim으로 뒤처져 있었음. 같은 태그라도 digest는 사용처마다 다르다: 이미지 열은 gitops 매니페스트용이고, Dockerfile 베이스 고정은 `demo/clickstream-gen/Dockerfile FROM python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159` (D-UPS-16; Beluga dbt 베이스는 그 행) |
| kafka-python-ng | 2.2.2 | pip | Apache-2.0 | 합성 클릭스트림 생성기 |

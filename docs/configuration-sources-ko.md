# 공식 구성 원천 및 드리프트 경계 (Authoritative Configuration Sources and Drift Boundaries)

[English](configuration-sources.md) | 한국어

이 문서는 [이슈 #39](https://github.com/dasomel/beluga/issues/39)의 인수 기준 1번("Authoritative configuration sources are documented — 공식 구성 원천 문서화")을 충족하기 위한 Beluga 데이터 플랫폼의 공식 구성 기준선(Configuration Baseline)을 정의한다. 기준 2·3·5번은 `make drift-live`의 범위 내에서만 충족하며(4절), 기준 4번(재현 가능한 복구 절차)은 소유자 결정 대기 상태로 완료로 주장하지 않는다.

---

## 1. 단일 진실 원천 (공식 구성 원천)

배포 가능한 모든 인프라, 애플리케이션 파라미터, 컨테이너 이미지, 접근 통제 정책은 Git에 추적되는 선언적 파일로부터 비롯된다. 수동 또는 명령형(imperative) 변경은 단일 원천으로 인정되지 않는다.

| 영역 | 공식 파일 경로 | 설명 및 범위 | 검증 도구 / 소비자 |
|---|---|---|---|
| **클러스터 및 네트워크 사이징** | [`configs/cluster.env`](../configs/cluster.env) | 마스터/워커 노드 IP (`192.168.77.x`), RAM 프로파일 사이징 (`BELUGA_PROFILE=64`), VM 프로바이더, MetalLB 주소 범위 (`192.168.77.200-220`), APISIX LB IP (`192.168.77.200`), 도메인 레지스트리 (`*.local.beluga.internal`). | `Vagrantfile`, `scripts/up.sh`, 노드 프로비저닝 스크립트 (`scripts/cluster/`), `scripts/gitops/01-argocd-bootstrap.sh`에서 참조. |
| **컴포넌트 및 이미지 버전** | [`VERSIONS.md`](../VERSIONS.md) | 31개 인프라·데이터 플랫폼·오퍼레이터·유틸리티 이미지의 표준 버전, 이미지 태그 (`repo:tag`), 오픈소스 라이선스의 단일 원천. | [`scripts/ci/check-version-consistency.py`](../scripts/ci/check-version-consistency.py)(Helm 템플릿 렌더 결과의 이미지 태그가 `VERSIONS.md`와 어긋나면 실패) 및 [`scripts/ci/check-license-policy.py`](../scripts/ci/check-license-policy.py)로 강제. |
| **플랫폼 Helm Values** | [`gitops/charts/beluga-platform/values.yaml`](../gitops/charts/beluga-platform/values.yaml) | 기본 도메인 (`local.beluga.internal`; Kakao Cloud는 [`gitops/values/domain-kakao.yaml`](../gitops/values/domain-kakao.yaml)의 `kakao.beluga.internal`로 덮어씀), APISIX 로드밸런서 IP, cert-manager 활성화 여부 및 버전, Prometheus/Grafana 포트. | `helm template gitops/charts/beluga-platform` 렌더링; ArgoCD `beluga-platform` Application이 동기화. |
| **데이터 스택 Helm Values** | [`gitops/charts/beluga-data/values.yaml`](../gitops/charts/beluga-data/values.yaml) | 기본 도메인, SeaweedFS 포트/이미지, CNPG Postgres 버전/DB명 (`shop`, `beluga_meta`), Strimzi Kafka 복제본 수/포트/인증 플래그, Lakekeeper 포트 및 OpenFGA 인가 토글/엔드포인트, Flink 메모리 사이징, Trino 힙/포트, Airflow 익스큐터, Superset 포트. | `helm template gitops/charts/beluga-data` 렌더링; ArgoCD `beluga-data` Application이 동기화. |
| **GitOps Application 매니페스트** | [`gitops/apps/app-of-apps.yaml`](../gitops/apps/app-of-apps.yaml)<br>[`gitops/apps/beluga-platform.yaml`](../gitops/apps/beluga-platform.yaml)<br>[`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml) | Git 저장소 URL, 브랜치 (`HEAD`), 차트 경로, 대상 네임스페이스, Server-Side Apply(SSA), automated prune, `selfHeal: true`를 지정하는 ArgoCD CRD. | [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py)로 구문 검증; [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)가 부트스트랩 배포. |
| **선언적 접근 통제 정책** | [`policies/catalog.yaml`](../policies/catalog.yaml)<br>[`policies/groups.yaml`](../policies/groups.yaml)<br>[`policies/resources.yaml`](../policies/resources.yaml)<br>[`policies/roles.yaml`](../policies/roles.yaml)<br>[`policies/logins.yaml`](../policies/logins.yaml) | 데이터 카탈로그, 사용자 그룹 (`admins`, `engineers`, `analysts`), 스키마/테이블 자원, 역할 권한, D20 PostgreSQL LDAP 로그인 계정(`logins.yaml`, [ADR-0013](adr/0013-postgres-db-roles-epilogue-ownership-ko.md))을 정의하는 선언적 YAML. | [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py)로 구문 검증; 외부 컴파일러가 서비스별 네이티브 형식으로 컴파일. |

### 정책 컴파일러 산출물 및 생성 Seam

[`policies/`](../policies/) 하위의 선언적 YAML은 쿼리 엔진이나 DB가 직접 읽지 않는다. 레포 내 컨트롤 플레인 [`manager/`](../manager/)의 CLI 컴파일러 `policyctl`(`cd manager && npm run policyctl -- compile ../policies --out <dir>`)이 이를 서비스 네이티브 산출물로 컴파일한다:

1. **Trino OPA Rego**: [`gitops/charts/beluga-platform/files/opa/trino.rego`](../gitops/charts/beluga-platform/files/opa/trino.rego) (package `trino`). OPA 사이드카에서 Trino 쿼리 인가 규칙을 적용.
2. **Keycloak 롤 & LDAP Seam**: `keycloak.json` (realmRoles 및 groups 할당). [`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml)의 시드 LDIF 및 init Job이 생성하는 LDAP 그룹 CN과 일치해야 함.
3. **PostgreSQL 롤 DDL**: [`gitops/charts/beluga-data/files/db-roles.sql`](../gitops/charts/beluga-data/files/db-roles.sql)의 **Generated Body** (`-- BEGIN GENERATED BODY`와 `-- END GENERATED BODY` 사이 구간). NOLOGIN 롤 (`admins`, `engineers`, `analysts` 등), 롤 상속 (`engineers` -> `admins`, `analysts` -> `engineers`), 명시적 스키마/테이블/시퀀스 `GRANT`, 그리고 `policies/logins.yaml`에서 나온 D20 LDAP 로그인 계정(`beluga-analyst`, `beluga-engineer`, `beluga-admin`)과 그 롤 멤버십, `shop` `CONNECT`로 구성된다. 수작업 구간은 Prelude(`\set ON_ERROR_STOP on`)와 고정된 Epilogue뿐이다: E1 부트스트랩 배선(`GRANT admins TO beluga_admin`, `GRANT ALL PRIVILEGES ON DATABASE shop TO admins`)과 E2 일회성 레거시 롤 정리([ADR-0013](adr/0013-postgres-db-roles-epilogue-ownership-ko.md)).

이 컴파일 경계의 무결성은 `make validate`의 [`tests/14-policy-compiler-seam.sh`](../tests/14-policy-compiler-seam.sh) 스크립트가 정적으로 교차 검증한다.

---

Manager domain-api는 [`manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml)의 `BELUGA_FLINK_REST_URL=http://flink-cluster-rest.streaming.svc.cluster.local:8081`로 라이브 Flink 상태를 읽는다. adapter는 자격증명·경로·쿼리·fragment 없는 HTTP/HTTPS bare origin을 받는다. 이 경로에는 NetworkPolicy를 두지 않는다: `streaming`에는 정책이 없고(기준선 예외), Flink 파드를 고르는 정책은 TaskManager↔JobManager RPC·operator·UI 경로까지 격리한다. 명시 허용은 `streaming` default-deny(#125 T-011/T-015)와 함께 넣는다. `platform-system`에는 egress NetworkPolicy가 없다. 새로 추가하려면 GitHub, JWKS, 감사 DB, Kubernetes API, `flink-cluster-rest.streaming.svc.cluster.local:8081` 경로도 보존해야 한다.

## 2. 런타임 생성 상태 (Git 선언과의 정상 차이)

일부 클러스터 상태는 런타임에 동적으로 생성되거나 쿠버네티스 컨트롤러에 의해 기본값이 채워진다. 이 상태들은 Git 매니페스트와 차이가 발생하는 것이 정상이며 미승인 드리프트로 분류하지 않는다:

### A. 부트스트랩 및 워크로드 자격증명
- **비밀값 미커밋 원칙**: [SECURITY-ko.md](../SECURITY-ko.md)에 따라 평문 암호나 시크릿 키는 Git에 일절 커밋되지 않는다. Helm values의 기본값은 모두 `SET-AT-BOOTSTRAP` 플레이스홀더다.
- **부트스트랩 시점 생성**: [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)가 `openssl rand -hex 16`을 통해 난수를 생성하고, `platform-system` 네임스페이스의 `beluga-credentials` Secret에 저장한다.
- **네임스페이스 파생 Secret**: `01-argocd-bootstrap.sh`는 워크로드 네임스페이스에 비관리(unmanaged) Secret(`postgres-admin-credential`, `openfga-db-credential`, `openfga-authn-credential`, `keycloak-admin-credential`, `keycloak-db-credential`, `trino-keystore-password`, `ldap-admin-credential`, `ldap-reader-credential`, `trino-ldap-service-credential`, `keycloak-user-passwords`, `keycloak-client-secrets`,
  `keycloak-dbt-client-secret` (`iam`, `analytics` 전용), `keycloak-maintenance-client-secret` (`iam`, `analytics` 전용; key `maintenance`), `keycloak-flink-client-secret`, `keycloak-lakekeeper-admin-secret`, `superset-credential`, `apisix-admin-credential`, `victoria-metrics-admin-credential`, `trino-internal-shared-secret`, `seaweedfs-s3-credentials`, `postgres-backup-s3-credential`, `airflow-s3-log-credential`)을 생성한다. 워크로드 차트는 이를 `secretKeyRef`로 읽는다. ArgoCD가 관리하는 리소스가 아니므로 `selfHeal`이 이를 삭제하거나 되돌리지 않는다.
- **Manager 감사 DB (ADR-0009 롤아웃 ③)**: [`gitops/charts/beluga-platform/templates/manager-db.yaml`](../gitops/charts/beluga-platform/templates/manager-db.yaml)이 전용 CNPG `Cluster` `manager-db`(`platform-system`, 백업 섹션은 후속)와, [`files/manager-db/migrations/*.sql`](../gitops/charts/beluga-platform/files/manager-db/migrations/)을 `manager_owner`로 사전순 적용하는 훅 Job `manager-db-migrate`를 선언한다. 롤 비밀번호는 부트스트랩이 만든 Secret `manager-db-owner` / `manager-db-writer`(`kubernetes.io/basic-auth`, 라벨 `cnpg.io/reload`)에만 있으며 `01-argocd-bootstrap.sh`가 멱등으로 만든다(기존 클러스터는 `--manager-db-secrets-only`). CA Secret `manager-db-ca`는 CNPG가 생성하고, `manager-domain-api`는 검증된 TLS로 `manager_writer`로 접속한다. 계약 점검: `scripts/ci/check-manager-db.py`, 라이브 점검: `tests/23-manager-audit-db.sh`.
- **Airflow 원격 태스크 로그 (D-AIRFLOW-RLOG-1)**: [`values.yaml`](../gitops/charts/beluga-data/values.yaml)의 `airflow.remoteLogging`(모든 프로필에서 켜짐)이 끝난 태스크 로그를 SeaweedFS의 `s3://airflow-logs/logs`로 보낸다. 키 쌍은 부트스트랩이 만든 Secret `orchestration/airflow-s3-log-credential`(`access-key`, `secret-key`. `beluga-credentials`에는 `seaweedfs-airflow-log-*`로 보관되고 `airflow-log-service` identity용으로 `storage/seaweedfs-s3-credentials`에 병합)에만 있으며 `01-argocd-bootstrap.sh`가 멱등으로 만든다(기존 클러스터는 `--airflow-log-secrets-only`). Airflow 컨테이너가 기동 시 이것으로 연결 `beluga_s3_logs`를 조립한다. 계약 점검: `tests/test_airflow_remote_logging.py`, 라이브 점검: `tests/38-airflow-remote-logging.sh`, [런북](runbooks/airflow-remote-logging-ko.md).
- **orchestration 네트워크 정책 (D-NP-ORCH-1/2, #125 T-011/T-015)**: [`07b-orchestration-network-policy.yaml`](../gitops/charts/beluga-data/templates/07b-orchestration-network-policy.yaml)이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `orchestration`에 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2)를 건다. DNS는 `kube-system` `kube-dns`로, ingress는 `platform-system` `app=apisix`에서 `app=airflow` 8080으로만, egress는 `app=airflow`에서 `database` `postgres-main` 5432, `platform-system` `app=apisix` 443(`sso.<baseDomain>` 경유 Keycloak, 게이트웨이 헤어핀), `airflow.remoteLogging.enabled`일 때 `storage` `app=seaweedfs` S3 포트로만 허용한다. KubernetesPodOperator용으로 `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`(6443/443)를 둔다. Airflow 기동은 잠금 파일을 `--no-index`로 설치하므로(고정된 패키지가 모두 이미지에 있다) 패키지 인덱스 허용은 없다. 계약 점검: `tests/test_orchestration_netpol.py`, 라이브 점검: `tests/39-orchestration-netpol.sh`, [런북](runbooks/orchestration-network-policy-ko.md).
- **analytics 네트워크 정책 (D-NP-ANA-1/2, #125 T-011/T-015)**: [`08b-analytics-network-policy.yaml`](../gitops/charts/beluga-data/templates/08b-analytics-network-policy.yaml)이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `analytics`에 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2)를 건다. DNS는 `kube-system` `kube-dns`로; ingress는 `app=trino` 8443으로 `platform-system` `app=apisix`/`app=manager-domain-api`, `app=superset`, `app=airflow-trino-task`에서만, `trino.port`는 `app=trino` 파드끼리만; egress는 `app=trino`에서 `lakehouse` `app=lakekeeper`, `storage` `app=seaweedfs`(S3 포트), `iam` `app=opa` 8181, `app=openldap` 389/636, `app=keycloak` 8080(`lakekeeper.openfga.enabled`일 때만), `platform-system` `app=apisix` 443(OIDC issuer, JWKS)으로만; `app=superset`의 `superset.uiPort` ingress는 `app=apisix`와 `app=superset-dashboard-import`에서만; `app=superset` egress는 `database` `postgres-main` 5432, `app=trino` 8443, `app=apisix` 443, 그리고 기동 시 잠금 설치를 위한 `CiliumNetworkPolicy` `superset-package-index-egress`(`toFQDNs` + DNS 프록시 규칙)로 `pypi.org`/`files.pythonhosted.org` 443으로만; import Job은 Superset으로만; DAG 태스크 파드(두 KubernetesPodOperator DAG의 `labels=`가 라벨을 붙인다)는 `iam` `app=keycloak` 8080과 `app=trino` 8443으로만 허용한다. 계약 점검: `tests/test_analytics_netpol.py`, 라이브 점검: `tests/40-analytics-netpol.sh`, [런북](runbooks/analytics-network-policy-ko.md).
- **database 네트워크 정책 (D-NP-DB-1, #125 T-011/T-015)**: [`02d-database-network-policy.yaml`](../gitops/charts/beluga-data/templates/02d-database-network-policy.yaml)이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `database`에 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2)를 건다. DNS는 `kube-system` `kube-dns`로; `cnpg.io/cluster=postgres-main` ingress는 5432로 `orchestration` `app=airflow`, `analytics` `app=superset`, `lakehouse` `app=lakekeeper`/`app=lakekeeper-migrate`, `governance` `app=openmetadata`/`app=openmetadata-migration`(`openmetadata.enabled`일 때만), `iam` `app=keycloak`/`app=openfga`, `streaming` `app=debezium-connect`, `app=shop-seed`/`app=db-roles-setup` 훅에서만(shop-gen은 `shop-gen-db-ingress` 유지), 5432/8000은 `cnpg-system`과 다른 `postgres-main` 인스턴스에서만, 9187은 `platform-system` `app=victoria-metrics`에서만; `postgres-main` egress는 `storage` `app=seaweedfs`(S3 포트, Barman Cloud 플러그인), `iam` `app=openldap` 389(`pg_hba` LDAP), 자기 인스턴스 5432/8000, 그리고 `CiliumNetworkPolicy` `postgres-main-kube-apiserver-egress`(`toEntities: kube-apiserver`, `cnpg.ciliumEntityEgress`)를 통한 Kubernetes API로만; 훅 Job은 `postgres-main` 5432로만 허용한다. 계약 점검: `tests/test_database_netpol.py`, 라이브 점검: `tests/41-database-netpol.sh`, [런북](runbooks/database-network-policy-ko.md).
- **streaming 네트워크 정책 (D-NP-STR-1, #125 T-011/T-015)**: [`03b-streaming-network-policy.yaml`](../gitops/charts/beluga-data/templates/03b-streaming-network-policy.yaml)이 허용 규칙(sync-wave -3)을 먼저 적용한 뒤 `streaming`에 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2)를 건다. DNS는 `kube-system` `kube-dns`로; Kafka 브로커(`strimzi.io/name=beluga-kafka-kafka`) ingress는 9090을 다른 노드와 Strimzi 클러스터 오퍼레이터에서, 9091을 그들과 엔티티 오퍼레이터에서, 8443을 클러스터 오퍼레이터에서, 9092를 `app=debezium-connect`·`app=flink-cluster`·브로커 자신(브로커 파드 안 Kafka CLI)에서, SCRAM TLS 포트를 `app=clickstream-gen`에서만 받고, 각 egress도 정확히 그 포트로만; Debezium Connect 8083은 `debezium-register-shop` 훅과 자기 자신에서만, Connect egress는 `database` `postgres-main` 5432로; Flink(`app=flink-cluster`, `app=flink-sql-submit`) egress는 `lakehouse` `app=lakekeeper`, `storage` `app=seaweedfs`(S3 포트), `iam` `app=keycloak` 8080(`lakekeeper.openfga.enabled`)으로; Flink 오퍼레이터는 JobManager 8081로(기존 `flink-cluster-ingress`, 이제 wave -3); Kubernetes API는 `CiliumNetworkPolicy` `toEntities: kube-apiserver` 5개(Strimzi 클러스터·엔티티 오퍼레이터와 기동 시 Kafka 브로커, D-NP-STREAM-API-1: `strimzi.ciliumEntityEgress`, Flink 클러스터·오퍼레이터: `flink.ciliumEntityEgress`), clickstream-gen의 패키지 인덱스는 `clickstream-gen-package-index-egress`(`clickstreamGen.ciliumFqdnEgress`)로 허용한다. Strimzi가 생성하는 브로커 정책은 여전히 클라이언트 리스너에 모든 출발지를 허용한다(잔여 위험). 계약 점검: `tests/test_streaming_netpol.py`, 라이브 점검: `tests/42-streaming-netpol.sh`, [런북](runbooks/streaming-network-policy-ko.md).
- **cert-manager 네트워크 정책 (D-NP-CM-1, #125 T-011/T-015)**: [`cert-manager-network-policy.yaml`](../gitops/charts/beluga-platform/templates/cert-manager-network-policy.yaml) (beluga-platform, `certManager.enabled` 아래)이 부트스트랩이 설치한 `cert-manager` 네임스페이스를 허용 규칙(sync-wave -3) 뒤 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2) 아래 둔다: `kube-system` `kube-dns`로 DNS; 모든 `app.kubernetes.io/instance=cert-manager` 파드의 9402는 `platform-system` `app=victoria-metrics`에서만; controller·cainjector·webhook의 Kubernetes API는 `CiliumNetworkPolicy` `cert-manager-kube-apiserver-egress`(`toEntities: kube-apiserver`, 6443/443); 웹훅 10250 어드미션 호출은 `CiliumNetworkPolicy` `cert-manager-webhook-apiserver-ingress`(`fromEntities: kube-apiserver, host, remote-node`). default-deny를 포함한 전체가 `certManager.ciliumEntityPolicies`(기본 `true`; `false`면 cert-manager 정책을 렌더하지 않음)로 켜고 꺼진다. 런북: [`docs/runbooks/cert-manager-network-policy-ko.md`](runbooks/cert-manager-network-policy-ko.md).
- **argocd 네트워크 정책 (D-NP-ARGO-1, #125 T-011/T-015)**: [`argocd-network-policy.yaml`](../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml) (beluga-platform, `argocd.ciliumPolicies` 아래)이 부트스트랩이 설치한 `argocd` 네임스페이스를 허용 규칙(sync-wave -3) 뒤 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2) 아래 두며, 모든 정책에 `beluga.internal/policy-set=argocd-default-deny` 레이블을 단다: `kube-system` `kube-dns`로 DNS; controller·server·repo-server에서 redis 6379; controller·server·applicationset·notifications 컨트롤러에서 repo-server 8081; `platform-system` `app=apisix`에서 server 8080; server의 egress는 redis, repo-server, `platform-system` `app=apisix` 443(OIDC issuer `sso.<baseDomain>`)으로; 8082/8083/8084/9001은 `platform-system` `app=victoria-metrics`에서만; controller·server·applicationset/notifications 컨트롤러·dex·redis의 Kubernetes API는 `CiliumNetworkPolicy` `beluga-argocd-kube-apiserver-egress`(`toEntities: kube-apiserver`); repo-server의 git fetch는 `CiliumNetworkPolicy` `beluga-argocd-repo-server-github-egress`(`toFQDNs: github.com` 443 + DNS 프록시 규칙). 업스트림 `argocd-*-network-policy` 일곱 개(부트스트랩, 미추적)는 그대로 유효하다. ArgoCD 없는 비상 절차: [`docs/runbooks/argocd-network-policy-ko.md`](runbooks/argocd-network-policy-ko.md).
- **iam 네트워크 정책 (D-NP-IAM-1, #125 T-011/T-015)**: [`iam-network-policy.yaml`](../gitops/charts/beluga-platform/templates/iam-network-policy.yaml) (beluga-platform, 조건 없음)이 `iam`을 허용 규칙(sync-wave -3) 뒤 네임스페이스 전체 default-deny(Ingress+Egress, sync-wave -2) 아래 두며, 모든 정책에 `beluga.internal/policy-set=iam-default-deny` 레이블을 단다: `kube-system` `kube-dns`로 DNS; Keycloak 8080은 `platform-system` `app in (apisix, manager-domain-api)`, `analytics` `app in (trino, airflow-trino-task)`, `lakehouse` `app in (lakekeeper, lakekeeper-bootstrap)`, `streaming` `app in (flink-cluster, flink-sql-submit)`, Keycloak Sync 훅에서, 7800/57800은 Keycloak 파드 사이; Keycloak egress는 `database` `cnpg.io/cluster=postgres-main` 5432, `app=openldap` 636, 피어로; OpenLDAP 636은 Keycloak에서, 389/636은 `analytics` `app=trino`에서, 389는 `database` `postgres-main`과 `openldap-init`/`keycloak-ldap-federation`에서; OPA 8181은 `analytics` `app=trino`와 `platform-system` `app=victoria-metrics`에서; OpenFGA 8081은 `lakehouse` `app in (lakekeeper, lakekeeper-migrate, lakekeeper-bootstrap)`에서, OpenFGA egress는 `postgres-main` 5432로. Sync 훅은 선택을 위해 `app: <잡 이름>`을 단다. Kubernetes API나 인터넷 egress 없음. SSO 없는 비상 절차: [`docs/runbooks/iam-network-policy-ko.md`](runbooks/iam-network-policy-ko.md).
- **Alertmanager 포털 수신자 (ADR-0011 D-ALERT-34)**: [`values.yaml`](../gitops/charts/beluga-platform/values.yaml)의 `observability.alertmanager.portal`(Manager 이미지를 main `2f3ed0d`로 고정한 뒤로 켜짐)이 Alertmanager를 Manager 인테이크에 연결한다. URL과 bearer 토큰은 부트스트랩이 만든 Secret `alertmanager-portal-receiver`(`url`, `token`. 토큰은 `beluga-credentials`의 `alertmanager-portal-token`에도 보관)에만 있으며 `01-argocd-bootstrap.sh`가 멱등으로 만든다(기존 클러스터는 `--alert-receiver-secrets-only`). Alertmanager는 두 키를, `manager-domain-api`는 `token`만 마운트한다. 계약 점검: `scripts/ci/check-alerting-pipeline.py`, `tests/test_alertmanager_portal_receiver.py`, 라이브 점검: `tests/31-alerting-pipeline.sh`, [런북](runbooks/alertmanager-portal-receiver-ko.md).
- **Manager GitHub writer와 ArgoCD reader (ADR-0009 롤아웃 ④)**: [`gitops/charts/beluga-platform/templates/manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml)이 `manager-domain-api`에 ServiceAccount `manager-domain-api`(토큰 자동 마운트 없음, projected `kube-api` 볼륨으로 주입), `argocd`의 get 전용 Role/RoleBinding `manager-argocd-app-reader`(`resourceNames` `beluga-platform`, `beluga-data`)를 주고, GitHub App은 **소유자가 만든** Secret `manager-github-app`(`app-id`, `installation-id`, `private-key.pem`; optional, Git 밖, 부트스트랩이 만들지 않음)에서 읽는다. Secret이 없으면 writer는 꺼진 채(503 `GIT_WRITER_UNCONFIGURED`) 조정 루프도 돌지 않는다. 생성 명령과 ruleset 안내: [ADR-0009](../manager/docs/adr/0009-sso-change-requests-via-git-pr-ko.md) 소유자 수동 작업; Kakao 재배포 체크리스트([`csp/kakao-cloud/README.ko.md`](../csp/kakao-cloud/README.ko.md))에 추가한다. 계약 점검: `scripts/ci/check-manager-github.py`, 라이브 점검: `tests/25-manager-sso-github.sh`.

### B. 오퍼레이터 생성 Secret, 인증서 및 백업 구성
- **cert-manager**: [`gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml), [`gitops/charts/beluga-platform/templates/apisix-gateway.yaml`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml), [`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml), [`gitops/charts/beluga-data/templates/06-trino.yaml`](../gitops/charts/beluga-data/templates/06-trino.yaml)의 `Certificate` 커스텀 리소스에 의해 `cert-manager`가 동적 X.509 인증서를 발급하고 TLS Secret(`beluga-internal-ca-secret`, `apisix-gateway-tls-secret`, `openldap-tls-secret`, `trino-coordinator-tls-secret`)을 갱신한다. Secret 데이터(`tls.crt`, `tls.key`, `ca.crt`, `keystore.p12`)는 PKI 컨트롤러가 런타임에 동적으로 채운다.
- **CloudNativePG (CNPG) 및 백업 구성 (이슈 #46)**: [`gitops/charts/beluga-data/templates/02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml)의 `Cluster` 리소스 `postgres-main`은 자체 내부 자격증명 및 인증서를 관리한다. CNPG 오퍼레이터는 `postgres-main-app`, `postgres-main-superuser`, `postgres-main-ca`, `postgres-main-server` Secret을 런타임에 자동 생성하고 회전한다. 아울러 `02-cnpg.yaml`에는 SeaweedFS S3(`http://seaweedfs-s3.storage.svc.cluster.local:8333`)를 대상으로 하는 Barman Cloud Plugin `ObjectStore`(`postgres-main-backups`, D-BCP-3. deprecated된 in-tree `spec.backup.barmanObjectStore`를 대체), 30일 보존 정책(`spec.retentionPolicy: "30d"`), 시점 복구(PITR)를 위한 지속적 WAL 아카이빙(`wal.compression: gzip`), Cluster의 WAL 아카이버인 플러그인(`spec.plugins`), 및 매일 02:00 UTC 실행 크론(`0 0 2 * * *`)과 `backupOwnerReference: self`를 갖는 `ScheduledBackup` 커스텀 리소스(`postgres-main-backup`, `method: plugin`)가 선언되어 있다.
  - **포함 범위 (보장 내용)**: 선언적 백업 스케줄, 보존 정책, 평문 노출을 방지하는 `secretKeyRef` 자격증명 참조, PITR용 연속 WAL 아카이빙, 및 [`scripts/ci/check-postgres-backup-config.py`](../scripts/ci/check-postgres-backup-config.py)를 통한 fail-closed 정적 검증.
  - **명시적 제외 범위 (라이브 클러스터 필요 / 별도 후속 과제)**: SeaweedFS 버킷 불변성 / WORM / S3 Object Lock (SeaweedFS는 S3 Object Lock API를 지원하나 배포 버전 3.86의 엄격한 불변성 강제 및 COMPLIANCE 모드 동작은 라이브 클러스터 실측 전까지 미검증 상태임); 복구 테스트 검증 증적; 및 백업 관리 권한과 클러스터 자체 자격증명의 분리. 이는 실제 클러스터 환경이 필요하며 이슈 #46의 후속 운영 작업으로 추적된다.

### C. 쿠버네티스 API 서버 기본값 주입 (비교 제외 대상)
- **SeaweedFS StatefulSet `volumeClaimTemplates`**: 쿠버네티스 API 서버는 `spec.volumeClaimTemplates`에 불변 기본 필드(`apiVersion`, `kind`, `spec.volumeMode: Filesystem`, `status: {phase: Pending}`)를 자동 주입한다. ArgoCD의 Server-Side Apply(SSA) 비교에서 이 필드들이 영구적인 `OutOfSync`를 유발하여 selfHeal이 무한 재시도하는 현상이 라이브 실측에서 확인되었다.
- **명시적 비교 제외 (ignoreDifferences)**: [`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml)은 `syncOptions: [- RespectIgnoreDifferences=true]`를 지정하고, 해당 필드들을 `jqPathExpressions`를 통해 `ignoreDifferences` 목록으로 등록해 SSA 드리프트 오탐을 방지한다.

### D. 동기화 시점 멱등 변경 Job (Sync Hooks)
ArgoCD sync 시점에 실행되는 일회성 Job들은 생성된 자격증명을 사용해 백엔드 상태를 변경한다:
- `db-roles-setup` ([`gitops/charts/beluga-data/templates/02c-db-roles.yaml`](../gitops/charts/beluga-data/templates/02c-db-roles.yaml)): 동기화마다 PostgreSQL에 `db-roles.sql`을 멱등하게 적용.
- `openldap-init` ([`gitops/charts/beluga-platform/templates/openldap.yaml`](../gitops/charts/beluga-platform/templates/openldap.yaml)): LDAP 서비스 계정 및 그룹 시딩.
- `keycloak-clients` 및 `keycloak-users` ([`gitops/charts/beluga-platform/templates/keycloak.yaml`](../gitops/charts/beluga-platform/templates/keycloak.yaml)): Keycloak REST API로 클라이언트 시크릿 및 사용자 계정/패스워드 동기화.
- `superset-dashboard-import` ([`gitops/charts/beluga-data/templates/08-superset.yaml`](../gitops/charts/beluga-data/templates/08-superset.yaml)): 대시보드 및 데이터소스 동기화.
- `flink-sql-submit` ([`gitops/charts/beluga-data/templates/05-flink.yaml`](../gitops/charts/beluga-data/templates/05-flink.yaml)): Flink REST API (`jobs/overview`)를 사전 조회하여 동일 `pipeline.name`의 활성 잡이 있으면 제출을 건너뛰어 파이프라인 중복 생성을 방지 ([`tests/13-flink-sql-idempotent.sh`](../tests/13-flink-sql-idempotent.sh)).

이슈 #404: full sync는 훅을 실행하지만 훅 자원은 ArgoCD diff에서 제외된다.
따라서 과거에는 훅만 바꾼 커밋이 앱을 Synced로 남겨 자동 동기화를 시작하지 못했다.
이제 두 차트는 렌더된 각 훅의 SHA-256을 일반 ConfigMap
`beluga-platform-hook-revision`(`platform-system`) / `beluga-data-hook-revision`
(`storage`)으로 추적하며 Kakao Application에도 적용된다. 같은 named template을
출력·해시하므로 values·어노테이션·`.Files.Get` 내용이 모두 반영된다.
체크섬은 정규화한 JSON(`fromYaml | toJson`)을 사용해 YAML 주석·서식 변경은 무시한다.
`scripts/ci/check-hook-revisions.py`가 프로파일별 모든 훅의 누락·민감도를 검사한다.
기존 훅 이름·wave·삭제 정책과 Application 동기화 정책은 유지한다.
자동 동기화가 진행 중일 수 있으면 Application `operation`을 패치하지 않는다.
수동·자동이 섞인 partial sync는 훅을 건너뛴다. refresh만 사용한 뒤 훅 결과를
확인한다([CDC 런북](runbooks/cdc-slot-wal-retention-ko.md)).

---

## 3. 현재 드리프트를 탐지하는 기존 검증 체계

Beluga는 정적 사전 검증(`make validate`, CI 오프라인)과 라이브 클러스터 지속 조정(ArgoCD `selfHeal`)의 2단계 드리프트 감지 구조를 운영한다.

### 1단계: 정적 사전 드리프트 검증 (`make validate`)

| 검증 항목 | 스크립트 / 도구 | 증명 내용 및 탐지하는 드리프트 |
|---|---|---|
| **이미지 버전 불일치** | [`scripts/ci/check-version-consistency.py`](../scripts/ci/check-version-consistency.py) | `beluga-platform`과 `beluga-data` 차트를 렌더링한 후 매니페스트의 모든 이미지 태그를 스캔. [`VERSIONS.md`](../VERSIONS.md)에 선언된 버전과 불일치할 경우 실패. |
| **정책 컴파일러 Seam 드리프트** | [`tests/14-policy-compiler-seam.sh`](../tests/14-policy-compiler-seam.sh) | (1) [`policies/*.yaml`](../policies/) YAML 구문 검증.<br>(2) [`gitops/charts/beluga-platform/files/opa/trino.rego`](../gitops/charts/beluga-platform/files/opa/trino.rego) 패키지 헤더 확인.<br>(3) `manager/`와 npm이 있으면 `policyctl`로 `policies/`를 재컴파일해 배포된 `trino.rego`와 0 diff 일치 확인. CI 밖에서 이들이 없으면 경고 후 이 단계를 건너뛰고, CI(`CI=true` / `REQUIRE_POLICY_SEAM_LIVE=1`)에서는 실패한다.<br>(4) 컴파일된 `keycloak.json`의 롤/그룹 매핑이 `openldap.yaml`의 시드 LDIF 및 init Job과 일치하는지 확인.<br>(5) 컴파일된 `roles.sql`과 [`gitops/charts/beluga-data/files/db-roles.sql`](../gitops/charts/beluga-data/files/db-roles.sql)의 Generated Body가 바이트 단위로 0 diff 일치하는지 확인.<br>(6) Generated Body 내 기본 거부 원칙을 위반하는 금지 구문(`REVOKE`, `ALTER DEFAULT PRIVILEGES`) 차단.<br>(7) 규칙 변조 시 감지기가 실패하는지 자가 검증(negative self-tests) 실행.<br>(8) `db-roles.sql`의 수작업 Prelude/Epilogue를 정규화 텍스트 정확 일치로 고정(주석 줄 무시, ADR-0013 E1 문장과 E2 정리 블록) — 컴파일러가 생성할 수 있는 그랜트, E1 권한 확대, E2 안의 `ALTER ROLE`/`EXECUTE`/`DROP OWNED`/`REVOKE` 등 문장을 추가·삭제·변경하면 실패하며, 자체 자가 검증 포함. |
| **YAML 구문 무결성** | [`scripts/ci/validate-yaml.py`](../scripts/ci/validate-yaml.py) | `policies/` 및 `gitops/apps/` 디렉터리의 YAML 구문 정합성 확인. |
| **라이선스 정책 준수** | [`scripts/ci/check-license-policy.py`](../scripts/ci/check-license-policy.py) | `VERSIONS.md`의 모든 컴포넌트가 허용된 오픈소스 라이선스 정책을 준수하는지 점검. |
| **라이선스 변경 리뷰** | [`scripts/ci/check-license-change.py`](../scripts/ci/check-license-change.py) | `--base-ref <git-ref>` 또는 `--base-file <path>`를 주면, `policies/license-policy.yaml`의 `license_change_reviews`에 컴포넌트·새 라이선스·검토자·근거가 정확히 기록되지 않은 변경/추가를 거부한다. `make validate`는 `LICENSE_BASE_REF`가 설정되면 이를 전달한다(CI는 PR에서 `origin/<base>`로 설정). 미설정 시 비교 생략을 명시한다. |
| **평문 식별정보 노출 차단** | [`tests/11-identity-plaintext-preflight.sh`](../tests/11-identity-plaintext-preflight.sh) | Helm 매니페스트 렌더링 결과에 평문 identity 엔드포인트(비TLS Keycloak/LDAP 등)가 노출되지 않았는지 사전 검사. |
| **TLS 인증서 인벤토리** | [`scripts/ci/check-certificate-inventory.py`](../scripts/ci/check-certificate-inventory.py) | 렌더링된 Certificate 리소스의 유효기간, 갱신 주기, DNS 이름 정합성 점검. |
| **CI 파리티 및 의존성** | [`scripts/ci/check-ci-stage-parity.py`](../scripts/ci/check-ci-stage-parity.py)<br>[`scripts/ci/check-dependency-integrity.py`](../scripts/ci/check-dependency-integrity.py) | Makefile 타깃, GitHub Actions 워크플로 단계, 문서화된 CI 단계의 일치 여부 및 고정 패키지 해시 무결성 검증. |
| **Flink DDL 멱등성** | [`tests/13-flink-sql-idempotent.sh`](../tests/13-flink-sql-idempotent.sh) | Flink SQL 파일이 안전한 멱등 DDL을 사용하는지 및 고유 `pipeline.name` 매핑 확인. |
| **PostgreSQL 백업 구성 검증** | [`scripts/ci/check-postgres-backup-config.py`](../scripts/ci/check-postgres-backup-config.py) | CNPG `postgres-main`이 Barman Cloud Plugin ObjectStore로 아카이브하는지(in-tree `spec.backup` 없음, D-BCP-3), S3 자격증명이 `secretKeyRef`로 주입되었는지(평문 방지), PITR용 연속 WAL 아카이빙이 켜져 있는지, 유효한 보존 주기(`30d`), 및 유효한 일일 크론 스케줄(`0 0 2 * * *`)의 `ScheduledBackup`이 존재하는지 검증. |

### 2단계: 라이브 클러스터 지속 자동 조정 (ArgoCD `selfHeal`)

클러스터 런타임의 드리프트는 ArgoCD GitOps 엔진이 상시 감지하고 자동 교정한다:

1. **자동 조정 설정**: [`gitops/apps/beluga-platform.yaml`](../gitops/apps/beluga-platform.yaml) 및 [`gitops/apps/beluga-data.yaml`](../gitops/apps/beluga-data.yaml)에 다음 정책이 선언되어 있다:
   ```yaml
   syncPolicy:
     automated:
       prune: true
       selfHeal: true
     syncOptions:
       - CreateNamespace=true
       - ServerSideApply=true
   ```
2. **자가 치유 (selfHeal) 동작**: `gitops/apps/`의 모든 Application은 `selfHeal: true`를 설정한다. 따라서 ArgoCD가 비교하는 필드를 Git 밖에서 바꾸면(예: 관리 대상 spec을 `kubectl edit`로 수정) 다음 조정 주기에 `OutOfSync`로 드러나고 Git 상태로 되돌려질 것으로 기대된다. 이는 설정일 뿐 검증된 동작은 아니다. `ignoreDifferences`로 제외되거나 API 서버가 기본값을 채우는 필드는 비교되지 않고, 조정은 즉시가 아니라 주기적이며, 이 저장소에는 이를 실행해 보는 테스트가 없다(`make drift-live`가 이러한 드리프트를 요청 시 보고한다. 4절 참고).
3. **리소스 정리 (Prune)**: Git의 차트 템플릿에서 삭제된 리소스는 클러스터에서도 자동으로 삭제된다 (`prune: true`).

---

## 4. 이슈 #39 인수 기준 추적 상태

| 인수 기준 | 상태 | 구현 증적 |
|---|---|---|
| **기준 1**: Authoritative configuration sources are documented. (공식 구성 원천 문서화) | **완료 (Complete)** | 본 문서 ([`docs/configuration-sources.md`](configuration-sources.md) / [`docs/configuration-sources-ko.md`](configuration-sources-ko.md))에서 증명 및 서술. |
| **기준 2**: Material drift is detected and reported. (중대한 드리프트 탐지 및 보고) | **충족 (요청 시 실행) - Argo가 추적하고 저장소가 렌더링하는 워크로드에 한함** | `make drift-live`([`scripts/ops/check-live-drift.py`](../scripts/ops/check-live-drift.py))가 `kubectl get`만으로 라이브 클러스터를 읽어 ArgoCD Application의 동기화 상태와 동기화 리비전(기대 리비전 대비), 리소스별 OutOfSync 상태, 라이브 Deployment/StatefulSet/DaemonSet/CronJob의 컨테이너별(이름 기준, container/initContainer 구분) 이미지(허용된 라이브 beluga-root 경로(default/full/Kakao)로 선택한 Git beluga-data Application의 Helm values를 적용한 저장소 차트 렌더 결과 대비)를 보고한다. 저장소 차트가 렌더링하면서 동시에 Argo가 추적하는 워크로드만 이미지 검사 대상이며, 보고서는 라이브 전체 대비 검사 건수를 함께 보여준다. 라이브이고 Argo가 추적하지만 렌더 결과에 없는 워크로드는 실패(`undeclared`)로 처리한다. **검사하지 않으며 해당 워크로드의 이미지 변조는 탐지되지 않는다**(보고서의 `skipped`): 저장소 차트가 렌더링하지 않고 Argo도 추적하지 않는 라이브 워크로드, 즉 오퍼레이터 관리 워크로드(Strimzi/CNPG/Flink 등의 오퍼레이터), 이 차트 밖에서 설치된 업스트림 매니페스트와 애드온(예: ArgoCD, cert-manager, Cilium, CoreDNS). RBAC, NetworkPolicy, Service, ConfigMap/Secret 내용도 다루지 않는다. 기대 리비전은 `--expect-revision <sha>` 또는 로컬 `origin/main`이며, 후자는 `git ls-remote origin main`과 일치해야 한다(오래되었거나 검증 불가면 종료 코드 2, HEAD로 대체하지 않음). 보고서에 사용한 ref/sha를 출력한다. 클러스터가 필요하므로 `make validate`에는 포함되지 않으며, 오프라인 단위 테스트 `tests/test_live_drift.py`만 포함된다. 종료 코드: 0 미승인 드리프트 없음, 1 미승인 드리프트, 2 클러스터/입력 읽기 불가·형식 오류·리비전 검증 불가(fail closed, `DRIFT_ARGS=--skip-if-unreachable`로 접속 불가 클러스터를 명시적으로 건너뛸 수 있음). `DRIFT_ARGS`는 따옴표 없이 확장되므로 신뢰할 수 있는 로컬 운영자 입력으로만 사용한다. 요청 시 실행이며 주기 실행은 없다. |
| **기준 3**: Unauthorized live changes can be distinguished from expected generated state. (정상 생성 상태와 미승인 변경 구분) | **충족 (점검 범위 한정)** | 모든 발견 사항을 `expected`(예약됨, 현재 이를 내보내는 점검 없음), `tolerated`(Application 자체의 `spec.ignoreDifferences` 규칙과 kind/group/name/namespace로 일치하는 리소스의 OutOfSync, 2.C절: 규칙의 필드는 비교하지 않으므로 다른 필드의 차이도 tolerated로 분류됨. 또는 동기화 상태 미보고: sync-hook Job 및 생성 객체, 2.D절. 또는 추적 리소스가 없는 Application), `unauthorized`(그 외: 미동기화, 리비전 불일치, `ignoreDifferences` 밖 OutOfSync, 이미지 불일치, 앱/워크로드 누락)로 분류한다. Progressing/Degraded 상태는 드리프트가 아니라 별도 `health` 항목으로 보고한다. |
| **기준 4**: Reconciliation procedure is repeatable. (재현 가능한 복구 절차 정의) | 보류 (Pending) | **소유자 결정 사항**: 미승인 드리프트를 알림만 할지, `selfHeal`(모든 Application에 이미 활성)로 복구할지, 의도적 라이브 변경을 위한 break-glass 절차가 필요한지는 여기서 정하지 않는다. 드리프트 점검은 클러스터에 쓰지 않는다. |
| **기준 5**: Drift evidence is retained for operational review. (운영 검토용 드리프트 증적 보존) | **충족 (산출물 한정)** | `make drift-live DRIFT_ARGS='--out <파일>'`이 결정적 JSON 보고서(기대 리비전, 요약 건수, 분류된 모든 발견 사항, 건너뛴 객체)를 쓴다. 보관과 검토는 수동이며 주기 실행이나 보관 위치는 아직 없다. |

## Manager 카탈로그 읽기 신원 (이슈 #372)

[ADR-0010](adr/0010-manager-lakekeeper-read-identity-ko.md): `manager-catalog-reader`는
`oidc~svc-manager-catalog-reader`로 warehouse `lake`의 `describe`만 받는다. LDAP/공유 Secret을
사용하지 않는다. 인증된 모든 Manager 사용자는 이름/수만 보며 데이터/columns/location은 받지 않는다.
`managerCatalogReader.enabled`는 양 차트에서 함께 제어한다(Manager 이미지 핀 ea27200부터 양 차트 기본 true, D-MCAT-7).
원천: keycloak.yaml + keycloak-clients.yaml, lakekeeper-bootstrap, manager.yaml, lakekeeper-ingress.
bootstrap 원장의 `client-secret-manager-catalog-reader` → iam/platform-system의
`keycloak-manager-catalog-reader-secret/manager-catalog-reader` 전용 복사본. 회전 시 bootstrap,
Keycloak sync 후 Manager 재시작이 필요하다. 비밀값을 출력하지 않는다.
진입점은 `https://manager.<baseDomain>`의 기존 PKCE 로그인이다. catalog API는 UI가 직접 호출하지 않는다.
검증: `MANAGER_LAKEKEEPER_LIVE=1 bash tests/30-manager-lakekeeper-assets.sh` (라이브 전용).
라이브 미확인 사항·image 게시/롤아웃·롤백/권한 회수 절차는 ADR을 따른다.

## Manager 쿼리 이력 신원 (ADR-0012)

[ADR-0012](adr/0012-manager-trino-query-history-identity-ko.md): `manager-query-history`는
`preferred_username=svc-manager-query-history`, audience `trino`를 내보내는 confidential 서비스 클라이언트다.
LDAP 항목·그룹·OPA 권한이 없어 Trino `GET /v1/query`가 자기 쿼리만 돌려주므로 다른 사용자의 SQL은
Manager에 오지 않는다. `managerQueryHistory.enabled`(beluga-platform)는 `BELUGA_TRINO_TOKEN_ENDPOINT`를
처음 이해하는 Manager 이미지 핀 d4ea6bf부터 true다(D-MQH-3). 원천: keycloak.yaml,
keycloak-clients.yaml, manager.yaml. bootstrap 원장의 `client-secret-manager-query-history` →
iam/platform-system의 `keycloak-manager-query-history-secret/manager-query-history` 전용 복사본.
회전 시 bootstrap, Keycloak sync 후 Manager 재시작이 필요하다. 비밀값을 출력하지 않는다.
토글을 false로 바꾸면 연결은 사라지지만, 이미 있는 realm의 Keycloak 클라이언트(권한 없음)는 남는다. 승인된 폐기 때 삭제한다.

# 특권 접근 인벤토리 및 관리 경계 (Privileged Access Inventory and Administrative Boundaries)

[English](privileged-access-inventory.md) | 한국어

이 문서는 [이슈 #44](https://github.com/dasomel/beluga/issues/44)의 인수 기준 1번("Privileged access paths are inventoried — 특권 접근 경로 인벤토리화")을 충족하기 위한 Beluga 데이터 플랫폼의 특권 접근 인벤토리를 정의한다. 기준 2~5번(특권 작업 구조화 감사 로그 생성, 보호 데이터 경로 DB 접근 로깅 정책 수립 및 적용, 보관/검토 규칙 정의, 정기 감사 보고서 생성) 및 일반적인 특권 접근 관리(PAM) 통제 항목(MFA, 세션 레코딩, 사전 승인 워크플로)은 후속 구현 단계의 대상이며 본 인벤토리 기준선에서는 완료로 주장하지 않는다.

---

## 1. 특권 접근 경로 인벤토리

저장소의 매니페스트 및 스크립트에서 발견된 관리자, 컨트롤 플레인, 데이터베이스 특권 접근 경로를 아래 표에 정리한다. [SECURITY-ko.md](../SECURITY-ko.md)에 따라 어떠한 평문 자격증명이나 시크릿도 Git에 커밋되지 않으며, 런타임 자격증명은 부트스트랩 스크립트 또는 클러스터 컨트롤러에 의해 생성·관리된다.

| 대상 시스템 | 주체 / 계정 | 인증 방식 | 자격증명 출처 (Secret / 스크립트) | 사용자 및 소비자 (Job, 워크로드, 사람) | 접근 로그 기록 위치 |
|---|---|---|---|---|---|
| **쿠버네티스 (k3s)** | `default` (cluster-admin) | kubeconfig 기반 X.509 클라이언트 인증서 | `master-1`의 `/etc/rancher/k3s/k3s.yaml`에서 생성 ([`scripts/cluster/02-k8s-init.sh:35`](../scripts/cluster/02-k8s-init.sh#L35)); [`scripts/kubeconfig.sh:33`](../scripts/kubeconfig.sh#L33)를 통해 `.kube/config`로 추출 | • 부트스트랩 스크립트 ([`scripts/gitops/01-argocd-bootstrap.sh:129`](../scripts/gitops/01-argocd-bootstrap.sh#L129))<br>• 호스트 유틸리티 ([`scripts/credentials.sh:73`](../scripts/credentials.sh#L73))<br>• 운영 에이전트 ([`scripts/agent/operations_agent.py:30`](../scripts/agent/operations_agent.py#L30))<br>• 테스트 스위트 ([`tests/01-cluster-health.sh:18`](../tests/01-cluster-health.sh#L18))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **Keycloak IAM** | `admin` (master 렐름 부트스트랩 관리자) | 관리 콘솔 UI 패스워드 또는 관리 REST API (`/admin/realms/...`) Bearer 토큰 | `iam` 네임스페이스의 Secret `keycloak-admin-credential` (`username`, `password`) ([`gitops/charts/beluga-platform/templates/keycloak.yaml:300`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L300)), [`scripts/gitops/01-argocd-bootstrap.sh:132-135`](../scripts/gitops/01-argocd-bootstrap.sh#L132-L135)가 생성한 루트 Secret `beluga-credentials` (`keycloak-admin-password`)에서 복제 | • Job: `keycloak-ldap-federation` ([`gitops/charts/beluga-platform/templates/keycloak-ldap-federation.yaml:42`](../gitops/charts/beluga-platform/templates/keycloak-ldap-federation.yaml#L42)), `keycloak-group-mapper` ([`gitops/charts/beluga-platform/templates/keycloak-group-mapper.yaml:50`](../gitops/charts/beluga-platform/templates/keycloak-group-mapper.yaml#L50)), `keycloak-clients` ([`gitops/charts/beluga-platform/templates/keycloak-clients.yaml:49`](../gitops/charts/beluga-platform/templates/keycloak-clients.yaml#L49)), `keycloak-users` ([`gitops/charts/beluga-platform/templates/keycloak-users.yaml:54`](../gitops/charts/beluga-platform/templates/keycloak-users.yaml#L54)), `keycloak-role-migration` ([`gitops/charts/beluga-platform/templates/keycloak-role-migration.yaml:46`](../gitops/charts/beluga-platform/templates/keycloak-role-migration.yaml#L46))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **dbt 변환 서비스** | Keycloak 클라이언트 `dbt`, Trino 주체 `svc-dbt`, LDAP 그룹 `transformers` | OAuth2 client credentials에 `scope=openid` 요청 → 토큰 (audience `trino`); Trino 기본 UserInfo 검증이 `preferred_username`을 읽음; LDAP 엔트리는 비밀번호 없음 | 부트스트랩 생성 `beluga-credentials/client-secret-dbt`; `iam`, `analytics`에만 `keycloak-dbt-client-secret/dbt`로 복제 | `keycloak-clients`가 클라이언트 교정; `openldap-init`이 LDAP 신원·그룹 시딩; dbt 파드가 analytics 키 소비 (DAG 레인) | 사람 자격증명 없음; 정책 권한·라이브 거부 검증은 POLICY 레인 소유. [접근 가이드](access-guide.md#dbt-서비스-신원-d-dbt-29) 참고. |
| **Iceberg 유지보수 서비스** | Keycloak `maintenance`, Trino `svc-maintenance`, LDAP `maintainers` | client credentials + `scope=openid`; access token/UserInfo 주체 고정, audience `trino`; LDAP 비밀번호 없음 | `beluga-credentials/client-secret-maintenance` → `iam`, `analytics`의 전용 `keycloak-maintenance-client-secret/maintenance`; 공용 Secret 제외 | `keycloak-clients`, `openldap-init`, analytics 유지보수 파드 | 명시 테이블 5개에서 optimize/expire_snapshots만 허용; 0컬럼 스캔만 허용(PII lake.customers 포함 행 수 노출), 컬럼 값 SELECT·DML·DDL 없음(D-MAINT-6). [ADR-0008](adr/0008-iceberg-maintenance-service-identity-ko.md), [라이브 검사](../tests/28-iceberg-maintenance.sh). |
| **OpenLDAP (루트 관리자)** | `cn=admin,dc=beluga,dc=internal` (루트 디렉터리 관리자) | LDAP (포트 389) 또는 LDAPS (포트 636) 단순 바인드(simple bind) 및 패스워드 | `iam` 네임스페이스의 Secret `ldap-admin-credential` (`password`) ([`gitops/charts/beluga-platform/templates/openldap.yaml:149`](../gitops/charts/beluga-platform/templates/openldap.yaml#L149)), [`scripts/gitops/01-argocd-bootstrap.sh:155-157`](../scripts/gitops/01-argocd-bootstrap.sh#L155-L157)가 생성한 루트 Secret `beluga-credentials` (`ldap-admin-password`)에서 복제 | • Job: `openldap-init` ([`gitops/charts/beluga-platform/templates/openldap.yaml:319`](../gitops/charts/beluga-platform/templates/openldap.yaml#L319)), `keycloak-ldap-federation` ([`gitops/charts/beluga-platform/templates/keycloak-ldap-federation.yaml:47`](../gitops/charts/beluga-platform/templates/keycloak-ldap-federation.yaml#L47))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **OpenLDAP (읽기 전용 서비스 바인드)** | `uid=trino-reader,ou=services,dc=beluga,dc=internal` | LDAPS (포트 636) 단순 바인드 및 패스워드 | `iam` 및 `analytics` 네임스페이스의 Secret `ldap-reader-credential` (`username`, `password`) ([`scripts/gitops/01-argocd-bootstrap.sh:162-171`](../scripts/gitops/01-argocd-bootstrap.sh#L162-L171)); `openldap-init` Job이 디렉터리에 계정 생성 ([`gitops/charts/beluga-platform/templates/openldap.yaml:263-268`](../gitops/charts/beluga-platform/templates/openldap.yaml#L263-L268)) | • Job: `openldap-init` ([`gitops/charts/beluga-platform/templates/openldap.yaml:334`](../gitops/charts/beluga-platform/templates/openldap.yaml#L334))<br>• 워크로드: `analytics` 네임스페이스의 Trino 코디네이터 ([`gitops/charts/beluga-data/templates/06-trino.yaml:302`](../gitops/charts/beluga-data/templates/06-trino.yaml#L302)) 및 워커 파드 ([`gitops/charts/beluga-data/templates/06-trino.yaml:444`](../gitops/charts/beluga-data/templates/06-trino.yaml#L444)) (`group-provider.properties`)<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **PostgreSQL (클러스터 수퍼유저)** | `postgres` | PostgreSQL 네이티브 프로토콜 (포트 5432) 패스워드 | `database` 네임스페이스의 Secret `postgres-main-superuser`, CNPG 오퍼레이터가 자동 생성 및 관리(순환은 이 저장소에서 확립되지 않음) ([`gitops/charts/beluga-data/templates/02-cnpg.yaml:17-21`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L17-L21)) | • 컨트롤러: CNPG 오퍼레이터 (`cnpg-controller-manager`) 클러스터 조정 및 유지보수 ([`gitops/charts/beluga-data/templates/02-cnpg.yaml:12-25`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L12-25))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **PostgreSQL (애플리케이션 DB 소유자)** | `beluga_admin` (`WITH REPLICATION CREATEROLE`) | PostgreSQL 네이티브 프로토콜 (포트 5432) 패스워드 | 네임스페이스 `database`, `governance`, `streaming`, `lakehouse`, `orchestration`, `analytics`에 복제된 Secret `postgres-admin-credential` (`username`, `password`) 및 `iam` 네임스페이스의 Secret `keycloak-db-credential`, [`scripts/gitops/01-argocd-bootstrap.sh:125-140`](../scripts/gitops/01-argocd-bootstrap.sh#L125-L140)이 생성한 루트 Secret `beluga-credentials` (`pg-password`)에서 파생 | • Job: `db-roles-setup` ([`gitops/charts/beluga-data/templates/02c-db-roles.yaml:62`](../gitops/charts/beluga-data/templates/02c-db-roles.yaml#L62)), `shop-seed` ([`gitops/charts/beluga-data/templates/02b-shop-seed.yaml:58`](../gitops/charts/beluga-data/templates/02b-shop-seed.yaml#L58)), `lakekeeper-migrate` ([`gitops/charts/beluga-data/templates/04-lakekeeper.yaml:42`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L42))<br>• 워크로드: Keycloak (`iam`, `keycloak-db-credential` 참조, [`gitops/charts/beluga-platform/templates/keycloak.yaml:288-296`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L288-L296)), OpenMetadata (`governance`, [`gitops/charts/beluga-data/templates/11-openmetadata.yaml:92`](../gitops/charts/beluga-data/templates/11-openmetadata.yaml#L92)), Lakekeeper (`lakehouse`, [`gitops/charts/beluga-data/templates/04-lakekeeper.yaml:83`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L83)), Airflow (`orchestration`, [`gitops/charts/beluga-data/templates/07-airflow.yaml:157`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L157)), Superset (`analytics`, [`gitops/charts/beluga-data/templates/08-superset.yaml:166`](../gitops/charts/beluga-data/templates/08-superset.yaml#L166)), Debezium CDC (`streaming`, [`gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml:230`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L230))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **PostgreSQL (애플리케이션 로그인 롤)** | `beluga-admin` (`admins` 상속), `beluga-engineer` (`engineers` 상속), `beluga-analyst` (`analysts` 상속) | `pg_hba.conf` 내 LDAP 인증 위임 (`openldap.iam.svc.cluster.local`, simple bind) 패스워드 ([`gitops/charts/beluga-data/templates/02-cnpg.yaml:46`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46)) | OpenLDAP 디렉터리 사용자 자격증명, [`scripts/gitops/01-argocd-bootstrap.sh:105-115`](../scripts/gitops/01-argocd-bootstrap.sh#L105-L115)가 루트 Secret `beluga-credentials` (`user-password-admin`, `user-password-engineer`, `user-password-analyst`)에 생성; 계정과 멤버십은 [`policies/logins.yaml`](../policies/logins.yaml)에 선언되어 [`gitops/charts/beluga-data/files/db-roles.sql:55-76`](../gitops/charts/beluga-data/files/db-roles.sql#L55-L76) Generated Body로 컴파일되며(ADR-0013), pg_hba 라인은 [`gitops/charts/beluga-data/templates/02-cnpg.yaml:46`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46)에 선언 | *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **PostgreSQL (Manager 감사 DB)** | `manager_owner` (DB 소유자, 마이그레이션 전용), `manager_writer` (Manager 런타임; `sso_change_event` INSERT/SELECT, `sso_change_requests` SELECT/INSERT/UPDATE, DDL 없음) | 비밀번호 + TLS(CNPG CA 대상 `verify-full`), `manager-db-rw.platform-system.svc.cluster.local:5432`; 인그레스는 NetworkPolicy `manager-db-ingress`로 제한 | `platform-system`의 Secret `manager-db-owner`, `manager-db-writer`. 루트 Secret `beluga-credentials`(`manager-db-owner-password`, `manager-db-writer-password`)에서 [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)의 `ensure_manager_db_secrets`가 채운다 | • Job: `manager-db-migrate` ([`gitops/charts/beluga-platform/templates/manager-db.yaml`](../gitops/charts/beluga-platform/templates/manager-db.yaml))<br>• 워크로드: `manager-domain-api` ([`gitops/charts/beluga-platform/templates/manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml))<br>• 사람: *이 저장소에서 확립되지 않음* | *이 저장소에서 확립되지 않음* |
| **GitHub App + ArgoCD reader (Manager)** | `dasomel/beluga`에 설치한 GitHub App(Contents/Pull requests write, Metadata read; 병합 호출 없음, 쓰기는 `sso/*` 브랜치와 `gitops/values/sso.yaml`로 한정); Kubernetes ServiceAccount `manager-domain-api`와 Role `manager-argocd-app-reader`(`argocd`의 `applications.argoproj.io` `beluga-platform`/`beluga-data`에 대한 `get`만) | App JWT(RS256, 10분)를 1시간 설치 토큰으로 교환; ServiceAccount projected 토큰(`expirationSeconds: 3600`)으로 Kubernetes API 호출 | `platform-system`의 Secret `manager-github-app`(`app-id`, `installation-id`, `private-key.pem`). 소유자가 수동 생성(Git 밖, 부트스트랩 스크립트 없음; Kakao 재배포·DR 체크리스트)하고 kubelet이 마운트하므로 Secret `get` Role은 없다(D-MSSO-15/16) | • 워크로드: `manager-domain-api` ([`gitops/charts/beluga-platform/templates/manager.yaml`](../gitops/charts/beluga-platform/templates/manager.yaml))<br>• 사람: App 개인 키를 가진 소유자 | GitHub의 App/감사 로그와 PR 이력; Manager 감사 DB의 `sso_change_event` 행; Kubernetes API 감사 로그는 *이 저장소에서 확립되지 않음* |
| **APISIX Gateway Admin API** | `admin` 롤 | HTTP 헤더 `X-API-KEY: <key>` 기반 관리 API (포트 9180) 호출 | `platform-system` 네임스페이스의 Secret `apisix-admin-credential` (`key`), [`scripts/gitops/01-argocd-bootstrap.sh:173-176`](../scripts/gitops/01-argocd-bootstrap.sh#L173-L176)가 생성한 루트 Secret `beluga-credentials` (`apisix-admin-key`)에서 복제되어 APISIX에는 env `APISIX_ADMIN_KEY`로 주입([`apisix-gateway.yaml:190-194`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L190-L194))되고, Ingress Controller는 GatewayProxy `adminKey.valueFrom.secretKeyRef`로만 읽는다([`apisix-gateway.yaml:457-477`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L457-L477)). APISIX 3.21부터 `admin_key` 각 항목에 `role` 필수(여기는 `admin`) | • 컨트롤러: `platform-system` 네임스페이스의 `apisix-ingress-controller` 2.2.0이 CR(`ApisixRoute`, `ApisixUpstream`, `ApisixTls`, `ApisixGlobalRule`)로 만든 전체 설정을 각 APISIX 파드의 standalone Admin API `/apisix/admin/configs`로 푸시(#757부터 etcd 없음) ([`gitops/charts/beluga-platform/templates/apisix-gateway.yaml:500`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L500))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **ArgoCD GitOps** | `admin` | 웹 UI 패스워드 또는 CLI / REST API Bearer 토큰 | `argocd` 네임스페이스의 Secret `argocd-initial-admin-secret` (`password`), [`scripts/gitops/01-argocd-bootstrap.sh:17`](../scripts/gitops/01-argocd-bootstrap.sh#L17)의 설치 매니페스트 적용 과정에서 자동 생성 | • 호스트 유틸리티: [`scripts/credentials.sh:167`](../scripts/credentials.sh#L167)<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **SeaweedFS S3 스토리지** | S3 식별자: `lakekeeper-service` (`Admin:beluga-lake`, `Read`, `Write`, `List`, `Tagging`), `trino-service` (`Read`, `Write`, `List`, `Tagging`), `flink-service` (`Read`, `Write`, `List`, `Tagging`), `postgres-backup-service` (`beluga-postgres-backups`에 `Read`, `Write`, `List`, `Tagging`, Admin 없음), `postgres-backup-provisioner` (`Admin:beluga-postgres-backups`만. 주의: SeaweedFS에서 `Admin:<bucket>`은 생성 전용이 아니라 해당 버킷의 전체 제어(읽기·쓰기·삭제)이며, 상시 소비자 없이 단명 훅 Job에만 Secret을 투영하므로 수용. filer mkdir·`weed shell s3.bucket.create` 대안은 인증 없는 filer(:8888)에 의존해 비채택 — 기존 별개 노출 문제로 후속 관찰; 버킷 생성용 `postgres-backup-bucket` Sync 훅 Job 전용, `storage`의 Secret `postgres-backup-provisioner-credential`. D-AIRFLOW-RLOG-1로 `Admin:airflow-logs`가 더해져 같은 훅이 Airflow 로그 버킷도 만든다), `airflow-log-service` (`airflow-logs`에만 `Read`, `Write`, `List`. D-AIRFLOW-RLOG-1, Airflow 원격 태스크 로그) | AWS S3 HMAC-SHA256 서명 (Access Key ID + Secret Access Key) | `storage` 네임스페이스의 통합 Secret `seaweedfs-s3-credentials` ([`gitops/charts/beluga-data/templates/01-seaweedfs.yaml:23-52`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L23-L52)), [`scripts/gitops/01-argocd-bootstrap.sh:186-218`](../scripts/gitops/01-argocd-bootstrap.sh#L186-L218)에서 생성; 서비스별 분리 Secret `lakekeeper-s3-credential` (`lakehouse`), `trino-s3-credential` (`analytics`), `flink-s3-credential` (`streaming`), `postgres-backup-s3-credential` (`database`), `airflow-s3-log-credential` (`orchestration`) | • Job: `lakekeeper-bootstrap` ([`gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:40-45`](../gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml#L40-L45)), Flink 작업 ([`gitops/charts/beluga-data/templates/14-flink-jobs.yaml:43-48`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L43-L48))<br>• 워크로드: Trino 코디네이터 ([`gitops/charts/beluga-data/templates/06-trino.yaml:321`](../gitops/charts/beluga-data/templates/06-trino.yaml#L321)) 및 워커 ([`gitops/charts/beluga-data/templates/06-trino.yaml:456`](../gitops/charts/beluga-data/templates/06-trino.yaml#L456)), Flink 디플로이먼트 ([`gitops/charts/beluga-data/templates/05-flink-operator.yaml:67`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L67)), CloudNativePG PostgreSQL 백업 파드 (`database`, [`gitops/charts/beluga-data/templates/02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **Lakekeeper Iceberg 카탈로그** | REST 관리 및 카탈로그 API | OIDC bearer token 및 OpenFGA 인가 (`lakekeeper.openfga.enabled=true`); `trino`, `flink`, `lakekeeper-admin` 서비스 계정은 client_credentials와 `lakekeeper` audience 사용 ([`gitops/charts/beluga-data/templates/04-lakekeeper.yaml:57`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L57)) | 관리 API 자격증명 미구성; 백엔드 DB 및 S3 스토리지는 `postgres-admin-credential` ([`gitops/charts/beluga-data/templates/04-lakekeeper.yaml:42`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L42)) 및 `lakekeeper-s3-credential` ([`gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:40`](../gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml#L40)) 사용 | • Job: `lakekeeper-migrate` ([`gitops/charts/beluga-data/templates/04-lakekeeper.yaml:42`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml#L42)), `lakekeeper-bootstrap` ([`gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:40`](../gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml#L40))<br>• 워크로드: Trino Iceberg 커넥터 (`analytics`, [`gitops/charts/beluga-data/templates/06-trino.yaml:52`](../gitops/charts/beluga-data/templates/06-trino.yaml#L52)), Flink Iceberg 커넥터 (`streaming`, [`gitops/charts/beluga-data/templates/14-flink-jobs.yaml:65`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L65))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **Apache Airflow** | Keycloak SSO 사용자(로컬 관리자 없음), ServiceAccount `airflow` | • 로컬 관리자 없음: 컨테이너는 `airflow db migrate` / `fab-db migrate`와 구성 요소만 실행하며 `standalone`이나 사용자 생성은 하지 않는다 ([`gitops/charts/beluga-data/templates/07-airflow.yaml:223-238`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L223-L238))<br>• SSO: FAB 인증 매니저 기반 Keycloak OIDC (`webserver_config.py`, [`gitops/charts/beluga-data/templates/07-airflow.yaml:78-109`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L78-L109)), 모든 SSO 사용자는 `Viewer`로 등록되고 그룹→롤 매핑은 의도적으로 생략(apache/airflow#54098)<br>• K8s API: `airflow-pod-operator` Role을 보유한 ServiceAccount 토큰 ([`gitops/charts/beluga-data/templates/07-airflow.yaml:8-70`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L8-L70)) | • OIDC 클라이언트 시크릿은 [`scripts/gitops/01-argocd-bootstrap.sh:286`](../scripts/gitops/01-argocd-bootstrap.sh#L286)가 생성하고 [`scripts/gitops/01-argocd-bootstrap.sh:480`](../scripts/gitops/01-argocd-bootstrap.sh#L480)에서 동기화하는 `keycloak-client-secrets` (`airflow`)에서 주입 ([`gitops/charts/beluga-data/templates/07-airflow.yaml:282`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L282))<br>• ServiceAccount 토큰은 쿠버네티스가 자동 마운트 ([`gitops/charts/beluga-data/templates/07-airflow.yaml:137`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L137)) | • 워크로드: `KubernetesPodOperator`로 실행되는 Airflow DAG (`iceberg_maintenance.py`, [`gitops/charts/beluga-data/templates/07-airflow.yaml:119`](../gitops/charts/beluga-data/templates/07-airflow.yaml#L119))<br>• 원격 태스크 로그(D-AIRFLOW-RLOG-1): SeaweedFS S3 identity `airflow-log-service`(`airflow-logs` 버킷만), Secret `airflow-s3-log-credential`(`orchestration`)을 컨테이너 기동 시 연결 `beluga_s3_logs`로 조립 ([런북](runbooks/airflow-remote-logging-ko.md))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |
| **Trino 쿼리 운영** | 코디네이터의 Web UI와 `/v1/query` | `admins` 그룹의 Keycloak/LDAP 사용자; OPA `ViewQueryOwnedBy`, `FilterViewQueryOwnedBy`, `KillQueryOwnedBy`(D-QOWN-1, [`policies/catalog.yaml`](../policies/catalog.yaml)) | 관리자 본인의 자격증명; 별도 Secret 없음 | LDAP `admins`의 사람 | 다른 사용자의 쿼리 조회와 종료. 조회 범위는 리터럴을 포함한 SQL 본문, 그리고 `/v1/query/<id>`로 보이는 소유자 세션(그룹, 클라이언트 주소, user agent, 세션 속성), 스테이지, 입력, 참조 테이블. 시스템 테이블·시스템 정보·impersonation·프로시저 권한은 없음. [Trino 포화 런북](runbooks/trino-saturation-ko.md) |
| **Apache Superset** | 로컬 관리자 `superset-admin` (D-ADMIN-2, 예전 설치의 로컬 `admin` 행은 기동마다 무작위 비밀번호로 바뀜), Keycloak SSO `admins` 그룹 (`AUTH_ROLES_MAPPING`을 통해 `Admin` 롤 매핑). `engineers`/`analysts`도 내장 `sql_lab` 롤을 받는다(D-SSQL-1: SQL Lab, 저장 쿼리, CSV·저장 쿼리 내보내기, 즉 이미 조회 가능한 데이터의 대량 다운로드. 데이터베이스 접근은 없음). 분석가는 import Job이 "Beluga Trino" 데이터베이스에 대한 `database_access` 하나만 유지하는 `beluga_trino_sql` 롤로(D-SSQL-2), 엔지니어는 Alpha로 그 데이터베이스에 접근한다. 모든 SQL Lab 쿼리는 분석가 Trino 정책인 공용 `trino-svc` 연결로 실행된다(사용자 위임 없음) | • 로컬 관리자: 데이터베이스 인증 기반 사용자명/패스워드 (`/api/v1/security/login`)<br>• SSO 사용자: Keycloak OAuth2 / OIDC 인가 코드 흐름 ([`gitops/charts/beluga-data/templates/08-superset.yaml:7-68`](../gitops/charts/beluga-data/templates/08-superset.yaml#L7-L68)) | `analytics` 네임스페이스의 Secret `superset-credential` (`admin-password`, `secret-key`), [`scripts/gitops/01-argocd-bootstrap.sh:278-292`](../scripts/gitops/01-argocd-bootstrap.sh#L278-L292)가 생성한 루트 Secret `beluga-credentials` (`superset-admin-password`, `superset-secret-key`)에서 [`scripts/gitops/01-argocd-bootstrap.sh:525-530`](../scripts/gitops/01-argocd-bootstrap.sh#L525-L530)이 파생 | • Job: REST API로 대시보드를 생성하는 `superset-dashboard-import` ([`gitops/charts/beluga-data/templates/15-superset-import.yaml:3-5`](../gitops/charts/beluga-data/templates/15-superset-import.yaml#L3-L5))<br>• 사람: *이 저장소에 수립되지 않음* | *이 저장소에 수립되지 않음* |

---

## 2. 자격증명 경계 및 로깅 통제 현황

### A. 비밀값 미커밋 원칙 및 런타임 생성
[SECURITY-ko.md](../SECURITY-ko.md) 및 [docs/configuration-sources-ko.md](configuration-sources-ko.md)에 따라 평문 암호나 API 토큰은 Git에 일절 저장되지 않는다:
- **루트 자격증명**: [`scripts/gitops/01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)가 `openssl rand -hex`로 난수를 생성하여 `platform-system` 네임스페이스의 `beluga-credentials` Secret에 저장한다.
- **네임스페이스 격리 파생 Secret**: `01-argocd-bootstrap.sh`는 각 워크로드 네임스페이스에 필요한 최소 자격증명만 비관리(unmanaged) Secret(`postgres-admin-credential`, `keycloak-admin-credential`, `keycloak-db-credential`, `ldap-admin-credential`, `ldap-reader-credential`, `apisix-admin-credential`, `superset-credential`, `seaweedfs-s3-credentials`, `postgres-backup-s3-credential`)으로 복제한다.
- **오퍼레이터 자격증명**: CloudNativePG는 런타임에 `postgres-main-superuser`와 `postgres-main-app`을 생성하며, 이들의 순환은 이 저장소에서 확립되지 않았다. cert-manager는 `*-tls-secret` 인증서를 발급하고 각 Certificate의 `renewBefore`에 따라 만료 전에 갱신한다(`scripts/ci/check-certificate-inventory.py`가 강제).

### B. 컴포넌트별 감사 로깅 수립 현황
저장소 검증 결과 현재 매니페스트에는 전용 보안 감사 로깅 정책이 대부분 구성되어 있지 않다:
1. **쿠버네티스 API**: [`scripts/cluster/02-k8s-init.sh:27-31`](../scripts/cluster/02-k8s-init.sh#L27-L31)의 k3s 기동 옵션에 `--audit-policy-file` 또는 `--audit-log-path`가 지정되어 있지 않다.
2. **PostgreSQL**: [`gitops/charts/beluga-data/templates/02-cnpg.yaml:47-51`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L47-L51)의 `postgresql.parameters`에 `pgaudit` 확장이나 연결/문장 감사 플래그(`log_connections`, `log_disconnections`, `log_statement`)가 선언되어 있지 않다.
3. **OpenLDAP**: [`gitops/charts/beluga-platform/templates/openldap.yaml:120-160`](../gitops/charts/beluga-platform/templates/openldap.yaml#L120-L160)의 slapd 데몬에 `slapo-accesslog` 오버레이가 설정되어 있지 않다.
4. **Keycloak 및 ArgoCD**: 관리자 감사 로그 대상지 또는 외부 감사 이벤트 전달은 이 저장소에 수립되어 있지 않다.
5. **APISIX**: HTTP 요청 접근 로그는 `/dev/stdout`으로 출력되도록 구성되어 있으나([`gitops/charts/beluga-platform/templates/apisix-gateway.yaml:81`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L81)), 관리자 변경 감사 로깅은 이 저장소에 수립되어 있지 않다.
6. **Superset**: 전용 관리자 감사 로깅 또는 보안 모니터링 연동은 이 저장소에 수립되어 있지 않다.

---

## 3. 이슈 #44 인수 기준 추적 상태

| 인수 기준 | 상태 | 구현 증적 |
|---|---|---|
| **기준 1**: Privileged access paths are inventoried. (특권 접근 경로 인벤토리화) | **완료 (Complete)** | 본 문서 ([`docs/privileged-access-inventory.md`](privileged-access-inventory.md) / [`docs/privileged-access-inventory-ko.md`](privileged-access-inventory-ko.md))에서 증명 및 서술. |
| **기준 2**: Security-relevant privileged actions generate structured records. (보안 관련 특권 작업 구조화 감사 로그 생성) | 보류 (Pending) | 미완료; 이슈 #44 후속 작업에서 구현 예정. |
| **기준 3**: Database access logging policy is documented and enforced for protected data paths. (보호 데이터 경로 DB 접근 로깅 정책 수립 및 적용) | 보류 (Pending) | 미완료; 이슈 #44 후속 작업에서 구현 예정. |
| **기준 4**: Retention/review rules are defined. (보관 및 검토 규칙 정의) | 보류 (Pending) | 미완료; 이슈 #44 후속 작업에서 구현 예정. |
| **기준 5**: A periodic privileged-access evidence report can be generated. (정기 특권 접근 증적 보고서 생성) | 보류 (Pending) | 미완료; 이슈 #44 후속 작업에서 구현 예정. |

## Manager 카탈로그 읽기 신원 (이슈 #372)

[ADR-0010](adr/0010-manager-lakekeeper-read-identity-ko.md): `manager-catalog-reader`는
`oidc~svc-manager-catalog-reader`로 warehouse `lake`의 `describe`만 받는다. LDAP/공유 Secret을
사용하지 않는다. 인증된 모든 Manager 사용자는 이름/수를 보며, 이 신원은 데이터·실제 컬럼·location을
받지 않는다(화면의 선언된 컬럼 이름·설명은 Git에서 온다, ADR-0015 D-DQC-1).
`managerCatalogReader.enabled`는 양 차트에서 함께 제어한다(Manager 이미지 핀 ea27200부터 양 차트 기본 true, D-MCAT-7).
원천: keycloak.yaml + keycloak-clients.yaml, lakekeeper-bootstrap, manager.yaml, lakekeeper-ingress.
bootstrap 원장의 `client-secret-manager-catalog-reader` → iam/platform-system의
`keycloak-manager-catalog-reader-secret/manager-catalog-reader` 전용 복사본. 회전 시 bootstrap,
Keycloak sync 후 Manager 재시작이 필요하다. 비밀값을 출력하지 않는다.
진입점은 `https://manager.<baseDomain>`의 기존 PKCE 로그인이다. catalog API는 UI가 직접 호출하지 않는다.
검증: `MANAGER_LAKEKEEPER_LIVE=1 bash tests/30-manager-lakekeeper-assets.sh` (라이브 전용).
같은 Secret의 두 번째 사용처(#82, 읽기 전용): `tests/50-intake-reconcile-live.sh`
(`scripts/ops/intake_reconcile_live.py`)가 이 클라이언트로 `catalog.<baseDomain>`을 거쳐 `lake.orders`
테이블 메타데이터를 읽고, 현재 스냅샷 id와 summary 카운터만 출력한다(진단용). 시크릿과 토큰은 비공개
임시 디렉터리의 0600 파일에만 둔다. 같은 프로브는 `public.orders` 키를 CNPG `postgres` 슈퍼유저로
`kubectl exec psql`의 `BEGIN READ ONLY` 안에서 읽고(tests/33 경로), Iceberg 키는 `beluga-analyst`로
읽는다(tests/07 경로).
`tests/51-audit-logging-live.sh`(#44, 읽기 전용)는 같은 슈퍼유저 `kubectl exec psql` 경로로 `BEGIN READ ONLY`
안에서 Keycloak `realm` 테이블의 이벤트 설정을 읽고, `service/opa`로 `kubectl port-forward`해 합성 정책 평가
1건(사용자 `beluga-audit-probe`)을 보낸 뒤 그 결정을 `kubectl logs`에서 찾는다. decision_id, 줄 수, 타임스탬프만
출력한다(실제 결정 입력에는 사용자 신원이 담긴다).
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

## Manager 품질 읽기 신원 (ADR-0015)

[ADR-0015](adr/0015-manager-catalog-governance-and-quality-ko.md) D-DQC-2: `manager-quality-reader`는
`preferred_username=svc-manager-quality-reader`, audience `trino`를 내보내는 confidential 서비스 클라이언트다. 비밀번호 없는 LDAP
항목이 있고 `quality_readers`의 유일한 구성원이며, 이 그룹의 권한은 `gold_shop.dbt_run_audit`의 `select` 하나다(dbt 검사
이름·상태·건수, 행 값 없음). 스키마·테이블·컬럼 목록은 볼 수 없다. PostgreSQL에는 선언된 다른 롤처럼 권한 없는
`quality_readers` NOLOGIN 롤이 생긴다. 로그인한 모든 Manager 사용자가 결과를 본다.
`managerQualityReader.enabled`(beluga-platform)는 Keycloak 클라이언트와 Manager 연결을 켜고 끈다. LDAP 항목과 정책은 토글과
무관하게 있다. Manager 이미지 핀 ebe35f4부터 true다. 원천: `policies/`, openldap.yaml, keycloak.yaml, keycloak-clients.yaml, manager.yaml.
bootstrap 원장의 `client-secret-manager-quality-reader` → iam/platform-system의
`keycloak-manager-quality-reader-secret/manager-quality-reader` 전용 복사본이며, 토글을 켜기 전에 있어야 한다. 회전 시 승인된
bootstrap, Keycloak sync 후 Manager 재시작이 필요하다. 비밀값을 출력하지 않는다.
토글을 꺼도 이미 있는 realm의 Keycloak 클라이언트는 남는다. 승인된 폐기 때 삭제한다.
검증: `tests/53-manager-quality-reader.sh` (읽기 전용, 토글이 꺼져 있으면 SKIP).

## 관측성 수집기 (이슈 #408, 선언 상태)

`platform-system/victoria-metrics` ServiceAccount에만 ClusterRole
`victoria-metrics-scraper`(`list/watch nodes`, `get nodes/metrics`)를 부여한다.
임의 kubelet API도 허용하는 `nodes/proxy`는 쓰지 않고 직접 TLS `:10250`로 수집한다.
`victoria-metrics-pod-discovery` Role/RoleBinding은 `database`와 `platform-system`의
`list/watch pods`만 허용한다. Secret API·워크로드 쓰기는 없다. VM만 회전되는 SA
토큰/CA를 마운트하며 vmalert/Alertmanager는 자동 토큰 마운트를 끈다. 기존 admin
키는 VM에만 file:// 마운트한다. 조회·remote write/read에는 이 키가 필요 없다.
VM ingress에 Grafana 외 vmalert를 추가한다(둘 다 ingest 경로 도달 가능; VM은
엔드포인트별 권한이 없음). CiliumNetworkPolicy `victoria-metrics-entity-egress`는
VM만 선택해 `kube-apiserver` TCP 443/6443, `host`/`remote-node` TCP 10250을 허용한다.
`observability.ciliumEntityEgress`는 기본 true이며 비 Cilium 환경에서 끄면 별도의
노드/API 연결 경로를 설계해야 한다. NetworkPolicy는 CNPG를 선택 Pod:9187로 제한한다.
Grafana Editor 이상(`engineers` 및 `admins`)은 Alertmanager 데이터소스로 silence를
생성할 수 있다. 디스크/WAL 경보를 무음 처리하는 특권 작업이며 Alertmanager 외부에는
silence 감사 기록이 없다. database/platform-system에는 namespace default-deny가
있으며(D-NP-DB-1, D-NP-PS-1) manager-db의 Pod ingress 격리에는 별도 metrics allow가 필요하다.
신규 컴포넌트는 내부 전용이다. 원천은 `gitops/charts/beluga-platform/templates/`의
`observability-rbac.yaml`, `observability-alerting-networkpolicy.yaml`, `observability.yaml`.
일반 RBAC 인벤토리 검사기는 없어(Manager 검사는 Manager 전용)
`scripts/ci/check-alerting-pipeline.py`에 해당 RBAC 계약·음성 fixture를 추가했다.
Serving CA/SAN·token webhook 인증·Pod→node 연결성·SD는 테스트 31로 실측해야 한다.
API proxy 대안은 별도 검토한 `nodes/proxy` 승인이 필요하며 현재 권한에는 없다.
API 감사 로그는 여전히 미설정이다.

## CNPG 인증서 만료 읽기 신원 (이슈 #47, D-ALERT-39, 선언 상태)

`platform-system/cnpg-cert-expiry` ServiceAccount(같은 이름의 CronJob, 매시)는 `database`와 `platform-system`의
Role `cnpg-cert-expiry-reader`에 바인딩된다: `resourceNames`로 각각 `postgres-main`, `manager-db`에 한정한
`get clusters.postgresql.cnpg.io`만 허용한다. Secret 접근·list/watch·쓰기·ClusterRole은 없다. 토큰은 Job 파드에만
마운트된다. egress는 Kubernetes API와 VictoriaMetrics:8428이며, VM ingress가 이 파드도 받는다(VM은 엔드포인트별
권한이 없어 수집·조회 경로에 도달할 수 있다). 릴리스 preflight는 실행자 본인의 자격증명으로 Strimzi `*-ca-cert`
Secret 두 개의 `ca.crt` 키만 추가로 읽는다(`kubectl get -o jsonpath`). 원천:
`gitops/charts/beluga-platform/templates/cnpg-cert-expiry.yaml`.

# Beluga 서비스 접근 가이드

Beluga 데이터 플랫폼의 서비스 접근 URL, DNS 설정, kubectl 접근 방법, 인증 정보 및 트러블슈팅 절차를 정리한다.

> **Vagrant 로컬 환경 기준**: APISIX 게이트웨이 + MetalLB LoadBalancer 기반으로 모든 서비스가 `*.local.beluga.internal` 도메인, **포트 80**으로 통일 접근된다.

> **Kakao Cloud 배포**(현재 클러스터 없음, 재배포 시 참고): 이 가이드의 IP/포트(192.168.77.x, MetalLB)는 Vagrant 기준이다. Kakao Cloud에서는 NLB 공인 IP가 게이트웨이 진입점이다 — [csp/kakao-cloud/README.ko.md](../csp/kakao-cloud/README.ko.md) 참고.

> **Colima 단일 노드**: 호스트 API 터널·게이트웨이 릴레이·라이브 테스트는 [Colima 안내](colima-single-node-ko.md)를 따른다.

---

## 1. 네트워크 구성

| 구성요소 | IP | 설명 |
|----------|-----|------|
| Master-1 | `192.168.77.10` | 컨트롤플레인, dnsmasq DNS 서버 (`:53`) |
| Worker-1 | `192.168.77.21` | 데이터 워크로드 (DNS: Master-1 포워딩 / split-DNS) |
| Worker-2 | `192.168.77.22` | 데이터 워크로드 (DNS: Master-1 포워딩 / split-DNS) |
| Worker-3 | `192.168.77.23` | 데이터 워크로드 (DNS: Master-1 포워딩 / split-DNS) |
| MetalLB VIP | `192.168.77.200` | APISIX LoadBalancer IP |

### DNS 해석 아키텍처
- **dnsmasq (Master-1)**: `*.local.beluga.internal` 와일드카드 질의를 APISIX LoadBalancer IP(`192.168.77.200`)로 자동 응답한다 (`scripts/cluster/10-dnsmasq.sh`).
- **워커 노드**: `10-worker-dns.sh` 스크립트로 `systemd-resolved` drop-in (`/etc/systemd/resolved.conf.d/beluga-worker.conf`)을 설정하여 `*.local.beluga.internal` 도메인을 Master-1(`192.168.77.10`)로 포워딩하는 split-DNS로 작동한다.
- **k3s CoreDNS**: `coredns-custom` ConfigMap 한 곳에만 `local.beluga.internal:53` forward 존을 정의하여 파드 내부에서 도메인을 자동 해독한다. (중복 존 정의 시 CoreDNS가 크래시된다.)

---

## 2. 호스트(개발자 PC) DNS 1회 설정

### Option A: macOS resolver 설정 (정식 권장 방식)

macOS의 `/etc/resolver` 기능을 사용하면 `/etc/hosts` 파일 수정 없이 `*.local.beluga.internal` 도메인 질의만 Master-1 dnsmasq로 자동 위임된다. 새로운 서브도메인이 추가되어도 수동 등록이 불필요하다.

```bash
sudo mkdir -p /etc/resolver
echo 'nameserver 192.168.77.10' | sudo tee /etc/resolver/local.beluga.internal
```

설치 후 정상 동작 확인:
```bash
scutil --dns | grep -A 5 "local.beluga.internal"
ping -c 1 sso.local.beluga.internal
```

### Option B: `/etc/hosts` 블록 등록 (대안)

macOS `/etc/resolver`를 사용하지 않거나 Linux 호스트인 경우, SwitchHosts 방식의 블록 단위 hosts 관리 스크립트를 사용해 `/etc/hosts`에 안전하게 등록/관리한다.

```bash
# hosts 블록 등록 및 최신화 (자동 백업 및 DNS 플러시 포함)
bash scripts/hosts.sh --apply

# 다른 프로젝트 작업 시 임시 비활성화 (주석 처리 토글 OFF)
bash scripts/hosts.sh --off

# Beluga 작업 재개 시 활성화 (주석 해제 토글 ON)
bash scripts/hosts.sh --on

# 상태 확인
bash scripts/hosts.sh --status

# 클러스터 종료 시 hosts 블록 완전 제거
bash scripts/hosts.sh --remove
```

---

## 3. kubectl 접근 설정

k3s가 Master-1 생성하는 기본 kubeconfig (`/etc/rancher/k3s/k3s.yaml`)는 server 주소가 `127.0.0.1`로 되어 있어 호스트 PC에서 직접 사용할 수 없다.
호스트 접근을 위해 `scripts/kubeconfig.sh` 스크립트를 통해 접근을 일원화한다.

### 사용법 1: 프로젝트 로컬 `.kube/config` 생성 (단일 셸/프로젝트 전용)

```bash
bash scripts/kubeconfig.sh
```
- Master-1에서 kubeconfig를 가져와 server 주소를 `192.168.77.10`으로 수정하고, context/cluster/user 명칭을 `beluga`로 치환하여 `.kube/config`에 저장한다.
- 사용 방법:
  ```bash
  export KUBECONFIG=.kube/config
  kubectl get nodes
  kubectl get pods -A
  ```

### 사용법 2: `~/.kube/config` 전역 병합 (전역 kubectl 전용)

```bash
bash scripts/kubeconfig.sh --merge
```
- 호스트의 `~/.kube/config`에 `beluga` 컨텍스트로 안전하게 병합한다. (기존 `~/.kube/config`는 `~/.kube/config.bak.<timestamp>`로 자동 백업됨)
- 사용 방법:
  ```bash
  kubectl config use-context beluga
  kubectl get nodes
  kubectl get pods -A
  ```

---

## 4. 서비스 URL 및 상태

**이슈 #2 (2026-08-26)**: 게이트웨이(APISIX)가 HTTPS를 서빙하며 포트 80은 443으로의 리다이렉트만
한다 — `http://` URL은 자동으로 `https://`로 전환된다(`ApisixGlobalRule`의 `redirect` 플러그인,
`http_to_https: true`). 인증서는 클러스터 내부 CA(`beluga-internal-ca-issuer`, Task 15부터
Trino 코디네이터가 이미 사용 중인 것과 동일한 자체서명 CA)가 발급한다 — **공인 CA가 아니므로
브라우저는 "신뢰할 수 없는 인증서" 경고를 낸다. 이는 버그가 아니라 내부 클러스터 CA의 정상
동작이다.** 로컬에서 경고 없이 접근하려면 CA 인증서를 OS/브라우저 신뢰 저장소에 가져온다:

```bash
kubectl -n cert-manager get secret beluga-internal-ca-secret -o jsonpath='{.data.ca\.crt}' | base64 -d > beluga-ca.crt
# macOS: 키체인 접근 앱에서 beluga-ca.crt를 "시스템" 키체인에 추가 후 "항상 신뢰"로 설정
```

| 서비스 | URL (HTTPS, 내부 CA) | 네임스페이스 | 비고 |
|--------|---------------|--------------|------|
| Airflow 3 UI | `https://airflow.local.beluga.internal` | `orchestration` | App-level OIDC SSO (Keycloak) |
| OpenMetadata | `https://metadata.local.beluga.internal` | `governance` | App-level OIDC SSO (Keycloak) |
| Flink Dashboard | `https://flink.local.beluga.internal` | `streaming` | **Gateway OIDC SSO** (APISIX + Keycloak, D-SSO-2) |
| SeaweedFS S3 | `https://s3.local.beluga.internal` | `storage` | HMAC-SHA256 S3 서명 인증 |
| SeaweedFS Filer | `https://filer.local.beluga.internal` | `storage` | **Gateway OIDC SSO** (APISIX + Keycloak, D-SSO-2) |
| SSO Keycloak | `https://sso.local.beluga.internal` | `iam` | OIDC Issuer / 콘솔 |
| ArgoCD UI | `https://argocd.local.beluga.internal` | `argocd` | App-level OIDC SSO (Keycloak, D-SSO-4) |
| Beluga Manager | `https://manager.local.beluga.internal` | `platform-system` | App-level OIDC (공개 클라이언트 `beluga-manager`, PKCE S256) — 게이트웨이 OIDC 없음, domain-api가 Bearer JWT 검증 (ADR-0009 롤아웃 ②b) |
| Grafana | `https://grafana.local.beluga.internal` | `platform-system` | App-level OIDC SSO (Keycloak `grafana` 클라이언트, 그룹 admins/engineers/analysts → Admin/Editor/Viewer, 로컬 로그인 폼 없음) — 게이트웨이 OIDC 없음 (이슈 #366) |
| Lakekeeper Catalog | `https://catalog.local.beluga.internal` | `lakehouse` | UI(`/ui`): **Gateway OIDC SSO**, API(`/catalog`, `/health`): 바이패스 |
| Superset BI | `https://superset.local.beluga.internal` | `analytics` | App-level OIDC SSO (Keycloak) |
| Trino UI | `https://trino.local.beluga.internal` | `analytics` | OAuth2 로그인 필요 (Task 16) |

플랫폼 게이트웨이(APISIX)·인증 백엔드(OPA/OpenFGA)는 `platform-system`, PostgreSQL(CNPG)은 `database`에 있다.

---

## 5. Keycloak SSO 사용자 로그인 및 권한 매핑

Beluga 플랫폼은 Keycloak OIDC 기반 단일 인증(SSO)을 제공한다. `beluga` Realm에는 3종의 사용자 계정이 자동 생성(Job `keycloak-users`)되며, 각 사용자별 그룹에 따라 플랫폼 서비스 권한이 제어된다.

### SSO 서비스 URL
- **Keycloak SSO 콘솔**: `https://sso.local.beluga.internal` (Realm: `beluga`, 이슈 #2로 HTTPS 전환)
- **OIDC 로그인 지원 서비스 (App-level)**: Superset, Airflow, OpenMetadata, ArgoCD (D-SSO-4)
- **게이트웨이 OIDC 보호 서비스 (Gateway-level, D-SSO-2)**: Flink Dashboard, SeaweedFS Filer, Lakekeeper Web UI (APISIX `openid-connect` 플러그인에 의해 Keycloak 로그인 폼으로 자동 리다이렉트)
- **Trino는 OAuth2 인증이 켜져 있다**(Task 16, D-E 2/2): `X-Trino-User` 자칭은 401로 거부되고,
  실제 Keycloak 토큰이 필요하다. 인가(그룹 기반 권한)는 LDAP group provider(Task 13) +
  OPA allow-by-role 정책(Task 14)으로 집행된다.

### 사용자 계정 및 그룹 / 역할 매핑

| 계정 (Username) | 이메일 | Keycloak 그룹 | 주요 앱 롤 매핑 (역할) |
|---------------|-------|--------------|----------------------|
| `beluga-admin` | `beluga-admin@beluga.local` | `admins` | **Superset Admin** / 플랫폼 전역 관리자 권한. Trino에서 `admins`는 다른 사용자의 쿼리를 보고 종료할 수 있음 |
| `admin` | `admin@beluga.local` | `admins` | Keycloak SSO 로그인 별칭: `beluga-admin`과 같은 비밀번호·`admins` 그룹이라, 그룹으로 권한을 주는 SSO 웹 UI(Manager, Superset, Grafana, Trino UI, ArgoCD)에서는 같은 권한이다(narwhal과 같은 로그인 이름, D-ADMIN-1). Airflow는 그룹 매핑 없이 모든 SSO 사용자를 `Viewer`로 등록한다. PostgreSQL LDAP 로그인(pg_hba)과 DB 역할은 `beluga-admin`에만 있어 `admin`으로는 DB에 접속할 수 없다. Kafka는 모드에 따라 다르다: 기본값은 인증 없는 `plain` 리스너뿐이고, `oauthListener`를 켜면 `admin` 토큰은 `User:admin`으로 인증되지만 simple ACL KafkaUser는 `beluga-admin`에만 있어 거부되며, `oauthListener`와 `opaAuthorizer`(사용자 지정 Kafka 이미지 필요)를 함께 켜면 OPA 정책(`kafka.rego`)이 `User:admin`을 관리자로 본다(정책 파일 기준이며 OPA URL 연결을 포함한 종단 동작은 미검증). OpenMetadata(48·64GB 프로파일에서 활성, 차트 기본값은 비활성)는 그룹이 아니라 이름 목록(`AUTHORIZER_ADMIN_PRINCIPALS`)으로 관리자를 정하며, `admin`이 그 목록에 포함되어 첫 로그인 때 승격된다(D-ADMIN-3). Superset 로컬 관리자는 `superset-admin`으로 분리(D-ADMIN-2) |
| `beluga-engineer` | `beluga-engineer@beluga.local` | `engineers` | **Superset Alpha + sql_lab** (데이터셋/파이프라인 생성 및 편집 권한, 공용 Trino 연결을 통한 SQL Lab(데이터베이스 접근은 Alpha), D-SSQL-1) |
| `beluga-analyst` | `beluga-analyst@beluga.local` | `analysts` | **Superset Gamma + sql_lab + beluga_trino_sql** (대시보드/차트 조회 및 공용 Trino 연결을 통한 "Beluga Trino" 데이터베이스 SQL Lab 쿼리. 그 연결의 Trino 정책은 분석가 정책, D-SSQL-1/2) |

> **비밀번호 조회**:
> `bash scripts/credentials.sh --show user-password-admin` (`-engineer`, `-analyst`)으로 사용자의 동적 생성 비밀번호를 확인한다.

### Airflow 로그인

Airflow는 별도의 로컬 비밀번호를 쓰지 않는다(FabAuthManager + Keycloak OAuth). `https://airflow.local.beluga.internal`을 열고
로그인 화면에서 `keycloak` 버튼을 선택한 뒤 위 SSO 계정으로 로그인한다. 그룹 매핑이 없어 모든 SSO 사용자는 `Viewer`로 등록된다.

---

## 6. 서비스 자격증명 조회 방법

D15 사양에 따라 플랫폼 서비스 자격증명은 `platform-system` 네임스페이스의 `beluga-credentials` Secret 또는 서비스별 Secret에 저장되어 관리된다.

### 권장: 한 번에 조회

```bash
bash scripts/credentials.sh               # 이름·계정·namespace/Secret/key·Secret 존재 여부 (비밀값 없음)
bash scripts/credentials.sh --show <name> # 하나만 보기 (이름 목록: --help)
bash scripts/credentials.sh --show-all    # 서비스별 URL·계정·비밀번호 전체 요약
bash scripts/credentials.sh --raw         # 전체를 key=value 형태로 (스크립트/파이프용)
```

기본 실행은 비밀값을 읽지도 출력하지도 않는다. `--show`·`--show-all`·`--raw`는 stderr에 짧은 알림을 내며, 이는 감사 기록이
아니다(Secret 조회 기록은 Kubernetes API 감사 로그가 켜져 있을 때 거기에 남는다).

Secret이나 키를 읽지 못하면 스크립트는 1로 끝나고 stderr에 이름을 적으며, `--raw`는 그 줄을 뺀다. ArgoCD 초기 Secret만
삭제된 경우 목록 출력(기본, `--show-all`, `--raw`)은 실패가 아니지만(값은 비워 둔다), `--show argocd-admin-password`는
1로 끝난다.

### 개별 조회 (스크립트 없이)

```bash
# 임의의 키 하나만 (pg-password, keycloak-admin-password, superset-admin-password,
#                  superset-secret-key, apisix-admin-key, client-secret-<앱>)
kubectl -n platform-system get secret beluga-credentials -o jsonpath='{.data.<key>}' | base64 -d; echo

# ArgoCD admin 초기 비밀번호 (별도 Secret)
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
```

### SeaweedFS 데이터 플레인 자격증명/버킷 정책

- SeaweedFS S3 게이트웨이는 `storage/seaweedfs-s3-credentials` Secret에서 3개 identity를 렌더링한다: `trino-service`, `flink-service`, `lakekeeper-service`.
- 각 소비자는 자기 네임스페이스의 전용 Secret만 읽는다: `analytics/trino-s3-credential`, `streaming/flink-s3-credential`, `lakehouse/lakekeeper-s3-credential`.
- Airflow 원격 태스크 로그(D-AIRFLOW-RLOG-1)는 별도 버킷 `airflow-logs`와 identity `airflow-log-service`(그 버킷에만 `Read`/`Write`/`List`)를 `orchestration/airflow-s3-log-credential`로 쓴다. 위 레이크하우스 identity는 이 버킷에 접근할 수 없다. [런북](runbooks/airflow-remote-logging-ko.md) 참고.
- 현재 버킷은 `beluga-lake` 하나이며, 허용 액션은 모두 `Action:beluga-lake` 형태로만 선언된다. 전역 `Read`/`Write`/`List` 권한은 두지 않는다.
- 데이터 경로 규약:
  `raw/`는 CDC·수집 랜딩 영역, `curated/`는 분석/모델링용 관리 테이블, `tmp/`는 재작성·체크포인트·임시 산출물용이다.
- 이 리포의 SeaweedFS 구성은 버킷 단위 액션 스코프만 사용한다. `raw/`/`curated/`/`tmp/` prefix 자체를 ACL로 강제하지는 않으며, prefix-level enforcement는 후속 과제다.

### SeaweedFS 자격증명 회전/폐기

1. `platform-system/beluga-credentials`에서 대상 identity의 `seaweedfs-<identity>-access-key`와 `seaweedfs-<identity>-secret-key` 두 data 키를 제거한다. 다음 bootstrap 실행의 `ensure_cred`가 각각 새 `openssl rand -hex 16` 값으로 재생성한다. (파생 Secret만 삭제해서는 회전되지 않는다.)
2. `bash scripts/gitops/01-argocd-bootstrap.sh`를 실행해 `storage/seaweedfs-s3-credentials`와 해당 소비자 Secret을 새 값으로 다시 만든다.
3. 같은 identity를 반영하도록 `seaweedfs` StatefulSet과 소비자 워크로드를 재시작한다:
   `storage/seaweedfs`, `analytics/trino-coordinator`(+ `trino-worker` 사용 시 함께), `streaming`의 Flink 세션 클러스터/SQL 제출 Job, `lakehouse/lakekeeper-bootstrap`.
4. 폐기만 필요하면 `seaweedfs-s3-identities-template`에서 해당 identity의 `credentials` 배열을 비우고 `seaweedfs`만 재시작한다. 액션 정의는 남겨 두되 유효 키만 제거하는 방식이다.

---

## 7. 트러블슈팅 가이드

도메인 접근이 불가능하거나 HTTP 에러 발생 시 아래 단계별 명령어로 원인을 점검한다.

### 7.1 도메인 접근 문제 확인 순서

1. **Step 1: 호스트 DNS Resolver 확인**
   ```bash
   # DNS 질의 테스트
   dig @192.168.77.10 sso.local.beluga.internal
   # 호스트 resolver 설정 확인 (macOS)
   scutil --dns | grep -A 5 "local.beluga.internal"
   ```

2. **Step 2: Master-1 dnsmasq 서비스 상태 확인**
   ```bash
   vagrant ssh master-1 -c "sudo systemctl status dnsmasq"
   ```

3. **Step 3: CoreDNS 파드 상태 확인**
   ```bash
   kubectl get pods -n kube-system -l k8s-app=kube-dns
   kubectl logs -n kube-system -l k8s-app=kube-dns --tail=50
   ```

4. **Step 4: APISIX 라우트 수 및 상태 확인**
   ```bash
   # APISIX에 등록된 route 수 조회
   kubectl exec -n platform-system deployment/apisix -- sh -c 'curl -s -H "X-API-KEY: ${APISIX_ADMIN_KEY}" -H "Accept: application/json" http://127.0.0.1:9180/apisix/admin/configs' | python3 -c 'import json,sys; print(len(json.load(sys.stdin).get("routes") or []))'
   ```

### 7.2 주요 증상별 원인 및 조치

| 증상 | 주요 원인 | 점검 및 조치 방안 |
|------|-----------|-------------------|
| **000 (Connection Refused / Name Not Resolved)** | 호스트 DNS 해석 실패 | `/etc/resolver/local.beluga.internal` 파일 존재 여부 및 `nameserver 192.168.77.10` 등록 상태 점검. `systemctl status dnsmasq`로 master-1 DNS 상태 확인 |
| **HTTP 404 Not Found (전 도메인)** | APISIX 라우트 0개 등록 | ApisixRoute CRD 미적용, `ingressClassName: apisix` 누락(2.x 컨트롤러는 조용히 건너뜀), 또는 Ingress Controller→APISIX 설정 푸시 실패(APISIX 재기동 직후 최대 1분은 정상). `kubectl get apisixroute -A`, `kubectl logs -n platform-system deployment/apisix-ingress-controller -c ingress-controller` 및 `-c adc-server`, `tests/12-gateway-route-consistency.sh` 점검 |
| **HTTP 502 Bad Gateway** | 업스트림 파드 비정상 | APISIX 라우팅 대상 백엔드 Pod가 다운되었거나 unhealthy 상태. `kubectl get pods -A -l app=<서비스명>`으로 target pod의 네임스페이스와 CrashLoopBackOff 또는 status 확인 (서비스별 네임스페이스는 §4 참조) |

## dbt 서비스 신원 (D-DBT-2/9)

Keycloak confidential 클라이언트 `dbt`는 client credentials만 허용한다. access JWT는
`preferred_username=svc-dbt`, audience `trino`를 가지며 공용 profile 스코프가 전용
주체 매퍼를 덮지 않도록 스코프를 비운다. `openldap-init`은 비밀번호 없는 LDAP 엔트리
`uid=svc-dbt,ou=users,dc=beluga,dc=internal`과 유일한 초기 그룹 멤버십 `transformers`를
생성한다. LDAP 그룹은 명시적으로 시딩하며 `policies/groups.yaml`에서 컴파일되지 않는다.
동일 정책 그룹과 권한 선언은 POLICY 레인 소유다. 사람·관리자·분석가 그룹은 추가하지 않는다.

부트스트랩은 `beluga-credentials/client-secret-dbt`를 생성하고 기존 클러스터에 키가
없으면 보충한다. `iam`, `analytics`에만
`keycloak-dbt-client-secret/dbt`로 복사한다. `keycloak-clients`는 매 동기화마다 클라이언트,
시크릿, 플로우 설정, 매퍼를 생성·교정한다. 기존 클러스터에서는 승인된 부트스트랩의
시크릿 생성·복사 단계를 먼저 재실행해야 한다. 차트만 동기화하면 새 Secret 키가 없다.

DAG는 `http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token`에
`grant_type=client_credentials`, `client_id=dbt`, `scope=openid`, Secret 값을 POST한다.
Keycloak의 고정 `--hostname=https://sso.<baseDomain>`으로 내부 주소를 사용해도 issuer는
`https://sso.<baseDomain>/realms/beluga`로 유지된다
([hostname 계약](https://www.keycloak.org/server/hostname)). Trino·Flink도 Lakekeeper용
토큰에 이 내부 URL을 사용하며 Manager는 공개 issuer로 discovery/JWT 검증을 한다.
토큰 발급에 공개 호스트 DNS 우회는 필요 없다. Trino discovery/JWKS에는 여전히
공개 SSO 경로와 CA 신뢰가 필요하다.

D-DBT-11: Trino는 기본 UserInfo 기반 OAuth2 검증을 유지하며 UserInfo의
`preferred_username=svc-dbt`를 주체로 읽는다. 전용 매퍼는 access token과 UserInfo
양쪽에 이 클레임을 넣는다. 파드는 `scope=openid`를 명시적으로 요청한다. 없으면
Keycloak이 UserInfo 요청을 HTTP 403으로 거부한다. `openid`는 암묵적 OIDC 스코프라
`defaultClientScopes: []`와 `optionalClientScopes: []`를 유지하며 공용 profile 스코프나
추가 스코프 연결은 필요 없다. DAG는 사용자 `svc-dbt`, Trino HTTPS 8443의 내부 CA를
사용하고 시크릿·토큰을 로그에 남기지 않는다. 토큰 수명은 300초이므로 현재 단일 토큰
실행은 그 안에 끝나야 한다. 긴 실행에는 검토된 토큰 갱신이 필요하다.
오프라인 렌더는 라이브 수락 증거가 아니다. 롤아웃 시 실제 `iss`/`aud`/UserInfo 주체,
LDAP 그룹, Trino 쿼리와 브라우저 SSO를 검증한다.

[Keycloak 26.8.2 스코프 처리](https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/services/util/DefaultClientSessionContext.java#L195-L227)(효과는 26.7.1과 같고, 26.8은 refresh에서도 유지)는 연결된 클라이언트 스코프와 별개로 명시적 `openid` 요청을 유지한다.

## Iceberg 유지보수 서비스 신원 (D-MAINT-1–7)

[ADR-0008](adr/0008-iceberg-maintenance-service-identity-ko.md)은 confidential 클라이언트
`maintenance`, 주체 `svc-maintenance`, 비밀번호 없는 LDAP 그룹 `maintainers`를 정한다.
서비스 계정만 사용하며 로그인 흐름·리다이렉트·full scope·공용 스코프는 없다.
주체 매퍼는 access token과 UserInfo에 모두 적용하고 audience는 `trino`다.
부분집합 비교 교정은 dbt 계약도 보존한다. 그룹 원천은 LDAP이며 역할 상속이나 사람
멤버십은 추가하지 않는다.

부트스트랩은 `ensure_cred`로 `beluga-credentials/client-secret-maintenance`를 보충하고
`iam`, `analytics`에만 `keycloak-maintenance-client-secret/maintenance`를 복제한다.
공용 `keycloak-client-secrets`에는 넣지 않는다. 기존 클러스터도 새 Job/DAG 동기화 전에
이 Secret을 채워야 한다. 파드는 Secret을 환경에서 pop하고
`http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token`에
`scope=openid`와 client credentials를 POST한다. JWT/`svc-maintenance`와 읽기 전용
내부 CA로 Trino HTTPS 8443을 검증한다. 토큰·Secret과 실패한 파드 스펙은 출력하지 않는다.
Trino UserInfo 검증은 유지한다.

매시간 DAG는 활성 상태로 생성되며(D-MAINT-7) 동시 실행은 하나다. 정확히
`iceberg.lake.orders`, `iceberg.lake.customers`, `iceberg.lake.events_enriched`,
`iceberg.silver_shop.orders`, `iceberg.gold_shop.daily_revenue`, `iceberg.gold_shop.dbt_run_audit`에 optimize 후
expire_snapshots(7d)를 실행한다. TABLE_NOT_FOUND만 해당 테이블을 건너뛰고 다른 오류는
실패한다. `maintainers`는 테이블 프로시저와 쿼리·카탈로그 진입 권한 및 optimize의
정확한 테이블 0컬럼 스캔 권한을 가진다(D-MAINT-6). PII `lake.customers`를 포함해
행 수는 알 수 있지만 컬럼 값 SELECT·DML·DDL은 거부한다. 이 클라이언트에는 system 메타데이터 권한이 필요하지 않다.
승인된 롤아웃과 DAG ConfigMap 변경 후 Airflow 재시작을 마치고 `iceberg_table_maintenance`를
수동 실행하거나(D-MAINT-7 이전에 등록된 곳은 먼저 일시정지 해제) 예약 실행을 사용한다.
`MAINT_RUN_ID=<run-id> bash tests/28-iceberg-maintenance.sh`가 성공과 게이트웨이의
`iceberg.lake.orders` 컬럼 값 SELECT PERMISSION_DENIED를 관찰한다. 직접 TLS·토큰·LDAP와
프로시저 효과와 0컬럼 규칙 반영은 라이브 확인이 필요하다. 0컬럼 스캔 요구는 colima
`live-387-2`에서 캡처됐으며 다른 연산은 새 라이브 OPA 결정 로그 확인 전 부여하지 않는다. 실행은 토큰 기본 수명 300초 이내에
끝나야 하며 긴 실행에는 검토된 갱신이 필요하다. DAG가 이제 스스로 실행되므로 첫 동기화 전에
유지보수 Secret을 채운다. Secret이 없으면 생길 때까지 매시간 실행이 실패한다(롤아웃 검증을 먼저
해야 한다면 DAG를 일시정지한다).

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

`manager-quality-reader` / `svc-manager-quality-reader`는 Manager 카탈로그의 검사 결과를 위해 Trino에서
`gold_shop.dbt_run_audit`만 읽는다. 토글은 `managerQualityReader.enabled`(beluga-platform), Secret은 bootstrap이 만드는
`keycloak-manager-quality-reader-secret`이다. 자세한 내용과 라이브 확인:
[특권 접근 인벤토리](privileged-access-inventory-ko.md#manager-품질-읽기-신원-adr-0015).

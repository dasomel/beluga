# 인증서 수명주기, 갱신 및 만료 통제 (제안)

[English](certificate-lifecycle.md) | 한국어

이슈 [#47](https://github.com/dasomel/beluga/issues/47) ("Establish certificate lifecycle, renewal, and expiry controls") 관련.

> **상태: 제안. 문서만 변경.** 이 문서는 매니페스트, 스크립트, `VERSIONS.md` 항목, 정책을 변경하지 않습니다. 저장소에 대한 모든 서술은
> 커밋 `9f74c2b`에서 읽은 `file:line`을 가집니다. 라이브 클러스터에 대한 서술은 2026-10-07에 실행한 읽기 전용 `kubectl` 명령
> ([2.3절](#23-라이브-상태-2026-10-07-실측))에서 나왔거나 **라이브 미검증**으로 표시했습니다. 외부 사실은 [출처](#출처)(접근일 2026-10-07)를 인용하며,
> 공식 권고를 찾지 못한 경우 그렇게 적었습니다. **제안**으로 표시한 수치는 저장소/업스트림 근거가 없으므로 소유자 결정이 필요합니다.

관련 문서: [`docs/development.md`](development.md) (인증서 인벤토리 게이트), [`docs/privileged-access-inventory.md`](privileged-access-inventory.md),
[`docs/security-control-evidence-map.md`](security-control-evidence-map.md) (C03 행), [`docs/environment-profiles.md`](environment-profiles.md) (보안 프로파일 preflight 설계).

## 1. 목적과 이슈 매핑

이슈 #47은 발급, 갱신, 신뢰 배포, 만료 모니터링, 통제된 교체를 포괄하는 인증서 수명주기를 요구합니다. 이슈 배경은 `VERSIONS.md`가 cert-manager를
미설치로 기록한다고 적지만 **이는 오래된 내용**입니다. `VERSIONS.md:18`은 cert-manager 1.21.3(#757 이전 1.21.1)을 기재하고, `scripts/gitops/01-argocd-bootstrap.sh:295-300`이 설치하며,
라이브 클러스터에서 cert-manager 파드 3개가 실행 중이었습니다(2.3). 따라서 남은 간극은 "cert-manager 부재"가 아니라 운영 영역(라이브 증거, 알림, CA 회전, cert-manager 외 인증서)입니다.

## 2. 현재 상태 (검증됨)

### 2.1 저장소가 정의하는 것

| 영역 | 사실 | 출처 |
|---|---|---|
| 설치 | SHA-256 검증된 릴리스 매니페스트로 cert-manager v1.21.3 적용 | [`01-argocd-bootstrap.sh:295-300`](../scripts/gitops/01-argocd-bootstrap.sh#L295-L300), [`VERSIONS.md:18`](../VERSIONS.md#L18) |
| 발급자 모델 | 자체서명 부트스트랩 `ClusterIssuer` -> CA `Certificate` `beluga-internal-ca`(isCA, RSA 2048, duration 8760h, renewBefore 2920h, `rotationPolicy: Never`, 3.2 참조) -> CA `ClusterIssuer` `beluga-internal-ca-issuer`. 파일은 외부 ACME 발급자가 불필요하다고 명시 | [`cert-manager-issuer.yaml:1-4`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L1-L4), [`:11-18`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L11-L18), [`:21-38`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L21-L38), [`:44-51`](../gitops/charts/beluga-platform/templates/cert-manager-issuer.yaml#L44-L51) |
| 리프 인증서 | 게이트웨이 와일드카드, Trino 코디네이터(PKCS12 키스토어 포함), OpenLDAP, Kafka OAuth 신뢰 인증서: 모두 `duration: 2160h`, `renewBefore: 720h`, 발급자 `beluga-internal-ca-issuer` | [`apisix-gateway.yaml:247-265`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L247-L265), [`06-trino.yaml:124-150`](../gitops/charts/beluga-data/templates/06-trino.yaml#L124-L150), [`openldap.yaml:34-52`](../gitops/charts/beluga-platform/templates/openldap.yaml#L34-L52), [`03-strimzi-kafka.yaml:380-394`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L380-L394) |
| Kafka OAuth 신뢰 인증서 | `strimzi.oauthListener`가 true일 때만 렌더링 | [`03-strimzi-kafka.yaml:373`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L373) (닫는 `end`는 `:395`) |
| Kafka 리스너 TLS | 내부 `plain` 리스너는 `strimzi.listenerTls`를 설정하지 않으면 `tls: false` | [`03-strimzi-kafka.yaml:64-67`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L64-L67) |
| CA 신뢰 배포 | Sync 훅 Job이 `ca.crt`를 `iam`, `analytics`, `orchestration`, `lakehouse`의 ConfigMap `beluga-internal-ca`로 복사하며, `ca.crt`를 현재 CA 하나로 덮어씀 | [`internal-ca-distribution.yaml:25`](../gitops/charts/beluga-platform/templates/internal-ca-distribution.yaml#L25), [`:91-100`](../gitops/charts/beluga-platform/templates/internal-ca-distribution.yaml#L91-L100) |
| 정적 인벤토리 게이트 | `check-certificate-inventory.py`가 `make validate`에서 실행([`Makefile:84`](../Makefile#L84)): 모든 TLS 참조는 명시적 `duration`/`renewBefore`를 가진 cert-manager Certificate가 필요하고, `renewBefore < duration`이며, 인라인 TLS Secret 데이터는 금지. 모든 인증서에 소유자와 목적이 있어야 하고, 차트 밖 인증서(C4-C7)는 [`certificate-inventory.yaml`](../policies/certificate-inventory.yaml)에 수기로 선언. 완전성은 렌더된 Certificate, 렌더된 CNPG `Cluster`·`Kafka` 리소스, 고정 id 목록([`certificate_declarations.py`](../scripts/ci/certificate_declarations.py))에 대해서만 강제하며, 그 밖의 오퍼레이터 인증서는 감지하지 못함. 라이브 만료, 갱신/리로드, CA 재배포, 알림, 잘못된 인증서 동작은 검증하지 **않는다**고 명시 | [`development.md:149-206`](development.md#L149-L206) |
| Fail-closed 신뢰 테스트 | 라이브 테스트가 내부 CA 없는 HTTPS를 거부(`-k` 미사용)하고 `--cacert`로 체인을 검증 | [`tests/10-tls-identity-boundary.sh:1-12`](../tests/10-tls-identity-boundary.sh#L1-L12) |
| 만료 점검 | `scripts/`, `tests/`, `Makefile`, `.github/`에서 `notAfter`, `checkend`, `enddate`, `renewalTime` 검색: 일치 없음. **해당 경로에는 만료 preflight나 릴리스 점검이 없다** | 이 커밋 기준 검색 |
| 알림 | `prometheusGrafana.enabled: true`는 NodePort Service `grafana-external`만 렌더링. `gitops/`, `scripts/`에서 `prometheusGrafana`, `kube-prometheus`, `prometheus-community` 검색: Prometheus/Grafana 워크로드를 배포하는 매니페스트 없음 | [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22), [`platform-services.yaml:8-23`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L23) |

### 2.2 cert-manager로 발급하지 않는 인증서

| 인증서 | 발급자 / 컨트롤러 | 저장소 근거 |
|---|---|---|
| PostgreSQL 서버/복제 인증서 | CloudNativePG 오퍼레이터 CA(매니페스트에 `spec.certificates` 없음) | [`02-cnpg.yaml`](../gitops/charts/beluga-data/templates/02-cnpg.yaml): `tls`, `ssl`, `cert`를 대소문자 구분 검색: 일치 없음; 오퍼레이터 기본값 적용 |
| Kafka 클러스터/클라이언트 CA 및 브로커 인증서 | Strimzi 생성(Kafka spec에 `clusterCa`/`clientsCa` 없음; 라이브 spec도 비어 있음) | [`03-strimzi-kafka.yaml`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml): `clusterCa`, `clientsCa`, `generateCertificateAuthority`, `validityDays`, `renewalDays` 검색: 없음 |
| Kubernetes API 서빙/클라이언트 인증서 | k3s | [`02-k8s-init.sh:32`](../scripts/cluster/02-k8s-init.sh#L32)로 설치, 인증서 플래그 없음 |
| Hubble, CNPG 웹훅 | Cilium CA / CNPG 웹훅 CA | 라이브에서만 관찰 |

### 2.3 라이브 상태 (2026-10-07 실측)

명령: `kubectl get certificate -A -o custom-columns=...`, `kubectl get clusterissuer,issuer -A`, `kubectl get pods -n cert-manager`,
`kubectl get secret -A --field-selector type=kubernetes.io/tls`, 선택한 Secret의 **공개** `tls.crt`/`ca.crt`에 `openssl x509 -noout -subject -issuer -dates`
(개인 키는 읽지 않음). 서버 시계 `date -u`: 2026-10-07T14:06Z; 클러스터 생성 후 3일 6시간.

| 인증서 (라이브) | 발급자 | duration / renewBefore | notAfter | renewalTime |
|---|---|---|---|---|
| `cert-manager/beluga-internal-ca` (CA) | `selfsigned-bootstrap` | 8760h / 2920h | 2027-10-04 | 2027-06-04 |
| `analytics/trino-coordinator-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |
| `iam/openldap-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |
| `platform-system/apisix-gateway-tls` | `beluga-internal-ca-issuer` | 2160h / 720h | 2027-01-02 | 2026-12-03 |

| cert-manager 외 (관찰) | notAfter | 관찰된 유효기간 |
|---|---|---|
| `database/postgres-main-server`, `-replication`, CNPG CA (Cluster `status.certificates.expirations`) | 2027-01-02 | 90일 |
| `cnpg-system/cnpg-webhook-cert` | 2027-01-02 | 90일 |
| Strimzi 클러스터 CA 및 클라이언트 CA (`CN=cluster-ca v0`, `clients-ca v0`) | 2027-10-04 | 365일 |
| `kube-system/k3s-serving` | 2027-10-04 | 365일 |
| `kube-system/hubble-server-certs` (Cilium CA) | 2027-10-04 | 365일 |

기타 라이브 사실: ClusterIssuer `selfsigned-bootstrap`, `beluga-internal-ca-issuer` Ready("Signing CA verified"); ConfigMap `beluga-internal-ca`가 위 네 네임스페이스에 존재;
`cert-manager` 파드는 Running이나 재시작 있음(controller 35, cainjector 242, webhook 2; 원인은 **조사하지 않음**);
`monitoring.coreos.com` CRD 0개; Prometheus/Grafana 파드 없음, 단 Service `grafana-external`은 존재; `beluga-kafka-oauth-ca` Secret 없음(`oauthListener` off와 일치).
**이 클러스터에서 갱신이 한 번도 일어나지 않았으므로**(인증서 생성 3일 경과) 갱신, 리로드, CA 재신뢰는 **라이브 미검증**입니다.

### 2.4 사용한 업스트림 사실

아래의 모든 외부 사실에는 출처 ID가 있으며 URL과 접근일(2026-10-07)은 출처 표에 있습니다. 공식 페이지에서 읽지 못한 사실은 미검증으로 표시했습니다.

- cert-manager: 기본 `spec.duration` 90일; 기본 갱신 시점은 유효기간의 2/3 경과 시(즉 1/3 잔여); 최소 duration 1시간, 유효 `renewBefore` 최소 5분;
  v1.18.0부터 기본 `privateKey.rotationPolicy`는 `Always`; 수동 갱신은 `cmctl renew` [S1].
- k3s: 클라이언트/서버 인증서 유효기간 365일, k3s 시작 시 만료되었거나 만료 120일 이내이면 갱신(2025년 5월 이전 릴리스는 90일); CA는 10년 유효, 자동 갱신 없음;
  `k3s certificate rotate`, `rotate-ca`, `check` 제공 [S2].
- CloudNativePG: 오퍼레이터 생성 인증서 유효기간 90일, 만료 7일 전 무중단 갱신; 사용자가 제공한 서버/클라이언트 인증서는 사용자가 재발급해야 함 [S3].
- cert-manager 인증서 만료 메트릭 이름: 읽은 메트릭 페이지에는 Venafi 메트릭만 있고 서드파티 mixin을 가리킴; **공식 인증서 만료 알림 권고는 찾지 못함** [S4].
- Strimzi CA `validityDays`/`renewalDays` 기본값: **미검증**(읽은 구간에 스키마가 없었음); 라이브 CA 유효기간은 365일(2.3).

## 3. 수락 기준 대비 간극

| 수락 기준 | 상태 | 이유 |
|---|---|---|
| 모든 프로덕션 TLS 엔드포인트의 인벤토리 | **부분 충족 (2026-12-28)** | 소유자와 목적이 필수이고, C4-C7은 수기로 선언하며, 다음 릴리스부터 인벤토리가 릴리스 증거 번들에 들어감(D6). 소유자는 제안된 역할임. 완전성은 증명할 수 없음: 렌더된 Certificate, 렌더된 CNPG `Cluster`·`Kafka` 리소스, 고정 목록(Cilium CA와 Hubble, k3s, CNPG 오퍼레이터 CA와 webhook, cert-manager·MetalLB webhook, Barman Cloud 플러그인)에 대해서만 강제하며, 그 밖의 오퍼레이터 인증서는 감지하지 못하고 Kakao 오버레이는 렌더 프로파일에 없음. 수기로 선언한 값은 클러스터와 비교하지 않으며, "프로덕션 프로파일"은 아직 정의되지 않음(환경 프로파일 문서 참조) |
| 갱신이 자동 또는 반복 가능하며 만료 전 테스트됨 | **부분** | cert-manager는 설계상 자동 갱신 [S1]; CA 갱신과 배포는 2026-12-27(3.2), 리프 3개의 갱신은 2026-12-28(3.4)에 라이브로 연습함. OpenLDAP은 갱신할 때마다 수동 재시작이 필요 |
| 만료 알림이 실행 가능 | **부분** | vmalert 규칙이 cert-manager 인증서(3.1, D-ALERT-35)와 2026-12-28부터 CNPG·Strimzi 인증서(3.5, D-ALERT-39)를 감시함. 릴리스 사전 점검도 같은 인증서를 검사함(3.3). k3s, Cilium, CNPG 웹훅 인증서(C6, C7)는 감시하지 않음 |
| 매니페스트 수동 편집 없는 회전 | **부분(CA)** | 리프 회전은 매니페스트 편집 불필요. CA 신뢰 배포는 단일 CA로 덮어쓰는 1회성 Sync 훅 Job이라 CA 키 회전에 중첩 구간이 없음(분석이며 테스트하지 않음) |
| 잘못된/만료 인증서가 fail closed | **부분** | 신뢰되지 않는 CA 거부는 라이브 테스트됨(`tests/10`); 만료, 호스트명 불일치, 신뢰하지 않는 CA 거부는 저장소 자체 클라이언트에 대해 오프라인으로 테스트됨(3.3); 서드파티 컴포넌트는 아님 |
| 보안 프로파일 검증이 신뢰 체인 배포를 확인 | **미충족** | 인벤토리 게이트는 발급자/호스트를 정적으로만 비교; ConfigMap 내용이나 체인의 라이브 점검 없음 |

### 3.1 인증서 알림 (D-ALERT-35, 2026-12-08)

[ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md)의 vmalert 스택은 이미 cert-manager 컨트롤러(job `cert-manager`, 포트 9402)를
스크레이프했지만 그 메트릭을 쓰는 규칙이 없었다. `gitops/charts/beluga-platform/files/observability/rules/certificates.yml`이
4.2의 세 신호를 cert-manager가 관리하는 모든 Certificate(이 저장소가 정의하지 않는 barman-cloud 플러그인의 2개 포함)에 대해 추가한다:

| 알림 | 식 | `for` | 심각도 |
|---|---|---|---|
| `CertificateNotReady` | `certmanager_certificate_ready_status{job="cert-manager",condition="True"} != 1` | 15m | warning |
| `CertificateRenewalOverdue` | `time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 3600` | 5m | warning |
| `CertificateExpiringSoon` | `(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 604800` | 5m | critical |

- **메트릭 이름은 가정이 아니라 실측.** Vagrant 클러스터 VictoriaMetrics에 대한 읽기 전용 조회(cert-manager v1.21.1, 2026-12-08):
  `ready_status`는 Certificate별·`condition`(True/False/Unknown)별 시계열, 레이블 `name`, `namespace`, `issuer_name`, `issuer_kind`;
  `renewal_timestamp_seconds`와 `not_after_timestamp_seconds`는 Certificate마다 시계열 1개(6/6). 해당 상태가 없는(한 번도 발급되지 않은)
  Certificate는 값 0으로 내보내므로(업스트림 v1.21.1 `pkg/metrics/certificates_test.go`) 두 타임스탬프 규칙은 `> 0` 샘플만 쓰고, 미발급
  Certificate는 `CertificateNotReady`에 맡긴다. `not_after`는 모든 시계열에서
  이전 이름 `expiration_timestamp_seconds`와 같으며 규칙은 `not_after`를 쓴다. 컨트롤러 타깃만 내보낸다(cainjector·webhook은 아님).
- **유예 1h (D4에 대한 구현 선택).** 클러스터 내 CA·자체서명 발급자는 즉시 서명한다. cert-manager는 실패한 발급을 기본 1h에서 32h까지
  지수적으로 늘어나는 지연으로 재시도하고 일시적 실패는 5분 이내에 재시도하므로 [S5], `renewalTime` 후 1h + 5m은 첫 시도와 첫 재시도가 모두
  실패했다는 뜻이다. 대안: 외부 검증이 필요한 발급자용 더 긴 유예(예: 24h). 현재 그런 발급자는 없다.
- **하한 7d (D4에 대한 구현 선택).** 사용 중인 모든 `renewBefore`(저장소 리프 720h, CA 2920h, barman 플러그인 360h)보다 낮아 정상 갱신
  경로에서는 발생하지 않는다. 갱신이 8일 이상 실패했거나 `renewBefore`·`duration`이 7일 미만인 인증서(현재 없음, 그런 인증서는 항상
  발생)에서만 발생한다. 대안: 인증서별 갱신 창에 상대적인 하한. 지연 알림이 그 창을 덮으므로 불필요.
- **식의 라이브 읽기 전용 확인(2026-12-08):** 세 식 모두 시계열 없음. 타임스탬프를 0으로 바꾼 경우(`* 0`, 미발급 상황)에도 가드한 두 식은 시계열을 반환하지 않는다. 가장 가까운 갱신은 49일 뒤, 가장 가까운 `notAfter`는 79일 뒤.
  라이브 vmalert는 아직 3개 그룹 23개 규칙을 평가한다. 4개 그룹 26개 규칙은 머지와 `beluga-platform` ArgoCD 동기화 뒤에만 나타나며
  `tests/31`로 확인한다(이제 세 입력 시계열과 라이브 Certificate마다 `ready_status` 시계열도 요구).
- **정적 게이트:** `check-alerting-pipeline.py`(알림별 정확한 식·창·심각도, 런북 링크, 음성 fixture 6개)와
  `tests/test_alerting_pipeline_contract.py`. 고정된 v1.155.0 이미지의 `vmalert -dryRun`이 네 파일을 모두 파싱한다.
- **중복 통지:** 하한 미만 인증서는 갱신 지연이기도 하므로, Alertmanager는 같은 `namespace`·`name`에 `CertificateExpiringSoon`이
  발생하는 동안 `CertificateRenewalOverdue`를 억제한다(`observability.alertmanager.config.inhibit_rules`, D-ALERT-27 메모리 억제 옆).
- **미포함:** 컨트롤러가 멈추면 시계열이 사라진다(`up{job="cert-manager"}`의 `ScrapeTargetDown`과 테스트 31이 담당). cert-manager 밖
  인증서(C4와 C5는 3.5 참조, C6과 C7은 감시 안 함), 소비자의 Secret 재로딩.

대응: `kubectl describe certificate <name> -n <namespace>`와 최신 CertificateRequest에서 실패 조건을 확인하고, 발급자
(`kubectl get clusterissuer beluga-internal-ca-issuer`)를 점검한다. 원인을 고친 뒤 `cmctl renew <name> -n <namespace>`로 재발급을 강제하고
소비자가 새 인증서를 제공하는지 확인한다(4.3).

### 3.2 CA 인증서 갱신 시 키 유지 (#47, 2026-12-23)

`beluga-internal-ca`는 `privateKey.rotationPolicy: Never`를 설정하며, `check-certificate-inventory.py`는 이 값이 없는 렌더된
`isCA` Certificate를 거부합니다.

- **이유.** cert-manager 1.18부터 기본값이 `Always`라서[S1] 갱신하면 새 CA 키가 생깁니다. 배포 Job은 CA 하나만 복사하고 ArgoCD 동기화
  때만 실행되므로, 이전 CA를 가진 클라이언트는 새 키로 서명된 리프를 거부하고 그 반대도 마찬가지입니다.
- **`Never`의 동작**(v1.21.3 소스 확인): 갱신은 `beluga-internal-ca-secret`의 키를 재사용합니다. Secret이나 키가 없거나 디코딩할 수
  없을 때만 새로 만듭니다. 필드를 추가하는 것만으로는 재발급되지 않습니다(어떤 트리거 정책도 이 값을 읽지 않음).
- **호환성**(로컬 OpenSSL 3.5와 LibreSSL 3.3 확인, 클러스터 아님): subject와 키가 같으면 이전/갱신 CA가 발급한 리프는 두 CA 인증서
  어느 쪽으로도 검증됩니다. 새 키면 양방향 모두 실패합니다. Go는 subject key identifier를 공개키에서 유도하므로 Go의 유도 방식이 같은
  한 값이 유지됩니다(Go 1.25에서 방식이 바뀌었고, cert-manager 1.21.1과 1.21.3은 모두 Go 1.26 빌드).
- **비용.** 키를 재사용하므로 갱신은 키 교체가 아닙니다. 알고리즘/크기 변경(`Never`에서는 cert-manager가 스스로 적용하지 않음)을 포함한
  의도적인 교체는 신뢰 번들을 쓰는 별도의 계획된 절차입니다(4.3).
- **리프 인증서는 변경 없음**(기본값 `Always`): 소비자는 리프 키가 아니라 CA를 신뢰합니다.

**이전 CA 인증서 만료 전에 여전히 필요한 일.** 갱신은 클라이언트가 이미 가진 사본의 기간을 늘리지 않습니다. cert-manager는 이전
`notAfter`의 2920h(약 122일) 전에 갱신합니다. 그 기간 안에 **다음 순서로** 진행합니다.

1. **ConfigMap.** ArgoCD에서 `beluga-platform`을 동기화해 Sync 훅이 ConfigMap `beluga-internal-ca`(`iam`, `analytics`,
   `orchestration`, `lakehouse`, `platform-system`, `governance`)를 다시 쓰게 합니다. 갱신 자체는 동기화를 일으키지 않습니다.
2. **ArgoCD.** `argocd-cm`의 `oidc.config`는 자체 사본(`rootCA`)을 가지며
   [`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)만 씁니다. 설치 때와 같은 프로파일·`BASE_DOMAIN` 설정으로
   `scripts/gitops/01-argocd-bootstrap.sh --argocd-oidc-only`를 실행합니다. `beluga-internal-ca-secret`의 `ca.crt`를 읽고
   `argocd-server`를 재시작합니다.
3. **소비자.** CA를 기동 시 읽는 Deployment를 모두 재시작합니다: `iam/keycloak`, `platform-system/apisix`,
   `platform-system/grafana`, `platform-system/manager-domain-api`, `lakehouse/lakekeeper`,
   `orchestration/airflow-webserver`, `analytics/superset`, `analytics/trino-coordinator`, 그리고 활성화한 경우
   `governance/openmetadata`. 1단계 전에 재시작하면 이전 CA를 다시 읽습니다. Job·DAG 파드는 실행마다 ConfigMap을 읽습니다.
   하나씩 재시작합니다. Grafana와 OpenMetadata(`Recreate`)는 이전 파드를 먼저 내리므로 잠시 중단됩니다. 나머지 롤아웃은 이전
   파드를 내리기 전에 새 파드를 띄우므로 그만큼 여유 메모리가 필요합니다. 32 프로파일에서 한 연습에서는 두 번째 Trino
   코디네이터(요청 2Gi)가 어느 노드에도 들어가지 못해 `Pending`에 머물렀고, 이전 파드가 계속 서비스했습니다. 이때는
   `kubectl -n analytics scale deployment/trino-coordinator --replicas=0`을 실행하고 이전 파드가 사라지면 1로 되돌립니다(ArgoCD
   selfHeal이 먼저 되돌릴 수 있음). 새 코디네이터가 `SERVER STARTED`를 로그에 남기거나 쿼리에 응답할
   때까지 Trino는 중단되고 실행 중이던 쿼리는 실패합니다. 코디네이터에 readiness 프로브가 없어 `kubectl rollout status`는
   Trino가 응답하기 전에 성공합니다.
4. **확인.** `tests/52-ca-trust-freshness.sh`(읽기 전용)를 실행합니다. Secret의 CA를 모든 ConfigMap 사본 및 `argocd-cm`과 비교하고,
   소비자 파드에서 CA를 읽는 컨테이너(truststore를 만드는 init 컨테이너, 없으면 주 컨테이너)가 CA의 `notBefore` 이후에
   시작했는지 확인합니다(같은 초는 오래된 것으로 봅니다). 파드 나이는 쓰지 않습니다. 신규 설치에서는 파드가 CA보다 먼저 생겨
   ConfigMap을 기다릴 수 있습니다. 갱신 후 1단계 전에 시작한 컨테이너가 이전 CA를 읽었는지는 알 수 없습니다.

리프 Secret의 `ca.crt`를 쓰는 소비자(OpenLDAP, Kafka OAuth 신뢰)는 해당 리프가 다음에 발급될 때 새 CA 인증서를 받으며, 재시작이
필요할 수 있습니다. tests/52는 이를 검사하지 않습니다.

이전 인증서가 만료되면, 키가 같아도 그 인증서만 가진 신뢰 저장소는 체인을 거부합니다.

**알림 (2026-12-24, #47).** `CertificateExpiringSoon`과 `CertificateRenewalOverdue`(3.1)는 CA 갱신이 실패할 때만 발생합니다.
갱신 성공 이후는 `rules/certificates.yml`의 규칙 두 개(severity warning, `for` 6h)가 봅니다.

| 알림 | 실행 중인 컨테이너가 아래 시각보다 먼저 시작했으면 발생 |
|---|---|
| `CAConsumerStartedBeforeCA` | `beluga-internal-ca`의 `notBefore`(3단계의 소비자) |
| `LeafConsumerStartedBeforeCertificate` | 자기 리프의 `notBefore`(`iam/openldap`. 리프가 갱신될 **때마다**(2160h/720h) 재시작 전까지 발생) |

목록과 각 소비자가 CA를 읽는 방식은 [`ca_consumers.py`](../scripts/common/ca_consumers.py)에 있습니다. 차트 워크로드가 ConfigMap을
참조하는데 셀렉터가 없으면 `check-alerting-pipeline.py`가 실패하고, `tests/31`은 기본 렌더 소비자의 셀렉터와 두 `not_before` 시계열에
샘플이 있어야 합니다(`openmetadata`는 정적 검사만). 목록에서 뺀 것: APISIX 게이트웨이 리프(`ApisixTls`가 실행 중에 밀어 넣음),
Keycloak(서버 TLS 없음), Trino 코디네이터 keystore(기동 시에만 읽는다는 것을 이 저장소로 증명할 수 없음), ArgoCD(사본은 tests/52가
검사), CNPG·Strimzi 인증서, Kafka OAuth 신뢰.
**알림의 사각지대:** 컨테이너만 재시작하면 시작 시각은 바뀌지만 init 컨테이너가 만든 truststore(Trino, Superset, Airflow,
OpenMetadata)는 다시 만들어지지 않습니다. 1단계 전에 재시작한 파드는 새것으로 보입니다. ConfigMap 내용은 읽지 않습니다. 메트릭 공백이나
vmalert 재시작은 6h 타이머를 초기화합니다. CA를 읽는 컨테이너의 시작 시각과 내용은 tests/52가 봅니다. init 컨테이너가 만든
emptyDir로만 CA를 쓰는 사이드카는 둘 다 탐지하지 못합니다(현재 없음). 알림은 머지와 ArgoCD 동기화 이후에만 로드됩니다.

**라이브 연습 (2026-12-27, Vagrant, cert-manager v1.21.3, 소유자 승인).** CA 인증서를 예정보다 약 8개월 일찍 갱신하고 1-4단계를
따랐습니다. 다만 Trino 롤아웃에는 지금 3단계에 적은 0으로 줄이기가 필요했습니다.

- **실행.** `cmctl`이 설치돼 있지 않아 `cmctl renew`가 설정하는 `Issuing=True` 조건을
  `kubectl patch certificate beluga-internal-ca -n cert-manager --subresource=status --type=json`으로 추가했습니다. 그 전에
  되돌릴 수 있도록 Secret을 같은 네임스페이스의 임시 Secret으로 복사했고, 확인이 끝난 뒤 삭제했습니다.
- **결과.** 몇 초 안에 revision 2가 발급됐습니다. `notAfter`는 2027-12-22에서 2027-12-27로, `renewalTime`은 2027-08-27로
  바뀌었습니다. 공개키는 그대로입니다. 재발급하지 않은 게이트웨이, OpenLDAP, Trino 리프는 이전 CA와 새 CA 인증서 양쪽으로
  검증됩니다.
- **탐지.** 1단계 전 `tests/52`는 예상한 15건으로만 실패했습니다: 낡은 사본 7개(ConfigMap 6개와 `argocd-cm`)와 그 전에 시작한
  소비자 8개.
- **소요 시간.** 동기화부터 마지막 소비자까지 약 8분 30초, 그중 3분은 자리가 없던 Trino 롤아웃입니다(3단계).
- **가용성.** 이전 CA와 새 CA를 번갈아 유일한 신뢰 기준으로 써서 게이트웨이 경유로 Keycloak에 536번 요청했고 모두 200이었습니다.
  다른 엔드포인트는 연속으로 확인하지 않았습니다.
- **이후.** `tests/52`, `10`, `22`, `07`, `31`, `54`와 `certificate_check.py`가 통과했습니다.
- **증명하지 못한 것.** 두 CA 인증서가 같은 리프를 검증하므로 기능 테스트로는 소비자가 어느 쪽을 신뢰하는지 알 수 없습니다. 이는
  `tests/52`가 내용과 시작 시각으로 확인합니다. 리프는 갱신하지 않았고, CA 키는 교체하지 않았으며, 이전 인증서가 실제로 만료된
  상황은 없었고, 6h 알림이 발생할 시간도 없었습니다.

### 3.3 릴리스 사전 점검과 잘못된 인증서 테스트 (#47, 2026-12-27)

`make release-preflight`의 마지막 단계는 [`certificate_check.py`](../scripts/release/certificate_check.py)입니다(`kubectl get`만
사용). 클러스터의 cert-manager Certificate 중 하나라도 Ready가 아니거나, `status.notAfter`를 읽을 수 없거나, 만료됐거나,
`CertificateExpiringSoon` 창(7일, `rules/certificates.yml`에서 읽음) 안이면 실패합니다. 모든 프로필이 렌더하는 인증서 4개 중
하나가 없거나 `tests/52`의 CA 신뢰 검사(CA Secret, ConfigMap 사본, `argocd-cm`, 소비자 시작 시각)가 실패해도 실패합니다.
2026-12-28부터는 CNPG와 Strimzi 인증서(C4, C5)에도 3.5의 하한을 적용합니다. 데이터를 읽을 수 없으면 실패입니다.
검사하지 않는 것: k3s, Cilium, CNPG 웹훅 인증서(C6, C7), 엔드포인트가 실제로 제공하는 인증서,
opt-in 인증서의 누락(Kafka OAuth trust).

[`tests/test_tls_rejection.py`](../tests/test_tls_rejection.py)(`make validate`, 오프라인)는 127.0.0.1에서 만료, 호스트명
불일치, 신뢰하지 않는 CA의 인증서를 제공하고 다음 클라이언트가 각각 해당 사유로 거부하는지 확인합니다. 정상 인증서가 양성
대조군입니다: curl `--cacert`, 라이브 점검의 Python 클라이언트(`live_checks`), `api_extract`의 TLS context,
`NODE_EXTRA_CA_CERTS`를 쓴 Node `fetch`(Manager의 OIDC/JWKS 호출 방식). 이는 테스트를 실행한 머신의 라이브러리에서 이
클라이언트들의 검증 동작을 증명합니다. 서드파티 컴포넌트(APISIX, Keycloak, Trino, Kafka, OpenLDAP, PostgreSQL), Manager의
PostgreSQL 연결, 배포된 이미지와 설정에 대해서는 **아무것도 증명하지 않습니다**. 라이브의 만료/호스트명 불일치 사례는 없습니다.
게이트웨이는 인증서가 없는 server name의 핸드셰이크를 스스로 중단하므로 클라이언트 검증을 시험하지 못합니다.

### 3.4 리프 갱신 연습 (#47, 2026-12-28)

기본 프로파일이 렌더하는 리프를 Vagrant 클러스터에서 하나씩 3.2의 방법(`cmctl renew`처럼 Certificate 상태에 `Issuing=True`)으로
갱신하고, 엔드포인트가 제공하는 인증서를 Secret과 비교했습니다.

| 리프 | Secret에 새 인증서 | 엔드포인트가 제공 | 필요한 조치 |
|---|---|---|---|
| `platform-system/apisix-gateway-tls` | 약 1초 | 약 1초 | 없음 |
| `analytics/trino-coordinator-tls` | 2초 | 50초 이내, 재시작 없이 | 없음 |
| `iam/openldap-tls` | 2초 | 50초 뒤에도 이전 인증서, 재시작 후 새 인증서 | `kubectl -n iam rollout restart deployment/openldap`(`Recreate`, 33초) |

- **가용성.** 게이트웨이 리프를 갱신하는 동안 게이트웨이로 보낸 565번의 요청은 하나도 실패하지 않았습니다. Trino와 OpenLDAP은 연속으로
  확인하지 않았습니다.
- **OpenLDAP**은 `LeafConsumerStartedBeforeCertificate`가 감시하는 소비자입니다. 갱신 후 재시작하지 않으면 6시간 뒤에 발생하며, 이전
  인증서가 만료되기까지 30일이 남습니다.
- **이후.** `tests/52`, `10`, `07`, `22`가 통과했습니다.
- **증명하지 못한 것.** 이전 인증서가 실제로 만료된 상황은 없었고, 6h 알림이 발생할 시간도 없었으며, opt-in인 Kafka OAuth 신뢰
  인증서는 연습에 넣지 않았습니다.

### 3.5 CNPG와 Strimzi 인증서 (D-ALERT-39, #47, 2026-12-28)

이 인증서들은 각 오퍼레이터가 발급하고 갱신하므로 cert-manager 메트릭에 나타나지 않습니다.

- **CNPG.** 만료 시각은 `Cluster.status.certificates.expirations`에만 있습니다. CronJob `platform-system/cnpg-cert-expiry`가 매시간
  `database/postgres-main`과 `platform-system/manager-db`를 읽어(이 두 객체의 `get` 권한만 가짐)
  `beluga_cnpg_certificate_not_after_timestamp_seconds`를 VictoriaMetrics에 보냅니다. 한 클러스터라도 읽지 못하면 아무것도 보내지
  않습니다.
- **Strimzi.** VictoriaMetrics가 Service `streaming/strimzi-operator-metrics`를 통해 오퍼레이터의
  `strimzi_certificate_expiration_timestamp_ms`를 수집합니다. 오퍼레이터의 다른 메트릭은 버립니다.

| 알림(모두 `warning`) | 발생 조건 | `for` |
|---|---|---|
| `CNPGCertificateExpiringSoon` | 5일 미만 남음(오퍼레이터는 7일 전에 갱신) | 30m |
| `CNPGCertificateExpiryStale` | 클러스터의 값이 3시간 동안 없음 | 90m |
| `StrimziCACertificateExpiringSoon` | Kafka CA가 14일 미만 남음(Strimzi는 30일 전부터 갱신) | 30m |
| `StrimziCACertificateMetricsMissing` | Kafka CA 둘 중 하나의 메트릭이 없음 | 30m |

하한은 오퍼레이터가 스스로 갱신하는 시점보다 늦으므로 갱신이 실패했을 때만 발생합니다. 대응할 시간은 CNPG 5일, Kafka 14일입니다.

실행이 실패하면 다음 실행이 성공할 때까지 ArgoCD Application `beluga-platform`도 Degraded가 되므로, 보통 `ArgoCDAppUnhealthy`(15m)가
값 누락 알림보다 먼저 발생합니다. 아래의 수동 Job이 성공해도 해소됩니다.

**대응.** CNPG: `cnpg-system`의 오퍼레이터 로그와 Cluster 상태를 확인합니다. 값이 끊긴 경우: CronJob의 Job을 확인합니다.
`kubectl -n platform-system create job --from=cronjob/cnpg-cert-expiry cnpg-cert-expiry-manual`로 바로 측정할 수 있습니다. Kafka:
`strimzi-cluster-operator` 로그와 `streaming`의 `Kafka` 상태를 확인합니다.

## 4. 제안 (모든 항목은 제안)

### 4.1 인증서 분류, 발급자, 신뢰 경계

| 분류 | 예 | 발급자 (제안) | 신뢰 배포 | 만료 출처 |
|---|---|---|---|---|
| C1 외부 게이트웨이 리프 | `apisix-gateway-tls` | 개발: 내부 CA(현행). 프로덕션: 소유자가 기업 CA 또는 공인 CA 선택(**소유자 결정 D1**) | 클러스터 외부 클라이언트는 CA 체인 필요; 현재는 `ca.crt`를 별도 경로로 전달 | `Certificate.status.notAfter` |
| C2 내부 서비스 리프 | Trino, OpenLDAP, Kafka OAuth 신뢰 | 내부 CA | 소비 네임스페이스별 ConfigMap `beluga-internal-ca` | 동일 |
| C3 내부 CA | `beluga-internal-ca` | cert-manager 자체서명 부트스트랩(현행); 프로덕션 루트 보관은 **D2** | 동일 ConfigMap, 회전 중에는 신/구 CA를 함께 담아야 함(4.3) | 동일 |
| C4 Kafka CA | Strimzi 클러스터/클라이언트 CA | Strimzi | Strimzi Secret | Secret `ca.crt`에 `openssl`(라이브) |
| C5 PostgreSQL | CNPG 서버/복제 | CNPG ([S3]에 따라 cert-manager 가능; **D3**) | CNPG Secret | Cluster `status.certificates.expirations` |
| C6 Kubernetes API | k3s | k3s | kubeconfig | `k3s certificate check` [S2]; supervisor/API serving 인증서는 제외되므로 Secret `kube-system/k3s-serving`의 `tls.crt`를 확인 |
| C7 메시/오퍼레이터 | Hubble, CNPG 웹훅 | 각 컨트롤러 | 내부 | 관찰 |

행마다 기록할 인벤토리 필드: 소유자, 목적, 발급자, SAN 목록, notAfter, 갱신 방식, 소비자. 저장소 게이트는 이미 발급자, SAN, 수명, 소비자를 출력합니다.
**완료 (2026-12-28)**: `owner`와 `purpose`는 필수이고, C4-C7은 `policies/certificate-inventory.yaml`의 수기 관리 항목. 소유자는 `policies/asset-lifecycle.yaml`의 제안된 역할.

### 4.2 만료 신호와 임계값

인벤토리의 모든 인증서에 세 신호를 평가: (a) `Ready != True`; (b) 갱신 지연: 현재 시각 > `status.renewalTime` + 유예 시간; (c) `notAfter`까지 남은 일수가 하한 미만.
유예와 하한은 **공식 권고 없음** [S4]; **소유자 결정 D4**: 선택 범위는 유효기간 분류별 일 단위 고정 하한과 유예 시간이며, 여기서는 수치를 제안하지 않습니다. 이 저장소의 기준점: 리프는 2160h 발급에 renewBefore 720h, CA는 8760h에 renewBefore 2920h(2.3); renewBefore보다 낮은 하한은 자동 갱신 시점이 이미 지나 갱신이 실패한 뒤에야 알림이 발생함을 뜻합니다.
전달 방식은 **D5**(모니터링 스택)에 달려 있음: Prometheus 스택이 있으면 cert-manager 메트릭에 알림 규칙(메트릭 이름은 실행 중인 컨트롤러의 `/metrics`에서 확인, 포트 9402는 [S4]);
없으면 읽기 전용 `kubectl` 보고 스크립트가 유일한 수단.

### 4.3 회전과 CA 신뢰

- 리프 갱신: cert-manager 자동 갱신에 의존 [S1]; 제안 테스트는 폐기 가능 클러스터에서 **강제** 갱신(`cmctl renew`) 후 라이브 TLS 점검.
- 소비자 리로드: 소비자(APISIX, Trino, OpenLDAP, CNPG)별로 갱신된 Secret 내용을 재시작 없이 반영하는지 기록; 어느 것도 **라이브 미검증**.
- CA 회전: 덮어쓰기 동작을 발급자 전환 전에 배포되는 신뢰 **번들**(신/구 `ca.crt`)로 대체하고, 모든 리프가 새 CA로 체인된 뒤에만 구 CA 제거. 재배포는 ArgoCD Sync뿐 아니라 CA 갱신 시에도 실행되어야 함(훅은 `internal-ca-distribution.yaml:25`). 설계만.
- Fail closed: 라이브 TLS 테스트 집합에 부정 테스트(만료 리프, 잘못된 호스트명, 잘못된 CA) 추가.

## 5. 검증 및 테스트 아이디어

1. 정적: 게이트가 owner/purpose 어노테이션이 없는 Certificate를 거부(제안된 스키마 변경 후); 픽스처 기반, `make validate`에서 실행.
2. 라이브 읽기 전용: `kubectl get certificate -A` 및 Secret `tls.crt` 날짜 파싱; 하한(D4) 미만 잔여 또는 `Ready != True`이면 실패.
3. 폐기 가능 클러스터에서 라이브 강제 갱신: 게이트웨이 인증서 갱신 후 `--cacert` HTTPS 검증이 유지되고 notAfter가 증가함을 확인.
4. 폐기 가능 클러스터에서 CA 회전 훈련: `beluga-internal-ca` 회전, ConfigMap이 두 CA를 담는지 확인, 모든 리프 재발급, 구 CA 제거; `tests/10`에서 핸드셰이크 실패 없음.
5. 부정: 만료된 인증서 제공(cert-manager `duration` 최소 1시간 [S1]이므로 단기 테스트 인증서 생성 가능) 후 클라이언트가 실패함을 확인.

## 6. 소유자 결정

소유자가 2026-12-27에 아래 권고를 승인했습니다. 프로덕션 환경은 아직 없으므로 D1과 D2는 현재 클러스터를 바꾸지 않습니다. CA
제공자와 오프라인/HSM 제품은 프로덕션을 계획할 때 고릅니다.

| ID | 결정 | 권고 |
|---|---|---|
| D1 | 외부 게이트웨이 인증서의 프로덕션 발급자(기업 CA, 공인 CA, 내부 CA만) | C1은 기업/공인 CA, C2는 내부 CA 유지. **승인** |
| D2 | 내부 루트 보관(현재 클러스터 Secret) | 비프로덕션은 유지; 프로덕션은 오프라인 또는 HSM 기반 루트. **승인** |
| D3 | CNPG 인증서를 cert-manager 아래로 이동할지 [S3] | CNPG 기본값(90일, 자동 갱신) 유지 후 모니터링. **승인**; 2026-12-28부터 모니터링(3.5) |
| D4 | 알림 하한 및 유예 값 | 권고 수치 없음(공식 출처 없음). D-ALERT-35(3.1) 이후 잠정값: 유예 1h, 하한 7d, 둘 다 사용 중 최단 renewBefore(360h)보다 낮음. 소유자가 대응 시간에 맞춰 조정 가능. **잠정값 유지** |
| D5 | 모니터링 스택(Prometheus/Alertmanager) vs 스크립트 전용 보고 | 스택. **승인**: VictoriaMetrics 기반 vmalert(ADR-0011) |
| D6 | 인벤토리를 릴리스 증거로 저장할지 | 예, 릴리스 증거 번들에 포함. **승인**, 2026-12-28 구현(`certificate-inventory.{json,md}`) |

## 7. 후속 구현 작업 (순서대로)

1. 종료 코드를 가진 읽기 전용 라이브 만료 보고 스크립트(kubectl만) 추가; 수락: 하한 미만 인증서에서 exit 1, 픽스처 JSON으로 테스트.
2. 인벤토리에 `owner`/`purpose` 필드를 추가하고 C4-C7로 확장; 수락: 필드 누락 시 게이트 실패(부정 픽스처). **완료**(2026-12-28).
3. 라이브 TLS 테스트에 만료 인증서 및 호스트명 불일치 사례 추가; 수락: 둘 다 fail closed.
4. 소비자별 강제 갱신 및 리로드 테스트; 수락: 소비자별 결과 기록. **완료**: CA 갱신(3.2, 2026-12-27), 리프 갱신(3.4, 2026-12-28).
5. 신뢰 번들 배포 설계 및 훈련(4.3); 수락: 핸드셰이크 실패 없는 CA 회전.
6. 알림 규칙: **차트에 반영됨**(3.1, D-ALERT-35, ADR-0011의 vmalert 스택). 남은 수락: 동기화 후 `tests/31`이 26개 규칙으로 통과, 하한 미만 테스트 인증서가 알림을 발생(미실행).
7. 이슈를 갱신할 때 오래된 배경 서술(cert-manager가 설치됨)을 정정.

## 출처

모두 2026-10-07 접근.

| ID | 출처 |
|---|---|
| S1 | cert-manager, Certificate resource: https://cert-manager.io/docs/usage/certificate/ |
| S2 | K3s, Certificate management: https://docs.k3s.io/cli/certificate |
| S3 | CloudNativePG v1.30.0, Certificates: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.0/docs/src/certificates.md |
| S4 | cert-manager, Prometheus metrics: https://cert-manager.io/docs/devops-tips/prometheus-metrics/ |
| S5 | cert-manager, FAQ (실패한 발급 재시도; 2026-12-08 접근): https://cert-manager.io/docs/faq/ |

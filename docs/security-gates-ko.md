# 보안 검증 게이트 (현황 인벤토리, 공백, 임계값)

[English](security-gates.md) | 한국어

[Issue #31](https://github.com/dasomel/beluga/issues/31)(보안 개발 및 검증 게이트)의 기준선과 공백 분석입니다.
**문서 전용입니다. 이 문서는 게이트, 워크플로, 임계값, 정책 파일을 변경하지 않습니다.** 저장소에 대한 모든 서술은
이 문서를 작성한 커밋에서 직접 읽은 `파일:줄` 근거를 갖습니다. **Proposed** 또는 **Owner decision**으로 표시한 항목은
저장소에 근거가 없으며 정책이 되기 전에 오너 승인이 필요합니다.

이미 내려진 오너 결정(issue #31): **기존 CI 게이트의 HIGH/CRITICAL 차단을 기준선으로 사용**합니다. 따라서 이 문서는 해당 게이트가
오늘 실제로 무엇을 차단하는지를 기록하며, 그 범위는 이슈 문구보다 두 군데에서 좁습니다(4절).

관련 문서: [`docs/security-control-evidence-map.md`](security-control-evidence-map-ko.md)(통제 -> 검증기 매핑, Issue #50)는 통제 단위 뷰이고,
이 문서는 게이트 단위 뷰이자 issue #31 수용 기준 분석입니다. 프로파일별 보안 구성 검사는 환경 프로파일 문서([`environment-profiles-ko.md`](environment-profiles-ko.md), Issue #24)에서 설계합니다.

---

## 1. 현재 존재하는 게이트

"차단"은 실패 시 CI 잡 또는 릴리스 게이트가 실패함을 뜻합니다. "머지 필수"는 별개입니다(3절). 차단형 CI 잡도 GitHub이
required로 지정해야 머지를 막습니다.

| # | 게이트 | 검사 내용 | 도구 | 차단 | 정의 위치 |
|---|---|---|---|---|---|
| G1 | IaC 오설정, CRITICAL | 배포되는 모든 values 조합의 렌더된 Helm 매니페스트와 `gitops/apps/*.yaml` | Trivy `v0.70.0`(`trivy-action` 0.36.0, SHA 고정), `scan-type: config`, `exit-code: 1` | **예** | [`sast.yml:49-130`](../.github/workflows/sast.yml#L49-L130) |
| G2 | IaC 오설정, HIGH | HIGH 수준 동일 스캔, JSON 출력 | Trivy, `exit-code: 1` | **예** | [`sast.yml:132-143`](../.github/workflows/sast.yml#L132-L143) |
| G3 | HIGH 부채 래칫 | baseline에 없는 HIGH는 실패, 더 이상 없는 baseline 항목도 실패(stale), baseline은 코드 내 digest로 동결. 현재 baseline: 비어 있음(0건, #117 종결) | `scripts/ci/check-trivy-high-ratchet.py` | **예**(신규 또는 stale) | [`sast.yml:145-148`](../.github/workflows/sast.yml#L145-L148), [`check-trivy-high-ratchet.py:23`](../scripts/ci/check-trivy-high-ratchet.py#L23), [`trivy-high-baseline.yaml`](../scripts/ci/trivy-high-baseline.yaml) |
| G4 | 시크릿 스캔, HIGH 및 CRITICAL | 저장소 전체 파일시스템 | Trivy `scanners: secret`, `severity: HIGH,CRITICAL`, `exit-code: 1` | **예** | [`sast.yml:171-205`](../.github/workflows/sast.yml#L171-L205) |
| G5 | 셸·차트 린트 | `scripts/ tests/ demo/`의 shellcheck; 두 차트의 `helm lint` | shellcheck, helm | 예 | [`Makefile:41-48`](../Makefile#L41-L48), [`ci.yml:18-35`](../.github/workflows/ci.yml#L18-L35) |
| G6 | 렌더된 Kubernetes 보안 baseline | runAsNonRoot, 권한 상승, readOnlyRootFilesystem, seccomp, capability drop, privileged/host* 및 hostPath, 노출 인벤토리; 차트 Namespace는 Pod Security `audit=restricted`와 예정된 `warn` 수준만 갖고 `enforce`는 없어야 하며(#125 T-010 1단계), 렌더된 모든 파드 템플릿은 Pod Security `baseline` 표준을 충족해야 함(래칫이 아닌 하드 요건); 오프라인 단위 테스트 `tests/15-k8s-security-baseline-inventory.py` | `check-k8s-security-baseline.py`(래칫) | 예 | [`Makefile:85-86`](../Makefile#L85-L86), [`check-k8s-security-baseline.py:2-22`](../scripts/ci/check-k8s-security-baseline.py#L2-L22) |
| G7 | NetworkPolicy 커버리지 | baseline에 없는 모든 워크로드 네임스페이스는 진짜 default-deny ingress 정책 필요(baseline 0개, 상한 비어 있음; 커버: storage, governance, lakehouse, orchestration, analytics, database, streaming, iam, platform-system); 커버된 네임스페이스는 네임스페이스 전체 default-deny egress도 반드시 보유(baseline 불가 하드 요건); ingress 규칙이 있는 가짜 "default-deny"와 allow-all-egress 보조 정책은 항상 실패 | `check-networkpolicy-coverage.py` | 예(래칫) | [`Makefile:139-140`](../Makefile#L139-L140), [`check-networkpolicy-coverage.py:2-47`](../scripts/ci/check-networkpolicy-coverage.py#L2-L47), [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml) |
| G8 | TLS 인증서 인벤토리 | 렌더된 `Certificate`의 유효기간, 갱신 창, DNS 이름 | `check-certificate-inventory.py` | 예 | [`Makefile:81-82`](../Makefile#L81-L82), [`check-certificate-inventory.py:2-6`](../scripts/ci/check-certificate-inventory.py#L2-L6) |
| G9 | Kafka 리스너 TLS/인증 | 렌더된 Strimzi 리스너; 알려진 평문/익명 리스너 2개 동결(issue #6) | `check-kafka-listener-security.py`(래칫) | 예(신규 부채) | [`Makefile:104`](../Makefile#L104), [`check-kafka-listener-security.py:15-25`](../scripts/ci/check-kafka-listener-security.py#L15-L25) |
| G10 | 게이트웨이 속도 제한·요청 크기 | 외부 접근 가능한 모든 APISIX 라우트에 속도 제한 플러그인(알려진 위반은 baseline); 각 APISIX ConfigMap은 유한한 전역 요청 본문 한도 설정(baseline 없음) | `check-apisix-route-rate-limit.py`, `check-apisix-request-size-limit.py` | 예(래칫) | [`Makefile:105-106`](../Makefile#L105-L106) |
| G11 | Identity 부트스트랩 위생 | baseline에 없으면 렌더된 워크로드에 ROPC(`grant_type=password`)나 인라인 시크릿 보간 없음 | `check-identity-bootstrap-ropc.py` | 예(래칫) | [`Makefile:107`](../Makefile#L107), [`check-identity-bootstrap-ropc.py:2-53`](../scripts/ci/check-identity-bootstrap-ropc.py#L2-L53) |
| G12 | 평문 identity 엔드포인트 | 렌더된 차트에서 금지(주석 줄 건너뛰기는 `http://sso.` 규칙에만 **한정**; 나머지 패턴은 주석 안에서도 실패): `http://sso.`, `--hostname=http://`, `oauth2.issuer=http://`, `trino://...:8080`, TLS 검증 우회 패턴, 그리고 `ldap://` URL 중 `06-trino.yaml`과 `openldap.yaml`에서 나온 것을 **제외한** 전부(클러스터 내부 `ldap://openldap...:389`, `localhost:389`는 명시적 allowlist, issue #106 추적). 모든 평문 LDAP/HTTP의 부재를 증명하지는 않음 | `tests/11-identity-plaintext-preflight.sh` | 예 | [`Makefile:69-70`](../Makefile#L69-L70) |
| G13 | 인가 렌더 계약 | Lakekeeper/OpenFGA on/off 렌더 계약; Flink signer token exchange 렌더 계약 | `tests/15-lakekeeper-authz-render.sh`, `tests/17-flink-signer-token-exchange-render.sh` | 예 | [`Makefile:51-54`](../Makefile#L51-L54) |
| G14 | 정책 컴파일러 seam | 레포 내 `manager/` 컴파일러가 `policies/`를 재컴파일: 컴파일된 `trino.rego`는 배포 파일과 0 diff; 컴파일된 SQL은 컴파일러가 `roles.sql`을 내놓은 경우에만 `db-roles.sql` Generated Body와 바이트 단위 일치 검사(없으면 건너뜀)하고 `db-roles.sql`의 수기 Prelude/Epilogue가 ADR-0013 고정 문장과 같은지 확인; Keycloak은 커밋된 JSON과 비교하지 **않고** 컴파일된 groups/realmRoles를 `policies/` 및 OpenLDAP 그룹 매니페스트와 대조하되 컴파일러가 `keycloak.json`을 내놓은 경우에만 수행(없으면 건너뜀). 재컴파일 diff는 `manager/`와 npm이 있을 때만 실행(없으면 `CI=true`가 아닌 한 경고) | `tests/14-policy-compiler-seam.sh` | 예 | [`Makefile:91-92`](../Makefile#L91-L92), [`ci.yml:59-82`](../.github/workflows/ci.yml#L59-L82) |
| G15 | 고정(pin) 및 아티팩트 무결성 | 렌더된 매니페스트의 이미지 태그 불변성 검사(가변 태그 baseline 예외 0건: ldapium 0.2.0 승급으로 전수 해소, [`check-image-tag-immutability.py:107`](../scripts/ci/check-image-tag-immutability.py#L107)); 차트/이미지 pin 래칫(태그만 고정된 이미지 19개 baseline); 업스트림 아티팩트 SHA-256 잠금 파일 형식과 `scripts/`와 `csp/`에서 `fetch_verified` 밖의 미검증 원격 실행과 파일 다운로드, `--require-hashes` 없는 Dockerfile Python 패키지 설치, `--checksum` 없는 URL `ADD` 거부. D-UPS-14부터 다운로드하는 Dockerfile `RUN`은 `set -e`, 다운로드마다 해시 하나, `sha256sum -c`의 fail-closed 형태를 지키고, 그런 파일은 `ARG`/`LABEL`/`USER`와 검증 다운로드 `RUN`만 있는 digest 고정 단일 스테이지여야 하며, `tests/test_dockerfile_verified_downloads.py`가 Flink jar를 오프라인으로 바꿔치기한다. k3s·Helm 설치 스크립트는 2026-12-01부터 SHA-256 고정이며, D-UPS-7부터 k3s 바이너리도 정확한 릴리스와 기록된 SHA-256으로 고정되어 문서화된 예외가 없다. 줄 단위 휴리스틱이므로 변수에 담긴 URL, 다른 언어 안의 다운로드, 해당 경로 밖의 파일은 잡지 못한다 ([`check-upstream-artifacts.py`](../scripts/ci/check-upstream-artifacts.py), [`upstream-artifact-verification-ko.md`](upstream-artifact-verification-ko.md) 0절); CI 의존성이 고정되고 해시 강제 옵션으로 설치되는 정적 계약(해시 비교 자체는 CI의 pip가 수행, 검사는 아무것도 내려받지 않음) | `check-image-tag-immutability.py`, `check-pin-enforcement.py`, `check-upstream-artifacts.py`, `check-dependency-integrity.py` | 예 | [`Makefile:71-78`](../Makefile#L71-L78), [`:102`](../Makefile#L102), [`check-pin-enforcement.py:40`](../scripts/ci/check-pin-enforcement.py#L40) |
| G16 | 공급망 워크플로 | `.github/dependabot.yml` 존재; `VERSIONS.md` 존재; 차트에 `:latest`/`nightly-*`/태그 없음 이미지 없음(fail-closed allowlist); 모든 워크플로 `uses:`가 40자 hex SHA로 고정 | 워크플로 내 셸 | 예 | [`supply-chain.yml:34-112`](../.github/workflows/supply-chain.yml#L34-L112), [`image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt) |
| G17 | 의존성 업데이트 자동화 | 모든 항목이 주간 버전 업데이트 PR, 14일 쿨다운: `github-actions`(`/`); `npm`(`/manager`); `/demo/clickstream-gen`, `/manager/packages/domain-api`, `/manager/packages/web`, `/images/flink` Dockerfile의 `docker` 베이스 이미지; `pip`(`/`, `/images/dbt`, `/demo/clickstream-gen`, 2026-12-27부터; 알림 용도이며 컴파일된 잠금은 직접 재생성). `docker` 항목은 semver-major 업데이트를 무시하고, `/demo/clickstream-gen`은 `python` semver-minor도 무시(런타임 상향은 수동 결정). 버전 업데이트 대상 아님: `images/dbt/Dockerfile`(`docker` 항목 없음), `VERSIONS.md`의 차트 이미지(`helm` 항목 없음). 보안 수정은 쿨다운을 기다리지 않음(D4): Dependabot 보안 업데이트 또는 수동 PR | Dependabot | 해당 없음(PR 생성기) | [`dependabot.yml:7-17`](../.github/dependabot.yml#L7-L17), [`:20-30`](../.github/dependabot.yml#L20-L30), [`:34-49`](../.github/dependabot.yml#L34-L49), [`:51-85`](../.github/dependabot.yml#L51-L85), [`:108-133`](../.github/dependabot.yml#L108-L133) |
| G18 | 라이선스·NOTICE 준수 | `VERSIONS.md` 라이선스를 승인 목록과 대조; 라이선스 변경은 기록된 리뷰 필요; NOTICE 일관성 | `check-license-policy.py`, `check-license-change.py`, `check-notice-consistency.py` | 예 | [`Makefile:63-68`](../Makefile#L63-L68), [`:79-80`](../Makefile#L79-L80), [`policies/license-policy.yaml:12`](../policies/license-policy.yaml#L12) |
| G19 | 외부 엔드포인트 래칫 | 설치/배포/런타임 코드가 접근하는 신규 외부 호스트; 시간 소스 정책에서 도출한 NTP udp/123 엔드포인트, 각각 문서 표의 한 행과 셀 단위(호스트, 프로토콜/포트, 환경, 범위)로 일치(#45) | `check-external-endpoints.py` | 예(래칫; 인벤토리이지 승인 아님) | [`Makefile:229-231`](../Makefile#L229-L231), [`check-external-endpoints.py:2-53`](../scripts/ci/check-external-endpoints.py#L2-L53) |
| G20 | 백업·데이터 표준 | CNPG 백업 설정(secretKeyRef, WAL 아카이빙, 보존); 스키마 표준 | `check-postgres-backup-config.py`, `check-data-standards.py` | 예 | [`Makefile:65-66`](../Makefile#L65-L66), [`:110-111`](../Makefile#L110-L111) |
| G21 | Operations agent 경계 | 정책 JSON, fail-closed 실행 경계, plan 스모크 테스트 | `make test-agent`(경로 필터 워크플로) | 예(나열된 경로 변경 시에만) | [`operations-agent-security.yml:1-56`](../.github/workflows/operations-agent-security.yml#L1-L56) |
| G22 | 통제-증거 맵 일관성 | Issue #50 맵이 실제 존재하는 검증기/타깃을 가리킴 | `check-control-evidence-map.py` | 예 | [`Makefile:117-119`](../Makefile#L117-L119) |
| G23 | 머지 전 독립 리뷰 | 비작성자 리뷰어가 정확한 head SHA에 게시한 `independent-review` 커밋 상태 | `scripts/ci/mark-review-pass.py` | 절차적(쓰기 권한자는 누구나 게시 가능; 신원 증명 아님) | [`AGENTS.md:32-36`](../AGENTS.md#L32-L36), [`mark-review-pass.py:2-13`](../scripts/ci/mark-review-pass.py#L2-L13) |
| G24 | 릴리스 게이트 | 태그 커밋이 `main` 위에 있음; 해당 정확한 커밋의 최신 `sast.yml` push 실행이 성공하고 `trivy-config`, `trivy-secrets` 잡이 모두 `success`; `make lint`; `make validate`(이전 태그 대비 라이선스 게이트); 검증된 그 실행의 Trivy 보고서를 실행 id로 내려받아 다시 검사하고 release 잡에 넘김(#31); 이후 증거 번들 빌드(그 보고서 포함), 오프라인 검증, provenance attestation | `release.yml`, `verify_required_checks.py`, `evidence_bundle.py` | **예**(release 잡이 `needs: gate`) | [`release.yml:77-82`](../.github/workflows/release.yml#L77-L82), [`:84-108`](../.github/workflows/release.yml#L84-L108), [`:126-151`](../.github/workflows/release.yml#L126-L151), [`:162-169`](../.github/workflows/release.yml#L162-L169), [`:171-290`](../.github/workflows/release.yml#L171-L290), [`verify_required_checks.py:22-23`](../scripts/release/verify_required_checks.py#L22-L23) |
| G25 | CI 이그레스 허용 목록(D-CI-EGRESS-1, #103) | `.github/workflows/*.yml`의 모든 잡은 SHA 고정된 `step-security/harden-runner`로 시작해야 하며 `egress-policy: block`과 비어 있지 않고 중복 없는 `host:port` 형식 `allowed-endpoints` 목록을 가져야 함; 와일드카드는 허용하지 않음(`*.blob.core.windows.net` 같은 멀티테넌트 접미사는 공격자 소유 계정까지 열어 줌); Harden-Runner 스텝에 `if:`나 `continue-on-error:`를 둘 수 없고, 잡 수준 `container:`는 실패(block 모드가 적용되지 않음). 예외는 리뷰된 베이스라인에만 두며, 오래된(stale) 항목은 실패. 베이스라인은 비어 있음: 태그 전용 `release.yml` 잡 두 개도 v0.1.0, v0.2.0 릴리스 실행의 audit 로그에서 가져온 목록으로 차단함(빠진 호스트는 다음 릴리스에서 처음 실패; 대응 절차는 [RELEASING-ko.md](../RELEASING-ko.md)); `cleanup-merged-branch.yml`, `openforge-status.yml`에는 block 모드 Harden-Runner를 추가. 나머지 허용 목록은 StepSecurity audit 베이스라인이 아니라 각 잡의 스텝·스크립트·Makefile 타깃·Dockerfile을 읽어 **정적으로 도출**한 것이며, 정적 게이트는 정책 형태만 증명함. 남은 우회 경로: 허용된 호스트로 데이터가 나갈 수 있고, root 권한 스텝(sudo 또는 docker 그룹; `disable-sudo` 미설정)은 러너의 방화벽이나 DNS를 바꿀 수 있음. 첫 라이브 검증은 해당 잡들의 CI 실행 자체이며, 누락된 엔드포인트는 실행 어노테이션에 차단된 요청으로 드러나 잡이 실패함; 실패를 견디는 스텝은 초록으로 남고 차단은 Harden-Runner post-step 로그의 `domain not allowed:`로만 드러남(2026-12-04 검토, [upstream-artifact-verification-ko.md](upstream-artifact-verification-ko.md) 3.5절 참고). Harden-Runner 에이전트는 아티팩트·캐시가 쓰는 자체 암묵 GitHub 엔드포인트(`*.actions.githubusercontent.com`, `codeload.github.com`, results receiver, `productionresultssa*.blob.core.windows.net`)도 허용함. 빌드 입력(D-UPS-28): 같은 순회가 `latest`를 포함하거나 `ubuntu-slim`처럼 버전이 없는 GitHub 호스티드 계열(`ubuntu*`, `macos*`, `windows*`) `runs-on` 라벨(`self-hosted`를 담은 목록은 매트릭스로 해석된 라벨까지 호스티드 계열 규칙 생략; 매트릭스 표현식은 리터럴 `strategy.matrix`로 해석하고 그 밖의 표현식은 실패)과 `node-version`이 명시적 메이저 `N`이나 정확한 `N.N.N`이 아닌 `actions/setup-node` 단계(`lts/*`, `latest`, `node`, `current`, `*`, `N.x`, 범위, 표현식, 버전 없음, `check-latest: true`는 실패)를 실패시킨다; 잡은 `ubuntu-26.04`(같은 라벨 아래 호스티드 이미지는 여전히 대략 매주 갱신)를 쓴다. D10(소유자 승인 2026-12-14, upstream-artifact-verification 5절): block 모드 Node 잡 네 개(`ci.yml` validate, `manager-ci.yml` audit·test, `release.yml` gate, `EXACT_NODE_JOBS`)는 정확한 `N.N.N`(현재 `26.14.0`)으로 고정해야 하고(그 잡에서는 메이저가 실패, 다른 잡은 메이저 유지 가능), 워크플로는 파일 stem으로 맞추고(`release.yml`과 `release.yaml`은 같은 워크플로) 목록의 잡은 모두 있어야 하므로 워크플로 파일이 없거나, 잡 이름이 바뀌거나 다른 파일로 옮겨졌거나, setup-node 단계를 잃으면 실패하며, 정확한 고정(`node-version-file` 경유 포함)을 쓰는 block 모드 잡은 `release-assets.githubusercontent.com:443`을 허용해야 한다. toolcache 미스 시 setup-node의 `actions/node-versions` 다운로드가 그 호스트로 리다이렉트되기 때문이며, 이 호스트는 정확히 그 네 잡에만 추가했다(소유자가 승인한 이그레스 확대). manifest 조회나 그 다운로드가 실패할 때만 쓰는 setup-node 폴백 `nodejs.org`는 허용하지 않는다. `ci.yml`의 `tools` 잡(#77)은 `cargo fetch --locked`를 위해 `index.crates.io:443`과 `static.crates.io:443`을, `tools/rust-toolchain.toml`에 고정된 rustup 툴체인을 위해 `static.rust-lang.org:443`을 허용한다. 이 확대는 오너 검토 대기 중이다 | `check-harden-runner-policy.py`, `tests/test_harden_runner_policy.py`; 실행 시 Harden-Runner가 강제 | 예(정적 게이트); 실행 시 차단은 Harden-Runner | [`Makefile:195-197`](../Makefile#L195-L197), [`check-harden-runner-policy.py`](../scripts/ci/check-harden-runner-policy.py), [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) |
| G26 | 의존성 격리(D-UPS-26, #103) | 검토된 목록 `policies/quarantine.yaml`의 항목(업스트림 아티팩트, OCI 이미지, PyPI, npm, GitHub Action; 정확한 이름과 버전 또는 `sha256` digest, 이유, 출처, 날짜, 이슈)은 고정된 입력이 정확히 일치하는 동안 게이트를 실패시킴: `configs/upstream-artifacts.sha256`, `VERSIONS.md` 기록, Dockerfile `FROM`과 다운로드 해시, 차트 값과 템플릿, requirements/constraints/pylock 파일, `package-lock.json`, 워크플로 `uses:`. 목록은 스키마 검사를 받으며(알 수 없는 키나 생태계, 빠진 필드, 범위나 접두사, 잘못된 digest는 실패), 내장 자체 시험이 생태계마다 실제 고정값 하나를 격리해 실패를 확인함. 도입 시 목록은 비어 있음; 게이트는 침해를 스스로 찾지 않고 전이 의존성은 스캔하는 잠금이 나열하는 만큼만 봄. 런북: [RELEASING-ko.md](../RELEASING-ko.md) "침해된 의존성" | `check-quarantine.py`, `tests/test_quarantine.py` | 예 | [`Makefile`](../Makefile) (`validate`), [`check-quarantine.py`](../scripts/ci/check-quarantine.py), [`quarantine.yaml`](../policies/quarantine.yaml) |
| G27 | 보안 예외 등록부(#50 C18, #125 T-017) | `policies/security-exceptions.yaml`의 항목 SE-001..SE-015: kind별 필수 필드가 있는 닫힌 스키마(`exception`: `expires_on` + `date_confirmed` 또는 `expiry: pending-owner-decision`(`review_trigger` 필요) / `none-recorded`("시간 제한 기록 없음"으로 나열) 중 정확히 하나; 열린 예외의 `unrecorded` 소유자는 `owner_gap: true` 필요; 상태와 kind 일치; `na`: `review_trigger`; `closed`: `closed_on` + 증거); 중복 없는 `SE-NNN` ID; 따옴표로 감싼 YYYY-MM-DD 날짜; 오늘보다 이른 `expires_on`은 확인 여부와 무관하게 실패; 증거 경로는 존재하고 저장소 안에 있으며 심볼릭 링크가 아님; `docs/security-exceptions.md`와 `-ko.md`의 요약 표는 렌더 결과(`--write`)와 같고 모든 항목은 두 언어에 `### SE-NNN` 제목이 있음; SE-014는 Kafka 리스너 게이트의 `review_by`와 같음. 형식만 검사하며 소유자나 날짜를 확인해 주지 않음 | `check-security-exceptions.py`, `tests/test_security_exceptions.py` | 예 | [`Makefile:265-267`](../Makefile#L265-L267), [`check-security-exceptions.py`](../scripts/ci/check-security-exceptions.py), [`security-exceptions.yaml`](../policies/security-exceptions.yaml) |
| G28 | 활성 특권 활동 로깅 통제(#44) | 렌더된 Vagrant·Kakao 프로필: OPA `iam/opa-config`가 `decision_logs.console: true`(불리언)를 설정하고 OPA 컨테이너가 `--config-file`로 로드하며 어떤 인자도 `decision_logs`를 덮어쓰지 않음; Python `ast`로 파싱한 keycloak-clients reconcile이 realm `beluga`의 `eventsEnabled`(`eventsExpiration` 2592000)와 `adminEventsEnabled`를 켜고 그 패치를 PUT하며 `adminEventsDetailsEnabled`는 설정하지 않음(realm 임포트 JSON도 마찬가지); 그 스크립트 어디에서도 `eventsEnabled`/`adminEventsEnabled`를 False로 쓰지 않음. 다른 Job과 콘솔·Admin API 변경은 파싱하지 않음(라이브 테스트만). k3s API 감사(D2), PostgreSQL 연결/문장 로깅과 pgaudit(D3), Trino 이벤트 리스너(D4)는 INFO 공백으로 출력할 뿐 실패시키지 않음(켜는 것은 개선이다). 라이브 대응 `tests/51-audit-logging-live.sh`(`make test` 전용) | `check-audit-logging-controls.py`, `tests/test_audit_logging_controls.py` | 예 | [`Makefile:267-269`](../Makefile#L267-L269), [`check-audit-logging-controls.py`](../scripts/ci/check-audit-logging-controls.py) |
| G29 | 프로세스 인자의 시크릿(#3) | 렌더된 command·args·exec 훅·프로브, ConfigMap 셸 스크립트, 저장소 셸 스크립트가 나열된 인자 형태로 시크릿 이름의 변수를 넘기지 않음(예외는 스크립트의 1건: SeaweedFS `render-s3-identities`의 `sed`. 불필요해지면 게이트 실패). 줄 단위 패턴 검사이며 한계는 스크립트 docstring에 있음 | `check-secret-argv.py` | 예 | [`check-secret-argv.py:2-27`](../scripts/ci/check-secret-argv.py#L2-L27) |

GitHub 라이브 설정(2026-10-07에 `gh api`로 조회, 저장소에 저장되지 않으므로 `파일:줄` 근거 없음, 재검증 필요): `main` 브랜치 보호는
status check를 정확히 하나, `independent-review`만 요구; `enforce_admins`는 false; 필수 PR 리뷰 없음; 시크릿 스캐닝과 푸시 보호 활성;
Dependabot 보안 업데이트는 당시 **비활성**(2026-12-25에는 **활성**); 저장소 ruleset 없음.

---

## 2. 이슈 요구사항 매핑

| Issue #31 요구사항 | 충족 수단 | 상태 |
|---|---|---|
| 정적 분석 | G5(셸/차트 린트), G6, G1-G3(Trivy IaC). `sast.yml`은 IaC와 시크릿 범위이며 저장소에 애플리케이션 소스가 없다고 설명([`sast.yml:1-9`](../.github/workflows/sast.yml#L1-L9))하지만 실행 가능한 Python이 있음: [`scripts/agent/operations_agent.py`](../scripts/agent/operations_agent.py)(operations agent)와 배포되는 Airflow DAG [`gitops/charts/beluga-data/files/dags/iceberg_maintenance.py`](../gitops/charts/beluga-data/files/dags/iceberg_maintenance.py). 현재 커버리지: 에이전트에 한해 `py_compile`과 정책/경계 테스트([`operations-agent-security.yml:42-44`](../.github/workflows/operations-agent-security.yml#L42-L44)); DAG는 이미지 태그 불변성 검사([`check-image-tag-immutability.py:217-219`](../scripts/ci/check-image-tag-immutability.py#L217-L219))와 Trivy 시크릿 스캔뿐. 둘 다 Python 정적 분석기(bandit, ruff, semgrep 등)는 실행되지 않음 | IaC/셸은 충족; Python 코드에 대한 코드 수준 SAST는 **공백** |
| 의존성 검사 | G15, G16, G17, G18. 고정, 해시, 라이선스를 검사함. **어떤 의존성에 대해서도 알려진 취약점(CVE) 스캔 없음** | **공백**(고정은 있음, 취약점은 없음) |
| 컨테이너/이미지 검사 | 불변 태그와 digest 래칫(G15). **CI에 이미지 CVE 스캔 없음**: `sast.yml`이 이미지 스캔은 해당 없음이라고 명시([`sast.yml:1-9`](../.github/workflows/sast.yml#L1-L9)); `scripts/generate-sbom.sh`는 라이브 클러스터를 수동 스캔([`generate-sbom.sh:1-13`](../scripts/generate-sbom.sh#L1-L13), [`RELEASING.md:57-59`](../RELEASING.md#L57-L59)) | **공백** |
| 매니페스트/구성 검사 | G1-G3, G6, G7, G8, G9, G10, G11, G12 | 충족(래칫이 알려진 부채를 동결) |
| 인증/인가 회귀 테스트 | 정적: G11, G12, G13, G14. 라이브 클러스터 테스트 `tests/06`, `07`, `09`, `10`은 있으나 클러스터가 필요한 `make test`에서만 실행([`Makefile:32-33`](../Makefile#L32-L33), [`tests/run-all.sh:19-23`](../tests/run-all.sh#L19-L23)); CI나 릴리스 게이트에서는 실행 안 됨([`docs/security-control-evidence-map.md:26`](security-control-evidence-map-ko.md#L26) C04 행: tests 08, 16은 `make test`에서만, 라이브 전용) | 정적은 충족; **라이브는 릴리스 검증에 없음** |
| TLS 회귀 테스트 | G8, G9, G12(정적); `tests/10-tls-identity-boundary.sh`는 라이브 전용 | 부분 |
| 네트워크 회귀 테스트 | G7, G10, 네임스페이스별 렌더 테스트 `tests/test_*_netpol.py`(정적); `tests/08`, `tests/09`, `tests/16`, `tests/39`-`tests/46`은 라이브 전용(`governance` 라이브 스크립트 없음) | 부분 |
| 시크릿 취급 회귀 테스트 | G4, G11, G16(SHA 고정 액션); 로테이션/외부 시크릿 저장소 검증기 없음([`security-control-evidence-map.md:29`](security-control-evidence-map-ko.md#L29)) | 부분 |
| 데이터 접근 회귀 테스트 | G13, G14(정적); `tests/07`, `tests/09`는 라이브 전용 | 부분 |
| 심각도 임계값 | CRITICAL 차단(G1, G4); HIGH는 동결 baseline 대비 신규/stale(G3) 또는 시크릿 스캔(G4)에서만 차단; MEDIUM/LOW 미스캔 | 워크플로 설정에 암묵적으로 존재, 이 문서 전까지 **정책으로 문서화되지 않음** |
| 조치 목표 | 저장소에 없음. 외부 제보자에 대한 "5영업일 내 접수 확인"만 존재([`SECURITY.md:31-35`](../SECURITY.md#L31-L35)) | **공백** |
| 예외/만료 처리 | 예외는 baseline과 ignore 파일로 존재(5절); 게이트 예외 파일(5절)에는 만료가 없고, 그중 승인자(`approved_by`)는 `license_change_reviews`만 요구([`check-license-change.py:63`](../scripts/ci/check-license-change.py#L63)). 별도 메커니즘이 승인자와 만료를 강제함: 릴리스 QA 리포트 생성기는 waived 체크와 accepted 발견에 `approved_by`, `rationale`, 범위(리포트 이름+커밋), `expires_on`을 요구하고 만료되면 리포트가 READY가 아님([`generate_release_qa_report.py:106-114`](../scripts/generate_release_qa_report.py#L106-L114), [`:150-167`](../scripts/generate_release_qa_report.py#L150-L167)). 수동 생성 리포트이며 `release.yml`이나 `make validate` 게이트에 연결되어 있지 않음(회귀 테스트만 실행, [`Makefile:93-94`](../Makefile#L93-L94); [`RELEASING.md:22-23`](../RELEASING.md#L22-L23)는 사람이 생성·검토하도록 안내) | **공백**: 게이트 예외(Trivy ignore, baseline, allowlist)는 만료가 없고 라이선스 변경을 제외하면 승인자도 없음; QA 리포트 메커니즘은 릴리스 기록의 waiver/위험 수용을 다루지만 릴리스에서 강제되지 않으며 게이트 예외 파일을 관장하지 않음 |
| 릴리스 단위 보안 검증 증거 | 증거 번들에는 SBOM, 라이선스 인벤토리, 자산 인벤토리, NOTICE/LICENSE, manifest, 체크섬, 빌드 provenance와 (#31) 커밋을 게이트한 `sast.yml` 실행의 Trivy JSON 보고서(`trivy-critical.json`, `trivy-high.json`, `trivy-secrets.json`) 및 그 실행의 신원(`sast-identity.json`: 실행 id, 시도, head SHA, 워크플로)이 있음([`evidence_bundle.py:50-70`](../scripts/release/evidence_bundle.py#L50-L70), [`:145-237`](../scripts/release/evidence_bundle.py#L145-L237), [`release.yml:235-290`](../.github/workflows/release.yml#L235-L290)). `sast.yml`은 보고서를 90일 보존 아티팩트로 업로드하고([`sast.yml:160-169`](../.github/workflows/sast.yml#L160-L169), [`:211-218`](../.github/workflows/sast.yml#L211-L218)) gate가 검증한 실행 id로 내려받는다. 보고서가 없거나 남거나, Trivy JSON `SchemaVersion` 2가 아니거나, `sast.yml`에서 차단하는 심각도의 결과(CRITICAL 설정 오류, HIGH/CRITICAL 시크릿, G3 래칫이 거부하는 것)가 있거나, 다른 커밋을 가리키면 빌드와 오프라인 검증이 실패한다. 보존할 CVE 결과는 없음(2절 컨테이너 검사) | 릴리스 경로에 구현됨; 아직 입증되지 않음 — 다음 태그에서 첫 입증 |
| 필수 게이트 실패 시 승인된 예외 없이는 릴리스 차단 | G24가 `sast.yml` 성공 + lint + validate로 차단. 승인된 예외 경로는 PR에서 리뷰되는 baseline/ignore 수정뿐(릴리스 시점 예외 검사 없음) | 부분 |
| 개발 및 production-style 프로파일의 보안 구성 검사 | G6-G12는 기본 렌더와 일부 게이트에서 48/64GB 조합에 실행([`networkpolicy coverage COMBOS`](../scripts/ci/check-networkpolicy-coverage.py#L530-L533), [`sast.yml:77-106`](../.github/workflows/sast.yml#L77-L106)). 프로파일 개념이 없음; [`environment-profiles-ko.md`](environment-profiles-ko.md) 참조 | 프로파일별로는 **공백** |

용어 주의: `release.yml`은 SAST 실행을 "vulnerability scans"라고 부릅니다([`release.yml:1-3`](../.github/workflows/release.yml#L1-L3)).
실제로는 IaC 오설정 및 시크릿 스캔이며 CVE 스캔이 아닙니다. "릴리스가 취약점 스캔으로 차단된다"를 이미지/의존성 CVE가
포함된다는 뜻으로 읽어서는 안 됩니다.

---

## 3. 현재 필수인 것

| 수준 | 집합 | 의무의 근거 |
|---|---|---|
| 릴리스 차단(강제) | G24 자체: `main` 계보, 정확한 커밋에 대한 `sast.yml` 잡 `trivy-config` + `trivy-secrets` 성공, `make lint`, `make validate` | [`release.yml:77-169`](../.github/workflows/release.yml#L77-L169) |
| 머지 차단(강제, GitHub 설정) | `independent-review`만(라이브 설정; 절차적, 쓰기 권한자는 누구나 게시 가능) | 위 라이브 `gh api` 결과; [`AGENTS.md:35`](../AGENTS.md#L35)는 check를 required로 지정하는 것이 오너 몫이라고 명시 |
| CI에서 차단하나 머지 필수 아님 | `ci.yml` 잡, `sast.yml`, `supply-chain.yml`, `docs-check.yml`, `operations-agent-security.yml`은 PR 체크를 실패시키지만 required 목록에는 없음 | 라이브 설정 |
| 릴리스에서 강제되지 않음 | `supply-chain.yml`(SHA 고정 액션, Dependabot/`VERSIONS.md` 존재, 워크플로 수준 부동 태그 grep), `docs-check.yml`, `operations-agent-security.yml`, `ci.yml` 실행 자체. 릴리스 게이트가 확인하는 것은 `main` 상의 커밋, 정확한 커밋의 `sast.yml` 잡 `trivy-config`/`trivy-secrets`, 그리고 `make lint`/`make validate` 재실행뿐 | [`release.yml:77-169`](../.github/workflows/release.yml#L77-L169), [`verify_required_checks.py:22-23`](../scripts/release/verify_required_checks.py#L22-L23). 릴리스 강제 경로: G5는 별도의 `make lint` 단계([`Makefile:41-48`](../Makefile#L41-L48), [`release.yml:162-163`](../.github/workflows/release.yml#L162-L163)); G6-G15, G18-G20, G22는 `make validate` 단계([`Makefile:50-124`](../Makefile#L50-L124), [`release.yml:165-169`](../.github/workflows/release.yml#L165-L169)); G1-G4는 `sast.yml` 체크(잡 `trivy-config`, `trivy-secrets`; G2는 #117 이후 `exit-code: 1`로 차단, [`sast.yml:132-143`](../.github/workflows/sast.yml#L132-L143))로, #31부터는 그 실행의 번들 보고서로 한 번 더; G16의 액션 SHA 고정, G17, G21, G23은 아님 |

관찰(해결됨, D-MONO-2): `ci.yml`과 `release.yml`은 정책 컴파일러 seam용 beluga-manager를 서로 다른 고정 SHA
(`a63db0b...` 대 `406663a...`)로 체크아웃해 PR이 통과한 seam 게이트와 릴리스가 재실행하는 게이트가 달랐습니다.
이제 둘 다 같은 트리의 `manager/`에서 컴파일러를 실행하므로 두 게이트는 동일합니다. 위 줄 참조는 이 변경 이전 기준입니다.

---

## 4. 수용 기준 대비 공백

| 수용 기준 | 상태 | 이유 |
|---|---|---|
| 필수 보안 검사가 정의되고 자동화됨 | **부분** | 자동화: 예(1절). 필수로서의 정의: G24와 단일 required status를 통해 암묵적으로만; 이 문서가 첫 서면 인벤토리. CI 잡의 머지 시점 강제는 저장소에 없는 GitHub 설정에 의존 |
| Critical/high 발견에 명시적 릴리스 차단 정책 또는 승인된 예외가 있음 | **부분** | CRITICAL(IaC, 시크릿)과 HIGH(시크릿; IaC는 래칫)가 차단. 예외는 기록됨(CRITICAL 경로 한정 ignore 1건, HIGH baseline 9건)이나 해당 게이트 파일에는 만료와 승인자 필드 없음(라이선스 변경 저장소는 `approved_by` 요구; 수동 릴리스 QA 리포트는 수용된 발견에 승인자와 만료를 요구하나 릴리스 게이트가 강제하지 않음). **CVE 스캔이 없어 차단할 CVE 발견 자체가 존재하지 않음** |
| 보안 회귀 테스트가 릴리스 검증에서 실행됨 | **부분** | 정적 렌더 기반 회귀 게이트는 릴리스 게이트의 `make validate`로 실행. 라이브 클러스터 보안 테스트(06-10, 16)는 아님 |
| 보안 결과가 릴리스 증거로 보존됨 | **구현됐고 `v0.3.0` 릴리스(2026-12-28)로 입증됨** | `sast.yml`이 세 Trivy 스캔을 모두 JSON으로 쓰고 업로드(90일 아티팩트, [`sast.yml:153-169`](../.github/workflows/sast.yml#L153-L169), [`:207-218`](../.github/workflows/sast.yml#L207-L218)); 릴리스 게이트가 검증한 바로 그 실행의 보고서를 내려받고([`release.yml:84-151`](../.github/workflows/release.yml#L84-L151)) 체크섬·증명이 붙은 번들이 실행 신원과 함께 담으며 `verify`가 다시 검사([`evidence_bundle.py:145-237`](../scripts/release/evidence_bundle.py#L145-L237)). `v0.3.0` 릴리스 실행 [52199029468](https://github.com/dasomel/beluga/actions/runs/52199029468)이 첫 실제 사용이다. `sast.yml` 실행이 90일 아티팩트 보존 기간보다 오래된 커밋은 SAST를 재실행하기 전까지 릴리스할 수 없다([`RELEASING-ko.md`](../RELEASING-ko.md) 6단계). CVE 스캔이 없으므로 CVE 결과는 해당 없음 |
| 예외 상태와 만료가 감사 가능함 | **부분** | 중앙 등록부가 있고 기계적으로 검사됨: [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml)이 보안 기준선의 N/A와 예외 각각(#125 `T-017`)을 kind, 소유자, 소유자 출처, 만료 또는 재검토 트리거, 증거, 상태와 함께 담고, G27이 필드 누락, 지난 `expires_on`, 없는 증거 경로, [`security-exceptions-ko.md`](security-exceptions-ko.md)의 낡은 요약 표, Kafka 리스너 baseline의 `review_by`와 어긋난 SE-014 날짜에 실패함. 여전히 부분: 확인된 날짜는 없고 확인된 소유자는 SE-015 하나뿐이며, 예외 5개는 날짜 대신 `expiry: pending-owner-decision`을 가지고, 열린 예외 SE-009와 SE-015에는 시간 제한이 전혀 기록되지 않았으며(`expiry: none-recorded`), 아래 다른 게이트 예외 파일에는 여전히 만료 필드가 없고, 릴리스 QA 리포트는 자체 waiver/위험 수용에만 만료를 강제하며 릴리스 게이트가 아님; 증거 맵 C18 "Time-bounded exceptions register"는 `partial`([`security-control-evidence-map.md:40`](security-control-evidence-map-ko.md#L40)) |

추가 발견: Dependabot 보안 업데이트는 활성이다(2026-12-25 `gh api` 조회. 2026-12-14에는 `disabled`). Dependabot 버전 업데이트는
`github-actions`, `pip`, `/manager`의 `npm`, Dockerfile 네 개의 `docker` 베이스 이미지만 다루며(G17, [`dependabot.yml:7-85`](../.github/dependabot.yml#L7-L85); `images/dbt/Dockerfile`은 항목 없음)
`VERSIONS.md`의 차트/이미지 버전은 다루지 않으므로 그 버전들에 대한 자동 의존성 취약점 신호가 없습니다. SAST는 cancel-in-progress
([`sast.yml:10-12`](../.github/workflows/sast.yml#L10-L12))라 재실행 전까지 릴리스 게이트가 실패할 수 있습니다
([`RELEASING.md:43-46`](../RELEASING.md#L43-L46)).

---

## 5. 현존하는 예외 및 만료 메커니즘

| 예외 저장소 | 범위 | 기록 필드 | 만료/승인자 | 증가 방지 |
|---|---|---|---|---|
| [`.trivyignore.yaml:6-20`](../.trivyignore.yaml#L6-L20) | `KSV-0041`, `beluga-platform/templates/apisix-gateway.yaml`만 | id, path, statement | 없음 | 경로 한정; 그 외는 수동 리뷰 |
| [`scripts/ci/trivy-high-baseline.yaml`](../scripts/ci/trivy-high-baseline.yaml) | 없음(빈 baseline, #117 종결) | rule, chart, kind, namespace, name, container, reason | 없음 | 코드 내 동결 digest; 신규/stale 항목은 실패([`check-trivy-high-ratchet.py:23`](../scripts/ci/check-trivy-high-ratchet.py#L23)) |
| [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml) | default-deny 없는 2개 네임스페이스(orchestration·analytics·database·streaming 제거, #125 T-015) | namespace, reason, issue | 없음 | stale 항목 실패; 신규 미커버 네임스페이스 실패 |
| [`check-kafka-listener-security.py:16-36`](../scripts/ci/check-kafka-listener-security.py#L16-L36) | 리스너 2개, issue #6 | attributes, reason, issue, owner, review_by | `review_by` 2027-03-31, 지나면 게이트 실패(D-KTLS-3, [`check-kafka-listener-security.py:58-63`](../scripts/ci/check-kafka-listener-security.py#L58-L63)) | 정확한 속성 동결 |
| [`identity-bootstrap-baseline.yaml`](../scripts/ci/identity-bootstrap-baseline.yaml) | ROPC/인라인 시크릿 발견 | id, reason, issue | 없음 | 스키마 오류 실패 |
| [`image-digest-baseline.yaml`](../scripts/ci/image-digest-baseline.yaml) | 태그만 고정된 이미지 | repository, reason(#103) | 없음 | 목록은 줄어들기만 가능; `BASELINE_CEILING = 0`(D-UPS-10 이후 비어 있음: 태그만 있던 저장소 18개 모두 digest 고정)([`check-pin-enforcement.py:40`](../scripts/ci/check-pin-enforcement.py#L40)) |
| [`.github/image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt) | 부동 태그 예외 | 전체 이미지 참조 | 없음 | 항목을 `registry/path:tag`로 검증; fail-closed([`supply-chain.yml:63-97`](../.github/workflows/supply-chain.yml#L63-L97)) |
| [`check-upstream-artifacts.py:28`](../scripts/ci/check-upstream-artifacts.py#L28) | 미검증 설치 스크립트 allowlist | 항목, reason | 없음 | 리뷰에서 증가가 보임 |
| [`policies/license-policy.yaml:12`](../policies/license-policy.yaml#L12) | `license_change_reviews`(현재 비어 있음) | 컴포넌트, 신규 라이선스, 지명된 승인, 근거 | 승인자 필수(`approved_by`, [`check-license-change.py:63`](../scripts/ci/check-license-change.py#L63)); 만료 없음 | 정확 일치 필요 |
| [`external-endpoints-baseline.yaml`](../scripts/ci/external-endpoints-baseline.yaml) | 외부 호스트 인벤토리 | host, phase | 없음; 인벤토리는 승인이 아님 | 래칫 |
| [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) | 차단 CI 이그레스에서 제외된 잡(0개: `release.yml` 잡이 block으로 바뀐 뒤 비어 있음) | workflow, job, allow(`audit`/`missing`), reason, issue | 없음 | stale·중복 항목은 실패; reason 필수 |

`policies/`에는 취약점 예외 메커니즘이 없고(접근·라이선스·격리 정책과 보안 기준선 예외 등록부만 있으며 취약점 waiver는 없음) 이 게이트 예외 파일들에는 Kafka 리스너 baseline의 `review_by`를 빼면 만료 강제가 없습니다(그 외 만료는 수동 릴리스 QA 리포트 내부에서만 강제, 2절). 보안 기준선의 N/A 통제와 예외는 소유자, 만료 또는 재검토 트리거와 함께 [`security-exceptions-ko.md`](security-exceptions-ko.md)에 모여 있고 그 구조화된 원천 [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml)은 G27이 검사하며(지난 `expires_on`은 확인 여부와 무관하게 실패), 이 문서는 위 파일을 복사하지 않고 링크합니다. 오늘 "승인된 예외"란
위 파일 중 하나를 수정하는, head SHA에 `independent-review` 상태가 달린 리뷰된 PR을 뜻합니다.

---

## 6. 임계값과 조치 목표

### 6.1 기준선 (오너 채택: 기존 high/critical 차단)

| 심각도 | 현재 릴리스/CI 동작 | 기준선 서술 |
|---|---|---|
| CRITICAL | 차단(IaC 설정 G1; 시크릿 G4) | 예외 없는 CRITICAL 발견이 있으면 릴리스 불가 |
| HIGH | 시크릿은 차단(G4); IaC는 동결 baseline에 없는 모든 발견을 차단(G3) | 신규 HIGH 발견이 있으면 릴리스 불가; 기존 HIGH 부채는 baseline 항목으로만 |
| MEDIUM / LOW | 스캔 안 함(Trivy는 CRITICAL과 HIGH만 실행) | 정책 없음 |

코드에서 따라오는 범위 한계: 이 임계값은 IaC 오설정과 시크릿에 적용됩니다. 스캔하지 않는 이미지/의존성 취약점에는 적용되지 않습니다.

### 6.2 Proposed (오너 승인 필요; 이 수치들은 저장소에 근거 없음)

| 항목 | 제안 | 근거 |
|---|---|---|
| 조치 목표, CRITICAL | 탐지 후 7일 이내 수정 또는 승인된 예외 | 일반 관행을 따름; 저장소에는 목표가 없음. **Owner decision** |
| 조치 목표, HIGH | 30일 이내 수정 또는 승인된 예외 | **Owner decision** |
| 조치 목표, MEDIUM | 90일, 비차단 | **Owner decision** |
| 예외 만료 | 만료 필수, CRITICAL 최대 30일, HIGH 최대 90일, 갱신은 새 지명 승인 필요 | "만료 감사 가능" 공백 해소 |
| 예외 등록부 | 버전 관리되는 단일 파일(예: `policies/security-exceptions.yaml`)에 id, scope, severity, reason, issue, approver, approved-on, expires-on; 검사기가 만료/불완전 항목을 실패시키고 `make validate`와 릴리스 게이트에서 실행; 기존 baseline은 이 등록부에 연결하거나 참조 | 일부 구현(#50, G27): 보안 기준선 등록부용 `policies/security-exceptions.yaml`이 있고 `make validate`에서(따라서 이를 실행하는 릴리스 게이트에서도) 만료·불완전 항목에 실패함; severity, approver, approved-on 필드와 확인된 날짜는 없고, 다른 baseline은 공급되지 않고 링크만 됨. 이 절의 만료 최대치는 적용되지 않음 |
| 이미지 CVE 게이트 | 렌더된 차트 이미지에 대한 HIGH/CRITICAL CVE 스캔(SBOM 단계가 이미 도출하는 렌더 이미지 목록에 Trivy 이미지 스캔)을 릴리스 게이트 잡으로 추가하고 결과를 증거 번들에 기록 | 가장 큰 기능적 공백 중 이미지 부분만 해소; 의존성 CVE 공백(CI/파드의 Python 패키지, 차트, 이미지가 아닌 `VERSIONS.md` 구성요소)은 별도 의존성 검사가 제안·승인되지 않는 한 **열려 있음**; CI 네트워크 접근과 신규 취약점 유예기간에 대한 오너 결정 필요 |
| 증거 | Trivy JSON 리포트(G2/G3 입력, G4, 신규 CVE 스캔)와 예외 등록부를 `SHA256SUMS`가 포함하는 번들 파일에 추가 | 결과 보존과 attestation 확보 |
| 라이브 보안 테스트 | `tests/06`-`10`, `16`을 일회용 클러스터에서 수동 또는 예약 릴리스 선행 조건으로 실행하고 출력을 번들에 첨부 | 상태 없는 러너에서는 실행 불가([`supply-chain.yml:1-7`](../.github/workflows/supply-chain.yml#L1-L7)가 SBOM에 대해 같은 점을 지적) |
| Required check | `ci.yml` validate, `sast.yml` 잡, `supply-chain.yml`을 `main`의 required status check로 지정 | GitHub 설정, 오너 작업 |

---

## 7. 필요한 오너 결정

1. 6.2절의 조치 목표와 예외 만료 최대값을 승인하거나 변경.
2. 릴리스 게이트에 이미지 CVE 스캔 추가 승인(네트워크/러너 영향 포함)과 별도 의존성 CVE 검사 필요 여부 결정(해당 공백은 계속 열려 있음).
3. CI 잡을 `main`의 required status check로 지정할지, `enforce_admins`를 false로 둘지 결정.
4. Dependabot 보안 업데이트는 활성화됨(2026-12-25). 남은 결정: Dependabot이 `images/dbt/Dockerfile`, `VERSIONS.md`의 차트/이미지 버전도 다루게 할지(현재는 `github-actions`, `pip`, `/manager`의 `npm`, Dockerfile 디렉터리 네 곳을 다룸, G17).
5. 라이브 클러스터 보안 테스트를 릴리스 선행 조건으로 할지, 누가 실행할지 결정.
6. ~~`ci.yml`과 `release.yml`이 사용하는 beluga-manager pin 정렬~~ — D-MONO-2로 해결: pin이 없고 둘 다 `manager/`를 사용.

# 보안 통제-증적 매핑

[English](security-control-evidence-map.md) | 한국어

보안 통제 영역을 이를 검증하는 스크립트/테스트/워크플로, 실행하는 Make 타깃, 남기는 증적에 대응시킨 저장소 기반 정적 매핑입니다. [Issue #50](https://github.com/dasomel/beluga/issues/50)("보안 기준선 및 통제-증적 매핑 정의")의 범위가 제한된 첫 슬라이스이며 전체 기준선이 아닙니다.

> [!IMPORTANT]
> **이 맵이 결정하지 않는 것.** 통제 소유자를 지정하지 않고, 배포 프로파일별 필수 통제를 선언하지 않으며, 목표·예외·만료일을 정하지 않습니다. 이는 #50에서 아직 열려 있는 사람의 결정입니다. 상태는 이 저장소에 자동 검증기가 있는지만 나타내며 컴플라이언스 주장이 **아닙니다**. 대부분의 검증기는 라이브 동작이 아닌 렌더/선언 상태를 검사합니다.

## 상태 의미

- `implemented`: 자동 검증기가 있고 CI에서 정적 수준으로 실행됩니다. 런타임 동작은 여전히 증명되지 않습니다.
- `partial`: 검증기가 영역의 일부만 다루거나, CI에서 실행되지 않는 라이브 클러스터 테스트만 있습니다.
- `gap`: 이 저장소에 자동 검증기가 없습니다.

현재 implemented 5, partial 17, gap 2.

## 통제

<!-- controls:start -->
| ID | 영역 | 검증 스크립트/테스트 | Make | 증적 산출물/생성 위치 | 상태 |
|---|---|---|---|---|---|
| C01 | 신원 부트스트랩 및 평문 엔드포인트 | `scripts/ci/check-identity-bootstrap-ropc.py` `scripts/ci/check-gateway-sso.py` `tests/11-identity-plaintext-preflight.sh` | `validate` | `make validate` CI 로그의 게이트 출력 및 정적 테스트 11(테스트 11은 `make test`에서도 실행); tests/10-tls-identity-boundary.sh는 `make test`에서만 실행되며 라이브 클러스터 필요, 저장 산출물 없음, 따라서 verifier로 인용하지 않음 | partial |
| C02 | 접근 통제(기본 거부, 정책 컴파일 Seam) | `tests/06-authz-defaults.sh` `tests/07-trino-authz-live.sh` `tests/09-seaweedfs-authz-live.sh` `tests/14-policy-compiler-seam.sh` `tests/15-lakekeeper-authz-render.sh` | `test` | 테스트 출력만 존재(정적 14/15는 `make validate`에서도 실행되어 해당 CI 로그에 남음, 06/07/09는 라이브 클러스터 전용) | partial |
| C03 | TLS 및 인증서 | `scripts/ci/check-certificate-inventory.py` `scripts/ci/check-kafka-listener-security.py` | `validate` | 게이트의 인증서 인벤토리 JSON 표준출력과 릴리스 증거 번들의 `certificate-inventory.{json,md}`(선언 상태 전용); cert-manager·CNPG·Strimzi 인증서의 라이브 만료는 릴리스 사전 점검의 `scripts/release/certificate_check.py`가 검사; 갱신·무효 인증서 동작 검증기 없음 | partial |
| C04 | 네트워크 분리 | `scripts/ci/check-networkpolicy-coverage.py` | `validate` | CI 로그의 커버리지 래칫; tests/08-apisix-admin-restrict.sh, tests/16-lakehouse-netpol.sh, tests/39-orchestration-netpol.sh, tests/40-analytics-netpol.sh, tests/41-database-netpol.sh, tests/42-streaming-netpol.sh, tests/43-cert-manager-netpol.sh, tests/44-argocd-netpol.sh, tests/45-iam-netpol.sh, tests/46-platform-system-netpol.sh, tests/47-storage-netpol.sh(모두 집행 검증)는 `make test`에서만 실행되는 라이브 클러스터 전용 검증이며 verifier로 인용하지 않음 | partial |
| C05 | 워크로드 런타임 하드닝(Pod 보안 태세) | `scripts/ci/check-k8s-security-baseline.py` `tests/15-k8s-security-baseline-inventory.py` | `validate` | 렌더 기준선 인벤토리(Makefile이 출력 폐기)와 그 오프라인 단위 테스트, 둘 다 `make validate` CI 로그; 네임스페이스 Pod Security 라벨은 audit/warn뿐이며(#125 T-010 1단계) 아직 enforce하는 네임스페이스는 없음; 라이브 admission 경고는 수집하지 않음 | partial |
| C06 | 게이트웨이 요청 제한(속도, 본문 크기) | `scripts/ci/check-apisix-route-rate-limit.py` `scripts/ci/check-apisix-request-size-limit.py` | `validate` | CI 로그의 정적 렌더 래칫; 런타임 집행은 검증되지 않음 | implemented |
| C07 | 시크릿 취급 | `scripts/ci/check-identity-bootstrap-ropc.py` `scripts/ci/check-secret-argv.py` `.github/workflows/sast.yml` | `validate` | CI 로그의 인라인 시크릿 및 비밀 파생 로그 래칫(Python AST·셸 토큰 기반 제한적 taint: print·스트림 쓰기·logging·echo/printf·cat here-string; #386/#389); sast.yml Actions 실행의 Trivy 시크릿 스캔 결과. 회전·외부 시크릿 저장소 검증기 없음 나열된 인자 형태(ldap `-w`, curl `-u`/`-H`/`-d`, `sed`, `--password`, `--from-literal`, `$(SECRET)`)에 시크릿 변수가 없는지 보는 줄 단위 검사(SeaweedFS init 컨테이너 예외 1건 기록, 보지 못하는 범위 명시, #3) | partial |
| C08 | 데이터 보호(스키마 표준) | `scripts/ci/check-data-standards.py` `scripts/ci/check-column-lineage-sensitivity.py` `tests/test_column_lineage_impact.py` | `validate` | CI 로그의 게이트 출력; 데이터 분류는 정적으로만 검사(레지스트리와 `resources.yaml` 대조 D-PII-1, 선언형 계보 위 PII 전파 D-PII-3, 정적 lineage 보고서 위 컬럼 단위 전파 #88로 모든 미해석 경로는 검토된 허용 목록(`statement_sha256`으로 정확한 문장에 고정)에 없으면 fail-closed, 낡거나 빈 보고서도 실패); 저장 시 암호화 검증기 없음 | partial |
| C09 | 백업 및 복구 | `scripts/ci/check-postgres-backup-config.py`, `scripts/ci/check-seaweedfs-volume-limits.py`, `scripts/ci/check-seaweedfs-fsync.py` | `validate` | CI 로그의 정적 백업 설정·SeaweedFS 볼륨 한도·Flink fsync 접두사 검사; 복구 훈련과 전원 차단 내구성은 검증되지 않음 | partial |
| C10 | 로깅 및 감사 추적 | `scripts/ci/check-audit-logging-controls.py` `scripts/ci/check-apisix-access-log.py` `tests/test_audit_logging_controls.py` | `validate` | `make validate` CI 로그의 게이트 출력(#44): 렌더된 OPA 설정이 `decision_logs.console: true`를 유지하고 `--config-file`로 로드되며 `decision_logs` 인자로 덮어쓰이지 않음; keycloak-clients reconcile(`ast`로 파싱)이 realm `beluga`의 사용자 이벤트(만료 2592000초)와 관리자 이벤트를 계속 켜고 관리자 이벤트 details는 켜지 않으며, 그 스크립트의 어떤 쓰기도 이벤트 플래그를 False로 두지 않음(다른 Job, 콘솔, Admin API 변경은 라이브 테스트로만 확인); k3s API 감사(D2), PostgreSQL 연결/문장 로깅과 pgaudit(D3), Trino 이벤트 리스너(D4)는 실패가 아닌 INFO 공백으로 출력. tests/51-audit-logging-live.sh(`BEGIN READ ONLY` 안의 realm 행 조회; 합성 OPA 프로브 결정 1건의 decision_id가 결정 로그에 나타나야 함)는 `make test`에서만 실행되고 라이브 클러스터 전용이라 검증기로 인용하지 않음. partial: 기록은 Keycloak DB(이벤트는 30일 후 만료)와 OPA 컨테이너 stdout에만 있고 중앙 로그 저장소·보존 정책이 없음(D1, D4); master realm 이벤트는 꺼짐(D5/D6); docs/privileged-access-logging-ko.md. 또한(#9) `check-apisix-access-log.py`는 렌더된 게이트웨이 액세스 로그 형식에 쿼리 문자열이나 자격증명 헤더가 들어가면 실패 | partial |
| C11 | 취약점 관리 | `scripts/ci/check-trivy-high-ratchet.py` `.github/workflows/sast.yml` | none | sast.yml이 90일 아티팩트로 올린 Trivy JSON 보고서; 릴리스 번들이 검증된 실행의 보고서를 담고 `make release-evidence-verify`가 다시 검사(#31); 래칫 자체는 어떤 Make 타깃에서도 실행되지 않음; CVE 스캔 없음 | partial |
| C12 | 공급망 고정(이미지, 차트, 의존성, 업스트림 아티팩트) | `scripts/ci/check-pin-enforcement.py` `scripts/ci/check-image-tag-immutability.py` `scripts/ci/check-upstream-artifacts.py` `tests/test_dockerfile_verified_downloads.py` `scripts/ci/check-runtime-pylocks.py` `scripts/ci/check-dependency-integrity.py` `scripts/ci/check-version-consistency.py` `tests/test_pin_base_ref.py` `tests/test_image_digest_lock.py` `tests/test_dockerfile_base_lock.py` `tests/test_bootstrap_image_lock.py` `tests/test_build_override_lock.py` `tests/test_content_lock_escapes.py` `tests/test_image_lock_followups.py` `tests/test_helm_override_lock.py` `.github/workflows/supply-chain.yml` | `validate` | CI 로그의 게이트 출력; scripts/ci/*-baseline.yaml 및 configs/upstream-artifacts.sha256 기준선; 배포 이미지 digest는 VERSIONS.md 고정과 같아야 하고(D-UPS-15), 모든 Dockerfile 베이스(FROM, COPY --from, RUN --mount from)는 VERSIONS.md의 Dockerfile별 기록과 같아야 하며 잠금이 렌더하지 않는 Application 형태(sourceHydrator, 원격 차트, ApplicationSet)는 거부(D-UPS-16); scripts/·csp/ 부트스트랩 텍스트와 tests/ 라이브 테스트 점검 파드의 모든 이미지(D-UPS-18; printf --overrides 자리표시자 해석; kubectl --image, kubectl/kustomize set image 쌍, *IMAGE* 기본값, heredoc, 런타임 명령, base64 Secret 값, Kustomize images 항목, JSON 6902 패치 파일, kustomization의 모든 패치 파일을 포함한 오버레이; replacements 등 따라가지 않는 Kustomize 필드는 거부)는 VERSIONS.md의 파일별 기록과 같아야 하고, 잠긴 업스트림 아티팩트마다 scripts/ci/bootstrap-upstream-images.yaml에 그 SHA-256에 묶인 이미지 인벤토리가 있어야 함(D-UPS-17); 저장소 빌드 호출(셸·Makefile --build-arg, 워크플로 build-args, Compose build.args)은 FROM이 확장하는 ARG를 고정된 기본값으로만 넘길 수 있고 Dockerfile로 파싱되는 모든 파일은 이름과 관계없이 베이스 잠금을 받고 스캔하는 셸·Makefile·YAML의 Dockerfile 형태 인라인 FROM 줄은 fail closed; 탐지는 # escape= 지시문을 따르고 UTF-8이 아닌 파일과 상한 초과 파일을 덮으며(첫 명령이 4 MiB 상한 뒤면 fail closed) Git이 추적하거나 무시하지 않는 모든 파일을 스캔하므로 Git이 무시하는 경로만 건너뛰고 CI에서 나열할 수 없는 루트는 실패(D-UPS-19; 휴리스틱 오탐은 fail closed이며 공개: "From scratch" 같은 Markdown 문단, "FROM t"로 시작하는 파일, heredoc·블록 스칼라 줄에 홀로 있는 SQL FROM); kubectl patch 본문, scripts/·csp/ 아래 Python, 로컬 Kustomize resources/bases도 같은 파일별 기록을 따르고 이미지 변수는 환경 변수로 재정의할 수 없으며(${X:-기본값}·조건부·나중 대입 불가) JSON 6902 copy/move, 읽을 수 없는 패치 본문, 서브모듈, 서드파티 # syntax= 프런트엔드, 너무 긴 줄은 fail closed(D-UPS-20); 인식된 모든 빌드의 Dockerfile(-f/file:/dockerfile:/액션 containerfiles 또는 <context>/Dockerfile)은 베이스 잠금이 스캔하는 파일로 해석돼야 하며(stdin·변수·원격·스캔 안 되는 출처는 fail closed) 빌드 컨텍스트·BUILDKIT_SYNTAX·--build-arg-file·dockerfile_inline·bake는 fail closed, 저장소 Dockerfile의 ONBUILD는 실패(D-UPS-18; 베이스 이미지 안의 ONBUILD, 저장소 밖 빌드, 실행 시 조립한 Dockerfile, 파서가 인식하지 못하는 빌드 호출은 덮지 않음); 스캔하는 셸·Makefile·Python 텍스트의 helm install/upgrade/template 값 재정의(이미지 키의 --set·--set-string·--set-literal과 저장소 values 파일)는 이미지를 기록된 repo:tag@sha256으로만 정할 수 있고, 이미지 키의 --set-file/--set-json, --post-renderer, reuse 플래그, stdin·URL·변수 values 파일(후보 파일을 스캔하는 scripts/ci/helm-values-exceptions.yaml의 정확한 줄 검토 예외 제외; 낡은 항목은 실패), 풀 수 없는 인자 이어 붙이기, 파서가 읽을 수 없는 셸 문자열 속 helm 재정의 명령은 fail closed(D-UPS-25); 업스트림 아티팩트 안의 배포되는 태그만 있는 이미지 29개(나열 31개 중 2개는 Barman 오버레이가 대체)는 인벤토리만 있고 고정 안 됨(소유자 결정 D9); 이미지 바이트는 가져오지 않음 | implemented |
| C13 | 라이선스 및 고지 준수 | `scripts/ci/check-license-policy.py` `scripts/ci/check-license-change.py` `scripts/ci/check-notice-consistency.py` `tests/test_release_license_inventory.py` `scripts/ci/check-image-source-manifests.py` `tests/test_image_source_manifests.py` | `validate` | CI 로그의 게이트 출력; 릴리스 번들의 release-license-inventory.{json,md} | implemented |
| C14 | 릴리스 증적(SBOM, 출처 증명, 체크섬) | `scripts/release/evidence_bundle.py` `.github/workflows/release.yml` | `release-evidence` `release-evidence-verify` | 회귀 테스트 tests/test_release_evidence.py는 `make validate`에서 실행; 릴리스 워크플로가 SHA256SUMS를 포함한 모든 번들 파일의 출처 증명과 함께 생성하는 번들(sbom.cdx.json, 라이선스 인벤토리, 검증된 sast.yml 실행의 Trivy 보고서와 신원(#31), manifest.json, SHA256SUMS); SBOM은 의존성 잠금 파일과 VERSIONS.md 이미지 고정을 SHA-256으로 묶고 verify가 체크아웃에서 다시 계산(D-UPS-27, #103); 보안 통제 섹션 및 통제 상태 게이트 없음 | partial |
| C15 | 플랫폼 자산 인벤토리 | `scripts/ci/check-platform-asset-inventory.py` | `validate` | CI 로그의 docs/platform-asset-inventory.md 드리프트 검사와 policies/asset-lifecycle.yaml 누락·낡음·EOL 초과 검사; 선언 상태와 레지스터 as_of 날짜에 읽은 업스트림 문구이며 라이브 상태는 아님 | implemented |
| C16 | 운영 에이전트 실행 경계 | `tests/13-operations-agent-security.py` `.github/workflows/operations-agent-security.yml` | `test-agent` | operations-agent-security.yml Actions 실행의 테스트 출력과 생성된 계획 | implemented |
| C17 | 사고 대응 | none | none | 없음 | gap |
| C18 | 기간 제한 예외 등록부 | `scripts/ci/check-security-exceptions.py` `tests/test_security_exceptions.py` | `validate` | `make validate` CI 로그의 게이트 출력. policies/security-exceptions.yaml(#50)이 docs/security-exceptions-ko.md(#125 T-017)의 항목 15개와 생성되는 요약 표의 원천이며, 게이트는 필드 누락이나 kind와 맞지 않는 필드, 잘못되거나 중복된 ID, 잘못된 날짜, 오늘보다 이른 `expires_on`(확인 여부와 무관), 없거나 안전하지 않은 증거 경로, 낡은 요약 표, 어느 한 언어의 SE 제목 누락, Kafka 리스너 게이트의 review_by와 다른 SE-014 날짜에 실패. 부분: 사실이 아니라 형식을 검사하며, 확인된 날짜는 없고 확인된 소유자는 SE-015 하나뿐이며, 예외 5개는 날짜 대신 `expiry: pending-owner-decision`을 가지고, 열린 예외 SE-009와 SE-015에는 시간 제한이 전혀 없으며(`expiry: none-recorded`, 생성되는 집계 줄에 나열), 다른 게이트 예외 파일(security-gates-ko.md 5절)에는 여전히 만료 필드가 없음 | partial |
| C19 | 통제 증적에 기반한 릴리스 준비 게이트 | none | none | 없음; 릴리스 게이트는 Trivy 실행, lint, validate만 확인 | gap |
| C20 | 외부 네트워크 의존성 인벤토리(배포 경계) | `scripts/ci/check-external-endpoints.py` `tests/test_external_endpoints.py` | `validate` | CI 로그의 게이트 출력; docs/external-dependencies-ko.md와 scripts/ci/external-endpoints-baseline.yaml. 접근 호스트 인벤토리와 configs/time-sync/policy.yaml에서 도출한 URL 없는 NTP 엔드포인트(udp/123, `network_endpoints`, #45, 각각 문서 엔드포인트 표의 한 행과 셀 단위로 일치)만 해당; 이미지가 추가하는 시간 소스는 문서화만, 검사 안 함. 제한 프로파일 허용 목록, 데이터 레지던시 정책, 런타임 egress 강제는 없음 | partial |
| C21 | 스토리지/CDC 경보 및 SD RBAC | `scripts/ci/check-alerting-pipeline.py` | `validate` | CI 로그: 렌더 규칙/스크레이프·메트릭 이름·null 수신자·RBAC·규칙/인증/연결 음성 fixture 25개·네트워크 음성 fixture 32개; 호스트 시계 stub은 validate, 라이브 테스트 31/32는 별도 | partial |
| C22 | CI 빌드 이그레스 제한(D-CI-EGRESS-1, #103) | `scripts/ci/check-harden-runner-policy.py` `tests/test_harden_runner_policy.py` | `validate` | CI 로그의 게이트 출력; scripts/ci/harden-runner-baseline.yaml(비어 있음). 정적 형태 검사만 해당: 허용 목록은 정적으로 도출했고(release.yml: audit 릴리스 실행 두 건에서), 실행 시 차단은 각 잡의 Harden-Runner가 강제하며 해당 실행으로 처음 검증됨(release.yml: 다음 릴리스); 허용된 호스트와 root 스텝(`disable-sudo` 미설정)은 여전히 우회 경로. D-UPS-28: 같은 게이트가 `latest`를 포함하거나 버전이 없는 GitHub 호스티드 러너 라벨(`ubuntu-slim`)과 메이저 `N`·정확한 `N.N.N` 외의 `actions/setup-node` 버전을 거부; D10(소유자 승인 2026-12-14): block 모드 Node 잡 네 개는 Node를 정확히(`26.14.0`) 고정해야 하고 정확한 고정을 쓰는 block 모드 잡은 `release-assets.githubusercontent.com:443`을 허용해야 함(그 네 잡에만 추가); 고정 라벨 뒤의 호스티드 이미지는 여전히 갱신됨 | partial |
| C23 | 플랫폼 시간 동기화(D-TIME-1/2/3, #45) | `scripts/ci/check-time-sync.py` `tests/test_time_sync_policy.py` | `validate` | CI 로그의 게이트 출력; 승인 소스와 임계값은 configs/time-sync/policy.yaml(docs/time-synchronization-ko.md). 정적만 해당: 프로비저닝 배선이지 노드 동기화 상태가 아님; 라이브 큰 편차 점검은 `make test`의 tests/32-node-clock-sanity.sh; 노드별 오프셋 알림 없음 | partial |
| C24 | 침해된 의존성 격리(D-UPS-26, #103) | `scripts/ci/check-quarantine.py` `tests/test_quarantine.py` | `validate` | CI 로그의 게이트 출력; 검토된 목록 policies/quarantine.yaml(도입 시 비어 있음). 각 항목(업스트림 아티팩트, OCI 이미지, PyPI, npm, GitHub Action)은 고정된 입력이 정확히 일치하는 동안 게이트를 실패시킨다; 내장 자체 시험이 생태계마다 실제 고정값 하나를 격리해 실패를 확인한다. 침해를 스스로 찾지 않으며(항목은 사람이 추가, 절차는 RELEASING-ko.md), 전이 의존성은 스캔하는 잠금 파일이 나열하는 만큼만 다룬다 | partial |
<!-- controls:end -->

라이브 테스트가 있는 경우 `make test`(라이브 클러스터 E2E)를 표기하며 CI는 이를 실행하지 않습니다.

## 범위 제외 게이트 스크립트

모든 `scripts/ci/check-*.py`는 위에 매핑되거나 사유와 함께 여기에 나열되어야 합니다.

<!-- out-of-scope:start -->
| 스크립트 | 사유 |
|---|---|
| `scripts/ci/check-ci-stage-parity.py` | CI/Makefile/문서 정합성 점검이며 보안 통제 자체가 아님 |
| `scripts/ci/check-run-all-completeness.py` | tests/run-all.sh 테스트 러너 완전성 위생 점검 |
| `scripts/ci/check-release-verification-matrix.py` | 릴리스 검증 매트릭스 완전성과 invoked_by 사실성 점검(#23); 테스트 커버리지 추적성이며 보안 통제가 아님 |
| `scripts/ci/check-hook-revisions.py` | 렌더된 ArgoCD 훅 revision 누락·체크섬 민감도 검사(#404); 보안 통제가 아닌 배포 정합성 |
| `scripts/ci/check-rendered-shell-syntax.py` | 렌더된 Job의 셸 문법 정확성 점검이며 보안 속성이 아님 |
| `scripts/ci/check-manager-db.py` | Manager 감사 DB 배선의 렌더 계약 점검(ADR-0009 롤아웃 ③); 라이브 집행은 tests/23 |
| `scripts/ci/check-manager-github.py` | Manager GitHub writer와 읽기 전용(get) ArgoCD reader 배선의 렌더 계약 점검(ADR-0009 롤아웃 ④, D-MSSO-15/16); 라이브 집행은 tests/25 |
| `scripts/ci/check-api-contract-drift.py` | OpenAPI/등록형 JSON Schema 소스 계약의 파괴적 드리프트·버전 상향 점검(#78); 데이터 연동 거버넌스이며 보안 통제가 아님 |
| `scripts/ci/check-domain-api-compat.py` | Manager Domain API의 호환성을 깨는 변경을 기준 리비전과 비교해 점검(#251, manager ADR-0010); API 호환성이며 보안 통제가 아님 |
| `scripts/ci/check-data-contracts.py` | Flink DDL 또는 강제 dbt 모델 계약 대비 ODCS 데이터 계약 드리프트 점검(#91); 데이터 거버넌스이며 보안 통제가 아님 |
| `scripts/ci/check-source-onboarding.py` | 커넥터 설정 대비 shop CDC 소스 매니페스트 사전 점검(#71); 온보딩 거버넌스이며 보안 통제가 아님 |
| `scripts/ci/check-dbt-source-drift.py` | Flink 싱크 DDL 및 PostgreSQL 원천 대비 dbt 소스 컬럼/타입 드리프트 점검(#71, #91); 데이터 거버넌스이며 보안 통제가 아님 |
| `scripts/ci/check-column-lineage.py` | 정적 컬럼 수준 계보 보고서 최신성 점검(#88); 계보 메타데이터이며 보안 통제가 아님 |
| `scripts/ci/check-governance-report.py` | 데이터 표준 레지스트리와 계약에서 생성한 정적 거버넌스 보고서 최신성 점검(#19 과제 2); 거버넌스 메타데이터이며 보안 통제가 아님 |
| `scripts/ci/check-dbt-project.py` | 합성 dbt 변환 빌드·Gold 차단 CI(#95); 데이터 변환 검증이며 보안 통제가 아님 |
| `scripts/ci/check-control-evidence-map.py` | 이 맵 자체를 검증하는 메타 게이트 |
| `scripts/ci/check-image-apk-coverage.py` | 빌드된 이미지가 필요하며 Debezium Connect 이미지 워크플로와 pin 워크플로가 실행합니다. 규칙은 C13에서 오프라인으로 시험합니다 |
<!-- out-of-scope:end -->

## 집행

`python3 scripts/ci/check-control-evidence-map.py`는 `make validate`에서 실행됩니다. 참조 파일이나 Make 타깃이 없거나, `check-*.py` 게이트가 매핑도 사유 있는 범위 제외도 아니거나, 상태가 잘못되었거나, 표에 헤더 행이 없거나 열 수가 틀리거나 ID가 중복되거나, 검증기 경로가 절대 경로이거나 저장소 밖을 가리키거나 심볼릭 링크이거나, `gap` 행이 검증기나 Make 타깃을 인용하거나 다른 행이 검증기를 인용하지 않거나, 스크립트·테스트 검증기를 해당 행이 주장한 모든 Make 타깃 레시피가 실행하지 않거나(행은 모든 스크립트·테스트 검증기를 실행하는 타깃만 주장해야 함; 선행 타깃, `$(MAKE)` 호출, `tests/run-all.sh`를 따라가며 백슬래시 줄 이음을 먼저 합친 뒤 `echo` 문자열과 후행 주석을 포함한 `#` 주석은 인정하지 않음; 워크플로 검증기는 존재 여부만 확인), [영문 문서](security-control-evidence-map.md)와 ID·검증기·Make 타깃·상태·범위 제외 목록이 어긋나면 실패(fail closed)합니다. 회귀 테스트: `tests/test_control_evidence_map.py`.

**한계.** 레시피 검사는 셸이나 Make 평가가 아닌 텍스트 검사입니다. `if false; then …; fi`, heredoc 본문, `tests/run-all.sh`의 `: bash …` 줄도 실행으로 간주되며, 다중 타깃 규칙, `$(VAR)` 선행 요건, `$(MAKE) -f`는 파싱하지 않으므로 이를 쓰는 Makefile 수정은 게이트를 명시적으로 실패(false FAIL)시킬 수 있고 맵에 반영해야 합니다.

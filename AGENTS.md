# Beluga

Vagrant 독립 K8s 클러스터 위의 풀스택 데이터 플랫폼. 작업과 관련된 문서만 열고, 무관한 플랫폼 문서를 미리 읽지 않는다.

변경 관리(Class A-D)와 에이전트 작업 원칙은 OpenForge 표준을 따른다: [change-management](https://github.com/dasomel/openforge/blob/main/docs/change-management.md), [agent-engineering](https://github.com/dasomel/openforge/blob/main/docs/agent-engineering.md), [model-agnostic-agent-instructions](https://github.com/dasomel/openforge/blob/main/docs/model-agnostic-agent-instructions.md), [user-centric-validation](https://github.com/dasomel/openforge/blob/main/docs/user-centric-validation.md). 로컬 Change Package 템플릿은 `templates/change/`.

`manager/`(TypeScript 컨트롤 플레인, npm workspaces)는 이 레포의 일부다. manager 작업은 `manager/AGENTS.md`를 먼저 읽고 `manager/`에서 `make verify`·`npm test`로 검증한다.

플랫폼 컴포넌트·버전·GitOps·클러스터 구성·게이트웨이/인증·라이브 플랫폼 변경 시 `.agents/skills/beluga-platform-change/SKILL.md`를 먼저 읽는다.

## 원천 문서

- 설계서 [docs/superpowers/specs/2026-08-09-beluga-data-platform-design.md](docs/superpowers/specs/2026-08-09-beluga-data-platform-design.md), 구현 계획서 [docs/superpowers/plans/2026-08-10-beluga-implementation-plan.md](docs/superpowers/plans/2026-08-10-beluga-implementation-plan.md)
- 컴포넌트 이미지/차트 버전의 단일 원천은 [VERSIONS.md](VERSIONS.md) (라이선스 열이 배포 컴포넌트별 라이선스의 원천)
- 클러스터 환경 변수 [configs/cluster.env](configs/cluster.env), 실수 기록(manager 결함 포함, manager에는 별도 로그 없음) [docs/mistakes-log.md](docs/mistakes-log.md)
- 구성 원천·특권 접근·포트폴리오 매트릭스(소유권/OSS 경계, [ADR-0003](docs/adr/0003-beluga-data-platform-plane.md))·핵심 인터페이스·자산 인벤토리는 `docs/` 아래 각 `*-inventory.md`, `configuration-sources.md`, `portfolio-integration-matrix.md` (한국어판 `-ko.md`)

## 도메인 레지스트리 (`*.local.beluga.internal`, 통합 HTTPS 443, HTTP 80은 301)

호스트 `/etc/hosts`에 다음 이름이 127.0.0.1로 풀려야 한다: `trino airflow superset catalog(Lakekeeper REST) s3(SeaweedFS) argocd sso(Keycloak) manager(Beluga Manager 콘솔/API) grafana(Grafana 대시보드)` 각각 `<이름>.local.beluga.internal`.

플랫폼 도메인의 단일 입력은 차트 값 `baseDomain`이다(기본 `local.beluga.internal`=Vagrant). **Kakao 클러스터는 없다**(2026-10-21 소유자 요청으로 스택 삭제). Kakao는 라이브 검증·롤아웃·마이그레이션 대상이 아니며, 기존 Kakao 클러스터용 절차나 경고를 새로 쓰지 않는다. 남은 `.kube/kakao-config`는 쓰지 않는다. `csp/kakao-cloud/`와 Kakao 오버레이는 재배포용 정적 프로필로만 유지하고 정적 검사(`tests/19`, `tests/26`)는 계속 통과시킨다: 도메인은 `kakao.beluga.internal`, `gitops/values/domain-kakao.yaml`을 두 Kakao Application(`csp/kakao-cloud/gitops/apps/`)이 함께 읽고 terraform `base_domain`과 일치해야 한다. `gitops/values/sso.yaml`의 `host`는 FQDN이 아니라 라벨(`flink`)이며 FQDN은 `<label>.<baseDomain>`으로 조립된다(점이 든 값은 차트·manager가 거부). 새 도메인 리터럴을 차트/스크립트에 박지 말고 `baseDomain`/`BASE_DOMAIN`을 쓴다. 테스트 스크립트는 `BASE_DOMAIN`(기본 `local.beluga.internal`)을 따른다.

Keycloak은 Trino OAuth2의 `oauth2.issuer`가 `sso` 호스트명이라, 브라우저/클라이언트가 토큰 발급·리다이렉트를 위해 이 이름을 반드시 해석할 수 있어야 한다.

## manager Seam (정책 컴파일러)

- `policies/` 선언(catalog·groups·resources·roles)은 이 레포의 정책 컴파일러(`manager/packages/policy-compiler/src/compiler/`, `cd manager && npm run policyctl`)로 컴파일된다. 생성물은 `gitops/charts/beluga-platform/files/opa/trino.rego`(전체)와 `gitops/charts/beluga-data/files/db-roles.sql`의 `BEGIN/END GENERATED BODY` 구간뿐이며 손으로 고치지 않는다(`db-roles.sql`의 앞부분은 수기 유지). `gitops/charts/beluga-platform/templates/keycloak-group-mapper.yaml`은 수기 템플릿이고, 컴파일러가 내는 `keycloak.json`과의 그룹/롤 일치만 검증된다.
- 롤 이름은 LDAP 그룹명과 직접 일치한다(`beluga-analyst` 같은 레거시 별칭 금지).
- 드리프트는 `tests/14-policy-compiler-seam.sh`가 `manager/` 컴파일러의 재컴파일 diff로 검증한다. 고정 SHA는 없다(컴파일러와 생성물이 한 PR에서 원자적으로 바뀐다, [ADR-0005](docs/adr/0005-consolidate-beluga-manager-into-monorepo.md)). `BELUGA_MANAGER_DIR`로 다른 컴파일러 경로를 지정할 수 있다. 컴파일러 계약을 바꾸면 같은 PR에서 생성물도 재생성한다.
- manager의 헬스체크·프록시·리다이렉트는 위 도메인 레지스트리와 일치해야 한다.

## 검증과 클러스터 작업

- 검증은 [tests/](tests) 스크립트로 실상태를 조회해 확인한다("Never fabricate state"). 증거 등급을 구분해 보고한다: 정적/렌더(`make lint`, `make validate`) < 라이브 클러스터(`make test`, `tests/*.sh`) < 수동 게이트웨이/인증 확인 — 낮은 등급이 높은 등급을 증명한다고 쓰지 않는다. 검증을 통과하지 않은 변경은 push하지 않는다.
- 커밋 scope: `cluster`, `gitops`, `ingest`, `stream`, `lake`, `analytics`, `orch`, `demo`, `docs`. 브랜치 접두사는 `feat/` `fix/` `chore/`.
- 스테이징은 작업이 직접 수정한 경로만 명시한다. `git add -A`/`git add .` 금지 (공유 머신이라 다른 세션의 변경이 섞인다).
- 이 머신은 다수의 동시 세션이 공유하며 공유 `~/.kube/config`의 current-context가 수시로 바뀐다. 작업 전 리포 로컬 `.kube/config`(`scripts/kubeconfig.sh`가 생성, gitignored)에서 `kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml`로 격리본을 만들고 모든 `kubectl`/`helm`에 `KUBECONFIG=/tmp/beluga-kubeconfig.yaml`을 붙인다. 공유 파일은 건드리지 않는다(Colima에서는 저장소 로컬 `.kube/config`가 해당 클러스터를 가리키지 않으므로 [별도 안내](docs/colima-single-node-ko.md) 참고) — 공유 파일의 `beluga` 컨텍스트는 `scripts/kubeconfig.sh --merge` 때만 생기므로 없거나 CA가 낡았을 수 있다 (이력: mistakes-log 2026-08-25).
- `beluga-platform`/`beluga-data` Application은 `selfHeal: true`다. 푸시 없는 `kubectl apply`는 곧 조용히 되돌려지므로, 반영은 커밋+푸시 후 ArgoCD 동기화로 확인한다.
- ConfigMap만 바꾼 뒤에는 관련 Deployment에 `kubectl rollout restart`를 명시 호출한다(K8s는 자동 재시작하지 않는다).
- 네임스페이스를 넘는 서비스 참조는 짧은 이름이 아니라 `<service>.<namespace>.svc.cluster.local` FQDN. 메타데이터 전용 쿼리(`SHOW TABLES`)의 성공은 데이터 경로(S3) 도달성을 증명하지 않는다.
- 게이트웨이·인증 변경은 컴포넌트 **직접 접근**과 **도메인 레지스트리 경유 실제 진입점** 둘 다 실측해야 완료다.

## 머지 전 독립 리뷰 게이트

- 머지에는 PR **현재 head SHA**에 대한 `independent-review` 커밋 상태(success)가 필요하다. 독립 리뷰어(작성 레인 아님)가 PASS 판정 뒤 **실제로 검토한 전체 40자 hex SHA**(접두사 불가)를 `python3 scripts/ci/mark-review-pass.py <PR번호> --sha <검토SHA>`로 넘겨 게시한다 (`--sha` 필수; 현재 head와 정확히 같지 않으면 거부, draft/비OPEN 거부, 성공 줄은 게시와 재조회 뒤에도 head가 같을 때만 출력, 움직였으면 경고+종료코드 3). 새 push는 새 SHA라 상태가 없어 머지가 막히므로 재리뷰 후 다시 게시한다.
- 이 상태는 절차적 통제다: 쓰기 권한자는 누구나 게시할 수 있어 신원 증명이 아니다. 예외는 관리자 머지뿐이며 PR 본문에 사유를 적는다. 체크를 required로 지정하는 것은 소유자 몫이다.
- CI 초록 직후 자기 머지하지 않는다 (리뷰 전 머지가 결함을 main에 남긴 이력).

## 경계

- GitOps 소유권, 네임스페이스/서비스 경계, 버전 단일 원천, 공유 환경 안전 규칙을 보존한다.
- 새 버전은 업스트림 게시 후 14일을 기다린 뒤 올린다. **취약점 수정은 기다리지 않는다**(소유자 결정 2026-12-25, D4). 사용 중인 버전에 해당하는 보안 권고(GHSA/CVE)를 고치거나 업스트림이 보안 수정으로 표시한 릴리스면, 심각도나 이 저장소에서의 도달 가능성을 이유로 보류하지 않고 바로 진행한다. 냉각 기간만 면제된다: 수정이 든 가장 작은 버전 상향을 고르고, digest/체크섬 고정·CI·독립 리뷰는 그대로 거치며, 권고 ID나 릴리스 노트 링크를 PR과 CHANGELOG, `docs/upstream-artifact-verification.md` 3.4절에 남긴다.
- 컴포넌트 버전, GitOps 소유권, 인증/게이트웨이 동작, RBAC 권한 확대, 파괴적 클러스터 작업, 원천 변경은 설계 변경으로 다룬다.
- 로컬/일회용 작업은 범위 안에서 자율 진행하되, 공유/프로덕션/파괴적/릴리스/자격증명·권한/외부 변경은 이미 허가되지 않았다면 명시적 승인을 받는다.

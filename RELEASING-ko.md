# 릴리스 가이드 (Releasing)

[English](RELEASING.md) | 한국어

첫 태그 릴리스는 `v0.1.0`(2026-10-15)이다. 이 문서는 각 릴리스를 내는 절차를
정의한다.

0.3.0 라이브 증거는 2026-12-28에 처음부터 재구축한 Vagrant 4노드 기준 환경에서 수집했다. 0.2.0 증거는 [Colima 단일 노드 환경](docs/colima-single-node-ko.md)에서 수집했다.

## 버전 관리

Beluga 자체는 버전화된 산출물을 배포하지 않는다(배포 시점에 업스트림 컴포넌트
이미지를 그대로 받아오는 IaC이기 때문). 릴리스를 낼 때는 특정 컴포넌트가 아니라
플랫폼 정의 상태를 Semantic Versioning(`vMAJOR.MINOR.PATCH`)으로 태그한다.

컴포넌트/이미지 버전은 리포 태그와 무관하게 항상 [VERSIONS.md](VERSIONS.md)가
단일 원천이다.

## 릴리스 절차

1. `main`이 green 상태인지 확인: CI에서 `make lint`와 `make validate`가 통과
   ([.github/workflows/ci.yml](.github/workflows/ci.yml)).
2. 후보 커밋의 근거로 [릴리스 QA 보고서](docs/quality-assurance-ko.md)를 생성하고
   검토한다. 최종 릴리스 결정은 별도로 기록한다.
3. `VERSIONS.md`가 실제 배포 이미지를 정확히 반영하는지 확인(선언값과
   `values.yaml` 참조 이미지 간 드리프트 없음).
4. [CHANGELOG.md](CHANGELOG.md)와 [CHANGELOG-ko.md](CHANGELOG-ko.md)를 갱신해
   `[Unreleased]` 항목을 신규 버전 헤딩 아래로 이동한다.
5. 태그 직전에 태그할 커밋에서 `make release-pull-check`를 실행한다(공개 레지스트리에 대한 네트워크가 필요하며 CI에는
   포함되지 않는다). 추적 파일의 모든 digest 고정 이미지 참조에 대해 매니페스트가 아직 레지스트리에 남아 있는지 묻는다:
   업스트림이 태그를 다시 push하면 대체된 digest가 삭제될 수 있다(#777). 종료 코드 0만 통과다. `MISSING`(HTTP 404)은
   태그 전에 그 고정을 교체해야 한다는 뜻이고, `UNCHECKED`(네트워크, 인증, rate limit, 서버 오류, 또는 스캔이 해석하지
   못한 고정)도 통과가 아니다: 원인을 해결하고 다시 실행한다. 실행 날짜와 요약 줄을 기록한다. 최상위 매니페스트만
   확인하며 플랫폼별 하위 매니페스트와 레이어 blob은 확인하지 않고, 통과가 이후에도 digest가 남는다는 보장은 아니다.
   스크립트는 작업 트리의 파일을 읽으므로 해당 커밋의 깨끗한 체크아웃에서 실행한다(`git status --porcelain` 출력이 없어야
   한다). `make`는 두 실패(스크립트 종료 코드 1 없음, 2 확인 불가)를 모두 자체 종료 코드 2로 합치므로, 요약 줄을 읽거나
   `python3 scripts/release/pull_check.py`를 직접 실행해 스크립트의 종료 코드를 확인한다.
6. 커밋에 태그: `git tag -a vX.Y.Z -m "vX.Y.Z"` 후 태그를 푸시한다. 푸시하면 [release.yml](.github/workflows/release.yml)이 취약점/라이선스/SBOM 게이트로 릴리스를 차단하고 증명된 증적 번들을 게시한다([docs/development-ko.md](docs/development-ko.md) 참고).
   `sast.yml`은 `cancel-in-progress`를 쓰므로 이후 `main` push가 태그 커밋의 SAST 실행을 취소할 수 있고, 이 경우 게이트는
   fail-closed로 실패한다. 태그 커밋의 SAST가 끝날 때까지 기다리거나 `main`에서 재실행한 뒤 실패한 `Release` 워크플로를
   재실행한다. 재실행은 안전하다: 기존 릴리스는 자산이 같은 워크플로 실행에서 나왔을 때만(`manifest.json`에 기록된 실행 시도 외에는 동일) 유지되고,
   다른 실행의 릴리스면 잡이 실패한다.
   번들에는 검증된 그 `sast.yml` 실행의 Trivy 보고서도 들어간다(#31). gate가 워크플로 아티팩트로 내려받는데 아티팩트
   보존 기간이 90일이라, `sast.yml` push 실행이 그보다 오래된 커밋에 태그를 달면 다운로드 단계에서 fail-closed로 실패한다.
   먼저 그 커밋의 SAST를 재실행하고(GitHub는 실행 후 30일 안에만 재실행을 허용하므로 더 오래된 커밋이면 대신 더 새로운
   `main` 커밋에 태그를 단다) 성공을 기다린 뒤 태그를 달거나 `Release`를 재실행한다. 릴리스가 게시된 뒤 그 커밋의 SAST를
   재실행하면 기록되는 실행 시도가 바뀌므로, 이후 `Release`를 재실행하면 다른 번들이 만들어지고 게시 검사가 이를 거부한다.
   또한 `make validate`는 데이터 계약을 현재 `origin/main`과 비교한다. 이전 태그에 없는 계약 승인 기록
   (`policies/contract-approvals.json`, #91)이 `main`에 추가된 뒤 그 태그의 `Release`를 재실행하면 "append-only"로
   실패한다. 기록을 고치거나 지우지 말고 더 새로운 `main` 커밋에 다음 버전 태그를 단다. 이전 커밋을 로컬에서 확인만
   하려면 그 커밋에서 `make validate CONTRACT_BASE_REF=HEAD`를 실행한다(베이스와 비교하지 않으며 아무것도 게시하지 않는다).
7. 배포 컴포넌트 버전이 바뀌었다면 라이브 클러스터에서
   `bash scripts/generate-sbom.sh`를 다시 실행해 산출물을 릴리스 노트와 함께
   보관한다(SBOM 절차는 [NOTICE](NOTICE) 참고).

## 릴리스 실행의 이그레스 차단

`release.yml`의 두 잡은 Harden-Runner를 `egress-policy: block`으로 실행한다(D-CI-EGRESS-1, #103). 허용 목록은
v0.1.0, v0.2.0 릴리스 실행의 audit 로그와, `make validate`가 이제 OPA 이미지 때문에 필요로 하는 Docker Hub 호스트,
그리고 `gate`에서는 정확히 고정한 Node 다운로드용 `release-assets.githubusercontent.com`(D10, 2026-12-14 소유자 승인)으로
만들었다(자세한 내용: [docs/upstream-artifact-verification-ko.md](docs/upstream-artifact-verification-ko.md) 3.5절).
릴리스 실행은 드물어서 빠진 호스트는 다음 릴리스에서야 드러난다: 그 호스트가 필요한 스텝이 실패하고, 해당 잡의
Harden-Runner post-step 로그에 `domain not allowed: <host>`가 남는다.

태그는 태그된 커밋의 `release.yml`을 실행하므로, 실패한 워크플로를 재실행해도 수정이 반영되지 않는다. 대응 절차:

1. post-step 로그를 읽고 `domain not allowed` 호스트를 모두 적는다.
2. 해당 잡의 `allowed-endpoints`에 그 호스트를 추가하는 PR을 `main`에 연다(정확한 `host:port`, 와일드카드 금지).
   원인이 불분명하면 대신 그 잡의 `egress-policy: block`을 `audit`로 되돌리고(한 줄 revert), G25가 요구하는 대로
   `scripts/ci/harden-runner-baseline.yaml`에 `allow: audit`, reason, `issue: 103`을 가진 항목을 추가한다. 어느 PR이든
   다른 PR과 똑같이 독립 리뷰가 필요하다.
3. 머지된 커밋에서 릴리스한다. `gate` 잡과 `release`의 나머지 네트워크 스텝은 모두 `Publish GitHub release` 전에 실행되므로,
   거기서 차단되면 릴리스는 남지 않는다: 게시되지 않은 태그를 지우고(`git push origin :refs/tags/vX.Y.Z`) 수정 커밋에 같은 버전으로
   태그하거나, 다음 패치 버전으로 태그한다. `Publish GitHub release` 자체에서 차단됐다면 자산이 모두 올라가지 않은
   릴리스가 이미 있을 수 있으니 다시 태그하기 전에 `gh release view vX.Y.Z`로 확인하고, 부분 릴리스는
   (`gh release delete vX.Y.Z`, 태그 삭제는 위 단계대로) 지운다. 남겨 두면 재실행 분기가 그 릴리스를 찾고, 자산이 새
   번들과 달라 릴리스가 다시 실패한다.
   `Attest build provenance` 시점 또는 이후에서 차단되면 이미 저장된 증명이 남아 `refs/tags/vX.Y.Z`와 이전 커밋에 묶인다. 이 경우
   같은 태그 ref가 두 커밋의 증명을 갖지 않도록 다음 패치 버전으로 태그하는 편을 우선한다(`LICENSE`처럼 바이트가 같은
   파일은 양쪽 모두로 검증된다).
4. `audit`로 되돌렸다면 그 실행의 post-step 로그를 읽고, 관측된 호스트로 잡을 다시 `block`으로 바꾼 뒤 베이스라인 항목을
   지운다(베이스라인은 줄어들기만 해야 한다).

## UI 호환성 점검

태그 전에 수동으로 한다. 자동 브라우저 검사가 아직 없고, 자동 axe-core 스모크(`manager/packages/web/src/a11y.axe.test.tsx`, `npm test`로 실행)는 레이아웃 엔진이 없는 jsdom에서 돌기 때문이다. 색 대비·포커스 가시성·실제 브라우저 동작은 여전히 이 수동 점검이 필요하다. 배경과 확정된 기준선: [UI 호환성 기준선](docs/ui-compatibility-baseline-ko.md) (이슈 [#28](https://github.com/dasomel/beluga/issues/28)). 각 결과는 관찰됨(누가, 브라우저 버전, 날짜) 또는 "미실행"으로 기록하고, 실행하지 않은 항목에 체크하지 않는다.

1. 브라우저 매트릭스: Chrome, Edge, Firefox, Safari의 최근 안정 버전 2개에서 너비 1280 px 이상으로 Beluga Manager(`https://manager.<baseDomain>`)를 열어 로그인하고 모든 주요 화면을 방문한 뒤 로그아웃한다.
2. 키보드만: 마우스 없이 로그인, 탐색, 테이블, 대화상자, 토폴로지 그래프를 끝낸다. 포커스는 항상 보이고 갇히지 않는다.
3. 주요 화면 스크린 리더 스모크(예: Safari의 VoiceOver, Firefox의 NVDA): 페이지 제목, 랜드마크, 테이블과 상태 이름이 읽히고 상태가 색만으로 구분되지 않는다.
4. 200% 확대(WCAG 2.2 SC 1.4.4 텍스트 크기 조정. 320 CSS px 기준의 더 엄격한 SC 1.4.10 리플로는 이 점검에 포함하지 않음): 잘리거나 겹치는 내용이 없고 일반 읽기에 가로 스크롤이 없다.
5. 라이트·다크 테마(localStorage의 `beluga_theme`): 위 점검을 둘 다에서 반복한다.
6. 게이트웨이 진입점: `http://<name>.<baseDomain>`이 HTTPS로 리다이렉트하고, 게이트웨이 OIDC 호스트(`flink`, `filer`, `catalog`)를 미인증으로 방문하면 `sso` 호스트로 간다.

## 롤백

Beluga는 적용 시점에 받아오는 선언적 매니페스트 외에는 아무것도 배포하지 않으므로,
롤백은 문제 커밋에 대한 `git revert` 후 ArgoCD 동기화가 전부다 — 별도로 롤백할
바이너리 산출물이 없다. 클러스터 측 롤백 세부 사항(`StatefulSet` 재생성 시 PVC
데이터 유실 위험, ArgoCD `selfHeal`과의 상호작용)은 사건별로
[docs/mistakes-log.md](docs/mistakes-log.md)에 기록한다.
되돌리기만으로는 침해된 의존성이 다시 들어오는 것을 막지 못한다; 그 경우는 아래
[침해된 의존성](#침해된-의존성) 절차를 따른다.

## 침해된 의존성

Beluga가 고정한 버전이 침해·yank·철회되었다는 권고나 레지스트리 공지가 나오면(D-UPS-26, #103):

1. **격리한다.** `fix/` 브랜치에서 [`policies/quarantine.yaml`](policies/quarantine.yaml)에 항목을
   추가한다(스키마는 파일 머리말): `ecosystem`(`upstream-artifact`, `oci-image`, `pypi`, `npm`,
   `github-action`), 정확한 `name`과 `version` 또는 `digest`, `reason`, `source`(권고 URL 또는 ID),
   `date`, `issue`.
   **권고가 `sha256` digest를 주면 digest로 격리한다**(업스트림 아티팩트, 이미지, PyPI 배포 파일):
   digest는 주변 표기와 무관하게 스캔하는 모든 파일에서 그 hex와 일치한다. 이름과 버전은 다음 표기만
   정규화한 뒤 비교한다(#666): URL은 RFC 3986 형태(스킴·호스트 대소문자, 기본 포트, http/https,
   userinfo, 비예약 문자의 `%` 이스케이프, 끝 슬래시; 쿼리 없는 항목은 어떤 쿼리와도 일치), PyPI 버전은
   지정자 목록의 모든 `==` 절에서 PEP 440(`1.0` == `1.0.0`, `1.0RC1` == `1.0rc1`, 로컬 라벨, `==1.0.*`
   고정), 액션 `owner/repo`는 모든 하위 경로와 재사용 워크플로까지, 이미지 `name:tag`는 `docker://` 뒤와
   원 레지스트리를 적은 미러 접두사 뒤(`mirror/docker.io/library/nginx:1.2`)까지. **다루지 않으므로
   digest를 쓸 것:** `docs/` 아래 파일, 큰 바이너리, URL dot segment, IDNA 호스트, `%2F`, 다른 호스트로의
   리다이렉트(`objects.githubusercontent.com` 등), YAML 접힘 `uses: >-` 값, 원 레지스트리가 없는 이미지 프록시 경로와 YAML 키로
   나뉜 태그, PyPI `name @ url` 참조와 범위, 실행 시 만들어지는 참조.
2. **모든 고정 위치를 확인한다.** `python3 scripts/ci/check-quarantine.py`(`make validate`에도 포함)가
   실패하며 그 항목을 아직 고정한 파일과 줄을 모두 보여 준다: 잠금 파일 줄, `VERSIONS.md` 기록,
   Dockerfile `FROM`과 다운로드 해시, 차트 값, requirements/pylock 파일, `manager/package-lock.json`,
   워크플로 `uses:`.
3. **고정값을 교체한다.** 각 위치를 깨끗한 버전이나 digest로 평소 절차대로 옮긴다(해시만 고치지
   않는다): `VERSIONS.md`와 렌더된 digest(D-UPS-15~18), 로컬에서 다시 계산한 SHA-256으로
   `configs/upstream-artifacts.sha256` 줄, Python 잠금 재생성(`scripts/ci/regenerate-runtime-pylocks.sh`,
   해시 고정 `requirements*.txt`), `manager/`의 `npm`(`npm install <pkg>@<깨끗한 버전>`으로 잠금 갱신),
   액션 SHA. 깨끗한 버전이 없으면 의존성을 빼거나 그것을 들여온 커밋을 되돌린다(`git revert`, 위 절).
4. **게이트, 리뷰, 머지.** `make lint`와 `make validate`가 통과하고(격리 게이트가 `0 matching pins`
   보고) CI가 초록이며, 독립 리뷰어가 head SHA에 `independent-review`를 게시한 뒤 머지한다.
5. **배포하고 확인한다.** ArgoCD가 `main`을 동기화한다; Application이 `Synced`/`Healthy`이고 실행 중인
   파드가 새 digest를 쓰는지 확인한다(`kubectl get pods -A -o jsonpath='{..imageID}'`에 격리된 digest가
   없어야 한다). 이 저장소에서 빌드하는 이미지(Manager, dbt, Flink)는 다시 빌드해 새 digest를 고정한다.
   침해된 아티팩트가 읽을 수 있었던 자격 증명(클러스터나 러너에서 실행되었음)을 교체하고, 배포된
   릴리스가 그것을 담았다면 릴리스 노트에 기록한다.

**항목 제거:** 항목은 남겨 둔다; 그 버전이 다시 고정되는 것을 막는다. `source`가 권고를 철회한 경우에만
같은 리뷰 경로로, PR에 근거를 적고 제거한다.

# 릴리스 가이드 (Releasing)

[English](RELEASING.md) | 한국어

첫 태그 릴리스는 `v0.1.0`(2026-10-15)이다. 이 문서는 각 릴리스를 내는 절차를
정의한다.

0.2.0 라이브 증거는 [Colima 단일 노드 환경](docs/colima-single-node-ko.md)에서 수집했다. Vagrant 4노드 기준 환경의 재검증은 보류했다.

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
5. 커밋에 태그: `git tag -a vX.Y.Z -m "vX.Y.Z"` 후 태그를 푸시한다. 푸시하면 [release.yml](.github/workflows/release.yml)이 취약점/라이선스/SBOM 게이트로 릴리스를 차단하고 증명된 증적 번들을 게시한다([docs/development-ko.md](docs/development-ko.md) 참고).
   `sast.yml`은 `cancel-in-progress`를 쓰므로 이후 `main` push가 태그 커밋의 SAST 실행을 취소할 수 있고, 이 경우 게이트는
   fail-closed로 실패한다. 태그 커밋의 SAST가 끝날 때까지 기다리거나 `main`에서 재실행한 뒤 실패한 `Release` 워크플로를
   재실행한다. 재실행은 안전하다: 기존 릴리스는 자산이 같은 워크플로 실행에서 나왔을 때만(`manifest.json`에 기록된 실행 시도 외에는 동일) 유지되고,
   다른 실행의 릴리스면 잡이 실패한다.
6. 배포 컴포넌트 버전이 바뀌었다면 라이브 클러스터에서
   `bash scripts/generate-sbom.sh`를 다시 실행해 산출물을 릴리스 노트와 함께
   보관한다(SBOM 절차는 [NOTICE](NOTICE) 참고).

## 릴리스 실행의 이그레스 차단

`release.yml`의 두 잡은 Harden-Runner를 `egress-policy: block`으로 실행한다(D-CI-EGRESS-1, #103). 허용 목록은
v0.1.0, v0.2.0 릴리스 실행의 audit 로그와, `make validate`가 이제 OPA 이미지 때문에 필요로 하는 Docker Hub 호스트로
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

## 롤백

Beluga는 적용 시점에 받아오는 선언적 매니페스트 외에는 아무것도 배포하지 않으므로,
롤백은 문제 커밋에 대한 `git revert` 후 ArgoCD 동기화가 전부다 — 별도로 롤백할
바이너리 산출물이 없다. 클러스터 측 롤백 세부 사항(`StatefulSet` 재생성 시 PVC
데이터 유실 위험, ArgoCD `selfHeal`과의 상호작용)은 사건별로
[docs/mistakes-log.md](docs/mistakes-log.md)에 기록한다.

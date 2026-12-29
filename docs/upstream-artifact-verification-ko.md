# 업스트림 아티팩트 검증 (제안)

[English](upstream-artifact-verification.md) | 한국어

이슈 #103 ("[P0][Security][Supply Chain] Fail-Closed Build Dependency and Upstream Artifact Verification") 관련 문서.

> **상태: 제안(PROPOSAL). 문서 전용.** 이 문서는 워크플로, 스크립트, 차트, 락 파일, `VERSIONS.md`, 정책을 변경하지 않는다.
> 저장소에 대한 모든 서술에는 이 문서를 작성한 시점의 커밋(`332b92c`)에서 읽은 `file:line` 참조가 붙는다. 라이브 상태에 대한
> 서술은 2026-10-07의 읽기 전용 `kubectl get`에서 얻은 것이며 `file:line`이 없으므로 재확인해야 한다. 외부 사실은 출처
> `[S#]`를 인용하며([출처](#출처) 참고, 접근일 2026-10-07), 공식 설명을 찾지 못한 경우 본문에 그렇게 적었다.
> **제안(Proposed)** 또는 **소유자 결정(Owner decision)** 으로 표시한 항목은 저장소에 근거가 없으며 먼저 소유자의 승인이 필요하다.

[`security-gates.md`](security-gates-ko.md)의 게이트 목록을 기반으로 한다. 이 문서는 게이트 id(G15, G16, G17, G19, G24)를
다시 서술하지 않고 인용하며, 그 문서의 결론과 모순되지 않는다(G15는 업스트림 매니페스트를 SHA-256으로 검증하지만 두 개의
설치 스크립트는 검증 없이 허용 목록에 두며, 의존성에 대한 CVE 스캔은 없다). #103에 언급된 다른 이슈(#10, #100,
#37)에 대한 자매 제안은 별도 문서이며, 이 문서는 **가져오는 대상의 목록화와 검증**, 그리고 쿨링, 이그레스, 격리, 오프라인 사용을 맡는다.

이슈가 인용한 사건(침해된 메인테이너가 빌드 중 코드를 실행하는 패키지를 게시한 사례)은 이슈 본문에서 가져온 것이며 여기서
재확인하지 않았다. 위협 모델은 서술된 그대로만 사용한다: 가져온 아티팩트는 실행 가능한, 신뢰할 수 없는 입력이다.

## 0. 2026-12-01 구현 내용 (#103 첫 단계)

아래 행·서술과 다르면 이 절이 우선한다. 1-6절은 기록을 위해 2026-10-07 기준을 그대로 둔다.

- **#757 버전 갱신 (2026-12-21, 오너 승인 목표):** 이 절이 설명하는 고정값이 k3s `v1.36.7+k3s1`(설치 스크립트와
  바이너리 둘; `install.sh`는 v1.36.6+k3s1과 바이트 단위로 같다), Helm CLI `v4.3.3`(부트스트랩 tarball과 CI의
  `azure/setup-helm` 고정, 메이저 버전: 두 차트 렌더는 v3.16.4와 YAML 의미상 같다), Vagrant 박스 `0.3.7`, Cilium 차트
  `1.20.5`, MetalLB 차트 `0.16.2`, Argo CD `install.yaml` `v3.6.4`, cert-manager `v1.21.3`, DNS 점검
  `busybox:1.38@sha256:850f8d5d...`로 올라갔다. 새 잠금 항목은 모두 다시 내려받아 SHA-256을 로컬에서 재계산했고(박스는
  카탈로그·릴리스 `BOX-SHA256SUMS`·GitHub 자산 digest가 일치), 업스트림 이미지 인벤토리
  (`scripts/ci/bootstrap-upstream-images.yaml`)를 새 바이트로 다시 작성했다. 아래 항목들은 각자 작성일의 버전을 그대로 둔다.

- **D-UPS-2, Helm (4행):** `scripts/cluster/03-cni-metallb.sh`가 노드 아키텍처(`amd64` 또는 `arm64`)에
  맞는 Helm v3.16.4 릴리스 tarball을 `fetch_verified`로 설치한다. 두 tarball 모두
  `configs/upstream-artifacts.sha256`에 SHA-256으로 고정했다(업스트림 `.sha256sum` 파일과 로컬 재계산이
  일치). `main` 브랜치의 `get-helm-3`는 없어졌다. 모르는 아키텍처, 잠금 누락, 불일치는 부트스트랩을 멈춘다.
- **D-UPS-3, k3s (3행):** `scripts/cluster/02-k8s-init.sh`가 `get.k3s.io`를 `sh`로 파이프하는 대신
  `v1.36.6+k3s1` 태그의 k3s 설치 스크립트를 `fetch_verified`로 받아(고정) 실행한다. 태그 스크립트와
  2026-12-01의 `get.k3s.io` 내용은 SUSE/Fedora/CoreOS 감지 분기만 다르고 Ubuntu 경로는 같다.
- **D-UPS-7, k3s 바이너리 (3행), 2026-12-01 소유자 승인 권장안:** 바이너리를 채널 `v1.36`(D16) 대신 정확한
  릴리스 `v1.36.6+k3s1`로 고정한다. `02-k8s-init.sh`가 릴리스의 `k3s`(amd64) 또는 `k3s-arm64`를
  `configs/upstream-artifacts.sha256`에 기록된 해시로 `fetch_verified`를 거쳐 받아 `/usr/local/bin/k3s`에
  설치하고, 고정된 설치 스크립트를 `INSTALL_K3S_SKIP_DOWNLOAD=true`로 실행한다. 채널이나
  `INSTALL_K3S_VERSION`만 쓰면 설치 스크립트가 바이너리를 내려받아 같은 릴리스의 `sha256sum-<arch>.txt`와만
  대조하므로, 릴리스가 바꿔치기되어도 통과한다. 기록한 해시는 릴리스 체크섬 파일·로컬 재계산과 같고,
  2026-12-01에 `master-1`과 `worker-1`(arm64)은 고정한 `k3s-arm64`와 정확히 같은 바이너리를 실행했다
  (`sha256sum /usr/local/bin/k3s`). **업그레이드 절차:** `02-k8s-init.sh`의 `K3S_VERSION`과 리터럴 URL 3개,
  잠금 항목 3개(설치 스크립트, `k3s`, `k3s-arm64`; 해시는 릴리스의 `sha256sum-<arch>.txt`에서 가져와 로컬에서
  다시 계산), `VERSIONS.md`의 k3s 행 2개를 함께 올린다. 서로 다른 릴리스를 가리키면 게이트가 실패한다. 이미
  실행 중인 노드는 이 스크립트로 업그레이드되지 않는다.
- **D-UPS-4/5/6, CI 게이트 (`scripts/ci/check-upstream-artifacts.py`, 이미 `make validate`에 포함):**
  - `scripts/**/*.sh`와 `csp/**/*.sh`를 검사한다(Terraform 디렉터리는 저장소 상대 경로로 제외). 백슬래시
    이어쓰기를 합친 논리 줄 단위다.
  - 규칙 `remote-exec`: `curl`/`wget`을 (필터·`sudo`·`env`·`VAR=값`을 거쳐) 셸이나 표준입력을 읽는
    `python`/`perl`/`ruby`/`node`로 파이프, `<(curl ...)`, `sh -c`·`eval`·`source` 아래의 `$(curl ...)`,
    `kubectl ... -f URL`·`-f=URL`·`--filename URL`·`--filename=URL`.
  - 규칙 `file-download`: 파일로 쓰는 `curl`(`-o`, 붙여 쓴 `-o/경로`, `-O`, `--remote-name`, `--output`,
    `>`/`>>`), 파일을 저장하는 `wget`, 압축 해제 도구(`tar`, `unzip`, `tee` 등)로의 파이프. 출력이
    `/dev/null`인 연결 확인과 루프백 테스트 트래픽은 허용한다. 같은 명령에서 쓰는 모든 파일을
    `sha256sum -c`로 리터럴 해시와 대조하는 다운로드도 허용한다(Flink 이미지 패턴; `Dockerfile*`에서는 아래 D-UPS-14의 엄격한 형태만). `fetch_verified`
    구현 파일만 이 규칙에서 빠진다.
  - `Dockerfile*`: `RUN`의 각 `&&`/`;`/`|` 조각에서 Python 패키지 설치는 `--require-hashes`가 있어야
    하고(주석은 인정하지 않음), `RUN`은 위 두 규칙에 걸리면 안 되며, URL에서의 `ADD`는
    `--checksum=sha256:<64 hex>`가 필요하다.
  - 규칙 `k3s-binary`(D-UPS-7, 예외 없음): 채널 기반 k3s 설치, 또는 `INSTALL_K3S_SKIP_DOWNLOAD=true` 없이
    설치 스크립트를 실행하면 실패한다.
  - 예외는 (규칙 id, 저장소 상대 파일, 줄 조각)으로 지정하고 owner·reason·issue를 가지며, `EXCEPTABLE`
    규칙에만 허용된다. D-UPS-7이 마지막 예외(k3s 채널)를 없애 `EXCEPTABLE`은 지금 비어 있다. 자가 테스트는
    `curl -sfL https://get.k3s.io | ... sh -`와 채널 설치로의 되돌림이 모두 실패하는지 검사한다. 필드 누락,
    다른 규칙에 대한 예외, stale 예외는 게이트를 실패시킨다.
  - D-UPS-6: k3s 설치 스크립트와 Helm tarball URL은 Kakao 이그레스 확인을 포함해 어디에 나오든 잠금
    파일에 고정돼 있어야 하고, `VERSIONS.md`의 `Helm CLI (bootstrap)`·`k3s installer script` 행은 잠금
    파일의 버전(각 하나)과 같아야 한다.
  각 규칙과 위의 우회 형태마다 음성 fixture가 있고, 헬퍼의 기존 fixture가 해시 불일치·잠금 누락·형식
  오류·다운로드 실패를 다룬다. 자가 테스트는 Debian bookworm과 Ubuntu 24.04의 `mawk`에서 모두 통과한다.
- **이 게이트는 줄 단위 휴리스틱이다.** 알려진 한계: 변수에 담은 URL을 실행하거나 저장하는 경우
  (`curl "$URL" -o f`, `bash "$INSTALLER"`), 다른 언어 안의 다운로드(Python `urllib`/`requests`, Node
  `fetch`), 실행 중 조립되는 명령, `scripts/`·`csp/`·`Dockerfile*` 밖의 파일(차트 템플릿, 워크플로,
  Makefile)은 잡지 못한다. 이런 경우는 리뷰가 통제 수단이다.
- **46행:** `demo/clickstream-gen/requirements.txt`에 `kafka-python-ng` 2.2.2의 PyPI 해시 두 개를 넣고
  Dockerfile이 `--require-hashes`로 설치한다(2026-12-01 이미지 빌드 확인).
- **D-UPS-1, 헬퍼 이식성:** `verified-fetch.sh`가 잠금 줄을 `{64}` 반복으로 검사했는데, 구버전 `mawk`
  (Debian bookworm 기본 `awk`)는 이를 지원하지 않아 모든 잠금 파일을 거부했다. python:3.12-bookworm 검증
  컨테이너에서 `check-upstream-artifacts.py`가 실패하던 원인이다. Ubuntu 24.04의 `mawk`는 지원하므로
  `ubuntu-latest` CI에는 영향이 없었다. 이제 `length()`와 문자 클래스로 검사한다.

- **D-UPS-9, Helm 차트 아카이브 (#103):** Cilium 1.20.0, MetalLB 0.16.1, Flink Kubernetes Operator
  1.16.1 아카이브를 정확한 URL과 SHA-256으로 `configs/upstream-artifacts.sha256`에 고정했다.
  부트스트랩은 `fetch_verified`로 받은 로컬 `.tgz`만 설치하며 Helm 저장소를 추가하지 않는다.
  `check-upstream-artifacts.py`는 셸 토큰을 논리 줄 단위로 파싱해 저장소 추가, 차트 pull/fetch, `--repo`,
  HTTP(S)/OCI URL 및 `repo/chart` 설치 참조를 거부하며 버전 포함 `${FETCH_DIR}/...tgz`, `./`·`../` 및 `${BELUGA_ROOT}` 로컬 차트 경로를 허용한다.
  여기에 더해 정확한 허용 목록(`HELM_LINES`)이 검사 대상 셸에서 Helm 바이너리를 언급하는 모든 비주석 줄(공백·따옴표·백슬래시를 지운 뒤에도)을
  리뷰된 줄과 일치하도록 요구하고, 더 이상 쓰이지 않는 항목은 stale로 실패한다. 이는 리뷰되지 않은 드리프트를 막는 장치이며, 실행 시점에
  바이너리 이름을 조립하는 식의 의도적 은닉은 독립 리뷰 게이트가 담당한다. Flink 설치의
  `|| true`는 제거했다. 정확한 아카이브와 멱등 `upgrade --install`이므로 실패를 숨길 이유가 없고 부트스트랩을
  재시도할 수 있다. Apache는 Flink 아카이브 옆에 `.sha512`와 `.asc`를 게시한다. 게이트는 락 SHA-256을 쓴다.
  세 차트 모두 index digest와 로컬 계산 SHA-256이 일치했다. 정적 검사는 라이브 설치를 증명하지 않는다.

- **D-UPS-13, Vagrant 박스(#103, 2026-12-08):** 박스의 단일 원천은 `configs/cluster.env`다: `BOX_NAME`
  (`dasomel/ubuntu-26.04-xfs`), `BOX_VERSION`(정확한 버전 `0.3.6`), `BOX_URL`(kube-ready-box 카탈로그
  `https://dasomel.github.io/kube-ready-box/boxes/ubuntu-26.04-xfs.json`). Vagrantfile은 세 값을 기본값 없이 읽어
  `config.vm.box`·`config.vm.box_version`(Vagrant는 `X.Y.Z`를 `= X.Y.Z`로 해석)·`config.vm.box_url`로 쓰며, 키가 없거나
  `X.Y.Z`가 아니면 Vagrant가 멈춘다. 그 버전의 provider별 `.box`(vmware_desktop arm64, virtualbox amd64) SHA-256은
  `configs/upstream-artifacts.sha256`에 있다. 카탈로그 checksum, 릴리스의 `BOX-SHA256SUMS`, GitHub 자산 digest가 일치했다
  (2 GB 파일을 로컬에서 다시 해시하지는 않음). 0.3.6은 라이브 Vagrant 클러스터가 쓰는 버전이다: 네 머신의 `box_meta`가 모두
  `0.3.6`/`vmware_desktop`이므로 기존 VM에는 변화가 없다. 카탈로그 최신은 0.3.7이며, 올리는 것은 별도 설계 변경이다.
  - *카탈로그 URL을 쓰는 이유:* `box_url`이 없으면 Vagrant는 이름을 Vagrant Cloud(HCP Vagrant)에서 찾는데, 그곳에는 이 박스의
    `1.1.0`·`0.1.0`만 있고(checksum 없음) 서비스가 종료 절차에 있다(HashiCorp
    [HCP Vagrant end-of-life 페이지](https://developer.hashicorp.com/hcp/docs/vagrant/hcp-vagrant-eol); 공지된 날짜가 바뀌어 왔으므로 특정 날짜에 의존하지 않는다).
    고정은 종료 날짜와 무관하다: 0.3.6은 Vagrant Cloud에 없다(2026-12-08 확인). 0.3.x 계열은
    호스트에 설치된 박스를 추가한 원천인 kube-ready-box 카탈로그에 게시되어 있다.
  - *해시 강제 방식:* 카탈로그 URL이면 Vagrant는 다운로드를 카탈로그 checksum과 대조하고 `box_download_checksum`은 무시한다
    (그 설정은 `.box` 직접 URL에만 적용되며, 직접 URL에는 `box_version`을 줄 수 없다: `BoxAddDirectVersion`). 그래서
    `scripts/up.sh`는 `vagrant up` 전에 `scripts/cluster/vagrant-box-pin.py preflight`를 실행한다. 이 명령은 `vagrant box list`를
    읽어 고정 버전이 해당 provider **및** 호스트 아키텍처로 설치되어 있지 않으면 `verify-catalog`를 실행한다. 카탈로그를 HTTPS로
    받아 그 provider·아키텍처의 `BOX_VERSION` 항목이 정확히 하나이고 잠긴 URL·SHA-256과 같지 않으면 멈춘다. 박스가 자기
    아키텍처로 이미 설치된 호스트는 이 단계에서 네트워크가 필요 없다.
  - *호스트 아키텍처(후속, 2026-12-08):* 헬퍼는 Vagrant 2.4가 기본값 `box_architecture :auto`에 쓰는 방식대로 아키텍처를 구한다
    (`VAGRANT_HOST_ARCHITECTURE`가 있으면 그 값, 없으면 CPU 이름을 `amd64`/`i386`/`arm64`로 대응). 그리고 `vagrant box list`가
    출력하는 `(arch, ...)`와 대조한다. 아키텍처 없이 표시된 박스, 알 수 없는 CPU 이름, Rosetta 아래에서 도는 Python은 판단
    불가로 보고 카탈로그를 검사한다(fail closed). 이 후속 전에는 설치 확인이 이름·버전·provider만 맞춰, 다른 아키텍처로 설치된
    0.3.6이 있으면 검사를 건너뛰고 Vagrant가 호스트 아키텍처 박스를 검증 없이 내려받을 수 있었다.
  - *검사하는 카탈로그 항목(결정, 2026-12-08):* 호스트의 (provider, 아키텍처) 항목만 검사하며, 그 아키텍처는 잠금에 고정되어
    있어야 한다. Vagrant 2.4는 아키텍처가 정확히 일치하는 항목을 내려받으므로 다른 아키텍처 항목은 이 호스트가 받는 것이 아니다:
    실패가 아니라 무시로 기록하며, 카탈로그에 나중에 `i386` 같은 항목이 추가되어도 `arm64` 호스트를 막지 않는다(Apple Silicon의 `amd64` 항목은 아래 예외).
    호스트 아키텍처를 판단할 수 없으면 그 provider의 고정된 아키텍처가 모두 일치해야 하고 고정되지 않은 아키텍처가 있으면 실패한다.
    택하지 않은 대안: 카탈로그가 고정되지 않은 아키텍처를 하나라도 내놓으면 provider 전체를 거부(더 엄격하지만, 자기 아키텍처가
    고정·검증된 호스트를 쓰지도 않는 항목 때문에 막는다. 그런 호스트가 쓸 수 있는 유일한 항목인 Apple Silicon의 `amd64`는 아래
    예외가 다룬다).
    예외(리뷰 후속): Apple Silicon에서 네이티브 Python 옆의 Vagrant가 Rosetta로 돌면 `amd64`를 고르므로, 그런 호스트에서는
    카탈로그가 내놓은 `amd64` 항목도 고정되어 있고 일치해야 한다(`VAGRANT_HOST_ARCHITECTURE`로 Vagrant의 선택을 정한 경우 제외).
    이 검사는 카탈로그를 검사할 때만 돈다: 자기 `arm64` 박스가 이미 설치된 호스트는 건너뛰므로, 거기서 Rosetta Vagrant가 카탈로그의
    `amd64` 박스를 내려받는 경우는 잡지 못한다(알려진 한계. 설치된 호스트가 네트워크 없이 동작하도록 유지했다.
    `VAGRANT_HOST_ARCHITECTURE`를 정하거나 `verify-catalog`를 돌리면 다룬다). 또 Vagrant(`Gem::Version`)가 `BOX_VERSION`과 같다고 보지만 표기가 다른 버전 항목(`0.3.6.0`, ` 0.3.6 `, `0.03.6`)은 검사에
    실패한다. Vagrant가 검사한 항목 대신 그 항목을 고를 수 있기 때문이다.
  - *정적 게이트(`make validate`):* `vagrant-box-pin.py check`와 `tests/test_vagrant_box_pin.py`는 고정이 빠지거나 느슨할 때
    (제약식, 범위, 두 자리 버전), Vagrantfile이 리터럴·추가 박스 설정(`box_download_checksum`, `box_download_insecure`, 머신별 박스,
    `ENV` 덮어쓰기)을 둘 때, 잠금에 기본 provider의 `.box`가 없거나 다른 버전·다른 박스의 `.box`가 있을 때, `VERSIONS.md`의
    "Ubuntu Box" 행이 어긋날 때 실패한다. `check-upstream-artifacts.py`도 그 행을 잠긴 `.box` 버전과 대조한다.
  - *릴리스 SBOM:* `generate_sbom.py`가 잠긴 `.box`마다 컴포넌트 하나를 낸다(이름 `dasomel/ubuntu-26.04-xfs`, 버전 `0.3.6`,
    SHA-256, 릴리스 다운로드 URL, `beluga:scope=host-install`, provider, 아키텍처, 카탈로그 URL). 기본 provider 파일은
    `required`, 나머지는 `optional`이다. 박스가 고정되지 않으면 생성이 실패한다. 박스 내부(OS 패키지)는 열거하지 않는다.
  - *택하지 않은 대안:* (a) `box_version`만: 새 호스트에서 실패하거나(Vagrant Cloud에 0.3.6 없음), 느슨한 제약이면 옛 1.1.0이
    0.3.x보다 높게 선택된다; (b) `.box` 직접 URL + `box_download_checksum`: Vagrant가 저장소 해시를 직접 강제하지만 박스가
    버전 `0`으로 추가되어 `box_version`을 쓸 수 없고 이미 설치된 0.3.x 박스와도 맞지 않는다; (c) 저장소 해시 없이 카탈로그
    checksum만: 카탈로그를 장악한 쪽이 박스와 checksum을 함께 바꿀 수 있다.
  - *잔여 위험:* `vagrant-box-pin.py`와 Vagrant가 카탈로그를 각각 읽으므로 그 사이에 바뀐 카탈로그는 잡지 못한다.
    `scripts/up.sh` 없이 `vagrant up`만 쓰면 정확한 버전과 카탈로그 checksum에만 의존한다. 카탈로그는 프로젝트 자체 Pages
    도메인(`cne.io.kr`)으로 리다이렉트된다.
  - *업그레이드·다른 박스:* `BOX_NAME`은 `configs/cluster.env`에서 계속 바꿀 수 있지만 고정과 함께만 바꾼다. `BOX_NAME`·
    `BOX_VERSION`·`BOX_URL`을 함께 바꾸고, `.box` 잠금 줄을 새 버전의 카탈로그 checksum으로 교체하고(릴리스 `BOX-SHA256SUMS`와
    대조), `VERSIONS.md`의 "Ubuntu Box" 행을 고친다. 모두 일치할 때까지 게이트가 실패한다. 버전 올림은 설계 변경이며, 기존 VM은
    다시 만들 때까지 원래 박스를 유지한다.

- **D-UPS-14, Flink jar 바꿔치기 게이트(#103, 2026-12-08):** Flink 커넥터 jar 4개는 더 이상 파드 시작 때 차트가
  받지 않는다. `images/flink/Dockerfile`이 `curl -fsSL -o /opt/flink/lib/<jar> <repo1.maven.org URL>`로 이미지에 넣고,
  같은 `RUN` 안에서 `set -eu` 아래 `printf '%s\n' '<sha256>  <경로>' ... | sha256sum -c -`로 검증한다. 그래서 이미지
  빌드(`.github/workflows/flink-image.yml`, `images/flink/**`를 바꾸는 PR과 `main` push)는 해시 불일치 시 빌드 시점에
  실패한다. 그러나 상시 CI에는 이 구조를 보장하는 것이 없었다: 해시 줄 없는 다운로드를 추가하거나, 검사를 옮기거나 지우거나,
  `|| true`로 가려도 경로 필터가 걸린 빌드만 알아채거나 아무것도 알아채지 못했다.
  - *정적 게이트(모든 PR, `make validate`):* `check-upstream-artifacts.py`가 모든 `Dockerfile*`, `dockerfile`,
    `dockerfile.*`, `*.Dockerfile`, `*.dockerfile`, `Containerfile*`, `containerfile`, `containerfile.*`(`*.dockerignore`
    제외)을 `scripts/ci/dockerfile_verified_downloads.py`에 넘긴다.
    **줄·문자 규칙:** 파일을 바이트로 읽어 엄격한 UTF-8로 디코딩하고(잘못된 바이트는 실패, 앞의 UTF-8 BOM은 BuildKit처럼 버림),
    줄은 `\n`으로만 나누며 줄 끝 `\r` 하나는 버린다(CRLF 허용). Python과 BuildKit은 다른 줄바꿈과 공백 판정에서 다르게 동작하므로
    (BuildKit은 빈 줄·주석 줄을 판단할 때 Go `unicode.IsSpace`로 자른다), 검사하는 모든 Dockerfile은 탭·줄바꿈·줄 끝 `\r` 외의
    제어 문자(C0, DEL, C1), 그 밖의 Go 공백 문자(U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000),
    앞의 BOM이 아닌 U+FEFF가 있으면 실패하고, 다운로드 `RUN`이 있는 Dockerfile은 ASCII만 허용한다. 다운로드가 없는 Dockerfile의
    한국어 주석 같은 비 ASCII 텍스트는 그대로 허용된다. 검사하는 모든 Dockerfile은 또한 `escape`·`check` 파서 지시어와, 정확히
    `docker/dockerfile:1`(Manager 이미지 두 개가 사용)이 아닌 `syntax` 지시어가 있으면 실패하며(앞쪽 주석 블록에서 키는 대소문자
    무시, `=` 앞뒤 공백 허용으로 찾음; 고정된 다른 `docker/dockerfile` 버전을 포함해 다른 `syntax` 값은 설계상 거부하며, 바꾸려면
    `ALLOWED_SYNTAX`를 검토된 변경으로 고친다), 앞쪽의 `//` 지시어 줄(BuildKit은 `#!` 줄 뒤의 `// syntax=`도 읽는다)과 `syntax` 키가
    있는 JSON 객체 파일(BuildKit의 또 다른 syntax 감지 형태)도 실패한다. 순수 ASCII가 아닌 지시어 키워드도 실패한다(BuildKit은 Go `strings.ToLower`로 키워드를
    소문자화하며 U+0130은 `i`, U+212A는 `k`가 된다). 파서도 Go 공백 집합 전체로 자르므로 이 거부 목록을 나중에 완화해도
    BuildKit과 맞는다. 이 규칙 아래에서 게이트는 BuildKit과 같이 지시어를 이어 붙인다: 줄 끝 백슬래시는 이어쓰기이고, 다음 줄은 구분자 없이
    붙으며, 이어쓰기 안의 빈 줄·주석 줄은 지시어를 끝내지 않고 건너뛴다(게이트 자신의 Dockerfile 검사도 같은 파서를 쓴다). 다운로드 `RUN`은 따옴표와
    백슬래시를 지운 뒤에도 `curl`이나 `wget`이 나오는 `RUN`이다(`c'u'rl`). 다운로드 `RUN`은 `set -e`(`-eu`, `-o errexit`)로
    시작하고 `set +e`/`set +o errexit`를 쓰지 않아야 한다. 다운로드는 `curl -f... -o <절대 경로> <url>` 또는
    `wget -O <절대 경로> <url>`이며 URL은 `repo1.maven.org`의 `https`(userinfo·포트·쿼리·프래그먼트 없음)이고 basename이 출력
    이름과 같아야 한다. 모든 다운로드 뒤에 `printf '%s\n' ... | sha256sum -c -` 파이프라인이 정확히 하나 있고 `;` 사이에 단독으로
    서야 한다(앞뒤 `&&`·`||` 금지, 뒤 파이프 단계 금지, `--ignore-missing` 금지; `sha256sum`이 마지막 단계라 `pipefail`은 요구하지
    않음). 다운로드마다 64 hex 줄이 정확히 하나이고 모든 줄이 다운로드를 가리킨다(고아·중복 금지, 두 `RUN`이 같은 파일을 받는 것도
    금지). `set`, `curl`, `wget`, `printf`, `sha256sum`, `mkdir`, `chown`, `chmod`만 허용하고(검사 뒤에는 마지막 셋만),
    `true`, `:`, `exit`, `mv`, `cp`, 리다이렉션, `$`/백틱 확장, 주석, heredoc, exec 형식은 실패한다.
    **파일 허용 목록:** 다운로드 `RUN`이 있는 파일은 `FROM`이 리터럴 `image@sha256:<64 hex>`인 스테이지 하나만 가질 수 있고, 그 밖에는
    `ARG`(`ALLOWED_ARGS`의 이름, 현재 `VCS_REF`; 빌드 인자는 `RUN`의 환경 변수가 되므로, 예: `PATH`), `LABEL`, `USER`, 다운로드
    `RUN`만 허용한다. 다른 지시어(`ENV`, `COPY`, `ADD`, `WORKDIR`, 다른 `RUN`, `ONBUILD`, `SHELL`, `HEALTHCHECK`, `VOLUME` 등), 두 번째
    스테이지, 어디서든 heredoc(`<<`), 파서 지시어(`# syntax=`, `# escape=`, `# check=`)는 검토된 변경으로 게이트를 넓혀야 한다는
    메시지와 함께 실패한다. 줄·문자 규칙을 통과한 파일에는 다운로드 앞에 심(가짜 `sha256sum`, `PATH` 변경, `.curlrc`, 먼저
    복사한 jar)을 두거나, 경로를 어떻게 쓰든 이후 `/opt/flink/lib`에 쓸 수 있는 지시어가 남지 않는다. `Dockerfile*`에서는 예전의 느슨한 허용(모든 출력에 해시 줄이 있고 명령
    어딘가에 `sha256sum -c`가 있음)을 대체한다. 셸 스크립트 규칙은 그대로다.
  - *리뷰 후속(2026-12-08):* 이 게이트의 첫 버전(커밋 `bf810c2`)은 이어쓰기 안의 공백만 있는 줄을 지시어의 끝으로 보았고(BuildKit은
    건너뛰므로 `... | sha256sum -c - \` + 빈 줄 + `LABEL x=1 || true`가 게이트를 통과하고 검사가 가려진 채 빌드됨), 다운로드 뒤
    지시어만 경로 표기 차단 목록으로 검사했다. 수정본(`4952f9a`)의 재검토에서는 Python의 `splitlines()`/`strip()`이 BuildKit과
    달리 단독 `\r`, 폼 피드, 수직 탭, `\x1c`, U+2028, `#` 앞의 `\x1f`에서 줄을 나누거나 잘라서
    `... | sha256sum -c - <구분자>LABEL x=1 || true`가 다시 게이트를 통과하고 BuildKit은 이를 `RUN`에 붙였다. 이제 게이트는 위의
    줄·문자 규칙과 파일 허용 목록을 쓴다. 세 번째 리뷰(`8501c7f`)에서는 파서가 스페이스와 탭만 잘랐지만 BuildKit은 Go
    `unicode.IsSpace`로 자르므로, 다운로드가 없는 Dockerfile에서 `\x0b# x`, `\u3000# x`, NBSP만 있는 줄 같은 이어쓰기 줄이 게이트에서는
    `RUN`을 끝냈고 BuildKit은 건너뛰고 다음 줄을 붙여 `curl ... | sh`(또는 jar 다운로드라 파일이 다운로드 파일로 인식조차 안 됨)를
    숨겼다. 이제 파서는 Go 집합으로 자르고 그 문자들은 거부된다. 네 번째 리뷰(`f72d3a6`)에서는 다운로드가 없는 Dockerfile이 여전히
    `` # escape=` ``를 선언할 수 있어 BuildKit은 백틱으로, 게이트는 `\`로 줄을 이어 `curl ... | sh`가 숨겨졌고(`main`에도 있던 문제),
    `ONBU\u0130LD` 같은 키워드가 BuildKit에는 실제 지시어였다. 이제 위의 지시어·키워드 규칙이 검사하는 모든 Dockerfile에 적용된다.
    네 리뷰의 재현 사례는 모두 음성 픽스처이고, 게이트 self-test가 빈 줄·폼 피드·전각 공백·백틱 escape 형태를 덮는다.
  - *바꿔치기 테스트(오프라인, `make validate`에 포함):* `tests/test_dockerfile_verified_downloads.py`가 실제 Dockerfile에서
    해시 목록을 뽑고, 임시 디렉터리 아래 그 이름으로 틀린 바이트의 파일을 만든 뒤, Dockerfile 자신의
    `printf ... | sha256sum -c -` 파이프라인(경로를 바꿔 `sh`로, `sha256sum`이 있을 때)과 `hashlib` 재구현을 실행한다: 둘 다
    실패하고, 파일이 없을 때도 실패한다. 픽스처 jar의 해시를 Dockerfile 텍스트에 주입하면 게이트는 여전히 통과하고 두 검사도
    통과하며, 한 바이트를 뒤집으면 그 jar를 지목하며 실패한다. 규칙 표의 음성 픽스처 76개와 줄 구분자·제어 문자·인코딩·따옴표 다운로더 테스트가 두 독립 리뷰의 재현 사례를 포함해 위 규칙을 덮는다.
  - *파서 하나:* `generate_sbom.py`가 같은 모듈로 Flink jar 컴포넌트를 읽는다(호스트 허용 목록은 게이트 몫이라 적용하지
    않음). 그래서 SBOM과 게이트가 Dockerfile을 다르게 읽을 수 없다. 현재 Dockerfile의 SBOM 컴포넌트는 바뀌지 않았다.
  - *채택하지 않은 대안:* (a) 모든 PR에서 Flink 이미지를 빌드(경로 필터 제거): 실제 바이트를 매번 대조하지만 PR마다 베이스
    이미지와 jar를 내려받고 모든 실행에 Maven·레지스트리 이그레스가 필요하며, 검사가 통과한 뒤 이후 레이어가 검증된 jar를
    바꾸는 것은 여전히 알아채지 못한다; (b) 별도 검사 스크립트나 워크플로: `Dockerfile*`을 이미 담당하는 업스트림 아티팩트
    게이트에 Dockerfile 규칙을 두어 `RUN` 다운로드 허용 여부를 한 곳에서 결정한다.
  - *남은 공백:* Dockerfile 텍스트에 대한 정적 검사다. 바이트 대조는 이미지를 빌드할 때(경로 필터 워크플로)만 일어난다. 이미지
    바꿔치기(차트가 고정한 이미지의 다른 digest)는 아래 D-UPS-15가 덮는다; 새 digest는 VERSIONS.md도 함께 고치는 별도
    차트 PR에서 채택한다. 실행 시점에 이름을 조립한 다운로더(`c${x}url`)나 다른 언어 안의 다운로드는 다운로드 `RUN`으로 인식하지
    못하므로, 그런 다운로드만 있는 Dockerfile은 이 검사 밖이다(인식된 다운로드 `RUN`이 있는 파일에서는 허용 목록에 걸려 실패).
    호스트 허용 목록은 한 항목이며, 새 호스트·지시어·`ARG` 이름은 `ALLOWED_HOSTS`, `ALLOWED_INSTRUCTIONS`, `ALLOWED_ARGS`의 검토된
    수정이다.
  좁은 예외 하나(#777): `apk add --no-cache name=version-rN ...`만 있는 `RUN`은 패키지 이름이 `curl`이어도 다운로드가
  아니라 서명된 패키지 설치입니다. 다른 플래그, 명령, 연산자가 있으면 규칙이 그대로 적용됩니다.

- **D-UPS-15, 이미지 digest 바꿔치기 게이트(#103, 2026-12-08):** 배포 이미지 digest는 이제 존재만이 아니라
  `VERSIONS.md`에 기록된 값과 같아야 한다.
  - *닫은 공백:* 이전에는 `check-pin-enforcement.py`가 배포 이미지마다 형식이 맞는 digest가 있는지만 보고,
    `check-version-consistency.py`는 이미지 열에 `repo:tag@sha256:`가 있는 행에 대해서만 렌더된 digest를 `VERSIONS.md`와
    비교했다. 8개 행(VictoriaMetrics, vmalert, Alertmanager, Grafana, Beluga Flink, Beluga dbt, Manager domain-api,
    Manager web)은 digest를 비고 문장에만 두었고, dbt DAG 참조 두 곳(`image="...@sha256:..."`)은 버전 검사가 아예 읽지
    않았다. 그래서 차트 값·템플릿·DAG에서 그 digest를 형식이 맞는 다른 digest로 바꿔도 CI를 통과했다(변경 전
    `origin/main`에서 Grafana로 재현: `Pin enforcement OK`, 버전 일치 오류 없음).
  - *규칙:* `check-pin-enforcement.py`(`make validate`, 모든 PR)가 이미 모으는 모든 이미지 참조(48/64GB 프로파일을 포함한
    두 차트 렌더, 평문 GitOps 매니페스트, Airflow DAG `image=` 리터럴: 현재 26개, 모두 digest 고정)에 대해 각
    `repo:tag@digest`가 `VERSIONS.md` 표 행의 백틱 `repo:tag@sha256:<64 hex>` 고정과 같기를 요구한다. 고정과 다른 digest는
    "digest substitution", repo:tag에 고정이 없는 digest 고정 이미지는 "not recorded", 한 repo:tag에 digest가 둘 이상
    기록되면 모호함으로 실패한다. 위 8개 행은 이제 digest를 이미지 열에 두고(비고는 더 이상 반복하지 않음), 그래서
    `check-version-consistency.py`도 렌더된 차트에 대해 이들을 비교한다. 그 검사는 이제 DAG kwarg 형태
    `image="..."`도 읽고 주석 줄은 건너뛴다; 이전에는 dbt DAG의 태그만 있는 주석(`# Deployment image: ...`, 그 검사기를
    위해 둔 것)만 보고 실제 배포 리터럴은 보지 못했다.
  - *모든 Application의 values 계층(리뷰 수정):* 고정 렌더는 차트 기본값과 `--set`만 써서, 일부 Application만 읽는 values
    파일(`values-kakao.yaml`, `gitops/values/*`)의 오버라이드는 렌더되지 않았다; 첫 리뷰가 Kakao `beluga-platform`
    Application이 배포하는 `values-kakao.yaml`에서 Grafana digest를 바꿔치기해도 게이트가 통과함을 재현했다. 이어 두 번째
    리뷰는 고정 디렉터리 읽기가 Application을 놓침을 보였다: Kakao 루트는 `gitops/apps`를 (Kustomization이 아닌) 평범한
    ArgoCD 디렉터리 소스로 읽고 ArgoCD는 `.json`도 읽으므로, `ci/digest.yaml`을 읽는 `gitops/apps/beluga-extra.yml`이나
    `csp/kakao-cloud/gitops/apps/beluga-extra.json`이 통과했다. 이제 게이트는 루트 Application이 실제로 배포하는 것을
    찾는다. app-of-apps 루트 진입점을 부트스트랩 스크립트에서 가져와(`scripts/gitops/01-argocd-bootstrap.sh`의
    `DEFAULT_APP_OF_APPS`, `csp/*/scripts/*.sh`의 `BELUGA_APP_OF_APPS`; 현재 `gitops/apps/app-of-apps.yaml`,
    `gitops/profiles/full`, `csp/kakao-cloud/gitops/app-of-apps-kakao.yaml`) 부트스트랩과 같이 읽는다(디렉터리는
    `kubectl kustomize` 후 root 라벨 Application 하나, 파일은 그대로). 모든 Application의 각 소스를 따라간다:
    `gitops/charts/<chart>` 경로는 그 소스의 `helm.valueFiles`(및 `parameters`, `values`, `valuesObject`)를 순서대로 써서
    렌더하고, 다른 경로는 ArgoCD 의미로 읽는다 — 디렉터리에 kustomization이 있고 명시적 `directory:` 블록이 없으면
    `kubectl kustomize`, 아니면 디렉터리 의미(`*.yaml`, `*.yml`, `*.json`을 읽고, ArgoCD가 평가할 `*.jsonnet`은 제외되지
    않으면 실패; `recurse`, `{a,b}` 중괄호를 포함한 `include`/`exclude` glob) — 거기서 찾은 Application을 다시 따라간다(그 밖의 문서는 이미지를 스캔). 현재 차트 렌더
    6개(Vagrant 기본, Vagrant full 프로파일, Kakao, 각각 `beluga-platform`과 `beluga-data`). 다음이면 실패한다(fail
    closed): 루트 진입점이 없거나 디렉터리 진입점에 root Application이 정확히 하나가 아님; 루트 진입점이 3개보다, 렌더가
    6개보다 적음; 경로 소스가 다른 저장소를 가리킴; 이 저장소의 경로 소스가 어느 수준(루트, 자식, 중첩)에서든
    `HEAD`가 아닌 `targetRevision`을 가짐(현재 모두 `HEAD`; 다른 리비전은 게이트가 렌더하지 않은 트리를 배포함); 게이트가 렌더하지 않는 source·`helm`·`directory` 옵션; `valueFiles`
    항목이 없거나 오버레이 집합(`gitops/values/**`와 그 차트 자신의 `values*.yaml`, 그래서 `ci/*.yaml` 등 다른 차트 파일은
    거부) 밖; 그 집합의 오버레이(차트의 `values.yaml` 제외)를 어떤 Application도 읽지 않음; 어떤 소스가 읽는 디렉터리 아래의
    `*.yaml`·`*.yml`·`*.json`·`*.jsonnet` 파일을 어느 소스도 읽지 않고 어느 디렉터리 소스도 제외하지 않음.
  - *바꿔치기 테스트(`make validate`):* `tests/test_image_digest_lock.py`가 (a) 저장소에서 통과하고, (b) 배포 참조 26개
    각각의 digest를 바꿔 그 이미지를 지목하는 바꿔치기 오류를 기대하며, (c) `gitops/`를 임시 디렉터리로 복사해 차트 값
    (Grafana, Trino), 차트 템플릿(Flink 두 위치 중 하나), DAG 리터럴(dbt)의 digest 하나를 바꾸고 실제 수집 경로(helm 렌더,
    평문 매니페스트, DAG ast 스캔)를 돌려 게이트 실패를 기대하고, (d) `VERSIONS.md` 고정만 바꾸기(Trino), 행의 digest
    지우기(Grafana), 배포 태그에 두 번째 digest 추가가 각각 실패함을 기대하며, (e) `values-kakao.yaml`(Grafana),
    `gitops/values/domain-kakao.yaml`, `gitops/values/shop-generator-lab.yaml`(Trino)에 이미지 오버라이드를 덧붙여 그
    오버라이드가 렌더되고 게이트가 실패함을 기대하고, (f) 어떤 Application도 읽지 않는 오버레이와 존재하지 않는
    `valueFiles` 항목이 실패하며, (g) Application 렌더 수가 발견된 Application의 저장소 안 차트 소스 수와 같고 루트 진입점
    세 개가 발견됨을 확인하고, (h) 두 번째 리뷰의 재현: `ci/digest.yaml`을 읽는 추가 Application을
    `gitops/apps/beluga-extra.yml`(Kakao 디렉터리 소스만 읽음)과 `csp/kakao-cloud/gitops/apps/beluga-extra.json`으로 두면
    오버레이 집합 밖으로 실패하고, 같은 Application에 `parameters` digest 오버라이드를 주면 렌더되어 잠금이 실패하며,
    (i) 어느 소스도 읽지 않는 하위 디렉터리의 매니페스트가 실패하고, (j) 루트(`gitops/apps/app-of-apps.yaml`,
    `app-of-apps-kakao.yaml`)나 자식(`beluga-platform.yaml`, 기본과 Kakao)의 40자 hex `targetRevision`이 실패하며,
    (k) `gitops/apps`(Kakao 디렉터리 소스가 읽음)나 `csp/kakao-cloud/gitops/apps`의 `beluga-extra.jsonnet`이 실패한다.
  - *증명하는 것:* 단일 원천에 검토되어 들어가지 않은 배포 digest는 저장소의 Application이 쓰는 모든 values 계층에서 CI를
    실패시키므로, 차트 값·템플릿·DAG·그 Application이 읽는 values 오버레이에서의 바꿔치기는 더 이상 values만의 수정일 수
    없다; digest를 바꾸려면 `VERSIONS.md`도 같이 바꿔야 하고 리뷰어가 그것을 본다. 한계: 스크립트가
    `DEFAULT_APP_OF_APPS`/`BELUGA_APP_OF_APPS`로 지정하지 않은 경로로 적용한 루트(예: 손으로 한 `kubectl apply`)는 발견하지
    못한다; ArgoCD glob 일치는 `fnmatch`와 `{a,b}` 중괄호로 근사한다; 읽기-또는-제외 규칙에서 Kustomize 입력은 `resources`로만
    추적한다(생성기나 컴포넌트가 쓰는 파일은 읽기 집합에 없어 조용히 통과하지 않고 그 규칙에 걸린다), Application 자체는
    `kubectl kustomize` 전체 출력에서 가져온다; Jsonnet은 평가하지 않는다(디렉터리 소스가 읽을
    `*.jsonnet` 파일은 실패, `directory.jsonnet` 옵션은 거부), 플러그인 소스는 지원하지 않는 옵션으로 거부한다(`gitops/charts/<chart>` 경로에서는 D-UPS-16부터, 아래 참고); Git 밖에서 주는 값(라이브 `argocd app set`, 부트스트랩 사전 렌더)은 보지 못한다. *증명하지 않는 것:* 이미지
    바이트를 가져오지 않는다. CI는 배포 이미지를 pull하지 않는다; pull한 내용을 digest와 대조하는 것은 컨테이너 런타임(내용
    주소 지정)이며 이 저장소는 그것을 테스트하지 않는다. `VERSIONS.md`의 digest가 맞는 값인지는 판단하지 않는다(리뷰와 3.2절의
    해석 증거의 몫). 여기서는 범위 밖: 부트스트랩 스크립트가 GitOps 이미지 인벤토리 밖에서 설치하는 이미지(Barman Cloud
    플러그인 오버레이, 업스트림 오퍼레이터 매니페스트가 들여오는 이미지, 당시 태그만 있던 `scripts/cluster/10-dnsmasq.sh`의
    `busybox:1.36` DNS 점검 파드; 아래 D-UPS-17 참고). (Dockerfile `FROM` 베이스는 여기서 digest 존재만 검사했고, 아래 D-UPS-16이
    `VERSIONS.md`에 묶는다.)
  - *채택하지 않은 대안:* (a) CI에서 각 digest를 레지스트리에 해석(`crane digest` / `docker buildx imagetools inspect`):
    업스트림에서 움직인 태그는 잡겠지만 매 실행 26개 이미지의 레지스트리 이그레스, 새 허용 목록 호스트와 새 도구가 필요하고,
    움직인 태그는 저장소 안의 바꿔치기가 아니다; (b) CI에서 모든 이미지를 digest로 pull: 무겁고(수 GB) 저장소 고정이 아니라
    런타임의 digest 검사를 증명한다; (c) 별도 digest 잠금 파일: `VERSIONS.md`가 이미 단일 원천이고 대부분의 digest를 이미
    담고 있었다.

- **D-UPS-16, Dockerfile 베이스 잠금과 렌더하지 않는 Application 형태(#103, 2026-12-08):** D-UPS-15가 남긴 두 공백을
  닫는다.
  - *닫은 공백(베이스):* `check-pin-enforcement.py`는 `images/`·`demo/`·`manager/packages/` 아래 이름이 정확히
    `Dockerfile`인 파일의 `FROM`에 리터럴 `tag@sha256:` digest가 있는지만 검사했다. 베이스 digest를 다른 유효 digest로
    바꿔도 CI가 통과했다. `VERSIONS.md`에는 다섯 Dockerfile의 베이스 digest가 하나도 없었다(`python:3.12-slim`에는
    GitOps 매니페스트용 digest만 있었고, 두 Dockerfile의 digest와 모두 다르다).
  - *규칙(베이스):* 공급망 게이트가 검사하는 모든 Dockerfile(`check-upstream-artifacts.py`의 탐색: `Dockerfile*`,
    `dockerfile`, `dockerfile.*`, `*.Dockerfile`, `*.dockerfile`, `Containerfile*`, `containerfile`, `containerfile.*`,
    `*.dockerignore` 제외, D-UPS-16 당시 `terraform`·`.terraform`·`node_modules`·`.git`·`.claude` 밖의 어디든; 이후 베이스
    잠금의 탐색은 바뀌었다: D-UPS-18이 `terraform` 제외를 없애고 내용 기반 탐지를 더했으며, D-UPS-19가 디렉터리 건너뛰기
    목록을 Git의 무시 규칙으로 바꿨다. `check-upstream-artifacts.py` 자체는 여전히 이 목록을 쓴다)을
    `dockerfile_verified_downloads.py`(D-UPS-14)의 BuildKit 일치 파서로 읽고, 그 문자·지시어·키워드 규칙을 적용한다.
    `FROM`, `COPY --from=`, `RUN --mount=...,from=`에서 빌드 입력으로 쓰는 외부 이미지는 각각 리터럴
    `repo:tag@sha256:<64 hex>`이어야 하며, `VERSIONS.md` 표 행에 백틱 토큰 `<Dockerfile 경로> FROM <repo:tag@sha256:...>`로
    적힌 그 Dockerfile의 기록 하나와 같아야 한다. 기록이 Dockerfile 단위인 이유는 하나의 가변 태그가 파일마다 다른
    digest로 고정될 수 있기 때문이다(`python:3.12-slim`: `images/dbt/Dockerfile`은 GitOps 매니페스트·
    `demo/clickstream-gen/Dockerfile`과 다른 digest). 스테이지 이름(대소문자 무시, 앞선 스테이지만), `COPY --from=`의 스테이지
    번호, `scratch`는 내부다. 실패 조건: 다른 digest("base digest substitution", 다른 Dockerfile에만 기록된 digest 포함);
    기록 없는 베이스; 태그만·digest만·해석 불가 베이스; `COPY --from=`이나 마운트 `from=`의 변수; 첫 `FROM` 앞에 선언된
    전역 `ARG`의 리터럴 기본값을 쓰는 `$NAME`/`${NAME}` 외의 `FROM` 변수(해석된 기본값도 같은 규칙을 통과해야 함);
    `--platform=` 외의 `FROM` 플래그; 형식이 틀린 기록; 한 Dockerfile에서 한 태그에 digest 두 개 기록; 어떤 Dockerfile도
    쓰지 않는 기록(stale); Dockerfile 5개 또는 외부 베이스 7개 미만. 배포 이미지 잠금(D-UPS-15)은 이 토큰을 읽지 않는다.
  - *추가한 기록(값 변경 없음):* 토큰은 각 Dockerfile이 빌드하는 이미지 행의 비고 열에 있고, digest는 Dockerfile에서
    그대로 복사했다: Beluga Flink(`images/flink/Dockerfile`, `flink:2.3.1-scala_2.12-java17`), Beluga dbt
    (`images/dbt/Dockerfile`, `python:3.12-slim`), Beluga Manager domain-api(`node:22-alpine`, build·runtime 스테이지; #757로 대체됨: `node:26.15.1-alpine`),
    Beluga Manager web(`node:22-alpine` build, `nginx:1.31.9-alpine` runtime; #757로 대체됨: `node:26.15.1-alpine`, `nginx:1.31.11-alpine`), Python(`demo/clickstream-gen/Dockerfile`,
    `python:3.12-slim`). 컴포넌트 행은 추가하지 않았다: 새 행은 라이선스 정책·라이선스 변경 리뷰·`NOTICE`·릴리스 SBOM에서
    새 컴포넌트가 되며(Node.js와 nginx는 정책 목록에 없는 라이선스), 이는 이 잠금이 아니라 소유자 결정의 몫이다.
  - *규칙(Application 형태):* 루트 진입점에서 닿는 모든 Application은 게이트가 렌더하는 형태여야 한다: `spec.source`와
    `spec.sources` 중 정확히 하나, 각 소스는 이 저장소의 `path`를 가짐; `gitops/charts/<chart>` 경로는 `repoURL`,
    `targetRevision`, `path`, `helm`만, 다른 경로는 `repoURL`, `targetRevision`, `path`, `directory`만 허용.
    `spec.sourceHydrator`(ArgoCD가 다른 브랜치·경로의 hydrate된 매니페스트를 배포), 원격 `chart:` 소스(이미지를 렌더하지
    않음), `path` 없는 소스(ref 전용, OCI), 차트 경로의 `plugin`·`kustomize`·`directory`·`ref`(전에는 차트 경로가 옵션
    검사를 건너뜀), 루트 진입점이나 읽는 디렉터리의 `ApplicationSet`은 fail closed. 현재는 어느 것도 쓰지 않는다.
  - *테스트(`make validate`):* `tests/test_dockerfile_base_lock.py`가 다섯 Dockerfile과 `VERSIONS.md`를 임시 루트에 복사해
    실제 스캔을 돌린다: 저장소는 Dockerfile 5개의 베이스 7개로 통과; `FROM` digest 7개 각각을 뒤집으면 그 파일과 줄을
    지목하며 실패; `images/dbt/Dockerfile`에 demo digest를 쓰면 실패; 태그만 있는 베이스 실패; 기록과 같은 `ARG` 기본값은
    통과, 뒤집은 기본값·기본값 없는 `ARG`·`${BASE:-x}`는 실패; `VERSIONS.md` 기록을 뒤집거나 지우면 실패; 새
    `images/extra/Containerfile`은 기록 없음으로 실패; 지운 Dockerfile의 기록은 stale로 실패;
    `COPY --from=nginx:1.31.9-alpine` 실패. `tests/test_image_digest_lock.py`는 실제 Application에 자식(기본·Kakao)과
    Kakao 루트의 `spec.sourceHydrator`, 원격 차트, `plugin` 옵션, `source`와 `sources` 동시 지정을, `gitops/apps`와
    `csp/kakao-cloud/gitops/apps`에 `ApplicationSet`을 넣어 각각 실패함을 확인한다. 게이트 자체 테스트도 인라인 픽스처로
    같은 규칙을 덮는다.
  - *증명하는 것:* Dockerfile의 베이스 digest를 바꾸려면 리뷰어가 보는 `VERSIONS.md`도 같이 바꿔야 하고, 게이트가 렌더하지
    않는 Application 형태는 게이트를 지나 배포될 수 없다. *증명하지 않는 것:* 베이스 이미지를 pull하지 않는다(이미지 빌드
    시 BuildKit이 pull한 내용을 digest와 대조); 빌드 시점의 `--build-arg` 재정의는 보지 못한다(현재 다섯 Dockerfile 중
    `FROM`에 `ARG`를 쓰는 것은 없음; 저장소의 빌드 호출은 아래 D-UPS-18이 검사); 베이스 이미지의 `ONBUILD` 트리거는
    검사하지 않는다(저장소 자체 Dockerfile의 ONBUILD는 D-UPS-18이 거부); 기록된 digest가 맞는 값인지는 판단하지 않는다.
  - *채택하지 않은 대안:* (a) 베이스 이미지마다 컴포넌트 행: 위 참고(라이선스 정책, `NOTICE`, SBOM); (b) 배포 이미지
    잠금과 공유하는 `repo:tag`당 단일 고정: `python:3.12-slim`은 정당하게 세 digest로 고정되어 있어 버전 변경을 강요하며,
    이 단계는 버전을 바꾸지 않는다; (c) 별도 베이스 잠금 파일: `VERSIONS.md`가 단일 원천으로 남는다.

- **D-UPS-17, 부트스트랩 이미지 잠금과 업스트림 이미지 인벤토리(#103, 2026-12-08):** D-UPS-15가 남긴 마지막 공백,
  부트스트랩·클러스터 스크립트가 ArgoCD 렌더 밖에서 설치하는 이미지를 닫는다.
  - *인벤토리(2026-12-08), 저장소 텍스트.* `scripts/`와 `csp/` 아래 부트스트랩 자체 파일에 적힌 이미지:

    | 위치 | 이전 참조 | 쓰임 | 이전 상태 | 고정이 버전을 바꾸는가 |
    |---|---|---|---|---|
    | `scripts/cluster/10-dnsmasq.sh` | `busybox:1.36` | `kubectl run --image=` Pod DNS 점검 | 태그만 | 아니오: `1.36` 태그를 현재 인덱스 digest로 고정 |
    | `scripts/ops/seaweedfs-fsync-crash-test.sh` | `docker.io/chrislusf/seaweedfs:4.41` | `ctr run` 랩 하네스의 `IMAGE` 기본값 | 태그만 | 아니오: 배포 중인 SeaweedFS 4.41 digest |
    | `scripts/gitops/barman-cloud-plugin/plugin-deployment.yaml` | `ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0@sha256:6404...` | 플러그인 매니페스트 위 Kustomize 오버레이 | digest; `VERSIONS.md`에는 맨 `@sha256:` 비고 | 아니오 |
    | `scripts/gitops/barman-cloud-plugin/sidecar-image.yaml` | `...plugin-barman-cloud-sidecar:v0.16.0@sha256:c669...`(Secret 안 base64) | 플러그인이 주입하는 사이드카 | digest; 맨 `@sha256:` 비고 | 아니오 |

  - *인벤토리, SHA-256으로 잠긴 업스트림 아티팩트 안.* 부트스트랩은 이것들을 `fetch_verified`로 받는다
    (`configs/upstream-artifacts.sha256`). 잠금은 바이트와 그 안의 참조를 고정하지만, 태그만 있는 참조는 그 뒤의
    이미지를 고정하지 않는다:

    | 아티팩트(적용 방식) | 이미지 | 고정? |
    |---|---|---|
    | Argo CD v3.5.0 `install.yaml`(`kubectl apply`) | `quay.io/argoproj/argocd:v3.5.0`, `ghcr.io/dexidp/dex:v2.45.0`, `public.ecr.aws/docker/library/redis:8.2.3-alpine` | 태그만 |
    | cert-manager v1.21.1(`kubectl apply`) | `quay.io/jetstack/cert-manager-{controller,cainjector,webhook,acmesolver}:v1.21.1` | 태그만 |
    | CNPG 1.30.0(`kubectl apply`) | `ghcr.io/cloudnative-pg/cloudnative-pg:1.30.0`(PostgreSQL 오퍼랜드는 각 Cluster의 digest 고정 `imageName`) | 태그만 |
    | Barman Cloud 플러그인 v0.16.0(Kustomize 오버레이) | `plugin-barman-cloud:v0.16.0`, `plugin-barman-cloud-sidecar:v0.16.0` | 오버레이의 digest로 대체 |
    | Strimzi 1.1.0(`kubectl apply`) | `quay.io/strimzi/operator:1.1.0`(오퍼레이터, entity operator), `quay.io/strimzi/kafka:1.1.0-kafka-4.3.0`(브로커; 4.2.0·4.2.1도 나열), `kafka-bridge:1.0.0`, `kaniko-executor`·`buildah`·`maven-builder` `:1.1.0` | 태그만 |
    | APISIX Ingress Controller 2.2.0 `config/crd/bases` CRD 12개(`kubectl apply --server-side`, #757) | 없음(컨트롤러와 ADC 사이드카는 차트 이미지, VERSIONS.md에서 digest 고정) | - |
    | Cilium 1.20.0 차트(`helm upgrade --install`) | `cilium`·`operator-generic` `:v1.20.0`, `cilium-envoy:v1.37.5-...` | digest(차트 값) |
    | MetalLB 0.16.1 차트(Vagrant만) | `quay.io/metallb/{controller,speaker}:v0.16.1`, `quay.io/metallb/frr-k8s:v0.0.25`, `quay.io/frrouting/frr:10.4.3` | 태그만 |
    | Flink Kubernetes Operator 1.16.1 차트 | `ghcr.io/apache/flink-kubernetes-operator:1c895a3` | 태그만(커밋 태그) |
    | k3s v1.36.6+k3s1 바이너리(amd64, arm64) | 실행: `rancher/mirrored-coredns-coredns:1.14.7`, `rancher/local-path-provisioner:v0.0.37`, `rancher/mirrored-library-busybox:1.37.0`, `rancher/mirrored-metrics-server:v0.9.0`, `rancher/mirrored-pause:3.10.2`; 나열됐지만 비활성·미사용: `klipper-helm`, `klipper-lb`, `traefik` | 태그만 |
    | Helm CLI tarball, k3s `install.sh`, Vagrant 박스 | 저장소가 pull하는 것 없음(박스의 사전 적재 이미지는 검사하지 않음) | - |

    업스트림 매니페스트와 차트는 모두 `fetch_verified`로 받으며, 이 함수는 실행 시 잠금에 없는 URL과 SHA-256 불일치를
    거부한다. 정적으로는 `check-upstream-artifacts.py`가 리터럴 URL을, `tests/test_cnpg_barman_plugin.py`가
    (`BARMAN_CLOUD_PLUGIN_VERSION`으로 만든) Barman URL을 잠금과 대조한다; 반복문에서 만드는 APISIX CRD URL 7개
    (`${APISIX_CRD_BASE}/${crd}.yaml`)는 정적 대조가 없었고 이제 `tests/test_bootstrap_image_lock.py`가 검사한다.
  - *고정(버전 불변):* `busybox:1.36`은
    `busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662`가 됐다. 2026-12-08에 Docker
    Hub가 `1.36` 태그에 돌려준 OCI 인덱스 digest다(`GET /v2/library/busybox/manifests/1.36`의 `Docker-Content-Digest`;
    amd64·arm64 외 플랫폼 포함). fsync 하네스 기본값은 이미 배포 중인 digest인
    `docker.io/chrislusf/seaweedfs:4.41@sha256:43b768cd...`가 됐다(그날 레지스트리가 `4.41`에 같은 digest를 돌려줌). 따라서
    다음 부트스트랩은 고정 시점에 이 태그들이 가리키던 내용을 pull하며, 나중에 태그가 가리킬 내용을 pull하지 않는다.
    ctr는 내려받을 때 쓴 이름 그대로만 이미지를 찾으므로, 하네스는 먼저 그 이름으로 `k3s ctr -n k8s.io images pull`이
    필요하다(사전 점검이 안내하고 런북에 적었다).
  - *규칙(부트스트랩 이미지 잠금):* `check-pin-enforcement.py`는 `scripts/ci/`(게이트와 픽스처)를 뺀 `scripts/`와 `csp/`
    아래의 모든 `*.sh`, `*.bash`, `*.tftpl`, `*.yaml`, `*.yml`, `*.json` 파일과 이름이 `Kustomization`인 모든 파일(2차 리뷰
    수정)을 본다. 셸 줄(이어쓰기를 합치고 주석 줄은
    건너뜀): `--image=`/`--image `, `IMAGE`를 포함하는 대문자 이름으로의 대입(리터럴; `${OVERRIDE:-<리터럴>}`은 D-UPS-20 전까지 허용),
    `image:`/`imageName:` 줄(heredoc), `"image": "..."` JSON, `docker`/`podman`/`nerdctl`/`crictl`/`ctr`의
    `run`/`pull`/`create` 줄, `kubectl set image`와 `kustomize edit set image`의 모든 `이름=참조` 쌍(`*=참조` 포함, 리뷰
    수정). YAML/JSON: `image`/`imageName` 키, 이름에 `IMAGE`가 든 env 항목, `IMAGE`가 든
    Secret/ConfigMap `data`/`stringData` 키(Secret data는 base64 복호화, 플러그인 사이드카가 여기에 해당). JSON 6902 연산
    목록(모든 항목에 `op`와 `path`가 있음)인 YAML/JSON 문서는 kustomization 안뿐 아니라 스캔하는 어느 파일에서든 연산으로
    읽는다(2차 리뷰 수정): `path`가 `image`/`imageName`으로 끝나는 연산은 문자열 참조를 가져야 하며 그 참조를 다른 참조와
    똑같이 검사한다; 그런 경로에 참조 없이 `add`/`replace`하면 실패한다(D-UPS-20부터 모든 `copy`/`move`는
    실패); 그 밖의 연산의 `value`는
    매니페스트처럼 따라간다. Kustomization(`kustomization.yaml`,
    `kustomization.yml`, `Kustomization`, 또는 `kind: Kustomization`/`Component`; 리뷰 수정): 각 `images:` 항목을
    Kustomize가 써 넣을 참조(`newName` 또는 `name`, `newTag`, `digest`)로 풀어 다른 참조와 똑같이 검사하므로, 기록된
    `repo:tag@sha256`가 아닌 재정의는 거부된다(리뷰 재현인 `newTag`만 있는 재정의는 태그만으로 실패); 인라인
    `patches[].patch` 본문은 전략적 병합으로 따라가거나 `path`가 이미지를 가리키는 JSON 6902 연산으로 읽는다;
    `replacements`, `helmCharts`, `helmGlobals`, `configurations`, `transformers`, `generators`, `components`, `vars`,
    `openapi`, `crds`, 인라인 `patchesStrategicMerge`·`patchesJson6902` 항목, 원격 `resources` 항목, 모르는 `images` 키는
    게이트가 따라가지 않으므로 실패한다. kustomization이 가리키는 모든 패치 파일(`patches[].path`, `patchesStrategicMerge`의
    파일 항목, `patchesJson6902[].path`)은 kustomization 디렉터리 기준으로 풀어, 이미지를 검사하는 스캔 대상 YAML/JSON
    파일 중 하나여야 한다; 없는 파일, `scripts/`·`csp/` 밖의 파일, 게이트가 읽지 않는 확장자(`.patch`, `.txt`)의 파일은
    실패한다(2차 리뷰 수정). 각 참조는 리터럴
    `repo:tag@sha256:<64 hex>`이고 그 파일의 기록 하나, 즉 `VERSIONS.md` 표 행의 백틱 `<경로> IMAGE <repo:tag@sha256:...>`
    토큰과 같아야 한다; 같은 저장소·태그에 배포 고정(D-UPS-15; `docker.io/`·`docker.io/library/` 정규화)도 있으면 digest가
    일치해야 한다. 태그만·digest만·태그 없는 참조, 다른 digest, 기록 없는 참조, 한 파일에서 한 태그에 기록된 digest 둘,
    어느 파일도 쓰지 않는 기록(stale), 형식이 틀린 기록, 같은 파일의 검사된 `*IMAGE*` 대입이 아닌 변수, 이미지를 식별할 수
    없는 런타임 명령, 템플릿이거나 복호화할 수 없는 값, 파일 4개·참조 4개 미만은 실패한다. 기록은 Kubernetes 행(busybox:
    busybox 행이 없고 추가는 라이선스 정책·`NOTICE`·SBOM 결정), SeaweedFS 행(하네스), CNPG Barman Cloud Plugin 행(맨
    `@sha256:` 비고였던 두 digest, 값 불변)의 비고에 있다. 다른 `VERSIONS.md` 독자(배포 이미지 잠금, 버전 일관성 검사, 자산
    인벤토리)는 이 토큰을 읽지 않는다.
  - *규칙(업스트림 이미지 인벤토리):* `scripts/ci/bootstrap-upstream-images.yaml`은 잠금 항목마다 같은 SHA-256, 위 이미지
    목록(없으면 빈 목록), 비고, 선택적 `overridden_by`(나열된 참조를 적용 전에 모두 바꾸는 저장소 오버레이 디렉터리; Barman
    플러그인 매니페스트뿐이며 디렉터리가 있어야 함)를 가진 항목 하나를 둔다. 그래서 나열된 태그만 있는 참조 31개는 배포되는
    태그만 29개와 오버레이가 digest로 바꾸는 Barman 참조 2개다. 잠금 항목이 새로 생기거나 바뀌거나 없어지면 새 내용의 이미지를 다시
    인벤토리할 때까지 실패하므로, 새 업스트림 아티팩트가 검토 없이 이미지를 들여올 수 없다. 목록은 잠긴 바이트에서 뽑은
    검토 기록이다(매니페스트의 image 필드·env 값·base64 Secret 값; 부트스트랩의 `--set` 플래그로 `helm template`; k3s
    릴리스의 `k3s-images.txt`); CI는 내려받거나 다시 추출하지 않는다.
  - *테스트(`make validate`):* `tests/test_bootstrap_image_lock.py`가 `scripts/`, `csp/`, `VERSIONS.md`를 임시 루트에 복사해
    실제 스캔을 돌린다: 저장소는 위 참조 4개 그대로 통과; 예전 `--image=busybox:1.36`은 태그만으로 실패; 네 digest 각각을
    바꾸면(사이드카는 base64 재인코딩) 바꿔치기로, 태그만으로 바꾸면 각각 실패; 기록을 바꾸거나 지우거나 둘로 만들거나
    태그만으로 바꾸면 실패; 삭제된 파일의 기록은 stale; 기록은 일관되지만 배포된 SeaweedFS 고정과 다른 하네스 digest는 실패;
    `kubectl debug --image`, `--image`가 쓰는 `*IMAGE*` 변수, heredoc, 오버레이 패치, `csp/` JSON 매니페스트, cloud-init
    `ctr images pull`, `docker run`, 명령 치환의 새 태그만 있는 참조는 각각 실패. 리뷰 재현: Barman `kustomization.yaml`에
    `images: [{name: ghcr.io/cloudnative-pg/plugin-barman-cloud, newTag: v0.15.0}]`을 덧붙이면 태그만으로 실패; 맞는
    digest를 준 같은 재정의는 기록 없음으로 실패하고 kustomization에 기록하면 통과하며, 다른 digest나 `newName`은 실패;
    `replacements`, `helmCharts`, `components`, 인라인 `patchesJson6902`, `busybox:1.36`을 넣는 인라인 JSON 패치는 실패;
    `scripts/common/barman-cloud-plugin.sh`의 `kubectl -n cnpg-system set image deployment/barman-cloud
    barman-cloud=busybox:1.36`, 두 번째 쌍, `*=busybox:1.36`, 바꿔치기한 digest, v0.15.0으로의 `kustomize edit set image`는
    각각 실패(열두 경우 모두 첫 D-UPS-17 커밋에서는 통과했다). 2차 리뷰 재현: Barman 오버레이를 `Kustomization`으로 이름을
    바꾸고 같은 `newTag: v0.15.0` 재정의를 넣으면 태그만으로 실패(재정의 없이 이름만 바꾸면 통과); `- op: replace`,
    `path: /spec/template/spec/containers/0/image`, `value: busybox:1.36`을 담은 `patches: - path: image-patch.yaml`
    파일은 태그만으로 실패하고, 고정 값은 기록 없음으로 실패하며 패치 파일에 기록하면 통과하고, 문자열이 아닌 값은
    실패하며, `scripts/ops/` 아래의 JSON 연산 목록은 태그만으로 실패; `image.patch`라는 패치 파일, 없는 파일,
    `scripts/` 밖의 파일, `patchesStrategicMerge`의 `image.txt`, `patchesJson6902`의 `ops.patch`는 각각 실패(두 번째
    D-UPS-17 커밋에서는 모두 통과하거나 검사되지 않았다). 업스트림: 저장소 인벤토리가 잠금과
    일치; 잠금 항목 변경·추가·삭제는 실패; APISIX 반복문 URL은 잠금에 있음. 게이트 self-test가 같은 규칙을 인라인
    픽스처로 덮는다.
  - *증명하는 것:* 저장소의 부트스트랩 텍스트가 실행하거나 적용하는 이미지는 `VERSIONS.md` 변경 없이 태그만이거나 다른
    digest로 바뀔 수 없고, 모든 업스트림 아티팩트의 이미지는 그 SHA-256에 묶인 검토 목록에 있다. *증명하지 않는 것:*
    이미지 바이트를 가져오지 않는다(pull 시 런타임이 digest와 대조); 실행 시 조립되는 이미지 이름은 위 규칙이 변수를 보는
    곳에서만 잡힌다; 게이트가 따라가지 않는 Kustomize 필드는 이해하는 대신 거부한다; D-UPS-20(아래) 전까지는 실행 시 환경
    변수 재정의(`FSYNC_TEST_IMAGE`), `scripts/` 아래 Python, JSON `value`로 이미지를 바꾸는 `kubectl patch`, 로컬
    Kustomize `resources`, JSON 6902 `copy`/`move`를 보지 못했다; 업스트림 아티팩트 안의 배포되는 태그만 있는 이미지 29개는 그대로다(나열 31개 중 2개는 Barman 오버레이가
    대체; 5절의 소유자 결정 D9); 인벤토리는 CI에서 다시 추출하지 않는다. `tests/`의 점검 파드는 스캔하지 않았다(네
    개가 태그만 있는 `curlimages/curl:8.21.0`을 썼다: 테스트 08, 09, 12, 16; 아래 D-UPS-18이 닫음).
  - *채택하지 않은 대안:* (a) 업스트림 오퍼레이터·차트·k3s 이미지를 지금 고정(Argo CD, cert-manager, CNPG, Kafka 이미지
    맵을 포함한 Strimzi, MetalLB, Flink 오퍼레이터에 Kustomize 오버레이나 `--set` digest; k3s 레지스트리 미러나 에어갭 이미지
    tarball): 각각 그 컴포넌트를 부트스트랩이 적용하는 방식을 바꾸고 라이브 검증이 필요해 이 단계가 아니라 D9다; (b)
    busybox용 `VERSIONS.md` 컴포넌트 행: 라이선스 정책·`NOTICE`·SBOM에 새 컴포넌트와 라이선스; (c) CI에서 인벤토리 재추출:
    모든 업스트림 호스트로의 네트워크 접근이 필요.

- **D-UPS-18, 빌드 시점 베이스 재정의·ONBUILD·테스트 점검 이미지 고정(#103, 2026-12-08):** D-UPS-16과 D-UPS-17이
  증명하지 않는 것으로 남긴 공백 세 가지를 닫는다.
  - *확인한 것(저장소 텍스트, 2026-12-08):* (1) `ARG` 기반 `FROM`: D-UPS-16이 이미 `FROM`이 쓰는 전역 `ARG` 기본값을
    해석해 기록과 같기를 요구하므로 그 절반은 닫혀 있었다. 저장소 Dockerfile 중 `FROM`에 `ARG`를 쓰는 것은 없다(전역
    `ARG`는 `images/dbt`·`images/flink`의 `VCS_REF`뿐이며 라벨에 쓰인다). 재정의 쪽은 열려 있었다: 빌드 호출을 읽는
    게이트가 없었다. 저장소의 이미지 빌드는 `docker/build-push-action` 스텝 6개(`dbt-image.yml`, `flink-image.yml`,
    `manager-images.yml` 각 2개; 4개가 `build-args: VCS_REF=${{ github.sha }}`를 넘김)와 Compose 빌드 2개
    (`manager/compose.yaml`, `args` 없음)이며, 셸·Makefile의 `--build-arg`, `--build-context`, bake 파일·명령은 없다.
    (2) `ONBUILD`: 다섯 Dockerfile 어디에도 없다. `images/flink/Dockerfile`만 금지돼 있었고(D-UPS-14 명령 허용 목록)
    나머지 넷은 검사하지 않았다. (3) 테스트 점검 파드: 테스트 08·09·12는 `--image=curlimages/curl:8.21.0`, 테스트 16은
    `PROBE_IMAGE="curlimages/curl:8.21.0"`(태그만)을 썼다. 테스트 39-47은 이미 `curlimages/curl:8.21.0@sha256:7c12af72...`를
    썼지만 이를 대조하는 게이트가 없었다. 테스트 13은 `FLINK_IMAGE`에 Beluga Flink 고정을 두고, 테스트 34는 라이브 원본
    Cluster의 `imageName`을 복구 훈련 Cluster에 복사한다. `tests/` 아래에 busybox나 kubectl 이미지는 없다.
  - *고정(버전 변경 없음):* 태그만이던 점검 네 곳을
    `curlimages/curl:8.21.0@sha256:7c12af72ceb38b7432ab85e1a265cff6ae58e06f95539d539b654f2cfa64bb13`로 바꿨다. 2026-12-08에
    Docker Hub가 `8.21.0` 태그에 돌려준 digest다(익명 pull 토큰으로 `HEAD /v2/curlimages/curl/manifests/8.21.0`의
    `Docker-Content-Digest`, `Content-Type: application/vnd.docker.distribution.manifest.list.v2+json`; 플랫폼 linux/386,
    amd64, arm64/v8, arm/v7, ppc64le). curl 행 이미지 열과 테스트 39-47에 이미 있던 digest와 같다.
  - *규칙(빌드 재정의):* `check-pin-enforcement.py`의 `scan_build_overrides`는 스캔하는 모든 Dockerfile(D-UPS-16 탐색)에서
    `FROM`이 확장하는 전역 `ARG`를 모으고, `.git`·`node_modules`·`.terraform`·`.claude` 밖의 모든 `*.sh`, `*.bash`,
    `*.tftpl`, `*.mk`, `Makefile`, `*.yaml`, `*.yml`, `*.json`, `*.hcl` 파일을 읽는다(워크플로 `run:` 블록은 YAML 텍스트에
    있다): 논리 셸 줄의 `--build-arg NAME=VALUE`와 `--build-arg NAME`(값은 환경에서 옴), YAML 매핑 키 `build-args`(줄마다
    `NAME=VALUE`), Compose `services.*.build` 매핑의 `args`(매핑 또는 목록). `FROM`이 확장하는 `ARG`는 그것을 확장하는 모든
    Dockerfile의 기본값과 같은 리터럴로만 넘길 수 있다. 다른 값, 변수, `${{ }}`, 환경 전달은 실패("base override")이고,
    리터럴이 아닌 이름도 실패다. 게이트가 따라가지 않으므로 `BUILDKIT_SYNTAX`(`# syntax=` 프런트엔드 이미지를 바꿈),
    `--build-context`, `build-contexts`, Compose `additional_contexts`(각각 이름으로 `FROM` 이미지를 바꿀 수 있음), Compose
    `dockerfile_inline`과 `x-bake`, `buildx bake`/`docker bake`, `docker/bake-action`, bake 파일(`docker-bake*.hcl|json`,
    `*.bake.hcl|json`)은 fail closed이며, 빌드를 언급하는 YAML이 파싱되지 않아도 실패다. `--build-arg-file`(podman,
    buildah)과 다른 빌더(`buildctl build`, kaniko `executor --dockerfile`, `img build`)도 fail closed다(리뷰 수정). 빌드
    호출이 8개 미만이면 실패다(커버리지).
  - *규칙(Dockerfile 출처, 첫 D-UPS-18 커밋의 리뷰 수정):* 베이스 잠금은 그것이 스캔하는 Dockerfile을 읽는 빌드만 지키는데,
    첫 커밋은 빌드가 어떤 파일을 읽는지 검사하지 않았다(리뷰 재현: 태그만 `FROM`을 가진 사본 `file: images/dbt/build.txt`와
    stdin heredoc 빌드가 둘 다 통과). 이제 모든 빌드 호출의 Dockerfile은 D-UPS-16 베이스 잠금이 스캔하는 기존 파일로
    해석돼야 한다: 모든 논리 셸 줄(워크플로 `run:` 블록 포함)의 `docker`, `podman`, `nerdctl`(`build`, `buildx build`,
    `image build`, `builder build`)과 `buildah`(`bud`, `build`) 명령은 `-f`/`--file`/`-f<경로>`/`--file=<경로>`, 없으면
    `<컨텍스트>/Dockerfile`을 저장소 루트와 스크립트 디렉터리 기준으로 시도한다(존재하는 후보는 모두 스캔 대상이어야 함);
    `docker/build-push-action`은 `file`, 없으면 `<context>/Dockerfile`을 저장소 루트 기준으로 쓰고(`context`가 없으면
    저장소의 Git 컨텍스트) `${{ matrix.X }}`는 잡의 matrix 목록으로 펼친다; Compose는 Compose 파일 기준 `context` 기준
    `dockerfile`(기본 `Dockerfile`)을 쓴다. stdin에서 읽는 Dockerfile이나 컨텍스트(`-`, `-f -`, `-f-`, `--file -`,
    heredoc, `build -`로의 파이프), 원격 컨텍스트(URL, `git@`), 절대 경로, matrix 목록이 아닌 변수나 표현식, 컨텍스트가
    정확히 하나가 아닌 명령, 아무 파일로도 해석되지 않거나 베이스 잠금이 스캔하지 않는 파일(`build.txt`)로 해석되는 경로는
    모두 fail closed다. 현재 출처 10개가 해석된다(dbt 2, Flink 2, matrix로 Manager 4, Compose 2). 탐색에
    `*.containerfile`/`*.Containerfile`도 더해(`dockerfile_verified_downloads.is_dockerfile_name`, `check-upstream-artifacts.py`와
    공유) 그런 파일은 어디 있든 베이스 잠금을 받는다.
  - *규칙(내용 기반 베이스 잠금, 2차 리뷰 수정):* 빌드 호출 인식은 계속 샜다(재리뷰가 태그만 `images/dbt/build.txt`를
    `$(DOCKER) build`, `"${DOCKER:-docker}" build`, `$ENGINE build`, `/usr/bin/docker build`, `docker --tlscacert ca.pem
    build`, `podman --cgroup-manager cgroupfs build`, `docker build -qf`, `docker-buildx build`, `redhat-actions/buildah-build`
    `containerfiles:`로 빌드했고 모두 통과). 이제 베이스 잠금은 그것에 기대지 않는다: `.git`, `node_modules`, `.terraform`,
    `.claude`(Git 내부, D-UPS-12가 잠그는 벤더 npm 패키지, 추적되지 않는 프로바이더 캐시, 추적되지 않는 에이전트 worktree;
    D-UPS-19가 Git이 무시하는 경로로 좁힘)
    밖에서 텍스트가 Dockerfile로 파싱되는 모든 파일은 이름과 관계없이 베이스 잠금을 받는다. "Dockerfile로 파싱"은 D-UPS-14
    파서로 읽어(주석, 빈 줄, 파서 지시문은 건너뛰고 키워드 대소문자 무관) 첫 명령이 `FROM`이거나 `ARG` 하나 이상 뒤의
    `FROM`이며 그 `FROM`이 Dockerfile 형태(선택적 `--` 플래그, 이미지 단어 하나, 선택적 `AS 이름`)라는 뜻이므로 Python의
    `from x import y`와 SQL은 맞지 않는다. 그런 파일은 다른 Dockerfile처럼 `<경로> FROM <pin>` 기록이 필요하므로, 태그만
    `FROM`을 가진 `build.txt`는 어떻게 빌드하든 실패한다. D-UPS-16의 `terraform` 디렉터리 제외는 없앴다. 스캔하는 셸,
    Makefile, YAML/JSON 파일의 인라인 Dockerfile도 fail closed다: Dockerfile 형태의 `FROM` 줄(대소문자 무관; heredoc 본문,
    블록 스칼라)과, 따옴표·리터럴 `\n`·`<<<` 바로 뒤의 대문자 `FROM`으로 이미지 단어에 `:`, `@`, `/`가 있거나 뒤에 리터럴
    `\n`이 오는 것(한 줄 Dockerfile 문자열; `'... FROM table WHERE ...'` 같은 SQL은 맞지 않음). 저장소에는 그런 줄이 없고,
    Dockerfile로 파싱되는 파일은 여전히 Dockerfile 5개뿐이다.
  - *규칙(호출 파싱, 심층 방어, 2차 리뷰 수정):* 셸 빌드의 명령 단어는 경로(`/usr/bin/docker`), `docker-buildx`, Makefile
    레시피 접두사(`@docker`), 파일 자신의 대입으로 해석되는 변수(`DOCKER ?= docker`, `ENGINE=docker`,
    `${DOCKER:-docker}`), 또는 게이트가 해석할 수 없는 단어(대입되지 않은 변수, 명령 치환)일 수 있으며, 마지막 것은 뒤에
    `build`/`bud`가 오면 빌드 도구로 다룬다; 래퍼 명령(`sudo`, `env`, `timeout 60` 등)과 앞의 대입은 건너뛴다. 하위 명령 앞의
    모르는 옵션은 다음 단어를 값으로 가질 수 있다고 보므로 `docker --tlscacert ca.pem build`는 빌드다. 묶인 짧은 옵션은
    `f` 앞에 `q`만 있을 때 읽고(`-qf <파일>`, `-qf<파일>`) `f`가 든 다른 조합(`-tf`)은 fail closed다. `docker/build-push-action`
    외의 GitHub Action이 `containerfiles`, `containerfile`, `dockerfiles`, `dockerfile`, `file` 입력을 가지면 나열된 경로를
    각각 `file:`처럼 해석하고, 그런 입력이 없는 이미지 빌더 액션(이름에 `buildah`, `kaniko`, `podman`, `docker-build`,
    `image-build`, `build-image`, `buildpack`)은 fail closed다. 이를 위해 `uses:` 키나 Dockerfile/Containerfile 언급이 있는
    모든 YAML 파일을 파싱한다.
  - *규칙(ONBUILD):* 스캔하는 Dockerfile의 `ONBUILD` 명령은 fail closed다(D-UPS-14 파서로 읽으므로 대소문자·비ASCII
    키워드 꼼수도 덮는다). `ONBUILD` 트리거는 그 이미지를 베이스로 쓰는 나중 빌드에서 실행되며 어떤 베이스 기록도 덮지
    않는 이미지를 받아오거나 `COPY --from` 할 수 있다.
  - *규칙(tests/ 점검):* `tests/`는 D-UPS-17 부트스트랩 이미지 잠금의 세 번째 스캔 루트이며 파일 종류, 구문,
    `<경로> IMAGE <pin>` 기록 형식이 같다. 라이브 테스트가 쓰는 구문 두 가지를 더했다: `printf` 형식 안의 `"image":"%s"`
    자리표시자(테스트 39-47의 `kubectl run --overrides` JSON)는 같은 위치의 printf 인자로 해석되며 그 인자는 리터럴이거나
    검사된 `*IMAGE*` 대입이어야 한다(인자 없음, 검사되지 않은 변수, 감싸는 printf 없음은 fail closed); 다른 객체의 같은
    필드를 복사하는 이미지 필드(테스트 34의 내장 Python `"imageName": spec["imageName"]`)는 이미지를 새로 지정하지 않으므로
    건너뛴다. 컴포넌트 행 없이 기록 14개를 더했다: 기존 curl 행 비고에 `tests/... IMAGE curlimages/curl:8.21.0@sha256:7c12...`
    13개, Beluga Flink 행에 `tests/13-flink-sql-idempotent.sh IMAGE ghcr.io/dasomel/beluga-flink:...`(둘 다 배포 고정과
    같으며 잠금이 이를 함께 검사). 커버리지 하한은 이제 파일 18개, 참조 18개다.
  - *테스트(`make validate`):* `tests/test_build_override_lock.py`(첫 커밋에서 테스트 15개)는 `scripts/`, `csp/`, `tests/`, `images/`,
    `demo/`, `.github/`, `manager/`, `Makefile`을 임시 루트로 복사하고, dbt Dockerfile이 `ARG BASE=<기록된 pin>`에서 베이스를
    받게 바꾼 뒤(허용) 실제 스캔을 돌린다: dbt 워크플로 `build-args`에 데모 digest, 태그만, `${{ inputs.base }}`로 `BASE`를
    넘기면 실패, 기록된 값은 통과; 스크립트(환경 전달 포함 세 표기), `csp/` 스크립트, `.mk` 파일의 `--build-arg`는 실패;
    Compose `args` 매핑과 값 없는 목록 항목은 실패; `BUILDKIT_SYNTAX`, `--build-context`, `buildx bake`, `docker-bake.hcl`,
    `docker/bake-action`, `build-contexts`, Compose `dockerfile_inline`·`additional_contexts`는 실패; `.github/` 삭제는
    커버리지 실패; 다섯 Dockerfile 각각에 덧붙인 `ONBUILD`는 실패; 예전의 태그만 점검 네 곳 각각 실패; 테스트 45 digest
    뒤집기, 새 태그만 점검, 태그만 printf 인자, 검사되지 않은 printf 변수, 테스트 34 Python의 태그만 리터럴은 실패.
    `tests/test_bootstrap_image_lock.py`는 이제 `tests/`도 복사하고 참조 18개를 기대한다(각각 뒤집기, 태그만, 기록 뒤집기·
    삭제). D-UPS-17 게이트(origin/main `82c76c5`의 `check-pin-enforcement.py`와 `VERSIONS.md`)에 돌리면 새 파일은 실패 32개와
    오류 2개(새 함수 없음)이며, 거기서 통과하는 것은 "저장소에 ONBUILD 없음" 사실 확인과 "고정된 기본값 통과" 경우뿐이다.
    리뷰 수정은 테스트 6개를 더한다(모두 21개): stdin 형태 여섯 가지(heredoc, heredoc과 `-f -`, `-f-`, `--file -`, 파이프,
    `build -`로의 `<` 리다이렉트), dbt 워크플로 `file:`을 태그만 `images/dbt/build.txt`, `${{ inputs.dockerfile }}`, 없는
    파일로 바꾼 경우, 스크립트가 태그만 `images/dbt/app.containerfile`, `build.txt`, `"${DOCKERFILE}"`을 빌드하는 경우, Compose
    `dockerfile: packages/web/build.txt`, buildah·podman의 `--build-arg-file`은 각각 실패하고, `images/dbt/Dockerfile`과
    `images/flink`을 빌드하는 스크립트는 통과한다. 첫 D-UPS-18 커밋(`6306540`)에서 이들은 실패 11개다(양성 경우를 뺀 새
    경우 전부). 2차 리뷰 수정은 테스트 5개를 더한다(모두 26개): 재리뷰 재현 아홉 가지(P2, P3, P3b, P4, P5, P6, P11, P16,
    P14b) 각각이 태그만 `images/dbt/build.txt`로는 내용 기반 잠금에서, Dockerfile이 아닌 `build.txt`로는 호출에서 스캔되지
    않는 출처로 실패한다; `docs/recipes/notes.txt`, `scripts/ops/recipe`, `csp/kakao-cloud/terraform/image.tpl`이라는 이름의
    Dockerfile 형태 파일은 미기록으로 실패한다; 인라인 heredoc, `printf` 한 줄, 워크플로 `run:` heredoc은 실패하고, Markdown
    `FROM` 코드 블록, Python `from` import, 따옴표 안 SQL `FROM`은 통과한다. 앞선 테스트 3개는 이제 `build.txt`에 대해 내용
    기반 오류를 기대한다. 두 번째 D-UPS-18 커밋(`9fad053`)에서 이 파일은 실패 27개다: 새 재현·이름·인라인 하위 테스트 24개와
    바뀐 `build.txt` 단언 3개(거기서 통과하는 것은 오탐 없음 테스트뿐). 게이트 자체 테스트도 인라인 픽스처로 같은 규칙을 덮는다.
  - *증명하는 것:* 저장소에서(건너뛰는 네 디렉터리 밖; D-UPS-19부터 Git이 무시하는 경로 밖) Dockerfile로 파싱되는 모든 파일은 이름과 관계없이 모든 외부
    베이스가 `VERSIONS.md` 기록과 같으므로, 그런 파일의 빌드는 어떻게 호출하든 고정된 베이스를 쓴다; 스캔하는 셸, Makefile,
    YAML/JSON 파일의 Dockerfile 형태 `FROM` 줄이나 한 줄 Dockerfile 문자열은 실패한다; 게이트가 인식하는 빌드 호출(위)은
    스캔되는 Dockerfile을 읽으며 빌드 인자, 빌드 컨텍스트, 프런트엔드 재정의, stdin Dockerfile로 고정된 베이스를 바꿀 수
    없다; 저장소 Dockerfile은 `ONBUILD` 트리거를 가질 수 없다; 모든 라이브 테스트 점검 이미지는 파일별 기록과 같은 digest다.
    *증명하지 않는 것:* 위 규칙이 맞추지 못하는 조각으로 실행 시 조립한 Dockerfile(예: `echo "FR""OM x"`, base64, 빌드 잡
    중 내려받은 파일)은 보지 못하며, 파서가 인식하지 못하는 빌드 호출(`docker`를 감싼 셸 함수나 alias, 목록 밖 도구 이름)은
    그것을 빌더에 넘길 수 있다; 저장소 밖에서 돈 빌드(개발자 셸, 다른 CI)는 보지 못한다; Python, JavaScript
    등 다른 언어의 빌드 명령은 파싱하지 않는다(현재 이미지를 빌드하는 것은 없음); 고정된 베이스 이미지 안의 `ONBUILD`
    트리거는 검사하지 않는다(베이스 digest가 고정이라 트리거도 고정이지만 아무도 검토하지 않았다); 테스트 34의 복사 규칙은
    문서화된 신뢰 한계다: 어떤 `<이름>[...]["imageName"]` 값이든 건너뛰고 `<이름>`의 출처는 검사하지 않으므로(별칭
    `env = os.environ; {"imageName": env["imageName"]}`도 통과) 복사되는 객체가 배포된 것인지는 리뷰어가 확인해야 한다
    (테스트 34에서는 `kubectl get -o json`으로 읽은 원본 CNPG Cluster이며 그 `imageName`은 D-UPS-15가 digest로 잠금); 셸
    경로는 스크립트의 작업 디렉터리를 모른 채 해석한다(저장소 루트와 스크립트 디렉터리를 모두 시도하고 존재하는 후보는 모두
    스캔 대상이어야 함); 인식한 빌드 안에서 게이트가 모르는 옵션은 값을 가진다고 보므로 컨텍스트를 삼키면 "식별 가능한
    컨텍스트 없음"으로 fail closed가 되지만, `-f`가 없으면 잘못 읽어 다른 위치 인자를 컨텍스트로 고를 수도 있다(빌드되는
    Dockerfile에는 여전히 내용 기반 잠금이 적용됨); 규칙은 휴리스틱이라 빌드가 아닌 것에서도 fail closed가 될 수 있다(뒤에
    `build`가 오는 해석 불가 명령 단어, 예: `"$PYTHON" -m build`; 빌더가 아닌 액션의 `file:` 입력; 한 줄에 `FROM t`만 있는
    SQL); 이미지 바이트는 가져오지 않는다.
  - *채택하지 않은 대안:* (a) `FROM`의 `ARG`를 아예 금지: D-UPS-16이 이미 고정된 기본값을 허용하고 재정의 검사가 그것을
    유지한다; (b) 빌드 인자를 그 호출이 빌드하는 Dockerfile하고만 비교: 워크플로 경로가 `${{ matrix }}`에서 오므로 게이트는
    그 이름을 확장하는 모든 Dockerfile과 비교하며 이쪽이 더 엄격하다; (c) 테스트 점검 이미지용 `VERSIONS.md` 행: curl 행이
    이미 있고 그 digest가 점검이 쓰는 digest다.

- **D-UPS-19, 내용 잠금 탐지 우회(#103, 2026-12-08):** D-UPS-18 리뷰의 Low 지적 네 가지를 닫는다. 모두 BuildKit이
  Dockerfile로 빌드할 파일을 내용 기반 베이스 잠금이 스캔하지 않던 경우다.
  - *닫은 빈틈:* (1) 맨 앞의 `# escape=` 지시문: "# escape=`"이면 "FROM `"과 "  python:3.12-slim"은 BuildKit에게 `FROM`
    하나지만, 탐지는 백슬래시로만 줄을 이어 이미지 단어 없는 `FROM`으로 보았다; (2) 유효한 UTF-8이 아닌 파일은 건너뛰었다
    (BuildKit은 인코딩을 검사하지 않음); (3) 4 MiB 탐지 상한을 넘는 파일은 읽지 않고 건너뛰었다; (4) `node_modules`,
    `.terraform`, `.claude`, `.git`이라는 이름의 디렉터리 아래 경로는 모두 건너뛰어, 커밋된 `images/node_modules/build.txt`도
    스캔하지 않았다.
  - *규칙(`check-pin-enforcement.py` `repo_files`, `file_is_dockerfile_content`):* (1) 앞쪽 주석 블록에 `# escape=`
    지시문(대소문자 무관, `=` 앞뒤 공백, 앞 공백 허용)이 있으면 탐지는 백틱으로도 줄을 이어 읽고, 둘 중 하나라도
    Dockerfile이면 잠근다; 베이스 잠금은 지시문 자체를 거부하므로(D-UPS-14 규칙) 그런 파일은 언제나 실패한다. (2) 유효한
    UTF-8이 아닌 파일은 탐지용으로 `surrogateescape`로 디코드하고, Dockerfile로 파싱되면 잠그며 베이스 잠금이 "not valid
    UTF-8"으로 실패시킨다. (3) 상한을 넘는 파일은 처음 4 MiB로 판단한다: 완전한 첫 비`ARG` 명령이 있으면 그것이 정하고,
    첫 비`ARG` 명령이 잘려서 아직 `ARG`나 `FROM`일 수 있거나 그 구간에 주석·빈 줄·`ARG`만 있으면 Dockerfile로 다루며
    (fail closed) 베이스 잠금이 전체를 읽는다. (4) 스캔 파일 집합은 `git ls-files --cached --others --exclude-standard`
    (추적 파일과 Git이 무시하지 않는 추적 안 된 파일)이고, 베이스 잠금과 빌드 호출 스캔이 함께 쓴다. Git이 무시하는 경로만
    건너뛴다: `manager/node_modules/`(`manager/.gitignore`), `.terraform/`(`csp/kakao-cloud/terraform/.gitignore`),
    `.claude/`(루트 `.gitignore`)는 무시되기 때문에 건너뛰고, `.git`은 목록에 나오지 않으며, 그런 이름 아래에 커밋되거나
    강제 추가된 파일은 스캔한다. CI(`CI` 또는 `GITHUB_ACTIONS` 설정)에서 Git이 저장소 루트를 나열하지 못하면 게이트가
    실패한다. CI 밖이거나 루트가 Git 작업 트리의 최상위가 아니면(테스트 픽스처, worktree의 Git 디렉터리를 보지 못하는
    컨테이너) 예전 네 이름 건너뛰기로 트리를 훑고 그렇다고 출력한다.
  - *테스트(`make validate`):* `tests/test_content_lock_escapes.py`(테스트 7개)는 기록 없는 태그만 `FROM`을 쓴다: escape
    재현과 변형 넷(대소문자·공백, CRLF, 백틱 이어쓰기로 쪼갠 키워드, `ARG` 뒤), UTF-8이 아닌 파일 셋, 실제 상한을 넘는
    파일과 상한을 낮춘 채 `FROM`이 상한 뒤에 오는 파일(주석, `ARG`, 이어진 `FROM`), 새 Git 저장소에서 커밋된
    `images/node_modules/build.txt`, `x/.claude/build.txt`, `x/.terraform/build.txt`, 무시된 디렉터리 아래 강제 추가 파일,
    `untracked/node_modules/` 아래 추적 안 된 파일은 각각 실패한다; 무시되고 추적 안 된 `manager/node_modules/pkg/Dockerfile`은
    건너뛴다; CI에서 나열할 수 없는 저장소 루트는 실패한다. 큰 Markdown·SQL·PNG·바이너리 파일은 잠기지 않고, 실제 저장소는
    여전히 Dockerfile 5개뿐이다. D-UPS-18 머지(`3dee9e7`)에서 이 파일은 실패 14개다(크기 테스트는 첫 단언에서 멈춤); 오탐
    없음 테스트 둘은 거기서도 통과한다. 게이트 자체 테스트도 escape·인코딩·잘림 규칙을 인라인으로 덮는다.
  - *증명하는 것:* Git이 추적하거나 추가할 파일 중(Git 없이 CI 밖에서 돌면 네 이름을 뺀 훑은 트리), 어느 escape 문자로
    읽든, 인코딩과 크기에 관계없이 텍스트가 Dockerfile 형태의 `FROM`(또는 `ARG` 뒤 `FROM`)으로 시작하는 모든 파일은 베이스
    잠금을 받는다. *증명하지 않는 것:* 탐지는 첫 명령에 대한 휴리스틱이며 알려진 오탐이 있고, 모두 fail closed라 파일을
    고치거나 기록해야 한다: `#` 제목이 아닌 첫 줄(제목은 주석으로 읽힘)이 "From scratch"나 "From docs:latest" 같은 문단인
    Markdown 파일; "FROM t"로 시작하는 `.txt` 등의 파일; 스캔하는 셸·Makefile·YAML/JSON 파일의 heredoc·블록 스칼라 안에서
    한 줄에 홀로 있는 SQL `FROM`(D-UPS-18 인라인 규칙). 빌더는 어떤 파일이든 읽을 수 있으므로(`docker build -f README.md .`)
    Markdown도 내용 탐지를 유지한다; 지금 저장소의 Markdown 중 맞는 것은 없다. 실행 시 조립한 Dockerfile, 파서가 인식하지
    못하는 빌드 호출, 저장소 밖 빌드는 D-UPS-18에 적은 대로 남는다. 로컬 훑기 대체 경로는 예전 건너뛰기 목록을 쓰므로 Git
    없는 로컬 실행은 네 이름 아래 커밋된 파일을 놓칠 수 있다; CI는 그렇지 않다.
  - *택하지 않은 대안:* (a) 백틱만 따르고 다른 escape 값은 fail closed: BuildKit은 백슬래시와 백틱만 받으므로 둘 다 시도하면
    BuildKit이 빌드할 모든 파일을 덮는다; (b) `*.md`를 탐지에서 제외: 빌더가 Markdown 파일을 Dockerfile로 읽을 수 있으므로
    유지하고 오탐을 공개했다; (c) 크기 무관하게 전체 읽기: 상한은 큰 바이너리에서 CI 시간을 묶고, 앞 구간 규칙은 답이 그
    구간에 없으면 언제나 fail closed다.

- **D-UPS-20, 부트스트랩 이미지 잠금 후속(#103, 2026-12-10):** D-UPS-17이 적어 둔 한계와 D-UPS-19 리뷰의 Low 지적
  세 가지를 닫는다. 모두 fail closed이며, 버전·태그·digest 변경도 `VERSIONS.md` 행 추가도 없다.
  - *닫은 빈틈:* (1) JSON 6902 `value`나 Secret/ConfigMap의 `*IMAGE*` 데이터 키로 이미지를 바꾸는 `kubectl patch`를 읽지
    않았다; (2) `IMAGE="${FSYNC_TEST_IMAGE:-<pin>}"`이면 운영자가 저장소 변경 없이 다른 이미지를 돌릴 수 있었고, `if` 안·`||`
    뒤·사용 뒤에 대입된 이미지 변수는 환경 변수에 맡겨졌다; (3) `scripts/` 아래 Python은 파싱하지 않았다; (4) 로컬
    Kustomize `resources` 항목을 따라가지 않았고(태그만 이미지가 든 `- ../../../gitops/x.yaml`이 통과) 컨테이너 전체를
    옮기는 JSON 6902 `copy`/`move`를 보지 못했다; (5) 서브모듈의 파일은 Git 목록에 없고, 맨 앞에 서드파티 `# syntax=`
    프런트엔드가 있고 본문이 Dockerfile이 아닌 파일은 내용 탐지되지 않았으며, `shlex.split`은 긴 단어 하나에 이차 시간이다
    (작성자 머신에서 1 MB `ARG` 줄에 5.3초).
  - *규칙(`check-pin-enforcement.py`):* (1) 스캔하는 논리 줄의 모든 `kubectl ... patch`(`$( ... )` 안 포함): `-p`/`--patch`
    본문을 YAML/JSON으로 파싱한다; `--type json` 본문은 JSON 6902 연산 목록이어야 하며 패치 파일처럼 읽고,
    merge/strategic 본문은 매니페스트처럼 따라가며, 대상이 `secret`/`configmap`/`cm`이면 그 kind로 읽어 `*IMAGE*` 데이터
    키도 센다(Secret data는 base64 복호화). 게이트가 읽을 수 없는 본문은 실패한다: `--patch-file`(파일 또는 stdin), 변수,
    명령 치환, heredoc, 모르는 `--type`, 연산 목록이 아닌 JSON 본문. 예외는 부트스트랩이 자격 증명을 argv 밖으로 넘기는
    방식 하나다: 같은 논리 줄에서 `printf '<리터럴 {...} 형식>'`이 파이프로 넣는 stdin을 읽는 Secret/ConfigMap 패치이며 그
    줄에 `image`가 없어야 한다(`01-argocd-bootstrap.sh`의 그런 패치 여섯 개). (2) `*IMAGE*` 변수는 게이트가 검사하는 리터럴
    대입의 값만 가질 수 있다: `NAME="${OVERRIDE:-<리터럴>}"`과, `IMAGE`가 든 대문자 이름의 `${X:-}`, `${X:=}`, `${X-}`,
    `${X=}`, `${X:+}`, `${X+}`는 모두 실패한다; `$NAME` 사용은 무조건 대입(혼자인 문장, 앞에 `export`/`local`/`readonly`/
    `declare` 허용; `if`/`while`/`until`/`for`/`select`/`case`나 중괄호 그룹 안이 아니고, `&&`/`||` 뒤가 아니며, `NAME=x cmd`
    접두가 아니고, heredoc 안이 아님)에 대해서만 검사하며, 함수 본문 밖의 사용은 그 대입 뒤에 와야 한다. 그런 이름에 대한
    Python `os.environ`/`os.getenv` 조회도 실패한다. `scripts/ops/seaweedfs-fsync-crash-test.sh`는 이제 고정값을 직접
    대입한다(`FSYNC_TEST_IMAGE`는 더 읽지 않음; digest는 같음). (3) `scripts/`와 `csp/` 아래 Python(`scripts/ci/`와
    `tests/`의 게이트 테스트 제외)은 구문 트리로 읽는다: 문자열 상수(docstring 제외)는 셸 텍스트처럼 스캔하고, 첫 항목이
    명령(`kubectl`, `docker`, `podman`, `nerdctl`, `crictl`, `ctr`, `kustomize`, `k3s`, `helm`, `sudo`)인 리스트는 셸 한
    줄로 합치며(이름은 `${name}`, 그 밖의 식은 `$PYEXPR`), 대문자 `*IMAGE*` 문자열 상수는 검사되는 참조이고,
    `image`/`imageName` dict 키와 키워드 인자는 리터럴, 검사된 상수, 다른 객체의 같은 필드여야 한다(dict 키는 컨테이너
    형태의 dict일 때만). (4) 모든 로컬 `resources`와 레거시 `bases` 항목을 해석한다: 저장소 어디에 있든 파일이나 디렉터리의
    kustomization은 YAML 규칙으로 스캔하고(`scripts/`·`csp/`·`tests/` 밖의 파일은 자기 `<경로> IMAGE <pin>` 기록이 필요)
    그 resources도 차례로 따라간다(그 패치 파일은 이전처럼 스캔 루트 아래의 스캔되는 파일이어야 함); 저장소 밖 항목, kustomization 없는 디렉터리, 게이트가 읽지 않는 확장자, 없는 파일은
    실패한다. 허용하는 없는 파일은 오버레이의 바탕인 기록된 업스트림 아티팩트 하나뿐이다:
    `scripts/ci/bootstrap-upstream-images.yaml`의 Barman 항목에 있는 `fetched_as: manifest.yaml`(`overridden_by`가 있어야
    하고, 평범한 YAML 파일 이름이며, 저장소에 그 파일이 없어야 함). JSON 6902 `copy`와 `move`는 경로와 관계없이 실패한다.
    (5) `.gitmodules` 파일, gitlink(mode 160000), 추적 안 된 중첩 저장소는 베이스 잠금을 실패시킨다; `docker/dockerfile:1`이
    아닌 맨 앞 `# syntax=`/`// syntax=` 줄이나 `syntax` 키가 있는 JSON 객체는 파일을 Dockerfile 형태로 만든다(그러면 베이스
    잠금이 지시문을 거부); 64 KiB보다 긴 전역 `ARG`와 스캔하는 셸 논리 줄은 나누지 않고 바로 실패한다(지금 가장 긴 스캔
    줄은 약 4 KiB).
  - *(2)의 설계 결정:* 재정의를 금지한다. 대안: (a) `${X:-<pin>}`을 두고 기본값만 잠금(D-UPS-17 상태: 실행 시 이미지는
    호출자가 export한 값이며 리뷰에 보이지 않음); (b) 스크립트가 고정값 외의 값을 스스로 거부할 때만 재정의 허용(그러면
    재정의는 기본값과 같을 수밖에 없어 게이트가 이해해야 할 코드만 늘어남); (c) digest 형태의 재정의 허용(공격자가 고른
    digest도 리뷰되지 않음). 따라서 다른 SeaweedFS 이미지를 시험하려면 다른 부트스트랩 이미지처럼 대입문과 그
    `VERSIONS.md` 기록을 리뷰된 변경으로 바꿔야 한다.
  - *테스트(`make validate`):* `tests/test_image_lock_followups.py`(테스트 35개): 태그만이거나 읽을 수 없는 `kubectl patch`
    본문(JSON `value`, `--patch=`, YAML flow 본문, 추가된 컨테이너, Secret base64·ConfigMap 데이터, `/data/SIDECAR_IMAGE`의
    JSON 연산, `--patch-file`, `cat`/`echo`/리터럴이 아닌 printf/heredoc에서 온 stdin, `-p "$PATCH"`, `$(...)`, `-f` 대상,
    `copy` 연산, 목록이 아닌 JSON 본문); fsync 재정의와 셸 재정의 형태 열한 가지(여러 줄 문자열 안의 가짜 `fi`, 명령 접두, heredoc 포함); Python 환경 변수 조회, 명령 리스트, 셸
    문자열, 상수, 매니페스트, dict, 키워드 인자와 검증할 수 없는 변형; 따라간 바깥 resources(파일, 디렉터리, 그
    `images:`와 `replacements`), `bases`, 따라갈 수 없는 resources, `fetched_as` 기록 제거, `copy`/`move` 패치 파일; gitlink,
    `.gitmodules`, 프런트엔드 선택 넷, 2 MB `ARG`와 셸 줄(5초 안에 끝남). 고정·기록된 변형은 통과하고, 저장소와 그 실제
    printf Secret 패치, 무조건 대입도 통과한다. D-UPS-19 머지(`a808cfc`)에서 이 파일은 이제 실패 129개와 오류 37개이고(오류는 리뷰
    Python 사례: `a808cfc`에는 Python 스캐너가 없음), 오탐 없음 테스트 넷은 거기서도 통과한다. `tests/test_bootstrap_image_lock.py`는 이제 Python 파일을 Python 스캐너로 읽는다.
  - *리뷰 수정(`ebf9959` 독립 리뷰):* (H1, 셸) `&&`, `||`, `|`, `\`로 끝나는 줄에 이어지는 줄, 백그라운드(`&`)나 파이프
    대입, 모든 함수 본문(`f() { ... }`, `f() ( ... )`, 한 줄 포함)은 조건부로 보므로 거기서 대입한 이미지 변수는 검사된
    대입이 아니다; 리터럴 뒤에 그 이름이 다른 방식으로 나타나면 재바인딩으로 실패한다(`read`, `printf -v`,
    `for`/`select`, `mapfile`/`readarray`, `getopts`, `unset`, `let`, `+=`, 리터럴 없거나 `-l`/`-n` 같은 변환 플래그가 있는
    `declare`/`typeset`/`export`/`local`), 첫 검사된 대입 뒤(또는 함수 안)의 `eval`, `source`, `.`도 실패한다. (H1, Python)
    대문자 `*IMAGE*` 이름은 모든 바인딩이 같은 리터럴의 모듈 수준 `NAME = "<리터럴>"`일 때만 인정된다; 계산된 값(`or`,
    조건식, 호출, `input()`), `+=`, 언패킹, for/with/walrus/except 대상, 매개변수, `global`, import, `del`, `if`·함수 안의
    리터럴은 실패한다(`NAME = re.compile("<리터럴>")`은 패턴이지 이미지가 아님). (M1) `kubectl ... patch`에서는 알려진 전역·
    패치 플래그만 알려진 인자 개수로 받는다; 그 밖의 플래그(`--profile none`, `--vmodule x=2`, `--log-flush-frequency 5s`,
    `--dry-run server`)가 서브커맨드 앞이나 패치 인자 사이에 있거나 본문 플래그가 둘이면 fail closed다. (M2) kubectl 같은
    것(`$KUBECTL`, `${KUBECTL_BIN}`, 백틱, `sh -c` 문자열) 옆에 `patch`가 있거나 `patch` 뒤에 패치 본문/타입 플래그가 오는 줄
    (alias, 래퍼 함수)은 그 단어마다 파싱된 호출이 아니면 실패한다. (M3) printf Secret/ConfigMap 예외는 `image` 검사 전에
    형식의 단순 이스케이프를 풀고, `\x`, `\u`, 8진 이스케이프, JSON `\u` 이스케이프, `%b`, printf 인자 안의 백슬래시를
    거부한다(부트스트랩 패치 여섯 개는 여전히 통과). (M4, Python) `+`/`%`/`.format()` 문자열 식은 접은 한 조각으로
    스캔하고(이미지 자리의 리터럴 아닌 부분은 실패), bytes 리터럴도 스캔하며, 리스트 연결과 모듈 수준 문자열 상수에 든
    명령 이름(`KUBECTL = "kubectl"`)도 명령 리스트가 되고, `env`, `exec`, `nsenter`, `xargs`, `timeout`, `nice`, `nohup`,
    `doas`는 명령 접두다; 계산된 키의 환경 변수 조회, `getattr(os, "environ")`, `from os import environ`, 아무 매핑에서나
    `*IMAGE*` 이름 조회(환경 변수 사본)는 실패하고, `c["image"] = ...`, `V1Container(name, image)`, `containers`/
    `initContainers` 아래 dict는 이미지 자리다. (Low) `/env/N/value`(또는 이미지 이름을 넣는 `/env/N/name`) JSON 6902 연산은
    fail closed이고, `syntax` 키가 `docker/dockerfile:1` 하나뿐인 JSON 객체는 허용 형태다. `ReviewRegressionTests`(테스트
    9개, 파일의 35개 중)는 리뷰어 입력과 이웃 변형을 담으며 `ebf9959`에서 실패 79개다(거기서 이미 실패하던 변형은 회귀
    방지로 남김).
  - *증명하는 것:* `scripts/`, `csp/`, `tests/` 안에서 `kubectl patch`, Python 스크립트, 로컬 Kustomize resource로 정하는
    이미지도 다른 부트스트랩 이미지와 같은 파일별 기록을 따라야 하고, 이미지 변수는 위 형태로 환경 변수에서 값을 받을 수
    없다. *증명하지 않는 것:* 셸 블록 구조는 논리 줄 단위 휴리스틱이다(키워드를 읽기 전에 따옴표
    안 텍스트(여러 줄 포함)·주석·heredoc 본문을 가림; `eval`, `source`한 파일, alias는 따라가지 않지만 이미지 변수가
    검사되면 실패함); 함수 본문 안의 사용도 다른 사용처럼 파일에서 최상위 대입 뒤에 와야 한다(먼저 정의된 함수는 나중에만
    호출돼도 실패); M2 검사는 `patch` 단어를 세므로 그 줄에 `patch` 단어 없이 숨긴 패치 호출(변수로 만든 단어)은 보지
    못한다; 허용된 Secret/ConfigMap stdin 패치에서 printf 인자가 채우는 키와 값은 추적하지 않는다; 이 형태들이 드러내지
    않는 코드로 조립한 Python 이미지(환경 변수 사본의 계산된 키, 실행 시 읽은 값; 단계적으로 만든 명령 리스트와 변수·`**`로
    넘긴 컨테이너 dict는 아래 D-UPS-21이 닫음)는 보지 못한다; 허용된 `fetched_as` 파일은 잠긴 업스트림 아티팩트라고 믿는다
    (부트스트랩 시 `fetch_verified`가 SHA-256 검사)고 그 이미지는 오버레이가 대체하는 인벤토리 목록이다;
    `# syntax=docker/dockerfile:1`에 본문이 Dockerfile이 아닌 파일은 잠그지 않는다(표준 프런트엔드는 빌드할 수 없음); 이미지
    바이트는 가져오지 않는다.
  - *택하지 않은 대안:* (a) stdin에서 읽는 모든 `kubectl patch`를 실패: 부트스트랩이 자격 증명을 argv에 올려야 한다;
    (b) Python의 모든 dict `image` 키를 스캔: 자산 인벤토리와 SBOM 생성기가 렌더된 차트에서 `image` 필드가 있는 보고서
    행을 만든다; (c) `scripts/`·`csp/`·`tests/` 밖의 로컬 resource를 따라가지 않고 모두 거부: 따라가면 정당한 공유 베이스를
    쓸 수 있으면서도 그 이미지를 검사한다.
- **D-UPS-21, Python 명령 리스트와 컨테이너 dict(#103, 2026-12-14):** D-UPS-20 리뷰(`2d0bc4a`)의 Medium 후속 두 건과
  `xargs` Low 지적을 닫는다. 모두 fail closed이고, 버전·태그·digest 변경과 `VERSIONS.md` 행 추가는 없다. 이 형태들은
  현재 저장소에 없다.
  - *닫은 빈틈:* (M1) 파일에 검사된 `*IMAGE*` 상수가 있을 때 `cmd = ["kubectl"]; cmd += ["run", "p", "--image",
    sys.argv[1]]`, `cmd.extend([...])`, 끝이 `--image`인 리스트 뒤의 `cmd.append(sys.argv[1])`, 명령에 이어 붙인 리스트
    (`["kubectl"] + args`, `["kubectl", *args]`)가 통과했다. 리터럴 하나만 명령으로 읽었기 때문이다; (M2)
    `client.V1Container(**{"name": "p", "image": sys.argv[1]})`와, 변수에 담아 `containers` 아래 넣은 dict
    (`{"containers": [c]}`, `containers=[c]`, `spec["containers"].append(c)`)가 컨테이너 모양이 아니라서 통과했다;
    (L1) `echo "$1" | xargs -I{} kubectl patch deploy x -p {}`는 `{}`가 빈 매핑으로 파싱돼 통과했다.
  - *규칙(`check-pin-enforcement.py`):* (M1) 리스트·튜플 리터럴(빈 것, 불투명한 한 항목으로 남는 `*` 항목이 있는 것, 타입 표기 `x: T = [...]` 포함)에 묶인 이름은 같은 블록에서 그 뒤에 오는
    문장을 따라간다: `x += [<리터럴 리스트>]`, `x = x + [...]`, `x.append(e)`, `x.extend([...])`, `x.insert(<정수>, e)`를
    순서대로 접어 넣고, 접은 리스트를 명령 한 줄로 스캔한다(이미지 위치의 리터럴 아닌 값은 전처럼 실패). 한 번만 묶이고
    깔끔하게 접힌 이름을 이어 붙이면 그 항목으로 바꾼다. 그 밖의 변경은 접을 수 없다: 리터럴 아닌 값의 `+=`/`extend`,
    슬라이스·항목 대입, `del x[...]`, 다른 리스트 메서드, 중첩 블록(`if`/`for`/`while`/`try`/`with`)이나 다른 함수 안의
    변경, 별칭(`y = x`, `x.copy()`, `list(x)`, `x[:]`), 여러 번 묶이거나 접을 수 없게 바뀐 이름의 이어 붙이기. 접을 수
    없는 변경은 리스트의 알려진 문자열(리터럴과 모든 변경의 리터럴)에 이미지 플래그(`--image`, `--image=...`)나 명령
    이름이 있으면 실패한다. 단 모든 바인딩이 `helm template`, `helm version`, `kubectl get`, `kubectl kustomize`로
    시작하면 예외다(렌더나 조회에 덧붙이는 선택 인자; 자산 인벤토리 생성기의 `command.extend(extra_args)`가 이 형태).
    마지막 항목이 맨 `--image`인 명령 리스트는 실패한다. (M2) dict 리터럴은 `name`과 `image` 키를 함께 가지거나, 호출이나
    dict에 `**`로 풀리거나, `containers`/`initContainers`/`ephemeralContainers` 키·키워드(`init_containers=`,
    `ephemeral_containers=` 포함) 아래 나열되거나, `x["containers"]`나 `x.containers`에 append·insert·extend되거나, 그런
    자리에 쓰인 이름에 묶이면 이미지 위치다. (L1) 같은 단순 명령에서 `xargs`가 실행하는 `kubectl patch`는 본문과 관계없이
    fail closed다.
  - *M1 설계 결정:* 한 블록 안에서 문장 순서대로 리터럴 변경을 접고 나머지는 fail closed. 대안: (a) 명령을 담은 리스트의
    모든 변경을 실패: 자산 인벤토리 생성기가 `if` 안에서 선택적 `helm template` 인자를 덧붙이고, 렌더나 조회는 이미지를
    실행할 수 없다; (b) 분기·함수를 넘는 데이터 흐름 분석: 저장소가 쓰지 않는 형태에 비해 코드가 훨씬 많고, 포기하는
    곳에서는 결국 같은 fail closed 답이다; (c) 모든 이름의 리스트 메서드 호출을 실패: 보고서 생성기가 반복문에서
    `append`/`extend`로 Markdown 줄 리스트를 만든다.
  - *테스트(`make validate`):* `tests/test_image_lock_followups.py`의 `DUps21Tests`(테스트 4개, 파일 전체 39개): M1 형태
    23개(리뷰 입력 세 개, 명령의 `insert`, 빈 리스트, `x = x + [...]`, 튜플, `docker run`, 함수 본문, 리터럴 아닌
    `extend`/`+=`, 반복문, 분기, 슬라이스·항목 대입, 계산된 `insert` 인덱스, 끝의 `--image`, `+`·`*` 이어 붙이기, 별칭,
    명령 이름 상수, 묶인 리스트 안의 `*` 항목, 타입 표기 바인딩), M2 형태 9개, `xargs` 형태 3개, 아래 리뷰 형태 15개가 실패한다; 검사된 상수로 접은 리스트, 선택적
    `helm template` 패턴, 조건부 `kubectl get` 플래그, 면제 머리 뒤의 덧붙이기, 보고서 줄 리스트, 보고서 행, 검사된 상수를
    쓴 컨테이너 dict는 통과한다. D-UPS-20
    게이트(`056bbae`, `7be680c`에서도 같음)에서는 실패해야 할 하위 테스트 50개 중 47개가 실패한다(이미 거기서 실패하던
    세 개, 계산된 `insert` 인덱스·`imageName` dict·`xargs -I %`는 회귀 방지로 남김); `5d34191`(리뷰 수정 전)에서는 리뷰
    하위 테스트 15개가 모두 실패한다.
  - *리뷰 수정(`5d34191` 독립 리뷰):* (Medium) `helm template`/`kubectl get` 면제가 처음 머리만 보았기 때문에
    `cmd = ["kubectl", "get"]; cmd[1] = "run"; cmd.append(sys.argv[1])`, `cmd[1:] = sys.argv[1:]`, 중첩된
    `cmd.insert(1, "run")`, `del cmd[1]`/`remove`/`pop` 뒤의 `extend`, `c2[1] = "run"`으로 바꾼 별칭이 통과했다: 이제
    면제는 접을 수 없는 모든 변경이 순수한 덧붙이기(`+=`, `.append`, `.extend`, 리터럴 인덱스 2 이상의 `.insert`)일 때만
    유지되고, 그 밖의 변경, 별칭, 이어 붙이기, 같은 함수 안에서 리터럴 아닌 값으로의 재바인딩(`cmd = sys.argv[1:]`)은
    면제를 없앤다. (Low) 월러스(`cmd := [...]`), 연쇄 대입(`cmd = base = [...]`), 튜플 풀기(`cmd, y = [...], 1`), 속성
    대상(`self.cmd = [...]`)도 이제 리스트를 묶는다(접지는 않으므로, 명령이나 `--image`를 담은 그런 리스트의 변경은
    실패). 게이트가 추적하지 않는 리스트(매개변수, `self.x`)에 `--image` 리터럴을 넘기는 변경도 실패한다. (Low)
    이어 붙일 때 `cmd[:]`, `list(cmd)`, `cmd.copy()`를 `cmd`로 풀이한다(`subprocess.run(cmd[:] + ["--image", x])`는
    이제 실패).
  - *증명하지 않는 것:* 게이트가 볼 수 없는 다른 이름으로 바꾼 리스트(그것을 바꾸는 함수에 넘김, `getattr(x, "append")`,
    `operator.iadd`), 호출 결과의 이어 붙이기(매개변수의 이어 붙이기, 즉 명령 래퍼 형태는 아래 D-UPS-22가 닫음),
    `dict(...)`,
    컴프리헨션, 함수 반환값으로 만든 뒤 적용하는 컨테이너 dict, 두 번째 변수나 호출을 거쳐 `containers` 아래 놓인 `name`
    키 없는 컨테이너 dict(`cs = [c]; {"containers": cs}`, `spec.setdefault("containers", []).append(c)`,
    `spec["containers"][0] = c`), 허용된 `helm template`/`kubectl get` 머리에 덧붙인 인자(`helm --set image=...`는 아래
    D-UPS-25 전까지 게이트가 주장하는 범위 밖이었다. D-UPS-25는 helm 명령 줄에 보이는 값 재정의를 검사하며, Python
    `helm template` 머리에 덧붙인 인자는 여전히 보지 않는다). 변경은 파일 전체에서 이름으로 리스트에 묶인다(보수적: 다른 함수의 같은 이름 리스트는
    실패만 더할 수 있음); 리터럴 아닌 값으로의 재바인딩만 리스트를 묶는 함수 안으로 한정한다.
- **D-UPS-22, Python 명령 래퍼(#103, 2026-12-14):** D-UPS-21이 남긴 래퍼 한계를 닫는다. fail closed이며 버전·태그·digest
  변경도 `VERSIONS.md` 행 추가도 없다. 저장소의 어떤 호출도 우회가 아니었다.
  - *닫은 틈:* `scripts/common/live_checks.py`의 `def kubectl(*args, ...): return subprocess.check_output(["kubectl",
    "--request-timeout=30s", *args], ...)`는 매개변수로 명령 리스트를 만들기 때문에, 같은 파일이나 그것을 가져오는
    파일(`scripts/ops/pipeline_e2e.py`가 `from live_checks import kubectl`로 가져옴)의
    `kubectl("-n", "x", "run", "p", "--image", sys.argv[1])` 같은 호출은 명령 리스트가 아니라 함수 호출이어서 통과했다.
  - *규칙(`check-pin-enforcement.py`, `_py_wrappers`):* 자기 매개변수를 명령 리스트에 이어 붙이는 함수(모듈 수준,
    중첩, 메서드)는 래퍼다: `[<머리>, *p, <꼬리>]`, `[<머리>] + p`(`list(p)`, `tuple(p)`, `p[:]`, `p.copy()`도),
    한 번 묶인 리스트에 대한 `x += p`/`x.extend(p)`, 통째로 쓰인 `*args`(`subprocess.run(args)`: 호출 인자가 명령 전체).
    머리는 `PY_COMMANDS` 명령으로 시작해야 한다(`["git", *args]`는 래퍼가 아님). 래퍼의 각 호출(같은 파일에서 이름이나
    `self.`/`cls.`로; 다른 스캔 파일에서 `from M import f [as g]`, `import M [as a]` 뒤 `a.f(...)`, `from P import M`,
    상대 가져오기로; 모듈 이름은 `scripts/`/`csp/` 아래 점 경로가 그 이름으로 끝나는 모든 스캔 파일과 일치)은 머리, 그
    매개변수에 해당하는 호출 인자(가변 인자면 이름 있는 위치 인자 뒤의 위치 인자, 리스트 매개변수면 그 위치·키워드
    인자), 꼬리를 이은 명령 한 줄로 스캔한다. 그래서 다른 명령 리스트처럼 리터럴 아니거나 검사되지 않은 이미지는
    실패하고, 고정된 리터럴이나 검사된 `*IMAGE*` 상수는 통과한다. D-UPS-21이 풀이한 리스트의 `*x` 인자는 펼치고, 그 밖의
    것(`*sys.argv[1:]`)은 `--` 앞의 알려진 단어에 이미지 플래그나 알려진 명령의 이미지 실행 하위 명령(`run`, `create`,
    `debug`, `set`, `patch`, `pull`)이 있을 때만 실패한다. 맨 `--image`로 끝나는 호출은 실패한다. 다른 호출에 이어 붙인
    매개변수(`scripts/ops/pipeline_e2e.py`의 `kafka_probe(*args)`는 인자를 `kubectl`에 넘김)나 리터럴 아닌 첫 항목 뒤의
    매개변수(`[exe, *args]`)는 모델링하지 않는다: 그런 래퍼의 호출은 인자 중 하나가 이미지 플래그 리터럴(`--image`,
    `--image=...`, f-string이나 리스트 인자의 항목도)이면 실패한다.
  - *설계 결정:* 래퍼마다 리터럴 머리를 한 번 기록하고(스캔하는 모든 Python 파일에 대한 파일별 사전 패스, 파일과
    함수 이름이 키) 각 호출에서 기존 명령 줄 검사를 재사용한다. 대안: (a) 모든 래퍼 정의를 실패시킴:
    `live_checks.kubectl`은 많은 조회와 exec가 쓰는 공용 라이브 테스트 전송 수단이다; (b) 함수 간 데이터 흐름
    (`kafka_probe`를 `kubectl`로 따라가 머리를 접음): 전달 래퍼에는 정확하지만, 저장소가 `exec`에만 쓰는 한 형태를 위해
    파일을 넘는 고정점 계산이 필요하다; (c) 호출의 불투명한 `*x`를 늘 실패시킴: `kafka_probe` 자신이
    `kubectl(..., "exec", ..., *args)`를 호출하므로, 이미지를 실행할 수 없는 명령에 대한 오탐이 된다.
  - *테스트(`make validate`):* `tests/test_image_lock_followups.py`의 `DUps22Tests`(테스트 6개, 파일 전체 45개): 같은
    파일 23형태(`--image` 뒤의 argv·매개변수·태그만 있는 리터럴·f-string, 끝의 맨 `--image`, `run`/`set image`/`--image`
    옆으로의 불투명한 이어 붙이기, `docker`와 튜플 머리, `["kubectl"] + list(args)`, 위치·키워드·변수로 넘긴 리스트
    매개변수, 풀이된 `*a`, `run`을 담은 머리, 명령 이름 상수, 통째로 쓰인 가변 인자, 중첩·메서드 래퍼, `--image`와
    f-string을 받는 전달 래퍼, 리터럴 아닌 머리), 가져오기 10형태(`from live_checks import kubectl`,
    `from common.live_checks import ...`, 별칭, 별칭+f-string, `import live_checks`, `import ... as lc`, 점 모듈 속성,
    `from common import live_checks`, 불투명한 이어 붙이기, 가져온 `kafka_probe`), 새 모듈 2형태(상대 가져오기, 모듈
    속성)는 실패하고; 고정 상수, 고정 리터럴, 리스트 매개변수로 넘긴 고정 상수, `live_checks`·`pipeline_e2e` 호출 패턴,
    `--` 뒤의 불투명한 이어 붙이기, 불투명한 `get`, `git` 래퍼, `print`식 가변 인자는 통과하며, 고정 상수를 쓰는 가져온
    래퍼는 `VERSIONS.md` 기록을 요구한 뒤 기록이 있으면 통과하고, 저장소는 바뀌지 않고 통과한다. D-UPS-21 게이트
    (`3edf235`)에서는 실패해야 할 35건 중 32건이 통과한다(f-string `--image=` 3형태는 f-string을 따로 스캔하므로 거기서도
    이미 실패했다; 회귀 방지용으로 남김).
  - *증명하지 않는 것:* 다른 이름으로 닿는 래퍼(`run = kubectl`, `functools.partial`, `getattr`, 콜백 인자, `from M import *`), 람다,
    `self`/`cls` 아닌 인스턴스 속성을 통한 호출, 스캔하는 Python 파일 밖에 정의된 래퍼(`scripts/ci/`, 테스트, 설치된
    패키지), 완전히 불투명한 호출(`kubectl(*sys.argv[1:])`: 하위 명령이나 플래그를 가리키는 알려진 단어가 없음), 이미지
    플래그 리터럴 없이 전달 래퍼에 불투명하게 이어 붙인 호출(`kafka_probe(*sys.argv[1:])`). 모듈 이름은 가져오는
    스크립트의 실제 `sys.path`가 아니라 경로 접미사로 맞춘다(보수적: 추가로 일치하면 검사만 늘어남). 아래 D-UPS-23이
    닫음: 별표 붙은 리스트/튜플 리터럴 인자나 항목(`kubectl(*["run", ...])`), 이미지 플래그 리터럴만 검사하던 명령 이름
    호출로의 전달(`kp("set", "image", "deploy/x", f"c={x}")`), 이름에 묶인 `list(args)`나 슬라이스로 읽은 가변 인자.

- **D-UPS-23, 별표 리터럴과 전달 래퍼(#103, 2026-12-14):** D-UPS-22 독립 리뷰의 Medium 1건과 Low 2건을 닫는다. fail
  closed이며 버전·태그·digest 변경도 `VERSIONS.md` 행 추가도 없다. 저장소의 어떤 호출도 우회가 아니었다.
  - *닫은 틈:* 별표(`*`) 붙은 리스트/튜플 리터럴은 불투명한 항목 하나였기 때문에 `kubectl(*["run", "p", "--image", x])`,
    `kubectl(*["set", "image", "deploy/x", "c=nginx:latest"])`(래퍼 호출), `subprocess.run(["kubectl", *["run", "p",
    "--image", x]])`(명령 리스트)가 통과했다. 매개변수를 다른 호출로 넘기는 래퍼(`def kp(*a): return kubectl("-n", "x",
    *a)`)는 이미지 플래그 리터럴만 검사했으므로 `kp("set", "image", "deploy/x", f"c={x}")`가 통과했고, `rest =
    list(args)`나 슬라이스(`args[0:]`)로 읽은 가변 인자는 가변 인자로 보지 않았다.
  - *규칙(`check-pin-enforcement.py`, `_py_inline_starred`, `_py_wrappers`):* 별표 항목을 읽는 모든 곳(명령 리스트나
    `+` 체인의 항목, 묶이거나 접힌 리스트, 래퍼 자신의 머리, 래퍼 호출의 인자)에서 별표 붙은 리스트/튜플 리터럴을 그
    항목들로 재귀적으로 바꾼다. 그 밖의 별표 항목은 D-UPS-21/22 처리를 그대로 따른다. 함수 이름이 `PY_COMMANDS` 명령인
    호출(`kubectl(...)`, `self.kubectl(...)`, `lc.docker(...)`)에 이어 붙인 매개변수는, 이어 붙인 자리 앞에 리터럴
    `--`가 없으면 그 명령의 래퍼다: 머리 = 명령 이름과 이어 붙인 자리 앞의 호출 인자, 꼬리 = 뒤의 인자. 그래서 그 호출은
    명령 줄 검사를 모두 받는다(D-UPS-22가 `--image` 리터럴이면 무조건 실패시키던 고정 상수는 이제 통과). `--` 뒤나 그
    밖의 호출에 이어 붙인 매개변수는 전처럼 불투명하다. 래퍼 안에서 매개변수의 통째 복사나 아무 슬라이스(`list(a)`,
    `tuple(a)`, `a.copy()`, `a[1:]`), 그리고 함수 안에서 그중 하나에 한 번 묶인 이름(`rest = list(args)`)은 그 매개변수다.
  - *설계 결정:* `*`를 일반적으로 풀이하지 않고 별표 항목을 읽는 몇 곳에서 리터럴을 펼치며(도우미 하나), 전달은
    호출 대상의 이름으로만 모델링한다. 대안: (a) 모든 별표 리터럴을 실패시킴: 조회 명령(`*["get", "pods"]`)에는 정당한
    형태다; (b) 호출 대상을 다른 래퍼까지 따라가 머리를 접음(파일을 넘는 함수 간 분석): 정확하지만 저장소가 쓰지 않는
    형태를 위한 고정점 계산이다; (c) 모든 불투명한 전달 호출에 이미지 실행 하위 명령 규칙을 적용: `def log(*a):
    print(*a)`도 전달이므로 `log("run", x)`가 오탐이 된다.
  - *테스트(`make validate`):* `tests/test_image_lock_followups.py`의 `DUps23Tests`(테스트 2개, 파일 전체 47개): 실패해야
    할 24형태(래퍼 호출, 이름 있는 위치 인자 뒤, 리스트 매개변수의 별표 리스트/튜플/중첩 리터럴; 명령 리스트·`+` 체인·
    묶인 리스트·접힌 리스트·래퍼 머리의 별표 리스트/튜플/태그/명령; `set image`+f-string, 태그, `--image`, 별표 리스트,
    `run`으로의 불투명한 이어 붙이기를 받는 전달 래퍼; `list(args)`, `+`와 함께 쓴 `tuple(args)`, `args[0:]`, 묶인
    슬라이스로 읽은 가변 인자)와 통과해야 할 11형태(별표 리스트 안의 고정 리터럴과 검사된 상수, 별표 조회, 고정 상수와
    조회를 받는 전달 래퍼, `--` 뒤의 전달, 조회에 쓴 `list(args)`, `list`를 거친 `print`식 가변 인자). D-UPS-22 게이트
    (`1431568`)에서는 실패해야 할 24건 중 16건이 통과한다(나머지 8건은 거기서도 스캔된 상수나 불투명 이어 붙이기 규칙으로
    이미 실패했다; 회귀 방지용으로 남김). 고정 상수를 받는 전달 래퍼는 거기서 실패했다.
  - *증명하지 않는 것:* 명령 이름이 아닌 함수로의 전달(`def kp(*a): return run_kubectl(*a)`)은 여전히 이미지 플래그
    리터럴만 검사한다(D-UPS-22 규칙). 전달 래퍼의 스캔 줄은 바깥 호출 자신의 단어를 담을 뿐 안쪽 래퍼의 머리와 꼬리는
    담지 않는다(`--request-timeout=30s` 없는 `kubectl -n x ...`; 이미지 검사에는 영향 없음). 한 래퍼에 이어 붙인 리스트
    매개변수 둘은 서로를 리터럴 단어로 둔 채 하나씩 검사하며 합쳐 보지 않는다. 기본 인자 값의 이미지(`def
    k(image="nginx:latest")`), `**{"args": [...]}`를 거친 호출, 매개변수를 셸 문자열로 잇는 래퍼(`" ".join(args)`)는
    모델링하지 않는다. 매개변수 별칭은 한 번 묶인 이름뿐이며, 반복문이나 컴프리헨션으로 다시 만든 매개변수는 아니다.
- **D-UPS-24, 별표 붙은 `list()` 호출과 가변 인자 복사(#103, 2026-12-14):** D-UPS-23 독립 리뷰의 Low 2건을 닫는다.
  fail closed이며 버전·태그·digest 변경과 `VERSIONS.md` 행 추가는 없다. 저장소의 어떤 호출도 우회가 아니었다.
  - *닫은 빈틈:* 리터럴을 감싼 별표 호출은 불투명한 항목 하나로 남아 `kubectl(*list(["run", "p", "--image", x]))`,
    `kubectl(*tuple([...]))`, `subprocess.run(["kubectl", *list([...])])`, `kubectl(*(w for w in [...]))`가
    통과했다. 래퍼 안에서 `rest = [*args]`(또는 `(*args,)`, `[*args[1:]]`) 뒤 `subprocess.run(["kubectl", *rest])`는
    `k("run", "p", "--image", sys.argv[1])`에서 통과했지만 `["kubectl"] + rest`는 실패했다. 리스트 리터럴 경로가
    `*rest`를 `+` 경로처럼 풀지 않았고 `[*args]`가 매개변수 별칭이 아니었다.
  - *규칙(`check-pin-enforcement.py`, `_py_literal_items`, `_py_inline_starred`, `_py_wrappers`):* `<x>`가
    리스트/튜플 리터럴이거나 다시 이 형태들 중 하나일 때, 별표 붙은 `list(<x>)`, `tuple(<x>)`, 항등 컴프리헨션
    `(w for w in <x>)`/`[w for w in <x>]`를 별표 리터럴처럼 펼친다. 그 밖의 별표 호출(`sorted()`, 거르거나 바꾸는
    컴프리헨션)은 전처럼 불투명하다. 래퍼 안에서 `[*p]`와 `(*p,)`는 `p`이며(D-UPS-23의 복사·슬라이스와 함께이므로
    `[*args[1:]]`, `[*별칭]`도), 래퍼의 리스트 리터럴은 `+` 체인처럼 `_PyLists.expand`로 읽어 한 번 묶인 리스트
    이름의 별표가 그 항목으로 풀린다. 단 함수 자신의 매개변수나 그 별칭인 이름은 풀지 않는다(`_PyLists.resolved`는
    파일 전체에서 이름만으로 찾으므로, 다른 함수·모듈 수준·클래스의 `args = ['get']`가 래퍼의 `*args`를 대신하면
    안 된다. 모듈 수준 `args = ['get']`이 있을 때 `['kubectl'] + args`가 통과하던 기존 우회도 함께 닫힌다).
  - *설계 결정:* 항목이 정적으로 리터럴의 항목과 같은 항등 형태만 푼다. 대안: (a) 모든 별표 호출 실패:
    `*sorted(x)` 같은 조회는 정당하다. (b) 임의 컴프리헨션 평가: 필터나 매핑은 항목을 바꾸며 평가기가 필요하다.
  - *테스트(`make validate`):* `tests/test_image_lock_followups.py`의 `DUps24Tests`(테스트 4개, 파일 전체 51개):
    실패해야 하는 30개 형태(래퍼 호출·명령 리스트·`+` 체인·묶인 리스트·전달 래퍼에서의 별표 `list([...])`,
    `tuple([...])`, `list((...))`, 중첩 `list(tuple(...))`, 제너레이터, 리스트 컴프리헨션; `[*args]`, `(*args,)`,
    `[*args[0:]]`, 별칭의 별칭, 별칭의 `list()`, 리스트 매개변수 복사, `+ rest`를 거친 가변 인자; 파일의 다른 곳에서
    같은 이름이 리스트로 묶인 래퍼 매개변수: 다른 함수, 모듈 수준 `[]`와 `['get']`, 호출 뒤, 클래스 속성, 리스트
    매개변수, 이름 그대로와 `list()`의 `+` 체인, 별칭)와 통과해야 하는 11개 형태(이 형태들을 거친 고정 리터럴과
    검사된 상수, 별표 조회, 조회와 고정 상수를 쓰는 `[*args]`/`(*args,)`, 다른 곳의 같은 이름 리스트와 고정 상수,
    `[*a]`를 거친 `print`형 가변 인자). D-UPS-23 게이트(`e4004c5`)에서는 실패해야 하는 30개 중 19개가 통과한다.
    나머지 11개(별표 `docker run` 명령, `+ rest`, `list(rest)`, 같은 이름 사례 8개)는 이미 실패했으며 회귀 방지로
    남긴다. 같은 이름 사례 7개는 래퍼 안에서 이름을 파일 전체로 풀던 첫 D-UPS-24 커밋(`1808f0a`)을 통과했다(독립
    리뷰 지적).
  - *증명하지 않는 것:* 항등이 아닌 별표 호출(`*sorted([...])`, `*map(str, [...])`, `*(w for w in [...] if w)`),
    `*` 아래의 집합 리터럴과 집합 컴프리헨션(`*{...}`, 순서 없음), 생성기 둘인 컴프리헨션(`*(w for x in [0] for w
    in [...])`), 래퍼 안에서 컴프리헨션으로 다시 만든 매개변수(`[a for a in args]`, `*(a for a in args)`)는 불투명하게
    남으며 앞의 알려진 단어에 이미지 플래그가 없으면 통과한다. 그 밖의 D-UPS-23 한계는 그대로다.

- **D-UPS-25, helm 값 재정의(#103, 2026-12-14):** D-UPS-21이 게이트 범위 밖으로 남긴 `helm --set image=...` 한계를
  닫는다. fail closed이며 버전·태그·digest 변경과 `VERSIONS.md` 행 추가는 없다.
  - *닫은 빈틈:* 게이트는 각 차트의 버전(`check_shell_helm`)을 고정하고 부트스트랩 이미지 잠금은 잠긴 차트가 배포하는
    이미지를 기록했지만(`bootstrap-upstream-images.yaml`, 부트스트랩 자신의 `--set` 플래그로 추출), `helm install`,
    `helm upgrade`, `helm template`(부트스트랩은 `helm template`을 `kubectl apply`로 넘기므로 렌더만이 아니다)는
    `--set`, `--set-string`, `--set-literal`, `--set-file`, `--set-json`, `-f/--values <파일>`, `--post-renderer`로
    그 이미지를 바꿀 수 있고 `--reuse-values`/`--reset-then-reuse-values`는 클러스터에 설정된 재정의를 되살린다.
    이 중 어느 것도 읽지 않아 `helm upgrade --install cilium "${FETCH_DIR}/cilium-1.20.0.tgz" --version 1.20.0
    --set image.tag=v2`가 통과했다(아래 실패해야 하는 123개 중 119개가 D-UPS-24 게이트 `298925b`를 통과).
  - *규칙(`check-pin-enforcement.py`, `helm_value_overrides`):* 스캔하는 셸 텍스트(heredoc 본문 포함), 셸 줄로 바꾼
    Python 텍스트(명령 리스트와 래퍼 호출, D-UPS-20~24), 모든 Makefile(`Makefile`, `makefile`, `GNUmakefile`,
    `*.mk`)과 `demo/`·`scripts/ci/` 아래 `*.sh`(`check_shell_helm`이 읽는 나머지 파일; 이 규칙만 적용)의 논리 줄에
    있는 모든 `helm install|upgrade|template`을 전역 플래그 뒤부터 다음 `|`, `;`, `&&`, `||`, `&`까지 helm v3.16.4의
    값 플래그(`-f`, `-fFILE`, `-f=FILE`, `--values=`, `-if` 같은 짧은 옵션 묶음)로 파싱한다. 키 경로의 한 구간(소문자,
    `[n]` 제거)이 `image`, `images`, `repository`, `registry`, `tag`, `digest`이거나 `image`를 포함하면(`imageName`,
    `imageTag`, `imageRegistry`, `image.override`, `sidecarImage` 등) 이미지 키다. 단 `imagePullPolicy`,
    `pullPolicy`, `imagePullSecrets`, `pullSecrets` 구간이 있으면 아니다. (1) `--set`, `--set-string`(둘 다 `{}` 밖의
    이스케이프되지 않은 쉼표에서 나눔), `--set-literal`: 이미지 키의 값은 리터럴 `repo:tag@sha256:<64 hex>`여야 하며
    `--image=`처럼 부트스트랩 이미지 잠금에 들어간다(`VERSIONS.md`의 `<파일> IMAGE <ref>` 기록, 배포 고정이 있으면 그
    digest). 리터럴이 아닌 키는 실패한다. (2) 이미지 키의 `--set-file`, 리터럴이 아니거나 JSON으로 디코드되지 않는
    `--set-json`(각 `key=<json>` 쌍을 이스케이프까지 디코드해 키 경로 아래 스칼라를 `--set` 값처럼 검사), `--post-renderer`, `--post-renderer-args`, `--reuse-values`, `--reset-then-reuse-values`는 실패한다.
    (3) `-f/--values`(쉼표 목록 포함): 저장소 루트 기준 상대 경로나 `${<NAME>ROOT}/...`는 저장소 파일이어야 하고,
    YAML로 읽어 이미지 키 경로 아래의 모든 스칼라를 `--set` 값처럼 검사한다. 단 배포 `VERSIONS.md` 고정과 같은 값은
    파일별 기록이 필요 없다(렌더가 다시 읽는 차트 자신의 `values.yaml`). stdin(`-`), URL, 프로세스 치환, 절대 경로나
    저장소 밖 경로, 그 밖의 변수 경로, 없는 파일, 파싱할 수 없는 YAML은 실패한다. (4) `"${NAME[@]}"`/`${NAME[*]}`는
    같은 파일의 모든 `NAME=(...)`/`NAME+=(...)` 단어로(모든 분기를 합쳐) 바꾼다. 그런 대입이 없거나 다른 방식으로
    묶인 이름(`NAME[i]=`, `read -a` 등), `"$@"`/`$*`, 풀지 못한 Python 이어 붙이기(`*x`, `${PYSPLICE[@]}`로 표시)는
    실패한다. 단 Python `helm template`으로의 이어 붙이기는 예외다(D-UPS-21 렌더 면제 유지). (5) 명령의 위치 인자가 둘보다
    많으면(helm은 릴리스와 차트까지만 받는다) 그중 변수나 명령 치환 단어는 위치와 관계없이 모두 실패한다(이스케이프하지 않은
    백틱 치환을 어디든 담은 단어도 따옴표 유무와 관계없이 그런 단어로 친다; 셸 줄과 Python
    명령 리스트·래퍼 호출; 구멍이 메시지 텍스트인 Python 문자열 상수는 제외). (6) 백틱·`$( ... )`/`<( ... )` 안,
    `sh|bash|zsh|dash|ksh|ash -c`(`-ec`, `-lc`, `-euo pipefail -c`, `--norc -c`, `-c -- '...'` 포함)의 스크립트, `<<<`
    here-string, `eval` 뒤 단어의 helm 명령은 각각 한 줄로 파싱한다. (7) 백스톱: 셸·Makefile 줄의 텍스트(따옴표 문자열
    포함)에 든 `helm [플래그] install|upgrade|template` 명령이 직접 또는 (6)을 거쳐 helm 명령으로 파싱된 수보다 많고,
    재정의 플래그 단어(`--set*`, `--values`, `--post-renderer`, `--post-renderer-args`, `--reuse-values`,
    `--reset-then-reuse-values`, 또는 글자에 `f`가 든 단일 대시 짧은 플래그 단어: `-f`, 붙여 쓴 `-f/tmp/v.yaml`이나
    `-f-`, 묶음 `-if`/`-fi`; `--force`와 `-n`은 플래그 단어가 아니다)도 있으면 "helm override in an
    unparsed shell string"으로 실패한다(셸로 파이프하는 문자열, `vagrant ssh -c '...'`, `ssh host "helm ..."`, 그런
    명령을 그대로 적은 로그 메시지). (8) 텍스트에 `install|upgrade|template`의 명령 단어로 쓰인 변수 확장이나 명령
    치환(`$HELM`, `"${HELM}"`, `${HELM:-helm}`, Makefile `$(HELM)`이나 `$$(which helm)`, `$(which helm)`,
    `"$(command -v helm)"`, `` `which helm` ``, 위치·특수 매개변수 `$1`-`$9`, `${N}`, `$@`, `$*`; 변수 이름·치환 본문 무관, 그 사이의 전역 플래그 단어와 값(`-n ns`,
    `--debug`) 허용)과 재정의 플래그 단어가 함께 있는 줄은 "helm held in a variable"로 실패한다. 재정의 플래그 단어가
    없으면 그 명령을 리터럴 `helm` 명령으로 읽어 규칙 4·5를 단어에 적용한다(`$HELM upgrade x c ${SETS}`, `"$@"`,
    풀리지 않는 배열 스플라이스는 실패). 키는 helm strvals 파서처럼 읽는다. 백슬래시는 다음 문자를 무엇이든 이스케이프한다
    (`ima\ge`는 `image`). values 파일
    참조는 따로 보고하며 D-UPS-17 최소 개수에 세지 않는다.
  - *발견(저장소 텍스트, 2026-12-14):* cilium·MetalLB·Flink 오퍼레이터 줄과 `tests/15`는 이미지 키를 설정하지 않는다.
    부트스트랩의 두 렌더는 `DATA_PROFILE_VALUES`/`PLATFORM_EXTRA_VALUES`로 `gitops/values/sso.yaml`,
    `profile-full.yaml`, `shop-generator-lab.yaml`을 읽는다(이미지 키 없음). `tests/19`는
    `gitops/charts/beluga-platform/values.yaml`을 다시 읽으며 그 이미지 4개는 배포 고정과 같다. 두 곳은 규칙이 풀 수
    없는 변수 values 경로를 쓴다: (a) `scripts/gitops/01-argocd-bootstrap.sh:857`(helm 줄 859에서 보고)
    `PLATFORM_EXTRA_VALUES+=(-f "${BELUGA_PLATFORM_VALUES_EXTRA}")`, 환경 변수가 정하는 values 파일(`kakao-up.sh`는
    `values-kakao.yaml`을 넘김)을 `kubectl apply`로 적용; (b) `tests/19-kakao-overlay-static.sh:131`
    `helm template gitops/charts/beluga-data -f "$1"`, 임시로 만든 낡은 `sso.yaml`의 실패 확인 렌더로 출력은 버린다.
    리드 결정: 두 스크립트 모두 바꾸지 않는다(Kakao 경로를 실행해 변경을 검증할 수 없었다). 둘 다 보완 통제를 둔
    검토된 예외다(아래).
  - *예외(`scripts/ci/helm-values-exceptions.yaml`, `helm_values_exceptions`):* 항목마다 저장소 `file`, `-f` 단어를
    담은 정확한 논리 줄 `line`(공백 축약; 배열 단어면 helm 줄이 아니라 `NAME+=(...)` 줄), values `path` 단어,
    `reason`, 그리고 풀릴 수 있는 `candidates`를 적는다. 항목은 그 파일의 그 줄과 그 경로에만 맞는다. 그 밖의 변수
    values 경로는 여전히 실패하며, 스캔한 어떤 줄도 맞지 않는 항목(줄이 없어지거나 바뀜)은 낡은 항목으로 게이트를
    실패시킨다. 보완 통제: 모든 후보는 존재해야 하고 리터럴 `-f` 파일과 같은 이미지 키 규칙으로 스캔한다.
    `render_only: true`는 후보 없는 `tests/` 아래 파일에만 허용되며, 그 줄이 출력을 파이프로 넘기지 않는
    `helm template`이어야 한다(함수 출력을 호출자가 어떻게 쓰는지는 따라가지 않으며 그 테스트의 검토에 기댄다). 항목: (a) 후보 `gitops/charts/beluga-platform/values-kakao.yaml`(`kakao-up.sh`가
    넘기는 파일; 현재 이미지 키 없음); (b) 렌더 전용, 후보 없음. 이번 변경에서 Kakao 부트스트랩 자체는 실행하지
    않았다: 예외는 검토된 후보를 기록할 뿐, Kakao 노드가 실행 시 무엇을 넘기는지 증명하지 않는다.
  - *설계 결정:* 차트에 따라 의미가 달라지지 않는 형태 하나, 즉 완전한 고정 참조만 허용하고 D-UPS-17 파일별 기록을
    재사용한다. 대안: (a) 지시서가 제안한 digest만 있는 재정의(`*.digest=sha256:...`) 허용: 내용은 묶지만
    `VERSIONS.md` 기록에는 묶지 않아 나중의 digest 교체가 보이지 않고, 차트는 다른 키가 켜지 않으면 digest를 무시할 수
    있어(cilium `useDigest`) 옆의 저장소·태그 재정의가 고정되지 않은 채 남는다. (b) 나뉜 `repository`/`tag`/`digest`
    키를 참조 하나로 조립: 렌더 없이는 같은 차트 의미 문제. (c) 각 명령을 `helm template`으로 렌더해 이미지 비교:
    정확하지만 CI에 업스트림 아카이브가 필요하고(부트스트랩은 실행 시 받음) 모든 셸 형태의 렌더러가 필요하다.
    (d) `helm template`을 렌더 전용으로 면제: 부트스트랩이 그 출력을 적용한다.
  - *테스트(`make validate`):* `tests/test_helm_override_lock.py`(테스트 16개): 셸 83개, Makefile 5개, Python 15개의
    실패해야 하는 형태(태그·저장소·레지스트리·digest만·나뉜·리스트·리터럴 아닌 `--set*` 값, 두 번째 쌍, `--set=`,
    리터럴 아닌 키, `--set-file`, `--set-json`, `--post-renderer`, reuse 플래그, 각 `-f` 출처, 이미지 키가 있는 values
    파일, null과 깨진 YAML, 붙여 쓴·묶은 `-f`, 만든·분기에서 덧붙인·중첩·대입 없는·재바인딩된 배열, `"$@"`, 차트 뒤
    변수·치환, `kubectl`로 넘기는 `helm template`, `sudo`, 전역 플래그, heredoc; 리터럴·make 변수·`@`·values 변수·
    post-renderer를 쓰는 Makefile 레시피; Python 명령 리스트, 접힌 리스트, 셸 문자열, 래퍼 호출, 불투명 이어 붙이기)와
    통과해야 하는 42개 형태(실제 cilium·Flink 줄, pull policy와 pull secret, 기록된 고정 재정의, 다른 키, 저장소와
    `${BELUGA_ROOT}` values 파일, values 파일의 배포 고정, 리터럴 배열, 파일로의 렌더, `make validate` 렌더, 인자를
    덧붙이는 Python 렌더, 오류 메시지); `scan_bootstrap_images`를 통한 Makefile·`demo/` 탐색; `ExceptionTests`(테스트 6개): 나열된 두 줄은 통과하고,
    다른 변수, 바뀐 줄의 나열된 변수, 다른 파일의 나열된 줄, 나열된 변수를 직접 쓰는 `helm -f`, `kubectl`로 파이프하거나
    리다이렉션을 더하거나 upgrade로 바꾼 `tests/19` 줄은 실패한다. 추가 항목과 바뀐 `tests/19` 줄은 낡은 항목으로
    실패하고, 고정 안 된·태그만 있는 이미지를 담은 후보와 없는 후보는 실패하며, 잘못된 항목은 실패한다. D-UPS-24 게이트
    (`298925b`)에서는 실패해야 하는 123개 중 119개가 통과하고(태그만 있는 이미지를 담은 `--set-json`, 파싱할 수 없는
    줄, 변수 차트 단어, 따옴표 없는 `out=$(helm ...)`은 이미 실패) 통과해야 하는 42개는 모두 통과한다. 잘못된 항목은 6개다(후보 없는 렌더 전용 아닌
    항목 포함).
  - *리뷰 수정(`4cda3e6` 독립 리뷰):* (M1) 백틱, `sh -c`/`bash -c` 스크립트, `eval` 안의 helm이 보이지 않았다. 이제
    파싱한다(규칙 6). (M2) `--set-json 'controller={"im\u0061ge":"evil:1"}'`은 텍스트를 디코드하지 않고 맞춰서
    통과했다. 이제 값을 디코드한다(규칙 2). (Low) 릴리스 앞이나 릴리스와 차트 사이의 변수, Python helm 리스트·래퍼
    호출 끝의 맨 변수(규칙 5), 후보 없는 렌더 전용 아닌 예외는 이제 실패한다. 하위 테스트 20개(셸 17, Python 3)가 이를
    덮으며 그중 17개가 `4cda3e6`을 통과한다(`--set-json` 3개는 텍스트 맞춤으로 이미 실패).
  - *리뷰 수정(`c69bc9f` 독립 재리뷰):* (N1) helm strvals 키 파서는 `\x`를 `x`로 읽는데 게이트는 `\.`만 풀었다. 그래서
    `--set 'controller.ima\ge=evil:1'`, `ima\ge`, `re\pository`, `--set-string 'ta\g=evil'`,
    `--set-json 'controller.ima\ge="evil:1"'`이 이미지를 설정하면서 통과했다. 이제 키를 strvals와 같이 나누고 푼다.
    (N2) `bash -euo pipefail -c`, `bash -o pipefail -c`, `bash --norc -c`, `bash -c -- '...'`, `$( ... )` 안(큰따옴표
    안과 줄 맨 앞 포함), `<<<` here-string의 셸 문자열이 여전히 보이지 않았다. 이제 파싱하고(규칙 6), 남은 형태는 하나씩
    쫓지 않고 백스톱(규칙 7)이 실패시킨다: `echo '<helm ...>' | bash`, `vagrant ssh master -c '<helm ...>'`,
    `ssh node "<helm ...>"`, 문자열을 `sh`로 파이프하는 Makefile 레시피. fail-closed의 결과로 `helm upgrade ... --set ...`
    명령 전체를 적은 로그 메시지는 이제 실패한다(저장소에는 없다. `make validate` echo나 Flink `...-helm.tgz` 파일
    이름처럼 helm이나 플래그만 언급하는 메시지는 통과). 실패해야 하는 하위 테스트 20개(셸 19, Makefile 1)와 백스톱이
    걸리면 안 되는 통과 형태 3개가 이를 덮으며, 20개 중 19개가 `c69bc9f`를 통과한다(따옴표 없는 `out=$(helm ...)`은
    부트스트랩 텍스트 규칙으로 이미 실패).
  - *후속 수정(#103, `0ef31a3` 이후):* 백스톱의 플래그 단어가 붙여 쓴 값(`-f/tmp/evil.yaml`), `-f-`, `f`가 든 짧은
    플래그 묶음(`-if FILE`, `-fi`), `--reset-then-reuse-values`, `--post-renderer-args`를 놓쳐
    `echo 'helm upgrade x repo/c -f/tmp/evil.yaml' | bash`가 통과했다. 이제 규칙 7이 이들을 잡고, 규칙 8이 변수에 든
    helm을 실패시킨다. fail-closed의 결과로 파싱되지 않은 helm 명령이 있는 줄에서는 `f`가 든 단일 대시 단어(`rm -rf`)도
    백스톱에 걸리고, `$HELM upgrade ... -f ...`를 그대로 적은 메시지도 실패한다(저장소에는 둘 다 없다). 실패해야 하는
    하위 테스트 12개(셸 10, Makefile 2)와 통과 형태 4개(파이프한 문자열의 `--force -n`과 `-ia`, 재정의 없는 `$HELM`,
    `$HELM lint -f`)가 이를 덮고, 게이트 self-test에 실패 검사 6개와 통과 검사 1개를 더했다. 실패해야 하는 12개는 모두
    `0ef31a3` 게이트를 통과하고 통과 형태 4개도 모두 통과한다. 이제 스위트는 실패해야 하는 셸 112·Makefile 8·Python 15개,
    통과해야 하는 셸 34·Makefile 4·Python 8개 형태를 담는다.
  - *후속 수정(#103, `3d951bb` 이후):* 규칙 8은 `$(NAME)`만 맞췄고 백스톱의 helm 텍스트는 `helm` 바로 뒤에 공백이
    있어야 해서, 명령 치환으로 부른 helm(`$(which helm) upgrade x c --set image.tag=v2`, `` `which helm` upgrade ... ``,
    `"$(command -v helm)" upgrade x c -f /tmp/v.yaml`, `$(type -P helm) install ...`)과 변수 helm 뒤의 변수
    단어(`$HELM upgrade x c ${SETS}`), 하위 명령 앞의 전역 플래그(`$HELM -n ns upgrade ... --set image.tag=v2`)가
    통과했다. 이제 규칙 8은 무엇을 실행하든 모든 명령 치환(괄호 한 단계까지 중첩한 `$( ... )`나 백틱, 따옴표 유무
    무관, Makefile `$$`)을 명령 단어로 받고, 하위 명령 앞의 전역 플래그 단어와 값을 건너뛰며, 재정의 텍스트가 없는
    명령은 리터럴 helm 명령으로 읽는다. fail-closed의 결과로 helm이 아닌 치환(`$(pick-tool) install ... -f x`)도
    재정의 플래그 단어가 있는 줄에서는 실패한다(저장소에는 없다). 그런 명령이 있는 파일은 `helm`을 적지 않아도 리터럴
    배열을 모은다. 실패해야 하는 하위 테스트 14개(셸 12, Makefile 2)와 통과 형태 7개(재정의 없는 `$HELM -n ns`,
    `$(which helm) --debug`, Makefile `$(HELM) -n ns`, 파일로 내보내는 치환 `helm template`, 릴리스·차트 변수,
    `` `which helm` version ``, `$HELM` 뒤의 리터럴 배열)가 이를 덮고, 게이트 self-test에 실패 검사 4개와 통과 검사
    1개를 더했다. 실패해야 하는 14개는 모두 `3d951bb` 게이트를 통과하고 통과 형태 7개도 모두 통과한다. 이제 스위트는
    실패해야 하는 셸 124·Makefile 10·Python 15개, 통과해야 하는 셸 40·Makefile 5·Python 8개 형태를 담는다.
  - *후속 수정(#103, `80f24f7` 이후):* 규칙 5는 `$`로 시작하는 단어만 변수로 읽었고 shlex는 백틱 치환을 공백에서
    나누므로, 차트 뒤의 백틱 단어(``helm upgrade x c `printf -- '--%s image.tag=v2' set` ``; 규칙 8의 리터럴 재읽기를
    거친 `$(which helm)` 뒤, 따옴표 안, 단어 중간, 이어지는 줄, Makefile 레시피 포함)가 통과했고, 규칙 8의 명령 단어는
    위치 매개변수(`"$1" upgrade x c --set image.tag=v2`, `${1} upgrade ...`, `$1 install ...`, `"$@"`, `$*`)를 받지
    않았다. 이제 작은따옴표 밖의 이스케이프하지 않은 백틱 치환은 토큰화 전에 그 단어 안의 `` $`...` `` 자리표시자 하나로
    바뀌고, 그것을 담은 단어는 규칙 5의 변수 단어다(백틱 안의 helm은 여전히 규칙 6이 줄 텍스트에서 파싱한다). 규칙 8도
    `$1`-`$9`, `${N}`, `$@`, `$*`를 명령 단어로 받는다. 실패해야 하는 하위 테스트 19개(셸 18, Makefile 1)와 통과 형태
    4개(차트만 있는 백틱 릴리스, 재정의 없는 따옴표 `$1`, 값 안의 작은따옴표·이스케이프 백틱)가 이를 덮고, 게이트
    self-test에 실패 검사 4개와 통과 검사 1개를 더했다. 실패해야 하는 19개 중 12개(셸 11, Makefile 1)가 `80f24f7`
    게이트를 통과한다. 나머지 7개는 이미 닫혔지만 테스트가 없던 형태의 회귀 테스트다(`$(which helm) --kube-context=a
    upgrade ...`, 리터럴·치환 helm의 줄 이어 쓰기, `helm`·`$HELM`·`$(which helm)` 앞의 `sudo`/`env`). 통과 형태 4개는
    모두 통과한다. 이제 스위트는 실패해야 하는 셸 142·Makefile 11·Python 15개, 통과해야 하는 셸 44·Makefile 5·Python 8개
    형태를 담는다.
  - *증명하지 않는 것:* 차트가 자기 기본값으로 렌더하는 이미지(인벤토리만, D-UPS-17/D9); 릴리스·차트 자리의 스칼라
    변수나 값 자리에 놓인 플래그 단어를 담은 변수; 이미지가 아닌 키의 리터럴 아닌 값(helm은 셸 확장 뒤 `--set` 값을
    쉼표에서 나누므로 변수가 키를 담으면 `--set "baseDomain=${BASE_DOMAIN}"`이 키를 더할 수 있다. 저장소의 두 값은
    클러스터 구성에서 온다); 전역 플래그 뒤의 하위 명령이 리터럴 단어가 아닌(`$HELM "$SUB" ...`) 변수나 명령 치환의
    helm, 괄호가 한 단계 넘게 중첩된 치환(`$(a $(b $(c))) upgrade ...`)이나 백틱 안의 백틱; 규칙 8의 리터럴 재읽기는 줄의
    변수 명령 단어마다 줄 전체를 다시 파싱하므로 병적인 한 줄에서 그 개수의 제곱에 비례한다(400개에 약 1초; 저장소의
    줄에는 많아야 하나라 우회가 아니라 속도 한계); fail-closed 부작용으로 줄에 `-f`가 있고 변수 명령 단어 뒤에 플래그
    단어와 `install`이 오면(`$PY -m pip install -f URL pkg`) 변수에 든 helm으로 실패한다(저장소에는 없다); 명령
    리스트·래퍼 호출·문자열 밖의 Python
    helm; Python `helm template` 머리에 덧붙인 인자(D-UPS-21 렌더 면제)와, kubectl과 같이 나중에 늘린 Python helm
    리스트(`+ get()`, `.append(t)`); 렉서가 `helm`으로 보지 않는 이름(`he''lm`, 별칭, `helm3`);
    변수에 든 명령 문자열(`sh -c "$CMD"`, `vagrant ssh -c "$CMD"`)이나 Python 문자열 연결로 만든 명령
    (`os.system('helm upgrade ' + get())`)은 파서도 백스톱도 읽을 수 없다; 텍스트에 재정의 플래그 단어가 없는 원격·
    `su -c` 명령 문자열(백스톱은 플래그 단어가 필요); pull policy 제외는 pull-policy·pull-secrets 세그먼트 아래의 모든
    키를 빼므로 `--set image.pullPolicy.x=...`는 검사하지 않는다(helm은 거기에 이미지가 아니라 맵을 설정); 스크립트 안에서 예외 변수를 다시 대입하거나 예외 배열을 다른 helm 호출이 다시 쓰는
    경우(나열된 정확한 줄의 검토로 지킴); `${<NAME>ROOT}/` 경로 휴리스틱(ROOT로 끝나는 변수를 저장소 루트로 봄);
    values 파일은 차트 템플릿이 읽는 것이 아니라 YAML 키 경로로 맞춘다.

- **D-UPS-26, 의존성 격리 목록과 침해된 의존성 런북(#103, 2026-12-14):** 3.6절의 격리 부분과 후속 작업 6·7을
  구현한다. 버전·태그·digest 변경은 없다.
  - *닫은 공백:* yank되거나 침해된 것으로 알려진 버전이 고정되거나, 되돌린 뒤 다시 고정되는 것을 막는 장치가 없었다;
    롤백은 "`git revert`와 Argo CD 동기화"뿐이었고(`RELEASING.md` 롤백 절) yank된 버전의 음성 테스트도 없었다(#103 인수
    기준 6·8).
  - *규칙(`scripts/ci/check-quarantine.py`, `make validate`에 포함):* `policies/quarantine.yaml`은 검토된 목록(도입 시
    비어 있음)이며 항목은 `ecosystem`(`upstream-artifact`, `oci-image`, `pypi`, `npm`, `github-action`), 정확한 `name`,
    `version` 또는 `digest`(`sha256:<64 hex>`), `reason`, `source`, `date`(YYYY-MM-DD), `issue`를 갖는다. 알 수 없는 키나
    생태계, 없거나 빈 reason/source/date/issue, 잘못된 digest/date/issue 형식, 이름이나 버전의 범위·와일드카드·접두사,
    YAML이 숫자로 읽는 따옴표 없는 버전, 생태계가 받지 않는 필드(업스트림 아티팩트의 version, npm·액션의 digest),
    40-hex가 아닌 액션 ref, 중복 항목과 중복 YAML 키는 검증에 실패한다. 그다음 고정된 입력의 정확한 일치마다 실패한다:
    `configs/upstream-artifacts.sha256` 줄의 업스트림 아티팩트 URL·SHA-256, 또는 스캔하는 파일의 그 URL/해시(Dockerfile
    검증 다운로드); 스캔하는 파일 어디서든 이미지 digest(`VERSIONS.md` 기록, Dockerfile `FROM`, 차트 값과 템플릿,
    부트스트랩·테스트 이미지)나 `<name>:<tag>` 이미지 참조(`docker.io/`·`library/` 표기는 같은 Docker Hub 이름);
    requirements·constraints·pylock 파일의 PyPI `name==version`(PEP 503 이름, extras와 marker 무시), 스캔하는 파일 안의
    인라인 고정(`pip install x==1.0`), PEP 751 `pylock*.toml`, 또는 `--hash` 줄의 배포 파일 해시;
    `package-lock.json`/`npm-shrinkwrap.json`의 그 버전을 가진 npm `packages` 항목(경로 이름 또는 별칭 대상; lockfile v1은
    fail closed); `.github/workflows`나 `action.yml`의 `uses: <name>@<sha>`. 스캔 대상은 Git이 추적하거나 무시하지 않는 모든
    파일이며 산문 Markdown(`VERSIONS.md` 외의 `*.md`), `docs/`, 목록 자체는 뺀다. 오류는 항목, 이유와 출처, 각
    `file:line`을 밝힌다. 내장 자체 시험은 생태계마다 실제 고정값 하나(잠금 URL과 해시, `VERSIONS.md` 이미지 태그와
    digest, PyPI 고정, npm 패키지, 액션 SHA)를 항목으로 만들어 실패해야 하고 한 글자 다른 변형은 통과해야 함을 확인한다;
    잠금·PyPI·npm·워크플로 원천에서 고정값이 하나도 안 나오면(파일이 옮겨지면 아무것도 맞추지 못하므로) 게이트가 실패한다.
  - *런북:* `RELEASING-ko.md` "침해된 의존성"(이중 언어): 항목 추가, 게이트가 모든 고정 위치를 나열, 각 고정값을 D-UPS
    규칙대로 교체(`VERSIONS.md`와 digest, 다시 계산한 잠금 해시, 재생성한 Python 잠금, `npm install`, 액션 SHA)하거나
    되돌림, CI 초록, head SHA 독립 리뷰, 머지, Argo CD 동기화, 그 뒤 파드 `imageID`에 격리된 digest가 없는지 확인하고
    저장소 이미지를 다시 빌드하며 아티팩트가 읽을 수 있던 자격 증명을 교체한다. 항목은 남겨 두고, 출처가 권고를 철회할
    때만 제거한다.
  - *설계와 대안:* 정확한 일치만 쓴다(#666부터는 정규화 뒤의 정확한 일치, 아래 일치 후속 참고). 정규화로 고정값을 조용히 놓치거나 범위로 무관한 버전을 막는 일이 없다; 범위나
    "X 이전 모든 버전"은 생태계별 버전 의미론이 필요해 스캐너 몫으로 남긴다. `VERSIONS.md` 열이 아니라 별도 파일인 것은
    격리된 버전은 정의상 더 이상 `VERSIONS.md`에 없고, 목록이 `VERSIONS.md`가 나열하지 않는 잠금(Python, npm, 액션)도
    다뤄야 하기 때문이다. 정책 컴파일러는 이름이 정해진 파일(`catalog`, `groups`, `resources`, `roles`, `logins`)만 읽고
    `license-policy.yaml`과 `data-standards.yaml`이 이미 있으므로 `policies/`를 골랐다. `check-pin-enforcement.py` 재사용은
    기각했다: 그것은 고정값을 기록에 묶는 다른 질문이며, 가져오면 이 작은 게이트가 그 모듈 상태에 묶인다; 같은 Git
    목록에 대한 단순한 정확 검색으로 충분하다. OSV/권고 피드 조회는 CI에서 기각했고(네트워크, 재현 불가 결과) 스캐너
    (Trivy, dependency review) 몫으로 둔다.
  - *테스트:* `tests/test_quarantine.py`(29개, `make validate`에 포함): 생태계마다 실패하는 일치 픽스처(잠금 URL과 해시,
    Docker Hub 표기를 포함한 이미지 digest와 태그, extras와 marker가 있는 requirements·constraints·`pylock.toml`·인라인
    `pip install`의 PyPI, `--hash` digest, 경로·스코프·별칭의 npm, 하위 경로가 있는 액션)와 통과하는 근접 불일치(다른
    버전, 버전·태그 접두사, 저장소 접미사, 다른 레지스트리, URL 접두사, `docs/`와 `README.md`의 산문); 스키마 실패; npm
    lockfile v1; 실제 저장소 통과; 그리고 생태계마다 실제 고정값을 격리해 게이트 실패를 보이는 기준 8 음성 테스트.
  - *증명하지 않는 것:* 게이트는 침해를 스스로 찾지 않는다: 권고 뒤 사람이 추가한 항목만 강제하므로 그 추가가 얼마나
    빠른지에 달려 있다. 전이 의존성은 스캔하는 잠금 파일이 나열하는 만큼만 다룬다: 이미지 내용, 베이스 이미지와 업스트림
    매니페스트 안의 패키지, apt 패키지, 잠긴 업스트림 아티팩트 안의 태그만 있는 이미지 29개(D9), 다른 도구의 npm 의존성은
    게이트가 읽는 어디에도 나열되지 않는다. YAML 키로 나뉜 태그(`repository:`와 `tag:`)는 digest로만 맞으므로 이미지 항목은
    digest를 갖는 편이 좋다. 롤백 재현성은 여전히 고정되지 않은 입력(러너 이미지, Node 마이너)과 어떤 저장소 파일도
    열거하지 않는 이미지에 묶인다; 격리와 되돌리기는 검토되고 시험 가능한 경로를 주지만 비트 단위로 같은 재빌드는 아니다.
  - *일치 후속(#666, 2026-12-14):* "정확한 일치"는 이제 여기 나열한 표기를 정규화한 뒤의 정확한 일치다; 그 밖의 표기는
    여전히 이름·버전 항목을 피할 수 있으므로 런북은 digest를 권한다. 액션: 항목 `owner/repo[/path]`는 그 아래 모든
    경로(복합 하위 액션 `owner/repo/sub@sha`, 재사용 워크플로 `owner/repo/.github/workflows/x.yml@sha`)와도 일치하고,
    GitHub처럼 owner/repo를 대소문자 구분 없이 비교하며, `.`·빈·`..` 경로 구간을 정규화한다; `uses:`는 블록 스타일,
    플로 매핑(`- { uses: ... }`), 따옴표 키(`"uses":`)에서 읽는다; 같은 SHA의 다른 항목에 이미 포함되는 항목은 경고를
    낸다. PyPI: 요구 사항 지정자 목록의 모든 `==`/`===` 절을 센다(`x>=1.0,==1.2.3`, `x (==1.2.3)`, 인라인
    `x[a, b]==1.2.3`, `\`로 이어진 요구 사항 줄은 pip의 `join_lines`와
    똑같이 합침: 주석 줄이 논리 줄을 끝내고 이어진 줄은 구분자 없이 붙으므로 `x=\` + `=1.2.3`은 `x==1.2.3`; 셸 스크립트와
    Dockerfile의 인라인 고정은 셸처럼 백슬래시-줄바꿈을 지운 뒤 읽음). 버전은 PEP 440 정규형으로 비교한다(`pep440_key`,
    `packaging`이 `requirements-ci.txt`에 없어 만든 `packaging.version.Version` 동등성의 최소 구현): `1.0` == `1.0.0.0`
    == `v1.0`, `1.0RC1` == `1.0rc1`, `1.0-1`/`1.0-post1` == `1.0.post1`, `1.0.dev` == `1.0.dev0`. 로컬 라벨은 PEP 440을
    따른다: 고정 `==1.0`은 후보 `1.0+cpu`를 허용하므로 항목 `1.0+cpu`가 그것과 일치한다; 항목 `1.0`도 `==1.0+cpu` 고정과
    일치하는데, 이는 의도한 보수적 과잉 일치다; 두 로컬 라벨이 모두 있으면 같아야 한다. `==1.0.*` 접두사 고정은 그것이
    허용하는 모든 항목 버전과 일치하고, PEP 440이 아닌 레거시 문자열은 정확 비교(대소문자 무시)로 남는다. 업스트림 URL은
    RFC 3986 정규형으로 비교한다(`canon_url`): 스킴·호스트 대소문자, http/https, 기본 포트, userinfo, fragment, 끝
    슬래시, 비예약 문자의 퍼센트 인코딩과 이스케이프 hex 대소문자; 쿼리 없는 항목은 어떤 쿼리가 붙은 URL과도
    일치하고(과잉 일치), 쿼리가 있는 항목은 그 쿼리만. 이미지: `name:tag` 항목은 `docker://` 뒤(워크플로
    `uses: docker://img:tag`)와 원 레지스트리를 경로 구간으로 적은 미러 접두사 뒤(`mirror.example/docker.io/library/nginx:1.2`,
    `registry.local:5000/cache/quay.io/org/tool:v2`)에서도 일치한다; 저장소 접미사만으로는 일치하지 않는다. 그러면
    `quay.io/someone/nginx`가 Docker Hub `nginx`와 일치하기 때문이다. 스캔: 16 MiB 이하 파일은 NUL 바이트가 있어도
    텍스트로 스캔한다(NUL 하나로 고정값을 숨길 수 없다); 그보다 크고 NUL 바이트가 있는 파일은 바이너리로 건너뛰며, 큰
    텍스트 파일이나 인식된 매니페스트(의존성 잠금, 워크플로나 `action.yml`, Dockerfile, `VERSIONS.md`)는 fail closed다.
    중복 판정도 같은 정규형을 쓴다. 자체 시험은 실제 고정값의 다른 표기(대문자 액션 이름, `v` 접두사와 `.0`을 더한
    대문자 PyPI 버전, 대문자 호스트와 끝 슬래시를 붙인 잠금 URL, Docker Hub 이미지의 `docker.io/library/` 형태)도
    게이트를 실패시켜야 함을 확인한다. *여전히 다루지 않음*(digest로 격리): `docs/` 아래 파일과 산문 Markdown; 큰
    바이너리; URL dot segment, IDNA 호스트 형태, 예약 문자 이스케이프(`%2F`), 다른 호스트로의
    리다이렉트(`objects.githubusercontent.com`); YAML 접힘·리터럴 `uses: >-` 값; 원 레지스트리가 없는 이미지 프록시
    경로(`harbor.local/hub-proxy/library/nginx:1.2`)와 YAML 키로 나뉜 태그; PyPI `name @ url` 직접 참조(digest만)와
    범위 절(`>=`, `~=`, `!=`); 실행 시 만들어지는 참조. 테스트: `tests/test_quarantine.py`(49개), 항목마다 양성·음성
    픽스처.

- **D-UPS-27, 릴리스 출처 증명 폐쇄(#103 인수 기준 5, 2026-12-14):** 증명된 릴리스를 정확한 의존성 집합에 잇고
  체크섬 매니페스트도 증명한다. 버전·태그·digest 변경은 없다.
  - *닫은 공백:* `release.yml`은 `subject-checksums: dist/evidence/SHA256SUMS`로 증명해, 나열된 파일은 모두 증명
    대상이었지만 `SHA256SUMS` 자체는 아니었다. SBOM은 잠금에서 읽은 패키지를 나열했지만 잠금 파일 자체를 해시로
    가리키지 않았고, `VERSIONS.md` 이미지 고정은 SBOM 구성요소가 아니어서 출처 사슬이 "이 의존성 집합"이 아니라
    "이 SBOM"에서 끝났다.
  - *SBOM(`scripts/release/generate_sbom.py`):* 모든 의존성 잠금 파일이 SHA-256을 가진 `file` 구성요소
    `lock-file:<경로>`다(`beluga:source: dependency-lock`, `beluga:lock-kind`). 이 집합은 새 목록이 아니다:
    D-UPS-26 격리 게이트가 스캔하는 파일(`check-quarantine.py`의 `dependency_lock_files`, 이제 공유:
    `configs/upstream-artifacts.sha256`, requirements·constraints·`.in`·pylock 파일, `pylock*.toml`,
    `package-lock.json`/`npm-shrinkwrap.json`; 산문과 `docs/` 제외)에 `check-pin-enforcement.py`의 이미지 잠금 두
    개(`scripts/ci/bootstrap-upstream-images.yaml`, `VERSIONS.md`)를 더한 것이다. 이 커밋에서 21개. 업스트림·PyPI·npm
    분류가 비거나 이미지 잠금이 없으면 생성이 닫힌 채 실패한다. `VERSIONS.md`의 모든 이미지 고정은 `container`
    구성요소 `image-pin:<repo:tag@sha256:...>`(`beluga:source: VERSIONS.md#image-pins`)이며 digest를 SHA-256 해시로,
    그 고정을 담은 기록(`deployed`, `<Dockerfile> FROM`, `<경로> IMAGE`)을 함께 가진다. 고정 게이트 자체의 문법
    (`VERSIONS_PIN`, `load_base_pins`, `load_image_records`)으로 읽으며 이 커밋에서 digest 고정 34개다. 어떤 기록도
    digest로 고정하지 않은 이미지 열의 `repo:tag`(이 커밋에서 4개: Strimzi·CNPG·Flink 오퍼레이터와 `ldapium-ui`)는
    `beluga:image-pinning: tag-only`로 해시 없이 나열한다. digest를 지어내지 않는다. digest로 고정된 렌더 차트
    이미지도 이제 digest를 SHA-256 해시로 가진다. `validate_bom`은 잠금 바인딩과 이미지 고정이 하나 이상 있고, 잠금
    바인딩마다 올바른 SHA-256이 정확히 하나이며, 모든 컨테이너의 해시가 digest와 같을 것(태그만 있는 참조는 해시 없음)을
    요구한다.
  - *검증(`scripts/release/evidence_bundle.py verify`):* 릴리스 커밋의 체크아웃(`--repo-root`; 체크아웃이 아닌 트리에만
    `--dependency-root`)에서 두 목록을 다시 계산하고, 빠지거나 더해지거나 다른 바인딩이 있으면 `bom-ref`를 지명하며
    실패한다. 변조된 잠금 파일, 추가·삭제된 잠금 파일, 빠지거나 바뀐 SBOM 바인딩, 지워진 digest, 태그만 있는 이미지에
    지어낸 digest, 바뀐 `VERSIONS.md` digest가 모두 실패한다.
  - *증명(`.github/workflows/release.yml`):* `subject-path: dist/evidence/*`로 `SHA256SUMS`와 다른 모든 번들 파일이
    한 증명의 대상이다. 그 앞의 오프라인 검증이 디렉터리에 정확히 `SHA256SUMS`와 그것이 나열한 파일만 있음을 이미
    요구하고, 게시 단계가 같은 glob을 올리므로 증명 집합이 곧 게시 집합이다. `Verify provenance attestation`은 그
    glob 전체에 `gh attestation verify`를 돈다(이전에는 `SHA256SUMS`를 빠뜨린 패턴 목록). `evidence_bundle.py`의
    `check_release_workflow`(`check-workflow` 하위 명령)가 이 형태를 지킨다: 증명 단계 하나, `subject-path:
    dist/evidence/*`만, 오프라인 검증 뒤, 이어서 같은 glob의 검증 루프와 게시. 액션은 같은 고정 SHA이며 새 액션은 없다.
  - *설계와 대안:* `SHA256SUMS`만을 위한 두 번째 증명 단계는 기각했다: 게시 glob에 대한 증명 하나가 "증명 = 게시"를
    구조로 유지한다. 잠금 파일은 메타데이터 속성이 아니라 file 구성요소로 묶어 표준 CycloneDX 리더가 해시를 본다.
    이미지 고정은 렌더가 아니라 `VERSIONS.md`에서 읽는다: 고정 게이트가 이미 렌더된 각 digest가 `VERSIONS.md` 기록과
    같음을 증명한다(D-UPS-15/16/17).
  - *테스트:* `tests/test_release_evidence.py`의 `ProvenanceClosureTests`(13건, `make validate`에서 실행): 실제 잠금
    집합이 격리 게이트 목록과 이미지 잠금 두 개에 파일 SHA-256을 더한 것과 같음; 실제 이미지 고정은 digest를, 태그만
    있는 이미지는 해시를 갖지 않음; 잠금 사본 트리에 대해 번들이 검증되고 하나를 변조·추가·삭제하면 실패; SBOM
    바인딩 변경·삭제, digest 제거, 지어낸 digest, 바뀐 `VERSIONS.md` digest는 실패; digest 고정이 없거나 잠금 분류가
    빠지면 생성 실패; 실제 `release.yml`은 워크플로 검사를 통과하고 여섯 변형(체크섬 파일만, 두 입력, 더 좁은 glob,
    `SHA256SUMS` 없는 명시 목록, 좁힌 검증 루프, 증명 없음)과 오프라인 검증 앞으로 옮긴 증명 단계는 실패. 후속(#659
    리뷰): 검사가 이제 그 집합만 게시되고 아무것도 검사를 건너뛰지 못함도 증명한다. YAML과 run 스크립트를 셸 단어로
    읽고(shlex; 치환은 다시 읽음) 다음에서 실패한다: `gh release create`의 추가 위치 인자나 모르는 플래그(`--repo`),
    두 번째 create, 워크플로 어디서든 `gh release upload|edit|delete`, 쓰기·릴리스 `gh api` 호출, 릴리스·github-script
    액션, 오프라인 검증·증명·검증·게시 단계의 `if`/`continue-on-error`/기타 키, 증명 `with`의 추가 키
    (`push-to-registry`), `set -euo pipefail`과 정확한 루프가 아닌 검증 스크립트(`|| true`, `|| :`, `set +e`),
    오프라인 검증과 게시 사이에 증명·검증 외의 단계나 게시 뒤의 단계, 게시와 `same-run` 외에 `dist`를 가리키는 게시
    스크립트 명령이나 `cd`, `defaults`, `env`의 셸 시작 훅, 릴리스 잡의 `GITHUB_ENV`/`GITHUB_PATH` 쓰기, 추가 잡(음성
    사례 38건). 두 번째 후속(#660 리뷰): 릴리스 잡의 잡 수준 `container:`, `bash`가 아닌 단계 `shell:`, 로컬 액션
    (`uses: ./...`)도 실패한다. 검사가 이들을 읽지 않기 때문이다(음성 사례 4건 추가; 명시적 `shell: bash`는 통과).
    세 번째 후속(#662 리뷰): GitHub은 키를 대소문자 구분 없이 읽지만 검사는 정확히 비교하므로 모든 잡의 잡·단계 키는
    소문자여야 한다(`Container:`, `Uses:`, `If:`). 릴리스 잡은 잡 수준 `services:`와 Docker 액션(`uses: docker://...`)도
    실패하며, `uses:` 값은 모든 비교 전에 앞뒤 공백을 잘라 `"  ./x"`도 로컬 액션으로 본다(음성 사례 10건 추가; 공백이
    붙은 증명 `uses:`는 여전히 통과).
    남은 한계: 의도적으로 난독화한 명령은 해석하지 않는다(`G=gh; $G release "up"load`처럼 변수에 담은 명령과 따옴표 조각을
    함께 쓴 것, `eval`, base64, 스크립트 파일). gate 잡의 로컬 액션과 bash가 아닌 단계는 검사하지 않는다. 실행 시점의
    `same-run` 비교는 릴리스가 이미 있을 때만 실행되며, 자산이 이 실행의 번들과 다르면 잡을 실패시키지만 그 자산을
    지우지는 않는다(2026-12-28 정정, 아래 "수용한 정적 게이트 한계" 참고. 이전에는 추가 자산이 게시 단계에서 여전히
    막힌다고 적혀 있었다). 엄격함은 의도된 것이다: 릴리스 잡 `env`의 새 키, 게시 단계 뒤의 단계, 보호되는 네
    단계의 `timeout-minutes`는 검사를 실패시키며, 그런 정당한 변경은 같은 PR에서 검사기도 고친다.
  - *첫 실제 실행:* `v0.3.0`, 2026-12-28(3.5절).
  - *증명하지 않는 것:* SBOM은 잠금 파일을
    묶을 뿐 잠금이 나열하지 않는 것(이미지 내용, apt 패키지, 잠긴 업스트림 아티팩트 안의 배포되는 태그만 있는 이미지
    29개 — 그 인벤토리 파일은 잠금으로만 묶임)은 다루지 않는다. 태그만 있는 `VERSIONS.md` 이미지 4개는 그대로다(고정은
    소유자 결정). 검증에는 릴리스 커밋의 Git 체크아웃이 필요하다: Git이 없으면 잠금 목록이 디렉터리 순회로 바뀌어
    추적되지 않는 파일도 찾고 실패한다.
- **SBOM: 잠긴 업스트림 아티팩트가 선언한 이미지(#666, #103 참조):**
  - *SBOM:* `generate_sbom.py`는 `scripts/ci/bootstrap-upstream-images.yaml`의 모든 이미지 참조를 `container` 구성요소
    `upstream-image:<ref>`로 추가한다. `overridden_by`가 있는 항목의 참조는 제외한다(다른 항목도 선언한 참조는 남는다).
    이미 컨테이너 구성요소인 참조(렌더된 차트, 없으면 `VERSIONS.md` 고정, 문자열이 정확히 같아야 함)는 다시 나열하지
    않고 주석만 붙인다. 두 형태 모두 아티팩트 URL마다 `beluga:upstream-declared-by` 하나와
    `beluga:upstream-declaration`을 가진다: 잠긴 업스트림 아티팩트가 선언했다는 뜻이며 배포된다는 증거가 **아니다**
    (ACME 솔버나 오퍼레이터 맵의 다른 Kafka 버전처럼 실행되지 않는 참조가 있다). 태그만 있는 참조는
    `beluga:image-pinning: tag-only`로 표시하고 해시가 없다(주석이 붙은 구성요소는 자기 필드를 유지하며, 태그만
    있다는 것은 해시가 없는 것으로 보인다). 인벤토리는 업스트림 잠금에 대한 D-UPS-17 규칙을 통과해야 하며, 없거나
    비었거나 형식이 잘못되면 생성이 실패한다.
  - *검증:* `evidence_bundle.py verify`는 생성기와 같은 코드로 릴리스 체크아웃에서 구성요소 목록을 다시 만들고 일대일,
    필드 단위의 일치를 요구한다. 어떤 `beluga:source`를 주장하든(없든) 구성요소나 주석이 빠지거나 더해지거나 바뀌면
    실패한다(차트 외의 다른 구성요소도 포함). 예외 하나: 차트가 어떤 이미지를 렌더하는지는 다시 계산하지 않으므로,
    해당 참조에 대해 생성기가 만드는 것과 정확히 같은 `image:<ref>` 구성요소를 더하거나 빼면 통과한다(이전과 동일).
    구성요소 목록만 대상이며 CycloneDX의 다른 섹션은 아니다. 인벤토리의 중복 키는 실패한다.
  - *증명하지 않는 것:* 인벤토리는 각 아티팩트의 SHA-256에 묶인, 사람이 검토한 기록이며 CI가 아티팩트 바이트에서 다시
    추출하지 않는다. 태그만 있는 참조는 이미지 내용을 고정하지 않는다. 어떤 이미지의 패키지 수준 내용도 나열하지 않고
    취약점을 검사하지도 않으므로 인수 기준 4는 부분(Partial)으로 남는다. 인벤토리에 없는, 오퍼레이터나 k3s가 내려받는
    이미지와 Vagrant 박스 내부는 나열하지 않는다. 첫 실사용은 2026-12-28 `v0.3.0` 릴리스 실행이다(3.5절).

- **D-UPS-28, 명시적 CI 러너 라벨과 Node 메이저(#103 인수 기준 1, 2026-12-14):** 떠다니던 CI 러너 라벨을 명시적으로
  만들고 Node를 명시적 메이저로 유지한다. 컴포넌트·차트·이미지 변경은 없다.
  - *닫은 공백:* 잡 27개(`runs-on: ubuntu-latest` 21개, 매트릭스 `runner: ubuntu-latest` amd64 레그 6개)가 GitHub이
    `ubuntu-latest`에 대응시키는 OS 릴리스를 그대로 따랐다. setup-node 단계가 `lts/*`, `latest`, 범위를 쓰는 것을 막는
    것도 없었다.
  - *러너 라벨:* 해당 잡은 모두 `ubuntu-26.04`를 쓴다. 최근 `main` 실행에서 `ubuntu-latest`가 실제로 이것으로
    해석됐다(`gh run view --log` "Runner Image": `Image: ubuntu-26.04`, `Version: 20261129.15.1`, Operating System
    Ubuntu 26.04.1 LTS; `ci.yml` 실행 49218271331, `manager-ci.yml` 실행 49206239636). 따라서 OS 릴리스는 바뀌지 않는다.
    ARM 레그는 `ubuntu-24.04-arm`, `operations-agent-security.yml`은 `ubuntu-24.04`를 유지한다.
  - *Node(정확한 버전이 아니라 메이저 22로 유지):* `actions/setup-node` 단계 4개(`ci.yml` validate, `manager-ci.yml`
    audit·test, `release.yml` gate)는 `node-version: '22'`를 유지한다. 그 실행들은 toolcache에서 22.23.5를 찾았지만
    호스티드 toolcache는 가장 새로운 22.* 패치 하나만 둔다(22.24.0이 2026-12-09 `actions/node-versions`에 올라옴).
    그래서 정확한 고정은 다음 이미지 교체 뒤 캐시에 없게 된다. 그러면 setup-node는 `github.com`(→
    `release-assets.githubusercontent.com`로 리다이렉트, 대체 경로 `nodejs.org`)에서 내려받으려 하는데, 둘 다 이 네 잡의
    block 모드 허용 목록에 없으므로 `release-assets.githubusercontent.com:443`을 이 잡들에 허용하지 않는 한 대략 매달
    깨진다. 이는 권한 확대라 하지 않았다: 5절의 소유자 결정 D10. 따라서 Node 패치는 여전히 메이저 22 안에서 떠다녔다.
    **D10 구현으로 대체됨(2026-12-14, 아래):** 네 단계는 이제 `22.23.5`로 정확히 고정한다.
  - *게이트(`check-harden-runner-policy.py`, G25, `make validate`):* 잡별 워크플로 순회가 이제 `latest`이거나 어디에든
    `-latest`를 포함하는 `runs-on` 라벨(`ubuntu-latest`, `macos-latest-xlarge`; 문자열, 목록, 매핑의 `labels:`)도
    실패시킨다. `${{ matrix.<경로> }}` 표현식은 잡의 리터럴 `strategy.matrix`(축 값과 `include` 항목)로 해석해 모든 값이
    통과해야 하며, 그 밖의 표현식, 표현식에서 온 매트릭스, 아무 값도 나오지 않는 경로는 실패한다. `runs-on`이 없는 잡도
    실패한다. 모든 `actions/setup-node` 단계(대소문자 무시로 일치)는 명시적 메이저 `N`이나 정확한 `N.N.N`
    `node-version`이 필요하다. `lts/*`, `latest`, `node`, `current`, `*`, `N.x`, `N.N`, 범위, 앞의 `v`, 표현식, 버전
    없음은 실패한다. `node-version-file`은 `N`이나 `N.N.N`을 담은 저장소 파일일 때만 통과하고(`package.json`은 실패) 두
    입력을 함께 쓰거나 `check-latest: true`면 실패한다. 규칙은 Harden-Runner 베이스라인과 무관하게 모든 잡에 적용된다. 이
    변경 전 `main` 트리에 돌리면 오류 27건(러너 라벨)을 보고한다. 후속(#661 리뷰): 라벨 규칙은 닫힌 쪽으로 실패한다.
    `latest`를 포함하는 라벨은 모두 실패하고(`latest-foo`도), GitHub 호스티드 계열(`ubuntu*`, `macos*`, `windows*`,
    대소문자 무시) 라벨은 버전 형식(`ubuntu-NN.NN[-arm]`, `macos-NN[-...]`, `windows-NN[NN][-...]`)이어야 하므로
    `ubuntu-slim`, `ubuntu`, `macos-large`는 실패한다. `self-hosted`를 담은 리터럴 `runs-on` 목록은 계열 규칙을
    건너뛰고(`[self-hosted, windows]`), 그 밖의 사용자 정의 라벨은 그대로 둔다. 세 번째 후속(#662 리뷰): 그런 목록에서
    매트릭스로 해석된 라벨(`[self-hosted, "${{ matrix.os }}"]`)도 계열 규칙을 건너뛴다(이전에는 계열 규칙을 받았다).
    `latest` 규칙은 여전히 적용된다(테스트 1건 추가, 총 44건).
  - *테스트:* `tests/test_harden_runner_policy.py`(새 사례 17건, 총 41건, `make validate`): 문자열·목록·매핑의 떠다니는
    라벨(`macos-latest-xlarge`, 대소문자 혼용 포함); 명시적 라벨; `ubuntu-latest`인 매트릭스 레그와 `include` 항목; 해석할
    수 없는 표현식(`inputs`, 매트릭스 없음, `fromJSON` 매트릭스, 없는 경로); `runs-on` 없음; 베이스라인에 있는 잡도 검사;
    메이저와 정확한 버전 통과; 떠다니는 Node 값 18가지; 버전 없음; `check-latest`; 대소문자가 다른 `uses:`; 두 입력 동시
    사용; `node-version-file` 내용과 저장소 밖 경로.
  - *증명하지 않는 것:* 라벨은 OS 릴리스를 고정할 뿐 이미지를 고정하지 않는다. GitHub은 `ubuntu-26.04`를 대략 매주 다시
    빌드하므로(도구, toolcache, Buildx) 실행이 비트 단위로 같지 않다. Node 패치는 아래 D10 구현 전까지 이미지와 함께 바뀌었다.
    증거는 정적·로컬이며, 고정 라벨이 해석된다는 첫 라이브 증거는 이 변경 자체의 CI 실행이다.

- **D10, block 모드 Node 잡 네 개의 정확한 Node 고정(#664, #103 인수 기준 1, 2026-12-14):** 소유자 결정 D10(5절)이
  2026-12-14에 승인되었다: "Node 잡에 release-assets 호스트를 허용하고 정확히 고정한다".
  - *고정:* `ci.yml` validate, `manager-ci.yml` audit·test, `release.yml` gate가 `node-version: '22.23.5'`를 쓴다(이전
    `'22'`). 선택 기준: `actions/node-versions`에서 14일 이상 지난(저장소의 쿨링 관례) 가장 새로운 22.* 릴리스.
    `22.24.0`은 2026-12-09에 게시되어(5일 경과) 제외했고, `22.23.5`는 2026-11-12에 게시되었다(릴리스
    `22.23.5-43134205651`, 32일 경과). 그 `versions-manifest.json` 항목은 `stable: true`이고 `linux` `x64`
    `node-22.23.5-linux-x64.tar.gz`를 나열한다(릴리스 자산 digest
    `sha256:e3c4eb906eda92d4082838d873ed628eb2ed937243570b618e0ad7d8681c4e55`). `manager/package.json` `engines`
    (`^22.22.2 || ^24.15.0 || >=26.0.0`)가 이를 받아들인다. Node 패치는 더 이상 러너 이미지를 따라 떠다니지 않으며, 상향은
    같은 규칙을 따르는 의도적 변경이다.
  - *이그레스(소유자가 승인한 확대):* `release-assets.githubusercontent.com:443`을 정확히 그 네 잡의 `allowed-endpoints`에
    추가했다(`ci.yml` dbt와 `release.yml` release에는 이미 허용되어 있었다). toolcache 미스 시 setup-node v7.1.0(고정 SHA의
    `official_builds.ts`)은 `api.github.com`(이미 허용)으로 manifest를 읽고
    `github.com/actions/node-versions/releases/download/22.23.5-43134205651/...`에서 내려받는데, 이 주소는
    `release-assets.githubusercontent.com`으로 `302` 응답한다(2026-12-14 `curl -sI`로 확인). `nodejs.org`는 추가하지
    **않는다**: setup-node는 버전이 manifest에 없거나 manifest 조회·다운로드가 예외를 던질 때만 `downloadDirectlyFromNode()`를
    부르며, 다운로드에 성공하는 manifest 항목에서는 일어나지 않는다. 그 폴백이 실행되면 차단되어 잡이 눈에 띄게 실패한다.
    `manager-ci.yml` test에서는 CycloneDX 스텝의 선택 의존성 `libxmljs2` `prebuild-install`도 이제 이 호스트에 닿을 수 있지만,
    그 스텝은 여전히 `npm_config_ignore_scripts=true`를 설정하고 `node-gyp` 폴백은 여전히 차단된 `nodejs.org`가 필요하다(3.5절).
  - *게이트(G25):* `check-harden-runner-policy.py`는 네 잡에 정확한 `N.N.N`을 요구하고(`EXACT_NODE_JOBS`; 그 잡에서 메이저는
    실패, 목록의 잡이 워크플로에서 사라지거나 setup-node 단계가 없으면 실패; 워크플로는 파일 stem으로 맞추므로 `.yaml`로
    이름을 바꿔도 검사되고, 워크플로 파일이 없거나 잡이 다른 파일로 옮겨지면 닫힌 쪽으로 실패, #672 리뷰 후속), setup-node가 정확한 버전을 고정(직접 또는
    `node-version-file` 경유)하면서 `release-assets.githubusercontent.com:443`이 없는 `egress-policy: block` 잡을 실패시킨다.
    그래서 앞으로의 정확한 고정이 toolcache 미스에서 조용히 깨지지 않는다. 다른 잡은 메이저를 써도 되고, `audit` 잡에는 이
    호스트가 필요 없다.
  - *테스트:* `tests/test_harden_runner_policy.py`(새 사례 9건, 총 53건, `make validate`): 호스트 없는 정확한 고정은 실패,
    호스트가 있으면 통과, 메이저는 호스트 불필요, 베이스라인의 audit 잡에서 정확한 고정은 통과, 호스트 없는 정확한
    `node-version-file`은 실패; 각 D10 잡은 메이저로 실패, 호스트와 정확한 버전으로 통과, 호스트 없이 정확한 버전이면 실패;
    setup-node 없는 D10 잡과 이름이 바뀐 D10 잡은 실패; 다른 잡은 메이저 유지 가능; 저장소의 네 잡은 정확한 버전이고 호스트를
    허용.
  - *증명하지 않는 것:* 증거는 정적·로컬과 PR 자체의 CI 실행이다. 실행이 캐시를 썼는지 다운로드 경로를 탔는지는 setup-node
    로그("Found in cache" 또는 "Acquiring 22.23.5")에서만 보인다. 라벨 뒤의 러너 이미지 내용은 여전히 갱신된다. 보안 수정이
    담긴 더 새로운 Node 22 패치는 누군가 고정값을 올리기 전까지 들어오지 않는다.
  - *`26.14.0`으로 상향(#757, v0.3.0 버전 갱신, 2026-12-21):* 네 단계를 `'22.23.5'`에서 `'26.14.0'`으로 올렸다. Manager
    Dockerfile 베이스(`node:26.15.0-alpine`, `VERSIONS.md`의 D-UPS-16 기록)와 같은 Node 메이저다. 선택 기준은 같다:
    `26.15.0`은 2026-12-09에 `actions/node-versions`에 게시되어(12일 경과, 2026-12-23부터 허용) 제외했고 2026-12-18의
    `26.15.1`도 제외했다. `26.14.0`은 2026-12-01에 게시되었다(릴리스 `26.14.0-46561881984`, 20일 경과). 그
    `versions-manifest.json` 항목은 `stable: true`이고 `linux` `x64` `node-26.14.0-linux-x64.tar.gz`를 나열한다(릴리스 자산
    digest `sha256:604b265a41c787cb35d7cd28c1f172bf38cc4409c369917a48393f7d449fee5d`, 내려받은 tarball에서 `shasum -a 256`으로
    다시 계산; 다운로드 URL은 `release-assets.githubusercontent.com`으로 `302` 응답, 2026-12-21 확인). `manager/package.json`
    `engines`(`^22.22.2 || ^24.15.0 || >=26.0.0`)는 바꾸지 않고도 이를 받아들인다. 허용 목록과 G25는 바뀌지 않았고,
    `tests/test_harden_runner_policy.py`는 `release.yml`에서 새 고정값을 읽는다. 이제 CI는 Node 26.14.0, 이미지는 26.15.0
    위에서 빌드된다: CI 고정은 `actions/node-versions` 기준 14일 규칙을 따르고, 이미지 태그는 3.4절에 기록한 보안 수정
    예외다. 다음 CI 고정값 상향이 둘을 맞춘다.
  - *`26.15.1`로 상향(#757, 2026-12-23):* 네 단계를 `'26.14.0'`에서 Manager Dockerfile 베이스와 같은 릴리스인
    `'26.15.1'`로 올렸다. 14일 규칙에 따른 것이 **아니다**. `actions/node-versions`는 `26.15.1`을 2026-12-18에
    게시했고(릴리스 `26.15.1-50210310702`, 5일 경과) 3.4절에 기록한 보안 수정 예외다. manifest 항목은
    `stable: true`이고 `linux` `x64` `node-26.15.1-linux-x64.tar.gz`를 나열한다(릴리스 자산 digest
    `sha256:79366ecefb2fcb19866c9ce13e0af0a8d8ed5f8865898f804f624eeeadc50eb1`, 내려받은 tarball에서 `shasum -a 256`으로
    다시 계산; 다운로드 URL은 `release-assets.githubusercontent.com`으로 `302` 응답, 2026-12-23 확인). `engines`,
    허용 목록, G25는 바뀌지 않았다.

**수용한 정적 게이트 한계(#666, 소유자 결정 2026-12-28).** 아래 두 묶음은 알고 수용한 한계다. 이를 위한 정적 검사는 더
늘리지 않는다.

1. *릴리스 워크플로 검사(D-UPS-27, `scripts/release/evidence_bundle.py`의 `check_release_workflow`).* 의도적으로
   난독화한 명령(`G=gh; $G release "up"load ...`, 디코드한 문자열의 `eval`, 스크립트 파일)은 해석하지 않고, `gate` 잡의 로컬
   액션과 bash가 아닌 단계는 검사하지 않는다. 2026-12-28에 시험한 결과, 게시 명령 뒤에 넣은 그런 업로드와 릴리스 잡의 앞
   단계에 넣은 그런 `gh release create`는 모두 검사를 통과했다. 단순한 형태인 `gh release "up"load`와
   `G=gh; $G release upload`는 잡힌다. 남는 통제는 다음과 같다.
   - 독립 리뷰는 `main`을 거치는 변경을 다룬다. 머지되지 않은 커밋에 태그를 푸시하는 경우는 다루지 못한다. 워크플로는
     태그가 가리키는 커밋의 것이 실행되므로 그 커밋이 "태그된 커밋이 main에 있는지" 확인하는 단계까지 뺄 수 있다.
     저장소에는 태그 규칙이 없다(2026-12-28 확인, 쓰기 권한 계정은 하나). 태그 규칙 추가는 소유자 몫이다.
   - `gate` 잡의 `contents` 토큰은 읽기 전용이라 그 토큰으로는 게시할 수 없다.
   - `same_run`은 릴리스가 이미 있을 때만 자산을 비교한다. 다르면 잡을 실패시키지만 릴리스는 게시된 채로 남는다. 게시 명령
     뒤의 업로드는 잡을 다시 실행하지 않는 한 보지 못하며, 같은 잡의 앞 단계가 비교 스크립트 자체를 바꿀 수도 있다.
   - 내려받은 파일을 `gh attestation verify`로 검증하면 업로드만 된 파일은 출처 증명이 없어 알아볼 수 있다. 릴리스 잡에는
     증명용 토큰이 있으므로, 자기 파일까지 증명하는 명령에는 소용이 없다.
2. *명령·Helm 이미지 스캐너(D-UPS-21~D-UPS-25).* 실행 중에 만들어지는 명령 속 이미지 참조는 보지 못한다(형태는 위 각 항목에
   있다). 렌더된 매니페스트 검사는 저장소가 선언한 렌더(Argo CD Application과 자산 인벤토리 프로필)만 다룬다. 부트스트랩의
   `helm` 명령에서 실행 중에 만들어지는 값(예: `--set "${KV}"`)은 그렇게 설치하는 차트(Cilium, MetalLB, Flink 오퍼레이터
   등)의 이미지를 여전히 바꿀 수 있다. 통제는 변경 리뷰이며, 클러스터에는 고정되지 않은 이미지를 거부하는 장치가 없다.

독립 리뷰를 받을 수 없는 변경이 생기거나, 릴리스 워크플로에 새 잡이 추가되거나 지금은 실행하지 않는 스크립트를 실행하게
되거나, 위 형태가 저장소에서 발견되면 다시 결정한다. **수용하지 않은 것(미해결):** 이미지 내부 패키지와 apt 패키지는 SBOM에
없다(#31, #100의 CVE 게이트와 함께 결정).

**여전히 저장소 코드로 검증하지 않는 것**(D-UPS-8·D-UPS-9·D-UPS-10·D-UPS-13·D-UPS-15·D-UPS-16·D-UPS-17·D-UPS-18·D-UPS-19·D-UPS-20·D-UPS-21·D-UPS-22·D-UPS-23·D-UPS-24·D-UPS-25·D-UPS-26·D-UPS-27·D-UPS-28·D10 이후): 고정된 버전이 침해되었는지 여부(D-UPS-26 격리 게이트는 사람이 추가한 항목만 강제)와 스캔하는 어떤 잠금도 나열하지 않는 의존성, digest 고정된 차트 이미지·Dockerfile 베이스·부트스트랩 이미지의 바이트(저장소 게이트는 배포 digest, Dockerfile 베이스 digest, 부트스트랩 이미지 digest를 `VERSIONS.md` 기록에 묶지만 이미지 바이트를 가져오지는 않음), SHA-256으로 잠긴 업스트림 매니페스트·차트·k3s 바이너리 안의 배포되는 태그만 있는 이미지(현재 개수는 `make validate`가 출력; 인벤토리만 있고 고정 안 됨: 소유자 결정 D9),
apt 패키지(이 저장소가 아니라 OS 패키지 관리자가 서명 검증). Vagrant 박스는 고정되었고 `scripts/up.sh` 사전 점검이 잠금과 대조한다(D-UPS-13). Vagrant 자체는 카탈로그 checksum을 검증한다.

**다음 단계(이번 범위 밖):**
1. **D-CI-EGRESS-1(CI 이그레스):** 태그 전용 `release.yml` 잡 두 개를 포함한 모든 잡이 이제 `step-security/harden-runner`를
   첫 스텝으로 `egress-policy: block`과 `host:port` 허용 목록으로 실행하며, `scripts/ci/check-harden-runner-policy.py`가 이를
   강제한다([security-gates-ko.md](security-gates-ko.md)의 G25); 예외 베이스라인은 비어 있다. 릴리스 외 목록은 잡별 StepSecurity
   insights를 쓸 수 없어 각 잡의 스텝·스크립트·Dockerfile에서 정적으로 도출했으며, 첫 라이브 검증은 이 PR 자신의 CI 실행이다.
   `release.yml` 목록은 v0.1.0, v0.2.0 릴리스 실행의 audit 로그에서 가져왔고(3.5절), `v0.3.0`(2026-12-28)에서 block 모드로 검증됐다.
2. **D-UPS-11 완료:** 업스트림 잠금, Dockerfile 고정 Flink jar 4개, 런타임 Python 잠금 및 해시된 CI requirements를 릴리스 SBOM에 추가했다. `release.yml`의 `subject-checksums`는 `SHA256SUMS`에 나열된 파일(`sbom.cdx.json` 포함)을 증명했고, `SHA256SUMS` 자체는 D-UPS-27(`subject-path: dist/evidence/*`) 전까지 증명하지 않았다. 이미지 내용과 설치 프로그램이 다운로드하는 아티팩트는 아직 열거하지 않는다.
3. **D-UPS-12 완료(#103):** 릴리스 SBOM이 `manager/package-lock.json`의 Beluga Manager npm 프로덕션 의존성(이 커밋 기준 73개, `THIRD-PARTY-LICENSES`와 같은 선택: `dev`·`link`·`@beluga-manager/*` 제외)을 `pkg:npm` purl, 락의 SHA-512 integrity(hex), `registry.npmjs.org` tarball URL, `beluga:scope=manager-runtime`으로 열거하고, dbt CI 락 `requirements-dbt-ci.txt`도 (`beluga:scope=ci`) 열거한다. purl은 npm 이름을 소문자로 쓰고, optional·`devOptional` 패키지는 `scope: optional`이다. integrity가 없거나 SHA-512가 아니거나, SRI base64 인코딩이 정규형이 아니거나, 버전이 없거나, 패키지 이름이 올바르지 않거나, tarball이 `https://registry.npmjs.org/`에서 resolve되지 않으면 생성이 실패한다(fail closed). npm dev 의존성과 `requirements-research.txt`는 릴리스 입력이 아니어서 제외한다. `manager-ci.yml`이 만드는 `cyclonedx-npm` SBOM은 CI 아티팩트이며 릴리스 증거 번들의 일부가 아니다.
4. **D-UPS-13 완료(#103):** Vagrant 박스를 정확한 버전으로 고정하고, provider별 `.box` SHA-256을 잠금에 두고, `scripts/up.sh`의 카탈로그 사전 점검, 정적 게이트, 릴리스 SBOM 컴포넌트를 추가했다(위 D-UPS-13 항목 참고).
5. **D-UPS-14 완료(#103):** Flink 이미지의 검증 다운로드 `RUN`을 모든 PR에서 fail-closed 형태로 묶고, 오프라인
   테스트가 jar를 바꿔치기한다(위 D-UPS-14 항목 참고).
6. **D-UPS-15 완료(#103):** 부트스트랩 루트 진입점에서 닿는 Application이 각자의 `valueFiles`로 배포하는 모든 이미지 digest가 `VERSIONS.md` 고정과
   같아야 하며, 바꿔치기 테스트가 차트 값·템플릿·DAG·values 오버레이(`values-kakao.yaml`, `gitops/values/*`)·`VERSIONS.md`를
   덮는다. 부트스트랩 설치 이미지는 D-UPS-17이, Dockerfile 베이스는 D-UPS-16이 덮는다.
7. **D-UPS-16 완료(#103):** Dockerfile 5개의 외부 베이스 7개 각각이 `VERSIONS.md`의 Dockerfile별 기록과 같아야 하며,
   digest 잠금이 렌더하지 않는 Application 형태(`spec.sourceHydrator`, 원격 차트, `path` 없는 소스, 플러그인 옵션,
   `ApplicationSet`)는 fail closed(위 D-UPS-16 항목 참고).
8. **D-UPS-17 완료(#103):** 부트스트랩 텍스트의 이미지 참조 4개(`busybox:1.36` 점검과 fsync 하네스는 버전 변경 없이
   고정, Barman 플러그인·사이드카 digest는 잠금 기록으로 옮김)가 파일별 `VERSIONS.md` 기록과 같아야 하고, SHA-256으로
   잠긴 모든 업스트림 아티팩트에 그 SHA-256에 묶인 검토된 이미지 인벤토리가 있다(위 D-UPS-17 항목 참고). 그 아티팩트
   안의 배포되는 태그만 있는 이미지 고정은 D9다.
9. **D-UPS-18 완료(#103):** 저장소 빌드 호출은 `FROM`이 확장하는 `ARG`를 고정된 기본값으로만 넘길 수 있고(빌드 컨텍스트,
   `BUILDKIT_SYNTAX`, `--build-arg-file`, stdin·Compose 인라인 Dockerfile, bake는 fail closed), Dockerfile로 파싱되는 모든
   파일은 이름과 관계없이 베이스 잠금을 받고, 인라인 Dockerfile 줄은 fail closed이며, 인식된 모든 빌드는 베이스 잠금이
   스캔하는 Dockerfile을 읽어야 하고, 저장소 Dockerfile의 `ONBUILD`는 실패하며, `tests/`를
   부트스트랩처럼 스캔한다: 태그만이던 curl 점검 네 곳은 같은 태그의 digest로 고정했고 이미지를 쓰는 테스트 파일 14개 모두
   파일별로 기록했다(위 D-UPS-18 항목 참고). 고정된 베이스 이미지 안의 `ONBUILD` 트리거는 여전히 검사하지 않는다.
10. **D-UPS-19 완료(#103):** 내용 기반 잠금은 `# escape=` 지시문을 따르고, UTF-8이 아닌 파일과 상한을 넘는 파일을
   탐지하며(첫 명령이 상한 뒤면 fail closed), Git이 무시하지 않는 모든 경로를 스캔하므로 `node_modules`, `.terraform`,
   `.claude` 아래 커밋된 파일도 잠긴다; 알려진 휴리스틱 오탐은 공개했다(위 D-UPS-19 항목 참고).
11. **D-UPS-20 완료(#103):** `kubectl patch` 본문, `scripts/`·`csp/` 아래 Python, 로컬 Kustomize resources가 부트스트랩
   이미지 잠금 아래에 들어오고, 이미지 변수는 환경 변수로 재정의할 수 없으며(fsync 하네스는 `FSYNC_TEST_IMAGE`를 더 읽지
   않음), JSON 6902 `copy`/`move`는 fail closed이고, 베이스 잠금은 서브모듈, 서드파티 `# syntax=` 프런트엔드, 너무 긴 줄에
   fail closed다(위 D-UPS-20 항목 참고).
12. **D-UPS-21 완료(#103):** 단계적으로 만든 Python 명령 리스트, 변수·`**`·`containers` append로 넘긴 컨테이너 dict,
   `xargs`가 실행하는 `kubectl patch`가 부트스트랩 이미지 잠금 아래에 들어온다(위 D-UPS-21 항목 참고).
13. **D-UPS-22 완료(#103):** Python 명령 래퍼(`live_checks.kubectl(*args)` 등)의 호출을 같은 파일과 가져오기를 거쳐
   명령 줄로 스캔한다(위 D-UPS-22 항목 참고).
14. **D-UPS-23 완료(#103):** 별표 붙은 리스트/튜플 리터럴을 펼치고, 명령 이름 호출로의 전달을 그 명령으로 스캔하며,
   가변 인자의 복사나 슬라이스를 가변 인자로 본다(위 D-UPS-23 항목 참고).
15. **D-UPS-24 완료(#103):** 리터럴 위의 별표 `list()`/`tuple()` 호출과 항등 컴프리헨션을 펼치고, 래퍼 안의
   `[*p]`/`(*p,)`를 매개변수로 본다(위 D-UPS-24 항목 참고).
16. **D-UPS-25(#103):** 스캔하는 셸·Makefile·Python 텍스트의 helm 값 재정의(`--set*`, `-f/--values`,
   `--post-renderer`, reuse 플래그)는 이미지를 기록된 `repo:tag@sha256`으로만 정할 수 있다. 변수 values 경로 두 곳은
   후보 파일을 스캔하는 검토된 예외다(위 D-UPS-25 항목 참고).
17. **D-UPS-26(#103):** 검토된 격리 목록(`policies/quarantine.yaml`, 비어 있음)의 항목은 업스트림 아티팩트·이미지·PyPI·
   npm·액션 고정값이 정확히 일치하는 동안 `make validate`를 실패시키며, 실제 고정값에 대한 내장 자체 시험과
   `RELEASING-ko.md` "침해된 의존성" 런북이 있다(위 D-UPS-26 항목 참고).
18. **D-UPS-27(#103):** 릴리스 SBOM이 모든 의존성 잠금 파일을 SHA-256으로 묶고 모든 `VERSIONS.md` 이미지 고정을
   digest와 함께 나열하며(태그만 있는 것은 표시, 해시 없음), 검증이 둘 다 체크아웃에서 다시 계산하고, 증명이
   `SHA256SUMS`와 다른 모든 자산을 덮는다(위 D-UPS-27 항목 참고).
19. **D-UPS-28(#103):** 모든 CI 잡이 명시적 러너 라벨(`ubuntu-latest` 대신 `ubuntu-26.04`)을, 모든 `actions/setup-node`
   단계가 명시적 Node 버전을 쓰며, Harden-Runner 정책 게이트가 `latest`를 포함하는 모든 라벨, 버전 없는 GitHub
   호스티드 `ubuntu*`/`macos*`/`windows*` 라벨(`ubuntu-slim` 등), `N`·`N.N.N` 외의 Node 값을 거부한다. D10(2026-12-14 승인)부터 block 모드 Node 잡 네 개는 `N.N.N`으로 정확히 고정하고(2026-12-23부터 `26.15.1`) `release-assets.githubusercontent.com:443`을 허용한다(위 D10 항목 참고).
20. k3s: 정확한 버전(`INSTALL_K3S_VERSION`)과 바이너리 해시를 잠금에 두는 소유자 결정 — 마지막 예외가 없어진다.

### D-UPS-8: Pod 시작 시 해시 검증 Python 잠금 파일 (2026-12-03)

차트 Pod 시작 시 설치하는 네 패키지 세트는 `gitops/charts/beluga-data/files/pylock/`의
정확한 버전·해시 잠금 파일을 사용하며, 네임스페이스별 `runtime-pylocks` ConfigMap을
`/pylock`에 읽기 전용으로 마운트한다. 잠금 해시를 Pod template annotation에 넣어 변경 시 롤아웃한다. Airflow는 Python 3.14 및 공식 Airflow 3.4.0
`constraints-3.14.txt`를, Superset 6.1.0은 Python 3.10을, 두 생성기 이미지는 Python 3.14를(#757)
사용한다. `uv pip compile --generate-hashes --universal`로 모든 배포 아티팩트(플랫폼별
휠 포함)의 해시를 기록한다. 전이 의존성도 잠금에 모두 포함한다. 완전한 의존성 폐쇄를
잠근 Superset과 shop은 `--no-deps`를 사용하며(Superset 잠금은 `orjson`만 의도적으로 뺀다, D-DBT-20), Superset 설치 뒤 SQLAlchemy, greenlet,
typing_extensions를 제거하는 동작은 유지한다. 재생성은 `scripts/ci/regenerate-runtime-pylocks.sh`로
한다(uv 0.9.11 및 네트워크 필요). 스크립트는 해당 버전을 요구하며 14일 `--exclude-newer` 기준으로 의존성 냉각 정책을 적용한다(그 기간 안의 보안 수정은 해당 실행의 명령에 `--exclude-newer-package <패키지>=<날짜>`를 더해 그 패키지만 기준을 넘게 한다, D4).
Airflow constraints 파일과 입력 requirements도 재현성을 위해 저장소에 둔다. 추가 Airflow 제약 파일은 이미지에 이미 설치된 Airflow 3.4.0 core 및 task SDK 1.4.0을 고정해 업그레이드를 막는다.

`make validate`는 `scripts/ci/check-runtime-pylocks.py`를 실행한다. 모든 렌더된 Pod spec을 재귀 검사하며 오퍼레이터 CRD도 포함한다. command/args뿐 아니라 lifecycle 훅과 exec 프로브, ephemeral 컨테이너까지 보며 프로필마다 따로 검사해 다른 프로필의 ConfigMap을 빌려 쓸 수 없다. 설치 단어는 명시적 allowlist 컨테이너에서만 허용되고, 그 canonical 설치 줄은 셸 명령 경계(앞: 시작·공백·`;&|(`, 뒤: 끝·`;`·`&&`·`||`·`|`·`)`; 리다이렉션 뒤의 단어도 설치기에 전달되므로 리다이렉션은 경계가 아니다)로 정확히 한 번 나타나야 하며 원문·백슬래시 개행 제거·따옴표 제거 형태 모두에서 그 밖의 설치 단어가 남으면 실패한다. 읽기 전용 잠금 마운트(`subPath`·`subPathExpr` 금지, 정규화한 경로로 그림자 마운트 금지), ConfigMap 키와 저장소 잠금 파일의 바이트 일치, SHA-256 해시 외 요구사항 옵션(짧은 `-X` 포함) 금지를 검사한다. 이 게이트는 렌더된 매니페스트에서 고정되지 않은 설치로 우발적이거나 검토되지 않은 드리프트를 막는다. 런타임 디코딩 스크립트 같은 의도적 난독화 명령을 막는 샌드박스는 아니며, 해당 위협은 독립 리뷰 게이트의 책임이다. 네 차트 이미지 각각에서 native linux/arm64 해시 검증 dry-run 설치가 성공했다. 라이브 Pod 롤아웃 및 애플리케이션 런타임 동작은 미검증이다.

## 1. 현재 상태 (확인됨)

아래에서 "확인됨(Verified)"은 저장소 코드가 가져온 바이트를 **이 저장소에 기록된** SHA-256과 비교하고 불일치 시 해당 단계를
실패시킨다는 뜻이다. 기록된 해시 자체를 업스트림 서명과 대조해 검토했는지는 말해 주지 않는다.

### 1.1 가져오는 대상과 검증 여부

| # | 단계 | 아티팩트 | 가져오는 주체 | 버전 선택자 | 저장소 코드로 검증? | 근거 |
|---|---|---|---|---|---|---|
| 1 | host-install | Vagrant box `dasomel/ubuntu-26.04-xfs` **2026-12-08 변경(D-UPS-13, 0절 참고).** | `vagrant up`(카탈로그 `BOX_URL`) | `configs/cluster.env`의 정확한 `BOX_VERSION` 0.3.7 | `scripts/up.sh`로 시작하면 **예(Yes)** (카탈로그를 잠긴 `.box` SHA-256과 대조한 뒤 Vagrant가 다운로드를 카탈로그 checksum과 대조). 고정 버전이 해당 provider·호스트 아키텍처로 이미 설치돼 있으면 이 점검을 건너뛰며, 그 박스는 추가될 때 카탈로그 checksum으로만 검증됐다 | [`configs/cluster.env`](../configs/cluster.env), [`Vagrantfile`](../Vagrantfile), [`vagrant-box-pin.py`](../scripts/cluster/vagrant-box-pin.py) |
| 2 | host-install | apt 패키지 `dnsmasq` | `apt-get install` | 배포판 기본값 | 저장소 코드로는 아님 (OS 패키지 관리자에 의존; 검토하지 않음) | [`10-dnsmasq.sh:47-48`](../scripts/cluster/10-dnsmasq.sh#L47-L48) |
| 3 | host-install | k3s 설치 스크립트, 그리고 그것이 내려받는 k3s 바이너리 **2026-12-01 변경, 0절 참고.** | `curl -sfL https://get.k3s.io \| sh -` (서버 및 에이전트) | 릴리스 **채널** `v${K8S_VERSION}` (`1.36`), 움직이는 마이너 라인 | **아니오(No)** (허용 목록) | [`02-k8s-init.sh:32`](../scripts/cluster/02-k8s-init.sh#L32), [`:61`](../scripts/cluster/02-k8s-init.sh#L61), [`check-upstream-artifacts.py:29-30`](../scripts/ci/check-upstream-artifacts.py#L29-L30) |
| 4 | host-install | Helm 설치 스크립트 (`get-helm-3`, Helm `main` 브랜치), `helm`이 없을 때만 **2026-12-01 변경, 0절 참고.** | `curl -sfL ... \| bash` | 브랜치 `main` (가변) | **아니오(No)** (허용 목록) | [`03-cni-metallb.sh:15-17`](../scripts/cluster/03-cni-metallb.sh#L15-L17), [`check-upstream-artifacts.py:31-32`](../scripts/ci/check-upstream-artifacts.py#L31-L32) |
| 5 | host-install | Helm 차트 `cilium/cilium` | 정확한 `.tgz` URL을 `fetch_verified`로 받고 로컬 아카이브 설치 | 정확한 차트 버전 1.20.5 | **예(Yes)**, fail-closed (락의 아카이브 SHA-256; index digest와 일치) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`03-cni-metallb.sh`](../scripts/cluster/03-cni-metallb.sh) |
| 6 | host-install | Helm 차트 `metallb/metallb` | 정확한 `.tgz` URL을 `fetch_verified`로 받고 로컬 아카이브 설치 | 정확한 차트 버전 0.16.2 | **예(Yes)**, fail-closed (락의 아카이브 SHA-256; index digest와 일치) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`03-cni-metallb.sh`](../scripts/cluster/03-cni-metallb.sh) |
| 7-17 | deploy-bootstrap | 업스트림 매니페스트 16개: Argo CD `install.yaml` v3.6.4, cert-manager v1.21.3, CloudNativePG v1.30.2, Strimzi 1.1.0, APISIX Ingress Controller CRD 12개 2.2.0(#757) | `fetch_verified` (curl, `--proto =https`, 락 대비 SHA-256, 임시 파일 후 `mv`) | URL의 정확한 태그 (브랜치 형태의 URL 세그먼트는 락 로더가 거부) | **예(Yes)**, fail-closed | [`configs/upstream-artifacts.sha256:3-13`](../configs/upstream-artifacts.sha256#L3-L13), [`verified-fetch.sh:17-42`](../scripts/common/verified-fetch.sh#L17-L42), [`01-argocd-bootstrap.sh:23`](../scripts/gitops/01-argocd-bootstrap.sh#L23), [`:299`](../scripts/gitops/01-argocd-bootstrap.sh#L299), [`:306`](../scripts/gitops/01-argocd-bootstrap.sh#L306), [`:313`](../scripts/gitops/01-argocd-bootstrap.sh#L313), [`:334`](../scripts/gitops/01-argocd-bootstrap.sh#L334) |
| 18 | deploy-bootstrap | `archive.apache.org`의 Helm 차트 `flink-kubernetes-operator` 1.16.1 | 정확한 `.tgz` URL을 `fetch_verified`로 받고 로컬 아카이브 설치 | 정확한 차트 버전 1.16.1 | **예(Yes)**, fail-closed (락의 아카이브 SHA-256; Apache `.sha512`와 `.asc`도 게시됨) | [`configs/upstream-artifacts.sha256`](../configs/upstream-artifacts.sha256), [`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh) |
| 19 | gitops-sync | 이 저장소 자체, Argo CD가 동기화 | Argo CD Applications | `targetRevision: HEAD` (자기 참조; 고정 게이트의 정확한 버전 규칙에서는 의도적으로 제외하며, D-UPS-15부터 이 저장소의 모든 경로 소스는 digest 잠금이 렌더하는 트리가 배포되도록 `HEAD`여야 함) | 해당 없음 (자체 저장소) | [`gitops/apps/beluga-data.yaml:9-10`](../gitops/apps/beluga-data.yaml#L9-L10), [`check-pin-enforcement.py:5-6`](../scripts/ci/check-pin-enforcement.py#L5-L6) |
| 20-38 | image-registry | 두 차트가 선언한 **고유 컨테이너 이미지 19개** (이전에 태그만 있던 저장소 18개 모두 digest 고정, 나머지는 기존 digest 고정) | kubelet pull | 태그 + OCI index digest | 18개 index digest를 2026-12-03 HTTPS로 두 번 조회; etcd digest `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39` 확인 | [`platform-asset-inventory.md:104`](platform-asset-inventory.md#L104), [`image-digest-baseline.yaml`](../scripts/ci/image-digest-baseline.yaml), [`check-pin-enforcement.py:40`](../scripts/ci/check-pin-enforcement.py#L40) |
| 39-42 | pod-runtime | `repo1.maven.org`의 Flink jar 4개 (Kafka SQL connector 3.4.0-1.20, iceberg-flink-runtime 1.7.1, iceberg-aws-bundle 1.7.1, flink-shaded-hadoop-2-uber 2.8.3-10.0); **두** 곳에서 다운로드 **변경: 이미지 빌드 때 `images/flink/Dockerfile`에 포함(D-UPS-14, 0절 참고).** | initContainer와 SQL 제출 잡에서 `curl` + `sha256sum -c`; 스크립트는 `set -e` / `set -eu`로 실행 | URL의 정확한 버전 | **예(Yes)**, fail-closed (해시는 차트에 기록) | [`05-flink-operator.yaml:45-56`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L45-L56), [`14-flink-jobs.yaml:84`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L84), [`:98-108`](../gitops/charts/beluga-data/templates/14-flink-jobs.yaml#L98-L108) |
| 43 | pod-runtime | Airflow PyPI 요구사항 및 전이 의존성 전체 | `pip install --no-index --require-hashes -r /pylock/airflow.txt` | 정확한 버전 + universal SHA-256 잠금, 오프라인(고정 이미지에 모든 핀이 이미 있음) | **예(Yes)**, 정적 검사 및 native linux/arm64 dry-run, 고정 이미지에서 `--network none` 설치, CI에서 `make airflow-lock-offline`로 실행(D-NP-ORCH-2) | D-UPS-8; `files/pylock/airflow.txt` |
| 44 | pod-runtime | Superset authlib, Trino, PostgreSQL 드라이버 및 전이 의존성(`orjson` 제외, D-DBT-20) | `uv pip install --require-hashes --no-deps --requirement /pylock/superset.txt` | 정확한 버전 + universal SHA-256 잠금 | **예(Yes)**, 정적 검사 및 native linux/arm64 dry-run | D-UPS-8; `files/pylock/superset.txt` |
| 45 | pod-runtime | Clickstream `kafka-python-ng` 및 shop `psycopg2-binary` 요구사항 | `/pylock/clickstream.txt`, `/pylock/shop.txt`를 사용한 `pip install --require-hashes` | 정확한 버전 + universal SHA-256 잠금 | **예(Yes)**, 정적 검사 및 native linux/arm64 dry-run | D-UPS-8; `files/pylock/{clickstream,shop}.txt` |
| 46 | demo-build | `python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159` 베이스 이미지와 `kafka-python-ng==2.2.2` (차트로 배포되지 않음) **2026-12-01 변경, 0절 참고.** | `docker build` | 태그 / 정확한 버전, 해시 없음 | **아니오(No)** | [`demo/clickstream-gen/Dockerfile:2,6`](../demo/clickstream-gen/Dockerfile#L2), [`requirements.txt`](../demo/clickstream-gen/requirements.txt) |

행 19(이 저장소 자체, Argo CD가 동기화)와 행 46(차트가 배포하지 않는 데모 Dockerfile)은 완결성을 위해 나열했으며 가져오거나 배포하는 업스트림 아티팩트로 세지 않는다. 행 번호 20-38과 39-42는 표의 행이 아니라 아티팩트 수(이미지 19개, jar 4개)이다. 이 표의 합계: **저장소 코드가 검증하는 고유
아티팩트 22개** (매니페스트 11개 + jar 4개 + Helm 차트 3개 + D-UPS-8 런타임 Python 잠금 4개); **저장소 코드가 검증하지 않는 것**: 설치 스크립트 2개(k3s, Helm)와 그것이 내려받는
대상, digest 고정 차트 이미지 19개의 바이트, apt 패키지. (Vagrant 박스는 D-UPS-13부터 고정·검증되며, 이 합계는 그 이전 기준이다.)

위의 업스트림 매니페스트와 차트가 **함께 들여오는 이미지와 다운로드는 어떤 저장소 파일에도 열거되어 있지 않다**
([`external-dependencies.md`](external-dependencies-ko.md), "Known limits"). 2026-10-07에 실행 중인 클러스터를 한 번 읽기
전용으로 관찰한 결과가 그 격차의 크기를 보여 준다: 파드 스펙의 고유 이미지 참조 39개 중 3개만 `@sha256`을 가지며(모두 Cilium,
차트 자체 기본값) 36개는 태그만 있다; 파드 스펙 이미지 하나는 `ghcr.io/apache/flink-kubernetes-operator:79d730b`(업스트림
차트가 고른 커밋 형태의 태그)인 반면 `VERSIONS.md`에는 `apache/flink-kubernetes-operator:1.15.0`이 기록되어 있다(원인은
조사하지 않았다). `public.ecr.aws/docker/library/redis:8.2.3-alpine`(Argo CD)은 라이브에는 나타나고 차트 어디에도 없다.
이는 안정적인 사실이 아니라 한 번의 관찰이다.

### 1.2 CI 및 릴리스 빌드 시점 입력

| 입력 | 상태 | 근거 |
|---|---|---|
| GitHub Actions | `uses:` 37줄(고유 action 8개) 전부 40자리 16진 SHA로 고정; grep 게이트로 검사(G16) | [`supply-chain.yml:100-112`](../.github/workflows/supply-chain.yml#L100-L112) |
| Python (CI) | `pyyaml==6.0.4`에 `--hash` 값 3개; `ci.yml`에서 `pip install --require-hashes`, `release.yml`에서 두 번; 정적 검사기가 회귀를 거부 (자체 실행 시 `Dependency integrity OK: 1 pinned requirements; 7 protected installs` 출력). dbt CI 락 [`requirements-dbt-ci.txt`](../requirements-dbt-ci.txt)은 해시되어 `ci.yml`에서 `--require-hashes`로 설치된다; 두 CI 락 모두 `beluga:scope=ci`로 릴리스 SBOM에 포함(D-UPS-11, D-UPS-12) | [`requirements-ci.txt`](../requirements-ci.txt), [`ci.yml:142`](../.github/workflows/ci.yml#L142), [`release.yml:124`](../.github/workflows/release.yml#L124), [`:231`](../.github/workflows/release.yml#L231), [`check-dependency-integrity.py:1-9`](../scripts/ci/check-dependency-integrity.py#L1-L9) |
| Python (리서치 레인) | 고정 및 해시된 패키지 6개, 별도 락; 릴리스 입력이 아니므로 릴리스 SBOM에 없음 | [`requirements-research.txt`](../requirements-research.txt), [`research-evidence.yml:36`](../.github/workflows/research-evidence.yml#L36) |
| CI의 Helm | `azure/setup-helm`으로 `v4.3.3` (버전 고정; action의 다운로드 검증은 검토하지 않음) | [`ci.yml:29-32`](../.github/workflows/ci.yml#L29-L32) |
| Trivy | `trivy-action`(SHA 고정)으로 `v0.70.0`; Trivy의 취약점/검사 데이터베이스는 실행 시점에 가져오며 이 저장소가 고정하지 않음 | [`sast.yml:108-111`](../.github/workflows/sast.yml#L108-L111), 에어갭 페이지 [S6] |
| manager seam | 레포 내 `manager/` 트리에서 `npm ci`(D-MONO-2: 고정된 외부 체크아웃 없음, 두 워크플로가 같은 트리 사용); 락 파일은 `manager/package-lock.json`. 이전 고정 체크아웃 감사의 줄 참조는 더 이상 유효하지 않음. 프로덕션 의존성은 릴리스 SBOM에 포함(`beluga:scope=manager-runtime`, D-UPS-12)되고 dev 의존성은 포함되지 않음. 타입 전용 `devOptional` 패키지(예: `@types/*`, `csstype`)는 선택 규칙이 라이선스 게이트(`check-license-policy.mjs`)와 같으므로 포함되며 `scope: optional`로 표시됨. `manager-ci.yml`의 `cyclonedx-npm` SBOM은 CI 아티팩트이며 릴리스 번들의 일부가 아님 | [`ci.yml`](../.github/workflows/ci.yml), [`release.yml`](../.github/workflows/release.yml) |
| Node | `actions/setup-node` 단계 4개 모두 `node-version: '26.15.1'`(정확한 버전; 패치가 더 이상 러너 toolcache를 따라 떠다니지 않음)이고, 그 잡들은 toolcache 미스 시 다운로드를 위해 `release-assets.githubusercontent.com:443`을 허용(D10, 2026-12-14 소유자 승인); `check-harden-runner-policy.py`가 모든 곳에서 `N` 또는 `N.N.N`을(D-UPS-28), 그 네 잡에서는 정확한 `N.N.N`과 그 호스트를 요구(D10) | [`ci.yml:120`](../.github/workflows/ci.yml#L120), [`manager-ci.yml:123`](../.github/workflows/manager-ci.yml#L123), [`:173`](../.github/workflows/manager-ci.yml#L173), [`release.yml:156`](../.github/workflows/release.yml#L156) |
| 러너 이미지 | 명시적 라벨 `ubuntu-26.04`(이전 `ubuntu-latest`; ARM 레그는 `ubuntu-24.04-arm`), `latest`를 포함하는 라벨과 버전 없는 GitHub 호스티드 `ubuntu*`/`macos*`/`windows*` 라벨 금지(D-UPS-28). 라벨 뒤의 호스티드 이미지는 여전히 대략 매주 갱신되므로 그 내용은 고정되지 않음 | [`ci.yml:19`](../.github/workflows/ci.yml#L19) |
| 이그레스 제어 | D-CI-EGRESS-1: `.github/workflows/*.yml`의 모든 잡이 `step-security/harden-runner`로 시작하며, 모든 잡이 `host:port` 허용 목록과 `egress-policy: block`을 쓴다(정적으로 도출; 태그 전용 `release.yml` 잡 두 개의 목록은 릴리스 실행 두 건의 audit 로그에서 가져옴); [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml)은 비어 있음; `check-harden-runner-policy.py`가 `make validate`에서 형태를 강제 | [`ci.yml:24`](../.github/workflows/ci.yml#L24), [`release.yml:38`](../.github/workflows/release.yml#L38), [`:153`](../.github/workflows/release.yml#L153), [`sast.yml:22`](../.github/workflows/sast.yml#L22), [`supply-chain.yml:27`](../.github/workflows/supply-chain.yml#L27) |
| 업데이트 쿨링 | Dependabot은 `github-actions`(`/`), `npm`(`/manager`), `docker`(`/demo/clickstream-gen`, `/manager/packages/domain-api`, `/manager/packages/web`, `/images/flink`의 Dockerfile; semver-major 무시, `/demo/clickstream-gen`은 `python` semver-minor도 무시), `pip`(2026-12-27부터), 모두 주간, `cooldown.default-days: 14`; `images/dbt/Dockerfile`, `helm` 항목 없음; 보안 수정은 Dependabot 보안 업데이트 또는 수동 PR (G17) | [`dependabot.yml:7-17`](../.github/dependabot.yml#L7-L17), [`:20-30`](../.github/dependabot.yml#L20-L30), [`:34-49`](../.github/dependabot.yml#L34-L49), [`:51-85`](../.github/dependabot.yml#L51-L85) |

### 1.3 기존 검증의 동작 방식 (이미 fail-closed인 부분)

- `verified-fetch.sh`는 누락/형식 오류/중복된 락, URL이 없는 항목, 다운로드 실패, 해시 불일치를 거부하고 임시 파일을 제거하며,
  테스트 전용 변수가 설정되지 않는 한 `https`만 허용한다
  ([`verified-fetch.sh:17-42`](../scripts/common/verified-fetch.sh#L17-L42)).
- `check-upstream-artifacts.py`는 음성 `file://` 픽스처(유효 고정 사례 별도)와 프로토콜 기본값 테스트로 그 동작을 다시 검사하고
  ([`check-upstream-artifacts.py`](../scripts/ci/check-upstream-artifacts.py)), `scripts/`와 `csp/`의 셸 논리 줄 및 Dockerfile을 검사한다.
  `kubectl -f URL`, 원격 실행·다운로드, 잠금되지 않은 URL, 버전 불일치, Helm의 저장소 추가·차트 pull/fetch·`--repo`·HTTP(S)/OCI·`repo/chart` 참조를 거부한다.
  Helm 검사는 `shlex` 토큰 파싱으로 전역 플래그와 따옴표를 처리하고 백슬래시 이어쓰기를 합친다. 버전 포함 `${FETCH_DIR}/...tgz`, `./`·`../` 및 `${BELUGA_ROOT}` 로컬 차트 경로는 허용한다.
  추가로 Helm을 언급하는 모든 줄은 리뷰된 `HELM_LINES` 허용 목록과 정확히 일치해야 한다(D-UPS-9).
- 범위 한계: 차트 템플릿(따라서 Flink jar 해시와 템플릿의 `pip install` 줄), 컨테이너 이미지와 워크플로는 검사하지 않는다. 변수로 조립하거나 다른 언어 안에서 실행하는 원격 명령도 보이지 않는다.
- 차트와 이미지 고정은 별도의 래칫(G15)이다: 셸의 Helm 설치는 정확한 `--version`이 필요하고, 이미지는 `latest`가 아닌 태그가
  필요하며, 다이제스트가 없는 저장소는 `image-digest-baseline.yaml`에 있어야 하고 그 크기는 줄어들기만 할 수 있다
  ([`check-pin-enforcement.py:3-14`](../scripts/ci/check-pin-enforcement.py#L3-L14), [`:40`](../scripts/ci/check-pin-enforcement.py#L40)).
  가변 태그 예외는 ldapium 0.2.0 승급으로 0건으로 해소되었다
  ([`check-image-tag-immutability.py:107`](../scripts/ci/check-image-tag-immutability.py#L107),
  [`.github/image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt)).
- 부트스트랩의 남은 fail-open 지점은 검증된 CNPG와 Strimzi 매니페스트 적용 뒤 `kubectl apply ... || true`다
  ([`01-argocd-bootstrap.sh:307`](../scripts/gitops/01-argocd-bootstrap.sh#L307), [`:315`](../scripts/gitops/01-argocd-bootstrap.sh#L315)). 검증된 매니페스트의 apply가 실패해도 스크립트는 멈추지 않는다.

## 2. #103의 인수 기준 대비 격차

| 인수 기준 | 상태 | 이유 (1절의 행) |
|---|---|---|
| 모든 릴리스 입력이 불변이며 감사 가능하다 | **부분(Partial)** | 불변이며 기록됨: 매니페스트 11개, jar 4개, Helm 차트 3개, CI PyYAML, SHA 고정 actions, D-UPS-8 런타임 Python 잠금 4개, 이전에 태그만 있던 차트 이미지 저장소 18개(D-UPS-10). D-UPS-28부터 CI 러너 라벨(`ubuntu-26.04`)이 명시적이고 게이트로 검사되며, D10(2026-12-14 소유자 승인)부터 block 모드 Node 잡 4개에서 Node가 `22.23.5`로 정확히 고정되고 그 잡들이 다운로드용 `release-assets.githubusercontent.com:443`을 허용하므로 Node 패치가 더 이상 이미지를 따라 떠다니지 않음. 불변이 아님: 고정 라벨 뒤의 호스티드 러너 이미지 내용(GitHub이 대략 매주 갱신). Vagrant 박스는 정확한 버전과 `.box` SHA-256으로 고정됨(D-UPS-13) |
| 의존성 무결성 불일치가 CI를 실패시킨다 | **부분(Partial)** | 매니페스트 불일치는 픽스처로 오프라인 테스트됨(G15), 원격 Helm 차트 참조는 게이트가 거부함. Flink jar(D-UPS-14): 실제 해시 불일치는 `images/flink/**`를 바꾸는 PR에서 이미지 빌드가 빌드 시점에 실패시킴(Flink Image 워크플로, 경로 필터); 모든 PR에서 `make validate`가 Dockerfile을 fail-closed 형태(다운로드마다 해시 줄 하나, 같은 `set -e` `RUN`에서 다운로드 뒤 `sha256sum -c`, 무력화 없음)와 파일 허용 목록(`ARG`·`LABEL`·`USER`·검증 다운로드 `RUN`만 있는 digest 고정 단일 스테이지, 그래서 검사 앞에 실행되거나 뒤에 쓰는 것이 없음)으로 묶고, 오프라인 테스트가 jar를 바꿔치기해 검사가 실패함을 보임. 이미지(D-UPS-15): 모든 PR에서 부트스트랩 루트 진입점에서 닿는 모든 Application의 자체 `valueFiles`(Vagrant 기본, full 프로파일, Kakao; ArgoCD 디렉터리·Kustomize 의미로 추적)로 렌더한 배포 이미지 참조 26개 각각이 `VERSIONS.md`에 고정된 digest를 정확히 가져야 하며, 테스트가 차트 값·템플릿·DAG·values 오버레이(`values-kakao.yaml`, `gitops/values/*`)·`VERSIONS.md`의 digest를 바꿔 게이트가 실패함을 보임. Dockerfile 베이스(D-UPS-16): Dockerfile 5개의 외부 베이스 7개 각각이 `VERSIONS.md`의 Dockerfile별 기록과 같아야 하며, 테스트가 각 digest를 바꿔 실패함을 보임. 남은 것: CI는 이미지 바이트를 가져오지 않음(pull 시 런타임과 BuildKit이 digest와 대조), Flink jar 바이트는 경로 필터 이미지 빌드에서만 대조, 잠긴 업스트림 아티팩트 안의 이미지는 목록에만 있고 태그만 있음(소유자 결정 D9). Barman 오버레이와 `busybox` DNS 점검은 D-UPS-17부터 부트스트랩 이미지 잠금 안에 있음 |
| 악성 패키지나 빌드 스크립트가 제한 없는 CI 이그레스를 쓸 수 없다 | **부분(Partial)** | D-CI-EGRESS-1: 릴리스 외 모든 잡이 허용 목록 밖 이그레스를 차단(G25). 목록은 정적으로 도출했고 잡 자신의 실행으로 처음 검증된다; `release.yml` 목록은 audit 모드 릴리스 실행 두 건에서 가져왔고 `v0.3.0` 실행(2026-12-28, 차단된 호스트 없음)에서 block 모드로 검증됐다. 허용된 호스트(예: `registry.npmjs.org`, `ghcr.io`)로는 여전히 데이터를 내보낼 수 있음 |
| 빌드 시점 의존성 목록이 릴리스 SBOM에 포함된다 | **부분(Partial)** | D-UPS-11은 업스트림 매니페스트/차트 아카이브 잠금, Flink jar 4개, 런타임 Python 잠금 및 CI requirements를 추가하고, D-UPS-12는 Manager npm 프로덕션 의존성(`manager/package-lock.json`)과 dbt CI 락을 추가한다. 아직 열거하지 않는 것: 이미지 내용/전이 패키지, 설치 프로그램이 내려받는 아티팩트, apt 패키지와 Vagrant 박스 내부(박스 파일 자체는 D-UPS-13부터 열거), npm dev 의존성(`requirements-research.txt`는 릴리스 입력이 아님). D-UPS-27부터 모든 의존성 잠금 파일도 SHA-256으로 묶이고, 모든 `VERSIONS.md` 이미지 고정이 digest를 가진 컨테이너 구성요소다(태그만 있는 이미지 4개는 표시, 해시 없음). #666부터 잠긴 업스트림 아티팩트가 선언한 이미지도 컨테이너 구성요소다(참조만, 태그만 있는 것은 해시 없음; 패키지 내용과 취약점 검사는 없음). |
| 출처(provenance)가 소스 -> 의존성 집합 -> 빌더 -> 아티팩트 다이제스트를 잇는다 | **부분(Partial)** | D-UPS-27부터(0절): 증명 하나(`subject-path: dist/evidence/*`)가 `SHA256SUMS`와 게시되는 모든 자산을 덮고, 각각 릴리스 워크플로와 태그에 대해 `gh attestation verify`로 검증한다(빌더, 소스); 증명된 SBOM은 모든 의존성 잠금 파일을 SHA-256으로, 모든 `VERSIONS.md` 이미지 고정을 digest로 묶고, `evidence_bundle.py verify`가 릴리스 체크아웃에서 둘 다 다시 계산한다(의존성 집합). `v0.3.0` 실행(2026-12-28, 3.5절)으로 실제 태그에서 증명됐다. 남은 것: 태그만 있는 `VERSIONS.md` 이미지 4개와 잠긴 업스트림 아티팩트 안의 태그만 있는 이미지에는 digest가 없음; 이미지 내용은 열거하지 않음. 기준선: 증명 대상은 `subject-checksums`로 `SHA256SUMS`에 나열된 파일이었고(`SHA256SUMS` 자체는 아님) 의존성 집합은 없었다 |
| 침해된 패키지의 롤백이 재현 가능하다 | **부분(Partial)** | D-UPS-26부터(0절): 검토된 격리 목록(`policies/quarantine.yaml`)이 격리된 업스트림 아티팩트·이미지·PyPI·npm 버전이나 액션 SHA의 정확한 고정마다 `make validate`를 실패시키고, `RELEASING-ko.md` "침해된 의존성"이 절차(격리, 고정값 교체, 리뷰, 동기화, `imageID` 확인, 자격 증명 교체)를 준다. 남은 것: 재빌드가 비트 단위로 같지 않고(고정 라벨 뒤의 호스티드 러너 이미지 내용, 어떤 저장소 파일도 열거하지 않는 이미지; 러너 라벨은 D-UPS-28부터, Node 버전은 D10부터 명시적) 항목은 누군가 추가해야 한다. 2026-10-07 기준: 롤백은 `git revert`와 Argo CD 동기화([`RELEASING.md:105-111`](../RELEASING.md#L105-L111)); 격리 목록도, yank된 버전 절차도 없고, 업스트림 매니페스트·차트가 들여오는 이미지는 저장소가 열거하거나 digest로 고정하지 않음(차트 자체 이미지는 D-UPS-10부터 digest 고정); 런타임 Python 패키지는 D-UPS-8 해시 잠금을 사용 |
| 오프라인 / 에어갭 프로파일이 승인된 번들만 사용한다 | **미충족(Not met)** | 그런 프로파일이 없음; 1절의 모든 단계가 네트워크에 접근함. 증거 번들 검증은 오프라인이지만 아티팩트 확보는 아님 |
| 음성 테스트: 의존성 바꿔치기, yank된 버전, 예기치 않은 이그레스 | **부분(Partial)** | 바꿔치기는 매니페스트 헬퍼(음성 픽스처 7개), Flink jar(D-UPS-14: 틀린 바이트, 파일 없음, 한 바이트 뒤집기), 배포 이미지 digest(D-UPS-15: 참조 26개 각각, 그리고 모든 Application의 실제 렌더를 거친 차트 값·템플릿·DAG·values 오버레이·`VERSIONS.md` 수정), Dockerfile 베이스 digest(D-UPS-16: 베이스 7개 각각, `ARG` 기본값, `VERSIONS.md` 기록 수정). yank된 버전(D-UPS-26): 생태계마다 실제 고정값을 격리하면 게이트가 실패하며, `tests/test_quarantine.py`와 매 `make validate`의 게이트 내장 자체 시험에 있다. 이그레스: D-CI-EGRESS-1이 실행 시 차단하지만 차단된 호출을 보이는 픽스처는 없다 |

단일 기준에 묶이지 않는 이슈의 요구사항: "`latest` 제거/표시"는 차트에 대해 충족(Met)됨(G16, G15); "의존성 쿨링"은 Actions에만
존재함(G17); "#10, #31, #37, #100과 통합"은 여기서 게이트 id를 인용하고 소유권을 나누는 것으로 수행했다.

## 3. 제안 (모두 제안(Proposed); 소유자 승인 필요)

### 3.1 하나의 아티팩트 락, 하나의 확보 경로

- **제안(Proposed):** `configs/upstream-artifacts.sha256`을 파일로 가져오는 모든 것의 단일 락으로 취급하고, 필요할 때만 스키마를
  확장한다(예: 줄마다 이름/목적 주석). 추가 대상: Flink jar 4개(현재 해시는 두 차트 템플릿에 있어 두 곳 모두 수정해야 함),
  Cilium, MetalLB, Flink 오퍼레이터의 Helm 차트 아카이브(`.tgz`의 해시; `helm pull --version` 후 `helm install ./file.tgz`),
  그리고 `get.k3s.io` 대신 **태그된 커밋 URL**의 k3s 설치 스크립트.
- **제안(Proposed):** 허용 목록에 있는 `curl | sh` 두 줄을 불변 URL의 설치 스크립트에 대한 `fetch_verified`와 정확한 버전
  선택자로 교체한다. k3s 설치 스크립트의 정확한 버전 변수 이름과, 설치 스크립트가 내려받는 바이너리를 검증하는지는 구현 시점에
  k3s 문서로 확인해야 한다: 이 문서를 위해 읽은 에어갭 페이지는 바이너리, 이미지 tarball, 설치 스크립트를 나열하며
  **체크섬은 언급하지 않는다** [S5]. Helm: `main`의 `get-helm-3` 대신 정확한 버전의 릴리스 tarball을 내려받아 해시를 검증한다.
- **제안(Proposed):** 부트스트랩에 `|| true` 감사를 추가한다: 검증된 아티팩트 뒤의 각 `|| true`에는 서면 사유가 필요하며,
  없으면 제거한다.
- 업스트림 서명: Helm은 출처 증명(`.prov`, `helm verify`, GnuPG 서명, 차트 옆에서 제공)을 문서화하고 [S4], Maven Central은
  파일마다 `.asc` 서명을 요구하며 [S7], Argo CD는 릴리스 자산에 대한 cosign 키리스 서명과 SLSA 출처 증명을 문서화한다 [S8].
  Strimzi는 읽은 문서 페이지(1.2.0)에 아티팩트 서명, SBOM, cosign에 대한 설명이 **전혀 없다** [S9]. 제안 규칙: 검토 후 해시를
  기록하고, 업스트림이 서명을 게시하는 경우 버전을 올릴 때(락을 갱신하는 사람이) 한 번 검증하여 PR에 남긴다; CI가 매 실행마다
  서명을 검증할지는 **소유자 결정(Owner decision)** 이다(키/투명성 서비스에 대한 네트워크 접근이 필요).

### 3.2 컨테이너 이미지 (요약; 상세는 #10 제안)

D-UPS-10 이전에 태그만 있던 차트 이미지 저장소 18개 모두 OCI index digest로 고정했다. 2026-12-03 HTTPS로 18개를 각각 두 번 조회했고 모든 index에 linux/amd64와 linux/arm64가 포함된다. `registry.k8s.io/etcd:3.5.31-0`은 리다이렉트를 따라 조회해 HTTP 200과 digest `sha256:5c3df58a647f0eec0451ca6c8a285a5179f1a64f4d5a79dd65b696f95d152a39`를 확인했다. 읽기 전용 라이브 비교에서 신규 고정한 저장소 17개는 실행 중 파드 imageID와 일치했다. 예외인 이동 태그 `python:3.12-slim` 파드는 이전 digest `sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`를 사용하며 현재 핀 `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`은 롤아웃 시 더 최신 3.12 패치 이미지를 가져온다. 베이스라인은 비었고 래칫은 `BASELINE_CEILING = 0`이다([`check-pin-enforcement.py:40`](../scripts/ci/check-pin-enforcement.py#L40)). Kubernetes는 다이제스트가 불변이고 태그는 옮길 수 있다고 문서화한다 [S1].

### 3.3 런타임 패키지 설치

파드 세 개가 시작 시 고정되지 않았거나 해시가 없는 패키지를 설치한다. pip의 해시 검사 모드는 고정된 요구사항을 요구하므로 [S2],
해시 검사 설치에는 모든 요구사항을 `==`로 고정하고 전체 클로저를 나열해야 한다. 선택지:

| 선택지 | 막는 것 | 비용 |
|---|---|---|
| A. 파드별 해시 요구사항 파일(ConfigMap)을 제공하고 `pip install --require-hashes` 실행 | PyPI에서의 바꿔치기; 고정되지 않은 전이 의존성 업그레이드 | 버전을 올릴 때마다 클로저를 재생성해야 함; 설치 후 Superset이 코어 패키지를 `rm -rf`하는 동작(SQLAlchemy 충돌)을 다시 테스트해야 함 |
| B. 패키지를 미리 넣은 파생 이미지를 빌드 | PyPI로의 런타임 이그레스 | 컴포넌트를 빌드하지 않는다는 README 서술과 모순; 레지스트리 필요(#10) |
| C. 승인된 번들에 패키지를 미러링 (오프라인 프로파일) | 런타임 이그레스 | 3.6절의 번들 프로세스 필요 |

**소유자 결정(Owner decision):** A를 먼저(가장 작은 변경), B/C는 오프라인 프로파일과 함께만. 권고: A.

### 3.4 새로 게시된 버전의 쿨링과 검토

- 기존 선례: 모든 Dependabot 항목의 14일 쿨다운: Actions([`dependabot.yml:16-17`](../.github/dependabot.yml#L16-L17)), `/manager`의 `npm`([`:29-30`](../.github/dependabot.yml#L29-L30)), `/tools`의 `cargo`([`:38-39`](../.github/dependabot.yml#L38-L39)), `docker` Dockerfile 디렉터리 다섯 곳([`:48-49`](../.github/dependabot.yml#L48-L49), [`:65-66`](../.github/dependabot.yml#L65-L66), [`:77-78`](../.github/dependabot.yml#L77-L78), [`:89-90`](../.github/dependabot.yml#L89-L90), [`:101-102`](../.github/dependabot.yml#L101-L102)).
  GitHub는 docker, helm, maven, pip 등에 대한 `cooldown`을 문서화하며, 이는 **버전** 업데이트에만 적용되고 보안 업데이트는
  이를 우회하며, docker/helm에서는 semver별 쿨다운이 지원되지 않는다 [S3].
- **제안(Proposed):** 쿨링 규칙을 Dependabot이 관리하는 표면에서 버전을 담는 다른 표면으로 정책으로 확장한다: 업스트림 게시 후 N일 이내에는
  `VERSIONS.md`, Helm 차트 버전, 락 항목, Flink jar 버전을 올리지 않는다. **보안 수정은 기다리지 않는다**(소유자 결정 2026-12-25): 사용 중인 버전에 해당하는 권고(GHSA/CVE)를 고치거나 업스트림이 보안 수정으로 표시한 릴리스이며, 심각도나 도달 가능성은 보류 사유가 아니다. 면제되는 것은 대기뿐이다. 수정이 든 가장 작은 상향을 고르고 digest/체크섬 고정, CI, 독립 리뷰는 그대로 거친다. N은
  **소유자 결정(Owner decision)** 이다(공식 권고 없음; 이 저장소의 유일한 수치는 14일). Dependabot이 저장소 차트의
  `values.yaml`/`VERSIONS.md` 이미지 참조를 읽을 수 있는지는 테스트해야 하며, 이 문서는 가능하다고 주장하지 않는다.
- **기록된 보안 수정 예외**(기록은 변경과 함께 남기며 승인 절차가 아니다. 예외마다 여기와 해당 변경의 CHANGELOG
  항목에 기록한다). N = 14일(D4), v0.3.0 갱신의 기준일 2026-12-07:
  - `node:26.15.0-alpine`(**2026-12-23에 아래 `26.15.1` 항목으로 대체됨**; Manager `domain-api` build·runtime, `web` build, `manager/compose.yaml` `mock-upstreams`; #757,
    2026-12-21 기록, 소유자 결정). 업스트림 Node.js 26.15.0은 2026-12-09에 릴리스된 보안 릴리스다
    ([릴리스 노트](https://nodejs.org/en/blog/release/v26.15.0): "This is a security release";
    [권고](https://nodejs.org/en/blog/vulnerability/december-2026-security-releases), 26.x·24.x·22.x 라인). 수정 대상은
    CVE-2026-143941, CVE-2026-143942, CVE-2026-143943, CVE-2026-143948(High), CVE-2026-143884, CVE-2026-143936,
    CVE-2026-143937, CVE-2026-143938, CVE-2026-143940, CVE-2026-143946, CVE-2026-143947, CVE-2026-143949,
    CVE-2026-144275, CVE-2026-144276, CVE-2026-144277, CVE-2026-144283(Medium), CVE-2026-123873(Low)이며 OpenSSL을
    3.5.10으로 올린다. Docker Hub 태그는 2026-12-16에 push되었다(고정 시점 5일 경과). 냉각된 가장 새로운 태그는
    `node:26.14.0-alpine`(2026-12-04 push)인데, 이 취약점들을 그대로 담고 있다.
  - `nginx:1.31.11-alpine`(Manager `web` runtime; #757, 2026-12-21 기록, 소유자 결정). nginx 1.31.11 mainline(1.30.9
    stable과 함께)은 2026-12-09에 취약점 수정 6건과 함께 릴리스되었다([nginx.org 뉴스](https://nginx.org/),
    [보안 권고](https://nginx.org/en/security_advisories.html), 각 항목 "Not vulnerable: 1.31.11+, 1.30.9+",
    "Vulnerable: ...-1.31.10"): CVE-2026-137663(요청 본문 폐기 시 use-after-free), CVE-2026-141128(TLS 1.3 keepalive
    연결의 segmentation fault), CVE-2026-141132(`underscores_in_headers` 사용 시 버퍼 오버플로), CVE-2026-141133
    (`$document_root`를 통한 메모리 노출), CVE-2026-141135(OCSP를 쓰는 HTTP/3의 use-after-free), CVE-2026-141138
    (`ngx_http_mp4_module`의 버퍼 오버플로). Docker Hub 태그는 2026-12-14에 push되었다(고정 시점 7일 경과). 이전 고정값
    1.31.10은 모든 취약 범위에 든다.
  - `node:26.15.1-alpine`과 CI `node-version: '26.15.1'`(위 항목과 같은 파일 및 D10 잡 네 개; #757, 2026-12-23 기록,
    권장안을 선택하라는 2026-12-23 소유자의 상시 지시에 따라 결정). CVE-2026-143945(Critical, 잘못된 입력에 대한
    `JSON.parse()`의 메모리 손상: 프로세스 중단 또는 원격 코드 실행,
    [권고](https://nodejs.org/en/blog/vulnerability/december-2026-json-parse-vulnerability))는 Node.js 26의 26.15.0 이하에 영향을
    주며 26.15.1에서 수정되었다. 22.x와 24.x는 영향이 없다. Node.js 26.15.1은 2026-12-17에 릴리스되었고
    ([릴리스 노트](https://nodejs.org/en/blog/release/v26.15.1)), Docker Hub 태그는 2026-12-17에 push되었으며(고정 시점
    6일 경과) `actions/node-versions`는 2026-12-18에 게시했다(5일 경과). 26 라인에는 선택할 수 있는 냉각된 버전이 없다.
    이전 고정값 26.15.0(이미지)과 26.14.0(CI)을 포함해 26.15.0까지의 모든 릴리스가 영향을 받는다. domain-api는 서명
    확인 전에 토큰 헤더를 `JSON.parse`로 읽으므로 인증되지 않은 입력이 여기에 도달한다. Node 26.15.0으로 게시된 `domain-api`
    이미지 16개(main 커밋 `0c577302`~`b4cc412`)는 배포한 적이 없으며 고정해서는 안 된다.
    `tests/test_manager_affected_images.py`가 해당 digest를 거부한다. 고정을 `536a4da` 빌드(26.15.1)로 옮기기 전에 배포된
    빌드는 Node 22.23.5였으며, 이 CVE의 영향은 없지만
    [12월 9일 수정](https://nodejs.org/en/blog/vulnerability/december-2026-security-releases)(22.24.0)은 들어 있지 않다.
    `manager/tests/node-base-floor.test.ts`는 Manager Dockerfile과 `compose.yaml`에서 26.15.1 미만의
    Node 26 이미지를 거부한다.
  - `26.15.1`로 빌드·게시됨: main `536a4da`의 Manager Images 실행
    [51354729915](https://github.com/dasomel/beluga/actions/runs/51354729915). 클러스터에서의 동작은 이것으로 증명되지 않는다.
  - `manager/`의 `hono` 4.13.28(#807, 2026-12-27 기록, D4). 2026-12-22에 게시되었고 나흘 뒤인 2026-12-26(UTC)에 머지했다.
    [4.13.26](https://github.com/honojs/hono/releases/tag/v4.13.26)은 Dependabot 경고가 열려 있던 GHSA-fchq-xxfc-3c5m을
    고치고, [4.13.27](https://github.com/honojs/hono/releases/tag/v4.13.27)과
    [4.13.28](https://github.com/honojs/hono/releases/tag/v4.13.28)은 보안 수정만 담고 있다. `domain-api`는
    `@hono/zod-openapi`를 통해 `validator('json')`을 쓰지만, 리뷰에서 이전 버전의 검증 우회(GHSA-j3r2-rrfw-mq2r)를 재현하지
    못했다. 그 밖에 영향받는 기능의 사용은 찾지 못했다. 이미지: main `08eb92b`의 Manager Images 실행
    [51972246290](https://github.com/dasomel/beluga/actions/runs/51972246290).
  - `victoriametrics/victoria-logs:v1.57.0`(새 컴포넌트, #9/#35/#44, ADR-0016, 2026-12-27 기록). 2026-12-25 릴리스다.
    [릴리스 노트](https://github.com/VictoriaMetrics/VictoriaLogs/releases/tag/v1.57.0)가 보안 수정(`SECURITY:` 상태 변경
    HTTP 엔드포인트의 cross-origin 브라우저 요청 거부)을 표시하며, 냉각이 끝난 최신 v1.56.0에는 없다.

### 3.5 CI의 이그레스 제한

harden-runner는 자동 생성되는 베이스라인을 제공하며 이를 도메인 허용 목록으로 바꿔 그 밖의 아웃바운드 트래픽을 차단할 수 있다
[S10]. **D-CI-EGRESS-1 현황:** 모든 잡이 이제 차단하며 G25가 형태를 강제한다. 릴리스 외 허용 목록은 정적으로 도출했고(잡별
insights 없음), 태그 전용 `release.yml` 잡 두 개는 아래와 같다. 이 절 끝의 제안은 이력으로 남긴다.

**release.yml(2026-12-04).** 두 잡을 `audit`에서 `block`으로 바꿨고 `harden-runner-baseline.yaml`은 이제 비어 있다. 증거:
지금까지 있었던 릴리스 실행 두 건, v0.1.0(실행 38735534113)과 v0.2.0(실행 43544000407)의 Harden-Runner post-step 로그(둘 다
`audit`)로, 모든 `endpoint called`를 호스트·포트·프로세스와 함께 기록한다. StepSecurity insights 페이지는 쓰지 않았다. 러너
플랫폼 트래픽(`Runner.Worker`의 `results-receiver.actions.githubusercontent.com`, `hosted-compute-*.githubapp.com`,
`productionresultssa*.blob.core.windows.net`, StepSecurity API)은 다른 모든 잡처럼 Harden-Runner의 암묵 엔드포인트에 맡긴다.

| 잡 | 스텝(프로세스) | Host:port | 증거 |
| --- | --- | --- | --- |
| `gate` | Checkout, Verify tagged commit is on main(`git-remote-http`) | `github.com:443` | 두 실행 로그 |
| `gate` | Verify vulnerability scan checks(`gh api`) | `api.github.com:443` | 두 실행 로그 |
| `gate` | Install Helm(`node`, `azure/setup-helm`) | `get.helm.sh:443` | 두 실행 로그 |
| `gate` | Install PyYAML(`python3.12`, pip) | `pypi.org:443`, `files.pythonhosted.org:443` | v0.1.0 로그(`pypi.org`); `files.pythonhosted.org`는 같은 `requirements-ci.txt` 설치를 하는 ci.yml `validate`에서 |
| `gate` | Install manager dependencies(`node`, `npm ci`) | `registry.npmjs.org:443` | 두 실행 로그 |
| `gate` | `make validate`: `tests/test_trino_opa_policy.py`가 `openpolicyagent/opa`를 pull(`dockerd`) | `registry-1.docker.io:443`, `auth.docker.io:443`, `production.cloudflare.docker.com:443`, `production.cloudfront.docker.com:443`, `docker-images-prod.6aa30f8b08e16409b46e0173d6de2f56.r2.cloudflarestorage.com:443`, `docker-images-prod.s3.dualstack.us-east-1.amazonaws.com:443` | 두 릴리스 로그에는 없음(이 테스트는 v0.2.0보다 새로움); ci.yml `validate`와 같은 Docker Hub 집합이며, 그 block 모드 `main` 실행 47172582595가 `registry-1.docker.io`, `auth.docker.io`, `production.cloudfront.docker.com`을 호출 |
| `release` | Checkout, Publish(`git-remote-http`, `git ls-remote`) | `github.com:443` | 두 실행 로그 |
| `release` | Install Helm(`node`) | `get.helm.sh:443` | 두 실행 로그 |
| `release` | Install PyYAML(`python3.12`) | `pypi.org:443`, `files.pythonhosted.org:443` | v0.1.0 로그 |
| `release` | Attest build provenance(`node`) | `token.actions.githubusercontent.com:443`, `fulcio.sigstore.dev:443`, `rekor.sigstore.dev:443`, `api.github.com:443` | 두 실행 로그 |
| `release` | Verify provenance attestation(`gh attestation verify`, 파일마다) | `tuf-repo-cdn.sigstore.dev:443`, `tuf-repo.github.com:443`, `api.github.com:443`, `tmaproduction.blob.core.windows.net:443` | 두 실행 로그 |
| `release` | Publish GitHub release(`gh release create`) | `api.github.com:443`, `uploads.github.com:443` | 두 실행 로그 |
| `release` | Publish GitHub release, 재실행 경로(`gh release download`) | `release-assets.githubusercontent.com:443` | 정적: 두 실행 모두 이 경로를 타지 않음; GitHub 릴리스 자산을 제공하는 호스트(ci.yml `dbt`가 block 모드로 호출) |

목록에 없는 것: attest 액션의 OIDC 토큰 요청은 `run-actions-<shard>.actions.githubusercontent.com`로 간다(두 실행 모두
`run-actions-2-azure-eastus` 관측). shard 이름은 바뀔 수 있고 G25는 와일드카드를 거부하므로, 모든 block 모드 잡에서 이미 results
receiver를 통과시키는 Harden-Runner의 암묵 `*.actions.githubusercontent.com`에 맡긴다. `objects.githubusercontent.com`(예전 릴리스
자산 호스트)도 넣지 않았다. **위험:** 릴리스 실행은 드물어서 빠진 호스트는 다음 릴리스를 처음 실패시킨다; 대응 절차(수정 PR,
또는 그 잡을 베이스라인 항목과 함께 `audit`로 되돌리는 한 줄 revert, 그다음 다시 태그)는 [RELEASING-ko.md](../RELEASING-ko.md)
"릴리스 실행의 이그레스 차단"에 있다. `gate` 잡과 `release`의 나머지 네트워크 스텝은 모두 `Publish GitHub release` 전에 실행되므로
거기서 차단되면 아무것도 게시되지 않는다. 증거 등급: 릴리스 실행 로그(audit 모드)와 정적 G25 게이트; block 모드는 아래 `v0.3.0` 실행으로
검증됐다.

**첫 block 모드 릴리스 실행(2026-12-28).** 태그 `v0.3.0`, 커밋 `f26ed774`, 실행 52199029468, 시도 1: 두 잡 모두 통과했고 어느
Harden-Runner post-step 로그에도 `domain not allowed` 줄이 없다. 증명 하나가 대상 17개를 덮고(`subject-path: dist/evidence/*`) 잡이
파일마다 검증했다. 내려받은 릴리스 자산 17개도 실행 밖에서 `gh attestation verify --source-ref refs/tags/v0.3.0
--source-digest <커밋>`으로 다시 검증됐다. 번들은 빌드 신원을 담은 매니페스트 스키마 v3이고, SBOM 구성요소는 511개다. 재실행
경로(`gh release download`)는 쓰이지 않았다. 증거 등급: 릴리스 실행 로그와 게시된 자산.

**초록 실행의 비치명적 차단(2026-12-04 검토).** 차단된 요청이 항상 잡을 실패시키지는 않는다: 실패를 견디는 스텝은 초록으로 남고
차단은 Harden-Runner post-step 로그에 `domain not allowed: <host>`로만 나온다. 모든 워크플로(CI, SAST, Supply chain, Docs & ADR
check, OpenForge status, Manager CI, Manager Images, dbt Image, Flink Image)의 최신 초록 `main` 실행과 Manager CI 및 이미지
워크플로 세 개의 PR 실행 각 1건에서 이 줄을 찾았다. 증거 등급: CI 실행 로그와 정적 G25 게이트; 아래 변경은 해당 잡의 다음
실행으로만 증명된다.

| 잡 | 차단 호스트 | 원인 | 결정 |
| --- | --- | --- | --- |
| Manager Images, dbt Image, Flink Image `build`, `publish`, `merge` | `tuf-repo-cdn.sigstore.dev` | Buildx(관측 v0.39.1, 표 아래 참고) 기본 빌드 정책이 Docker 서명 `moby/buildkit`(빌더 부팅), `docker/dockerfile`, syft-scanner 이미지를 Sigstore로 검증한다; TUF 신뢰 루트를 온라인으로 갱신하고 실패하면 바이너리에 내장된 루트로 조용히 대체하며, 그 루트가 만료되면 실패한다 | 그 9개 잡에만 `tuf-repo-cdn.sigstore.dev:443` 허용(검증은 최신 상태로 유지할 통제) |
| SAST `trivy-config`, `trivy-secrets` | `check.trivy.dev` | trivy 업데이트 확인과 사용 통계 핑 | 허용 안 함: 잡 수준 `TRIVY_SKIP_VERSION_CHECK`, `TRIVY_DISABLE_TELEMETRY`(trivy v0.70.0은 둘 다 설정해야 요청을 건너뜀) |
| Manager CI `test`(스텝 Generate CycloneDX SBOM) | `release-assets.githubusercontent.com`, `nodejs.org` | npx로 받는 `@cyclonedx/cyclonedx-npm`의 선택 의존성 `libxmljs2`가 `prebuild-install`과 `node-gyp` 헤더 다운로드를 실행; XML 검증 전용이고 SBOM은 JSON | 허용 안 함: 그 스텝에 `npm_config_ignore_scripts=true`(JSON 검증은 ajv로 계속 수행). D10(2026-12-14)부터 이 잡은 setup-node 다운로드용으로 `release-assets.githubusercontent.com:443`을 허용하지만, 그 스텝은 스크립트를 계속 끄고 `nodejs.org`는 계속 차단 |
| Manager CI `test`(스텝 Run tests) | `api.test` | `App.auth.test.tsx`에서 `fetch`를 스텁하지 않은 테스트가 실제 fetch로 RFC 6761 테스트 호스트명을 조회 | 허용 안 함: 테스트 파일이 각 테스트 전에 거부하는 `fetch`를 스텁 |
| Manager CI `test` | `md-hdd-*.blob.storage.azure.net` | 잡 스텝이 아님: 호스티드 러너의 Azure VM 에이전트(python, WireServer `168.63.129.16`도 호출) | 허용 안 함; 예상된 러너 플랫폼 잡음 |

**Buildx 버전(#561 후속).** 위 원인은 2026-12-03 호스티드 러너에 들어 있던 Buildx v0.39.1(그날 dbt Image 실행의
`docker buildx version`)에서 관측했다. `docker/setup-buildx-action`에는 의도적으로 `version:` 고정을 **두지 않는다**: 지정하면
액션이 `raw.githubusercontent.com`의 릴리스 JSON과 GitHub 릴리스의 바이너리를 서명·체크섬 검증 없이(v4.4.1) 내려받으므로,
검증되지 않는 다운로드를 위해 9개 허용 목록을 넓히게 된다. 대신 러너에 사전 설치된 Buildx를 쓴다. 잔여 위험: 러너 이미지 갱신이
Buildx와 기본 빌드 정책을 바꿀 수 있다; 그때 다른 호스트를 부르면 harden-runner가 차단하고 post-step 로그에
`domain not allowed`가 남는다(러너 이미지 갱신 뒤 재확인).

**D10 확대(2026-12-14, 소유자 승인).** `release-assets.githubusercontent.com:443`을 block 모드 허용 목록 네 개에 더
추가했다: `ci.yml` validate, `manager-ci.yml` audit·test, `release.yml` gate. 이는 D10(5절)에 대한 소유자 승인에 따라 이
네 잡의 이그레스를 넓히는 것이며, setup-node가 toolcache 미스 시 정확히 고정한 Node(2026-12-23부터 `26.15.1`)를 `actions/node-versions`에서
내려받을 수 있게 한다. 다른 잡은 바뀌지 않았고 `nodejs.org`는 허용하지 않는다(자세한 내용과 setup-node 코드 경로는 0절 D10
항목). G25는 이 호스트 없이 정확한 Node 버전을 고정한 block 모드 잡을 실패시킨다. 잔여 위험: 이 호스트는 모든 GitHub 릴리스
자산을 내주므로 이 네 잡은 이제 어느 저장소의 릴리스 자산이든 가져올 수 있다(`ci.yml` dbt와 `release.yml` release는 이미
그랬다).

- **제안(Proposed):** 1단계, `audit`를 유지하고 각 잡의 엔드포인트 집합을 수집한다(잡별 harden-runner insights를 읽음); 2단계,
  `release.yml` 잡과 `ci.yml`의 `validate`를 먼저 그 목록으로 차단 정책으로 전환한다(예상 구성원: GitHub 호스트, PyPI 호스트,
  Helm/Trivy 다운로드 호스트; 실제 목록은 1단계에서 나옴); 3단계, 나머지 워크플로.
- 릴리스 잡은 재실행이 일어나도 계속 동작해야 한다([`RELEASING.md:45-56`](../RELEASING.md#L45-L56)); 차단된 엔드포인트로
  인한 실패가 게이트 실패처럼 보여서는 안 된다. **소유자 결정(Owner decision):** `release.yml`에만 차단 모드를 적용할지, 모든
  워크플로에 적용할지. 권고: 릴리스와 validate 먼저.
- 런타임 파드: G7은 대상 네임스페이스마다 기본 거부(default-deny) 이그레스를 요구한다; 3.3의 파드는 현재도 PyPI가 필요하다.
  그 이그레스 규칙이 존재하는지, 무엇을 허용하는지는 **이 문서에서 확인하지 않았으며** 구현 작업에 속한다.

### 3.6 격리, 롤백, 오프라인 번들

- **구현됨(D-UPS-26, 0절):** 격리 목록, 검사기, 음성 픽스처와 롤백 런북; 아래 제안 문구는 기록으로 남긴다.
- **제안(Proposed) 격리 목록:** 버전 관리되는 파일(예: `policies/quarantine.yaml`; 설계만)에 아티팩트 id, 버전 또는 다이제스트,
  사유, 출처(권고 또는 yank 공지), 날짜, 이슈를 담는다. 어떤 항목이든 저장소의 이미지 참조, 락 항목, 차트 버전, 고정된 패키지와
  일치하면 검사기가 실패한다. 이로써 "yank되었거나 침해된 버전"에 테스트 가능한 음성 사례가 생긴다.
- **제안(Proposed) 롤백 절차** (문서화 작업): (1) 격리 목록에 항목 추가; (2) 버전 상향 커밋을 되돌림(기존 경로,
  [`RELEASING.md:105-111`](../RELEASING.md#L105-L111)); (3) 다시 렌더링하고, 다시 락하고, `make validate`를 다시 실행;
  (4) 영향받은 릴리스가 있으면 릴리스 노트에 기록; (5) 침해된 아티팩트가 읽었을 수 있는 자격 증명을 폐기하거나 교체(클러스터
  또는 러너 안에서 실행되었음). 재현성은 고정한 만큼만 확보된다: 1절의 남은 빌드/런타임 공백(고정 라벨 뒤의 호스티드 러너 이미지 내용, 어떤 저장소 파일도 열거하지 않는
  업스트림 매니페스트 유래 이미지)이 남아 있어 롤백 대상을 아직 동일하게 다시 빌드할 수 없다.
- **제안(Proposed) 오프라인 번들:** "승인된 아티팩트 집합" 디렉터리 = 락 파일과 그것이 나열한 아티팩트(매니페스트, 차트
  아카이브, jar, 설치 스크립트, 다이제스트로 내보낸 이미지, Python wheel). 검증 명령이 네트워크 없이 모든 파일을 락과 대조하며,
  기존 오프라인 증거 검증([`evidence_bundle.py:114-207`](../scripts/release/evidence_bundle.py#L114-L207))의 방식을 따른다.
  K3s는 에어갭 경로(이미지 tarball, 바이너리, 설치 스크립트, `INSTALL_K3S_SKIP_DOWNLOAD`)를 문서화하고 [S5], Trivy는 미리
  내려받은 데이터베이스로 실행하는 방법을 문서화한다 [S6]. 이 번들과 릴리스 증거 번들의 관계는 **추가적(additive)** 이다:
  증거는 무엇이 릴리스되었는지를 말하고, 아티팩트 번들은 오프라인 설치가 소비하는 것이다. 첫 단계의 범위: 매니페스트, 차트,
  jar, 설치 스크립트만; 이미지는 #10 제안이 다룬다.

## 4. 검증 및 테스트 아이디어

| 테스트 | 기대 결과 | 종류 |
|---|---|---|
| 픽스처에서 고정된 매니페스트, 차트 `.tgz`, jar를 이름이 같은 다른 파일로 교체 | 각 확보 경로가 0이 아닌 코드로 종료하고 파일을 남기지 않음 | 오프라인 픽스처 (기존 음성 사례 7개를 확장) |
| ~~jar 해시를 수정한 채로 차트 렌더링~~ D-UPS-14로 대체: jar는 `images/flink/Dockerfile`에 포함됨; 해시 줄 수정, 검사 삭제·무력화, jar 바이트 바꿔치기 | 구조 게이트가 해시 줄 없는 다운로드, 고아 줄, 약해진 검사에서 실패; 오프라인 바꿔치기 테스트가 틀린 바이트에서 실패; 이미지 빌드가 실제 불일치에서 실패 | 구현됨: `check-upstream-artifacts.py`와 `dockerfile_verified_downloads.py`, `tests/test_dockerfile_verified_downloads.py` |
| `scripts/` 아래 어디든 `curl | sh` 줄을 추가하거나 템플릿에 고정되지 않은 `pip install`을 추가 | CI 실패; 3.1 이후 허용 목록은 항목 0개 | 기존 검사, 범위 확장 |
| 렌더링된 이미지나 락 URL과 일치하는 격리 항목 | 항목을 지명하며 CI 실패 | 구현됨(D-UPS-26): `check-quarantine.py`, `tests/test_quarantine.py`; 렌더 결과가 아니라 저장소의 고정 텍스트와 맞춘다 |
| 차단 이그레스에서 목록에 없는 호스트에 접속하는 잡 | 잡이 실패하고 차단된 엔드포인트가 보고됨 | 임시 브랜치에서의 러너 테스트 |
| 한 바이트 변경, 파일 하나 누락, 파일 하나 추가한 오프라인 번들 검증 | 각각 실패 | 오프라인 픽스처 |
| 다이제스트 드리프트: 두 번의 렌더링 사이에 같은 태그, 다른 다이제스트 | 실패: 배포 digest가 `VERSIONS.md` 고정과 다름 | 부트스트랩 루트 진입점에서 닿는 Application이 각자의 `valueFiles`로 배포하는 이미지에 대해 구현됨(D-UPS-15; `check-pin-enforcement.py` `evaluate_digest_lock`, `discover_applications`, `application_refs`; `tests/test_image_digest_lock.py`); 저장소 자체 텍스트의 부트스트랩 이미지는 D-UPS-17부터(`scan_bootstrap_images`, `tests/test_bootstrap_image_lock.py`), `tests/` 점검 파드 이미지는 D-UPS-18부터(`tests/test_build_override_lock.py`); 업스트림 아티팩트 안의 태그만 있는 이미지(인벤토리만, D9), 스크립트 밖에서 적용한 루트, Git 밖에서 준 값은 아님 |

## 5. 남은 소유자 결정 사항

| # | 결정 | 권고 |
|---|---|---|
| D1 | 태그된 설치 스크립트와 정확한 버전 선택자의 `fetch_verified`로 설치 스크립트 허용 목록 항목 2개를 제거 | 예(Yes), 첫 구현 작업 |
| D2 | **소유자 승인 2026-12-19 (권장안).** 업스트림 아티팩트 서명 검증: 버전 상향 시에만, 또는 CI에서 매 실행마다 | 버전 상향 시(수동), CI는 나중에. CI 검증은 별도의 이후 결정으로 남는다 |
| D3 | **선택지 A 소유자 승인 2026-12-19 (권장안).** 런타임 pip: 3.3의 선택지 A, B, C | 지금은 A; B/C는 오프라인 프로파일과 함께 (이 승인은 D7을 결정하지 않는다) |
| D4 | **N = 14일 소유자 승인 2026-12-19 (권장안). 보안 수정은 기다리지 않음: 소유자 결정 2026-12-25 (3.4절).** Actions 외 버전 상향의 쿨링 기간 N | 공식 수치 없음; 기존 14일에서 시작. 정책 문구와 Dependabot 생태계 추가는 후속 작업 9 |
| D5 | 이그레스 차단 범위 (릴리스만, 또는 모든 워크플로) | 릴리스와 validate 먼저 |
| D6 | 검증된 apply 뒤의 `|| true`를 CNPG/Strimzi/Flink 오퍼레이터에 유지할지 | 서면 사유가 없으면 제거 |
| D7 | 오프라인 설치 프로파일을 지금 범위에 넣을지, 번들은 누가 유지할지 | **2026-12-27 보류**(남은 결정을 정리하라는 소유자 지시에 따름): 오프라인·프로덕션 환경이 없는 동안 범위 밖이며, 번들 유지 담당은 미정으로 남긴다. 이전 권고는 #10 및 환경 프로파일 소유자와 함께 결정하는 것이었다. 이슈 #15와 `image-provenance-sbom-policy-ko.md`의 D8 참고 |
| D8 | ~~CI의 beluga-manager SHA를 `ci.yml`과 `release.yml`에서 하나의 값으로 고정~~ | D-MONO-2로 해결: pin 없음 |
| D9 | 잠긴 업스트림 아티팩트 안의 배포되는 태그만 있는 이미지(현재 개수는 `make validate`가 출력; 저장소 오버레이가 digest로 바꾸는 Barman 플러그인 참조는 제외; Argo CD, cert-manager, CNPG, Kafka 브로커 이미지 맵을 포함한 Strimzi, MetalLB, Flink 오퍼레이터, k3s 시스템 이미지; D-UPS-17 인벤토리) 고정, busybox에 별도 `VERSIONS.md` 행을 둘지 | **소유자 승인 2026-12-27 (권장안), 아직 적용한 컴포넌트 없음.** 컴포넌트마다 다음 버전 상향 때: digest 오버레이나 `--set` digest, 클러스터에서 라이브 검증; busybox는 라이선스 정책이 추가하지 않는 한 비고 기록으로 둔다 |
| D10 | **2026-12-14 소유자 승인, 구현 완료**(0절 D10 항목: 당시 `26.14.0`, 2026-12-23부터 `26.15.1`, 호스트는 네 잡에만 추가, G25가 둘 다 강제). block 모드 Node 잡 4개(`ci.yml` validate, `manager-ci.yml` audit·test, `release.yml` gate)에서 Node를 정확히 고정. (결정 시점의 근거이며 당시 Node는 메이저 `22`로 묶여 있었다. 현재 고정값은 `26.15.1`, #757.) 호스티드 toolcache는 가장 새로운 22.* 패치만 두므로 정확한 고정은 이미지 교체 뒤 캐시에 없고, setup-node가 `github.com` -> `release-assets.githubusercontent.com`(대체 `nodejs.org`)에서 내려받는데 이 잡들은 허용하지 않음; 그때까지 Node는 메이저 `22`로 유지(D-UPS-28) | 정확한 고정 + Node 잡 4개에 `release-assets.githubusercontent.com:443` 허용(다른 잡에서는 이미 허용); 이미지 교체 때 고정값 상향. 이 잡들에 그 호스트를 허용하는 것은 이그레스 권한 확대이므로 소유자 승인이 필요하다 |

## 6. 후속 구현 작업 (순서대로, 작게)

1. Flink jar 해시를 락 파일로 옮기고 두 차트 위치가 하나의 소스에서 읽도록 한다. *인수 기준:* 락의 해시를 수정하면 렌더링된
   두 스크립트가 모두 바뀐다; 락에 없는 jar 항목이 있으면 `make validate`가 실패한다.
2. `check-upstream-artifacts.py`를 확장하여 차트 템플릿에서 검증 단계가 없는 `curl` 다운로드와 고정되지 않은 `pip install`을
   스캔한다. *인수 기준:* 현재의 설치 3건은 고쳐질 때까지 검사를 실패시킨다; 픽스처가 통과와 실패를 모두 다룬다.
3. Helm 설치 스크립트를 해시 검증된 tarball로, k3s 설치 스크립트를 태그되고 검증된 스크립트로 교체하고,
   `UNVERIFIED_ALLOWLIST`를 비운다. *인수 기준:* `check-upstream-artifacts.py`가 `0 allowlisted installer scripts`를 보고한다.
4. **D-UPS-9 완료:** 차트 아카이브 URL/SHA-256을 잠그고 로컬 파일로만 설치하며 원격 참조를 거부한다. *인수 기준:* 원격 추가/설치 픽스처가 실패하고 세 아카이브가 `helm template`로 렌더링된다.
5. Airflow, Superset, 클릭스트림 생성기용 해시 요구사항 파일 (D3 = A). *인수 기준:* 깨끗한 컨테이너에서 `pip install
   --require-hashes`가 성공한다; 해시를 제거하면 실패한다.
6. **D-UPS-26 완료:** `policies/quarantine.yaml`과 검사기, 음성 픽스처 (3.6절).
7. **D-UPS-26 완료:** `RELEASING.md`의 롤백 런북 절 (이중 언어), "침해된 의존성".
8. harden-runner: 베이스라인을 수집한 뒤 `release.yml`에 차단 정책 적용 (D5). *인수 기준:* 목록에 없는 호스트에 curl하는 잡이
   임시 브랜치에서 실패한다.
9. 쿨링 정책 문구와, 테스트 PR이 동작함을 증명하는 Dependabot 에코시스템 추가 (D4).
10. 오프라인 아티팩트 번들 빌더와 검증기 (D7; 미착수, 2026-12-27 보류).

## 출처

모두 접근일 2026-10-07.

| ID | 출처 |
|---|---|
| S1 | Kubernetes, Images (다이제스트는 불변, 태그는 옮길 수 있음): https://kubernetes.io/docs/concepts/containers/images/ |
| S2 | pip, Secure installs (해시 검사 모드, 요구사항은 고정되어야 함): https://pip.pypa.io/en/stable/topics/secure-installs/ |
| S3 | GitHub, Dependabot options reference (`cooldown`): https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference |
| S4 | Helm, Provenance and Integrity: https://helm.sh/docs/topics/provenance/ |
| S5 | K3s, Air-Gap Install: https://docs.k3s.io/installation/airgap |
| S6 | Trivy, Air-gapped environment: https://trivy.dev/latest/docs/advanced/air-gap/ |
| S7 | Sonatype, Maven Central publishing requirements: https://central.sonatype.org/publish/requirements/ |
| S8 | Argo CD, Verification of Argo CD signatures / signed release assets: https://argo-cd.readthedocs.io/en/stable/operator-manual/signed-release-assets/ |
| S9 | Strimzi, Deploying and managing (1.2.0 페이지 검색; 서명/SBOM/cosign 관련 설명 없음): https://strimzi.io/docs/operators/latest/deploying.html |
| S10 | step-security/harden-runner README (차단 이그레스를 위한 베이스라인 기반 도메인 허용 목록; audit/block 정의는 https://docs.stepsecurity.io/harden-runner에 있으며 읽지 않음): https://github.com/step-security/harden-runner |

선택적 Shop CDC 생성기는 기존 Python 런타임에서 시작 시 D-UPS-8 SHA-256 잠금으로 PyPI의 `psycopg2-binary==2.9.13`을 설치한다. HTTPS egress는 `pypi.org`·`files.pythonhosted.org`이다. 미실측 ephemeral 상한은 request 32Mi / limit 384Mi, 라이브러리 32Mi + tmp 128Mi이다. [설정·검증](shop-traffic-generator-ko.md) 참고.
